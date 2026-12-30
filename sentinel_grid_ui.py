"""Сетка видео: раскладки, плитки, меню камер, цифровой зум, перетаскивание."""
from __future__ import annotations

import json
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from gi.repository import Gdk, GLib, GObject, Gtk

import sentinel_dahua as dahua
import sentinel_dashboard as dashboard
import sentinel_decoding as decoding
import sentinel_layouts as layouts
import sentinel_vendors as vendors
import sentinel_widgets as W
from sentinel_protocols import build_time_xml
from sentinel_storage import load_custom_divisions, CredentialStoreError, database


class VideoGridMixin:
    def _load_view_cameras(self, mapping, position):
        if position >= len(mapping):
            return
        item = mapping[position]
        device = next((d for d in self.devices if d["id"] == item["device_id"]), None)
        if not device:
            self._load_view_cameras(mapping, position + 1)
            return
        slot = int(item["slot"])
        try:
            saved = self._get_device_credentials(device)
        except (CredentialStoreError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            self.notify(f"Не удалось прочитать сохранённые учётные данные: {exc}")
            saved = None
        if saved:
            try:
                self._start_preview(slot, device, saved)
            except Exception as exc:
                self.notify(str(exc))
            self._load_view_cameras(mapping, position + 1)
            return
        def open_and_continue(cam, credentials):
            self.session_credentials[cam["id"]] = dict(credentials)
            self._start_preview(slot, cam, credentials)
            self._load_view_cameras(mapping, position + 1)
        self._credentials_dialog("Live view · " + device["name"], device, open_and_continue)

    @staticmethod
    def _lookup_division(key):
        division = layouts.DIVISIONS.get(key)
        if division:
            return division
        if isinstance(key, str) and key.startswith("c:"):
            for item in load_custom_divisions():
                if item["name"] == key[2:]:
                    return layouts.Division(key, item["name"], item["cols"], item["rows"], tuple(item["cells"]))
        return None

    def _current_cells(self):
        cells = getattr(self, "cell_layout", None)
        if cells and len(cells) == self.layout_count:
            return cells
        columns = max(1, self.grid_columns)
        return [(i % columns, i // columns, 1, 1) for i in range(self.layout_count)]

    def _set_division(self, key):
        division = self._lookup_division(key)
        if division is None:
            return False
        if key == getattr(self, "division", "") and division.count == self.layout_count:
            return True
        for slot in list(self.streams):
            if slot >= division.count:
                self._stop_stream(slot)
        self._restore_maximized_slot()
        self.division = key
        self.layout_count = division.count
        self.grid_columns, self.grid_rows = division.cols, division.rows
        self.cell_layout = list(division.cells)
        self._render_video_grid()
        self._refresh_thumbnail_streams()
        self._mark_view_dirty()
        return True

    def _desired_stream(self, index):
        mode = getattr(self, "stream_mode", layouts.STREAM_AUTO)
        available = (1, 2) if mode == layouts.STREAM_AUTO else (1, 2, 3)
        number = layouts.resolve_stream(mode, self.layout_count,
                                        index == getattr(self, "maximized_slot", None), available)
        return {1: "main", 2: "sub", 3: "third"}[number]

    def _set_stream_mode(self, mode):
        if mode not in layouts.STREAM_MODES:
            return
        self.stream_mode = mode
        self._refresh_thumbnail_streams()

    @staticmethod
    def _default_grid_shape(count):
        columns = max(1, int(count ** 0.5))
        if columns * columns < count:
            columns += 1
        rows = (count + columns - 1) // columns
        return columns, rows

    def _set_layout(self, _button, count, columns=None, rows=None):
        if columns is None or rows is None:
            columns, rows = self._default_grid_shape(count)
        if count == self.layout_count and columns == self.grid_columns and rows == self.grid_rows:
            return
        for slot in list(self.streams):
            if slot >= count:
                self._stop_stream(slot)
        self._restore_maximized_slot()
        self.layout_count = count
        self.grid_columns, self.grid_rows = columns, rows
        self.division = ""
        self.cell_layout = None
        self._render_video_grid()
        self._refresh_thumbnail_streams()
        self._mark_view_dirty()

    def toggle_fullscreen(self, *_args):
        if self.is_fullscreen():
            self.unfullscreen()
        else:
            self.fullscreen()

    def customize_layout(self):
        dialog = Gtk.Dialog(title="Настроить раскладку", transient_for=self, modal=True)
        dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
        dialog.add_button("Применить", Gtk.ResponseType.ACCEPT)
        grid = Gtk.Grid(column_spacing=10, row_spacing=10, margin_top=16, margin_bottom=16,
                        margin_start=16, margin_end=16)
        columns = Gtk.SpinButton.new_with_range(1, 16, 1)
        rows = Gtk.SpinButton.new_with_range(1, 16, 1)
        columns.set_value(self.grid_columns)
        rows.set_value(self.grid_rows)
        self._field(grid, "Колонки", columns, 0)
        self._field(grid, "Строки", rows, 1)
        dialog.get_content_area().append(grid)
        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                grid_columns = columns.get_value_as_int()
                grid_rows = rows.get_value_as_int()
                self._set_layout(None, grid_columns * grid_rows, grid_columns, grid_rows)
            dlg.close()
        dialog.connect("response", response)
        dialog.present()

    def open_local_settings(self):
        dialog = Gtk.Dialog(title="Локальная конфигурация", transient_for=self, modal=True)
        dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
        dialog.add_button("Сохранить", Gtk.ResponseType.ACCEPT)
        form = Gtk.Grid(column_spacing=10, row_spacing=10, margin_top=16, margin_bottom=16,
                        margin_start=16, margin_end=16)
        captures = Gtk.Entry(text=str(self.capture_folder))
        recordings = Gtk.Entry(text=str(self.record_folder))
        self._field(form, "Папка снимков", captures, 0)
        self._field(form, "Папка видеозаписей", recordings, 1)
        insecure_basic = Gtk.CheckButton(
            label="Разрешить HTTP Basic по http:// (пароль уходит открытым текстом; нужен только "
                  "камерам без Digest)")
        insecure_basic.set_active(self.allow_insecure_basic)
        form.attach(insecure_basic, 0, 2, 2, 1)
        start_keys = [key for key, _title in dashboard.START_MODULES]
        start_choice = Gtk.DropDown.new_from_strings([title for _key, title in dashboard.START_MODULES])
        current_start = dashboard.start_module()
        start_choice.set_selected(start_keys.index(current_start) if current_start in start_keys else 0)
        self._field(form, "Раздел при запуске", start_choice, 3)
        dialog.get_content_area().append(form)
        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                self.capture_folder = Path(captures.get_text()).expanduser()
                self.record_folder = Path(recordings.get_text()).expanduser()
                self._set_insecure_basic(insecure_basic.get_active())
                dashboard.set_start_module(start_keys[start_choice.get_selected()])
                with database() as db:
                    db.executemany("INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                   (("capture_folder", str(self.capture_folder)), ("record_folder", str(self.record_folder)),
                                    ("allow_insecure_basic", "1" if self.allow_insecure_basic else "0")))
                self.notify("Параметры сохранены")
            dlg.close()
        dialog.connect("response", response)
        dialog.present()

    def _set_auto_switch_interval(self, choice, _param):
        values = (5, 10, 20, 30, 60)
        selected = choice.get_selected()
        if selected < len(values):
            self.auto_switch_interval = values[selected]

    def _render_video_grid(self):
        paintables = {
            index: slot["picture"].get_paintable()
            for index, slot in enumerate(self.video_slots)
        }
        self._clear_box(self.camera_grid)
        self.video_slots = []
        cells = self._current_cells()
        self.camera_grid.set_row_homogeneous(True)
        for index in range(self.layout_count):
            paintable = paintables.get(index)
            aspect_ratio = (
                paintable.get_width() / paintable.get_height()
                if paintable and paintable.get_height() > 0 else 16 / 9
            )
            # Плитка заполняет всю ячейку сетки (картинка внутри вписывается CONTAIN);
            # пропорции фиксируются только в развёрнутом режиме через set_size_request.
            aspect_frame = Gtk.Box()
            aspect_frame.set_hexpand(True)
            aspect_frame.set_vexpand(True)
            aspect_frame.set_halign(Gtk.Align.FILL)
            pane = Gtk.Overlay()
            pane.add_css_class("camera-tile")
            pane.set_hexpand(True)
            pane.set_vexpand(True)
            pane.set_halign(Gtk.Align.FILL)
            pane.set_valign(Gtk.Align.FILL)
            pane.set_size_request(1, 1)
            picture = Gtk.Picture()
            picture.set_can_shrink(True)
            picture.set_hexpand(True)
            picture.set_vexpand(True)
            picture.set_halign(Gtk.Align.FILL)
            picture.set_valign(Gtk.Align.FILL)
            picture.set_content_fit(Gtk.ContentFit.CONTAIN)
            pane.set_child(picture)
            placeholder = Gtk.Label(label=f"{index + 1}\n\nНет видеопотока")
            placeholder.add_css_class("muted")
            pane.add_overlay(placeholder)
            caption = Gtk.Label(label="")
            caption.set_halign(Gtk.Align.START)
            caption.set_valign(Gtk.Align.END)
            caption.set_margin_start(10)
            caption.set_margin_bottom(8)
            caption.add_css_class("tile-caption")
            pane.add_overlay(caption)
            gesture = Gtk.GestureClick()
            gesture.connect("released", lambda _gesture, presses, _x, _y, i=index:
                            self._on_video_tile_click(i, presses))
            pane.add_controller(gesture)
            context_gesture = Gtk.GestureClick()
            context_gesture.set_button(3)
            context_gesture.connect("released", lambda _g, _n, x, y, i=index, p=pane: self._show_slot_menu(i, p, x, y))
            pane.add_controller(context_gesture)
            source = Gtk.DragSource()
            source.set_actions(Gdk.DragAction.MOVE)
            source.connect("prepare", lambda _source, _x, _y, i=index:
                           Gdk.ContentProvider.new_for_value(f"slot:{id(self)}:{i}"))
            pane.add_controller(source)
            target = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.COPY | Gdk.DragAction.MOVE)
            target.connect("drop", self._drop_camera, index)
            pane.add_controller(target)
            pane.set_tooltip_text(
                "Двойной клик — развернуть/вернуть видео; перетащите, чтобы переместить камеру")
            scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
            scroll.connect("scroll", lambda _c, _dx, dy, i=index: self._digital_zoom(i, dy))
            pane.add_controller(scroll)
            zoom_drag = Gtk.GestureDrag()
            # drag-end передаёт только смещение; начальная точка берётся из get_start_point().
            zoom_drag.connect("drag-end", lambda g, dx, dy, i=index, p=pane: self._tile_drag_end(
                i, *g.get_start_point()[1:], dx, dy, p.get_width(), p.get_height()))
            pane.add_controller(zoom_drag)
            tools = self._build_tile_toolbar(index, pane)
            aspect_frame.set_child(pane)
            col, row, colspan, rowspan = cells[index]
            self.camera_grid.attach(aspect_frame, col, row, colspan, rowspan)
            self.video_slots.append({"pane": pane, "aspect_frame": aspect_frame,
                                     "aspect_ratio": aspect_ratio, "picture": picture, "placeholder": placeholder,
                                     "caption": caption, "device": None, **tools})
        self._tile_ptz_slots().intersection_update(range(self.layout_count))
        for index in [i for i in self._talk_sessions() if i >= self.layout_count]:
            self.stop_talk(index)
        for index, state in self.streams.items():
            if index >= self.layout_count:
                continue
            slot = self.video_slots[index]
            slot["device"] = state["device"]
            slot["caption"].set_text(
                f"● LIVE   {state['device']['name']}  ·  {state['device']['host']} CH {state['device']['channel']}")
            slot["placeholder"].set_visible(False)
            slot["picture"].set_paintable(paintables.get(index))
            self._sync_tile_toolbar(index)
        for slot, entry in list(getattr(self, "slot_resources", {}).items()):
            if slot < self.layout_count:
                self._place_resource(slot, entry)
            else:
                self.slot_resources.pop(slot, None)
        self._select_slot(min(getattr(self, "selected_slot", 0), self.layout_count - 1))
        if "layout_button" in self.__dict__:
            self._update_layout_button()

    def _on_video_tile_click(self, index, presses):
        self._select_slot(index)
        if presses == 2:
            self._toggle_slot_maximize(index)

    def _toggle_slot_maximize(self, index):
        if not hasattr(self, "camera_area"):
            return
        if self.maximized_slot == index:
            self._restore_maximized_slot(restart_stream=True)
            return
        if index not in self.streams:
            return
        if self.maximized_slot is not None:
            self._restore_maximized_slot()
        slot = self.video_slots[index]
        self.camera_grid.remove(slot["aspect_frame"])
        slot["aspect_frame"].set_hexpand(True)
        slot["aspect_frame"].set_vexpand(False)
        slot["aspect_frame"].set_halign(Gtk.Align.CENTER)
        slot["aspect_frame"].set_valign(Gtk.Align.CENTER)
        slot["pane"].set_hexpand(True)
        slot["pane"].set_vexpand(True)
        self.camera_scroll.set_visible(False)
        self.camera_area.add_overlay(slot["aspect_frame"])
        self.maximized_slot = index
        self._fit_maximized_slot()
        state = self.streams[index]
        if vendors.supports(state["device"], "streams") and not state["playback"]:
            desired = self._desired_stream(index)
            if desired != state["device"]["stream"]:
                self._start_preview(index, state["base_device"], state["credentials"],
                                    stream_override=desired)

    def _restore_maximized_slot(self, restart_stream=False):
        index = getattr(self, "maximized_slot", None)
        if index is None:
            return
        slot = self.video_slots[index]
        self.camera_area.remove_overlay(slot["aspect_frame"])
        slot["aspect_frame"].set_size_request(-1, -1)
        slot["aspect_frame"].set_hexpand(True)
        slot["aspect_frame"].set_vexpand(True)
        slot["aspect_frame"].set_halign(Gtk.Align.FILL)
        slot["aspect_frame"].set_valign(Gtk.Align.FILL)
        slot["pane"].set_vexpand(True)
        col, row, colspan, rowspan = self._current_cells()[index]
        self.camera_grid.attach(slot["aspect_frame"], col, row, colspan, rowspan)
        self.camera_scroll.set_visible(True)
        self.maximized_slot = None
        state = self.streams.get(index)
        if (restart_stream and state and vendors.supports(state["device"], "streams")
                and not state["playback"]):
            desired = self._desired_stream(index)
            if desired != state["device"]["stream"]:
                self._start_preview(index, state["base_device"], state["credentials"],
                                    stream_override=desired)

    def _fit_maximized_slot(self, *_args):
        index = getattr(self, "maximized_slot", None)
        if index is None or index >= len(self.video_slots):
            return
        width = self.camera_area.get_width()
        height = self.camera_area.get_height()
        if width <= 0 or height <= 0:
            return
        slot = self.video_slots[index]
        aspect_ratio = slot["aspect_ratio"]
        fitted_width = min(width, int(height * aspect_ratio))
        fitted_height = int(fitted_width / aspect_ratio)
        if fitted_width > 0 and fitted_height > 0:
            slot["aspect_frame"].set_size_request(fitted_width, fitted_height)

    def _refresh_thumbnail_streams(self):
        for index, state in list(self.streams.items()):
            if not vendors.supports(state["device"], "streams") or state["playback"]:
                continue
            desired_stream = self._desired_stream(index)
            if state["device"]["stream"] != desired_stream:
                self._start_preview(index, state["base_device"], state["credentials"],
                                    stream_override=desired_stream)

    def _select_slot(self, index):
        if not self.video_slots or index >= len(self.video_slots):
            return
        for slot in self.video_slots:
            slot["pane"].remove_css_class("selected")
        changed = getattr(self, "selected_slot", None) != index
        self.selected_slot = index
        self.video_slots[index]["pane"].add_css_class("selected")
        self._update_stream_count()
        if changed and hasattr(self, "timeline"):
            self._load_timeline_segments()
        return True

    def _show_slot_menu(self, index, pane, x, y):
        self._select_slot(index)
        popover = Gtk.Popover()
        popover.set_parent(pane)
        popover.set_pointing_to(W.point_rect(x, y))
        actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        options = (("Снимок", self.capture_selected), ("Запись начать/остановить", self.toggle_recording),
                   ("Найти записи камеры", lambda: self._open_archive_for_device(
                       self.streams[index]["device"] if index in self.streams else None)),
                   ("Мгновенный повтор · 30 с", lambda: self.instant_playback(30)),
                   ("Мгновенный повтор · 5 мин", lambda: self.instant_playback(300)),
                   ("Цифровой зум +", lambda: self._digital_zoom(index, -1)),
                   ("Цифровой зум −", lambda: self._digital_zoom(index, 1)),
                   ("Сбросить цифровой зум", lambda: self._reset_digital_zoom(index)),
                   ("Поток · основной", lambda: self.set_selected_stream("main")),
                   ("Поток · дополнительный", lambda: self.set_selected_stream("sub")),
                   ("Поток · третий", lambda: self.set_selected_stream("third")),
                   ("Сведения о камере", self.show_selected_stream_info),
                   ("Остановить камеру", lambda: self._stop_stream(index)))
        for title, callback in options:
            button = Gtk.Button(label=title)
            button.set_has_frame(False)
            button.connect("clicked", lambda _b, cb=callback, menu=popover: (menu.popdown(), cb()))
            actions.append(button)
        popover.set_child(actions)
        popover.connect("closed", lambda menu: menu.unparent())
        popover.popup()

    def _show_camera_menu(self, device, widget, x, y):
        popover = Gtk.Popover()
        popover.set_parent(widget)
        popover.set_pointing_to(W.point_rect(x, y))
        actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        mode = getattr(self, "stream_mode", layouts.STREAM_AUTO)

        def mark(title, value):
            return ("✓ " if mode == value else "    ") + title

        options = (
            ("Живой просмотр", lambda: self.open_live_dialog(device)),
            ("Открыть в выбранном окне", lambda: self.open_live_dialog(device, self.selected_slot)),
            ("Изменить название камеры", lambda: self.rename_camera_dialog(device)),
            ("Состояние камеры", lambda: self.show_camera_status(device)),
            ("Удалённая настройка (веб-интерфейс)", lambda: self.open_remote_configuration(device)),
            ("Синхронизировать время", lambda: self.sync_device_time(device)),
            ("Найти записи камеры", lambda: self._open_archive_for_device(device)),
            ("Резервная запись на ПК…", lambda: self.open_system("devices", f"recording:{device['id']}")),
            (mark("Поток: основной", layouts.STREAM_MAIN), lambda: self._set_stream_mode(layouts.STREAM_MAIN)),
            (mark("Поток: дополнительный", layouts.STREAM_SUB), lambda: self._set_stream_mode(layouts.STREAM_SUB)),
            (mark("Поток: третий", layouts.STREAM_THIRD), lambda: self._set_stream_mode(layouts.STREAM_THIRD)),
            (mark("Поток: автоматически", layouts.STREAM_AUTO), lambda: self._set_stream_mode(layouts.STREAM_AUTO)),
        )
        for title, callback in options:
            button = Gtk.Button(label=title)
            button.set_has_frame(False)
            button.set_halign(Gtk.Align.START)
            button.connect("clicked", lambda _button, cb=callback, menu=popover:
                           (menu.popdown(), cb()))
            actions.append(button)
        popover.set_child(actions)
        popover.connect("closed", lambda menu: menu.unparent())
        popover.popup()

    def rename_camera_dialog(self, device):
        def rename(name):
            with database() as db:
                db.execute("UPDATE devices SET name=? WHERE id=?", (name[:120], device["id"]))
            self.refresh()
        self._ask_text("Название камеры", device["name"], rename)

    def show_camera_status(self, device):
        def check(camera, credentials):
            threading.Thread(target=self._camera_status_worker, args=(camera, credentials), daemon=True).start()
        if not vendors.supports(device, "status"):
            self.notify(f"{device['name']}\n" + vendors.unsupported_text(device, "Проверка состояния"))
            return
        self._credentials_dialog("Состояние · " + device["name"], device, check)

    def _camera_status_worker(self, device, credentials):
        started = time.monotonic()
        try:
            info = self.device_api_info(device, credentials)
            elapsed = int((time.monotonic() - started) * 1000)
            lines = [f"{device['name']}: в сети ({elapsed} мс)"]
            for key, title in (("deviceName", "Имя"), ("model", "Модель"), ("serialNumber", "Серийный номер")):
                if info.get(key):
                    lines.append(f"{title}: {info[key]}")
            message = "\n".join(lines)
        except urllib.error.HTTPError as exc:
            message = f"{device['name']}: устройство ответило HTTP {exc.code}"
        except (urllib.error.URLError, OSError, ET.ParseError, RuntimeError) as exc:
            message = f"{device['name']}: недоступно ({getattr(exc, 'reason', exc)})"
        GLib.idle_add(self.notify, message)

    def open_remote_configuration(self, device):
        scheme = "https" if int(device.get("http_port", 80)) == 443 else "http"
        uri = f"{scheme}://{device['host']}:{device.get('http_port', 80)}/"
        try:
            Gtk.show_uri(self, uri, Gdk.CURRENT_TIME)
        except Exception as exc:
            self.notify(f"Не удалось открыть {uri}: {exc}")

    def sync_device_time(self, device):
        if not vendors.supports(device, "time"):
            self.notify(vendors.unsupported_text(device, "Синхронизация времени"))
            return
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.CANCEL,
            text=f"Установить на устройстве «{device['host']}» время этого компьютера?")
        dialog.add_button("Синхронизировать", Gtk.ResponseType.ACCEPT)

        def response(dlg, result):
            dlg.close()
            if result != Gtk.ResponseType.ACCEPT:
                return

            def go(camera, credentials):
                threading.Thread(target=self._sync_time_worker, args=(camera, credentials), daemon=True).start()
            self._credentials_dialog("Синхронизация времени · " + device["name"], device, go)

        dialog.connect("response", response)
        dialog.present()

    def _sync_time_worker(self, device, credentials):
        try:
            if vendors.is_dahua(device):
                dahua.sync_time(device, credentials, datetime.now(timezone.utc))
            else:
                self._isapi_request(device, credentials, "/ISAPI/System/time", method="PUT",
                                    body=build_time_xml(datetime.now(timezone.utc)))
            message = f"Время на {device['host']} синхронизировано"
        except urllib.error.HTTPError as exc:
            message = f"Устройство отклонило синхронизацию времени (HTTP {exc.code})"
        except (urllib.error.URLError, OSError, RuntimeError) as exc:
            message = f"Не удалось связаться с устройством: {getattr(exc, 'reason', exc)}"
        GLib.idle_add(self.notify, message)

    def set_selected_stream(self, stream_type):
        state = self.streams.get(self.selected_slot)
        if not state:
            self.notify("Выберите окно с активной камерой")
            return
        if not vendors.supports(state["device"], "streams"):
            self.notify(vendors.unsupported_text(state["device"], "Переключение потока"))
            return
        self._start_preview(self.selected_slot, state["base_device"], state["credentials"],
                            stream_override=stream_type)

    def show_selected_stream_info(self):
        state = self.streams.get(self.selected_slot)
        if not state:
            self.notify("Выберите окно с активной камерой")
            return
        device = state["device"]
        self.notify(f"{device['name']}\n{device['host']} · канал {device['channel']}\n"
                    f"Поток: {'дополнительный' if device.get('stream') == 'sub' else 'основной'}\n"
                    f"Адрес RTSP: {device['host']}:{device['rtsp_port']}\n"
                    f"Декодер: {decoding.decoder_title(decoding.pipeline_decoder(state['pipeline']))}")

    def active_decoders(self):
        """[(номер окна, имя камеры, декодер)] для открытых окон видео."""
        return [(slot + 1, state["device"].get("name", ""), decoding.pipeline_decoder(state["pipeline"]))
                for slot, state in sorted(self.streams.items())]

    def apply_decoding(self, restart=True):
        """Применить настройку декодирования; живые окна переоткрываются, чтобы взять новый декодер."""
        self.decoding_backend, self.decoding_status = decoding.apply()
        restarted = 0
        if restart:
            for slot, state in list(self.streams.items()):
                if state.get("playback") or state.get("cloud"):
                    continue
                try:
                    self._start_preview(slot, state["base_device"], state["credentials"],
                                        stream_override=state["device"].get("stream"))
                    restarted += 1
                except Exception as exc:
                    self.notify(str(exc), error=True)
        return restarted

    def _digital_zoom(self, slot, direction):
        state = self.streams.get(slot)
        if not state:
            return True
        current = state.get("digital_zoom", 1.0)
        state["digital_zoom"] = min(8.0, current * 1.2) if direction < 0 else max(1.0, current / 1.2)
        return True

    def _digital_zoom_region(self, slot, x, y, dx, dy, width, height):
        state = self.streams.get(slot)
        if not state or width <= 0 or height <= 0 or abs(dx) < 8 or abs(dy) < 8:
            return
        left, right = sorted((x, x + dx)); top, bottom = sorted((y, y + dy))
        fraction = max(0.125, min(1.0, min((right - left) / width, (bottom - top) / height)))
        state["digital_zoom"] = min(8.0, 1.0 / fraction)
        state["digital_x"] = max(0.0, min(1.0, (left + right) / (2 * width)))
        state["digital_y"] = max(0.0, min(1.0, (top + bottom) / (2 * height)))

    def _reset_digital_zoom(self, slot):
        state = self.streams.get(slot)
        if state:
            state["digital_zoom"] = 1.0
            state["digital_x"] = state["digital_y"] = 0.5

    def _drop_camera(self, _target, value, _x, _y, destination):
        if not isinstance(value, str):
            return False
        parts = value.split(":")
        if len(parts) == 2 and parts[0] == "camera":
            try:
                device_id = int(parts[1])
            except ValueError:
                return False
            device = next((item for item in self.devices if item["id"] == device_id), None)
            if not device:
                self.notify("Камера больше не находится в каталоге")
                return False
            self._select_slot(destination)
            self.open_live_dialog(device, destination)
            return True
        if parts[0] == "door" and len(parts) == 3 and hasattr(self, "slot_resources"):
            self._place_resource(destination, {"kind": "door", "device_id": int(parts[1]), "door": int(parts[2])})
            self._mark_view_dirty()
            return True
        if parts[0] == "web" and len(parts) == 2 and hasattr(self, "slot_resources"):
            import sentinel_views
            page = next((p for p in sentinel_views.load_web_pages() if p["id"] == int(parts[1])), None)
            if page:
                self._place_resource(destination, {"kind": "web", "url": page["url"], "name": page["name"]})
                self._mark_view_dirty()
            return page is not None
        if len(parts) != 3 or parts[0] != "slot":
            return False
        try:
            source_window, source = int(parts[1]), int(parts[2])
        except ValueError:
            return False
        if source_window != id(self) or source == destination:
            return False
        self._move_camera_slot(source, destination)
        return True

    def _move_camera_slot(self, source, destination):
        if source < 0 or destination < 0 or source >= self.layout_count or destination >= self.layout_count:
            return
        source_state = self.streams.get(source)
        target_state = self.streams.get(destination)
        if not source_state:
            return
        source_camera = (source_state["base_device"], source_state["credentials"])
        target_camera = (target_state["base_device"], target_state["credentials"]) if target_state else None
        if hasattr(self, "camera_mapping"):
            self.camera_mapping[source], self.camera_mapping[destination] = self.camera_mapping[destination], self.camera_mapping[source]
            self._save_camera_mapping()
        self._stop_stream(source)
        if target_state:
            self._stop_stream(destination)
        place = self._place_camera if getattr(self, "grid_context", "live") == "playback" else self._start_preview
        try:
            if target_camera:
                place(source, *target_camera)
            place(destination, *source_camera)
        except Exception as exc:
            self.notify(f"Не удалось переместить камеру: {exc}")

    def _save_camera_mapping(self):
        saved_window_id = getattr(self, "saved_window_id", None)
        if saved_window_id:
            with database() as db:
                db.execute("UPDATE saved_windows SET mapping=? WHERE id=?",
                           (json.dumps(self.camera_mapping), saved_window_id))

    def _clear_box(self, box):
        child = box.get_first_child()
        while child:
            following = child.get_next_sibling()
            box.remove(child)
            child = following
