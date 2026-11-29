"""Протокол устройств Dahua (HTTP API /cgi-bin + RTSP), без GTK.

Всё, что нужно клиенту и серверу для камер и регистраторов Dahua-совместимых
производителей:

* сведения об устройстве: ``magicBox.cgi?action=getSystemInfo`` / ``getMachineName`` /
  ``getSoftwareVersion``;
* список каналов и их имена: ``configManager.cgi?action=getConfig&name=ChannelTitle``
  (запасной путь — ``devVideoInput.cgi?action=getCollect``);
* живое видео: ``rtsp://host:554/cam/realmonitor?channel=N&subtype=0|1``;
* архив: ``rtsp://host:554/cam/playback?channel=N&starttime=ГГГГ_ММ_ДД_чч_мм_сс&endtime=…``
  (время — по часам устройства, без зоны);
* поиск записей: ``mediaFileFind.cgi`` (factory.create → findFile → findNextFile → close/destroy);
* события: ``eventManager.cgi?action=attach&codes=[All]&heartbeat=5`` (multipart, строки
  ``Code=VideoMotion;action=Start;index=0``);
* снимок, PTZ, время, тревожные выходы, перезагрузка;
* поиск в локальной сети по DHIP (UDP 37810).

Номера каналов в интерфейсе Sentinel начинаются с 1, как и в RTSP и mediaFileFind;
в событиях и в конфигурации (``index``, ``ChannelTitle[i]``) Dahua считает с 0.
"""
from __future__ import annotations

import json
import re
import socket
import struct
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime

from sentinel_protocols import authenticated_opener

PROTOCOL = "dahua"
MAX_CHANNELS = 512
MAX_EVENT_BUFFER = 1024 * 1024

# Код события Dahua -> ключ типа события Sentinel (sentinel_alarms.EVENT_TYPES).
EVENT_CODES = {
    "VideoMotion": "motion",
    "SmartMotionHuman": "human",
    "SmartMotionVehicle": "motion",
    "CrossLineDetection": "line",
    "CrossRegionDetection": "intrusion",
    "LeftDetection": "intrusion",
    "VideoBlind": "tamper",
    "VideoAbnormalDetection": "tamper",
    "VideoLoss": "video_loss",
    "AlarmLocal": "io",
    "ExAlarm": "io",
    "FaceDetection": "face",
    "FaceRecognition": "face",
    "HumanTrait": "human",
    "TrafficJunction": "anpr_any",
    "TrafficParking": "anpr_any",
    "ANPR": "anpr_any",
    "StorageFailure": "hdd",
    "StorageNotExist": "hdd",
    "StorageLowSpace": "hdd",
    "StorageFailureAlarm": "hdd",
    "AccessControl": "access",
    "DoorStatus": "access",
}
# Служебные коды, которые не являются событиями для журнала.
IGNORED_CODES = {"Heartbeat", "NewFile", "TimeChange", "NTPAdjustTime", "RtspSessionDisconnect",
                 "LoginFailure", "SystemState", "InterVideoAccess", "VideoMotionInfo", "RecordDelete"}

# Направления PTZ Sentinel -> код команды ptz.cgi
PTZ_CODES = {(0, 1): "Up", (0, -1): "Down", (-1, 0): "Left", (1, 0): "Right",
             (-1, 1): "LeftUp", (1, 1): "RightUp", (-1, -1): "LeftDown", (1, -1): "RightDown"}


# ---------------------------------------------------------------- HTTP
def base_url(device) -> str:
    port = int(device.get("http_port") or 80)
    scheme = "https" if port == 443 else "http"
    host = device["host"]
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{scheme}://{host}:{port}"


def request(device, credentials, path, timeout=12, method="GET", body=None):
    """Запрос к /cgi-bin устройства (Digest; Basic — только по правилам authenticated_opener)."""
    url = base_url(device) + path
    opener = authenticated_opener(url, credentials.get("username", ""), credentials.get("password", ""))
    data = body.encode("utf-8") if isinstance(body, str) else body
    req = urllib.request.Request(url, data=data, method=method)
    with opener.open(req, timeout=timeout) as response:
        return response.read()


