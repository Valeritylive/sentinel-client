"""Общие помощники форм для окон «Система», «Управление доступом» и других."""
from __future__ import annotations

from gi.repository import Gtk

import sentinel_widgets as W


def _field(grid, row, title, widget):
    grid.attach(W.label(title, "muted"), 0, row, 1, 1)
    widget.set_hexpand(True)
    grid.attach(widget, 1, row, 1, 1)
    return widget


def _form():
    grid = Gtk.Grid(column_spacing=12, row_spacing=9)
    W.margins(grid, 14)
    return grid


def _dialog(parent, title, accept="Сохранить", width=520, height=-1):
    dialog = Gtk.Dialog(title=title, transient_for=parent, modal=True)
    dialog.set_default_size(width, height)
    dialog.add_button("Отмена", Gtk.ResponseType.CANCEL)
    if accept:
        dialog.add_button(accept, Gtk.ResponseType.ACCEPT).add_css_class("red-button")
    return dialog


def _dropdown(strings, selected=0):
    widget = Gtk.DropDown.new_from_strings(list(strings))
    if strings:
        widget.set_selected(max(0, min(selected, len(strings) - 1)))
    return widget


def _toolbar(*items):
    bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    for item in items:
        bar.append(item)
    return bar


def _spacer():
    box = Gtk.Box()
    box.set_hexpand(True)
    return box


def _scroll(child):
    scroll = Gtk.ScrolledWindow()
    scroll.set_vexpand(True)
    scroll.set_hexpand(True)
    scroll.set_child(child)
    return scroll
