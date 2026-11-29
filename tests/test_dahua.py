import http.server
import threading
import unittest
import urllib.parse
from datetime import datetime

import sentinel_dahua as dahua
import sentinel_protocols as protocols
import sentinel_vendors as vendors


class FakeResponse:
    def __init__(self, chunks, content_type="multipart/x-mixed-replace; boundary=myboundary"):
        self.chunks = list(chunks)
        self.headers = {"Content-Type": content_type}

    def read1(self, _size):
        return self.chunks.pop(0) if self.chunks else b""


class FakeDahua(http.server.BaseHTTPRequestHandler):
    """Минимальный /cgi-bin регистратора на 2 канала (без авторизации)."""
    calls = []

    def log_message(self, *_args):
        pass

    def _send(self, text, code=200):
        body = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(parsed.query))
        FakeDahua.calls.append((parsed.path, query))
        action = query.get("action")
        if parsed.path == "/cgi-bin/magicBox.cgi" and action == "getSystemInfo":
            return self._send("deviceType=NVR4208-8P\r\nprocessor=ST7108\r\nserialNumber=4L0123PAZ\r\n")
        if parsed.path == "/cgi-bin/magicBox.cgi" and action == "getMachineName":
            return self._send("name=Склад NVR\r\n")
        if parsed.path == "/cgi-bin/magicBox.cgi" and action == "getSoftwareVersion":
            return self._send("version=4.001.0000000.3.R,build:2023-05-12\r\n")
        if parsed.path == "/cgi-bin/configManager.cgi" and query.get("name") == "ChannelTitle":
            return self._send("table.ChannelTitle[0].Name=Вход\r\ntable.ChannelTitle[1].Name=Двор\r\n")
        if parsed.path == "/cgi-bin/devVideoInput.cgi":
            return self._send("result=2\r\n")
        if parsed.path == "/cgi-bin/mediaFileFind.cgi":
            if action == "factory.create":
                return self._send("result=08137\r\n")
            if action == "findFile":
                return self._send("OK\r\n")
            if action == "findNextFile":
                return self._send(
                    "found=2\r\n"
                    "items[0].Channel=1\r\nitems[0].StartTime=2026-11-29 8:00:00\r\n"
                    "items[0].EndTime=2026-11-29 9:00:00\r\nitems[0].Flags[0]=Timing\r\nitems[0].Type=dav\r\n"
                    "items[0].VideoStream=Main\r\n"
                    "items[1].Channel=1\r\nitems[1].StartTime=2026-11-29 09:10:00\r\n"
                    "items[1].EndTime=2026-11-29 09:12:30\r\nitems[1].Flags[0]=Event\r\n"
                    "items[1].Events[0]=VideoMotion\r\nitems[1].Type=dav\r\n")
            return self._send("OK\r\n")
        if parsed.path == "/cgi-bin/ptz.cgi":
            if action == "getPresets":
                return self._send("presets[0].Index=1\r\npresets[0].Name=Ворота\r\n"
                                  "presets[1].Index=5\r\npresets[1].Name=Парковка\r\n")
            return self._send("OK\r\n")
        if parsed.path == "/cgi-bin/global.cgi":
            return self._send("OK\r\n")
        self._send("Error\r\nBad Request!\r\n", 400)


class DahuaServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeDahua)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.device = {"host": "127.0.0.1", "http_port": cls.server.server_address[1], "rtsp_port": 554,
                      "channel": 1, "protocol": "dahua"}
        cls.credentials = {"username": "admin", "password": "secret"}

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeDahua.calls = []

    def test_device_info(self):
        info = dahua.device_info(self.device, self.credentials)
        self.assertEqual(info["model"], "NVR4208-8P")
        self.assertEqual(info["serialNumber"], "4L0123PAZ")
        self.assertEqual(info["deviceName"], "Склад NVR")
        self.assertEqual(info["firmwareVersion"], "4.001.0000000.3.R")
        self.assertEqual(vendors.device_info(self.device, self.credentials)["model"], "NVR4208-8P")

    def test_channels_with_names(self):
        channels, names = dahua.discover_channels(self.device, self.credentials)
        self.assertEqual(channels, [1, 2])
        self.assertEqual(names, {1: "Вход", 2: "Двор"})
        self.assertEqual(vendors.discover_channels(self.device, self.credentials)[0], [1, 2])

    def test_search_recordings_closes_handle(self):
        found = dahua.search_recordings(self.device, self.credentials, 1, datetime(2026, 11, 29),
                                        datetime(2026, 11, 29, 23, 59, 59))
        self.assertEqual([item["kind"] for item in found], ["continuous", "motion"])
        self.assertEqual(found[0]["start"], datetime(2026, 11, 29, 8))
        actions = [q.get("action") for path, q in FakeDahua.calls if path == "/cgi-bin/mediaFileFind.cgi"]
        self.assertEqual(actions, ["factory.create", "findFile", "findNextFile", "close", "destroy"])
        find = next(q for path, q in FakeDahua.calls if q.get("action") == "findFile")
        self.assertEqual(find["condition.Channel"], "1")
        self.assertEqual(find["condition.StartTime"], "2026-11-29 00:00:00")

    def test_ptz_tools_presets_as_xml(self):
        payload = dahua.ptz_tools_command(self.device, self.credentials, "/presets", "GET")
        self.assertIn(b"<id>5</id><presetName>\xd0\x9f", payload)
        dahua.ptz_tools_command(self.device, self.credentials, "/presets/5/goto")
        goto = FakeDahua.calls[-1][1]
        self.assertEqual((goto["code"], goto["arg2"]), ("GotoPreset", "5"))
        body = "<PTZPatrol><PatrolSequenceList><PatrolSequence><presetID>1</presetID></PatrolSequence>" \
               "<PatrolSequence><presetID>5</presetID></PatrolSequence></PatrolSequenceList></PTZPatrol>"
        dahua.ptz_tools_command(self.device, self.credentials, "/patrols/2", "PUT", body)
        codes = [(q["code"], q["arg1"], q["arg2"]) for _p, q in FakeDahua.calls[-3:]]
        self.assertEqual(codes, [("ClearTour", "2", "0"), ("AddTour", "2", "1"), ("AddTour", "2", "5")])

    def test_ptz_move_and_stop_uses_last_code(self):
        dahua.ptz_move(self.device, self.credentials, -56, 56, 0)
        dahua.ptz_move(self.device, self.credentials, 0, 0, 0)
        start, stop = FakeDahua.calls[-2][1], FakeDahua.calls[-1][1]
        self.assertEqual((start["action"], start["code"]), ("start", "LeftUp"))
        self.assertEqual((stop["action"], stop["code"]), ("stop", "LeftUp"))

    def test_sync_time(self):
        dahua.sync_time(self.device, self.credentials, datetime(2026, 11, 29, 9, 5).astimezone())
        query = FakeDahua.calls[-1][1]
        self.assertEqual(query["action"], "setCurrentTime")
        self.assertEqual(query["time"], "2026-11-29 09:05:00")