def open_stream(device, credentials, path, timeout=45):
    url = base_url(device) + path
    opener = authenticated_opener(url, credentials.get("username", ""), credentials.get("password", ""))
    return opener.open(urllib.request.Request(url), timeout=timeout)


def parse_kv(payload) -> dict[str, str]:
    """Ответ вида ``key=value`` по строкам -> словарь (пустые и строки без «=» пропускаются)."""
    text = payload.decode("utf-8", "replace") if isinstance(payload, (bytes, bytearray)) else str(payload)
    result = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip():
            result[key.strip()] = value.strip()
    return result


def check_ok(payload) -> None:
    """Команды setConfig/ptz отвечают «OK»; иначе — текст ошибки устройства."""
    text = (payload.decode("utf-8", "replace") if isinstance(payload, (bytes, bytearray)) else str(payload)).strip()
    if text and not text.upper().startswith("OK"):
        raise RuntimeError(f"устройство ответило: {text[:160]}")


# ---------------------------------------------------------------- сведения об устройстве
def parse_system_info(system_info, machine_name=b"", software=b"") -> dict[str, str]:
    """Сведения в общем виде Sentinel: deviceName / model / serialNumber / firmwareVersion."""
    values = parse_kv(system_info)
    info = {}
    model = values.get("deviceType") or values.get("updateSerial") or ""
    if model:
        info["model"] = model[:120]
    if values.get("serialNumber"):
        info["serialNumber"] = values["serialNumber"][:120]
    name = parse_kv(machine_name).get("name", "")
    if name:
        info["deviceName"] = name[:120]
    version = parse_kv(software).get("version", "")
    if version:
        # «2.800.0000000.25.R,build:2021-03-05» -> версия и дата сборки
        number, _sep, build = version.partition(",build:")
        info["firmwareVersion"] = number.strip()[:80]
        if build.strip():
            info["firmwareReleasedDate"] = build.strip()[:40]
    return info


def device_info(device, credentials, timeout=12) -> dict[str, str]:
    """Сведения об устройстве. Ошибка getSystemInfo (401, нет связи) пробрасывается."""
    system_info = request(device, credentials, "/cgi-bin/magicBox.cgi?action=getSystemInfo", timeout)
    extra = {}
    for key, path in (("machine", "/cgi-bin/magicBox.cgi?action=getMachineName"),
                      ("software", "/cgi-bin/magicBox.cgi?action=getSoftwareVersion")):
        try:
            extra[key] = request(device, credentials, path, timeout)
        except Exception:
            extra[key] = b""
    return parse_system_info(system_info, extra["machine"], extra["software"])


_TITLE = re.compile(r"^table\.ChannelTitle\[(\d+)\]\.Name$")


def parse_channel_titles(payload) -> dict[int, str]:
    """``table.ChannelTitle[0].Name=Вход`` -> {1: "Вход"} (номера с 1)."""
    names = {}
    for key, value in parse_kv(payload).items():
        match = _TITLE.match(key)
        if match:
            number = int(match.group(1)) + 1
            if 1 <= number <= MAX_CHANNELS:
                names[number] = value[:120]
    return names


def channel_count_from_collect(payload) -> int:
    """``result=4`` из devVideoInput.cgi?action=getCollect."""
    value = parse_kv(payload).get("result", "")
    return int(value) if value.isdigit() else 0


def discover_channels(device, credentials, timeout=12):
    """(номера каналов, {номер: имя}). Ошибки авторизации и связи — понятным текстом."""
    import urllib.error
    names: dict[int, str] = {}
    count = 0
    try:
        names = parse_channel_titles(request(
            device, credentials, "/cgi-bin/configManager.cgi?action=getConfig&name=ChannelTitle", timeout))
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise RuntimeError("Устройство отклонило учётные данные (HTTP 401). Проверьте логин и пароль.") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Не удалось подключиться к устройству: {exc.reason}. "
                           f"Проверьте адрес и HTTP-порт ({device.get('http_port', 80)}).") from exc
    try:
        count = channel_count_from_collect(request(
            device, credentials, "/cgi-bin/devVideoInput.cgi?action=getCollect", timeout))
    except Exception:
        count = 0
    channels = sorted(names) if names else list(range(1, min(count, MAX_CHANNELS) + 1))
    if not channels:
        raise RuntimeError("HTTP-порт отвечает, но устройство не вернуло список каналов по HTTP API. "
                           "Проверьте тип устройства и HTTP-порт или укажите каналы вручную.")
    return channels, {k: v for k, v in names.items() if v}


