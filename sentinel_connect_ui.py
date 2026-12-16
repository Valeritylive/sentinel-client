"""Запуск потоков: живое видео, облачный поток, учётные данные, адреса RTSP."""
from __future__ import annotations

import sqlite3
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from gi.repository import GLib, Gtk

import sentinel_cloudstream as cloudstream
import sentinel_dahua as dahua
import sentinel_hikconnect as hikconnect
import sentinel_layouts as layouts
import sentinel_storage as storage
import sentinel_vendors as vendors
from sentinel_common import make_label
from sentinel_storage import CredentialStoreError, load_devices, load_saved_credentials, save_credentials


class ConnectMixin:
    def open_live_dialog(self, device, slot_index=None):
        def start_in_target_slot(camera, credentials):
            self.session_credentials[camera["id"]] = dict(credentials)
            if getattr(self, "grid_context", "live") == "playback":
                self._place_camera(self.selected_slot if slot_index is None else slot_index, camera, credentials)
            elif slot_index is None:
                self.start_live(camera, credentials)
            else:
                self._start_preview(slot_index, camera, credentials)

        try:
            saved = self._get_device_credentials(device)
        except (CredentialStoreError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            self.notify(f"Не удалось прочитать сохранённые учётные данные: {exc}")
            saved = None
        if saved:
            try:
                start_in_target_slot(device, saved)
            except Exception as exc:
                self.notify(str(exc))
            return
        self._credentials_dialog("Live view · " + device["name"], device, start_in_target_slot)

    def _get_device_credentials(self, device):
        credentials = self.session_credentials.get(device["id"])
        if not credentials:
            credentials = load_saved_credentials(device)
            if credentials:
                self.session_credentials[device["id"]] = dict(credentials)
        if not credentials and device.get("cloud_serial"):
            # Устройство из облака P2P: без пароля регистратора видео идёт через облако.
            credentials = {"username": "", "password": ""}
        return credentials

    # ------------------------------------------------------------ облачное видео P2P
    def _cloud_preferred(self, device):
        return bool(device.get("cloud_serial")) and storage.get_setting(
            f"cloud_video:{device['cloud_serial']}") == "1"

    def _use_cloud_stream(self, device, credentials, playback, direct_uri):
        if not device.get("cloud_serial") or playback is not None or direct_uri is not None:
            return False
        return not credentials.get("username") or self._cloud_preferred(device)

    def _open_cloud_stream(self, device):
        try:
            session_state = hikconnect.cloud_session(device["cloud_serial"])
        except hikconnect.HikConnectError as exc:
            raise RuntimeError(f"{device['name']}: облачное видео недоступно: {exc}") from exc
        try:
            code = hikconnect.load_validate_code(device["cloud_serial"])
        except CredentialStoreError:
            code = ""
        try:
            return cloudstream.CloudStreamProcess(cloudstream.build_request(device, session_state, code))
        except cloudstream.CloudStreamError as exc:
            if exc.code == "runtime":
                self._install_cloud_runtime()
                raise RuntimeError("Устанавливается модуль облачного видео P2P (один раз, около минуты). "
                                   "Откройте камеру снова, когда появится сообщение об установке.") from exc
            raise RuntimeError(f"{device['name']}: {exc}") from exc

    def _ask_validate_code(self, slot, device, state, error):
        """Видео зашифровано: спросить код проверки (6 заглавных букв на наклейке регистратора)."""
        serial = device["cloud_serial"]
        title = (f"{device.get('host_name') or device['name']}: {error}. Введите код проверки устройства "
                 "(6 заглавных букв на наклейке или в настройках шифрования регистратора)")

        def save(code):
            try:
                hikconnect.save_validate_code(serial, code.upper())
            except CredentialStoreError as exc:
                self.notify(f"Код не сохранён: {exc}", error=True)
                return
            try:
                self._start_preview(slot, device, state.get("credentials") or {},
                                    stream_override=state.get("device", {}).get("stream"))
            except Exception as exc:
                self.notify(str(exc), error=True)

        self.notify(title, error=True)
        self._ask_text(f"Код проверки · {device.get('host_name') or device['name']}", "", save)

    def _install_cloud_runtime(self):
        if getattr(self, "_cloud_install_running", False):
            return
        self._cloud_install_running = True

        def work():
            try:
                cloudstream.install_runtime()
                message = "Модуль облачного видео P2P установлен. Откройте камеру снова."
            except Exception as exc:
                message = f"Не удалось установить модуль облачного видео: {exc}"
            GLib.idle_add(finish, message)

        def finish(message):
            self._cloud_install_running = False
            self.notify(message)
            return GLib.SOURCE_REMOVE

        threading.Thread(target=work, daemon=True).start()

    def start_all_channels(self, *_args):
        self.devices = load_devices()
        if not self.devices:
            self.notify("Сначала добавьте камеры в раздел «Устройства»")
            return
        self.start_channels(self.devices)

    def start_channels(self, channels):
        """Открывает в виде все переданные каналы, начиная с первого окна.

        Во вкладке «Удалённое воспроизведение» каналы сразу переводятся в синхронное
        воспроизведение с момента под курсором шкалы."""
        channels = [c for c in channels if c.get("category") != "access"]
        if not channels:
            self.notify("У устройства нет видеоканалов")
            return
        targets = channels[:64]
        if len(channels) > 64:
            self.notify(f"Найдено {len(channels)} каналов; эта раскладка поддерживает до 64. "
                        "Будут запущены первые 64.")
        if len(targets) > self.layout_count:
            new_count = next((count for count in (1, 4, 9, 16, 25, 36, 49, 64)
                              if count >= len(targets)), 64)
            self._set_layout(None, new_count)

        progress = {"index": 0, "started": 0, "errors": []}
        credentials_cache = {}

        def credential_key(device):
            return device["host"], int(device.get("http_port", 80))

        def start_camera(slot_index, device, credentials):
            self.session_credentials[device["id"]] = dict(credentials)
            try:
                if hasattr(self, "_place_camera"):
                    self._place_camera(slot_index, device, credentials)
                else:
                    self._start_preview(slot_index, device, credentials)
                self.streams[slot_index]["frame_interval"] = 0.25
                progress["started"] += 1
            except Exception as exc:
                progress["errors"].append(f"{device['name']}: {exc}")

        def pump():
            if progress["index"] >= len(targets):
                summary = f"Запущено каналов: {progress['started']} из {len(targets)}"
                if progress["errors"]:
                    summary += f". Ошибок: {len(progress['errors'])}. {progress['errors'][0]}"
                self.notify(summary)
                return GLib.SOURCE_REMOVE
            slot_index = progress["index"]
            device = targets[slot_index]
            try:
                credentials = self.session_credentials.get(device["id"])
                key = credential_key(device)
                if not credentials:
                    credentials = credentials_cache.get(key)
                    if credentials is None:
                        credentials = load_saved_credentials(device)
                        if credentials:
                            credentials_cache[key] = credentials
                    if credentials:
                        self.session_credentials[device["id"]] = dict(credentials)
            except (OSError, RuntimeError, subprocess.TimeoutExpired):
                credentials = None
            if not credentials and device.get("cloud_serial"):
                credentials = {"username": "", "password": ""}     # видео через облако P2P
            if credentials:
                start_camera(slot_index, device, credentials)
                progress["index"] += 1
                return GLib.SOURCE_CONTINUE

            def start_after_credentials(camera, entered_credentials):
                credentials_cache[credential_key(camera)] = dict(entered_credentials)
                start_camera(slot_index, camera, entered_credentials)
                progress["index"] += 1
                GLib.timeout_add(120, pump)

            self._credentials_dialog("Live view · " + device["name"], device, start_after_credentials)
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(120, pump)

    def _credentials_dialog(self, title, device, callback, playback=None):
        try:
            saved = self._get_device_credentials(device)
        except (CredentialStoreError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            self.notify(str(exc))
            saved = None
        if saved:
            credentials = dict(saved)
            if playback:
                credentials.update({"start": playback[0], "end": playback[1]})
            try:
                callback(device, credentials)
            except Exception as exc:
                self.notify(str(exc))
            return
        dialog = Gtk.Dialog(title=title, transient_for=self, modal=True)
        dialog.set_resizable(True)
        dialog.set_default_size(*self._initial_window_size(460, 300))
        dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
        dialog.add_button("Открыть поток", Gtk.ResponseType.ACCEPT)
        dialog.get_widget_for_response(Gtk.ResponseType.ACCEPT).add_css_class("suggested-action")
        grid = Gtk.Grid(column_spacing=12, row_spacing=11)
        grid.set_margin_top(20)
        grid.set_margin_bottom(20)
        grid.set_margin_start(20)
        grid.set_margin_end(20)
        username = Gtk.Entry(placeholder_text="Имя пользователя")
        password = Gtk.PasswordEntry(show_peek_icon=True, placeholder_text="Пароль")
        self._field(grid, "Устройство", make_label(f"{device['host']} · CH {device['channel']}"), 0)
        self._field(grid, "Имя пользователя", username, 1)
        self._field(grid, "Пароль", password, 2)
        custom = None
        next_row = 3
        if device["protocol"] == "custom":
            custom = Gtk.Entry(placeholder_text="rtsp://адрес/путь")
            self._field(grid, "RTSP URL", custom, next_row)
            next_row += 1
        if playback:
            start = Gtk.Entry(text=playback[0])
            end = Gtk.Entry(text=playback[1])
            self._field(grid, "Начало", start, next_row)
            self._field(grid, "Конец", end, next_row + 1)
            next_row += 2
        dialog.get_content_area().append(grid)

        def response(dlg, result):
            if result == Gtk.ResponseType.ACCEPT:
                try:
                    extra = {"username": username.get_text(), "password": password.get_text()}
                    if custom:
                        extra["rtsp_url"] = custom.get_text()
                    if playback:
                        extra["start"] = start.get_text()
                        extra["end"] = end.get_text()
                    callback(device, extra)
                    try:
                        save_credentials(device, {key: value for key, value in extra.items()
                                                  if key in ("username", "password", "rtsp_url")})
                    except (CredentialStoreError, sqlite3.Error) as exc:
                        self.notify(f"Поток открыт, но пароль не сохранён: {exc}")
                    dlg.close()
                except Exception as exc:
                    self.notify(str(exc))
                    return
            else:
                dlg.close()
        dialog.connect("response", response)
        dialog.present()

    def _stream_url(self, device, credentials, playback=None):
        user = urllib.parse.quote(credentials.get("username", ""), safe="")
        password = urllib.parse.quote(credentials.get("password", ""), safe="")
        if not user:
            raise ValueError("Введите имя пользователя устройства")
        auth = user + ":" + password + "@"
        if vendors.is_dahua(device):
            if not playback:
                return vendors.live_uri(device, credentials)
            clock = self.device_clock(device)
            start_moment = datetime.fromisoformat(playback[0]).astimezone()
            end_moment = datetime.fromisoformat(playback[1]).astimezone()
            if end_moment <= start_moment:
                raise ValueError("Время окончания должно быть позже начала")
            return dahua.rtsp_uri(device, credentials, dahua.playback_path(
                device["channel"], clock.wall(start_moment), clock.wall(end_moment), device.get("stream", "main")))
        if device["protocol"] == "hikvision":
            stream_num = int(device["channel"]) * 100 + layouts.STREAM_SUFFIX.get(device["stream"], 1)
            if playback:
                # Время в часах регистратора: NVR с timeType=local понимает «Z» как своё местное время.
                clock = self.device_clock(device)
                start_moment = datetime.fromisoformat(playback[0]).astimezone()
                end_moment = datetime.fromisoformat(playback[1]).astimezone()
                if end_moment <= start_moment:
                    raise ValueError("Время окончания должно быть позже начала")
                start, end = clock.rtsp(start_moment), clock.rtsp(end_moment)
                path = f"Streaming/tracks/{stream_num}?" + urllib.parse.urlencode({"starttime": start, "endtime": end})
            else:
                path = f"Streaming/Channels/{stream_num}"
            return f"rtsp://{auth}{device['host']}:{device['rtsp_port']}/{path}"
        parsed = urllib.parse.urlparse(credentials.get("rtsp_url", ""))
        if parsed.scheme != "rtsp" or parsed.hostname != device["host"]:
            raise ValueError("RTSP URL должна использовать адрес добавленного устройства")
        if playback:
            start = self._utc_timestamp(playback[0])
            end = self._utc_timestamp(playback[1])
            if end <= start:
                raise ValueError("Время окончания должно быть позже начала")
            query = urllib.parse.parse_qs(parsed.query)
            query.update({"starttime": [start], "endtime": [end]})
            parsed = parsed._replace(query=urllib.parse.urlencode(query, doseq=True))
        return parsed._replace(netloc=auth + parsed.netloc).geturl()

    def _utc_timestamp(self, value):
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