class DahuaParsingTests(unittest.TestCase):
    def test_rtsp_paths(self):
        device = {"host": "10.0.0.5", "rtsp_port": 5554, "channel": 3, "protocol": "dahua", "stream": "sub"}
        self.assertEqual(vendors.live_uri(device, {"username": "ad min", "password": "p@ss"}),
                         "rtsp://ad%20min:p%40ss@10.0.0.5:5554/cam/realmonitor?channel=3&subtype=1")
        path = dahua.playback_path(3, datetime(2026, 11, 29, 9, 0, 5), datetime(2026, 11, 29, 9, 10))
        self.assertEqual(path, "cam/playback?channel=3&subtype=0&starttime=2026_11_29_09_00_05"
                               "&endtime=2026_11_29_09_10_00")

    def test_archive_options_skip_onvif_replay(self):
        self.assertEqual(protocols.archive_rtsp_options("rtsp://h/cam/playback?channel=1"), (("protocols", "tcp"),))
        self.assertIn(("onvif-mode", "true"), protocols.archive_rtsp_options("rtsp://h/Streaming/tracks/101"))

    def test_playback_uri_keeps_query_and_adds_credentials(self):
        uri = "rtsp://192.168.1.108:554/cam/playback?channel=1&subtype=0&starttime=2026_11_29_09_00_00"
        result = protocols.playback_uri_for_device(uri, {"host": "203.0.113.4", "rtsp_port": 10554},
                                                   {"username": "admin", "password": "x"})
        self.assertEqual(result, "rtsp://admin:x@203.0.113.4:10554/cam/playback?channel=1&subtype=0"
                                 "&starttime=2026_11_29_09_00_00")

    def test_event_stream(self):
        device = {"id": 7, "name": "Въезд", "host": "10.0.0.5"}
        chunks = [b"--myboundary\r\nContent-Type: text/plain\r\nContent-Length: 9\r\n\r\nHeartbeat\r\n",
                  b"--myboundary\r\nContent-Type: text/plain\r\n\r\nCode=VideoMotion;action=Start;index=1\r\n",
                  b"--myboundary\r\nContent-Type: text/plain\r\n\r\nCode=VideoMotion;action=Stop;index=1\r\n"
                  b"--myboundary\r\nContent-Type: text/plain\r\n\r\nCode=TrafficJunction;action=Pulse;index=0;"
                  b'data={\n "TrafficCar" : { "PlateNumber" : "A123BC77" }\n}\r\n--myboundary\r\n']
        events = []
        with self.assertRaises(ConnectionError):
            for event in dahua.iter_events(FakeResponse(chunks), device, threading.Event()):
                events.append(event)
        self.assertEqual([(e["event_type"], e["channel"]) for e in events], [("motion", "2"), ("anpr_any", "1")])
        self.assertEqual(events[1]["plate"], "A123BC77")
        self.assertEqual(events[1]["category"], "vehicle")
        self.assertEqual(events[0]["device_id"], 7)

    def test_event_with_content_length_is_delivered_without_waiting(self):
        body = b"Code=AlarmLocal;action=Start;index=0"
        chunks = [b"--myboundary\r\nContent-Type: text/plain\r\nContent-Length: %d\r\n\r\n" % len(body) + body]
        stream = dahua.iter_events(FakeResponse(chunks), {"id": 1}, threading.Event())
        self.assertEqual(next(stream)["event_type"], "io")

    def test_event_stream_raises_on_close(self):
        with self.assertRaises(ConnectionError):
            list(dahua.iter_event_bodies(FakeResponse([]), threading.Event()))

    def test_record_kinds(self):
        self.assertEqual(dahua.record_kind({"Flags": ["Timing"], "Events": []}), "continuous")
        self.assertEqual(dahua.record_kind({"Flags": ["Event"], "Events": ["AlarmLocal"]}), "alarm")
        self.assertEqual(dahua.record_kind({"Flags": ["Event"], "Events": ["CrossLineDetection"]}), "smart")

    def test_device_datetime_unpadded(self):
        self.assertEqual(dahua.parse_device_datetime("2026-1-2 3:04:05"), datetime(2026, 1, 2, 3, 4, 5))

    def test_ptz_codes(self):
        self.assertEqual(dahua.ptz_code(0, 0, 50), "ZoomTele")
        self.assertEqual(dahua.ptz_code(40, -40, 0), "RightDown")
        self.assertIsNone(dahua.ptz_code(0, 0, 0))
        self.assertEqual(dahua.ptz_speed(56, 0, 0), 4)

    def test_alarm_output_path(self):
        self.assertTrue(dahua.alarm_output_path(1, True).endswith("AlarmOut%5B0%5D.Mode=1"))
        self.assertTrue(dahua.alarm_output_path(2, False).endswith("AlarmOut%5B1%5D.Mode=0"))

    def test_discovery_reply(self):
        payload = dahua.discovery_message()[:32] + (
            b'{"method":"client.notifyDevInfo","params":{"deviceInfo":{"DeviceType":"IPC-HFW2431S",'
            b'"SerialNo":"6G0ABC","Version":"2.800","HttpPort":8080,"Port":37777,'
            b'"IPv4Address":{"IPAddress":"192.168.1.108","SubnetMask":"255.255.255.0","DhcpEnable":false}}}}\x00')
        device = dahua.parse_discovery_reply(payload)
        self.assertEqual((device["host"], device["http_port"], device["protocol"]), ("192.168.1.108", 8080, "dahua"))
        self.assertEqual(len(dahua.discovery_message()[:32]), 32)
        self.assertIsNone(dahua.parse_discovery_reply(b"garbage"))


class VendorTests(unittest.TestCase):
    def test_capabilities(self):
        self.assertTrue(vendors.supports({"protocol": "dahua"}, "playback"))
        self.assertTrue(vendors.supports({"protocol": "hikvision"}, "access"))
        self.assertFalse(vendors.supports({"protocol": "dahua"}, "access"))
        self.assertFalse(vendors.supports({"protocol": "custom"}, "events"))
        self.assertTrue(vendors.has_api({}))  # старые записи без протокола — ISAPI

    def test_choices_and_normalize(self):
        self.assertEqual(vendors.protocol_at(1), "dahua")
        self.assertEqual(vendors.protocol_at(len(vendors.CHOICES) - 1), "custom")
        self.assertEqual(vendors.normalize("CGI"), "dahua")
        self.assertEqual(vendors.normalize(""), "hikvision")
        with self.assertRaises(ValueError):
            vendors.normalize("onvif2")

    def test_hikvision_live_uri_unchanged(self):
        device = {"host": "h", "rtsp_port": 554, "channel": 2, "protocol": "hikvision", "stream": "main"}
        self.assertEqual(vendors.live_uri(device, {"username": "a", "password": "b"}),
                         "rtsp://a:b@h:554/Streaming/Channels/201")


if __name__ == "__main__":
    unittest.main()
