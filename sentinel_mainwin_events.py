"""Главное окно: тревоги, центр событий, дашборд и отчёты."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path

from gi.repository import Gtk

import sentinel_alarms as alarms
import sentinel_reports as reports
import sentinel_storage as storage
import sentinel_vendors as vendors
import sentinel_widgets as W


class EventsPanelMixin:
    def show_event_card(self, event, moment=None):
        if getattr(self, "event_card_window", None) is not None:
            self.event_card_window.destroy()
        window = Gtk.Window(title="Событие", transient_for=self)
        window.set_default_size(460, -1)
        self.event_card_window = window
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(box, 14)
        box.append(W.label(event.get("title") or alarms.event_title(event.get("event_type", "")), "section-title"))
        when = (moment.strftime("%Y-%m-%d %H:%M:%S") if moment else event.get("time", "")[:19].replace("T", " "))
        box.append(W.label(f"{when} · {event.get('device_name') or '—'}"
                           + (f" · канал {event['channel']}" if event.get("channel") else ""), "muted"))
        picture_path = event.get("picture_path") or ""
        if picture_path and os.path.isfile(picture_path):
            picture = Gtk.Picture.new_for_filename(picture_path)
            picture.set_can_shrink(True)
            picture.set_size_request(420, 236)
            box.append(picture)
        try:
            details = json.loads(event.get("details") or "{}")
        except (TypeError, json.JSONDecodeError):
            details = {}
        for key in ("licensePlate", "vehicleList", "name", "employeeNo", "targetType", "regionID"):
            if details.get(key):
                box.append(W.label(f"{key}: {details[key]}", "muted"))
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        actions.set_halign(Gtk.Align.END)
        if moment is not None:
            actions.append(W.button("↺ С начала события", lambda: self.timeline_seek(moment - timedelta(seconds=5))))
        actions.append(W.button("Закрыть", window.destroy))
        box.append(actions)
        window.set_child(box)
        window.connect("destroy", lambda *_a: setattr(self, "event_card_window", None))
        window.present()

    def _timeline_loaded(self, key, segments, token):
        self.timeline_cache[key] = (time.monotonic(), segments)
        if token is self.timeline_token:
            self.timeline.model.segments = segments
            self.timeline.queue_draw()
        return False

    # ================================================================== правая панель
    def _set_event_category(self, key):
        self.event_category = key
        self._refresh_event_panel()

    def _refresh_alarm_panel(self):
        if not hasattr(self, "alarm_list"):
            return
        W.clear(self.alarm_list)
        priority = [None, "high", "medium", "low"][min(3, self.alarm_priority_filter.get_selected())]
        status = "unacknowledged" if self.alarm_status_filter.get_selected() == 1 else None
        records = alarms.load_alarm_records(100, status=status, priority=priority)
        if not records:
            empty = W.label("⚐\nНет тревог", "empty-state", 0.5)
            empty.set_justify(Gtk.Justification.CENTER)
            self.alarm_list.append(empty)
        for record in records:
            row = Gtk.Button()
            row.add_css_class("alarm-row")
            row.set_has_frame(False)
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            head.append(W.label("●", f"prio-{record['priority']}"))
            title = W.label(record["rule_name"] or alarms.event_title(record["event_type"]), "section-title")
            title.set_ellipsize(3)
            title.set_hexpand(True)
            head.append(title)
            if record["status"] == "unacknowledged":
                head.append(W.label("new", "badge"))
            content.append(head)
            content.append(W.label(record["device_name"] or "—", "muted"))
            content.append(W.label(record["time"][:19].replace("T", " "), "muted"))
            row.set_child(content)
            row.connect("clicked", lambda _b, r=record: self.show_alarm_details(r["id"]))
            self.alarm_list.append(row)
        open_count = alarms.unacknowledged_count()
        self.alarm_tab.set_label(f"⚑ Тревога ({open_count})" if open_count else "⚑ Тревога")

    def _refresh_event_panel(self):
        if not hasattr(self, "event_list"):
            return
        W.clear(self.event_list)
        events = alarms.load_events(100, category=self.event_category)
        if not events:
            self.event_list.append(W.label("Нет событий", "empty-state", 0.5))
        icons = {"event": "▣", "person": "☺", "vehicle": "⛟"}
        for event in events:
            try:
                details = json.loads(event["details"])
            except json.JSONDecodeError:
                details = {}
            row = Gtk.Button()
            row.add_css_class("alarm-row")
            row.set_has_frame(False)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            line = f"{icons.get(event['category'], '▣')} {alarms.event_title(event['event_type'])}"
            if details.get("licensePlate"):
                line += f" · {details['licensePlate']}"
            box.append(W.label(line, "section-title"))
            box.append(W.label(f"{event['device_name']} · CH {event['channel']}", "muted"))
            box.append(W.label(event["time"][:19].replace("T", " "), "muted"))
            row.set_child(box)
            item = {"device_id": event["device_id"], "time": event["time"], "device": event["device_name"],
                    "channel": event["channel"]}
            row.connect("clicked", lambda _b, e=item: self._open_alarm_video(e))
            self.event_list.append(row)

    def batch_acknowledge(self):
        records = alarms.load_alarm_records(1000, status="unacknowledged")
        if not records:
            self.notify("Нет неподтверждённых тревог")
            return
        self._confirm(f"Подтвердить все тревоги ({len(records)})?", lambda: (
            alarms.acknowledge([r["id"] for r in records], self.session.username),
            self._refresh_alarm_panel(), self._update_status_bar()), "Подтвердить")

    def trigger_user_event(self):
        event = {"time": datetime.now().astimezone().isoformat(timespec="seconds"), "device_id": None,
                 "device_name": f"Оператор {self.session.username}", "channel": "", "raw_type": "user_defined",
                 "event_type": "user", "category": "event", "state": "active", "plate": "", "details": {}}
        self.handle_event(event)
        self.notify("Пользовательское событие отправлено в обработку тревог")

    # ------------------------------------------------------------------ окно «Подробности тревоги»
    def show_alarm_details(self, record_id):
        record = alarms.get_alarm_record(record_id)
        if not record:
            return
        if self.alarm_details_window is not None:
            self.alarm_details_window.destroy()
        window = Gtk.Window(title="Подробности тревоги", transient_for=self)
        window.set_default_size(*self._initial_window_size(860, 560))
        self.alarm_details_window = window
        try:
            details = json.loads(record["details"])
        except json.JSONDecodeError:
            details = {}
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        W.margins(body, 14)
        info = Gtk.Grid(column_spacing=10, row_spacing=7)
        info.attach(W.label("⚑ " + (record["rule_name"] or alarms.event_title(record["event_type"])),
                            "section-title"), 0, 0, 2, 1)
        rows = [("Тип события", alarms.event_title(record["event_type"])),
                ("Источник", record["device_name"] or "—"), ("Канал", record["channel"] or "—"),
                ("Время", record["time"][:19].replace("T", " "))]
        if details.get("licensePlate"):
            rows.append(("Номер ТС", details["licensePlate"]))
        if details.get("vehicleList"):
            rows.append(("Список ТС", details["vehicleList"]))
        for key in ("vehicleType", "color", "employeeNoString", "cardNo"):
            if details.get(key):
                rows.append(({"vehicleType": "Тип ТС", "color": "Цвет", "employeeNoString": "ID персоны",
                              "cardNo": "Карта"}[key], details[key]))
        rows.append(("Статус", alarms.STATUS_TITLES.get(record["status"], record["status"])))
        if record["acknowledged_by"]:
            rows.append(("Подтвердил", f"{record['acknowledged_by']} · {record['acknowledged_at'][:16]}"))
        for index, (title, value) in enumerate(rows, start=1):
            info.attach(W.label(title, "muted"), 0, index, 1, 1)
            info.attach(W.label(str(value)), 1, index, 1, 1)
        base = len(rows) + 1
        priority = Gtk.DropDown.new_from_strings(list(alarms.PRIORITIES.values()))
        priority.set_selected(list(alarms.PRIORITIES).index(record["priority"])
                              if record["priority"] in alarms.PRIORITIES else 1)
        category = Gtk.DropDown.new_from_strings([c or "—" for c in alarms.CATEGORIES])
        category.set_selected(alarms.CATEGORIES.index(record["category"]) if record["category"] in alarms.CATEGORIES else 0)
        remarks = Gtk.TextView()
        remarks.get_buffer().set_text(record["remarks"] or "")
        remarks.set_size_request(240, 70)
        info.attach(W.label("Приоритет", "muted"), 0, base, 1, 1)
        info.attach(priority, 1, base, 1, 1)
        info.attach(W.label("Категория", "muted"), 0, base + 1, 1, 1)
        info.attach(category, 1, base + 1, 1, 1)
        info.attach(W.label("Примечание", "muted"), 0, base + 2, 1, 1)
        info.attach(remarks, 1, base + 2, 1, 1)
        body.append(info)

        notebook = Gtk.Notebook()
        notebook.set_hexpand(True)
        notebook.set_vexpand(True)
        picture_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        if record["picture_path"] and Path(record["picture_path"]).is_file():
            picture = Gtk.Picture.new_for_filename(record["picture_path"])
            W.fit_contain(picture)
            picture.set_vexpand(True)
            picture_page.append(picture)
        else:
            picture_page.append(W.label("Нет снимка. Включите «Снимок» в действиях правила тревоги.",
                                        "empty-state", 0.5, True))
        notebook.append_page(picture_page, W.label("Изображение"))
        video_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        video_page.set_valign(Gtk.Align.CENTER)
        event_item = {"device_id": record["device_id"], "time": record["time"], "device": record["device_name"],
                      "channel": record["channel"]}
        video_page.append(W.label("Видео ±30 секунд вокруг тревоги откроется в выбранном окне просмотра.",
                                  "muted", 0.5, True))
        play = W.button("▶ Воспроизвести", lambda: (self._open_alarm_video(event_item)), "red-button")
        play.set_halign(Gtk.Align.CENTER)
        video_page.append(play)
        notebook.append_page(video_page, W.label("Видео"))
        log_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for entry in alarms.load_operation_log(50, target=str(record_id)):
            log_page.append(W.label(f"{entry['time'][:19].replace('T', ' ')} · {entry['username']} · {entry['action']}",
                                    "muted"))
        if record["acknowledged_by"]:
            log_page.append(W.label(f"{record['acknowledged_at'][:19].replace('T', ' ')} · "
                                    f"{record['acknowledged_by']} · Подтверждение", "muted"))
        notebook.append_page(log_page, W.label("Журнал операций"))
        body.append(notebook)
        root.append(body)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        W.margins(footer, 10)

        def save_fields():
            buffer = remarks.get_buffer()
            text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
            alarms.update_alarm_record(record_id, priority=list(alarms.PRIORITIES)[priority.get_selected()],
                                       category=alarms.CATEGORIES[category.get_selected()], remarks=text)
            return text

        def acknowledge():
            text = save_fields()
            alarms.acknowledge([record_id], self.session.username, text)
            if record.get("device_id"):
                self.stop_map_flash(record["device_id"])
            self._refresh_alarm_panel()
            self._update_status_bar()
            nxt = alarms.load_alarm_records(1, status="unacknowledged")
            window.destroy()
            self.alarm_details_window = None
            if nxt:
                self.show_alarm_details(nxt[0]["id"])

        footer.append(W.button("Подтвердить", acknowledge, "red-button"))
        footer.append(W.button("Тревожный выход…", lambda: self.alarm_output_dialog(record)))
        if record.get("device_id"):
            footer.append(W.button("На карте", lambda: self.show_device_on_map(record["device_id"])))
        case_button = W.button("В дело…", None)
        case_button.connect("clicked", lambda b: self.add_to_case_menu(b, lambda cid: self._alarm_to_case(cid, record)))
        footer.append(case_button)
        footer.append(W.button("Сохранить", lambda: (save_fields(), self.notify("Сохранено"))))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        footer.append(spacer)
        popup = Gtk.CheckButton(label="Всплывающее окно при тревоге")
        popup.set_active(storage.get_setting("alarm_popup", "1") == "1")
        popup.connect("toggled", lambda b: storage.set_setting("alarm_popup", "1" if b.get_active() else "0"))
        footer.append(popup)
        sound = Gtk.CheckButton(label="Звук")
        sound.set_active(storage.get_setting("alarm_sound", "1") == "1")
        sound.connect("toggled", lambda b: storage.set_setting("alarm_sound", "1" if b.get_active() else "0"))
        footer.append(sound)
        open_records = alarms.load_alarm_records(200, status="unacknowledged")
        ids = [r["id"] for r in open_records]
        if record_id in ids and len(ids) > 1:
            position = ids.index(record_id)
            footer.append(W.button("‹", lambda: self.show_alarm_details(ids[max(0, position - 1)]), flat=True))
            footer.append(W.label(f"{position + 1}/{len(ids)}"))
            footer.append(W.button("›", lambda: self.show_alarm_details(ids[min(len(ids) - 1, position + 1)]),
                                   flat=True))
        root.append(footer)
        window.set_child(root)
        window.connect("close-request", lambda *_: setattr(self, "alarm_details_window", None) or False)
        window.present()

    def alarm_output_dialog(self, record):
        devices = [d for d in self.devices if vendors.supports(d, "alarm_output")]
        hosts = {}
        for device in devices:
            hosts.setdefault((device["host"], device.get("http_port", 80)), device)
        choices = list(hosts.values())
        if not choices:
            self.notify("Нет устройств с тревожными выходами (нужны устройства с автонастройкой)")
            return
        dialog = Gtk.Dialog(title="Тревожный выход", transient_for=self, modal=True)
        dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
        dialog.add_button("Включить", Gtk.ResponseType.ACCEPT)
        form = Gtk.Grid(column_spacing=10, row_spacing=10)
        W.margins(form, 16)
        device_choice = Gtk.DropDown.new_from_strings([f"{d.get('host_name') or d['host']}" for d in choices])
        preferred = next((i for i, d in enumerate(choices) if d["id"] == record.get("device_id")), 0)
        device_choice.set_selected(preferred)
        output = Gtk.SpinButton.new_with_range(1, 16, 1)
        seconds = Gtk.SpinButton.new_with_range(0, 600, 1)
        seconds.set_value(10)
        self._field(form, "Устройство", device_choice, 0)
        self._field(form, "Выход №", output, 1)
        self._field(form, "Автозакрытие, с (0 — вручную)", seconds, 2)
        dialog.get_content_area().append(form)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                device = choices[device_choice.get_selected()]
                self.trigger_alarm_output(device["id"], output.get_value_as_int(), seconds.get_value_as_int())
            dlg.close()

        dialog.connect("response", response)
        dialog.present()

    # ================================================================== статистика и центр событий
    def _dashboard_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        W.margins(page, 14)
        metrics = Gtk.FlowBox()
        metrics.set_selection_mode(Gtk.SelectionMode.NONE)
        metrics.set_max_children_per_line(6)
        metrics.set_min_children_per_line(2)
        self.dashboard_device_count = Gtk.Label(label="0")
        self.dashboard_stream_count = Gtk.Label(label="0")
        self.dashboard_event_count = Gtk.Label(label="0")
        self.dashboard_map_count = Gtk.Label(label="0")
        self.dashboard_alarm_count = Gtk.Label(label="0")
        self.dashboard_offline_count = Gtk.Label(label="0")
        for title, widget, caption in (("УСТРОЙСТВА", self.dashboard_device_count, "в каталоге"),
                                       ("НЕ В СЕТИ", self.dashboard_offline_count, "по последней проверке"),
                                       ("ПОТОКИ", self.dashboard_stream_count, "активных сейчас"),
                                       ("ТРЕВОГИ", self.dashboard_alarm_count, "не подтверждены"),
                                       ("СОБЫТИЯ", self.dashboard_event_count, "за сегодня"),
                                       ("КАРТЫ", self.dashboard_map_count, "планов объекта")):
            metrics.append(self._stat(title, widget, caption))
        page.append(metrics)
        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.report_keys = list(reports.REPORTS)
        self.report_choice = Gtk.DropDown.new_from_strings(list(reports.REPORTS.values()))
        self.report_period = Gtk.DropDown.new_from_strings(list(reports.PERIODS.values()))
        self.report_period.set_selected(1)
        for widget in (self.report_choice, self.report_period):
            widget.connect("notify::selected", lambda *_: self._render_report())
            controls.append(widget)
        controls.append(W.button("Экспорт CSV", self.export_report))
        page.append(controls)
        self.report_table = W.Table(("—",), selectable=False)
        page.append(self.report_table)
        self.dashboard_event_list = Gtk.Box()
        self.dashboard_event_snapshot = None
        return page

    def open_report(self, key):
        self._show_module("dashboard")
        if key:
            self.report_choice.set_selected(self.report_keys.index(key))
        self._render_report()

    def _render_report(self):
        if not hasattr(self, "report_table"):
            return
        self._update_dashboard(update_maps=True)
        key = self.report_keys[min(self.report_choice.get_selected(), len(self.report_keys) - 1)]
        period = list(reports.PERIODS)[min(self.report_period.get_selected(), 2)]
        headers, rows = reports.build(key, period)
        self.report_table.columns = headers
        self.report_table.set_rows(rows)
        self.report_rows = (headers, rows)

    def export_report(self):
        headers, rows = getattr(self, "report_rows", ((), []))
        if not rows:
            self.notify("Отчёт пуст")
            return
        folder = self.record_folder.parent / "Reports"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / datetime.now().strftime("report_%Y%m%d_%H%M%S.csv")
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            reports.export_csv(headers, rows, handle)
        self.notify(f"Отчёт сохранён: {path}")

    def _update_dashboard(self, update_maps=False):
        if not hasattr(self, "dashboard_device_count"):
            return
        summary = reports.summary()
        self.dashboard_device_count.set_text(str(summary["devices"]))
        self.dashboard_offline_count.set_text(str(summary["offline"]))
        self.dashboard_alarm_count.set_text(str(summary["open_alarms"]))
        self.dashboard_event_count.set_text(str(summary["events_today"]))
        streams = len(getattr(self, "streams", {})) + sum(len(w.streams) for w in getattr(self, "monitor_windows", []))
        self.dashboard_stream_count.set_text(str(streams))
        if update_maps:
            with storage.database() as db:
                self.dashboard_map_count.set_text(str(db.execute("SELECT COUNT(*) FROM maps").fetchone()[0]))

    def _alarms_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(page, 14)
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.event_center_kind = Gtk.DropDown.new_from_strings(["Тревоги", "Все события", "Персоны", "Транспорт"])
        self.event_center_search = Gtk.SearchEntry(placeholder_text="Устройство, номер, тип…")
        self.event_center_search.set_hexpand(True)
        self.event_center_kind.connect("notify::selected", lambda *_: self._render_event_center())
        self.event_center_search.connect("search-changed", lambda *_: self._render_event_center())
        bar.append(self.event_center_kind)
        bar.append(self.event_center_search)
        self.event_status = W.label("", "muted")
        bar.append(self.event_status)
        bar.append(W.button("Подписки на события…", lambda: self.open_system("event")))
        page.append(bar)
        guard = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.arming_summary = W.label("", "section-title")
        self.arming_summary.set_hexpand(True)
        guard.append(self.arming_summary)
        guard.append(W.button("🛡 Поставить всё на охрану", lambda: self.arm_system(True)))
        guard.append(W.button("○ Снять всё с охраны", lambda: self._confirm(
            "Снять всю систему с охраны? Тревоги перестанут создаваться, события будут записываться в журнал.",
            lambda: self.arm_system(False), "Снять с охраны")))
        guard.append(W.button("✓ Подтвердить все новые", self.batch_acknowledge))
        page.append(guard)
        self.event_center_table = W.Table(("Время",), selectable=False)
        page.append(self.event_center_table)
        # старые атрибуты монитора тревог
        self.alarm_device = Gtk.DropDown.new_from_strings([])
        self.alarm_event_list = Gtk.Box()
        self.alarm_status = self.event_status
        return page

    def _render_event_center(self):
        if not hasattr(self, "event_center_table"):
            return
        self._update_arming_summary()
        kind = self.event_center_kind.get_selected()
        text = self.event_center_search.get_text().strip()
        if kind == 0:
            records = [r for r in alarms.load_alarm_records(500)
                       if not text or text.lower() in (r["device_name"] + r["rule_name"] + r["details"]).lower()]
            self.event_center_table.columns = ("Время", "Тревога", "Источник", "Приоритет", "Статус")
            self.event_center_table.on_activate = lambda rid: self.show_alarm_details(rid)
            self.event_center_table.set_rows(
                [(r["time"][:19].replace("T", " "), r["rule_name"], r["device_name"],
                  alarms.PRIORITIES.get(r["priority"], ""), alarms.STATUS_TITLES.get(r["status"], ""))
                 for r in records], [r["id"] for r in records])
            return
        category = {1: "all", 2: "person", 3: "vehicle"}.get(kind, "all")
        events = alarms.load_events(500, category=category, text=text)
        self.event_center_table.columns = ("Время", "Тип", "Источник", "Канал", "Подробности")
        self.event_center_table.on_activate = lambda index: self._open_alarm_video(
            {"device_id": events[index]["device_id"], "time": events[index]["time"]})
        rows = []
        for event in events:
            try:
                details = json.loads(event["details"])
            except json.JSONDecodeError:
                details = {}
            rows.append((event["time"][:19].replace("T", " "), alarms.event_title(event["event_type"]),
                         event["device_name"], event["channel"],
                         " ".join(f"{v}" for v in details.values())[:80]))
        self.event_center_table.set_rows(rows)

    # ================================================================== уведомления и шапка
    def notify(self, message, error=False):
        stamp = datetime.now().strftime("%H:%M:%S")
        if hasattr(self, "notifications"):
            self.notifications.insert(0, (stamp, message, error))
            del self.notifications[50:]
            W.clear(self.bell_list)
            for when, text, bad in self.notifications:
                item = W.label(f"{when}  {text}", "status-error" if bad else None, wrap=True)
                item.set_max_width_chars(48)
                self.bell_list.append(item)
            self.bell_button.set_label(f"🔔 {len(self.notifications)}")
        toast = getattr(self, "toast", None)
        if toast is not None:
            toast.show_message(message, error)
            return
        # Окна просмотра без панели уведомлений: одно окно на одинаковый текст, без стопок.
        shown = self.__dict__.setdefault("_open_messages", {})
        if message in shown:
            shown[message].present()
            return
        dialog = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.INFO,
                                   buttons=Gtk.ButtonsType.CLOSE, text=message)

        def closed(instance, *_args):
            shown.pop(message, None)
            instance.destroy()

        dialog.connect("response", closed)
        shown[message] = dialog
        dialog.present()