# ---------------------------------------------------------------- RTSP
def subtype(stream) -> int:
    """main -> 0, sub -> 1, third -> 2 (subtype в RTSP)."""
    return {"sub": 1, "third": 2}.get(stream, 0)


def live_path(channel, stream="main") -> str:
    return f"cam/realmonitor?channel={int(channel)}&subtype={subtype(stream)}"


def wall_time(moment) -> str:
    """Время по часам устройства для RTSP: 2026_11_29_09_15_00."""
    return moment.strftime("%Y_%m_%d_%H_%M_%S")


def playback_path(channel, start_wall, end_wall, stream="main") -> str:
    """Путь архива; start_wall/end_wall — наивные datetime по часам устройства."""
    return (f"cam/playback?channel={int(channel)}&subtype={subtype(stream)}"
            f"&starttime={wall_time(start_wall)}&endtime={wall_time(end_wall)}")


def rtsp_uri(device, credentials, path) -> str:
    user = urllib.parse.quote(credentials.get("username", ""), safe="")
    password = urllib.parse.quote(credentials.get("password", ""), safe="")
    if not user:
        raise ValueError("Введите имя пользователя устройства")
    host = device["host"]
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"rtsp://{user}:{password}@{host}:{int(device.get('rtsp_port') or 554)}/{path}"


def is_playback_uri(uri) -> bool:
    return "/cam/playback" in (uri or "")


# ---------------------------------------------------------------- время
def parse_device_datetime(text):
    """«2026-11-29 9:05:00» (Dahua не всегда дополняет нулями) -> наивный datetime."""
    match = re.match(r"\s*(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{1,2}):(\d{1,2})", text or "")
    if not match:
        raise ValueError(f"Неизвестный формат времени: {text!r}")
    return datetime(*(int(part) for part in match.groups()))


def format_device_datetime(wall) -> str:
    return wall.strftime("%Y-%m-%d %H:%M:%S")


def set_time_path(moment) -> str:
    """Установка времени: местное время компьютера (устройство хранит своё местное время)."""
    local = moment.astimezone().replace(tzinfo=None)
    return "/cgi-bin/global.cgi?action=setCurrentTime&time=" + urllib.parse.quote(format_device_datetime(local))


def sync_time(device, credentials, moment):
    check_ok(request(device, credentials, set_time_path(moment)))


# ---------------------------------------------------------------- поиск записей
_ITEM = re.compile(r"^items\[(\d+)\]\.(.+)$")


def parse_find_items(payload) -> list[dict]:
    """Ответ findNextFile -> список словарей (Flags/Events собраны в списки)."""
    items: dict[int, dict] = {}
    for key, value in parse_kv(payload).items():
        match = _ITEM.match(key)
        if not match:
            continue
        item = items.setdefault(int(match.group(1)), {"Flags": [], "Events": []})
        field = match.group(2)
        list_match = re.match(r"^(Flags|Events)\[\d+\]$", field)
        if list_match:
            item[list_match.group(1)].append(value)
        else:
            item[field] = value
    return [items[index] for index in sorted(items)]


def record_kind(item) -> str:
    """Флаги и события файла -> continuous / motion / alarm / smart (цвета шкалы Sentinel)."""
    events = {e.lower() for e in item.get("Events", [])}
    flags = {f.lower() for f in item.get("Flags", [])}
    if "alarmlocal" in events or "exalarm" in events:
        return "alarm"
    if "videomotion" in events or "smartmotionhuman" in events or "smartmotionvehicle" in events:
        return "motion"
    if events or "event" in flags:
        return "smart"
    return "continuous"


