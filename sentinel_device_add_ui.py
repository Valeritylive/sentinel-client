"""Добавление, поиск и удаление устройств (диалоги и фоновые проверки)."""
from __future__ import annotations

import json
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable

from gi.repository import GLib, Gtk

import sentinel_dahua as dahua
import sentinel_devmgmt as devmgmt
import sentinel_vendors as vendors
from sentinel_common import make_label
from sentinel_protocols import (
    parse_channel_ids,
    parse_channel_names,
    parse_device_info,
    parse_streaming_channel_ids,
)
from sentinel_storage import (
    add_group,
    CredentialStoreError,
    database,
    delete_saved_credentials,
    save_credentials,
)


class DeviceAddMixin:
    def _confirm_delete_devices(self, _button, device_ids, description):
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.CANCEL, text=f"Удалить {description}?")
        dialog.add_button("Удалить", Gtk.ResponseType.ACCEPT)
        dialog.connect("response", lambda dlg, response:
                       (dlg.close(), self.delete_devices(device_ids)
                        if response == Gtk.ResponseType.ACCEPT else None))
        dialog.present()

    def delete_devices(self, device_ids):
        existing_ids = {device["id"] for device in self.devices}
        device_ids = sorted(set(device_ids) & existing_ids)
        if not device_ids:
            return
        deleted_devices = [device for device in self.devices if device["id"] in device_ids]
        credentials_to_delete = set()
        for owner in [self, *self.monitor_windows]:
            for slot, state in list(owner.streams.items()):
                if state["device"]["id"] in device_ids:
                    owner._stop_stream(slot)
        with database() as db:
            db.execute(f"DELETE FROM map_hotspots WHERE device_id IN ({','.join('?' for _ in device_ids)})",
                       device_ids)
            for row in db.execute("SELECT id,mapping FROM saved_views").fetchall():
                try:
                    mapping = json.loads(row["mapping"])
                except (TypeError, json.JSONDecodeError):
                    continue
                filtered = [item for item in mapping
                            if not isinstance(item, dict) or item.get("device_id") not in device_ids]
                if filtered != mapping:
                    db.execute("UPDATE saved_views SET mapping=? WHERE id=?",
                               (json.dumps(filtered), row["id"]))
            for row in db.execute("SELECT id,mapping FROM saved_windows").fetchall():
                try:
                    mapping = json.loads(row["mapping"])
                except (TypeError, json.JSONDecodeError):
                    continue
                filtered = [device_id if device_id not in device_ids else None
                            for device_id in mapping]
                if filtered != mapping:
                    db.execute("UPDATE saved_windows SET mapping=? WHERE id=?",
                               (json.dumps(filtered), row["id"]))
            db.execute(f"DELETE FROM devices WHERE id IN ({','.join('?' for _ in device_ids)})",
                       device_ids)
            for host, http_port in {
                (device["host"], int(device.get("http_port", 80)))
                for device in deleted_devices
            }:
                remaining = db.execute(
                    "SELECT 1 FROM devices WHERE host=? AND http_port=? LIMIT 1",
                    (host, http_port),
                ).fetchone()
                if not remaining:
                    credentials_to_delete.add((host, http_port))
        for host, http_port in credentials_to_delete:
            try:
                delete_saved_credentials({"host": host, "http_port": http_port})
            except (CredentialStoreError, sqlite3.Error) as exc:
                self.notify(f"Устройства удалены, но не удалось удалить сохранённые учётные данные: {exc}")
        for device_id in device_ids:
            self.session_credentials.pop(device_id, None)
        self.refresh()
        self.notify(f"Удалено каналов: {len(device_ids)}")

    def add_device(self):
        dialog = Gtk.Dialog(title="Добавить устройство", transient_for=self, modal=True)
        dialog.set_resizable(True)
        dialog.set_default_size(*self._initial_window_size(520, 820))
        dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
        add_button = dialog.add_button("Проверить и добавить", Gtk.ResponseType.ACCEPT)
        add_button.add_css_class("suggested-action")
        grid = Gtk.Grid(column_spacing=12, row_spacing=11)
        grid.set_margin_top(20)
        grid.set_margin_bottom(18)
        grid.set_margin_start(20)
        grid.set_margin_end(20)
        fields = {}
        for row, (key, title, value) in enumerate((
            ("name", "Название *", ""), ("host", "IP-адрес или DNS *", ""),
            ("protocol", "Тип устройства", ""), ("sdk_port", "SDK-порт", "8000"),
            ("http_port", "HTTP-порт", "80"), ("rtsp_port", "RTSP-порт", "554"),
            ("stream", "Поток", "Основной"), ("username", "Имя пользователя", ""),
            ("password", "Пароль устройства", ""))):
            grid.attach(make_label(title, "muted"), 0, row, 1, 1)
            if key == "protocol":
                widget = Gtk.DropDown.new_from_strings([title for _key, title in vendors.CHOICES])
            elif key == "stream":
                widget = Gtk.DropDown.new_from_strings(["Основной", "Дополнительный"])
            elif key == "password":
                widget = Gtk.PasswordEntry(show_peek_icon=True, placeholder_text="Пароль")
            elif key == "username":
                widget = Gtk.Entry(placeholder_text="Имя пользователя устройства")
            elif key in ("sdk_port", "http_port", "rtsp_port"):
                maximum = 65535
                widget = Gtk.SpinButton.new_with_range(1, maximum, 1)
                widget.set_value(int(value))
            else:
                placeholder = "Например, Камера у входа" if key == "name" else "192.168.1.64"
                widget = Gtk.Entry(text=value, placeholder_text=placeholder)
            widget.set_hexpand(True)
            grid.attach(widget, 1, row, 1, 1)
            fields[key] = widget

        extra_row = len(fields)
        grid.attach(make_label("Режим добавления", "muted"), 0, extra_row, 1, 1)
        fields["mode"] = Gtk.DropDown.new_from_strings(["Один адрес", "Диапазон IP"])
        fields["mode"].set_hexpand(True)
        grid.attach(fields["mode"], 1, extra_row, 1, 1)
        end_label = make_label("Конечный IP диапазона", "muted")
        fields["end_host"] = Gtk.Entry(placeholder_text="192.168.1.80")
        fields["end_host"].set_hexpand(True)
        grid.attach(end_label, 0, extra_row + 1, 1, 1)
        grid.attach(fields["end_host"], 1, extra_row + 1, 1, 1)
        grid.attach(make_label("Группа", "muted"), 0, extra_row + 2, 1, 1)
        fields["group"] = Gtk.Entry(placeholder_text="Необязательно; будет создана, если её нет")
        fields["group"].set_hexpand(True)
        grid.attach(fields["group"], 1, extra_row + 2, 1, 1)

        fields["manual"] = Gtk.CheckButton(
            label="Не определять каналы автоматически (указать вручную)")
        grid.attach(fields["manual"], 0, extra_row + 3, 2, 1)

        def update_mode(*_args):
            is_range = fields["mode"].get_selected() == 1
            end_label.set_visible(is_range)
            fields["end_host"].set_visible(is_range)

        fields["mode"].connect("notify::selected", update_mode)
        update_mode()

        manual_channels = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        manual_channels.append(make_label("Первый канал", "muted"))
        fields["channel"] = Gtk.SpinButton.new_with_range(1, 512, 1)
        fields["channel"].set_value(1)
        manual_channels.append(fields["channel"])
        manual_channels.append(make_label("Каналов", "muted"))
        fields["channel_count"] = Gtk.SpinButton.new_with_range(1, 256, 1)
        fields["channel_count"].set_value(1)
        manual_channels.append(fields["channel_count"])
        manual_channels.set_hexpand(True)
        manual_channels.set_halign(Gtk.Align.FILL)
        manual_row = len(fields)
        grid.attach(manual_channels, 0, manual_row, 2, 1)
        channel_status = make_label("", "muted")
        channel_status.set_wrap(True)
        channel_status.set_max_width_chars(48)
        channel_status.set_width_chars(10)
        channel_status.set_selectable(True)
        grid.attach(channel_status, 0, manual_row + 1, 2, 1)

        def update_channel_fields(*_args):
            is_api = vendors.protocol_at(fields["protocol"].get_selected()) in vendors.API_PROTOCOLS
            manual = fields["manual"].get_active()
            manual_channels.set_visible(not is_api or manual)
            fields["manual"].set_visible(is_api)
            channel_status.set_text(
                "Каналы будут определены автоматически; после подключения покажу их количество."
                if is_api and not manual else "Укажите диапазон каналов.")

        previous_protocol = [vendors.protocol_at(fields["protocol"].get_selected())]

        def update_default_ports(*_args):
            # Порты по умолчанию другого типа подставляются, только если пользователь их не менял.
            protocol = vendors.protocol_at(fields["protocol"].get_selected())
            old, new = vendors.DEFAULT_PORTS.get(previous_protocol[0], {}), vendors.DEFAULT_PORTS.get(protocol, {})
            for key, value in new.items():
                if fields[key].get_value_as_int() == old.get(key):
                    fields[key].set_value(value)
            previous_protocol[0] = protocol

        fields["protocol"].connect("notify::selected", update_channel_fields)
        fields["protocol"].connect("notify::selected", update_default_ports)
        fields["manual"].connect("toggled", update_channel_fields)
        update_channel_fields()
        # Ошибки формы показываем в самом окне: уведомление главного окна
        # прячется за модальным диалогом, и кажется, что кнопка не работает.
        form_error = make_label("", "form-error")
        form_error.set_wrap(True)
        form_error.set_margin_start(20)
        form_error.set_margin_end(20)
        form_error.set_margin_top(14)
        form_error.set_visible(False)
        dialog.get_content_area().append(form_error)
        dialog.get_content_area().append(grid)

        def clear_error(widget):
            widget.remove_css_class("field-error")
            if not any(fields[k].has_css_class("field-error") for k in ("name", "host", "username")):
                form_error.set_visible(False)

        for key in ("name", "host", "username"):
            fields[key].connect("changed", clear_error)

        def show_error(message, *keys):
            form_error.set_text("⚠ " + message)
            form_error.set_visible(True)
            for key in keys:
                fields[key].add_css_class("field-error")
            if keys:
                fields[keys[0]].grab_focus()
            self.notify(message, error=True)

        def response(dlg, result):
            if result != Gtk.ResponseType.ACCEPT:
                dlg.close()
                return
            name = fields["name"].get_text().strip()
            host = fields["host"].get_text().strip()
            protocol = vendors.protocol_at(fields["protocol"].get_selected())
            is_api = protocol in vendors.API_PROTOCOLS
            username = fields["username"].get_text().strip()
            password = fields["password"].get_text()
            missing = [key for key, value in (("name", name), ("host", host)) if not value]
            if missing:
                show_error({("name",): "Введите название устройства: без него устройство не добавляется.",
                            ("host",): "Введите IP-адрес или DNS-имя устройства."}.get(
                    tuple(missing), "Заполните название и адрес устройства: это обязательные поля."), *missing)
                return
            if is_api and not username:
                show_error("Введите имя пользователя устройства, чтобы определить каналы.", "username")
                return
            first_channel = fields["channel"].get_value_as_int()
            channel_count = fields["channel_count"].get_value_as_int()
            if not is_api and first_channel + channel_count - 1 > 512:
                self.notify("Последний канал должен быть не выше 512")
                return

            hosts = [host]
            if fields["mode"].get_selected() == 1:
                try:
                    hosts = devmgmt.expand_ip_segment(host, fields["end_host"].get_text())
                except ValueError as exc:
                    self.notify(str(exc))
                    return
                if not is_api:
                    self.notify("Диапазон IP поддерживается только для устройств с автонастройкой")
                    return
            group_name = fields["group"].get_text().strip()
            device = {
                "name": name,
                "group_name": group_name,
                "host": host,
                "protocol": protocol,
                "sdk_port": fields["sdk_port"].get_value_as_int(),
                "http_port": fields["http_port"].get_value_as_int(),
                "rtsp_port": fields["rtsp_port"].get_value_as_int(),
                "stream": "main" if fields["stream"].get_selected() == 0 else "sub",
                "manual": fields["manual"].get_active() and is_api,
                "first_channel": first_channel,
                "manual_channel_count": channel_count,
            }
            credentials = {"username": username, "password": password}
            add_button.set_sensitive(False)
            channel_status.set_text(
                "Подключение и определение каналов…"
                if is_api else "Добавление RTSP-устройства…")
            if len(hosts) > 1:
                channel_status.set_text(f"Проверка адресов: 0 из {len(hosts)}…")
                threading.Thread(
                    target=self._probe_range_for_add,
                    args=(dlg, add_button, channel_status, device, credentials, hosts),
                    daemon=True,
                ).start()
                return
            threading.Thread(
                target=self._probe_device_for_add,
                args=(dlg, add_button, channel_status, device, credentials),
                daemon=True,
            ).start()

        dialog.connect("response", response)
        dialog.present()

    def _probe_device_for_add(self, dialog, add_button, status, device, credentials):
        try:
            if vendors.has_api(device) and not device.get("manual"):
                channels = self.discover_device_channels(device, credentials)
                device.update(self._probe_device_extras(device, credentials))
            else:
                first = device["first_channel"]
                channels = list(range(first, first + device["manual_channel_count"]))
            GLib.idle_add(self._save_probed_device, dialog, add_button, status,
                          device, credentials, channels)
        except Exception as exc:
            GLib.idle_add(self._device_probe_failed, add_button, status, str(exc))

    def _probe_device_extras(self, device, credentials):
        """Имя, модель, серийный номер и названия каналов с устройства; ошибки не критичны."""
        extras = {"channel_names": {}}
        if vendors.is_dahua(device):
            try:
                info = dahua.device_info(device, credentials)
                extras["device_name"] = info.get("deviceName", "")
                extras["device_model"] = info.get("model", "")
                extras["serial_no"] = info.get("serialNumber", "")
                extras["firmware"] = info.get("firmwareVersion", "")
            except Exception:
                pass
            extras["channel_names"] = device.pop("_dahua_channel_names", None) or {}
            return extras
        try:
            info = parse_device_info(self._isapi_request(device, credentials, "/ISAPI/System/deviceInfo"))
            extras["device_name"] = info.get("deviceName", "")
            extras["device_model"] = info.get("model", "")
            extras["serial_no"] = info.get("serialNumber", "")
        except Exception:
            pass
        for path, tag in (("/ISAPI/ContentMgmt/InputProxy/channels", "InputProxyChannel"),
                          ("/ISAPI/System/Video/inputs/channels", "VideoInputChannel")):
            try:
                names = parse_channel_names(self._isapi_request(device, credentials, path), tag)
            except Exception:
                continue
            if names:
                extras["channel_names"] = names
                break
        return extras

    def _probe_range_for_add(self, dialog, add_button, status, template, credentials, hosts):
        from concurrent.futures import ThreadPoolExecutor

        results = {"added": 0, "failed": 0, "done": 0}
        lock = threading.Lock()

        def one(host):
            device = dict(template, host=host, name=f"{template['name']} {host}")
            try:
                channels = self.discover_device_channels(device, credentials)
                device.update(self._probe_device_extras(device, credentials))
                self._store_probed_device(device, credentials, channels)
                outcome = "added"
            except Exception:
                outcome = "failed"
            with lock:
                results[outcome] += 1
                results["done"] += 1
                done = results["done"]
            GLib.idle_add(status.set_text, f"Проверка адресов: {done} из {len(hosts)}…")

        with ThreadPoolExecutor(max_workers=16) as pool:
            list(pool.map(one, hosts))
        GLib.idle_add(self._range_probe_finished, dialog, add_button, status, results)

    def _range_probe_finished(self, dialog, add_button, status, results):
        self.refresh()
        if results["added"]:
            dialog.close()
            self.notify(f"Добавлено устройств: {results['added']}. Не отвечают или отклонили вход: {results['failed']}")
        else:
            self._device_probe_failed(
                add_button, status, "Ни одно устройство в диапазоне не подключилось. Проверьте адреса и учётные данные.")
        return GLib.SOURCE_REMOVE

    def discover_device_channels(self, device, credentials):
        """Номера каналов устройства с API (по его протоколу). Имена каналов Dahua приходят вместе
        со списком и запоминаются в device для _probe_device_extras."""
        if vendors.is_dahua(device):
            channels, names = dahua.discover_channels(device, credentials)
            device["_dahua_channel_names"] = names
            return channels
        return self._discover_hikvision_channels(device, credentials)

    def _discover_hikvision_channels(self, device, credentials):
        endpoints: tuple[tuple[str, Callable[[bytes], list[int]]], ...] = (
            ("/ISAPI/ContentMgmt/InputProxy/channels",
             lambda payload: parse_channel_ids(payload, "InputProxyChannel")),
            ("/ISAPI/System/Video/inputs/channels",
             lambda payload: parse_channel_ids(payload, "VideoInputChannel")),
            ("/ISAPI/Streaming/channels", parse_streaming_channel_ids),
        )
        endpoint_errors = []
        discovered = set()
        forbidden_endpoints = []
        for path, parser in endpoints:
            try:
                payload = self._isapi_request(device, credentials, path)
            except urllib.error.HTTPError as exc:
                if exc.code in (403, 404, 405, 501):
                    endpoint_errors.append(f"{path}: HTTP {exc.code}")
                    if exc.code == 403:
                        forbidden_endpoints.append(path)
                    continue
                if exc.code == 401:
                    raise RuntimeError(
                        "HTTP доступен, но устройство отклонило учётные данные (HTTP 401). "
                        "Проверьте логин, пароль и разрешённый тип аутентификации."
                    ) from exc
                raise RuntimeError(
                    f"ISAPI вернул HTTP {exc.code} при запросе списка каналов."
                ) from exc
            except urllib.error.URLError as exc:
                reason = str(exc.reason)
                hint = ""
                if "timed out" in reason:
                    hint = (f" Проверьте адрес и HTTP-порт ({device.get('http_port', 80)}): "
                            "для доступа из интернета на роутере должен быть проброшен порт веб-интерфейса.")
                elif "refused" in reason.lower():
                    hint = " Порт закрыт: проверьте HTTP-порт устройства."
                raise RuntimeError(f"Не удалось подключиться к устройству: {reason}.{hint}") from exc

            try:
                channel_ids = parser(payload)
            except ET.ParseError as exc:
                endpoint_errors.append(f"{path}: некорректный XML ({exc})")
                continue

            if channel_ids:
                discovered.update(channel_ids)
            else:
                endpoint_errors.append(f"{path}: устройство не вернуло каналы")

        if discovered:
            return sorted(discovered)
        details = "; ".join(endpoint_errors)
        if forbidden_endpoints:
            raise RuntimeError(
                "HTTP-порт доступен, но ISAPI запрещает чтение списка каналов (HTTP 403). "
                "Проверьте, включён ли ISAPI в настройках регистратора и есть ли у пользователя "
                "права просмотра каналов. Запрошенные пути: "
                + ", ".join(forbidden_endpoints)
                + f". Ответы остальных путей: {details}"
            )
        raise RuntimeError(
            "HTTP-порт отвечает, но ISAPI там не найден (HTTP 404 на всех путях): похоже, на этом "
            "порту работает не регистратор (роутер или другой веб-сервер) либо устройство без ISAPI. "
            "Проверьте HTTP-порт или отметьте «Не определять каналы автоматически» и укажите каналы вручную. "
            f"Подробности: {details}")

    def _store_probed_device(self, device, credentials, channels):
        """Записать устройство и его каналы; безопасно вызывать из рабочего потока."""
        if not channels or len(channels) > 512:
            raise ValueError("Устройство вернуло недопустимое число каналов")
        group_id = add_group(device["group_name"]) if device.get("group_name") else None
        names = device.get("channel_names") or {}
        base = device["name"]
        device_ids = []
        with database() as db:
            for channel in channels:
                title = devmgmt.channel_title(base, channel, names, single=len(channels) == 1)
                cursor = db.execute(
                    """INSERT INTO devices
                    (name,host,sdk_port,http_port,rtsp_port,channel,stream,protocol,
                     group_id,serial_no,device_model,host_name,category,door_count,firmware,status)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (title, device["host"], device["sdk_port"], device["http_port"],
                     device["rtsp_port"], channel, device["stream"], device["protocol"],
                     group_id, device.get("serial_no", ""), device.get("device_model", ""),
                     device.get("device_name") or base, device.get("category", "video"),
                     int(device.get("door_count") or 0), device.get("firmware", ""),
                     "online" if vendors.has_api(device) else ""))
                device_ids.append(cursor.lastrowid)
        if vendors.has_api(device):
            for device_id in device_ids:
                self.session_credentials[device_id] = dict(credentials)
            try:
                save_credentials(device, credentials)
            except (CredentialStoreError, sqlite3.Error) as exc:
                GLib.idle_add(self.notify, f"Устройство добавлено, но пароль не сохранён: {exc}")
        return device_ids

    def _save_probed_device(self, dialog, add_button, status, device, credentials, channels):
        try:
            self._store_probed_device(device, credentials, channels)
        except ValueError as exc:
            return self._device_probe_failed(add_button, status, str(exc))
        except sqlite3.IntegrityError:
            return self._device_probe_failed(add_button, status, "Один или несколько каналов уже добавлены")
        self.refresh()
        dialog.close()
        self.notify(f"Подключено. Найдено каналов: {len(channels)}")
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _device_probe_failed(add_button, status, message):
        status.set_text(message)
        add_button.set_sensitive(True)
        return GLib.SOURCE_REMOVE

    def delete_device(self, device_id):
        self.delete_devices([device_id])
