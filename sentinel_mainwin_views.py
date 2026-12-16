"""Главное окно: вкладки видов, сохранённые виды и группы видов."""
from __future__ import annotations

import json

from gi.repository import Gtk

import sentinel_storage as storage
import sentinel_views as views
import sentinel_widgets as W
from sentinel_viewshare import TARGET_TITLES


class ViewTabsMixin:
    def open_playback_tab(self, moment=None):
        """Перейти во «Удалённое воспроизведение», не запуская воспроизведение самому
        (его сразу запустит вызывающий: поиск записей, карта, событие)."""
        self._quiet_playback_tab = True
        try:
            self._show_module("playback")
        finally:
            self._quiet_playback_tab = False
        if moment is not None and self.bar_mode == "playback":
            self.timeline.model.cursor = moment.astimezone()
            self.timeline.model.center = self.timeline.model.cursor

    def _close_inner(self):
        """Перейти к видеосетке (раньше — закрыть окно модуля поверх неё)."""
        self._show_module("playback" if self.bar_mode == "playback" else "main_view")

    def _place_camera_area_in_archive(self, _in_archive):
        """Воспроизведение теперь идёт прямо в видеосетке — переносить её не нужно."""

    # ================================================================== вкладки видов
    def _render_view_tabs(self):
        W.clear(self.view_tab_box)
        for tab in self.view_tabs.tabs:
            item = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            item.add_css_class("view-tab")
            if tab.key == self.view_tabs.active:
                item.add_css_class("active")
            title = W.button(tab.title, lambda k=tab.key: self.switch_view_tab(k), flat=True)
            W.on_right_click(title, lambda w, x, y, k=tab.key: self._view_tab_menu(k, w, x, y))
            item.append(title)
            item.append(W.button("✕", lambda k=tab.key: self.close_view_tab(k), "tab-close", "Закрыть вид",
                                 flat=True))
            self.view_tab_box.append(item)

    def _view_tab_menu(self, key, widget, x, y):
        if key != self.view_tabs.active:
            self.switch_view_tab(key)
        W.popover_menu(widget, [("Сохранить вид", self.save_view_tab),
                                ("Сохранить как…", lambda: self.save_view_tab(save_as=True)),
                                ("Открыть в новом окне", self.open_tab_in_window),
                                None,
                                ("Закрыть", lambda: self.close_view_tab(key))], x, y)

    def _new_view_tab(self, *_args):
        if self.view_tabs.tabs:
            self._capture_current_tab()
        tab = self.view_tabs.new_tab(division="s4", layout=4, grid_columns=2, grid_rows=2)
        self._apply_tab(tab)
        return tab

    def switch_view_tab(self, key):
        if key == self.view_tabs.active:
            return
        self._capture_current_tab()
        tab = self.view_tabs.activate(key)
        self._apply_tab(tab)

    def close_view_tab(self, key):
        active = self.view_tabs.active
        tab = self.view_tabs.get(key)
        if tab is None:
            return
        if key != active:
            self.view_tabs.tabs.remove(tab)
            self._render_view_tabs()
            return
        self._capture_current_tab()
        self._apply_tab(self.view_tabs.close(key))

    def _current_mapping(self):
        mapping = []
        for slot, state in sorted(self.streams.items()):
            if not state.get("playback"):
                mapping.append({"slot": slot, "kind": views.KIND_CAMERA, "device_id": state["base_device"]["id"]})
        for slot, entry in self.slot_resources.items():
            mapping.append(dict(entry, slot=slot))
        return views.normalize_mapping(mapping)

    def _capture_current_tab(self):
        tab = self.view_tabs.current()
        if tab is None:
            return
        tab.mapping = self._current_mapping()
        tab.division = getattr(self, "division", "") or ""
        tab.layout = self.layout_count
        tab.grid_columns, tab.grid_rows = self.grid_columns, self.grid_rows

    def _apply_tab(self, tab):
        self._applying_tab = True
        try:
            self.stop_all_streams()
            for slot in list(self.slot_resources):
                self._clear_resource(slot)
            division = self._lookup_division(tab.division) if tab.division else None
            if self.maximized_slot is not None:
                self._restore_maximized_slot()
            if division and division.count == tab.layout:
                self.division = division.key
                self.layout_count = division.count
                self.grid_columns, self.grid_rows = division.cols, division.rows
                self.cell_layout = list(division.cells)
            else:
                self.division = ""
                self.layout_count = max(1, int(tab.layout))
                cols, rows = tab.grid_columns, tab.grid_rows
                if cols < 1 or rows < 1 or cols * rows != self.layout_count:
                    cols, rows = self._default_grid_shape(self.layout_count)
                self.grid_columns, self.grid_rows = cols, rows
                self.cell_layout = None
            self._render_video_grid()
            cameras = [m for m in tab.mapping if m["kind"] == views.KIND_CAMERA and m["slot"] < self.layout_count]
            for entry in tab.mapping:
                if entry["kind"] != views.KIND_CAMERA and entry["slot"] < self.layout_count:
                    self._place_resource(entry["slot"], entry)
        finally:
            self._applying_tab = False
        self._render_view_tabs()
        if cameras:
            self._load_view_cameras(cameras, 0)
        self._update_door_bar()

    def _mark_view_dirty(self):
        if getattr(self, "_applying_tab", True) or not hasattr(self, "view_tabs"):
            return
        if self.__dict__.get("grid_context", "live") != "live":   # виды — только у живого просмотра
            return
        tab = self.view_tabs.current()
        if tab and not tab.dirty:
            tab.dirty = True
            self._render_view_tabs()

    def save_view_tab(self, save_as=False):
        tab = self.view_tabs.current()
        if tab is None:
            return
        self._capture_current_tab()
        if tab.server_view_id and not save_as:
            known = next((v for v in self.__dict__.get("server_views") or [] if v["id"] == tab.server_view_id), {})
            self.save_tab_to_server(tab, tab.name, known.get("public", False), tab.server_view_id)
            return
        if tab.view_id and not save_as:
            views.save_view(tab.name, tab, view_id=tab.view_id)
            tab.dirty = False
            self._render_view_tabs()
            self._fill_custom_view_list()
            self.notify(f"Вид «{tab.name}» сохранён")
            return
        groups = views.load_view_groups()

        def store(name, group_index, target="local"):
            if target != "local":
                self.save_tab_to_server(tab, name, target == "public")
                return
            group_id = groups[group_index]["id"] if 0 <= group_index < len(groups) else None
            try:
                view_id = views.save_view(name, tab, group_id)
            except ValueError as exc:
                self.notify(str(exc), error=True)
                return
            except Exception:
                self.notify("Вид с таким названием уже существует", error=True)
                return
            tab.view_id, tab.name, tab.dirty = view_id, name, False
            self._render_view_tabs()
            self._fill_custom_view_list()
            self.notify(f"Вид «{name}» сохранён")

        self._ask_name_and_group("Сохранить вид", tab.name if save_as else tab.name, groups, store)

    def _ask_name_and_group(self, title, initial, groups, callback):
        dialog = Gtk.Dialog(title=title, transient_for=self, modal=True)
        dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
        dialog.add_button("OK", Gtk.ResponseType.ACCEPT)
        form = Gtk.Grid(column_spacing=10, row_spacing=10)
        W.margins(form, 16)
        entry = Gtk.Entry(text=initial)
        group = Gtk.DropDown.new_from_strings(["— без группы —"] + [g["name"] for g in groups])
        self._field(form, "Название вида", entry, 0)
        self._field(form, "Группа видов", group, 1)
        targets = self._server_view_targets()
        target = Gtk.DropDown.new_from_strings([TARGET_TITLES[t] for t in targets])
        if len(targets) > 1:
            self._field(form, "Где хранить", target, 2)
        dialog.get_content_area().append(form)

        def response(dlg, result):
            name = entry.get_text().strip()
            index = group.get_selected() - 1
            chosen = targets[min(target.get_selected(), len(targets) - 1)] if len(targets) > 1 else "local"
            dlg.close()
            if result == Gtk.ResponseType.ACCEPT and name:
                callback(name, index, chosen)

        dialog.connect("response", response)
        dialog.present()

    def open_tab_in_window(self):
        self._capture_current_tab()
        tab = self.view_tabs.current()
        cameras = [m for m in tab.mapping if m["kind"] == views.KIND_CAMERA]
        if not cameras:
            self.notify("В виде нет камер для отдельного окна")
            return
        devices = {d["id"]: d for d in self.devices}
        capacity = max(tab.layout, max(m["slot"] for m in cameras) + 1)
        mapping = [None] * capacity
        for m in cameras:
            mapping[m["slot"]] = m["device_id"]
        name = tab.name
        with storage.database() as db:
            existing = {r[0] for r in db.execute("SELECT name FROM saved_windows")}
            suffix = 2
            while name in existing:
                name = f"{tab.name} ({suffix})"
                suffix += 1
            saved_id = db.execute("""INSERT INTO saved_windows(name,capacity,screen_index,mapping,use_substream,
                fullscreen) VALUES(?,?,?,?,1,0)""", (name, capacity, 0, json.dumps(mapping))).lastrowid
        from app import MonitorWindow  # отложенный импорт: app импортирует этот модуль
        self.monitor_sequence += 1
        window = MonitorWindow(self, self.monitor_sequence, name, 1, capacity, 0, saved_id)
        self.monitor_windows.append(window)
        window.present()
        window.start_assignments([(m["slot"], devices[m["device_id"]]) for m in cameras
                                  if m["device_id"] in devices], {}, True)

    # ------------------------------------------------------------------ дерево «Вид»
    def _fill_custom_view_list(self):
        if not hasattr(self, "custom_view_list"):
            return
        W.clear(self.custom_view_list)
        groups = views.load_view_groups()
        saved = views.load_views()
        if not saved and not groups:
            self.custom_view_list.append(W.label("Нет сохранённых видов", "muted"))
        for group, items in views.view_tree(groups, saved):
            target = self.custom_view_list
            if group is not None:
                expander = Gtk.Expander(label=f"▣ {group['name']}  ({len(items)})")
                expander.set_expanded(True)
                inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
                inner.set_margin_start(12)
                expander.set_child(inner)
                W.on_right_click(expander, lambda w, x, y, g=group: W.popover_menu(w, [
                    ("Удалить группу видов", lambda: (views.delete_view_group(g["id"]),
                                                      self._fill_custom_view_list()))], x, y))
                self.custom_view_list.append(expander)
                target = inner
            for view in items:
                row = W.button("▦ " + view["name"], lambda v=view: self.load_custom_view(v), "tree-row")
                W.on_right_click(row, lambda w, x, y, v=view: self._view_menu(v, w, x, y))
                target.append(row)
        self._append_server_views(self.custom_view_list)

    def _view_menu(self, view, widget, x, y):
        groups = views.load_view_groups()
        items = [("Открыть", lambda: self.load_custom_view(view)),
                 ("Переименовать", lambda: self._ask_text("Название вида", view["name"],
                                                          lambda n: (views.rename_view(view["id"], n),
                                                                     self._fill_custom_view_list())))]
        for group in groups:
            items.append((f"Переместить в «{group['name']}»",
                          lambda g=group: (views.move_view(view["id"], g["id"]), self._fill_custom_view_list())))
        items += [None, ("Удалить вид", lambda: self.delete_custom_view(view["id"]))]
        W.popover_menu(widget, items, x, y)

    def load_custom_view(self, view):
        if self.__dict__.get("grid_context", "live") != "live":
            self._show_module("main_view")
        self._capture_current_tab()
        tab, _created = self.view_tabs.open_saved(view)
        self._apply_tab(tab)

    def delete_custom_view(self, view_id):
        views.delete_view(view_id)
        tab = self.view_tabs.find_view(view_id)
        if tab:
            tab.view_id = None
            tab.dirty = True
            self._render_view_tabs()
        self._fill_custom_view_list()

    def save_custom_view(self):
        self.save_view_tab(save_as=True)

    def add_view_group_dialog(self):
        self._ask_text("Новая группа видов", "", lambda name: (views.add_view_group(name),
                                                               self._fill_custom_view_list()))