def search_recordings(device, credentials, channel, start_wall, end_wall, max_files=1000, timeout=12):
    """Файлы записи за интервал: [{"start", "end", "kind", "stream"}] (время — по часам устройства)."""
    created = parse_kv(request(device, credentials, "/cgi-bin/mediaFileFind.cgi?action=factory.create", timeout))
    handle = created.get("result", "")
    if not handle:
        raise RuntimeError("устройство не создало поиск записей (mediaFileFind)")
    found = []
    try:
        query = urllib.parse.urlencode({
            "action": "findFile", "object": handle, "condition.Channel": int(channel),
            "condition.StartTime": format_device_datetime(start_wall),
            "condition.EndTime": format_device_datetime(end_wall),
            "condition.Types[0]": "dav"})
        try:
            check_ok(request(device, credentials, "/cgi-bin/mediaFileFind.cgi?" + query, timeout))
        except RuntimeError:
            return []   # «Error» = за интервал нет записей
        while len(found) < max_files:
            page = request(device, credentials, "/cgi-bin/mediaFileFind.cgi?" + urllib.parse.urlencode(
                {"action": "findNextFile", "object": handle, "count": 100}), timeout)
            items = parse_find_items(page)
            for item in items:
                try:
                    began = parse_device_datetime(item.get("StartTime", ""))
                    finished = parse_device_datetime(item.get("EndTime", ""))
                except ValueError:
                    continue
                if finished <= began:
                    continue
                found.append({"start": began, "end": finished, "kind": record_kind(item),
                              "stream": "sub" if item.get("VideoStream", "").lower().startswith("extra") else "main"})
            if len(items) < 100:
                break
    finally:
        for action in ("close", "destroy"):
            try:
                request(device, credentials, f"/cgi-bin/mediaFileFind.cgi?action={action}&object={handle}", timeout)
            except Exception:
                pass
    found.sort(key=lambda item: item["start"])
    return found


# ---------------------------------------------------------------- события
def attach_path(heartbeat=5) -> str:
    return f"/cgi-bin/eventManager.cgi?action=attach&codes=%5BAll%5D&heartbeat={int(heartbeat)}"


def boundary_of(response) -> bytes:
    content_type = ""
    try:
        content_type = response.headers.get("Content-Type", "") or ""
    except AttributeError:
        pass
    match = re.search(r"boundary=\"?([^\";]+)\"?", content_type)
    value = match.group(1) if match else "myboundary"
    return value[2:].encode() if value.startswith("--") else value.encode()


def iter_event_bodies(response, stop_event: threading.Event, boundary: bytes | None = None):
    """Тела частей multipart из eventManager attach (без заголовков частей)."""
    marker = b"--" + (boundary or boundary_of(response))
    buffer = b""
    while not stop_event.is_set():
        reader = getattr(response, "read1", None)
        chunk = reader(4096) if reader is not None else response.read(4096)
        if not chunk:
            if stop_event.is_set():
                return
            raise ConnectionError("Устройство закрыло поток событий")
        buffer += chunk
        while True:
            first = buffer.find(marker)
            if first < 0:
                break
            header_end = buffer.find(b"\r\n\r\n", first)
            length = None
            if header_end >= 0:
                match = re.search(rb"Content-Length:\s*(\d+)", buffer[first:header_end], re.IGNORECASE)
                length = int(match.group(1)) if match else None
            if length is not None:
                # Часть с Content-Length отдаём сразу, не дожидаясь следующей (heartbeat через 5 с).
                body_start = header_end + 4
                if len(buffer) < body_start + length:
                    buffer = buffer[first:]
                    break
                text = buffer[body_start:body_start + length].strip()
                buffer = buffer[body_start + length:]
            else:
                second = buffer.find(marker, first + len(marker))
                if second < 0:
                    buffer = buffer[first:]
                    break
                part = buffer[first + len(marker):second]
                buffer = buffer[second:]
                head, sep, body = part.partition(b"\r\n\r\n")
                text = (body if sep else head).strip()
            if text:
                yield text
        if len(buffer) > MAX_EVENT_BUFFER:
            buffer = buffer[-64 * 1024:]


