"""Типы устройств (протоколы производителей) и их возможности, без GTK.

Единое место, где перечислены поддерживаемые протоколы. Остальной код не сравнивает
``device["protocol"]`` со строками, а спрашивает ``supports(device, "playback")`` и т. п.;
так новый производитель добавляется описанием здесь и своим модулем протокола.

* ``hikvision`` — HTTP API ISAPI + RTSP /Streaming (исторический ключ, хранится в БД);
* ``dahua``     — HTTP API /cgi-bin + RTSP /cam/realmonitor (модуль sentinel_dahua);
* ``custom``/``rtsp`` — произвольный RTSP-адрес без управления устройством.

Названия в интерфейсе нейтральные: имя производителя показывается только в списке
«Тип устройства», где у протокола нет другого общепринятого названия.
"""
from __future__ import annotations

import urllib.parse

import sentinel_dahua as dahua
import sentinel_layouts as layouts

ISAPI = "hikvision"
DAHUA = dahua.PROTOCOL
CUSTOM = "custom"

# Порядок — как в выпадающем списке «Тип устройства».
API_PROTOCOLS = (ISAPI, DAHUA)
CHOICES = (
    (ISAPI, "ISAPI / RTSP (автонастройка)"),
    (DAHUA, "Dahua HTTP API / RTSP (автонастройка)"),
    (CUSTOM, "Пользовательский RTSP"),
)
SHORT_TITLES = {ISAPI: "ISAPI", DAHUA: "HTTP API (CGI)", CUSTOM: "RTSP", "rtsp": "RTSP"}

# Что умеет Sentinel с устройством каждого типа.
_COMMON = {"api", "info", "channels", "streams", "playback", "search", "events", "ptz", "ptz_presets",
           "snapshot", "time", "status", "alarm_output", "reboot", "discovery", "range"}
CAPABILITIES = {
    ISAPI: _COMMON | {"ptz_patrols", "position3d", "access", "talk", "arming", "cloud", "time_zone"},
    DAHUA: _COMMON | {"ptz_patrols"},
    CUSTOM: set(),
    "rtsp": set(),
}
DEFAULT_PORTS = {ISAPI: {"http_port": 80, "rtsp_port": 554, "sdk_port": 8000},
                 DAHUA: {"http_port": 80, "rtsp_port": 554, "sdk_port": 37777},
                 CUSTOM: {"http_port": 80, "rtsp_port": 554, "sdk_port": 8000}}


def protocol_of(device) -> str:
    return (device or {}).get("protocol") or ISAPI


def has_api(device) -> bool:
    """Устройство управляется по HTTP API (не просто RTSP-адрес)."""
    return protocol_of(device) in API_PROTOCOLS


def supports(device, capability) -> bool:
    return capability in CAPABILITIES.get(protocol_of(device), set())


def is_isapi(device) -> bool:
    return protocol_of(device) == ISAPI


def is_dahua(device) -> bool:
    return protocol_of(device) == DAHUA


def short_title(device_or_protocol) -> str:
    protocol = device_or_protocol if isinstance(device_or_protocol, str) else protocol_of(device_or_protocol)
    return SHORT_TITLES.get(protocol, protocol or "RTSP")


def choice_index(protocol) -> int:
    for index, (key, _title) in enumerate(CHOICES):
        if key == protocol:
            return index
    return len(CHOICES) - 1


def protocol_at(index) -> str:
    return CHOICES[index][0] if 0 <= index < len(CHOICES) else CUSTOM


def normalize(value) -> str:
    """Значение из CSV/REST: hikvision|isapi, dahua|cgi, rtsp|custom."""
    text = (value or "").strip().lower()
    if text in ("", "hikvision", "isapi", "hik"):
        return ISAPI
    if text in ("dahua", "cgi", "dh"):
        return DAHUA
    if text in ("rtsp", "custom"):
        return CUSTOM
    raise ValueError(f"Неизвестный тип устройства: {value}")


def unsupported_text(device, what) -> str:
    """Сообщение «это действие недоступно для такого устройства»."""
    return f"{what}: недоступно для устройств типа «{short_title(device)}»"


# ---------------------------------------------------------------- RTSP
def live_uri(device, credentials, stream=None) -> str:
    """RTSP живого потока для устройств с API (ISAPI и Dahua)."""
    stream = stream or device.get("stream") or "main"
    if is_dahua(device):
        return dahua.rtsp_uri(device, credentials, dahua.live_path(device["channel"], stream))
    user = urllib.parse.quote(credentials.get("username", ""), safe="")
    password = urllib.parse.quote(credentials.get("password", ""), safe="")
    if not user:
        raise ValueError("Введите имя пользователя устройства")
    number = int(device["channel"]) * 100 + layouts.STREAM_SUFFIX.get(stream, 1)
    return f"rtsp://{user}:{password}@{device['host']}:{device['rtsp_port']}/Streaming/Channels/{number}"


