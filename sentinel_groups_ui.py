"""Группы устройств и экспорт списка устройств (GTK-часть главного окна)."""
from __future__ import annotations

import sqlite3

from gi.repository import Gtk

import sentinel_devmgmt as devmgmt
from sentinel_common import make_label
from sentinel_storage import add_group, delete_group, rename_group, set_device_group


class GroupsMixin:
    def export_devices_csv(self):
        rows = devmgmt.physical_devices(self.devices, getattr(self, "groups", []))
        if not rows:
            self.notify("Нет устройств для экспорта")
            return
        chooser = Gtk.FileChooserNative.new("Экспорт устройств", self, Gtk.FileChooserAction.SAVE,
                                            "Сохранить", "Отмена")
        chooser.set_current_name("devices.csv")
        self._device_export_chooser = chooser

        def done(dialog, response):
            file = dialog.get_file()
            if response == Gtk.ResponseType.ACCEPT and file and file.get_path():
                try:
                    with open(file.get_path(), "w", encoding="utf-8-sig", newline="") as output:
                        devmgmt.export_csv(rows, output)
                    self.notify(f"Сохранено: {file.get_path()}")
                except OSError as exc:
                    self.notify(f"Не удалось сохранить файл: {exc}")
            dialog.destroy()

        chooser.connect("response", done)
        chooser.show()

    def _group_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        for margin in ("top", "bottom", "start", "end"):
            getattr(page, f"set_margin_{margin}")(14)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.add_css_class("section-card")
        left.set_size_request(280, -1)
        left.append(make_label("Группы", "section-heading"))
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        actions.set_margin_start(10)
        for title, callback in (("Добавить", self._add_group_dialog), ("Переименовать", self._rename_group_dialog),
                                ("Удалить", self._delete_group_dialog)):
            button = Gtk.Button(label=title)
            button.connect("clicked", lambda _b, cb=callback: cb())
            actions.append(button)
        left.append(actions)
        by_name = Gtk.Button(label="Создать группы по названиям устройств")
        by_name.set_margin_start(10)
        by_name.set_margin_end(10)
        by_name.connect("clicked", lambda *_: self._create_groups_by_device())
        left.append(by_name)
        self.group_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.group_list.set_margin_start(10)
        self.group_list.set_margin_end(10)
        left.append(self.group_list)
        page.append(left)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        right.add_css_class("section-card")
        right.set_hexpand(True)
        self.group_title = make_label("Выберите группу", "section-heading")
        right.append(self.group_title)
        move = Gtk.Button(label="Добавить устройства в группу…")
        move.set_halign(Gtk.Align.START)
        move.set_margin_start(10)
        move.connect("clicked", lambda *_: self._assign_devices_dialog())
        right.append(move)
        self.group_members = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.group_members.set_margin_start(10)
        right.append(self.group_members)
        page.append(right)
        self.selected_group_id = None
        return page

    def _render_groups(self):
        if self.__dict__.get("group_list") is None:
            return
        self._clear_box(self.group_list)
        valid = {g["id"] for g in self.groups}
        if self.selected_group_id not in valid:
            self.selected_group_id = None
        rows = devmgmt.physical_devices(self.devices, self.groups)
        counts = {}
        for item in rows:
            counts[item["group_id"]] = counts.get(item["group_id"], 0) + 1
        if not self.groups:
            self.group_list.append(make_label("Групп пока нет", "muted"))
        for group in self.groups:
            button = Gtk.ToggleButton(label=f"{group['name']}  ({counts.get(group['id'], 0)})")
            button.set_active(group["id"] == self.selected_group_id)
            button.connect("clicked", lambda _b, gid=group["id"]: self._select_group(gid))
            self.group_list.append(button)
        self._clear_box(self.group_members)
        if self.selected_group_id is None:
            self.group_title.set_text("Выберите группу")
            return
        name = next(g["name"] for g in self.groups if g["id"] == self.selected_group_id)
        self.group_title.set_text(name)
        members = [r for r in rows if r["group_id"] == self.selected_group_id]
        if not members:
            self.group_members.append(make_label("В группе нет устройств", "muted"))
        for item in members:
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            line.append(make_label(f"{item['name']} · {item['host']} · каналов: {item['channels']}"))
            line.append(Gtk.Box(hexpand=True))
            remove = Gtk.Button(label="Убрать из группы")
            remove.connect("clicked", lambda _b, ids=item["ids"]: self._set_group_for(ids, None))
            line.append(remove)
            self.group_members.append(line)

    def _select_group(self, group_id):
        self.selected_group_id = group_id
        self._render_groups()

    def _set_group_for(self, ids, group_id):
        set_device_group(ids, group_id)
        self.refresh()

    def _ask_text(self, title, initial, callback):
        entry = Gtk.Entry(text=initial)
        for margin in ("top", "bottom", "start", "end"):
            getattr(entry, f"set_margin_{margin}")(14)
        dialog = Gtk.Dialog(title=title, transient_for=self, modal=True)
        dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
        dialog.add_button("OK", Gtk.ResponseType.ACCEPT)
        dialog.get_content_area().append(entry)

        def response(dlg, result):
            text = entry.get_text().strip()
            dlg.close()
            if result == Gtk.ResponseType.ACCEPT and text:
                callback(text)

        dialog.connect("response", response)
        dialog.present()

    def _add_group_dialog(self):
        def create(name):
            self.selected_group_id = add_group(name)
            self.refresh()
        self._ask_text("Новая группа", "", create)

    def _rename_group_dialog(self):
        if self.selected_group_id is None:
            self.notify("Сначала выберите группу")
            return
        current = next(g["name"] for g in self.groups if g["id"] == self.selected_group_id)

        def rename(name):
            try:
                rename_group(self.selected_group_id, name)
            except sqlite3.IntegrityError:
                self.notify("Группа с таким названием уже есть")
                return
            self.refresh()
        self._ask_text("Переименовать группу", current, rename)

    def _delete_group_dialog(self):
        if self.selected_group_id is None:
            self.notify("Сначала выберите группу")
            return
        group_id = self.selected_group_id
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.CANCEL, text="Удалить группу? Устройства останутся в каталоге.")
        dialog.add_button("Удалить", Gtk.ResponseType.ACCEPT)

        def response(dlg, result):
            dlg.close()
            if result == Gtk.ResponseType.ACCEPT:
                delete_group(group_id)
                self.selected_group_id = None
                self.refresh()

        dialog.connect("response", response)
        dialog.present()

    def _create_groups_by_device(self):
        rows = devmgmt.physical_devices(self.devices, self.groups)
        if not rows:
            self.notify("Нет устройств")
            return
        for item in rows:
            if item["group_id"] is None:
                set_device_group(item["ids"], add_group(item["name"]))
        self.refresh()

    def _assign_devices_dialog(self):
        if self.selected_group_id is None:
            self.notify("Сначала выберите группу")
            return
        rows = devmgmt.physical_devices(self.devices, self.groups)
        dialog = Gtk.Dialog(title="Устройства для группы", transient_for=self, modal=True)
        dialog.set_default_size(420, 420)
        dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
        dialog.add_button("Добавить", Gtk.ResponseType.ACCEPT)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for margin in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{margin}")(14)
        checks = []
        for item in rows:
            if item["group_id"] == self.selected_group_id:
                continue
            check = Gtk.CheckButton(label=f"{item['name']} · {item['host']}"
                                          + (f" (в группе «{item['group_name']}»)" if item["group_name"] else ""))
            checks.append((check, item["ids"]))
            box.append(check)
        if not checks:
            box.append(make_label("Все устройства уже в этой группе", "muted"))
        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_child(box)
        dialog.get_content_area().append(scroll)
        group_id = self.selected_group_id

        def response(dlg, result):
            ids = [i for check, device_ids in checks if check.get_active() for i in device_ids]
            dlg.close()
            if result == Gtk.ResponseType.ACCEPT and ids:
                self._set_group_for(ids, group_id)

        dialog.connect("response", response)
        dialog.present()
