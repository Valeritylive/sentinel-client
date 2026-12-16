"""Окно «Система».

Вкладки: Управление устройствами · Персона · Транспорт · Уровень доступа ·
Видеодомофон · Событие и тревога · Учётная запись и безопасность · Конфигурация системы.
"""
from __future__ import annotations


from gi.repository import Gtk


TABS = (("devices", "Управление устройствами", "devices"), ("person", "Персона", "persons"),
        ("vehicle", "Транспорт", "persons"), ("access", "Уровень доступа", "access"),
        ("intercom", "Видеодомофон", "access"), ("event", "Событие и тревога", "alarms"),
        ("accounts", "Учётная запись и безопасность", "users"), ("config", "Конфигурация системы", "system"))


from sentinel_system_devices import SystemDevicesMixin
from sentinel_system_people import SystemPeopleMixin
from sentinel_system_access import SystemAccessMixin
from sentinel_system_accounts import SystemAccountsMixin
from sentinel_system_config import SystemConfigMixin


class SystemWindow(SystemDevicesMixin, SystemPeopleMixin, SystemAccessMixin, SystemAccountsMixin, SystemConfigMixin, Gtk.Window):
    def __init__(self, owner):
        super().__init__(title="Система")
        self.owner = owner
        self.set_transient_for(owner)
        self.set_default_size(*owner._initial_window_size(1280, 820))
        self.set_hide_on_close(True)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        tabs.add_css_class("system-tabs")
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_vexpand(True)
        self.tab_buttons = {}
        first = None
        builders = {"devices": self._devices_page, "person": self._persons_page, "vehicle": self._vehicles_page,
                    "access": self._access_page, "intercom": self._intercom_page, "event": self._event_page,
                    "accounts": self._accounts_page, "config": self._config_page}
        for key, title, _perm in TABS:
            button = Gtk.ToggleButton(label=title)
            if first:
                button.set_group(first)
            else:
                first = button
            button.connect("toggled", lambda b, k=key: b.get_active() and self._show(k))
            tabs.append(button)
            self.tab_buttons[key] = button
            self.stack.add_named(builders[key](), key)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        scroller.set_child(tabs)
        root.append(scroller)
        root.append(self.stack)
        self.set_child(root)
        first.set_active(True)
        self._show("devices")

    # ------------------------------------------------------------------ навигация
    def _show(self, key):
        self.stack.set_visible_child_name(key)
        refresh = {"devices": self.refresh_devices, "person": self.refresh_persons,
                   "vehicle": self.refresh_vehicles, "access": self.refresh_access,
                   "event": self.refresh_rules, "accounts": self.refresh_accounts}.get(key)
        if refresh:
            refresh()

    def open(self, section=None, sub=None):
        allowed = {k for k, _t, perm in TABS if self.owner.session.can(perm)}
        for key, button in self.tab_buttons.items():
            button.set_sensitive(key in allowed)
        section = section or "devices"
        if section not in allowed:
            section = next(iter(allowed), None)
            if section is None:
                self.owner.notify("Нет прав на системную конфигурацию", error=True)
                return
        self.tab_buttons[section].set_active(True)
        self._show(section)
        if sub == "add" and section == "devices":
            self.show_add_device()
        elif sub == "hikconnect" and section == "devices":
            self.show_add_device("hikconnect")
        elif sub and sub.startswith("details:") and section == "devices":
            self.show_device_details(int(sub.split(":", 1)[1]))
        elif sub == "add" and section == "person":
            self.edit_person(None)
        elif sub == "import" and section == "person":
            self.import_persons()
        elif sub == "add" and section == "accounts":
            self.edit_user(None)
        elif sub and section == "config":
            self.config_nav[sub].set_active(True)
        self.present()