# ---------------------------------------------------------------- общие операции с устройствами
def http_request(device, credentials, path, method="GET", body=None, content_type="application/xml", timeout=12):
    """HTTP-запрос к устройству с API (Digest; Basic — по правилам authenticated_opener)."""
    import urllib.request
    from sentinel_protocols import authenticated_opener
    url = f"http://{device['host']}:{device.get('http_port', 80)}{path}"
    opener = authenticated_opener(url, credentials["username"], credentials.get("password", ""))
    data = body.encode("utf-8") if isinstance(body, str) else body
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": content_type})
    with opener.open(req, timeout=timeout) as response:
        return response.read()


def device_info(device, credentials, timeout=12) -> dict:
    """Сведения в общем виде: deviceName, model, serialNumber, firmwareVersion."""
    if is_dahua(device):
        return dahua.device_info(device, credentials, timeout)
    from sentinel_protocols import parse_device_info
    return parse_device_info(http_request(device, credentials, "/ISAPI/System/deviceInfo", timeout=timeout))


def open_event_stream(device, credentials, stop_event, timeout=45):
    """(ответ, итератор событий Sentinel) для потока тревог устройства; ответ закрывает вызывающий."""
    if is_dahua(device):
        response = dahua.open_stream(device, credentials, dahua.attach_path(), timeout=timeout)
        return response, dahua.iter_events(response, device, stop_event)
    import urllib.request
    import sentinel_alarms as alarms
    from sentinel_protocols import authenticated_opener, iter_alert_payloads
    url = f"http://{device['host']}:{device.get('http_port', 80)}/ISAPI/Event/notification/alertStream"
    opener = authenticated_opener(url, credentials["username"], credentials.get("password", ""))
    response = opener.open(urllib.request.Request(url, headers={"Accept": "multipart/mixed"}), timeout=timeout)

    def events():
        for payload in iter_alert_payloads(response, stop_event):
            event = alarms.parse_event_xml(payload, device)
            if event:
                yield event
    return response, events()


def sync_time(device, credentials, moment):
    if is_dahua(device):
        return dahua.sync_time(device, credentials, moment)
    from sentinel_protocols import build_time_xml
    http_request(device, credentials, "/ISAPI/System/time", "PUT", build_time_xml(moment))


def snapshot(device, credentials, timeout=10) -> bytes:
    if is_dahua(device):
        return dahua.snapshot(device, credentials, timeout=timeout)
    return http_request(device, credentials, f"/ISAPI/Streaming/channels/{int(device['channel']) * 100 + 1}/picture",
                        timeout=timeout)


def set_alarm_output(device, credentials, output, active):
    if is_dahua(device):
        return dahua.set_alarm_output(device, credentials, output, active)
    import sentinel_alarms as alarms
    http_request(device, credentials, alarms.alarm_output_path(output), "PUT", alarms.alarm_output_xml(active))


def goto_preset(device, credentials, preset):
    if is_dahua(device):
        return dahua.ptz_preset(device, credentials, "goto", int(preset))
    http_request(device, credentials, f"/ISAPI/PTZCtrl/channels/{device['channel']}/presets/{int(preset)}/goto", "PUT")


def reboot(device, credentials):
    if is_dahua(device):
        return dahua.reboot(device, credentials)
    http_request(device, credentials, "/ISAPI/System/reboot", "PUT")


def discover_channels(device, credentials):
    """(номера каналов, {номер: имя}) для устройства с API."""
    if is_dahua(device):
        return dahua.discover_channels(device, credentials)
    from sentinel_protocols import parse_channel_ids, parse_channel_names, parse_streaming_channel_ids
    channels, names = [], {}
    for path, tag in (("/ISAPI/ContentMgmt/InputProxy/channels", "InputProxyChannel"),
                      ("/ISAPI/System/Video/inputs/channels", "VideoInputChannel"),
                      ("/ISAPI/Streaming/channels", None)):
        try:
            payload = http_request(device, credentials, path)
        except Exception as exc:
            if "401" in str(exc):
                raise RuntimeError("Устройство отклонило логин или пароль") from exc
            continue
        try:
            channels = parse_channel_ids(payload, tag) if tag else parse_streaming_channel_ids(payload)
            if tag and not names:
                names = parse_channel_names(payload, tag)
        except Exception:
            continue
        if channels:
            return channels, names
    raise RuntimeError("Не удалось получить список каналов по ISAPI")