def parse_event_line(text) -> dict | None:
    """``Code=VideoMotion;action=Start;index=0;data={...}`` -> {"code", "action", "index", "data"}."""
    text = text.decode("utf-8", "replace") if isinstance(text, (bytes, bytearray)) else str(text)
    text = text.strip()
    if not text.startswith("Code="):
        return None
    head, sep, data_text = text.partition(";data=")
    fields = {}
    for piece in head.split(";"):
        key, eq, value = piece.partition("=")
        if eq:
            fields[key.strip().lower()] = value.strip()
    data = {}
    if sep:
        try:
            data = json.loads(data_text)
        except json.JSONDecodeError:
            data = {}
    index = fields.get("index", "")
    return {"code": fields.get("code", ""), "action": fields.get("action", ""),
            "index": int(index) if index.lstrip("-").isdigit() else None,
            "data": data if isinstance(data, dict) else {}}


def _plate(data) -> str:
    for path in (("TrafficCar", "PlateNumber"), ("Object", "Text"), ("PlateNumber",)):
        node = data
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        if isinstance(node, str) and node.strip():
            return node.strip()
    return ""


def event_from_body(body, device) -> dict | None:
    """Тело части потока событий -> событие Sentinel (тот же вид, что у alarms.parse_event_xml)."""
    parsed = parse_event_line(body)
    if parsed is not None:
        code = parsed["code"]
        if not code or code in IGNORED_CODES or parsed["action"].lower() not in ("start", "pulse"):
            return None
        key = EVENT_CODES.get(code, "")
        plate = _plate(parsed["data"])
        if plate and not key:
            key = "anpr_any"
        category = "event"
        if key in ("face", "human"):
            category = "person"
        elif key.startswith("anpr"):
            category = "vehicle"
        details = {}
        for name in ("Name", "Direction", "ObjectType", "UserID", "CardNo", "Door"):
            value = parsed["data"].get(name)
            if isinstance(value, (str, int)) and str(value):
                details[name[0].lower() + name[1:]] = str(value)
        if plate:
            details["licensePlate"] = plate
        index = parsed["index"]
        return {
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "device_id": device.get("id"), "device_name": device.get("name", ""),
            "host": device.get("host", ""), "channel": str(index + 1) if index is not None and index >= 0 else "",
            "raw_type": code, "event_type": key or code, "category": category,
            "state": "active", "plate": plate, "details": details,
        }
    return None


def iter_events(response, device, stop_event):
    for body in iter_event_bodies(response, stop_event):
        event = event_from_body(body, device)
        if event:
            yield event


# ---------------------------------------------------------------- снимок, PTZ, выходы, перезагрузка
def snapshot_path(channel) -> str:
    return f"/cgi-bin/snapshot.cgi?channel={int(channel)}"


def snapshot(device, credentials, channel=None, timeout=12) -> bytes:
    return request(device, credentials, snapshot_path(channel or device.get("channel") or 1), timeout)


def ptz_code(pan, tilt, zoom) -> str | None:
    """Скорости pan/tilt/zoom Sentinel (−100…100) -> код ptz.cgi (None — остановка)."""
    if zoom:
        return "ZoomTele" if zoom > 0 else "ZoomWide"
    key = ((pan > 0) - (pan < 0), (tilt > 0) - (tilt < 0))
    return PTZ_CODES.get(key)


def ptz_speed(pan, tilt, zoom) -> int:
    """Скорость Dahua 1…8 из скорости Sentinel 0…100."""
    value = max(abs(pan), abs(tilt), abs(zoom))
    return max(1, min(8, round(value / 100 * 8)))


def ptz_path(channel, action, code, arg1=0, arg2=0, arg3=0) -> str:
    return (f"/cgi-bin/ptz.cgi?action={action}&channel={int(channel)}&code={code}"
            f"&arg1={int(arg1)}&arg2={int(arg2)}&arg3={int(arg3)}")


_last_ptz: dict[tuple, str] = {}
_ptz_lock = threading.Lock()


