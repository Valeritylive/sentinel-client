"""Окно клиента с устройством Dahua: добавление, адреса видео, поиск записей (поддельный /cgi-bin)."""
import http.server
import sys
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import gtk_stub

gtk_stub.install()
import sentinel_storage as storage
import app as app_module
import sentinel_device_add_ui as device_add_ui
from test_dahua import FakeDahua
from test_shell_smoke import ShellSmoke


class DahuaWindowSmoke(ShellSmoke):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeDahua)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _probe_and_store(self):
        device = {"name": "Склад", "group_name": "", "host": "127.0.0.1", "protocol": "dahua", "sdk_port": 37777,
                  "http_port": self.server.server_address[1], "rtsp_port": 554, "stream": "main"}
        credentials = {"username": "admin", "password": "secret"}
        channels = self.win.discover_device_channels(device, credentials)
        device.update(self.win._probe_device_extras(device, credentials))
        with patch.object(device_add_ui, "save_credentials"):
            self.win._store_probed_device(device, credentials, channels)
        self.win.refresh()
        return credentials

    def test_add_dahua_nvr(self):
        self._probe_and_store()
        devices = sorted(self.win.devices, key=lambda d: d["channel"])
        self.assertEqual([d["channel"] for d in devices], [1, 2])
        self.assertEqual(devices[0]["protocol"], "dahua")
        self.assertEqual(devices[0]["device_model"], "NVR4208-8P")
        self.assertEqual(devices[0]["serial_no"], "4L0123PAZ")
        self.assertIn("Вход", devices[0]["name"])
        self.assertEqual(devices[0]["status"], "online")

    def test_stream_urls_and_search(self):
        credentials = self._probe_and_store()
        device = sorted(self.win.devices, key=lambda d: d["channel"])[1]
        live = self.win._stream_url(dict(device, stream="sub"), credentials)
        self.assertTrue(live.endswith(":554/cam/realmonitor?channel=2&subtype=1"))
        archive = self.win._stream_url(device, credentials, ("2026-11-29 09:00:00", "2026-11-29 09:30:00"))
        self.assertTrue(archive.endswith("/cam/playback?channel=2&subtype=0&starttime=2026_11_29_09_00_00"
                                         "&endtime=2026_11_29_09_30_00"))
        start = datetime(2026, 11, 29).astimezone()
        found = self.win.search_recordings(device, credentials, start, start.replace(hour=23))
        self.assertEqual([kind for *_rest, kind in found], ["continuous", "motion"])
        self.assertEqual(found[1][0].hour, 9)
        self.assertIn("/cam/playback?channel=2", found[0][2])
        self.assertEqual(self.win.search_recordings(device, credentials, start, start.replace(hour=23),
                                                    record_type="motion")[0][3], "motion")

    def test_details_and_status(self):
        self._probe_and_store()
        self.win.open_system("devices")
        self.win.system_window.show_device_details(self.win.devices[0]["id"])
        info = self.win.device_api_info(self.win.devices[0], {"username": "a", "password": "b"})
        self.assertEqual(info["deviceName"], "Склад NVR")

    def test_add_dialog_lists_types(self):
        self.win.add_device()


if __name__ == "__main__":
    unittest.main()
