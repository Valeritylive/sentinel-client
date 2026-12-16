"""Окно «Система»: уровни доступа, видеодомофон, события и правила тревог."""
from __future__ import annotations

import sqlite3

from gi.repository import Gtk

import sentinel_alarms as alarms
import sentinel_people as people
import sentinel_security as security
import sentinel_storage as storage
import sentinel_vendors as vendors
import sentinel_videowall as videowall
import sentinel_widgets as W
from sentinel_sysui import _dialog, _dropdown, _field, _form, _scroll, _spacer, _toolbar


class SystemAccessMixin:
    # ================================================================== уровни доступа
    def _access_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        W.margins(page, 12)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.set_size_request(260, -1)
        left.append(_toolbar(W.label("Уровни доступа", "section-title"), _spacer(),
                             W.button("＋", lambda: self.edit_level(None), flat=True, tooltip="Новый уровень"),
                             W.button("⏲", self.manage_schedules, flat=True, tooltip="Расписания доступа")))
        self.level_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        left.append(_scroll(self.level_list))
        page.append(left)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        right.set_hexpand(True)
        self.access_summary = W.label("", "section-title")
        right.append(_toolbar(self.access_summary, _spacer(),
                              W.button("Назначить отделам…", lambda: self._assign_levels_dialog(departments=True)),
                              W.button("Назначить персонам…", lambda: self._assign_levels_dialog()),
                              W.button("Применить всё", self.apply_all, "red-button")))
        right.append(W.label("После назначения по отделу или уровню нажмите «Применить всё» — персоны и карты будут "
                             "записаны на контроллеры. При назначении в карточке персоны это делается сразу.",
                             "muted", wrap=True))
        self.apply_table = W.Table(("Персона", "Устройство", "Статус", "Сообщение"), selectable=False)
        right.append(_scroll(self.apply_table))
        page.append(right)
        return page

    def refresh_access(self):
        W.clear(self.level_list)
        levels = people.load_access_levels()
        schedules = {s["id"]: s["name"] for s in people.load_schedules()}
        if not levels:
            self.level_list.append(W.label("Уровней нет — нажмите ＋", "muted"))
        for level in levels:
            text = f"▣ {level['name']}\n    дверей: {len(level['doors'])} · {schedules.get(level['schedule_id'], 'Весь день')}"
            button = W.button(text, lambda l=level: self.edit_level(l), "tree-row")
            W.on_right_click(button, lambda w, x, y, l=level: W.popover_menu(w, [
                ("Изменить", lambda: self.edit_level(l)),
                ("Удалить", lambda: self.owner._confirm(f"Удалить уровень «{l['name']}»?", lambda: (
                    people.delete_access_level(l["id"]), self.refresh_access())))], x, y))
            self.level_list.append(button)
        summary = people.apply_summary()
        self.access_summary.set_text(f"С доступом: {summary['authorized']}   ·   Применено: {summary['applied']}   ·   "
                                     f"Ошибки: {summary['failed']}   ·   Ожидают: {summary['pending']}")
        with storage.database() as db:
            rows = [dict(r) for r in db.execute("""SELECT s.*, p.name AS person FROM access_apply_status s
                JOIN persons p ON p.id=s.person_id ORDER BY s.updated_at DESC LIMIT 300""")]
        devices = {d["id"]: d.get("host_name") or d["host"] for d in self.owner.devices}
        titles = {"applied": "Применено", "failed": "Ошибка", "pending": "Ожидает"}
        self.apply_table.set_rows([(r["person"], devices.get(r["device_id"], r["device_id"]),
                                    titles.get(r["status"], r["status"]), r["message"]) for r in rows])

    def _doors(self):
        result = []
        for device in self.owner.devices:
            if device.get("category") == "access":
                for door in range(1, int(device.get("door_count") or 1) + 1):
                    result.append((device, door))
        return result

    def edit_level(self, level):
        schedules = people.load_schedules()
        doors = self._doors()
        dialog = _dialog(self, "Уровень доступа", "Сохранить")
        form = _form()
        name = _field(form, 0, "Название *", Gtk.Entry(text=level["name"] if level else ""))
        schedule = _field(form, 1, "Расписание доступа", _dropdown(
            [s["name"] for s in schedules], next((i for i, s in enumerate(schedules)
                                                 if level and s["id"] == level["schedule_id"]), 0)))
        form.attach(W.label("Точки доступа (двери)", "section-title"), 0, 2, 2, 1)
        checks = []
        current = {(d["device_id"], d["door"]) for d in (level["doors"] if level else [])}
        if not doors:
            form.attach(W.label("Нет контроллеров доступа. Добавьте устройство с типом «Контроль доступа».",
                                "muted", wrap=True), 0, 3, 2, 1)
        for index, (device, door) in enumerate(doors):
            check = Gtk.CheckButton(label=f"{device.get('host_name') or device['host']} · Дверь {door}")
            check.set_active((device["id"], door) in current)
            checks.append((check, device["id"], door))
            form.attach(check, 0, 3 + index, 2, 1)
        dialog.get_content_area().append(_scroll(form))
        dialog.set_default_size(520, 520)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                try:
                    people.save_access_level(name.get_text(), [{"device_id": d, "door": n}
                                                               for c, d, n in checks if c.get_active()],
                                             schedules[schedule.get_selected()]["id"], level["id"] if level else None)
                except (ValueError, sqlite3.IntegrityError) as exc:
                    self.owner.notify(f"Не сохранено: {exc}", error=True)
                    return
                self.refresh_access()
            dlg.close()

        dialog.connect("response", response)
        dialog.present()

    def manage_schedules(self):
        schedules = people.load_schedules()
        dialog = _dialog(self, "Расписания доступа", "Сохранить", 820)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(box, 12)
        choice = _dropdown(["＋ Новое расписание"] + [s["name"] + (" (шаблон)" if s["kind"] == "template" else "")
                                                       for s in schedules])
        name = Gtk.Entry(placeholder_text="Название")
        box.append(_toolbar(choice, name))
        holder = Gtk.Box()
        box.append(holder)
        state = {"editor": None}

        def load(*_args):
            W.clear(holder)
            index = choice.get_selected() - 1
            weekly = schedules[index]["weekly"] if index >= 0 else people.weekdays_only()
            name.set_text(schedules[index]["name"] if index >= 0 else "")
            name.set_sensitive(index < 0 or schedules[index]["kind"] != "template")
            state["editor"] = W.ScheduleEditor(people.cells_from_week(weekly))
            holder.append(state["editor"])

        choice.connect("notify::selected", load)
        load()
        box.append(W.label("Шаблоны изменить нельзя — создайте новое расписание.", "muted"))
        dialog.get_content_area().append(box)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                index = choice.get_selected() - 1
                if index >= 0 and schedules[index]["kind"] == "template":
                    self.owner.notify("Шаблон не изменяется", error=True)
                    return
                try:
                    people.save_schedule(name.get_text(), people.week_from_cells(state["editor"].cells),
                                         schedules[index]["id"] if index >= 0 else None)
                except (ValueError, sqlite3.IntegrityError) as exc:
                    self.owner.notify(str(exc), error=True)
                    return
                self.refresh_access()
            dlg.close()

        dialog.connect("response", response)
        dialog.present()

    def _assign_levels_dialog(self, person_ids=None, departments=False):
        levels = people.load_access_levels()
        if not levels:
            self.owner.notify("Сначала создайте уровень доступа")
            return
        dialog = _dialog(self, "Назначить уровень доступа", "Назначить")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        W.margins(box, 14)
        box.append(W.label("Уровни", "section-title"))
        level_checks = []
        for level in levels:
            check = Gtk.CheckButton(label=level["name"])
            level_checks.append((check, level["id"]))
            box.append(check)
        target_checks = []
        if person_ids is None:
            box.append(W.label("Отделы" if departments else "Персоны", "section-title"))
            targets = people.load_departments() if departments else people.load_persons()
            for target in targets:
                check = Gtk.CheckButton(label=target["name"])
                target_checks.append((check, target["id"]))
                box.append(check)
        replace = Gtk.CheckButton(label="Заменить текущие назначения")
        box.append(replace)
        dialog.get_content_area().append(_scroll(box))
        dialog.set_default_size(440, 520)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                chosen = [lid for c, lid in level_checks if c.get_active()]
                targets = person_ids or [tid for c, tid in target_checks if c.get_active()]
                if departments:
                    people.assign_levels(department_ids=targets, level_ids=chosen, replace=replace.get_active())
                else:
                    people.assign_levels(person_ids=targets, level_ids=chosen, replace=replace.get_active())
                self.refresh_access()
                self.owner.notify("Назначено. Нажмите «Применить всё», чтобы записать на контроллеры.")
            dlg.close()

        dialog.connect("response", response)
        dialog.present()

    def apply_all(self):
        self.owner.apply_access_to_devices(people.load_persons(), self.refresh_access)

    # ================================================================== видеодомофон
    def _intercom_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        W.margins(page, 16)
        settings = storage.get_json_setting("intercom", {"ring_client": True, "max_ring": 30, "max_talk": 120})
        page.append(W.label("Вызов с вызывной панели", "section-title"))
        form = _form()
        ring = Gtk.CheckButton(label="Показывать вызов в клиенте (всплывающее окно с видео панели)")
        ring.set_active(settings["ring_client"])
        form.attach(ring, 0, 0, 2, 1)
        max_ring = _field(form, 1, "Макс. длительность вызова, с", Gtk.SpinButton.new_with_range(10, 120, 5))
        max_ring.set_value(settings["max_ring"])
        max_talk = _field(form, 2, "Макс. длительность разговора, с", Gtk.SpinButton.new_with_range(30, 600, 10))
        max_talk.set_value(settings["max_talk"])
        page.append(form)
        page.append(W.label("Вызовы приходят как события контроля доступа и открывают окно тревоги с видео; "
                            "двустороннее аудио доступно в веб-интерфейсе панели.", "muted", wrap=True))
        page.append(_toolbar(W.button("Сохранить", lambda: (storage.set_json_setting("intercom", {
            "ring_client": ring.get_active(), "max_ring": max_ring.get_value_as_int(),
            "max_talk": max_talk.get_value_as_int()}), self.owner.notify("Сохранено")), "red-button")))
        return page

    # ================================================================== события и тревоги
    def _event_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(page, 12)
        notebook = Gtk.Notebook()
        notebook.set_vexpand(True)
        subscription = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(subscription, 12)
        self.receive_events = Gtk.CheckButton(label="Получать события со всех устройств с автонастройкой")
        self.receive_events.set_active(storage.get_setting("receive_events", "1") == "1")
        self.receive_events.connect("toggled", lambda b: (storage.set_setting("receive_events",
                                                                              "1" if b.get_active() else "0"),
                                                          self.owner.sync_event_subscriptions(),
                                                          self.refresh_rules()))
        subscription.append(self.receive_events)
        subscription.append(W.label("События приходят только от устройств, чей пароль сохранён. Включите нужные "
                                    "детекторы (движение, пересечение линии, ANPR…) и «Уведомить центр наблюдения» "
                                    "в настройках событий самого устройства.", "muted", wrap=True))
        self.subscription_table = W.Table(("Устройство", "Адрес", "Подписка"), selectable=False)
        subscription.append(_scroll(self.subscription_table))
        notebook.append_page(subscription, W.label("Подписка на события"))

        rules = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(rules, 12)
        rules.append(_toolbar(W.button("＋ Добавить", lambda: self.edit_rule(None), "red-button"),
                              W.button("Удалить", self.delete_rules),
                              W.button("Вкл/выкл", self.toggle_rules)))
        self.rule_table = W.Table(("Название", "Событие", "Источники", "Приоритет", "Действия", "Включено"),
                                  on_activate=lambda rid: self.edit_rule(rid))
        rules.append(_scroll(self.rule_table))
        notebook.append_page(rules, W.label("Настройка тревог"))
        page.append(notebook)
        notebook.set_current_page(1)
        return page

    def refresh_rules(self):
        rules = alarms.load_rules()
        self.rules = {r["id"]: r for r in rules}
        rows = []
        for rule in rules:
            sources = "Все" if rule["sources"] == "all" else f"{len(rule['sources'])} источн."
            link = rule["linkage"]
            actions = [name for key, name in (("popup", "окно"), ("capture", "снимок"), ("email", "email"))
                       if link.get(key)]
            if link.get("alarm_outputs"):
                actions.append(f"выходы: {len(link['alarm_outputs'])}")
            if link.get("record_seconds"):
                actions.append("запись")
            rows.append((rule["name"], alarms.event_title(rule["event_type"]), sources,
                         alarms.PRIORITIES[rule["priority"]], ", ".join(actions) or "—",
                         "да" if rule["enabled"] else "нет"))
        self.rule_table.set_rows(rows, [r["id"] for r in rules])
        endpoints = self.owner._endpoints()
        self.subscription_table.set_rows([(d.get("host_name") or d["name"], f"{host}:{port}",
                                           "активна" if (host, port) in self.owner.event_workers else
                                           ("нет пароля" if d["id"] not in self.owner.session_credentials else "выкл"))
                                          for (host, port), d in endpoints.items()])

    def delete_rules(self):
        ids = self.rule_table.selected()
        if ids:
            self.owner._confirm(f"Удалить правил: {len(ids)}?", lambda: (
                [alarms.delete_rule(i) for i in ids], self.refresh_rules()))

    def toggle_rules(self):
        for rule_id in self.rule_table.selected():
            alarms.set_rule_enabled(rule_id, not self.rules[rule_id]["enabled"])
        self.refresh_rules()

    def edit_rule(self, rule_id):
        rule = self.rules.get(rule_id) if rule_id else None
        dialog = _dialog(self, "Тревога" if rule else "Добавить тревогу", "Готово", 720)
        notebook = Gtk.Notebook()
        notebook.set_vexpand(True)

        # 1 — событие
        event_box = _form()
        name = _field(event_box, 0, "Название *", Gtk.Entry(text=rule["name"] if rule else ""))
        type_keys = [key for _group, keys in alarms.EVENT_GROUPS for key in keys]
        type_titles = [f"{group} · {alarms.EVENT_TYPES[key][0]}" for group, keys in alarms.EVENT_GROUPS for key in keys]
        event_type = _field(event_box, 1, "Событие *", _dropdown(type_titles, type_keys.index(rule["event_type"])
                                                                 if rule else 0))
        priority = _field(event_box, 2, "Приоритет", _dropdown(list(alarms.PRIORITIES.values()),
                                                               list(alarms.PRIORITIES).index(rule["priority"])
                                                               if rule else 1))
        lists = people.load_vehicle_lists()
        list_label = W.label("Списки ТС (для ANPR)", "section-title")
        event_box.attach(list_label, 0, 3, 2, 1)
        list_checks = []
        for index, item in enumerate(lists):
            check = Gtk.CheckButton(label=item["name"])
            check.set_active(not rule or rule["vehicle_lists"] == "all" or item["id"] in rule["vehicle_lists"])
            list_checks.append((check, item["id"]))
            event_box.attach(check, 0, 4 + index, 2, 1)
        row = 4 + len(lists)
        event_box.attach(W.label("Источники", "section-title"), 0, row, 2, 1)
        all_sources = Gtk.CheckButton(label="Все источники")
        all_sources.set_active(not rule or rule["sources"] == "all")
        event_box.attach(all_sources, 0, row + 1, 2, 1)
        source_checks = []
        for index, device in enumerate(self.owner.devices):
            check = Gtk.CheckButton(label=f"{device['name']} · {device['host']}")
            check.set_active(bool(rule) and rule["sources"] != "all" and device["id"] in rule["sources"])
            source_checks.append((check, device["id"]))
            event_box.attach(check, 0, row + 2 + index, 2, 1)

        def update_sources(*_args):
            for check, _id in source_checks:
                check.set_sensitive(not all_sources.get_active())
            is_anpr = type_keys[event_type.get_selected()] in ("anpr_matched", "anpr_mismatched")
            list_label.set_visible(is_anpr)
            for check, _id in list_checks:
                check.set_visible(is_anpr)

        all_sources.connect("toggled", update_sources)
        event_type.connect("notify::selected", update_sources)
        update_sources()
        notebook.append_page(_scroll(event_box), W.label("1. Событие"))

        # 2 — расписание
        schedules = people.load_schedules()
        schedule_box = _form()
        schedule = _field(schedule_box, 0, "Активно по расписанию", _dropdown(
            [s["name"] for s in schedules], next((i for i, s in enumerate(schedules)
                                                 if rule and s["id"] == rule["schedule_id"]), 0)))
        schedule_box.attach(W.label("Расписания создаются в «Уровень доступа» → ⏲.", "muted"), 0, 1, 2, 1)
        notebook.append_page(schedule_box, W.label("2. Расписание"))

        # 3 — получатели
        users = security.load_users() or [{"username": "admin"}]
        recipient_box = _form()
        recipient_checks = []
        for index, user in enumerate(users):
            check = Gtk.CheckButton(label=user["username"])
            check.set_active(not rule or user["username"] in rule["recipients"])
            recipient_checks.append((check, user["username"]))
            recipient_box.attach(check, 0, index, 2, 1)
        recipient_box.attach(W.label("Новых пользователей добавьте в существующие тревоги вручную.", "muted"),
                             0, len(users), 2, 1)
        notebook.append_page(recipient_box, W.label("3. Получатели"))

        # 4 — действия
        link = dict(alarms.DEFAULT_LINKAGE, **(rule["linkage"] if rule else {}))
        actions = _form()
        popup = Gtk.CheckButton(label="Всплывающее окно")
        popup.set_active(link["popup"])
        capture = Gtk.CheckButton(label="Снимок с камеры-источника")
        capture.set_active(link["capture"])
        actions.attach(popup, 0, 0, 2, 1)
        actions.attach(capture, 0, 1, 2, 1)
        record = _field(actions, 2, "Запись тревожного видео, с (0 — нет)", Gtk.SpinButton.new_with_range(0, 600, 5))
        record.set_value(link["record_seconds"])
        email = Gtk.CheckButton(label="Отправить email")
        email.set_active(link["email"])
        actions.attach(email, 0, 3, 2, 1)
        email_to = _field(actions, 4, "Адреса (через запятую)", Gtk.Entry(text=link["email_to"]))
        ptz_preset = _field(actions, 5, "PTZ: перейти к пресету источника (0 — нет)",
                            Gtk.SpinButton.new_with_range(0, 300, 1))
        ptz_preset.set_value((link.get("ptz") or {}).get("preset", 0))
        actions.attach(W.label("Тревожные выходы (шлагбаум, сирена)", "section-title"), 0, 6, 2, 1)
        outputs = [dict(o) for o in link["alarm_outputs"]]
        outputs_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        actions.attach(outputs_box, 0, 7, 2, 1)
        hosts = []
        seen = set()
        for device in self.owner.devices:
            if vendors.supports(device, "alarm_output") and device["host"] not in seen:
                seen.add(device["host"])
                hosts.append(device)

        def render_outputs():
            W.clear(outputs_box)
            names = {d["id"]: d.get("host_name") or d["host"] for d in self.owner.devices}
            for index, output in enumerate(outputs):
                closing = f"автозакрытие {output['auto_close']} с" if output["auto_close"] else "закрыть вручную"
                outputs_box.append(_toolbar(W.label(f"{names.get(output['device_id'], '?')} · выход "
                                                    f"{output['output']} · {closing}"), _spacer(),
                                            W.button("✕", lambda i=index: (outputs.pop(i), render_outputs()), flat=True)))
            if hosts:
                device_choice = _dropdown([d.get("host_name") or d["host"] for d in hosts])
                number = Gtk.SpinButton.new_with_range(1, 16, 1)
                auto_close = Gtk.SpinButton.new_with_range(0, 600, 1)
                auto_close.set_value(10)
                outputs_box.append(_toolbar(device_choice, W.label("выход"), number, W.label("автозакр., с"),
                                            auto_close, W.button("Добавить", lambda: (outputs.append({
                                                "device_id": hosts[device_choice.get_selected()]["id"],
                                                "output": number.get_value_as_int(),
                                                "auto_close": auto_close.get_value_as_int()}), render_outputs()))))

        render_outputs()
        walls = videowall.load_walls()
        wall_ids = [None] + [w["id"] for w in walls]
        wall_choice = _field(actions, 8, "На видеостену (экран тревог)", _dropdown(
            ["Нет"] + [w["name"] for w in walls],
            wall_ids.index(link.get("wall")) if link.get("wall") in wall_ids else 0))
        notebook.append_page(_scroll(actions), W.label("4. Действия"))
        dialog.get_content_area().append(notebook)
        dialog.set_default_size(720, 600)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                key = type_keys[event_type.get_selected()]
                sources = "all" if all_sources.get_active() else [i for c, i in source_checks if c.get_active()]
                chosen_lists = [i for c, i in list_checks if c.get_active()]
                data = {"name": name.get_text(), "event_type": key, "enabled": rule["enabled"] if rule else True,
                        "priority": list(alarms.PRIORITIES)[priority.get_selected()], "sources": sources,
                        "vehicle_lists": "all" if len(chosen_lists) == len(lists) else chosen_lists,
                        "schedule_id": schedules[schedule.get_selected()]["id"],
                        "recipients": [u for c, u in recipient_checks if c.get_active()],
                        "linkage": {"popup": popup.get_active(), "capture": capture.get_active(),
                                    "record_seconds": record.get_value_as_int(), "alarm_outputs": outputs,
                                    "email": email.get_active(), "email_to": email_to.get_text().strip(),
                                    "ptz": ({"device_id": sources[0] if sources != "all" and sources else None,
                                             "preset": ptz_preset.get_value_as_int()}
                                            if ptz_preset.get_value_as_int() else None),
                                    "wall": wall_ids[wall_choice.get_selected()]}}
                try:
                    alarms.save_rule(data, rule_id)
                except (ValueError, sqlite3.IntegrityError) as exc:
                    self.owner.notify(f"Не сохранено: {exc}", error=True)
                    return
                alarms.log_operation(self.owner.session.username, "Сохранение правила тревоги", data["name"])
                self.refresh_rules()
            dlg.close()

        dialog.connect("response", response)
        dialog.present()
