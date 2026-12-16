"""Константы главного окна: разделы, заголовки страниц, скорости воспроизведения."""
from __future__ import annotations

SPEEDS = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0)
MODULE_PAGES = {
    "main_view": "overview", "overview": "overview",
    "playback": "archive", "archive": "archive",
    "events": "alarms", "alarms": "alarms",
    "emap": "emap", "access": "access",
    "summary": "dashboard", "dashboard": "dashboard", "logs": "dashboard",
    "local_files": "local_files", "board": "board",
    "parking": "parking", "wall": "wall", "patrol": "patrol", "evidence": "evidence",
}
PAGE_TITLES = {"board": "Панель мониторинга", "archive": "Поиск записей", "alarms": "Центр событий", "emap": "Электронная карта",
               "access": "Контроль доступа", "dashboard": "Статистика", "local_files": "Локальные файлы",
               "parking": "Парковка", "wall": "Видеостена", "patrol": "Патрулирование", "evidence": "Доказательства"}
# Старые ключи разделов → ключи вкладок.
MODULE_ALIASES = {"overview": "main_view", "alarms": "events", "dashboard": "summary", "logs": "summary"}
SYSTEM_MODULES = {"devices": "devices", "event_config": "event", "storage": "config:storage",
                  "accounts": "accounts", "settings": "config"}
