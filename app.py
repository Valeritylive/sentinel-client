#!/usr/bin/env python3
"""Sentinel PRO: native GTK 4 Linux security management center."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import threading
from datetime import datetime, timedelta
from pathlib import Path

import os
import sys

# Своя тёмная тема важнее темы рабочего стола (Breeze в KDE и т.п.): с чужой
# темой подписи кнопок и списков становятся тёмными на тёмном фоне.
if not os.environ.get("SENTINEL_KEEP_GTK_THEME"):
    os.environ["GTK_THEME"] = "Adwaita:dark"

try:
    import gi
except ImportError as exc:
    raise SystemExit(
        "Не найден PyGObject. Установите python3-gi и GTK 4 согласно README.md."
    ) from exc

require_version = getattr(gi, "require_version", None)
if not callable(require_version):
    raise SystemExit(
        "Загружен несовместимый пакет gi вместо PyGObject. "
        "Установите системный пакет python3-gi."
    )
require_version("Gtk", "4.0")
require_version("Gdk", "4.0")
require_version("Gst", "1.0")
try:
    from gi.repository import Gdk, GLib, GObject, Gst, Gtk
except ImportError as exc:
    raise SystemExit(
        "Не найдены GTK 4/GStreamer introspection bindings. "
        "Установите gir1.2-gtk-4.0 и gir1.2-gstreamer-1.0."
    ) from exc


def _no_display_message() -> str:
    lines = [
        "Sentinel PRO: нет доступа к графическому экрану, окно открыть нельзя.",
        f"  DISPLAY={os.environ.get('DISPLAY', '')!r}  WAYLAND_DISPLAY={os.environ.get('WAYLAND_DISPLAY', '')!r}",
        "Запускайте программу из своего графического сеанса (меню приложений или терминал",
        "этого же пользователя), а не по SSH и не из консоли без рабочего стола.",
    ]
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        lines += [
            "Программа запущена от root (sudo/su): у root нет доступа к экрану вашего сеанса.",
            "Запустите её от обычного пользователя, права root ей не нужны.",
        ]
    return "\n".join(lines)


# PyGObject инициализирует GTK при импорте; без экрана дальше будет
# невнятный RuntimeError в конструкторе окна, поэтому выходим с понятным текстом.
if Gdk.Display.get_default() is None:
    print(_no_display_message(), file=sys.stderr)
    raise SystemExit(1)

import sentinel_widgets as W
from sentinel_mainwin import MainWindowMixin
from sentinel_services import ServicesMixin
from sentinel_tilebar import TileBarMixin
from sentinel_board import BoardMixin
from sentinel_viewshare import ViewShareMixin
from sentinel_alarmmap import AlarmMapMixin
from sentinel_accesscenter import AccessCenterMixin
from sentinel_ops_ui import OpsMixin
from sentinel_wall_ui import WallEvidenceMixin
from sentinel_groups_ui import GroupsMixin
from sentinel_access_ui import AccessLogMixin
from sentinel_archive_ui import ArchiveMixin
from sentinel_device_add_ui import DeviceAddMixin
from sentinel_grid_ui import VideoGridMixin
from sentinel_connect_ui import ConnectMixin
from sentinel_ptz_ui import PtzMixin
from sentinel_stream_ui import StreamMixin
import sentinel_vendors as vendors
import sentinel_decoding as decoding
from sentinel_protocols import parse_device_time, set_allow_insecure_basic
from sentinel_storage import (
    load_groups,
    CredentialStoreError,
    database,
    load_devices,
    load_saved_credentials,
    migrate_legacy_credentials,
    save_credentials,
)

from sentinel_common import APP_ID, make_label, stylesheet
Gst.init(None)
# Имя программы = id приложения: по нему оболочка сопоставляет окно с ярлыком
# (WM_CLASS в X11, app_id в Wayland). Иначе при запуске из меню рабочий стол
# ждёт «своё» окно до таймаута, и запуск выглядит очень долгим.
GLib.set_prgname(APP_ID)
GLib.set_application_name("Sentinel PRO")


class SentinelWindow(GroupsMixin, AccessLogMixin, ArchiveMixin, DeviceAddMixin, VideoGridMixin, ConnectMixin, PtzMixin, StreamMixin, BoardMixin, ViewShareMixin, AlarmMapMixin, AccessCenterMixin, OpsMixin, WallEvidenceMixin, MainWindowMixin, ServicesMixin, TileBarMixin, Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Sentinel PRO — центр управления безопасностью")
        self.set_resizable(True)
        self.set_default_size(*self._initial_window_size(1440, 900))
        self.devices = load_devices()
        self.session_credentials = {}
        self.last_view_credentials = None
        self.capture_folder = Path.home() / "Pictures" / "Sentinel"
        self.record_folder = Path.home() / "Videos" / "Sentinel"
        with database() as db:
            settings = {row["key"]: row["value"] for row in db.execute("SELECT key,value FROM app_settings")}
        self.capture_folder = Path(settings.get("capture_folder", str(self.capture_folder))).expanduser()
        self.record_folder = Path(settings.get("record_folder", str(self.record_folder))).expanduser()
        self.allow_insecure_basic = settings.get("allow_insecure_basic") == "1"
        set_allow_insecure_basic(self.allow_insecure_basic)
        self.streams = {}
        self.decoding_backend, self.decoding_status = decoding.apply()
        self.maximized_slot = None
        self.monitor_windows = []
        self.monitor_sequence = 0
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_vexpand(True)
        self.stack.set_hexpand(True)
        self.stack.set_vhomogeneous(False)
        self.nav_buttons = {}
        self.toast_message = None
        self.alarm_stop = threading.Event()
        self.alarm_response = None
        self.alarm_thread = None
        self.alarm_events = []
        self._closing = False
        self.auto_switch_source = 0
        self.auto_switch_index = 0
        self.auto_switch_interval = 10
        self.camera_page = 0
        stylesheet()
        self._build_window()
        self._start_services()
        self.refresh()
        GLib.timeout_add(1600, self._update_stream_count)
        GLib.idle_add(self._migrate_credentials_before_restore)

    @staticmethod
    def _initial_window_size(max_width, max_height, monitor_index=0):
        display = Gdk.Display.get_default()
        monitors = display.get_monitors() if display else None
        monitor = None
        if monitors and monitors.get_n_items():
            index = monitor_index if monitor_index < monitors.get_n_items() else 0
            monitor = monitors.get_item(index)
        geometry = monitor.get_geometry() if monitor else None
        if not geometry:
            return min(max_width, 1280), min(max_height, 800)
        width = min(geometry.width, max(480, int(geometry.width * 0.9)), max_width)
        height = min(geometry.height, max(360, int(geometry.height * 0.9)), max_height)
        return width, height

    def _status_bar(self):
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        bar.add_css_class("statusbar")
        self.status_alarm = Gtk.Label(label="⚑ 0")
        self.status_devices = Gtk.Label(label="Устройств: 0")
        self.status_streams = Gtk.Label(label="Потоков: 0")
        self.status_clock = Gtk.Label(label="")
        for label in (self.status_alarm, self.status_devices, self.status_streams):
            bar.append(label)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        bar.append(spacer)
        bar.append(self.status_clock)
        self._tick_clock()
        return bar

    def _tick_clock(self):
        if getattr(self, "_closing", False):
            return False
        self.status_clock.set_text(datetime.now().strftime("%d.%m.%Y  %H:%M:%S"))
        return True

    def _update_status_bar(self):
        if not hasattr(self, "status_devices"):
            return
        own = len(self._all_grid_states()) if hasattr(self, "_all_grid_states") else len(self.streams)
        streams = own + sum(len(w.streams) for w in getattr(self, "monitor_windows", []))
        try:
            import sentinel_alarms
            events = sentinel_alarms.unacknowledged_count()
        except Exception:
            events = len(getattr(self, "alarm_events", []))
        self.status_devices.set_text(f"Устройств: {len(getattr(self, 'devices', []))}")
        self.status_streams.set_text(f"Потоков: {streams}")
        self.status_alarm.set_text(f"⚑ {events}")
        if events:
            self.status_alarm.add_css_class("status-alarm")
        else:
            self.status_alarm.remove_css_class("status-alarm")

    def _page(self, eyebrow, title, subtitle, action=None):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        outer.set_margin_top(18)
        outer.set_margin_bottom(16)
        outer.set_margin_start(18)
        outer.set_margin_end(18)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        titles.append(make_label(eyebrow, "eyebrow"))
        titles.append(make_label(title, "page-title"))
        titles.append(make_label(subtitle, "muted"))
        top.append(titles)
        if action:
            action.set_halign(Gtk.Align.END)
            action.set_valign(Gtk.Align.CENTER)
            action.set_hexpand(True)
            top.append(action)
        outer.append(top)
        return outer

    def _set_record_button_label(self, label):
        if hasattr(self, "record_button"):
            if getattr(self, "compact_record_button", False):
                self.record_button.set_label("■" if label.startswith("■") else "●")
            else:
                self.record_button.set_label(label)

    def _stat(self, label, number, caption):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        box.add_css_class("stat-card")
        box.append(make_label(label, "stat-label"))
        number.add_css_class("stat-number")
        box.append(number)
        box.append(make_label(caption, "muted"))
        return box

    def _button(self, text, callback, primary=False):
        button = Gtk.Button(label=text)
        if primary:
            button.add_css_class("suggested-action")
        button.connect("clicked", lambda *_: callback())
        return button

    def _audio_control_menu(self):
        button = Gtk.MenuButton(label="🔇 Звук")
        popover = Gtk.Popover()
        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                           margin_top=10, margin_bottom=10, margin_start=12, margin_end=12)
        controls.append(make_label("Громкость выбранной камеры", "muted"))
        volume = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.05)
        volume.set_value(1.0)
        volume.set_draw_value(False)
        volume.set_size_request(180, -1)
        volume.connect("value-changed", self._set_selected_volume)
        controls.append(volume)
        mute = Gtk.Button(label="Включить / выключить звук")
        mute.connect("clicked", lambda *_: self.toggle_audio())
        controls.append(mute)
        popover.set_child(controls)
        button.set_popover(popover)
        return button

    def _set_selected_volume(self, scale):
        state = self.streams.get(getattr(self, "selected_slot", -1))
        if not state:
            return
        volume = scale.get_value()
        state["volume"] = volume
        state["pipeline"].set_property("volume", volume)
        if volume > 0 and not state.get("audio_enabled", False):
            state["audio_enabled"] = True
            state["pipeline"].set_property("mute", False)
            if hasattr(self, "audio_button"):
                self.audio_button.set_label("🔊" if getattr(self, "compact_audio_button", False) else "🔊 Звук")

    def _emap_page(self):
        page = self._page("КАРТА ОБЪЕКТА", "E-map", "План объекта или онлайн-карта с точками камер",
                          self._button("＋ Добавить карту", self.add_map, primary=True))
        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.map_choice = Gtk.DropDown.new_from_strings([])
        self.map_choice.set_hexpand(True)
        self.map_choice.connect("notify::selected", lambda *_: self._render_map())
        controls.append(make_label("Карта"))
        controls.append(self.map_choice)
        controls.append(self._button("＋ Точка", self.add_map_hotspot))
        controls.append(self._button("🛡 Охрана точек карты", self._map_arming_menu))
        controls.append(self._button("Свойства карты", self.edit_map))
        controls.append(self._button("Удалить карту", self.delete_map))
        page.append(controls)
        page.append(self._map_geo_bar())
        self.map_status = make_label("Добавьте план объекта или онлайн-карту, затем разместите точки камер.", "muted")
        page.append(self.map_status)
        self.map_canvas = Gtk.Overlay()
        self.map_canvas.set_hexpand(True)
        self.map_canvas.set_vexpand(True)
        self.map_canvas.set_overflow(Gtk.Overflow.HIDDEN)
        self.map_canvas.add_css_class("section-card")
        self.map_picture = Gtk.Picture()
        self.map_picture.set_can_shrink(True)
        self.map_picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.map_canvas.set_child(self.map_picture)
        self.map_points = Gtk.Fixed()
        self.map_points.set_hexpand(True)
        self.map_points.set_vexpand(True)
        self.map_canvas.add_overlay(self.map_points)
        self.map_attribution = make_label("", "map-attribution")
        self.map_attribution.set_halign(Gtk.Align.END)
        self.map_attribution.set_valign(Gtk.Align.END)
        self.map_attribution.set_can_target(False)
        self.map_attribution.set_visible(False)
        self.map_canvas.add_overlay(self.map_attribution)
        self._install_map_gestures()
        page.append(self.map_canvas)
        return page

    def _refresh_maps(self):
        if not hasattr(self, "map_choice"):
            return
        with database() as db:
            self.maps = [dict(row) for row in db.execute("SELECT * FROM maps ORDER BY name")]
        self._update_dashboard(update_maps=True)
        self._fill_left_maps()
        self.map_choice.set_model(Gtk.StringList.new([item["name"] for item in self.maps]))
        if self.maps:
            self.map_choice.set_selected(min(self.map_choice.get_selected(), len(self.maps) - 1))
        self._render_map()

    def _map_arming_menu(self, *_args):
        selected = self.map_choice.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION or selected >= len(getattr(self, "maps", [])):
            return
        ids = sorted({p["device_id"] for p in self._map_hotspots(self.maps[selected]["id"])})
        items = self.arming_menu_items(ids, f"карта «{self.maps[selected]['name']}»")
        if not items:
            self.notify("На карте нет точек или нет прав на постановку на охрану")
            return
        W.popover_menu(self.map_choice, items)

    def _field(self, grid, title, widget, row):
        label = make_label(title, "muted")
        grid.attach(label, 0, row, 1, 1)
        grid.attach(widget, 1, row, 1, 1)
        widget.set_hexpand(True)

    def refresh(self, *_args):
        self.devices = load_devices()
        self.groups = load_groups()
        self._fill_resource_list()
        self._render_groups()
        self._refresh_archive_choices()
        self._fill_custom_view_list()
        self._fill_left_maps()
        self._fill_web_pages()
        self._update_dashboard(update_maps=True)
        self._update_stream_count()
        system = getattr(self, "system_window", None)
        if system is not None and system.get_visible():
            system.refresh_devices()

    def _open_alarm_video(self, event):
        device = next((item for item in self.devices
                       if item["id"] == event.get("device_id")), None)
        if not device:
            self.notify("Устройство события больше не находится в каталоге")
            return
        if not vendors.supports(device, "playback"):
            self.notify(vendors.unsupported_text(device, "Архив тревоги"))
            return
        try:
            event_time = parse_device_time(event["time"])
        except (KeyError, TypeError, ValueError) as exc:
            self.notify(f"Не удалось определить время события: {exc}")
            return
        start = (event_time - timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M:%S")
        end = (event_time + timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M:%S")
        playback = (start, end)
        slot = self.selected_slot
        self._show_module("overview")

        def play(camera, credentials):
            self.session_credentials[camera["id"]] = dict(credentials)
            self._start_preview(slot, camera, credentials, playback)

        credentials = self.session_credentials.get(device["id"])
        if credentials:
            try:
                play(device, credentials)
            except Exception as exc:
                self.notify(f"Не удалось открыть видео события: {exc}")
            return
        self._credentials_dialog("Видео события · " + device["name"], device, play)

    def _on_close(self, *_args):
        self._closing = True
        self._stop_services()
        self.alarm_stop.set()
        if getattr(self, "archive_playback_source", 0):
            GLib.source_remove(self.archive_playback_source)
            self.archive_playback_source = 0
        if getattr(self, "archive_seek_source", 0):
            GLib.source_remove(self.archive_seek_source)
            self.archive_seek_source = 0
        if self.alarm_response:
            try:
                self.alarm_response.close()
            except Exception:
                pass
        self.stop_talk()
        self.stop_all_streams()
        for saved in getattr(self, "grid_contexts", {}).values():   # скрытая сетка просмотра/воспроизведения
            for state in list((saved.get("streams") or {}).values()):
                try:
                    state["pipeline"].set_state(Gst.State.NULL)
                    if state.get("cloud"):
                        state["cloud"].stop()
                except Exception:
                    pass
        for window in list(self.monitor_windows):
            window.close()
        self.session_credentials.clear()
        self.last_view_credentials = None
        return False

    def _migrate_credentials_before_restore(self):
        threading.Thread(target=self._migrate_credentials_worker, daemon=True).start()
        return GLib.SOURCE_REMOVE

    def _migrate_credentials_worker(self):
        try:
            migrated = migrate_legacy_credentials()
            error = None
        except (CredentialStoreError, sqlite3.Error) as exc:
            migrated = 0
            error = str(exc)
        found = self._prefetch_credentials() if error is None else {}
        GLib.idle_add(self._finish_credential_migration, migrated, error, found)

    @staticmethod
    def _prefetch_credentials():
        """Read saved passwords on a worker thread so later lookups hit the in-memory cache.

        ``secret-tool`` can block for seconds (a locked keyring shows an unlock dialog), which
        must never happen on the GTK main thread.
        """
        found, by_endpoint = {}, {}
        try:
            for device in load_devices():
                key = (device["host"], int(device.get("http_port", 80)))
                if key not in by_endpoint:
                    by_endpoint[key] = load_saved_credentials(device)
                if by_endpoint[key]:
                    found[device["id"]] = dict(by_endpoint[key])
        except (CredentialStoreError, OSError, RuntimeError, sqlite3.Error, subprocess.TimeoutExpired):
            pass  # keyring unavailable: fall back to on-demand lookup / the credentials dialog
        return found

    def _finish_credential_migration(self, migrated, error, found=None):
        if self._closing:
            return GLib.SOURCE_REMOVE
        for device_id, credentials in (found or {}).items():
            self.session_credentials.setdefault(device_id, credentials)
        if error:
            self.notify(
                "Не удалось перенести пароли в системное хранилище; старые записи SQLite "
                f"не удалены. Проверьте Secret Service: {error}"
            )
        elif migrated:
            self.notify(f"Безопасно перенесено паролей устройств: {migrated}")
        self.restore_saved_windows()
        self.sync_event_subscriptions()
        self._start_patrol_timer()
        self._recorder_tick()
        self.check_all_devices(quiet=True)
        return GLib.SOURCE_REMOVE

    def open_view_window(self):
        self.devices = load_devices()
        if not self.devices:
            self.notify("Сначала добавьте камеры в раздел «Устройства»")
            return
        dialog = Gtk.Dialog(title="Новое окно просмотра", transient_for=self, modal=True)
        dialog.set_resizable(True)
        dialog.set_default_size(*self._initial_window_size(520, 340))
        dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
        dialog.add_button("Создать окно", Gtk.ResponseType.ACCEPT)
        dialog.get_widget_for_response(Gtk.ResponseType.ACCEPT).add_css_class("suggested-action")
        form = Gtk.Grid(column_spacing=12, row_spacing=10)
        form.set_margin_top(18)
        form.set_margin_bottom(18)
        form.set_margin_start(18)
        form.set_margin_end(18)
        saved_login = self.last_view_credentials or {}
        username = Gtk.Entry(text=saved_login.get("username", ""), placeholder_text="Имя пользователя камер")
        password = Gtk.PasswordEntry(show_peek_icon=True, placeholder_text="Пароль")
        if saved_login.get("password"):
            password.set_text(saved_login["password"])
        substream = Gtk.CheckButton(label="Использовать дополнительный поток (рекомендуется для больших сеток)")
        substream.set_active(True)
        display = Gdk.Display.get_default()
        monitors = display.get_monitors() if display else None
        monitor_count = monitors.get_n_items() if monitors else 1
        monitor_names = [f"Экран {i + 1}" for i in range(max(1, monitor_count))]
        monitor_choice = Gtk.DropDown.new_from_strings(monitor_names)
        occupied = {window.monitor_index for window in self.monitor_windows}
        monitor_choice.set_selected(next((i for i in range(max(1, monitor_count)) if i not in occupied), 0))
        camera_capacity = Gtk.SpinButton.new_with_range(1, 64, 1)
        camera_capacity.set_value(16)
        window_name = Gtk.Entry(text=f"Окно просмотра {self.monitor_sequence + 1}", placeholder_text="Название окна")
        start_camera = Gtk.DropDown.new_from_strings([
            f"{i + 1}. {d['name']} · {d['host']} CH {d['channel']}" for i, d in enumerate(self.devices)])
        start_camera.set_enable_search(True)
        open_fullscreen = Gtk.CheckButton(label="Открыть в полноэкранном режиме на выбранном экране")
        open_fullscreen.set_active(True)
        self._field(form, "Название окна", window_name, 0)
        self._field(form, "Камер в окне", camera_capacity, 1)
        self._field(form, "Начать с камеры", start_camera, 2)
        self._field(form, "Экран", monitor_choice, 3)
        self._field(form, "Имя пользователя", username, 4)
        self._field(form, "Пароль", password, 5)
        form.attach(substream, 0, 6, 2, 1)
        form.attach(open_fullscreen, 0, 7, 2, 1)
        note = make_label(f"Создаётся только одно окно. Доступно экранов: {monitor_count}. При оконном режиме окно можно перетащить вручную.", "muted")
        note.set_wrap(True)
        form.attach(note, 0, 8, 2, 1)
        dialog.get_content_area().append(form)

        def response(dlg, result):
            if result != Gtk.ResponseType.ACCEPT:
                dlg.close()
                return
            creds = {"username": username.get_text().strip(), "password": password.get_text()}
            name = window_name.get_text().strip()
            if not creds["username"]:
                self.notify("Введите имя пользователя камеры")
                return
            if not name:
                self.notify("Введите название окна")
                return
            self.last_view_credentials = dict(creds)
            capacity = camera_capacity.get_value_as_int()
            start_index = start_camera.get_selected()
            if start_index == Gtk.INVALID_LIST_POSITION:
                self.notify("Выберите начальную камеру")
                return
            batch = self.devices[start_index:start_index + capacity]
            if not batch:
                self.notify("В выбранном диапазоне нет камер")
                return
            screen_index = monitor_choice.get_selected()
            target_monitor = monitors.get_item(screen_index) if monitors and screen_index < monitor_count else None
            mapping = [device["id"] for device in batch] + [None] * (capacity - len(batch))
            try:
                with database() as db:
                    cursor = db.execute("""INSERT INTO saved_windows
                        (name,capacity,screen_index,mapping,use_substream,fullscreen)
                        VALUES (?,?,?,?,?,?)""",
                        (name, capacity, screen_index, json.dumps(mapping), int(substream.get_active()), int(open_fullscreen.get_active())))
                    saved_window_id = cursor.lastrowid
            except sqlite3.IntegrityError:
                self.notify("Окно с таким названием уже сохранено")
                return
            self.monitor_sequence += 1
            window = MonitorWindow(self, self.monitor_sequence, name, monitor_count, capacity, screen_index, saved_window_id)
            self.monitor_windows.append(window)
            window.present()
            if open_fullscreen.get_active() and target_monitor and hasattr(window, "fullscreen_on_monitor"):
                window.fullscreen_on_monitor(target_monitor)
            window.start_assignments(list(enumerate(batch)), creds, substream.get_active())
            dlg.close()
        dialog.connect("response", response)
        dialog.present()

    def restore_saved_windows(self):
        with database() as db:
            saved = [dict(row) for row in db.execute("SELECT * FROM saved_windows ORDER BY id")]
        if not saved:
            return GLib.SOURCE_REMOVE
        self.devices = load_devices()
        devices_by_id = {device["id"]: device for device in self.devices}
        missing_credentials = {}
        credentials_cache = {}
        for row in saved:
            try:
                mapping = json.loads(row["mapping"])
            except (TypeError, json.JSONDecodeError):
                mapping = []
            for device_id in mapping[:row["capacity"]]:
                device = devices_by_id.get(device_id)
                if not device or device_id in self.session_credentials:
                    continue
                try:
                    key = (device["host"], int(device.get("http_port", 80)))
                    credentials = credentials_cache.get(key)
                    if credentials is None:
                        credentials = load_saved_credentials(device)
                        if credentials:
                            credentials_cache[key] = credentials
                except (CredentialStoreError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                    self.notify(str(exc))
                    credentials = None
                if credentials:
                    self.session_credentials[device_id] = dict(credentials)
                else:
                    missing_credentials[device_id] = device
        dialog = Gtk.Dialog(title="Восстановление окон просмотра", transient_for=self, modal=True)
        dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
        dialog.add_button("Восстановить", Gtk.ResponseType.ACCEPT)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        content.set_margin_top(18); content.set_margin_bottom(18)
        content.set_margin_start(18); content.set_margin_end(18)
        prompt = ("Введите общие учётные данные для ещё не настроенных камер."
                  if missing_credentials else "Учётные данные загружены из хранилища Linux.")
        prompt_label = make_label(f"Сохранено окон: {len(saved)}. {prompt}")
        prompt_label.set_wrap(True)
        content.append(prompt_label)
        username = Gtk.Entry(placeholder_text="Имя пользователя камер")
        password = Gtk.PasswordEntry(show_peek_icon=True, placeholder_text="Пароль")
        if missing_credentials:
            content.append(username); content.append(password)
        dialog.get_content_area().append(content)

        def response(dlg, result):
            dlg.close()
            if result != Gtk.ResponseType.ACCEPT:
                return
            credentials = {"username": username.get_text().strip(), "password": password.get_text()}
            if missing_credentials and not credentials["username"]:
                self.notify("Введите имя пользователя камеры для восстановления")
                return
            if credentials["username"]:
                self.last_view_credentials = dict(credentials)
                for device_id, device in missing_credentials.items():
                    self.session_credentials[device_id] = dict(credentials)
                    try:
                        save_credentials(device, credentials)
                    except (CredentialStoreError, sqlite3.Error) as exc:
                        self.notify(f"Окна будут восстановлены, но пароль не сохранён: {exc}")
            display = Gdk.Display.get_default()
            monitors = display.get_monitors() if display else None
            monitor_count = monitors.get_n_items() if monitors else 1
            for row in saved:
                try:
                    mapping = json.loads(row["mapping"])
                except (TypeError, json.JSONDecodeError):
                    mapping = []
                assignments = [(slot, devices_by_id[device_id]) for slot, device_id in enumerate(mapping[:row["capacity"]])
                               if device_id in devices_by_id]
                screen_index = int(row["screen_index"]) % max(1, monitor_count)
                self.monitor_sequence += 1
                window = MonitorWindow(self, self.monitor_sequence, row["name"], monitor_count,
                                       int(row["capacity"]), screen_index, int(row["id"]))
                self.monitor_windows.append(window)
                window.present()
                target_monitor = monitors.get_item(screen_index) if monitors else None
                if row["fullscreen"] and target_monitor and hasattr(window, "fullscreen_on_monitor"):
                    window.fullscreen_on_monitor(target_monitor)
                window.start_assignments(assignments, credentials, bool(row["use_substream"]))
        dialog.connect("response", response)
        dialog.present()
        return GLib.SOURCE_REMOVE

class MonitorWindow(SentinelWindow):
    def __init__(self, parent, window_number, name, physical_monitor_count, camera_capacity, monitor_index, saved_window_id):
        Gtk.ApplicationWindow.__init__(self, application=parent.get_application(),
            title=f"Sentinel PRO — {name} · до {camera_capacity} камер")
        self.parent_window = parent
        self.window_number = window_number
        self.window_name = name
        self.saved_window_id = saved_window_id
        self.monitor_index = monitor_index
        self.physical_monitor_count = physical_monitor_count
        self.devices = parent.devices
        self.session_credentials = parent.session_credentials
        self.streams = {}
        self.layout_count = camera_capacity
        self.grid_columns, self.grid_rows = self._default_grid_shape(camera_capacity)
        self.camera_mapping = [None] * camera_capacity
        self.selected_slot = 0
        self.video_slots = []
        self.maximized_slot = None
        self.silent_stream_errors = True
        self.assignment_queue = []
        self.assignment_position = 0
        self.add_substream = True
        self.set_resizable(True)
        self.set_default_size(*self._initial_window_size(1680, 960, monitor_index))
        stylesheet()

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        bar = Gtk.FlowBox()
        bar.set_selection_mode(Gtk.SelectionMode.NONE)
        bar.set_min_children_per_line(1)
        bar.set_max_children_per_line(4)
        bar.set_row_spacing(4)
        bar.set_column_spacing(4)
        bar.set_margin_start(9)
        bar.set_margin_end(9)
        bar.set_margin_top(6)
        bar.set_margin_bottom(6)
        bar.append(make_label(f"{name.upper()}  ·  {camera_capacity} КАМЕР", "eyebrow"))
        bar.append(make_label(f"Экран {monitor_index + 1} · обнаружено экранов: {physical_monitor_count}", "muted"))
        fullscreen = Gtk.Button(label="⛶ Полный экран")
        fullscreen.connect("clicked", lambda *_: self.toggle_fullscreen())
        bar.append(fullscreen)
        play_all = Gtk.Button(label="▶ Все камеры")
        play_all.connect("clicked", self.start_all_channels)
        bar.append(play_all)
        windowed = Gtk.Button(label="▣ Оконный режим")
        windowed.connect("clicked", lambda *_: self.unfullscreen())
        bar.append(windowed)
        stop = Gtk.Button(label="■ Остановить все")
        stop.connect("clicked", lambda *_: self.stop_all_streams())
        bar.append(stop)
        capture = Gtk.Button(label="▣ Снимок")
        capture.connect("clicked", lambda *_: self.capture_selected())
        bar.append(capture)
        self.record_button = Gtk.Button(label="● Запись")
        self.record_button.connect("clicked", lambda *_: self.toggle_recording())
        bar.append(self.record_button)
        self.audio_button = self._audio_control_menu()
        bar.append(self.audio_button)
        instant = Gtk.MenuButton(label="⏪ Повтор")
        instant_popover = Gtk.Popover()
        instant_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for seconds in (30, 60, 180, 300, 480, 600):
            item = Gtk.Button(label=f"{seconds} сек")
            item.connect("clicked", lambda _b, sec=seconds, menu=instant: (menu.popdown(), self.instant_playback(sec)))
            instant_box.append(item)
        instant_popover.set_child(instant_box)
        instant.set_popover(instant_popover)
        bar.append(instant)
        delete_saved = Gtk.Button(label="Удалить сохранение")
        delete_saved.connect("clicked", self.delete_saved_configuration)
        bar.append(delete_saved)
        root.append(bar)
        separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        root.append(separator)
        self.camera_grid = Gtk.Grid(column_spacing=2, row_spacing=2)
        self.camera_grid.set_margin_top(2)
        self.camera_grid.set_margin_bottom(2)
        self.camera_grid.set_margin_start(2)
        self.camera_grid.set_margin_end(2)
        self.camera_grid.set_hexpand(True)
        self.camera_grid.set_column_homogeneous(True)
        self.camera_grid.set_row_homogeneous(True)
        self.camera_grid.set_vexpand(True)
        self.camera_grid.set_valign(Gtk.Align.FILL)
        camera_scroll = Gtk.ScrolledWindow()
        camera_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        camera_scroll.set_hexpand(True)
        camera_scroll.set_vexpand(True)
        camera_scroll.set_child(self.camera_grid)
        self.camera_scroll = camera_scroll
        self.camera_area = Gtk.Overlay()
        self.camera_area.set_child(camera_scroll)
        self.camera_area.set_hexpand(True)
        self.camera_area.set_vexpand(True)
        root.append(self.camera_area)
        status = Gtk.Label(label="Загрузка каналов…", xalign=0)
        status.set_margin_start(10)
        status.set_margin_end(10)
        status.set_margin_top(4)
        status.set_margin_bottom(5)
        status.add_css_class("muted")
        self.wall_status = status
        root.append(status)
        self.set_child(root)
        self._render_video_grid()
        self.connect("close-request", self._close_monitor)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key_pressed)
        self.add_controller(keys)
        self._install_ptz_keys()

    def start_assignments(self, assignments, shared_credentials, use_substream=True):
        self.add_substream = use_substream
        self.assignment_queue = [(slot, device) for slot, device in assignments if 0 <= slot < self.layout_count]
        for slot, device in self.assignment_queue:
            self.camera_mapping[slot] = device["id"]
        self._save_camera_mapping()
        self.assignment_position = 0
        self.shared_credentials = dict(shared_credentials)
        self.assignment_source = GLib.timeout_add(180, self._start_next_assignment)

    def delete_saved_configuration(self, *_args):
        dialog = Gtk.Dialog(title="Удалить сохранённое окно?", transient_for=self, modal=True)
        dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
        dialog.add_button("Удалить", Gtk.ResponseType.ACCEPT)
        dialog.get_content_area().append(make_label(f"«{self.window_name}» больше не будет открываться при запуске."))
        def response(dlg, result):
            dlg.close()
            if result == Gtk.ResponseType.ACCEPT:
                with database() as db:
                    db.execute("DELETE FROM saved_windows WHERE id=?", (self.saved_window_id,))
                self.close()
        dialog.connect("response", response)
        dialog.present()

    def _start_next_assignment(self):
        if self.assignment_position >= len(self.assignment_queue):
            active = len(self.streams)
            self.wall_status.set_text(f"{active} потоков · {self.layout_count - len(self.assignment_queue)} пустых окон")
            self.assignment_source = 0
            return GLib.SOURCE_REMOVE
        slot, device = self.assignment_queue[self.assignment_position]
        self.assignment_position += 1
        credentials = self.session_credentials.get(device["id"], self.shared_credentials)
        self.session_credentials[device["id"]] = dict(credentials)
        stream_device = dict(device)
        if self.add_substream:
            stream_device["stream"] = "sub"
        try:
            self._start_preview(slot, stream_device, credentials)
        except Exception:
            self.video_slots[slot]["placeholder"].set_text(f"{slot + 1}\n\nОшибка подключения")
        self.wall_status.set_text(f"Подключено {len(self.streams)} / {len(self.assignment_queue)} каналов")
        return GLib.SOURCE_CONTINUE

    def _close_monitor(self, *_args):
        if getattr(self, "assignment_source", 0):
            GLib.source_remove(self.assignment_source)
            self.assignment_source = 0
        self.stop_talk()
        self.stop_all_streams()
        if self in self.parent_window.monitor_windows:
            self.parent_window.monitor_windows.remove(self)
        self.parent_window._update_stream_count()
        return False


class SentinelApplication(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=0)

    def do_activate(self):
        window = self.props.active_window
        if not window:
            window = SentinelWindow(self)
        window.present()


if __name__ == "__main__":
    app = SentinelApplication()
    try:
        app.register(None)
        if app.get_is_remote():
            # Окно уже открыто (например, запущены и .deb, и AppImage): второй
            # экземпляр только активирует первый и сразу выходит.
            print("Sentinel PRO уже запущен у этого пользователя: показываю открытое окно.", file=sys.stderr)
    except GLib.Error:
        pass
    raise SystemExit(app.run(None))
