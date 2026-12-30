"""Контейнер плитки — Gtk.Box (в GTK 4 у него append, но нет set_child).

Заглушка gtk_stub допускает любые методы, поэтому проверяем исходник.
"""
import re
import unittest
from pathlib import Path


class TileContainerTest(unittest.TestCase):
    def test_box_uses_append(self):
        src = (Path(__file__).resolve().parent.parent / "sentinel_grid_ui.py").read_text(encoding="utf-8")
        self.assertIn("aspect_frame = Gtk.Box()", src)
        self.assertIsNone(re.search(r"aspect_frame\.set_child\(", src))
        self.assertIn("aspect_frame.append(pane)", src)


if __name__ == "__main__":
    unittest.main()
