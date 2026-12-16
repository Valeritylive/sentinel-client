"""Окно «Система»: персоны и транспорт."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from gi.repository import Gtk

import sentinel_alarms as alarms
import sentinel_people as people
import sentinel_widgets as W
from sentinel_sysui import _dialog, _dropdown, _field, _form, _scroll, _spacer, _toolbar


class SystemPeopleMixin:
    # ================================================================== персоны
    def _persons_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        W.margins(page, 12)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.set_size_request(230, -1)
        left.append(_toolbar(W.label("Отделы", "section-title"), _spacer(),
                             W.button("＋", self.add_department, flat=True, tooltip="Добавить отдел")))
        self.department_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        left.append(_scroll(self.department_list))
        page.append(left)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        right.set_hexpand(True)
        self.person_search = Gtk.SearchEntry(placeholder_text="Имя, ID, карта, телефон")
        self.person_search.connect("search-changed", lambda *_: self.refresh_persons())
        right.append(_toolbar(W.button("＋ Добавить", lambda: self.edit_person(None), "red-button"),
                              W.button("Удалить", self.delete_persons),
                              W.button("Импорт", self.import_persons), W.button("Экспорт", self.export_persons),
                              W.button("Назначить уровень доступа", self.assign_selected_persons),
                              _spacer(), self.person_search))
        self.person_table = W.Table(("Имя", "ID", "Отдел", "Карты", "PIN", "Телефон", "Действует до"),
                                    on_activate=lambda pid: self.edit_person(pid))
        right.append(_scroll(self.person_table))
        page.append(right)
        self.selected_department = None
        return page

    def refresh_persons(self):
        departments = people.load_departments()
        W.clear(self.department_list)
        root_id = departments[0]["id"]
        for department in departments:
            selected = (self.selected_department or root_id) == department["id"]
            button = W.button(("▾ " if department["id"] == root_id else "   ▸ ") + department["name"],
                              lambda d=department["id"]: self._select_department(d), "tree-row")
            if selected:
                button.add_css_class("selected")
            if department["id"] != root_id:
                W.on_right_click(button, lambda w, x, y, d=department: W.popover_menu(w, [
                    ("Переименовать", lambda: self.owner._ask_text("Отдел", d["name"], lambda n: (
                        people.rename_department(d["id"], n), self.refresh_persons()))),
                    ("Удалить", lambda: self.owner._confirm(f"Удалить отдел «{d['name']}»? Персоны перейдут в корень.",
                                                            lambda: (people.delete_department(d["id"]),
                                                                     self.refresh_persons())))], x, y))
            self.department_list.append(button)
        department = None if (self.selected_department in (None, root_id)) else self.selected_department
        persons = people.load_persons(department, self.person_search.get_text().strip())
        names = {d["id"]: d["name"] for d in departments}
        self.persons = {p["id"]: p for p in persons}
        self.person_table.set_rows([(p["name"], p["employee_no"], names.get(p["department_id"], "—"),
                                     " ".join(p["cards"]) or "—", "есть" if p["pin"] else "—", p["phone"] or "—",
                                     p["valid_to"]) for p in persons], [p["id"] for p in persons])

    def _select_department(self, department_id):
        self.selected_department = department_id
        self.refresh_persons()

    def add_department(self):
        self.owner._ask_text("Новый отдел", "", lambda name: (people.add_department(name), self.refresh_persons()))

    def edit_person(self, person_id):
        person = (self.persons if hasattr(self, "persons") else {}).get(person_id) if person_id else None
        departments = people.load_departments()
        dialog = _dialog(self, "Персона" if person else "Добавить персону", "Сохранить", 560)
        form = _form()
        name = _field(form, 0, "Имя *", Gtk.Entry(text=person["name"] if person else ""))
        number = _field(form, 1, "ID персоны", Gtk.Entry(text=person["employee_no"] if person else
                                                          people.next_employee_no()))
        default_department = person["department_id"] if person else (self.selected_department or departments[0]["id"])
        department = _field(form, 2, "Отдел", _dropdown([d["name"] for d in departments],
                                                        next((i for i, d in enumerate(departments)
                                                              if d["id"] == default_department), 0)))
        gender = _field(form, 3, "Пол", _dropdown(["—", "Мужской", "Женский"],
                                                  ["", "Мужской", "Женский"].index(person["gender"])
                                                  if person and person["gender"] in ("Мужской", "Женский") else 0))
        phone = _field(form, 4, "Телефон", Gtk.Entry(text=person["phone"] if person else ""))
        email = _field(form, 5, "Email", Gtk.Entry(text=person["email"] if person else ""))
        start_default, end_default = people._default_validity()
        valid_from = _field(form, 6, "Действует с", Gtk.Entry(text=person["valid_from"] if person else start_default))
        valid_to = _field(form, 7, "Действует до", Gtk.Entry(text=person["valid_to"] if person else end_default))
        form.attach(W.label("Учётные данные", "section-title"), 0, 8, 2, 1)
        cards = _field(form, 9, "Карты (через пробел)", Gtk.Entry(text=" ".join(person["cards"]) if person else ""))
        pin = _field(form, 10, "PIN-код", Gtk.PasswordEntry(show_peek_icon=True))
        if person:
            pin.set_text(person["pin"])
        form.attach(W.label("Номер карты можно ввести вручную или считать считывателем, работающим как клавиатура. "
                            "Отпечатки и радужка регистрируются на самом терминале.", "muted", wrap=True), 0, 11, 2, 1)
        levels = people.load_access_levels()
        current = {lvl["id"] for lvl in people.effective_levels(person)} if person else set()
        level_checks = []
        if levels:
            form.attach(W.label("Уровни доступа", "section-title"), 0, 12, 2, 1)
            for index, level in enumerate(levels):
                check = Gtk.CheckButton(label=level["name"])
                check.set_active(level["id"] in current)
                level_checks.append((check, level["id"]))
                form.attach(check, 0, 13 + index, 2, 1)
        remark = _field(form, 14 + len(levels), "Примечание", Gtk.Entry(text=person["remark"] if person else ""))
        dialog.get_content_area().append(_scroll(form))
        dialog.set_default_size(560, 680)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                data = {"name": name.get_text(), "employee_no": number.get_text(),
                        "department_id": departments[department.get_selected()]["id"],
                        "gender": ["", "Мужской", "Женский"][gender.get_selected()], "phone": phone.get_text(),
                        "email": email.get_text(), "valid_from": valid_from.get_text().strip(),
                        "valid_to": valid_to.get_text().strip(), "cards": cards.get_text().split(),
                        "pin": pin.get_text(), "remark": remark.get_text()}
                try:
                    saved_id = people.save_person(data, person_id)
                except (ValueError, sqlite3.IntegrityError) as exc:
                    self.owner.notify(f"Не сохранено: {exc}", error=True)
                    return
                chosen = [lid for check, lid in level_checks if check.get_active()]
                people.assign_levels(person_ids=[saved_id], level_ids=chosen, replace=True)
                alarms.log_operation(self.owner.session.username, "Сохранение персоны", data["name"])
                self.refresh_persons()
                if chosen:
                    person_row = next(p for p in people.load_persons() if p["id"] == saved_id)
                    self.owner.apply_access_to_devices([person_row], self.refresh_access)
            dlg.close()

        dialog.connect("response", response)
        dialog.present()

    def delete_persons(self):
        ids = self.person_table.selected()
        if not ids:
            self.owner.notify("Отметьте персон")
            return
        self.owner._confirm(f"Удалить персон: {len(ids)}? С контроллеров их нужно удалить отдельно "
                            "(повторное «Применить» не создаст их снова).",
                            lambda: (people.delete_persons(ids), self.refresh_persons()))

    def import_persons(self):
        chooser = Gtk.FileChooserNative.new("Импорт персон (CSV)", self, Gtk.FileChooserAction.OPEN, "Импорт", "Отмена")
        self._chooser = chooser

        def done(native, response):
            file = native.get_file()
            native.destroy()
            if response == Gtk.ResponseType.ACCEPT and file:
                with open(file.get_path(), encoding="utf-8-sig", newline="") as handle:
                    added, errors = people.import_persons_csv(handle)
                self.refresh_persons()
                self.owner.notify(f"Импортировано: {added}" + (f". Ошибки: {'; '.join(errors[:3])}" if errors else ""),
                                  error=bool(errors))

        chooser.connect("response", done)
        chooser.show()

    def export_persons(self):
        path = Path.home() / datetime.now().strftime("sentinel_persons_%Y%m%d.csv")
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            people.export_persons_csv(people.load_persons(), people.load_departments(), handle)
        self.owner.notify(f"Сохранено: {path}")

    def assign_selected_persons(self):
        ids = self.person_table.selected()
        if not ids:
            self.owner.notify("Отметьте персон")
            return
        self._assign_levels_dialog(person_ids=ids)

    # ================================================================== транспорт
    def _vehicles_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        W.margins(page, 12)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.set_size_request(230, -1)
        left.append(_toolbar(W.label("Списки ТС", "section-title"), _spacer(),
                             W.button("＋", lambda: self.owner._ask_text("Новый список ТС", "", lambda n: (
                                 people.add_vehicle_list(n), self.refresh_vehicles())), flat=True)))
        self.vehicle_lists_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        left.append(_scroll(self.vehicle_lists_box))
        page.append(left)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        right.set_hexpand(True)
        self.vehicle_search = Gtk.SearchEntry(placeholder_text="Номер, владелец, марка")
        self.vehicle_search.connect("search-changed", lambda *_: self.refresh_vehicles())
        right.append(_toolbar(W.button("＋ Добавить ТС", lambda: self.edit_vehicle(None), "red-button"),
                              W.button("Удалить", self.delete_vehicles),
                              W.button("Переместить в список…", self.move_vehicles),
                              W.button("Импорт", self.import_vehicles), W.button("Экспорт", self.export_vehicles),
                              _spacer(), self.vehicle_search))
        right.append(W.label("Для правил «ANPR: номер из списка / не из списка» нужны камеры с распознаванием номеров. "
                             "Номера сравниваются без пробелов и дефисов, кириллица = латиница.", "muted", wrap=True))
        self.vehicle_table = W.Table(("Номер", "Список", "Марка", "Тип", "Цвет", "Владелец", "Персона"),
                                     on_activate=lambda vid: self.edit_vehicle(vid))
        right.append(_scroll(self.vehicle_table))
        page.append(right)
        self.selected_vehicle_list = None
        return page

    def refresh_vehicles(self):
        lists = people.load_vehicle_lists()
        W.clear(self.vehicle_lists_box)
        all_button = W.button("▾ Все списки", lambda: self._select_vehicle_list(None), "tree-row")
        if self.selected_vehicle_list is None:
            all_button.add_css_class("selected")
        self.vehicle_lists_box.append(all_button)
        for item in lists:
            button = W.button("   ▸ " + item["name"], lambda i=item["id"]: self._select_vehicle_list(i), "tree-row")
            if item["id"] == self.selected_vehicle_list:
                button.add_css_class("selected")
            W.on_right_click(button, lambda w, x, y, i=item: W.popover_menu(w, [
                ("Удалить список и его ТС", lambda: self.owner._confirm(f"Удалить список «{i['name']}»?", lambda: (
                    people.delete_vehicle_list(i["id"]), self._select_vehicle_list(None))))], x, y))
            self.vehicle_lists_box.append(button)
        vehicles = people.load_vehicles(self.selected_vehicle_list, self.vehicle_search.get_text().strip())
        self.vehicles = {v["id"]: v for v in vehicles}
        self.vehicle_table.set_rows([(v["plate"], v["list_name"], v["brand"] or "—", v["vehicle_type"] or "—",
                                      v["color"] or "—", v["owner"] or "—", v["person_name"] or "—")
                                     for v in vehicles], [v["id"] for v in vehicles])

    def _select_vehicle_list(self, list_id):
        self.selected_vehicle_list = list_id
        self.refresh_vehicles()

    def edit_vehicle(self, vehicle_id):
        vehicle = self.vehicles.get(vehicle_id) if vehicle_id else None
        lists = people.load_vehicle_lists()
        persons = people.load_persons()
        dialog = _dialog(self, "Транспортное средство", "Сохранить")
        form = _form()
        plate = _field(form, 0, "Номер *", Gtk.Entry(text=vehicle["plate"] if vehicle else ""))
        default_list = vehicle["list_id"] if vehicle else (self.selected_vehicle_list or lists[0]["id"])
        list_choice = _field(form, 1, "Список *", _dropdown([item["name"] for item in lists],
                                                            next((i for i, item in enumerate(lists)
                                                                  if item["id"] == default_list), 0)))
        brand = _field(form, 2, "Марка", Gtk.Entry(text=vehicle["brand"] if vehicle else ""))
        kind = _field(form, 3, "Тип", Gtk.Entry(text=vehicle["vehicle_type"] if vehicle else "",
                                               placeholder_text="седан, грузовик…"))
        color = _field(form, 4, "Цвет", Gtk.Entry(text=vehicle["color"] if vehicle else ""))
        owner = _field(form, 5, "Владелец", Gtk.Entry(text=vehicle["owner"] if vehicle else ""))
        person = _field(form, 6, "Связанная персона", _dropdown(["—"] + [f"{p['name']} ({p['employee_no']})"
                                                                         for p in persons],
                                                                next((i + 1 for i, p in enumerate(persons)
                                                                      if vehicle and p["id"] == vehicle["person_id"]), 0)))
        valid_from = _field(form, 7, "Действует с", Gtk.Entry(text=vehicle["valid_from"] if vehicle else "",
                                                               placeholder_text="ГГГГ-ММ-ДД ЧЧ:ММ (необязательно)"))
        valid_to = _field(form, 8, "Действует до", Gtk.Entry(text=vehicle["valid_to"] if vehicle else ""))
        dialog.get_content_area().append(form)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                data = {"plate": plate.get_text(), "list_id": lists[list_choice.get_selected()]["id"],
                        "brand": brand.get_text(), "vehicle_type": kind.get_text(), "color": color.get_text(),
                        "owner": owner.get_text(), "valid_from": valid_from.get_text().strip(),
                        "valid_to": valid_to.get_text().strip(),
                        "person_id": persons[person.get_selected() - 1]["id"] if person.get_selected() > 0 else None}
                try:
                    people.save_vehicle(data, vehicle_id)
                except ValueError as exc:
                    self.owner.notify(str(exc), error=True)
                    return
                except sqlite3.IntegrityError:
                    self.owner.notify("Этот номер уже есть в списке", error=True)
                    return
                self.refresh_vehicles()
            dlg.close()

        dialog.connect("response", response)
        dialog.present()

    def delete_vehicles(self):
        ids = self.vehicle_table.selected()
        if ids:
            self.owner._confirm(f"Удалить ТС: {len(ids)}?", lambda: (people.delete_vehicles(ids),
                                                                    self.refresh_vehicles()))

    def move_vehicles(self):
        ids = self.vehicle_table.selected()
        if not ids:
            self.owner.notify("Отметьте ТС")
            return
        lists = people.load_vehicle_lists()
        dialog = _dialog(self, "Переместить в список", "Переместить")
        form = _form()
        choice = _field(form, 0, "Список", _dropdown([item["name"] for item in lists]))
        dialog.get_content_area().append(form)
        dialog.connect("response", lambda dlg, r: (dlg.close(), r == Gtk.ResponseType.ACCEPT and (
            people.move_vehicles(ids, lists[choice.get_selected()]["id"]), self.refresh_vehicles())))
        dialog.present()

    def import_vehicles(self):
        chooser = Gtk.FileChooserNative.new("Импорт ТС (CSV)", self, Gtk.FileChooserAction.OPEN, "Импорт", "Отмена")
        self._chooser = chooser

        def done(native, response):
            file = native.get_file()
            native.destroy()
            if response == Gtk.ResponseType.ACCEPT and file:
                default = self.selected_vehicle_list or people.load_vehicle_lists()[0]["id"]
                with open(file.get_path(), encoding="utf-8-sig", newline="") as handle:
                    added, errors = people.import_vehicles_csv(handle, default)
                self.refresh_vehicles()
                self.owner.notify(f"Импортировано: {added}" + (f". Ошибки: {'; '.join(errors[:3])}" if errors else ""),
                                  error=bool(errors))

        chooser.connect("response", done)
        chooser.show()

    def export_vehicles(self):
        path = Path.home() / datetime.now().strftime("sentinel_vehicles_%Y%m%d.csv")
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            people.export_vehicles_csv(people.load_vehicles(), handle)
        self.owner.notify(f"Сохранено: {path}")