def ptz_move(device, credentials, pan, tilt, zoom, timeout=3):
    """Непрерывное движение; (0, 0, 0) останавливает последнее движение этого канала."""
    key = (device.get("host"), int(device.get("http_port") or 80), int(device.get("channel") or 1))
    code = ptz_code(pan, tilt, zoom)
    with _ptz_lock:
        previous = _last_ptz.pop(key, None)
        if code:
            _last_ptz[key] = code
    channel = device.get("channel") or 1
    if code is None:
        if previous:
            check_ok(request(device, credentials, ptz_path(channel, "stop", previous), timeout))
        return
    speed = ptz_speed(pan, tilt, zoom)
    check_ok(request(device, credentials, ptz_path(channel, "start", code, 0 if code.startswith("Zoom") else speed,
                                                   speed, 0), timeout))


def ptz_preset(device, credentials, action, number, timeout=6):
    """action: goto / set / clear."""
    code = {"goto": "GotoPreset", "set": "SetPreset", "clear": "ClearPreset"}[action]
    check_ok(request(device, credentials, ptz_path(device.get("channel") or 1, "start", code, 0, number, 0), timeout))


def parse_presets(payload) -> list[tuple[str, str]]:
    """getPresets -> [(номер, имя)]."""
    rows: dict[int, dict] = {}
    for key, value in parse_kv(payload).items():
        match = re.match(r"^presets\[(\d+)\]\.(Index|Name)$", key)
        if match:
            rows.setdefault(int(match.group(1)), {})[match.group(2)] = value
    return [(row.get("Index", ""), row.get("Name", "")) for _i, row in sorted(rows.items()) if row.get("Index")]


def presets(device, credentials, timeout=6):
    return parse_presets(request(
        device, credentials, f"/cgi-bin/ptz.cgi?action=getPresets&channel={int(device.get('channel') or 1)}", timeout))


def ptz_tools_command(device, credentials, suffix, method="PUT", body=None, timeout=6) -> bytes:
    """Команды окна «PTZ» (пути вида ISAPI /presets, /patrols/N/start, /patterns/N/run) для ptz.cgi.

    Список пресетов возвращается в виде XML PTZPresetList, чтобы окно разбирало ответ
    одинаково для всех типов устройств.
    """
    import html
    import xml.etree.ElementTree as ET
    channel = device.get("channel") or 1
    parts = [p for p in suffix.split("/") if p]
    if parts == ["presets"] and method == "GET":
        items = "".join(f"<PTZPreset><id>{html.escape(number)}</id><presetName>{html.escape(name)}</presetName>"
                        "</PTZPreset>" for number, name in presets(device, credentials, timeout))
        return f"<PTZPresetList>{items}</PTZPresetList>".encode()
    if len(parts) >= 2 and parts[1].isdigit():
        kind, number, action = parts[0], int(parts[1]), (parts[2] if len(parts) > 2 else "")
        if kind == "presets" and action == "goto":
            ptz_preset(device, credentials, "goto", number, timeout)
            return b"OK"
        if kind == "presets" and not action:
            ptz_preset(device, credentials, "set", number, timeout)
            return b"OK"
        if kind == "patrols" and action in ("start", "stop"):
            code = "StartTour" if action == "start" else "StopTour"
            check_ok(request(device, credentials, ptz_path(channel, "start", code, number, 0, 0), timeout))
            return b"OK"
        if kind == "patrols" and not action and body:
            root = ET.fromstring(body)
            preset_ids = [int(node.text) for node in root.iter()
                          if node.tag.rsplit("}", 1)[-1] == "presetID" and (node.text or "").strip().isdigit()]
            check_ok(request(device, credentials, ptz_path(channel, "start", "ClearTour", number, 0, 0), timeout))
            for preset in preset_ids:
                check_ok(request(device, credentials, ptz_path(channel, "start", "AddTour", number, preset, 0), timeout))
            return b"OK"
        pattern_codes = {"recordstart": "SetPatternBegin", "recordstop": "SetPatternEnd",
                         "run": "StartPattern", "stop": "StopPattern"}
        if kind == "patterns" and action in pattern_codes:
            check_ok(request(device, credentials, ptz_path(channel, "start", pattern_codes[action], number, 0, 0),
                             timeout))
            return b"OK"
    raise RuntimeError("команда PTZ не поддерживается этим типом устройства")


