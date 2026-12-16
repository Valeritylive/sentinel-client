"""Главное окно: дерево ресурсов слева, карты, веб-страницы, локальные файлы, ярлыки, плитки."""
from __future__ import annotations

from datetime import datetime

from gi.repository import Gdk, Gtk

import sentinel_arming as arming
import sentinel_devmgmt as devmgmt
import sentinel_people as people
import sentinel_recording as recording
import sentinel_storage as storage
import sentinel_views as views
import sentinel_widgets as W


class ResourcesMixin:
    # ================================================================== ресурсы
    def _fill_resource_list(self):
        if not hasattr(self, "resource_list"):
            return
        W.clear(self.resource_list)
        self.active_markers = []   # (label, {device_id, ...}) — кружки каналов: открыты в текущем виде
        self.device_dots = {}      # frozenset(id каналов) → кружок устройства: доступно ли оно
        query = self.camera_search.get_text().strip().casefold()
        devices = [d for d in self.devices
                   if (not self.hide_offline or d.get("status") != "offline")
                   and (query in d["name"].casefold() or query in d["host"].casefold()
                        or query in (d.get("host_name") or "").casefold())]
        if not devices:
            self.resource_list.append(W.label("Нет ресурсов. Добавьте устройство: Система → Устройства.",
                                              "muted", wrap=True))
            return
        groups = getattr(self, "groups", [])
        arming_states = arming.load_states()
        rows = devmgmt.physical_devices(devices, groups)
        by_id = {d["id"]: d for d in devices}
        tree = devmgmt.group_tree(groups, rows)
        for group, members in tree:
            if not members:
                continue
            target = self.resource_list
            if group is not None or len(tree) > 1:
                group_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
                group_box.set_margin_start(10)
                area = arming.area_state(group["id"] if group else 0, self.devices, arming_states)
                expander = Gtk.Expander(label=f"◫ {group['name'] if group else 'Без области'}  "
                                              f"{arming.STATE_ICONS[area]}")
                expander.set_tooltip_text(f"Область {arming.STATE_TITLES[area]} · правый щелчок — охрана")
                expander.set_expanded(True)
                expander.set_child(group_box)
                if self._can_arm():
                    W.on_right_click(expander, lambda w, x, y, g=group: W.popover_menu(w, [
                        ("🛡 Поставить область на охрану", lambda: self.arm_area(g, True)),
                        ("○ Снять область с охраны", lambda: self.arm_area(g, False))], x, y))
                self.resource_list.append(expander)
                target = group_box
            for member in members:
                channels = [by_id[i] for i in member["ids"]]
                first = channels[0]
                status = first.get("status", "")
                icon = "▣" if first.get("category") == "access" else "▤"
                expander = Gtk.Expander()
                head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                head.append(W.label(f"{icon} {member['name']}"))
                # Точка у устройства — его доступность (для облака P2P — по облаку);
                # точки у каналов — открыта ли камера в текущем виде.
                online = status == "online"
                dot = W.label("●", "dev-online" if online else "cam-idle")
                dot.set_tooltip_text("В сети" if online else ("Не в сети" if status == "offline"
                                                               else "Состояние ещё не проверено"))
                head.append(dot)
                self.device_dots[frozenset(member["ids"])] = dot
                if status == "offline":
                    head.append(W.label("не в сети", "muted"))
                disarmed = [c for c in channels if not arming.effective(c, arming_states)]
                if disarmed:
                    mark = W.label("○ снято" if len(disarmed) == len(channels) else "◐", "muted")
                    mark.set_tooltip_text(f"Снято с охраны каналов: {len(disarmed)} из {len(channels)}")
                    head.append(mark)
                if first.get("category") != "access":
                    # Как в профессиональных VMS: ▶ рядом с названием и двойной щелчок — открыть все каналы устройства.
                    play = W.button("▶", lambda c=channels: self.start_channels(c), flat=True,
                                    tooltip="Открыть все каналы устройства (или двойной щелчок по названию)")
                    play.add_css_class("tree-play")
                    head.append(play)
                    double = Gtk.GestureClick()
                    double.set_button(1)
                    double.connect("pressed", lambda _g, n, _x, _y, c=channels:
                                   n == 2 and self.start_channels(c))
                    head.add_controller(double)
                expander.set_label_widget(head)
                expander.set_expanded(bool(query) or len(members) <= 2)
                W.on_right_click(expander, lambda w, x, y, m=member, d=first: self._device_menu(m, d, w, x, y))
                box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
                box.set_margin_start(12)
                if first.get("category") == "access":
                    for door in range(1, max(1, int(first.get("door_count") or 1)) + 1):
                        box.append(self._door_row(first, door))
                else:
                    for device in channels:
                        box.append(self._camera_row(device))
                expander.set_child(box)
                target.append(expander)
        self._update_active_markers()

    def _update_active_markers(self):
        """Зелёный кружок — камера открыта в текущем виде (живой просмотр или воспроизведение)."""
        active = {state["base_device"]["id"] for state in self.streams.values()}
        for marker, ids in self.__dict__.get("active_markers", []):
            if ids & active:
                marker.remove_css_class("cam-idle")
                marker.add_css_class("cam-active")
            else:
                marker.remove_css_class("cam-active")
                marker.add_css_class("cam-idle")

    def _camera_row(self, device):
        row = Gtk.Button()
        row.add_css_class("tree-row")
        row.set_has_frame(False)
        status = device.get("status", "")
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        icon = W.label("●", "cam-idle")
        content.append(icon)
        self.active_markers.append((icon, {device["id"]}))
        name = W.label(device["name"])
        name.set_ellipsize(3)
        name.set_hexpand(True)
        content.append(name)
        row.set_child(content)
        if status == "offline":
            content.append(W.label("не в сети", "muted"))
        row.set_tooltip_text(f"{device['host']} · канал {device['channel']}\n"
                             "Щелчок — в выбранное окно; перетащите в ячейку; правая кнопка — действия")
        row.connect("clicked", lambda _b, d=device: self.open_live_dialog(d, self.selected_slot))
        source = Gtk.DragSource()
        source.set_actions(Gdk.DragAction.COPY)
        source.connect("prepare", lambda _s, _x, _y, did=device["id"]:
                       Gdk.ContentProvider.new_for_value(f"camera:{did}"))
        row.add_controller(source)
        W.on_right_click(row, lambda w, x, y, d=device: self._show_camera_menu(d, w, x, y))
        return row

    def _door_row(self, device, door):
        row = W.button(f"🚪 Дверь {door}", lambda: self._place_door(device, door), "tree-row")
        source = Gtk.DragSource()
        source.set_actions(Gdk.DragAction.COPY)
        source.connect("prepare", lambda _s, _x, _y: Gdk.ContentProvider.new_for_value(
            f"door:{device['id']}:{door}"))
        row.add_controller(source)
        W.on_right_click(row, lambda w, x, y: W.popover_menu(w, [
            (people.DOOR_TITLES[c], lambda c=c: self.door_command(device, door, c)) for c in people.DOOR_COMMANDS
        ] + [None, ("Показать в выбранном окне", lambda: self._place_door(device, door))], x, y))
        return row

    def _resource_root_menu(self):
        W.popover_menu(self.resource_section, [
            ("Показать офлайн-ресурсы" if self.hide_offline else "Скрыть офлайн-ресурсы", self._toggle_offline),
            ("Добавить устройство", lambda: self.open_system("devices", "add")),
            ("Создать область", lambda: self._ask_text("Новая область", "", lambda n: (
                storage.add_group(n), self.refresh()))),
            ("Проверить состояние устройств", self.check_all_devices),
            ("Перейти к управлению устройствами", lambda: self.open_system("devices"))])

    def _toggle_offline(self):
        self.hide_offline = not self.hide_offline
        self._fill_resource_list()

    def _device_menu(self, member, device, widget, x, y):
        W.popover_menu(widget, [
            ("Подробности", lambda: self.open_system("devices", f"details:{device['id']}")),
            ("Удалённая настройка (веб)", lambda: self.open_remote_configuration(device)),
            ("Настройка тревог", lambda: self.open_system("event")),
            ("Синхронизировать время", lambda: self.sync_device_time(device)),
            ("Журнал операций", lambda: self.open_report("operations")),
            ("Переименовать", lambda: self._ask_text("Название устройства", member["name"],
                                                     lambda n: self.rename_physical_device(member, n))),
            ("Проверить состояние", lambda: self.check_all_devices([device])),
            ("Показать на карте", lambda: self.show_device_on_map(device["id"])),
            *self.arming_menu_items(member["ids"], member["name"]),
            None,
            ("Удалить", lambda: self._confirm_delete_devices(None, member["ids"], f"устройство {member['name']}"))],
            x, y)

    def rename_physical_device(self, member, name):
        with storage.database() as db:
            db.executemany("UPDATE devices SET host_name=? WHERE id=?", [(name[:120], i) for i in member["ids"]])
            if member["channels"] == 1:
                db.execute("UPDATE devices SET name=? WHERE id=?", (name[:120], member["ids"][0]))
        self.refresh()

    def show_resource_legend(self):
        self.notify("Обозначения: ▤ устройство видео · ▣ контроллер доступа · ◉ камера · 🚪 дверь\n"
                    "● в сети · ○ не в сети · ◌ не проверено")

    # ------------------------------------------------------------------ карты, веб, файлы
    def _fill_left_maps(self):
        if not hasattr(self, "left_maps"):
            return
        W.clear(self.left_maps)
        with storage.database() as db:
            maps = [dict(r) for r in db.execute("SELECT * FROM maps ORDER BY name")]
        if not maps:
            self.left_maps.append(W.label("Карт нет — нажмите ＋", "muted"))
        for item in maps:
            self.left_maps.append(W.button("⌖ " + item["name"], lambda m=item: self.open_map(m["id"]), "tree-row"))

    def open_map(self, map_id):
        self._show_module("emap")
        for index, item in enumerate(getattr(self, "maps", [])):
            if item["id"] == map_id:
                self.map_choice.set_selected(index)
                break

    def _fill_web_pages(self):
        if not hasattr(self, "left_web"):
            return
        W.clear(self.left_web)
        pages = views.load_web_pages()
        if not pages:
            self.left_web.append(W.label("Страниц нет — нажмите ＋", "muted"))
        for page in pages:
            entry = {"kind": views.KIND_WEB, "url": page["url"], "name": page["name"]}
            row = W.button("◍ " + page["name"], lambda e=entry: self._place_resource(self.selected_slot, e) or
                           self._mark_view_dirty(), "tree-row")
            row.set_tooltip_text(page["url"] + "\nЩелчок — в выбранное окно; можно перетащить в ячейку")
            source = Gtk.DragSource()
            source.set_actions(Gdk.DragAction.COPY)
            source.connect("prepare", lambda _s, _x, _y, pid=page["id"]:
                           Gdk.ContentProvider.new_for_value(f"web:{pid}"))
            row.add_controller(source)
            W.on_right_click(row, lambda w, x, y, p=page: W.popover_menu(w, [
                ("Открыть в браузере", lambda: self._open_uri(p["url"])),
                ("Удалить", lambda: (views.delete_web_page(p["id"]), self._fill_web_pages()))], x, y))
            self.left_web.append(row)

    def add_web_page_dialog(self):
        dialog = Gtk.Dialog(title="Добавить веб-страницу", transient_for=self, modal=True)
        dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
        dialog.add_button("Добавить", Gtk.ResponseType.ACCEPT)
        form = Gtk.Grid(column_spacing=10, row_spacing=10)
        W.margins(form, 16)
        name = Gtk.Entry(placeholder_text="Например, Погода")
        url = Gtk.Entry(placeholder_text="https://…")
        self._field(form, "Название", name, 0)
        self._field(form, "Адрес", url, 1)
        dialog.get_content_area().append(form)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                try:
                    views.add_web_page(name.get_text(), url.get_text())
                except ValueError as exc:
                    self.notify(str(exc), error=True)
                    return
                self._fill_web_pages()
            dlg.close()

        dialog.connect("response", response)
        dialog.present()

    def _open_uri(self, uri):
        try:
            Gtk.show_uri(self, uri, Gdk.CURRENT_TIME)
        except Exception as exc:
            self.notify(f"Не удалось открыть {uri}: {exc}", error=True)

    def _local_files_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(page, 14)
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.local_kind = Gtk.DropDown.new_from_strings(["Снимки", "Видеозаписи и экспорт", "Резервное хранилище"])
        self.local_kind.connect("notify::selected", lambda *_: self._render_local_files())
        bar.append(self.local_kind)
        bar.append(W.button("Открыть папку", lambda: self._open_uri(self._local_folder().as_uri())))
        bar.append(W.button("Обновить", self._render_local_files))
        page.append(bar)
        self.local_table = W.Table(("Файл", "Размер", "Изменён", ""), selectable=False)
        page.append(self.local_table)
        return page

    def _local_folder(self):
        kind = self.local_kind.get_selected() if hasattr(self, "local_kind") else 0
        return [self.capture_folder, self.record_folder, recording.storage_root()][min(kind, 2)]

    def open_local_files(self, kind):
        self._show_module("local_files")
        self.local_kind.set_selected({"captures": 0, "records": 1, "storage": 2}[kind])
        self._render_local_files()

    def _render_local_files(self):
        folder = self._local_folder()
        files = []
        if folder.is_dir():
            pattern = "**/*" if folder == recording.storage_root() else "*"
            for path in folder.glob(pattern):
                if path.is_file():
                    try:
                        files.append((path.stat().st_mtime, path))
                    except OSError:
                        pass
        files.sort(reverse=True)
        rows = []
        for mtime, path in files[:300]:
            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            actions.append(W.button("Открыть", lambda p=path: self._open_uri(p.as_uri()), flat=True))
            actions.append(W.button("Удалить", lambda p=path: self._confirm(
                f"Удалить файл {p.name}?", lambda: (p.unlink(missing_ok=True), self._render_local_files())),
                flat=True))
            rows.append((str(path.relative_to(folder)), recording.human_bytes(path.stat().st_size),
                         datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M"), actions))
        self.local_table.set_rows(rows)

    def _confirm(self, text, callback, accept="Удалить"):
        dialog = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
                                   buttons=Gtk.ButtonsType.CANCEL, text=text)
        dialog.add_button(accept, Gtk.ResponseType.ACCEPT)
        dialog.connect("response", lambda dlg, r: (dlg.close(), callback() if r == Gtk.ResponseType.ACCEPT else None))
        dialog.present()

    # ------------------------------------------------------------------ ярлыки
    def _render_shortcuts(self):
        W.clear(self.shortcut_box)
        access_enabled = self.capabilities().get("access", True)
        for key in views.load_shortcuts():
            item = views.SHORTCUT_KEYS[key]
            if item.section == "Контроль доступа" and not access_enabled:
                continue
            self.shortcut_box.append(W.button(f"{item.icon}   {item.title}", lambda k=key: self.run_shortcut(k),
                                              "shortcut"))

    def edit_shortcuts_dialog(self):
        current = set(views.load_shortcuts())
        dialog = Gtk.Dialog(title="Ярлыки", transient_for=self, modal=True)
        dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
        dialog.add_button("OK", Gtk.ResponseType.ACCEPT)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        W.margins(box, 16)
        checks = {}
        section = None
        for item in views.SHORTCUTS:
            if item.section != section:
                section = item.section
                box.append(W.label(section, "muted"))
            check = Gtk.CheckButton(label=f"{item.icon}  {item.title}")
            check.set_active(item.key in current)
            checks[item.key] = check
            box.append(check)
        dialog.get_content_area().append(box)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                views.save_shortcuts([k for k, c in checks.items() if c.get_active()])
                self._render_shortcuts()
            dlg.close()

        dialog.connect("response", response)
        dialog.present()

    def run_shortcut(self, key):
        actions = {
            "add_device": lambda: self.open_system("devices", "add"),
            "add_person": lambda: self.open_system("person", "add"),
            "import_persons": lambda: self.open_system("person", "import"),
            "manage_vehicles": lambda: self.open_system("vehicle"),
            "event_config": lambda: self.open_system("event"),
            "add_user": lambda: self.open_system("accounts", "add"),
            "system_storage": lambda: self.open_system("config", "storage"),
            "authorize_access": lambda: self.open_system("access"),
            "quick_lock": self.quick_lock_dialog,
            "access_records": lambda: self._show_module("access"),
        }
        actions[key]()

    # ================================================================== ресурсы в ячейках
    def _place_resource(self, slot, entry):
        if slot >= len(self.video_slots):
            return
        if slot in self.streams:
            self._stop_stream(slot)
        self._clear_resource(slot)
        entry = dict(entry)
        entry.pop("slot", None)
        kind = entry.get("kind")
        if kind == views.KIND_WEB:
            widget = self._web_tile(entry)
        elif kind == views.KIND_DOOR:
            widget = self._door_tile(entry)
        elif kind == views.KIND_MAP:
            widget = self._map_tile(entry)
        else:
            return
        holder = self.video_slots[slot]
        holder["placeholder"].set_visible(False)
        holder["pane"].add_overlay(widget)
        holder["resource_widget"] = widget
        self.slot_resources[slot] = entry
        self._update_door_bar()

    def _clear_resource(self, slot):
        self.slot_resources.pop(slot, None)
        if slot < len(self.video_slots):
            holder = self.video_slots[slot]
            widget = holder.pop("resource_widget", None)
            if widget is not None:
                holder["pane"].remove_overlay(widget)
            if slot not in self.streams:
                holder["placeholder"].set_visible(True)
        self._update_door_bar()

    def _web_tile(self, entry):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_hexpand(True)
        box.set_vexpand(True)
        view = None
        try:
            import gi
            gi.require_version("WebKit", "6.0")
            from gi.repository import WebKit
            view = WebKit.WebView()
            view.load_uri(entry["url"])
            view.set_vexpand(True)
            view.set_hexpand(True)
        except (ImportError, ValueError, AttributeError):
            view = None
        if view is not None:
            box.append(view)
        else:
            box.set_valign(Gtk.Align.CENTER)
            box.append(W.label("◍ " + entry.get("name", ""), "section-title", 0.5))
            box.append(W.label(entry["url"], "muted", 0.5))
            hint = W.label("Встроенный просмотр требует WebKitGTK 6 (gir1.2-webkit-6.0).", "muted", 0.5, True)
            box.append(hint)
            open_button = W.button("Открыть в браузере", lambda: self._open_uri(entry["url"]))
            open_button.set_halign(Gtk.Align.CENTER)
            box.append(open_button)
        return box

    def _door_tile(self, entry):
        device = next((d for d in self.devices if d["id"] == entry["device_id"]), None)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.CENTER)
        name = f"{(device or {}).get('host_name') or (device or {}).get('name', 'Контроллер')} · Дверь {entry['door']}"
        box.append(W.label("🚪", "page-title", 0.5))
        box.append(W.label(name, "section-title", 0.5))
        state = self.door_states.get((entry["device_id"], entry["door"]), "Неизвестно")
        status = W.label(f"Состояние: {state}", "muted", 0.5)
        box.append(status)
        actions = Gtk.FlowBox()
        actions.set_selection_mode(Gtk.SelectionMode.NONE)
        actions.set_max_children_per_line(4)
        if device:
            for command in ("open", "close", "always_open", "always_close"):
                actions.append(W.button(people.DOOR_TITLES[command],
                                        lambda c=command: self.door_command(device, entry["door"], c)))
        box.append(actions)
        return box

    def _map_tile(self, entry):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_valign(Gtk.Align.CENTER)
        box.append(W.label("⌖ Карта", "section-title", 0.5))
        box.append(W.button("Открыть", lambda: self.open_map(entry["map_id"])))
        return box

    def _place_door(self, device, door):
        self._place_resource(self.selected_slot, {"kind": views.KIND_DOOR, "device_id": device["id"], "door": door})
        self._mark_view_dirty()
        self.refresh_door_states([device])

    def _update_door_bar(self):
        if not hasattr(self, "door_bar"):
            return
        doors = [(e["device_id"], e["door"]) for e in self.slot_resources.values() if e["kind"] == views.KIND_DOOR]
        self.door_bar.set_visible(bool(doors))
        if doors:
            counters = people.door_counters({i: self.door_states.get(d, "Неизвестно") for i, d in enumerate(doors)})
            self.door_bar_label.set_text(
                f"🚪 Открыто: {counters['Открыта']}    Закрыто: {counters['Закрыта']}    "
                f"Неизвестно: {counters['Неизвестно']}")
