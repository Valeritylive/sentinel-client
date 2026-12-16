"""Управление PTZ: кнопки, пресеты, маршруты и паттерны."""
from __future__ import annotations

import html
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from gi.repository import GLib, Gtk

import sentinel_dahua as dahua
import sentinel_protocols as protocols
import sentinel_vendors as vendors
from sentinel_common import make_label
from sentinel_protocols import authenticated_opener


class PtzMixin:
    def _ptz_press(self, direction):
        if direction == "stop":
            self._send_ptz(0, 0, 0)
            return
        ptz_speed = getattr(self, "ptz_speed", None)
        speed = int(ptz_speed.get_value() * 14) if ptz_speed is not None else 56
        diagonal = int(speed * 0.7)
        values = {"up": (0, speed, 0), "down": (0, -speed, 0), "left": (-speed, 0, 0),
                  "right": (speed, 0, 0), "up_left": (-diagonal, diagonal, 0),
                  "up_right": (diagonal, diagonal, 0), "down_left": (-diagonal, -diagonal, 0),
                  "down_right": (diagonal, -diagonal, 0), "zoom_in": (0, 0, speed), "zoom_out": (0, 0, -speed)}
        self._send_ptz(*values[direction])

    def _ptz_release(self, _direction):
        self._send_ptz(0, 0, 0)

    def _send_ptz(self, pan, tilt, zoom):
        state = self.streams.get(self.selected_slot)
        if not state:
            self.notify("Сначала выберите активный PTZ-поток ISAPI-устройства")
            return
        device = state["device"]
        creds = state["credentials"]
        if vendors.is_dahua(device):
            def dahua_request():
                try:
                    dahua.ptz_move(device, creds, pan, tilt, zoom)
                except Exception as exc:
                    GLib.idle_add(self._ptz_failed, device, protocols.ptz_error_text(exc))
            threading.Thread(target=dahua_request, daemon=True).start()
            return
        if not vendors.supports(device, "ptz"):
            self.notify(vendors.unsupported_text(device, "PTZ"))
            return
        url = f"http://{device['host']}:{device.get('http_port', 80)}/ISAPI/PTZCtrl/channels/{device['channel']}/continuous"
        xml = f"<PTZData><pan>{pan}</pan><tilt>{tilt}</tilt><zoom>{zoom}</zoom></PTZData>".encode()

        def request():
            try:
                opener = authenticated_opener(
                    url, creds.get("username", ""), creds.get("password", ""))
                req = urllib.request.Request(url, data=xml, method="PUT", headers={"Content-Type": "application/xml"})
                with opener.open(req, timeout=3) as response:
                    response.read(512)
            except Exception as exc:
                GLib.idle_add(self._ptz_failed, device, protocols.ptz_error_text(exc))
        threading.Thread(target=request, daemon=True).start()

    def _ptz_failed(self, device, text):
        # Нажатие и отпускание кнопки — два запроса: одно сообщение на камеру за 5 секунд, а не стопка.
        key = (device.get("host"), device.get("channel"), text)
        now = time.monotonic()
        if getattr(self, "_last_ptz_error", (None, 0))[0] == key and now - self._last_ptz_error[1] < 5:
            return False
        self._last_ptz_error = (key, now)
        self.notify(f"PTZ · {device.get('name', '')}: {text}", error=True)
        return False

    def open_ptz_tools(self, *_args):
        state = self.streams.get(self.selected_slot)
        if not state or not vendors.supports(state["device"], "ptz_presets"):
            self.notify("Выберите окно с активной PTZ-камерой, подключённой с автонастройкой")
            return
        device, credentials = state["device"], state["credentials"]
        channel = device["channel"]
        dialog = Gtk.Dialog(title=f"PTZ · {device['name']}", transient_for=self, modal=True)
        dialog.add_button("Закрыть", Gtk.ResponseType.CLOSE)
        notebook = Gtk.Notebook()
        notebook.set_margin_top(10); notebook.set_margin_bottom(10)
        notebook.set_margin_start(10); notebook.set_margin_end(10)
        preset_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        preset_form = Gtk.Grid(column_spacing=10, row_spacing=8)
        preset_id = Gtk.SpinButton.new_with_range(1, 300, 1)
        preset_name = Gtk.Entry(placeholder_text="Имя новой/изменяемой позиции")
        preset_list = Gtk.DropDown.new_from_strings(["Обновите список пресетов"])
        self._field(preset_form, "Номер пресета", preset_id, 0)
        self._field(preset_form, "Название", preset_name, 1)
        self._field(preset_form, "Список устройства", preset_list, 2)
        preset_page.append(preset_form)
        preset_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for title, callback in (("Обновить", lambda: load_presets()),
                                ("Сохранить текущую позицию", lambda: save_preset()),
                                ("Перейти", lambda: goto_preset())):
            preset_actions.append(self._button(title, callback))
        preset_page.append(preset_actions)
        notebook.append_page(preset_page, make_label("Пресеты"))

        patrol_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        patrol_form = Gtk.Grid(column_spacing=10, row_spacing=8)
        patrol_id = Gtk.SpinButton.new_with_range(1, 16, 1)
        patrol_name = Gtk.Entry(text="Маршрут")
        patrol_presets = Gtk.Entry(placeholder_text="Например: 1,2,3")
        patrol_speed = Gtk.SpinButton.new_with_range(1, 40, 1); patrol_speed.set_value(20)
        patrol_delay = Gtk.SpinButton.new_with_range(1, 30, 1); patrol_delay.set_value(5)
        self._field(patrol_form, "Номер маршрута", patrol_id, 0)
        self._field(patrol_form, "Название", patrol_name, 1)
        self._field(patrol_form, "Пресеты по порядку", patrol_presets, 2)
        self._field(patrol_form, "Скорость", patrol_speed, 3)
        self._field(patrol_form, "Пауза, сек", patrol_delay, 4)
        patrol_page.append(patrol_form)
        patrol_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for title, callback in (("Сохранить маршрут", lambda: save_patrol()),
                                ("Запустить", lambda: ptz_command(f"/patrols/{patrol_id.get_value_as_int()}/start")),
                                ("Остановить", lambda: ptz_command(f"/patrols/{patrol_id.get_value_as_int()}/stop"))):
            patrol_actions.append(self._button(title, callback))
        patrol_page.append(patrol_actions)
        notebook.append_page(patrol_page, make_label("Маршруты"))

        pattern_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        pattern_form = Gtk.Grid(column_spacing=10, row_spacing=8)
        pattern_id = Gtk.SpinButton.new_with_range(1, 4, 1)
        self._field(pattern_form, "Номер паттерна", pattern_id, 0)
        pattern_page.append(pattern_form)
        pattern_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for title, suffix in (("Начать запись", "recordstart"), ("Остановить запись", "recordstop"),
                              ("Выполнить", "run"), ("Остановить", "stop")):
            pattern_actions.append(self._button(title, lambda s=suffix: ptz_command(f"/patterns/{pattern_id.get_value_as_int()}/{s}")))
        pattern_page.append(pattern_actions)
        notebook.append_page(pattern_page, make_label("Паттерны"))
        dialog.get_content_area().append(notebook)

        prefix = f"/ISAPI/PTZCtrl/channels/{channel}"
        def ptz_command(suffix, method="PUT", body=None, completed=None):
            threading.Thread(target=self._ptz_http_worker,
                args=(device, credentials, prefix + suffix, method, body, completed), daemon=True).start()
        def load_presets():
            def update(payload):
                try:
                    root = ET.fromstring(payload)
                    items = []
                    for node in root.iter():
                        if node.tag.rsplit("}", 1)[-1] == "PTZPreset":
                            values = {child.tag.rsplit("}", 1)[-1]: (child.text or "").strip() for child in node.iter()}
                            items.append((values.get("id", ""), values.get("presetName", "")))
                    if items:
                        preset_list.set_model(Gtk.StringList.new([f"{number} · {name}" for number, name in items]))
                        preset_list.connect("notify::selected", lambda choice, _p: preset_id.set_value(int(items[choice.get_selected()][0]))
                            if choice.get_selected() < len(items) and items[choice.get_selected()][0].isdigit() else None)
                    else:
                        self.notify("Камера не вернула список пресетов")
                except Exception as exc:
                    self.notify(f"Не удалось разобрать список пресетов: {exc}")
            ptz_command("/presets", method="GET", completed=update)
        def save_preset():
            number = preset_id.get_value_as_int()
            name = html.escape(preset_name.get_text().strip() or f"Preset {number}")
            body = f"<PTZPreset><id>{number}</id><presetName>{name}</presetName></PTZPreset>"
            ptz_command(f"/presets/{number}", method="PUT", body=body,
                        completed=lambda _payload: self.notify(f"Позиция {number} сохранена"))
        def goto_preset():
            number = preset_id.get_value_as_int()
            ptz_command(f"/presets/{number}/goto", method="PUT",
                        completed=lambda _payload: self.notify(f"Камера перешла на позицию {number}"))
        def save_patrol():
            try:
                numbers = [int(value.strip()) for value in patrol_presets.get_text().split(",") if value.strip()]
                if len(numbers) < 2:
                    raise ValueError("В маршруте должны быть минимум два пресета")
            except ValueError as exc:
                self.notify(str(exc)); return
            route_id = patrol_id.get_value_as_int()
            sequences = "".join(f"<PatrolSequence><id>{position}</id><presetID>{preset}</presetID>"
                f"<seqSpeed>{patrol_speed.get_value_as_int()}</seqSpeed><delay>{patrol_delay.get_value_as_int()}</delay></PatrolSequence>"
                for position, preset in enumerate(numbers, 1))
            body = (f"<PTZPatrol><enabled>true</enabled><id>{route_id}</id><patrolName>{html.escape(patrol_name.get_text().strip())}</patrolName>"
                    f"<PatrolSequenceList>{sequences}</PatrolSequenceList></PTZPatrol>")
            ptz_command(f"/patrols/{route_id}", method="PUT", body=body,
                        completed=lambda _payload: self.notify(f"Маршрут {route_id} сохранён"))
        dialog.connect("response", lambda dlg, *_: dlg.close())
        dialog.present()

    def _ptz_http_worker(self, device, credentials, path, method, body, completed):
        try:
            if vendors.is_dahua(device):
                payload = dahua.ptz_tools_command(device, credentials, path.split(f"/channels/{device['channel']}", 1)[-1],
                                                  method, body)
            else:
                payload = self._isapi_request(device, credentials, path, method, body)
            if completed:
                GLib.idle_add(completed, payload)
            elif method != "GET":
                GLib.idle_add(self.notify, "Команда PTZ отправлена")
        except Exception as exc:
            GLib.idle_add(self.notify, f"PTZ: {exc}")