def alarm_output_path(output, active) -> str:
    """Тревожный выход (номер с 1): Mode 1 — включён принудительно, 0 — автоматически (выключен)."""
    return (f"/cgi-bin/configManager.cgi?action=setConfig&AlarmOut%5B{max(0, int(output) - 1)}%5D.Mode="
            f"{1 if active else 0}")


def set_alarm_output(device, credentials, output, active, timeout=12):
    check_ok(request(device, credentials, alarm_output_path(output, active), timeout))


def reboot(device, credentials, timeout=12):
    check_ok(request(device, credentials, "/cgi-bin/magicBox.cgi?action=reboot", timeout))


# ---------------------------------------------------------------- поиск в сети (DHIP)
DHIP_GROUP = "239.255.255.251"
DHIP_PORT = 37810


def discovery_message(request_id=1) -> bytes:
    body = json.dumps({"method": "DHDiscover.search", "params": {"mac": "", "uni": 1}},
                      separators=(",", ":")).encode()
    header = b"\x20\x00\x00\x00DHIP" + struct.pack("<IIIIII", 0, request_id, len(body), 0, len(body), 0)
    return header + body


def parse_discovery_reply(payload) -> dict | None:
    """Ответ DHIP -> устройство в виде строки «Автопоиска» (как у sentinel_discovery)."""
    start = payload.find(b"{")
    if start < 0:
        return None
    text = payload[start:].rstrip(b"\x00").decode("utf-8", "replace")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        try:
            data, _end = json.JSONDecoder().raw_decode(text)
        except json.JSONDecodeError:
            return None
    info = (data.get("params") or {}).get("deviceInfo") if isinstance(data, dict) else None
    if not isinstance(info, dict):
        return None
    ipv4 = info.get("IPv4Address") or {}
    host = ipv4.get("IPAddress") if isinstance(ipv4, dict) else ""
    if not host:
        return None

    def number(name, default):
        value = info.get(name)
        return int(value) if isinstance(value, int) or (isinstance(value, str) and value.isdigit()) else default
    return {
        "host": host, "model": str(info.get("DeviceType") or info.get("DeviceClass") or ""),
        "serial_no": str(info.get("SerialNo") or ""), "mac": str(info.get("Mac") or ""),
        "sdk_port": number("Port", 37777), "http_port": number("HttpPort", 80),
        "firmware": str(info.get("Version") or ""), "activated": True,
        "dhcp": bool(ipv4.get("DhcpEnable")) if isinstance(ipv4, dict) else False,
        "channels": 0, "subnet": str(ipv4.get("SubnetMask") or "") if isinstance(ipv4, dict) else "",
        "gateway": str(ipv4.get("DefaultGateway") or "") if isinstance(ipv4, dict) else "",
        "protocol": PROTOCOL,
    }


def discover(timeout=3.0, interface_address="0.0.0.0", sock_factory=None):
    """Разослать DHIP-запрос (мультикаст и широковещательно) и собрать ответы."""
    factory = sock_factory or (lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP))
    sock = factory()
    found = {}
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        try:
            sock.bind((interface_address, DHIP_PORT))
            membership = socket.inet_aton(DHIP_GROUP) + socket.inet_aton(interface_address)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        except OSError:
            sock.bind((interface_address, 0))
        sock.settimeout(0.3)
        message = discovery_message()
        for target in ((DHIP_GROUP, DHIP_PORT), ("255.255.255.255", DHIP_PORT)):
            try:
                sock.sendto(message, target)
            except OSError:
                pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                payload, _addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            device = parse_discovery_reply(payload)
            if device:
                found[device["host"]] = device
    finally:
        sock.close()
    return sorted(found.values(), key=lambda d: tuple(int(p) if p.isdigit() else 0 for p in d["host"].split(".")))
