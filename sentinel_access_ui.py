"""Страница «Журнал проходов» и запросы к контроллеру доступа."""
from __future__ import annotations

import csv
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import uuid
from datetime import datetime, timedelta

from gi.repository import GLib, Gtk

import sentinel_vendors as vendors
from sentinel_common import make_label
from sentinel_protocols import authenticated_opener
from sentinel_storage import DATA


class AccessLogMixin:
    def _access_log_page(self):
        page = self._page("ДВЕРИ И СОБЫТИЯ", "Контроль доступа", "Управление дверью и журнал событий контроллера")
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        panel.add_css_class("section-card")
        panel.append(make_label("Подключение к контроллеру", "section-heading"))
        form = Gtk.Grid(column_spacing=12, row_spacing=9, margin_top=12,
                        margin_start=16, margin_end=16, margin_bottom=8)
        self.access_device = Gtk.DropDown.new_from_strings([])
        self.access_user = Gtk.Entry(placeholder_text="Имя пользователя")
        self.access_password = Gtk.PasswordEntry(show_peek_icon=True, placeholder_text="Пароль")
        self.access_door = Gtk.SpinButton.new_with_range(1, 256, 1)
        self.access_door.set_value(1)
        self._field(form, "Контроллер", self.access_device, 0)
        self._field(form, "Пользователь", self.access_user, 1)
        self._field(form, "Пароль", self.access_password, 2)
        self._field(form, "Номер двери", self.access_door, 3)
        panel.append(form)
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, margin_start=16, margin_bottom=10)
        actions.append(self._button("Открыть дверь…", self.access_open_door, primary=True))
        actions.append(self._button("Состояние контроллера", self.access_controller_status))
        panel.append(actions)
        page.append(panel)
        search = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        search.add_css_class("section-card")
        search.append(make_label("Журнал проходов", "section-heading"))
        filters = Gtk.Grid(column_spacing=10, row_spacing=8, margin_top=10,
                           margin_start=16, margin_end=16, margin_bottom=10)
        now = datetime.now().replace(second=0, microsecond=0)
        self.access_start = Gtk.Entry(text=(now - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"))
        self.access_end = Gtk.Entry(text=now.strftime("%Y-%m-%d %H:%M:%S"))
        self._field(filters, "Начало", self.access_start, 0)
        self._field(filters, "Конец", self.access_end, 1)
        search.append(filters)
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, margin_start=16, margin_bottom=10)
        actions.append(self._button("Поиск событий", self.access_search_events))
        actions.append(self._button("Экспорт CSV", self.access_export_events))
        search.append(actions)
        self.access_results = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3,
                                      margin_start=16, margin_end=16, margin_bottom=14)
        search.append(self.access_results)
        page.append(search)
        self.access_event_rows = []
        return page

    def _access_credentials(self):
        selected = self.access_device.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION or selected >= len(self.devices):
            raise ValueError("Выберите контроллер")
        device = self.devices[selected]
        if not vendors.supports(device, "access"):
            raise ValueError(vendors.unsupported_text(device, "Контроль доступа"))
        username = self.access_user.get_text().strip()
        if not username:
            known = self.session_credentials.get(device["id"])
            if known and known.get("username"):
                return device, {"username": known["username"], "password": known.get("password", "")}
            raise ValueError("Введите пользователя контроллера")
        return device, {"username": username, "password": self.access_password.get_text()}

    def _isapi_request(self, device, credentials, path, method="GET", body=None, content_type="application/xml"):
        url = f"http://{device['host']}:{device.get('http_port', 80)}{path}"
        opener = authenticated_opener(url, credentials["username"], credentials["password"])
        data = body.encode("utf-8") if isinstance(body, str) else body
        request = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": content_type})
        with opener.open(request, timeout=12) as response:
            return response.read()

    def access_open_door(self, *_args):
        try:
            device, credentials = self._access_credentials()
        except ValueError as exc:
            self.notify(str(exc)); return
        door = self.access_door.get_value_as_int()
        dialog = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.CANCEL, text=f"Открыть дверь {door} на устройстве «{device['name']}»?")
        dialog.add_button("Открыть", Gtk.ResponseType.ACCEPT)
        def response(dlg, result):
            dlg.close()
            if result != Gtk.ResponseType.ACCEPT:
                return
            body = "<RemoteControlDoor><cmd>open</cmd></RemoteControlDoor>"
            threading.Thread(target=self._access_open_worker, args=(device, credentials, door, body), daemon=True).start()
        dialog.connect("response", response); dialog.present()

    def _access_open_worker(self, device, credentials, door, body):
        try:
            self._isapi_request(device, credentials, f"/ISAPI/AccessControl/RemoteControl/door/{door}", "PUT", body)
            GLib.idle_add(self.notify, f"Команда открытия двери {door} отправлена")
        except Exception as exc:
            GLib.idle_add(self.notify, f"Не удалось открыть дверь: {exc}")

    def access_controller_status(self, *_args):
        try:
            device, credentials = self._access_credentials()
        except ValueError as exc:
            self.notify(str(exc)); return
        threading.Thread(target=self._access_status_worker, args=(device, credentials), daemon=True).start()

    def _access_status_worker(self, device, credentials):
        try:
            body = self._isapi_request(device, credentials, "/ISAPI/System/deviceInfo")
            root = ET.fromstring(body)
            values = {node.tag.rsplit("}", 1)[-1]: (node.text or "").strip() for node in root.iter()}
            message = f"{values.get('deviceName', device['name'])}\nМодель: {values.get('model','—')}\nСерийный номер: {values.get('serialNumber','—')}\nПрошивка: {values.get('firmwareVersion','—')}"
            GLib.idle_add(self.notify, message)
        except Exception as exc:
            GLib.idle_add(self.notify, f"Нет ответа от контроллера: {exc}")

    def access_search_events(self, *_args):
        try:
            device, credentials = self._access_credentials()
            start = datetime.fromisoformat(self.access_start.get_text().strip()).astimezone().isoformat(timespec="seconds")
            end = datetime.fromisoformat(self.access_end.get_text().strip()).astimezone().isoformat(timespec="seconds")
            if end <= start:
                raise ValueError("Конец интервала должен быть позже начала")
        except (ValueError, TypeError) as exc:
            self.notify(str(exc)); return
        self._clear_box(self.access_results)
        self.access_results.append(make_label("Идёт запрос журнала контроллера…", "muted"))
        threading.Thread(target=self._access_event_worker, args=(device, credentials, start, end), daemon=True).start()

    def _access_event_worker(self, device, credentials, start, end):
        try:
            query = {"AcsEventCond": {"searchID": str(uuid.uuid4()), "searchResultPosition": 0,
                "maxResults": 100, "major": 0, "minor": 0, "startTime": start, "endTime": end}}
            raw = self._isapi_request(device, credentials, "/ISAPI/AccessControl/AcsEvent?format=json",
                "POST", json.dumps(query), "application/json")
            payload = json.loads(raw.decode("utf-8", "replace"))
            result = payload.get("AcsEvent", payload)
            events = result.get("InfoList", []) or []
            GLib.idle_add(self._show_access_events, events)
        except Exception as exc:
            GLib.idle_add(self._show_access_error, str(exc))

    def _show_access_events(self, events):
        self._clear_box(self.access_results)
        self.access_event_rows = events
        if not events:
            self.access_results.append(make_label("Событий за выбранный период нет.", "muted"))
        for event in events:
            info = " · ".join(str(event.get(key, "")) for key in ("time", "employeeNoString", "cardNo", "doorNo", "minor"))
            self.access_results.append(make_label(info or json.dumps(event, ensure_ascii=False), "muted"))
        return GLib.SOURCE_REMOVE

    def _show_access_error(self, message):
        self._clear_box(self.access_results)
        self.access_results.append(make_label("Контроллер не вернул журнал событий.", "muted"))
        self.notify(f"Ошибка журнала доступа: {message}")
        return GLib.SOURCE_REMOVE

    def access_export_events(self, *_args):
        rows = getattr(self, "access_event_rows", [])
        if not rows:
            self.notify("Сначала выполните поиск событий")
            return
        path = DATA / "access_events.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=sorted({key for row in rows for key in row.keys()}))
            writer.writeheader(); writer.writerows(rows)
        self.notify(f"Журнал сохранён: {path}")
