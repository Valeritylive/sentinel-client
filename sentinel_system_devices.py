"""Окно «Система»: управление устройствами (список, добавление, детали, запись)."""
from __future__ import annotations

import io
import sqlite3
import threading
from pathlib import Path

from gi.repository import GLib, Gtk

import sentinel_alarms as alarms
import sentinel_devmgmt as devmgmt
import sentinel_discovery as discovery
import sentinel_hikconnect as hikconnect
import sentinel_people as people
import sentinel_recording as recording
import sentinel_security as security
import sentinel_storage as storage
import sentinel_vendors as vendors
import sentinel_dahua as dahua
import sentinel_widgets as W
from sentinel_sysui import _dialog, _dropdown, _field, _form, _scroll, _spacer, _toolbar


class SystemDevicesMixin:
    # ================================================================== устройства
    def _devices_page(self):
        self.devices_stack = Gtk.Stack()
        list_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(list_page, 12)
        switch = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        switch.set_halign(Gtk.Align.CENTER)
        self.device_category = "video"
        first = None
        for key, title in (("video", "Видео"), ("access", "Контроль доступа"), ("areas", "Области")):
            button = Gtk.ToggleButton(label=title)
            button.add_css_class("filter-button")
            if first:
                button.set_group(first)
            else:
                first = button
                button.set_active(True)
            button.connect("toggled", lambda b, k=key: b.get_active() and self._device_category(k))
            switch.append(button)
        list_page.append(switch)
        self.device_body = Gtk.Stack()
        table_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.abnormal_label = W.label("● Неисправные (0)", "status-error")
        self.normal_label = W.label("● Нормальные (0)", "status-online")
        self.device_search = Gtk.SearchEntry(placeholder_text="Поиск")
        self.device_search.connect("search-changed", lambda *_: self.refresh_devices())
        table_box.append(_toolbar(self.abnormal_label, self.normal_label,
                                  W.button("⟳ Обновить всё", lambda: self.owner.check_all_devices(quiet=False)),
                                  W.button("Удалить", self.delete_selected_devices),
                                  W.button("Синхр. время", self.sync_selected_time),
                                  W.button("Экспорт CSV", self.owner.export_devices_csv),
                                  _spacer(), self.device_search))
        self.device_table = W.Table(("Имя", "IP-адрес", "Состояние", "Область", "Серийный номер", "Версия",
                                     "Каналы"), on_activate=self.show_device_details,
                                    on_context=self._device_context)
        table_box.append(_scroll(self.device_table))
        table_box.append(_toolbar(W.button("Добавить устройство", self.show_add_device, "red-button"),
                                  W.button("Пакетное обновление", lambda: self.owner.notify(
                                      "Обновление прошивки выполняется в веб-интерфейсе устройства или фирменной утилите производителя: "
                                      "откройте «Удалённая настройка» в меню устройства."))))
        self.device_body.add_named(table_box, "table")
        self.device_body.add_named(self.owner._group_page(), "areas")
        self.device_body.set_vexpand(True)
        list_page.append(self.device_body)
        self.devices_stack.add_named(list_page, "list")
        self.devices_stack.add_named(self._add_device_page(), "add")
        self.details_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.devices_stack.add_named(self.details_box, "details")
        return self.devices_stack

    def _device_category(self, key):
        if key == "areas":
            self.device_body.set_visible_child_name("areas")
            self.owner._render_groups()
            return
        self.device_category = key
        self.device_body.set_visible_child_name("table")
        self.refresh_devices()

    def _physical_rows(self):
        rows = devmgmt.physical_devices(self.owner.devices, self.owner.groups)
        by_id = {d["id"]: d for d in self.owner.devices}
        result = []
        for row in rows:
            first = by_id[row["ids"][0]]
            row["category"] = first.get("category") or "video"
            row["status"] = first.get("status", "")
            row["firmware"] = first.get("firmware", "")
            row["device"] = first
            result.append(row)
        return result

    def refresh_devices(self):
        rows = [r for r in self._physical_rows() if r["category"] == self.device_category]
        rows = devmgmt.filter_rows(rows, self.device_search.get_text())
        bad = sum(1 for r in rows if r["status"] == "offline")
        self.abnormal_label.set_text(f"● Неисправные ({bad})")
        self.normal_label.set_text(f"● Нормальные ({sum(1 for r in rows if r['status'] == 'online')})")
        table_rows = []
        for row in rows:
            badge = {"online": W.status_badge("В сети", "ok"), "offline": W.status_badge("Не в сети", "bad")}.get(
                row["status"], W.status_badge("Не проверено", "unknown"))
            table_rows.append((row["name"], row["host"], badge, row["group_name"] or "—",
                               row["serial_no"] or "—", row["firmware"] or "—", row["channels"]))
        self.device_rows = rows
        self.device_table.set_rows(table_rows, [r["ids"][0] for r in rows])

    def _selected_rows(self):
        keys = set(self.device_table.selected())
        return [r for r in self.device_rows if r["ids"][0] in keys]

    def delete_selected_devices(self):
        rows = self._selected_rows()
        if not rows:
            self.owner.notify("Отметьте устройства")
            return
        ids = [i for r in rows for i in r["ids"]]
        self.owner._confirm(f"Удалить устройств: {len(rows)} (каналов: {len(ids)})?",
                            lambda: (self.owner.delete_devices(ids), self.refresh_devices()))

    def sync_selected_time(self):
        rows = self._selected_rows() or self.device_rows
        for row in rows:
            device = row["device"]
            credentials = self.owner.session_credentials.get(device["id"])
            if credentials and vendors.supports(device, "time"):
                threading.Thread(target=self.owner._sync_time_worker, args=(device, credentials), daemon=True).start()
        self.owner.notify(f"Синхронизация времени отправлена на {len(rows)} устройств")

    def _device_context(self, key, widget, x, y):
        row = next((r for r in self.device_rows if r["ids"][0] == key), None)
        if not row:
            return
        device = row["device"]
        W.popover_menu(widget, [
            ("Подробности", lambda: self.show_device_details(key)),
            ("Удалённая настройка", lambda: self.owner.open_remote_configuration(device)),
            ("Настройка тревог", lambda: self.tab_buttons["event"].set_active(True)),
            ("Журнал устройства (последние события)", lambda: (self.owner._show_module("alarms"))),
            ("Переименовать", lambda: self.owner._ask_text("Название", row["name"], lambda n: (
                self.owner.rename_physical_device(row, n), self.refresh_devices()))),
            ("Обновить состояние", lambda: self.owner.check_all_devices([device], quiet=False)),
            None, ("Удалить", lambda: self.owner._confirm(f"Удалить {row['name']}?", lambda: (
                self.owner.delete_devices(row["ids"]), self.refresh_devices())))], x, y)

    # ------------------------------------------------------------------ добавление
    def _add_device_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(page, 12)
        page.append(_toolbar(W.button("‹ Назад", lambda: self.devices_stack.set_visible_child_name("list"), flat=True),
                             W.label("Система › Управление устройствами › Добавить устройство", "muted")))
        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        methods = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        methods.set_size_request(240, -1)
        methods.append(W.label("1. Способ добавления", "section-title"))
        self.add_methods = Gtk.Stack()
        self.add_method_cards = {}
        first = None
        for key, title, text in (
                ("auto", "Автопоиск", "Устройство и клиент в одной локальной сети (широковещательный поиск)."),
                ("batch", "Пакетный импорт", "IP, порты и учётные данные нескольких устройств из CSV."),
                ("manual", "Вручную", "Известен адрес одного устройства или диапазон IP."),
                ("hikconnect", "Облако P2P", "Устройства, привязанные к аккаунту облачного сервиса P2P.")):
            card = Gtk.ToggleButton()
            card.add_css_class("method-card")
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            inner.append(W.label(title, "section-title"))
            inner.append(W.label(text, "muted", wrap=True))
            card.set_child(inner)
            if first:
                card.set_group(first)
            else:
                first = card
            card.connect("toggled", lambda b, k=key: b.get_active() and self._select_add_method(k))
            self.add_method_cards[key] = card
            methods.append(card)
        body.append(methods)

        auto = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.scan_status = W.label("Нажмите «Обновить», чтобы найти устройства в сети.", "muted")
        auto.append(_toolbar(W.label("2. Выбор устройств", "section-title"), _spacer(), self.scan_status,
                             W.button("⟳ Обновить", self.scan_network)))
        self.scan_table = W.Table(("Адрес", "Протокол", "Серийный номер", "Модель", "Порт", "HTTP", "Прошивка",
                                   "Активация"))
        auto.append(_scroll(self.scan_table))
        auto.append(W.label("3. Данные для входа", "section-title"))
        form = _form()
        self.scan_user = _field(form, 0, "Имя пользователя *", Gtk.Entry(text="admin"))
        self.scan_password = _field(form, 1, "Пароль *", Gtk.PasswordEntry(show_peek_icon=True))
        self.scan_type = _field(form, 2, "Тип", _dropdown(["Видео (NVR/DVR/камера)", "Контроль доступа"]))
        self.scan_area = _field(form, 3, "Область", Gtk.Entry(placeholder_text="Необязательно"))
        auto.append(form)
        auto.append(_toolbar(_spacer(), W.button("Добавить", lambda: self.add_scanned(False), "red-button"),
                             W.button("Добавить и продолжить", lambda: self.add_scanned(True)),
                             W.button("Отмена", lambda: self.devices_stack.set_visible_child_name("list"))))
        self.scan_results = []
        self.add_methods.add_named(auto, "auto")

        batch = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        batch.append(W.label("Формат CSV (первая строка — заголовок):", "section-title"))
        batch.append(W.label("Название,Адрес,HTTP-порт,RTSP-порт,Пользователь,Пароль,Тип,Область,Протокол\n"
                             "Склад,192.168.1.64,80,554,admin,пароль,video,Склад,isapi", "muted"))
        batch.append(W.label("Тип: video или access. Протокол: isapi или dahua (пусто — isapi). "
                             "Пароли сохраняются в системном хранилище Linux.", "muted", wrap=True))
        batch.append(_toolbar(W.button("Скачать шаблон", self.save_batch_template),
                              W.button("Выбрать CSV и импортировать…", self.batch_import, "red-button")))
        self.batch_status = W.label("", "muted", wrap=True)
        batch.append(self.batch_status)
        self.add_methods.add_named(batch, "batch")

        manual = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        manual.append(W.label("Ручное добавление открывает форму с проверкой подключения и "
                              "автоматическим определением каналов (поддерживается диапазон IP).", "muted", wrap=True))
        manual.append(_toolbar(W.button("Открыть форму добавления…", self.owner.add_device, "red-button"),
                               W.button("Добавить контроллер доступа…", self.add_access_controller)))
        self.add_methods.add_named(manual, "manual")
        from sentinel_cloud_ui import HikConnectPanel
        self.hikconnect_panel = HikConnectPanel(self.owner)
        cloud_scroll = Gtk.ScrolledWindow()
        cloud_scroll.set_vexpand(True)
        cloud_scroll.set_child(self.hikconnect_panel)
        self.add_methods.add_named(cloud_scroll, "hikconnect")
        self.add_methods.set_hexpand(True)
        body.append(self.add_methods)
        body.set_vexpand(True)
        page.append(body)
        first.set_active(True)
        return page

    def show_add_device(self, method=None):
        self.devices_stack.set_visible_child_name("add")
        if method and method in self.add_method_cards:
            self.add_method_cards[method].set_active(True)
            self._select_add_method(method)

    def _select_add_method(self, key):
        self.add_methods.set_visible_child_name(key)
        if key == "hikconnect":
            self.hikconnect_panel.refresh()

    def scan_network(self):
        self.scan_status.set_text("Поиск…")

        def worker():
            # Оба протокола поиска (SADP и DHIP) параллельно: каждый слушает свои 3 секунды.
            from concurrent.futures import ThreadPoolExecutor
            found, errors = {}, []
            with ThreadPoolExecutor(max_workers=2) as pool:
                jobs = [pool.submit(discovery.discover, 3.0), pool.submit(dahua.discover, 3.0)]
                for job in jobs:
                    try:
                        for device in job.result():
                            found.setdefault(device["host"], device)
                    except OSError as exc:
                        errors.append(str(exc))
            ordered = sorted(found.values(), key=lambda d: tuple(int(p) if p.isdigit() else 0
                                                                 for p in d["host"].split(".")))
            GLib.idle_add(self._scan_done, ordered, "; ".join(errors) if errors and not ordered else None)

        threading.Thread(target=worker, daemon=True).start()

    def _scan_done(self, found, error):
        known = {d["host"] for d in self.owner.devices}
        self.scan_results = found
        self.scan_status.set_text(f"Ошибка: {error}" if error else f"Найдено устройств: {len(found)}")
        self.scan_table.set_rows([(d["host"] + ("  (добавлено)" if d["host"] in known else ""),
                                   vendors.short_title(d.get("protocol") or vendors.ISAPI), d["serial_no"],
                                   d["model"], d["sdk_port"], d["http_port"], d["firmware"],
                                   "Активировано" if d["activated"] else "Не активировано") for d in found])
        return False

    def add_scanned(self, keep_open):
        selected = [self.scan_results[i] for i in self.scan_table.selected()]
        if not selected:
            self.owner.notify("Отметьте устройства в списке")
            return
        if any(not d["activated"] for d in selected):
            self.owner.notify("Неактивированные устройства сначала активируйте (задайте пароль) в утилите производителя или веб-"
                              "интерфейсе", error=True)
            return
        credentials = {"username": self.scan_user.get_text().strip(), "password": self.scan_password.get_text()}
        if not credentials["username"]:
            self.owner.notify("Введите имя пользователя", error=True)
            return
        category = "access" if self.scan_type.get_selected() == 1 else "video"
        area = self.scan_area.get_text().strip()
        templates = [{"name": d["model"] or d["host"], "group_name": area, "host": d["host"],
                      "protocol": d.get("protocol") or vendors.ISAPI,
                      "sdk_port": d["sdk_port"], "http_port": d["http_port"], "rtsp_port": 554, "stream": "main",
                      "category": category, "serial_no": d["serial_no"], "device_model": d["model"],
                      "firmware": d["firmware"]} for d in selected]
        self.scan_status.set_text("Подключение…")
        threading.Thread(target=self._add_worker, args=(templates, credentials, keep_open), daemon=True).start()

    def _add_worker(self, templates, credentials, keep_open):
        added, errors = 0, []
        for device in templates:
            try:
                self._probe_and_store(device, credentials)
                added += 1
            except sqlite3.IntegrityError:
                errors.append(f"{device['host']}: уже добавлено")
            except Exception as exc:
                errors.append(f"{device['host']}: {exc}")
        GLib.idle_add(self._add_done, added, errors, keep_open)

    def _probe_and_store(self, device, credentials):
        owner = self.owner
        if not vendors.has_api(device):
            raise RuntimeError("RTSP-устройства добавляйте через «Вручную»")
        if device.get("category") == "access":
            if not vendors.supports(device, "access"):
                raise RuntimeError(vendors.unsupported_text(device, "Контроль доступа"))
            doors = 1
            try:
                payload = owner._isapi_request(device, credentials, "/ISAPI/AccessControl/AcsWorkStatus?format=json")
                doors = max(1, len(people.parse_door_status(payload)))
            except Exception as exc:
                if "401" in str(exc):
                    raise RuntimeError("неверный логин или пароль") from exc
            device.update(owner._probe_device_extras(device, credentials))
            device["door_count"] = doors
            channels = [1]
        else:
            channels = owner.discover_device_channels(device, credentials)
            device.update(owner._probe_device_extras(device, credentials))
        return owner._store_probed_device(device, credentials, channels)

    def _add_done(self, added, errors, keep_open):
        self.owner.refresh()
        self.owner.sync_event_subscriptions()
        message = f"Добавлено устройств: {added}" + (f". Ошибки: {'; '.join(errors[:3])}" if errors else "")
        self.scan_status.set_text(message)
        self.owner.notify(message, error=bool(errors))
        if added and not keep_open:
            self.devices_stack.set_visible_child_name("list")
            self.refresh_devices()
        return False

    def save_batch_template(self):
        path = Path.home() / "sentinel_devices_template.csv"
        path.write_text("Название,Адрес,HTTP-порт,RTSP-порт,Пользователь,Пароль,Тип,Область,Протокол\n"
                        "Склад,192.168.1.64,80,554,admin,,video,Склад,isapi\n"
                        "Въезд,192.168.1.108,80,554,admin,,video,Склад,dahua\n", encoding="utf-8-sig")
        self.batch_status.set_text(f"Шаблон сохранён: {path}")

    def batch_import(self):
        chooser = Gtk.FileChooserNative.new("CSV со списком устройств", self, Gtk.FileChooserAction.OPEN,
                                            "Импорт", "Отмена")
        self._chooser = chooser

        def done(native, response):
            file = native.get_file()
            native.destroy()
            if response != Gtk.ResponseType.ACCEPT or not file:
                return
            try:
                text = Path(file.get_path()).read_text(encoding="utf-8-sig")
            except OSError as exc:
                self.batch_status.set_text(str(exc))
                return
            import csv
            rows = list(csv.DictReader(io.StringIO(text)))
            self.batch_status.set_text(f"Импорт {len(rows)} устройств…")

            def worker():
                added, errors = 0, []
                for line, row in enumerate(rows, start=2):
                    try:
                        device = {"name": row.get("Название") or row["Адрес"], "host": row["Адрес"].strip(),
                                  "group_name": (row.get("Область") or "").strip(),
                                  "protocol": vendors.normalize(row.get("Протокол")),
                                  "sdk_port": vendors.DEFAULT_PORTS.get(vendors.normalize(row.get("Протокол")),
                                                                        {}).get("sdk_port", 8000), "http_port": int(row.get("HTTP-порт") or 80),
                                  "rtsp_port": int(row.get("RTSP-порт") or 554), "stream": "main",
                                  "category": "access" if (row.get("Тип") or "").strip() == "access" else "video"}
                        self._probe_and_store(device, {"username": row.get("Пользователь", "admin"),
                                                       "password": row.get("Пароль", "")})
                        added += 1
                    except Exception as exc:
                        errors.append(f"строка {line}: {exc}")
                GLib.idle_add(lambda: (self.batch_status.set_text(
                    f"Добавлено: {added}. Ошибок: {len(errors)}. " + "; ".join(errors[:5])),
                    self.owner.refresh(), self.owner.sync_event_subscriptions()) and False)

            threading.Thread(target=worker, daemon=True).start()

        chooser.connect("response", done)
        chooser.show()

    def add_access_controller(self):
        dialog = _dialog(self, "Контроллер доступа", "Добавить")
        form = _form()
        name = _field(form, 0, "Название", Gtk.Entry(placeholder_text="Например, Домофон у входа"))
        host = _field(form, 1, "IP-адрес", Gtk.Entry(placeholder_text="192.168.1.70"))
        port = _field(form, 2, "HTTP-порт", Gtk.SpinButton.new_with_range(1, 65535, 1))
        port.set_value(80)
        user = _field(form, 3, "Пользователь", Gtk.Entry(text="admin"))
        password = _field(form, 4, "Пароль", Gtk.PasswordEntry(show_peek_icon=True))
        area = _field(form, 5, "Область", Gtk.Entry())
        dialog.get_content_area().append(form)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                device = {"name": name.get_text().strip() or host.get_text().strip(), "host": host.get_text().strip(),
                          "group_name": area.get_text().strip(), "protocol": "hikvision", "sdk_port": 8000,
                          "http_port": port.get_value_as_int(), "rtsp_port": 554, "stream": "main",
                          "category": "access"}
                if not device["host"]:
                    self.owner.notify("Введите адрес", error=True)
                    return
                threading.Thread(target=self._add_worker, args=([device], {
                    "username": user.get_text().strip(), "password": password.get_text()}, False), daemon=True).start()
            dlg.close()

        dialog.connect("response", response)
        dialog.present()

    # ------------------------------------------------------------------ подробности устройства
    def show_device_details(self, device_id):
        rows = self._physical_rows()
        row = next((r for r in rows if device_id in r["ids"]), None)
        if not row:
            return
        W.clear(self.details_box)
        device = row["device"]
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        W.margins(page, 12)
        page.append(_toolbar(W.button("‹ Назад", lambda: self.devices_stack.set_visible_child_name("list"), flat=True),
                             W.label("Система › Устройство › Подробности", "muted")))
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        head.append(W.label("▣" if row["category"] == "access" else "▤", "page-title"))
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        titles.append(W.label(row["name"], "page-title"))
        titles.append(W.label(f"Серийный №: {row['serial_no'] or '—'}   Версия: {row['firmware'] or '—'}   "
                              f"Модель: {row['device_model'] or '—'}", "muted"))
        status = {"online": ("В сети", "ok"), "offline": ("Не в сети", "bad")}.get(row["status"],
                                                                                   ("Не проверено", "unknown"))
        titles.append(W.status_badge(*status))
        titles.set_hexpand(True)
        head.append(titles)
        head.append(W.button("Удалённая настройка", lambda: self.owner.open_remote_configuration(device)))
        head.append(W.button("Журнал", lambda: self.owner.open_report("operations")))
        head.append(W.button("Перезагрузить", lambda: self._reboot(device)))
        page.append(head)
        notebook = Gtk.Notebook()
        notebook.set_vexpand(True)

        form = _form()
        user = _field(form, 0, "Имя пользователя *", Gtk.Entry())
        password = _field(form, 1, "Пароль *", Gtk.PasswordEntry(show_peek_icon=True))
        strength = _field(form, 2, "Надёжность", W.label("", "muted"))
        password.connect("changed", lambda e: strength.set_text(
            security.STRENGTH_TITLES[security.password_strength(e.get_text())]))
        known = self.owner.session_credentials.get(device["id"]) or {}
        user.set_text(known.get("username", ""))
        password.set_text(known.get("password", ""))
        host = _field(form, 3, "IP-адрес *", Gtk.Entry(text=row["host"]))
        http_port = _field(form, 4, "HTTP-порт", Gtk.SpinButton.new_with_range(1, 65535, 1))
        http_port.set_value(row["http_port"])
        rtsp_port = _field(form, 5, "RTSP-порт", Gtk.SpinButton.new_with_range(1, 65535, 1))
        rtsp_port.set_value(row["rtsp_port"])
        name = _field(form, 6, "Название устройства *", Gtk.Entry(text=row["name"]))
        groups = self.owner.groups
        area = _field(form, 7, "Область", _dropdown(["—"] + [g["name"] for g in groups],
                                                     next((i + 1 for i, g in enumerate(groups)
                                                           if g["id"] == row["group_id"]), 0)))
        doors = None
        if row["category"] == "access":
            doors = _field(form, 8, "Количество дверей", Gtk.SpinButton.new_with_range(1, 64, 1))
            doors.set_value(int(device.get("door_count") or 1))
        if device.get("cloud_serial"):
            note = ("Устройство добавлено из облака P2P. Логин и пароль здесь — от самого регистратора, "
                    "а не от аккаунта облака P2P. Без них и без прямого доступа видео идёт через облако.")
            if hikconnect.is_private_host(row["host"]):
                note += (f" Адрес {row['host']} — локальная сеть объекта: напрямую он доступен через VPN или "
                         "после проброса RTSP-порта и смены адреса на внешний.")
            form.attach(W.label(note, "muted", wrap=True), 0, 10, 2, 1)
        form.attach(W.label("Если часовой пояс устройства и ПК различаются, резервная запись на ПК недоступна — "
                            "синхронизируйте время.", "muted", wrap=True), 0, 9, 2, 1)

        def save():
            with storage.database() as db:
                group_id = groups[area.get_selected() - 1]["id"] if area.get_selected() > 0 else None
                for device_id_item in row["ids"]:
                    db.execute("""UPDATE devices SET host=?, http_port=?, rtsp_port=?, host_name=?, group_id=?
                        WHERE id=?""", (host.get_text().strip(), http_port.get_value_as_int(),
                                        rtsp_port.get_value_as_int(), name.get_text().strip()[:120], group_id,
                                        device_id_item))
                    if doors is not None:
                        db.execute("UPDATE devices SET door_count=? WHERE id=?", (doors.get_value_as_int(),
                                                                                    device_id_item))
            credentials = {"username": user.get_text().strip(), "password": password.get_text()}
            if credentials["username"]:
                updated = dict(device, host=host.get_text().strip(), http_port=http_port.get_value_as_int())
                try:
                    storage.save_credentials(updated, credentials)
                except (storage.CredentialStoreError, sqlite3.Error) as exc:
                    self.owner.notify(f"Пароль не сохранён: {exc}", error=True)
                for device_id_item in row["ids"]:
                    self.owner.session_credentials[device_id_item] = dict(credentials)
            if device.get("cloud_serial"):
                # Новый адрес или пароль: снова пробуем прямое подключение, облако — запасной путь.
                storage.set_setting(f"cloud_video:{device['cloud_serial']}", "0")
            alarms.log_operation(self.owner.session.username, "Изменение устройства", row["host"])
            self.owner.refresh()
            self.owner.sync_event_subscriptions()
            self.owner.notify("Устройство сохранено")

        basic = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        basic.append(form)
        basic.append(_toolbar(_spacer(), W.button("Сохранить", save, "red-button"),
                              W.button("Синхронизировать время", lambda: self.owner.sync_device_time(device))))
        notebook.append_page(_scroll(basic), W.label("Основные параметры"))

        resources = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        W.margins(resources, 10)
        channels = [d for d in self.owner.devices if d["id"] in row["ids"]]
        if row["category"] == "access":
            for door in range(1, int(device.get("door_count") or 1) + 1):
                line = _toolbar(W.label(f"🚪 Дверь {door}"), _spacer(),
                                *[W.button(people.DOOR_TITLES[c], lambda c=c, n=door: self.owner.door_command(
                                    device, n, c)) for c in ("open", "close", "always_open", "always_close")])
                resources.append(line)
        else:
            for channel in channels:
                recording_plan = recording.load_plan(channel["id"])
                state = "резервная запись ПК: вкл" if recording_plan.enabled else "запись на устройстве"
                resources.append(_toolbar(W.label(f"◉ {channel['name']}  ·  канал {channel['channel']}"),
                                          W.label(state, "muted"), _spacer(),
                                          W.button("Настройка записи",
                                                   lambda c=channel: self.show_recording_config(c)),
                                          W.button("Живой просмотр", lambda c=channel: self.owner.open_live_dialog(
                                              c, self.owner.selected_slot))))
        notebook.append_page(_scroll(resources), W.label("Ресурсы"))

        advanced = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        W.margins(advanced, 12)
        advanced.append(W.label(f"Протокол: {vendors.short_title(device)}"
                                + (" / RTSP" if vendors.has_api(device) else ""), "muted"))
        advanced.append(W.label(f"SDK-порт: {row['sdk_port']}   ·   Каналов: {row['channels']}", "muted"))
        advanced.append(W.label(f"Последняя проверка: {(device.get('status_checked_at') or '—')[:19]}", "muted"))
        notebook.append_page(advanced, W.label("Дополнительно"))
        page.append(notebook)
        self.details_box.append(page)
        self.devices_stack.set_visible_child_name("details")

    def _reboot(self, device):
        credentials = self.owner.session_credentials.get(device["id"])
        if not credentials:
            self.owner.notify("Нет сохранённого пароля устройства", error=True)
            return

        def go():
            if vendors.is_dahua(device):
                def worker():
                    try:
                        dahua.reboot(device, credentials)
                    except Exception as exc:
                        GLib.idle_add(self.owner.notify, f"{device['host']}: {exc}", True)
                threading.Thread(target=worker, daemon=True).start()
            else:
                threading.Thread(target=self.owner._isapi_quiet, args=(device, credentials, "/ISAPI/System/reboot",
                                                                       "PUT", None), daemon=True).start()
            alarms.log_operation(self.owner.session.username, "Перезагрузка устройства", device["host"])
            self.owner.notify(f"Команда перезагрузки отправлена на {device['host']}")

        self.owner._confirm(f"Перезагрузить {device['host']}? Видео прервётся на 1–3 минуты.", go, "Перезагрузить")

    # ------------------------------------------------------------------ настройка записи (резервное хранилище ПК)
    def show_recording_config(self, channel):
        plan = recording.load_plan(channel["id"])
        dialog = _dialog(self, f"Настройка записи · {channel['name']}", "Сохранить", 820)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        W.margins(box, 14)
        enabled = Gtk.Switch()
        enabled.set_active(plan.enabled)
        box.append(_toolbar(W.label("Резервная запись на этот ПК", "section-title"), enabled, _spacer()))
        box.append(W.label("Основная запись остаётся на регистраторе. Резервная копия пишется сегментами по 10 мин "
                           f"в {recording.storage_root()} и показывается зелёным на шкале воспроизведения.",
                           "muted", wrap=True))
        form = Gtk.Grid(column_spacing=12, row_spacing=9)
        stream = _field(form, 0, "Поток", _dropdown(["Основной", "Дополнительный", "Третий"],
                                                     ("main", "sub", "third").index(plan.stream)))
        retention = _field(form, 1, "Срок хранения, дней", Gtk.SpinButton.new_with_range(1, 3650, 1))
        retention.set_value(plan.retention_days)
        overwrite = Gtk.CheckButton(label="Перезаписывать старые записи при нехватке места")
        overwrite.set_active(plan.overwrite)
        form.attach(overwrite, 0, 2, 2, 1)
        box.append(form)
        box.append(W.label("Расписание записи", "section-title"))
        editor = W.ScheduleEditor(people.cells_from_week(plan.schedule))
        box.append(editor)
        others = [d for d in self.owner.devices if d["id"] != channel["id"] and d.get("category", "video") == "video"]
        copy_checks = []
        if others:
            expander = Gtk.Expander(label="Копировать настройки на другие камеры")
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            for other in others:
                check = Gtk.CheckButton(label=f"{other['name']} · {other['host']}")
                copy_checks.append((check, other["id"]))
                inner.append(check)
            expander.set_child(inner)
            box.append(expander)
        dialog.get_content_area().append(_scroll(box))
        dialog.set_default_size(860, 640)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                new_plan = recording.Plan(channel["id"], enabled.get_active(),
                                          ("main", "sub", "third")[stream.get_selected()],
                                          people.week_from_cells(editor.cells), retention.get_value_as_int(),
                                          overwrite.get_active())
                try:
                    recording.save_plan(new_plan)
                    recording.copy_plan(new_plan, [i for c, i in copy_checks if c.get_active()])
                except ValueError as exc:
                    self.owner.notify(str(exc), error=True)
                    return
                self.owner._recorder_tick()
                self.owner.notify("Настройки записи сохранены")
            dlg.close()

        dialog.connect("response", response)
        dialog.present()
