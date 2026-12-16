"""Общие константы и мелкие помощники главного окна Sentinel PRO."""
from __future__ import annotations

from pathlib import Path

from gi.repository import Gtk

import sentinel_widgets as W

APP_ID = "io.sentinel.SentinelPro"
APP_VERSION = Path(__file__).resolve().parent.joinpath("VERSION").read_text(encoding="utf-8").strip()
ROOT = Path(__file__).resolve().parent
# Hikvision sends a keep-alive roughly every 10 s; a short socket timeout kills a healthy alert stream.
ALARM_READ_TIMEOUT = 45
ALARM_RECONNECT_MIN = 2
ALARM_RECONNECT_MAX = 60
EXPORT_NO_DATA_SECONDS = 30   # экспорт: столько ждём первые байты видео от регистратора


def stylesheet():
    W.install_css()


def make_label(text: str, css_class: str | None = None):
    label = Gtk.Label(label=text)
    label.set_xalign(0)
    if css_class:
        label.add_css_class(css_class)
    return label
