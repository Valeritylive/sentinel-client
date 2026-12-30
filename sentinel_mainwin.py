"""Главное окно (примесь к SentinelWindow).

  ┌ логотип │ вкладки видов … + │ Поиск  Система  ▦  ⤓  ?  admin▾  🔒 ┐
  │ левая панель │      видеосетка вида            │ правая панель     │
  │ ресурсы,     │                                  │ Тревога / Событие │
  │ карта, …     ├──────────────────────────────────┤                   │
  │ ярлыки       │ Живой просмотр | Воспроизведение, шкала времени     │
  └ строка состояния ─────────────────────────────────────────────────────┘
"""
from __future__ import annotations

from datetime import datetime

from gi.repository import Gdk, GLib, GObject, Gtk

import sentinel_dashboard as dash
import sentinel_layouts as layouts
import sentinel_module_art as module_art
import sentinel_reports as reports
import sentinel_security as security
import sentinel_shell as shell
import sentinel_storage as storage
import sentinel_timeline as tl
import sentinel_views as views
import sentinel_widgets as W

from sentinel_mainwin_bar import PlaybackBarMixin
from sentinel_mainwin_events import EventsPanelMixin
from sentinel_mainwin_resources import ResourcesMixin
from sentinel_mainwin_session import SessionMixin
from sentinel_mainwin_views import ViewTabsMixin
from sentinel_mainwin_consts import MODULE_ALIASES, SYSTEM_MODULES


class _HalfSizePaintable(GObject.Object, Gdk.Paintable):
    """Текстура, нарисованная в 2× (для HiDPI), с естественным размером вдвое меньше."""

    def __init__(self, texture):
        super().__init__()
        self.texture = texture

    def do_snapshot(self, snapshot, width, height):
        self.texture.snapshot(snapshot, width, height)

    def do_get_intrinsic_width(self):
        return self.texture.get_width() // 2

    def do_get_intrinsic_height(self):
        return self.texture.get_height() // 2

    def do_get_intrinsic_aspect_ratio(self):
        return self.texture.get_width() / max(1, self.texture.get_height())


class MainWindowMixin(ViewTabsMixin, ResourcesMixin, PlaybackBarMixin, EventsPanelMixin, SessionMixin):
    # ================================================================== построение
    def _build_window(self):
        self.view_tabs = views.ViewTabs()
        self.slot_resources = {}
        self._applying_tab = False
        self.hide_offline = False
        self.user_left_panel = True
        self.user_right_panel = True
        self._last_width = 0
        self.bar_mode = "live"
        self.bar_collapsed = False
        self.notifications = []
        self.timeline_cache = {}
        self.timeline_token = None
        self.session = security.local_session()
        self.system_window = None
        self.alarm_details_window = None
        self.door_states = {}
        self.set_titlebar(self._build_header())

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_vexpand(True)
        self.stack.set_hexpand(True)
        self.stack.add_named(Gtk.Box(), "overview")
        self.stack.add_named(self._archive_page(), "archive")
        self.stack.add_named(self._alarms_page(), "alarms")
        self.stack.add_named(self._emap_page(), "emap")
        self.stack.add_named(self._access_page(), "access")
        self.stack.add_named(self._dashboard_page(), "dashboard")
        self.stack.add_named(self._local_files_page(), "local_files")
        self.stack.add_named(self._board_page(), "board")
        self.stack.add_named(self._parking_page(), "parking")
        self.stack.add_named(self._wall_page(), "wall")
        self.stack.add_named(self._patrol_page(), "patrol")
        self.stack.add_named(self._evidence_page(), "evidence")
        self.stack.set_visible_child_name("overview")
        self.group_list = None

        workspace = self._overview_page()
        # Вкладки разделов как в профессиональных VMS: «Главная» с плитками разделов, «Главный просмотр»
        # и «Удалённое воспроизведение» (одна видеосетка, разный режим) и страницы модулей.
        self.module_tabs = shell.TabModel()
        self.page_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.page_stack.set_hexpand(True)
        self.page_stack.set_vexpand(True)
        self.home_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        home_scroll = Gtk.ScrolledWindow()
        home_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        home_scroll.set_child(self.home_box)
        self.page_stack.add_named(home_scroll, shell.HOME)
        self.page_stack.add_named(workspace, "workspace")
        module_scroll = Gtk.ScrolledWindow()
        module_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        module_scroll.set_child(self.stack)
        self.page_stack.add_named(module_scroll, "modules")
        self.toast = W.Toast()
        center = Gtk.Overlay()
        center.set_child(self.page_stack)
        center.add_overlay(self.toast)
        center.set_hexpand(True)
        center.set_vexpand(True)
        self.center_overlay = center

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.left_revealer = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_RIGHT)
        self.left_revealer.set_child(self._build_left_panel())
        self.left_revealer.set_reveal_child(True)
        body.append(self.left_revealer)
        self.left_handle = W.button("‹", self._toggle_left_panel, "panel-handle", "Скрыть/показать панель ресурсов")
        body.append(self.left_handle)
        body.append(center)
        self.right_handle = W.button("›", self._toggle_right_panel, "panel-handle", "Скрыть/показать панель тревог")
        body.append(self.right_handle)
        self.right_revealer = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_LEFT)
        self.right_revealer.set_child(self._build_right_panel())
        self.right_revealer.set_reveal_child(True)
        body.append(self.right_revealer)
        body.set_vexpand(True)

        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        main.append(body)
        main.append(self._status_bar())
        root = Gtk.Overlay()
        root.set_child(main)
        self.lock_layer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.lock_layer.add_css_class("lock-screen")
        self.lock_layer.set_visible(False)
        root.add_overlay(self.lock_layer)
        self.set_child(root)

        self.connect("close-request", self._on_close)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key_pressed)
        self.add_controller(keys)
        self._install_ptz_keys()
        activity = Gtk.EventControllerMotion()
        activity.connect("motion", lambda *_: self._note_activity())
        self.add_controller(activity)
        GLib.timeout_add_seconds(1, self._tick_clock)
        GLib.timeout_add(400, self._adaptive_tick)
        GLib.timeout_add(500, self._timeline_tick)
        self._new_view_tab()
        self.apply_role()
        self._show_module(shell.HOME)
        start = dash.start_module()
        if start != shell.HOME:
            GLib.idle_add(lambda: (self._show_module(start), False)[1])

    def _build_header(self):
        header = Gtk.HeaderBar()
        header.set_show_title_buttons(True)
        logo = W.button("⬢", lambda: self._show_module(shell.HOME), "hcl-logo", "Главная: выбор раздела", flat=True)
        header.pack_start(logo)
        self.module_tab_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        header.pack_start(self.module_tab_box)
        header.set_title_widget(Gtk.Label(label=""))
        self.header_buttons = {}
        lock = W.button("🔒", self.lock_client, tooltip="Заблокировать клиент")
        header.pack_end(lock)
        self.user_button = Gtk.MenuButton(label="admin ▾")
        self.user_button.set_popover(self._user_popover())
        header.pack_end(self.user_button)
        header.pack_end(W.button("?", self.show_about, tooltip="Справка и сочетания клавиш"))
        header.pack_end(W.button("⤓", lambda: self._show_module("local_files"),
                                 tooltip="Локальные файлы: снимки, записи, экспорт"))
        apps = Gtk.MenuButton(label="▦")
        apps.set_tooltip_text("Модули")
        apps.set_popover(self._modules_popover(apps))
        header.pack_end(apps)
        for key, text, tooltip, callback in (
                ("system", "⚙ Система", "Конфигурация системы", lambda: self.open_system()),
                ("search", "⌕ Поиск", "Поиск записей и событий", lambda: self._show_module("archive"))):
            widget = W.button(text, callback, tooltip=tooltip)
            self.header_buttons[key] = widget
            header.pack_end(widget)
        self.header = header
        return header

    def _user_popover(self):
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        W.margins(box, 8)
        self.user_title = W.label("admin", "section-title")
        box.append(self.user_title)
        self.user_mode_label = W.label("Локальный клиент Sentinel PRO", "muted")
        box.append(self.user_mode_label)
        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        for title, callback in (("Сервер Sentinel PRO…", self.open_server_dialog),
                                ("Облачный сервис P2P…", self.open_hikconnect),
                                ("Лицензии", self.show_license_info),
                                ("Резервное копирование и восстановление", self.backup_restore_dialog),
                                ("Локальная конфигурация", self.open_local_settings),
                                ("Сменить пароль", self.change_password_dialog),
                                ("О программе", self.show_about)):
            box.append(W.button(title, lambda cb=callback: (popover.popdown(), cb()), flat=True))
        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        box.append(W.button("Выйти", lambda: (popover.popdown(), self.log_out())))
        popover.set_child(box)
        return popover

    # ------------------------------------------------------------------ левая панель
    def _build_left_panel(self):
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        panel.add_css_class("side-panel")
        panel.set_size_request(240, -1)
        self.left_panel = panel
        self.camera_search = Gtk.SearchEntry(placeholder_text="Поиск")
        W.margins(self.camera_search, 6)
        self.camera_search.connect("search-changed", lambda *_: self._fill_resource_list())
        panel.append(self.camera_search)

        sections = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.resource_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        self.resource_list.set_margin_start(4)
        self.resource_section = W.section("Sentinel PRO", "⌂", self.resource_list, True,
                                          (("ⓘ", "Условные обозначения", self.show_resource_legend),
                                           ("⋯", "Действия", self._resource_root_menu)))
        sections.append(self.resource_section)

        self.left_sections = {}
        self.left_maps = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        self.left_sections["maps"] = W.section("Карта", "⌖", self.left_maps, False,
                                               (("＋", "Добавить карту", self.add_map),))
        sections.append(self.left_sections["maps"])
        stats = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        stats.append(W.button("◈ Сводка", lambda: self.open_report(None), "tree-row"))
        for key, title in reports.REPORTS.items():
            stats.append(W.button("▤ " + title, lambda k=key: self.open_report(k), "tree-row"))
        self.left_sections["stats"] = W.section("Статистика", "▤", stats)
        sections.append(self.left_sections["stats"])
        self.left_web = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        sections.append(W.section("Веб-страница", "◍", self.left_web, False,
                                  (("＋", "Добавить веб-страницу", self.add_web_page_dialog),)))
        files = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        for title, kind in (("Снимки", "captures"), ("Видеозаписи и экспорт", "records"),
                            ("Резервное хранилище", "storage")):
            files.append(W.button("▸ " + title, lambda k=kind: self.open_local_files(k), "tree-row"))
        self.left_sections["files"] = W.section("Локальные файлы", "▢", files)
        sections.append(self.left_sections["files"])
        self.custom_view_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        sections.append(W.section("Вид", "▦", self.custom_view_list, False,
                                  (("＋", "Новая группа видов", self.add_view_group_dialog),)))
        self.left_sections["ptz"] = W.section("PTZ", "✥", self._ptz_panel())
        sections.append(self.left_sections["ptz"])

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        scroll.set_child(sections)
        panel.append(scroll)
        self.resources_panel = scroll

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        W.margins(head, 6)
        head.append(W.label("➤", "muted"))
        title = W.label("Ярлыки", "section-title")
        title.set_hexpand(True)
        head.append(title)
        head.append(W.button("✎", self.edit_shortcuts_dialog, flat=True, tooltip="Настроить ярлыки"))
        self.shortcut_revealer = Gtk.Revealer()
        self.shortcut_revealer.set_reveal_child(True)
        toggle = W.button("˄", None, flat=True, tooltip="Свернуть/развернуть ярлыки")
        toggle.connect("clicked", lambda b: (self.shortcut_revealer.set_reveal_child(
            not self.shortcut_revealer.get_reveal_child()),
            b.set_label("˄" if self.shortcut_revealer.get_reveal_child() else "˅")))
        head.append(toggle)
        panel.append(head)
        self.shortcut_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.shortcut_box.set_margin_bottom(6)
        self.shortcut_revealer.set_child(self.shortcut_box)
        panel.append(self.shortcut_revealer)
        self._render_shortcuts()
        return panel

    def _ptz_panel(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        ptz = Gtk.Grid(column_spacing=3, row_spacing=3)
        ptz.set_halign(Gtk.Align.CENTER)
        self.ptz_buttons = []
        for x, y, text, direction in ((1, 0, "↑", "up"), (0, 1, "←", "left"), (1, 1, "■", "stop"),
                                      (2, 1, "→", "right"), (1, 2, "↓", "down"), (0, 0, "↖", "up_left"),
                                      (2, 0, "↗", "up_right"), (0, 2, "↙", "down_left"),
                                      (2, 2, "↘", "down_right"), (0, 3, "−", "zoom_out"), (2, 3, "+", "zoom_in")):
            item = Gtk.Button(label=text)
            item.set_sensitive(False)
            gesture = Gtk.GestureClick()
            gesture.connect("pressed", lambda *_a, d=direction: self._ptz_press(d))
            gesture.connect("released", lambda *_a, d=direction: self._ptz_release(d))
            item.add_controller(gesture)
            ptz.attach(item, x, y, 1, 1)
            self.ptz_buttons.append(item)
        box.append(ptz)
        speed = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        speed.append(W.label("Скорость", "muted"))
        self.ptz_speed = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 7, 1)
        self.ptz_speed.set_value(4)
        self.ptz_speed.set_hexpand(True)
        speed.append(self.ptz_speed)
        box.append(speed)
        box.append(W.button("Пресеты · маршруты · паттерны…", self.open_ptz_tools))
        W.margins(box, 6)
        return box

    # ------------------------------------------------------------------ правая панель
    def _build_right_panel(self):
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        panel.add_css_class("side-panel")
        panel.add_css_class("right")
        panel.set_size_request(240, -1)
        self.right_panel = panel
        tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        W.margins(tabs, 4)
        self.right_stack = Gtk.Stack()
        self.alarm_tab = Gtk.ToggleButton(label="⚑ Тревога")
        self.event_tab = Gtk.ToggleButton(label="☰ Событие")
        self.event_tab.set_group(self.alarm_tab)
        for widget, page in ((self.alarm_tab, "alarm"), (self.event_tab, "event")):
            widget.add_css_class("filter-button")
            widget.connect("toggled", lambda b, p=page: b.get_active() and self.right_stack.set_visible_child_name(p))
            tabs.append(widget)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        tabs.append(spacer)
        tabs.append(W.button("✓", self.batch_acknowledge, flat=True, tooltip="Подтвердить все тревоги"))
        self.bell_button = Gtk.MenuButton(label="🔔")
        self.bell_button.set_tooltip_text("Уведомления")
        self.bell_popover = Gtk.Popover()
        self.bell_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        W.margins(self.bell_list, 8)
        bell_scroll = Gtk.ScrolledWindow()
        bell_scroll.set_min_content_height(240)
        bell_scroll.set_min_content_width(320)
        bell_scroll.set_child(self.bell_list)
        self.bell_popover.set_child(bell_scroll)
        self.bell_button.set_popover(self.bell_popover)
        tabs.append(self.bell_button)
        panel.append(tabs)

        alarm_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        filters = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        filters.set_margin_start(6)
        filters.set_margin_end(6)
        self.alarm_priority_filter = Gtk.DropDown.new_from_strings(["Любой приоритет", "Высокий", "Средний", "Низкий"])
        self.alarm_status_filter = Gtk.DropDown.new_from_strings(["Все", "Не подтверждённые"])
        for widget in (self.alarm_priority_filter, self.alarm_status_filter):
            widget.connect("notify::selected", lambda *_: self._refresh_alarm_panel())
            widget.set_hexpand(True)
            filters.append(widget)
        alarm_page.append(filters)
        trigger = W.button("⚡ Запустить пользовательское событие", self.trigger_user_event, flat=True)
        trigger.set_margin_start(6)
        alarm_page.append(trigger)
        self.alarm_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(self.alarm_list)
        alarm_page.append(scroll)
        self.right_stack.add_named(alarm_page, "alarm")

        event_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        ev_filters = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        ev_filters.set_margin_start(6)
        self.event_category = "all"
        first = None
        for key, text in (("all", "Все"), ("event", "▣"), ("person", "☺"), ("vehicle", "⛟")):
            widget = Gtk.ToggleButton(label=text)
            widget.add_css_class("filter-button")
            widget.set_tooltip_text({"all": "Все события", "event": "События", "person": "Персоны",
                                     "vehicle": "Транспорт"}[key])
            if first:
                widget.set_group(first)
            else:
                first = widget
                widget.set_active(True)
            widget.connect("toggled", lambda b, k=key: b.get_active() and self._set_event_category(k))
            ev_filters.append(widget)
        event_page.append(ev_filters)
        self.event_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        ev_scroll = Gtk.ScrolledWindow()
        ev_scroll.set_vexpand(True)
        ev_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        ev_scroll.set_child(self.event_list)
        event_page.append(ev_scroll)
        self.right_stack.add_named(event_page, "event")
        self.right_stack.set_vexpand(True)
        panel.append(self.right_stack)
        self.alarm_tab.set_active(True)
        return panel

    # ------------------------------------------------------------------ рабочая область
    def _overview_page(self):
        workspace = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        workspace.add_css_class("workspace")
        view_strip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        view_strip.add_css_class("view-strip")
        self.view_tab_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        view_strip.append(self.view_tab_box)
        view_strip.append(W.button("＋", self._new_view_tab, tooltip="Новый вид (Ctrl+T)", flat=True))
        self.view_strip = view_strip
        workspace.append(view_strip)
        self.door_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        self.door_bar.add_css_class("door-bar")
        self.door_bar_label = W.label("")
        self.door_bar.append(self.door_bar_label)
        self.door_bar.set_visible(False)
        workspace.append(self.door_bar)

        self.camera_grid = self._new_camera_grid()
        camera_scroll = Gtk.ScrolledWindow()
        camera_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        camera_scroll.set_hexpand(True)
        camera_scroll.set_vexpand(True)
        camera_scroll.set_child(self.camera_grid)
        self.camera_scroll = camera_scroll
        self.camera_area = Gtk.Overlay()
        self.camera_area.set_child(camera_scroll)
        self.camera_area.set_hexpand(True)
        self.camera_area.set_vexpand(True)
        workspace.append(self.camera_area)
        self.overview_monitor = workspace
        self.camera_grid_toggle = Gtk.Box()  # совместимость: кнопку заменила ручка левой панели
        self.bottom_handle = W.button("˅", self.toggle_bottom_panel, "panel-handle panel-handle-h",
                                      "Скрыть/показать панель воспроизведения")
        self.bottom_handle.set_hexpand(True)
        workspace.append(self.bottom_handle)
        workspace.append(self._build_bottom_bar())
        self._set_bottom_panel(storage.get_setting("bottom_bar_visible", "1") == "1")

        self.division = "s4"
        self.stream_mode = layouts.STREAM_AUTO
        self.layout_count = 4
        self.grid_columns, self.grid_rows = 2, 2
        self.cell_layout = None
        self.selected_slot = 0
        self.video_slots = []
        self.grid_context = "live"
        self.grid_contexts = {}
        self.playback_planned = {}
        self._render_video_grid()
        return workspace

    @staticmethod
    def _new_camera_grid():
        grid = Gtk.Grid(column_spacing=1, row_spacing=1)
        grid.set_hexpand(True)
        grid.set_column_homogeneous(True)
        grid.set_row_homogeneous(True)
        grid.set_vexpand(True)
        grid.set_valign(Gtk.Align.FILL)
        return grid

    # ------------------------------------------------------------------ две видеосетки
    # «Главный просмотр» и «Удалённое воспроизведение» — разные сетки, как в профессиональных VMS:
    # живые потоки продолжают идти, пока открыта вкладка воспроизведения, и наоборот.
    GRID_ATTRS = ("streams", "video_slots", "camera_grid", "layout_count", "grid_columns", "grid_rows",
                  "division", "cell_layout", "selected_slot", "maximized_slot", "slot_resources",
                  "archive_player_slot")

    def _switch_grid(self, name):
        if self.__dict__.get("grid_context", "live") == name:
            return
        if self.maximized_slot is not None:
            self._restore_maximized_slot()
        self.grid_contexts[self.grid_context] = {a: self.__dict__.get(a) for a in self.GRID_ATTRS}
        saved = self.grid_contexts.pop(name, None)
        self.grid_context = name
        fresh = saved is None
        if fresh:
            division = layouts.DIVISIONS["s4"]
            saved = {"streams": {}, "video_slots": [], "camera_grid": self._new_camera_grid(),
                     "layout_count": division.count, "grid_columns": division.cols, "grid_rows": division.rows,
                     "division": division.key, "cell_layout": list(division.cells), "selected_slot": 0,
                     "maximized_slot": None, "slot_resources": {}, "archive_player_slot": None}
        for attr, value in saved.items():
            setattr(self, attr, value)
        self.camera_scroll.set_child(self.camera_grid)
        if fresh:
            self._render_video_grid()
        self._update_layout_button()
        self._update_door_bar()
        self._update_stream_count()

    def _all_grid_states(self):
        """Потоки всех сеток (текущей и скрытой)."""
        states = list(self.streams.values())
        for saved in self.__dict__.get("grid_contexts", {}).values():
            states += list((saved.get("streams") or {}).values())
        return states

    def _stop_grid(self, name):
        """Остановить все потоки сетки name (в том числе скрытой)."""
        current = self.__dict__.get("grid_context", "live")
        if current != name and name not in self.__dict__.get("grid_contexts", {}):
            return
        self._switch_grid(name)
        self.stop_all_streams()
        if name == "playback":
            self.playback_planned = {}
        self._switch_grid(current)

    def _place_camera(self, slot, camera, credentials):
        """Камера в окно текущей сетки: живое видео или архив с момента под курсором шкалы."""
        if self.__dict__.get("grid_context", "live") != "playback":
            self._start_preview(slot, camera, credentials)
            return
        self.playback_planned[slot] = camera["id"]
        self._select_slot(slot)
        self._play_slot_at(slot, camera, dict(credentials), self.timeline.model.cursor)

    def _build_bottom_bar(self):
        bar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        bar.add_css_class("playback-bar")
        self.playback_bar = bar
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.live_mode_button = Gtk.ToggleButton(label="● Живой просмотр")
        self.playback_mode_button = Gtk.ToggleButton(label="● Воспроизведение")
        self.playback_mode_button.set_group(self.live_mode_button)
        self.live_mode_button.set_active(True)
        for widget, mode in ((self.live_mode_button, "live"), (self.playback_mode_button, "playback")):
            widget.add_css_class("mode-button")
            widget.connect("toggled", lambda b, m=mode: b.get_active() and self.set_bar_mode(m))
            top.append(widget)
        self.sync_playback = Gtk.CheckButton(label="Синхронное воспроизведение")
        self.sync_playback.set_tooltip_text("Воспроизводить все камеры вида с одного момента времени")
        self.sync_playback.set_visible(False)
        top.append(self.sync_playback)
        left_spacer = Gtk.Box()
        left_spacer.set_hexpand(True)
        top.append(left_spacer)
        self.bar_collapse_button = W.button("⌄", self.toggle_bar_collapsed, flat=True, tooltip="Свернуть шкалу")
        top.append(self.bar_collapse_button)
        right_spacer = Gtk.Box()
        right_spacer.set_hexpand(True)
        top.append(right_spacer)
        self.timeline_filters = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        first = None
        for key, text in (("all", "Все"), ("event", "■ Событие"), ("person", "☺ Персона"), ("vehicle", "⛟ ТС")):
            widget = Gtk.ToggleButton(label=text)
            widget.add_css_class("filter-button")
            if first:
                widget.set_group(first)
            else:
                first = widget
                widget.set_active(True)
            widget.connect("toggled", lambda b, k=key: b.get_active() and self._set_timeline_filter(k))
            self.timeline_filters.append(widget)
        top.append(self.timeline_filters)
        bar.append(top)

        self.timeline_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.timeline = W.Timeline(self.timeline_seek, self._load_timeline_segments,
                                   on_marker=self.open_timeline_marker)
        line.append(self.timeline)
        zoom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        zoom.set_valign(Gtk.Align.CENTER)
        zoom.append(W.button("−", lambda: self.zoom_timeline(-1), flat=True, tooltip="Уменьшить масштаб"))
        self.zoom_label = W.label("24ч", xalign=0.5)
        self.zoom_label.set_size_request(42, -1)
        zoom.append(self.zoom_label)
        zoom.append(W.button("+", lambda: self.zoom_timeline(+1), flat=True, tooltip="Увеличить масштаб"))
        line.append(zoom)
        self.timeline_line = line
        self.timeline_area.append(line)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        playback_controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.playback_controls = playback_controls
        self.bar_stop_button = W.button("■", self.stop_playback_mode, flat=True, tooltip="Остановить воспроизведение")
        playback_controls.append(self.bar_stop_button)
        self.bar_play_button = W.button("Ⅱ", self.bar_play_pause, "round-button", "Пауза / продолжить")
        playback_controls.append(self.bar_play_button)
        playback_controls.append(W.button("↺30", lambda: self.bar_jump(-30), flat=True, tooltip="Назад на 30 секунд"))
        playback_controls.append(W.button("30↻", lambda: self.bar_jump(30), flat=True, tooltip="Вперёд на 30 секунд"))
        playback_controls.append(W.button("|▷", self.bar_step, flat=True, tooltip="Следующий кадр (на паузе)"))
        playback_controls.append(W.button("«", lambda: self.bar_speed(-1), flat=True, tooltip="Медленнее"))
        self.bar_speed_label = W.label("1x", xalign=0.5)
        self.bar_speed_label.set_size_request(36, -1)
        playback_controls.append(self.bar_speed_label)
        playback_controls.append(W.button("»", lambda: self.bar_speed(+1), flat=True, tooltip="Быстрее"))
        playback_controls.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        controls.append(playback_controls)
        controls.append(self._live_toolbar())
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        controls.append(spacer)
        self.bar_date_button = Gtk.MenuButton(label=tl.format_position(datetime.now()) + " ⌄")
        self.bar_date_button.set_tooltip_text("Перейти к дате и времени")
        self.bar_date_button.set_popover(self._date_popover())
        controls.append(self.bar_date_button)
        self.top_bar_row = top
        self.timeline_area.append(controls)
        bar.append(self.timeline_area)
        self._update_bar_controls()
        return bar

    def _live_toolbar(self):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.live_toolbar = box
        capture = W.button("📷", self.capture_selected, flat=True, tooltip="Снимок выбранного окна")
        box.append(capture)
        self.record_button = W.button("●", self.toggle_recording, flat=True, tooltip="Начать/остановить запись")
        self.compact_record_button = True
        box.append(self.record_button)
        self.audio_button = self._audio_control_menu()
        self.compact_audio_button = True
        self.audio_button.set_label("🔇")
        box.append(self.audio_button)
        instant = Gtk.MenuButton(label="⏪")
        self.instant_button = instant
        instant.set_tooltip_text("Мгновенный повтор")
        popover = Gtk.Popover()
        items = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for seconds in (30, 60, 180, 300, 600):
            text = "Последние 30 сек" if seconds < 60 else f"Последние {seconds // 60} мин"
            items.append(W.button(text, lambda s=seconds: (popover.popdown(), self.instant_playback(s)), flat=True))
        popover.set_child(items)
        instant.set_popover(popover)
        box.append(instant)
        box.append(self._layout_menu())
        box.append(self._stream_menu())
        self.auto_switch_button = W.button("⟳", self.toggle_auto_switch, flat=True, tooltip="Автопереключение камер")
        box.append(self.auto_switch_button)
        self.auto_interval_choice = Gtk.DropDown.new_from_strings(["5 с", "10 с", "20 с", "30 с", "60 с"])
        self.auto_interval_choice.set_selected(1)
        self.auto_interval_choice.set_tooltip_text("Интервал автопереключения")
        self.auto_interval_choice.connect("notify::selected", self._set_auto_switch_interval)
        box.append(self.auto_interval_choice)
        box.append(W.button("▶▶", self.start_all_channels, flat=True, tooltip="Открыть все камеры"))
        self.stop_button = W.button("■■", self.stop_all_streams, flat=True, tooltip="Остановить весь живой просмотр")
        box.append(self.stop_button)
        box.append(W.button("⛶", self.toggle_fullscreen, flat=True, tooltip="Полный экран (F11)"))
        self.stream_count_label = W.label("0 потоков", "muted")
        self.stream_count_label.set_margin_start(4)
        box.append(self.stream_count_label)
        return box

    def _layout_menu(self):
        menu = Gtk.MenuButton(label="▦ 4 окна")
        menu.set_tooltip_text("Количество окон в виде (деление экрана)")
        self.layout_button = menu
        popover = Gtk.Popover()
        actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        W.margins(actions, 6)
        for title, pool in (("Стандартное", layouts.STANDARD_DIVISIONS), ("Широкое", layouts.WIDE_DIVISIONS)):
            actions.append(W.label(title, "muted"))
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_max_children_per_line(5)
            flow.set_min_children_per_line(3)
            for division in pool:
                action = Gtk.Button(label=str(division.count))
                action.connect("clicked", lambda _b, k=division.key: (popover.popdown(), self._set_division(k)))
                flow.append(action)
            actions.append(flow)
        actions.append(W.button("Настроить сетку…", lambda: (popover.popdown(), self.customize_layout())))
        popover.set_child(actions)
        menu.set_popover(popover)
        return menu

    def _update_layout_button(self):
        if "layout_button" in self.__dict__:
            count = self.layout_count
            word = "окно" if count % 10 == 1 and count % 100 != 11 else (
                "окна" if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14) else "окон")
            self.layout_button.set_label(f"▦ {count} {word}")

    def _stream_menu(self):
        menu = Gtk.MenuButton(label="⇅")
        menu.set_tooltip_text("Тип потока")
        popover = Gtk.Popover()
        actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for title, mode in (("Основной", layouts.STREAM_MAIN), ("Дополнительный", layouts.STREAM_SUB),
                            ("Третий", layouts.STREAM_THIRD), ("Автоматически", layouts.STREAM_AUTO)):
            actions.append(W.button(title, lambda m=mode: (popover.popdown(), self._set_stream_mode(m)), flat=True))
        popover.set_child(actions)
        menu.set_popover(popover)
        return menu

    def _date_popover(self):
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        W.margins(box, 8)
        self.bar_calendar = Gtk.Calendar()
        box.append(self.bar_calendar)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row.append(W.label("Время", "muted"))
        self.bar_time_entry = Gtk.Entry(text="00:00:00")
        self.bar_time_entry.set_width_chars(9)
        row.append(self.bar_time_entry)
        box.append(row)
        box.append(W.button("Перейти", lambda: (popover.popdown(), self._goto_picked_date()), "red-button"))
        popover.set_child(box)
        return popover

    # ================================================================== адаптивность
    def _adaptive_tick(self):
        if getattr(self, "_closing", False):
            return False
        width = self.get_width()
        if not isinstance(width, int) or width == self._last_width:
            return True
        self._last_width = width
        self._apply_adaptive(width)
        return True

    def _apply_adaptive(self, width):
        decision = views.adaptive_layout(width, self.user_left_panel, self.user_right_panel)
        # Скрытый Gtk.Revealer в GTK 4 продолжает занимать ширину панели —
        # поэтому свёрнутую панель убираем из раскладки целиком.
        # Панели ресурсов и тревог — только у видеосетки; разделы открываются на всю ширину.
        grid = "module_tabs" not in self.__dict__ or self._workspace_shown()
        for revealer, show in ((self.left_revealer, decision.left), (self.right_revealer, decision.right)):
            revealer.set_reveal_child(show and grid)
            revealer.set_visible(show and grid)
        self.left_handle.set_visible(grid)
        self.right_handle.set_visible(grid)
        self.left_panel.set_size_request(decision.left_width, -1)
        self.right_panel.set_size_request(decision.right_width, -1)
        self.left_handle.set_label("‹" if decision.left else "›")
        self.right_handle.set_label("›" if decision.right else "‹")
        self.timeline_filters.set_visible(not decision.compact_bar)
        self.auto_interval_choice.set_visible(not decision.compact_bar and self.bar_mode != "playback")
        self.stream_count_label.set_visible(not decision.compact_bar)
        for key, widget in self.header_buttons.items():
            full = {"system": "⚙ Система", "search": "⌕ Поиск"}[key]
            widget.set_label(full.split(" ", 1)[0] if decision.compact_top else full)
        return decision

    def toggle_bottom_panel(self):
        visible = not self.playback_bar.get_visible()
        self._set_bottom_panel(visible)
        storage.set_setting("bottom_bar_visible", "1" if visible else "0")

    def _set_bottom_panel(self, visible):
        self.playback_bar.set_visible(visible)
        self.bottom_handle.set_label("˅" if visible else "˄")

    def _toggle_left_panel(self):
        self.user_left_panel = not self.left_revealer.get_reveal_child()
        self._apply_adaptive(max(self._last_width, 900) if self.user_left_panel else self._last_width)

    def _toggle_right_panel(self):
        self.user_right_panel = not self.right_revealer.get_reveal_child()
        self._apply_adaptive(max(self._last_width, 1240) if self.user_right_panel else self._last_width)

    def _on_key_pressed(self, _controller, keyval, _keycode, state):
        self._note_activity()
        if keyval == Gdk.KEY_Escape and self.is_fullscreen():
            self.unfullscreen()
            return True
        if keyval == Gdk.KEY_F11:
            self.toggle_fullscreen()
            return True
        if "module_tabs" not in self.__dict__:  # дополнительные окна просмотра
            return False
        if keyval == Gdk.KEY_F11:
            self.toggle_fullscreen()
            return True
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if ctrl and keyval in (Gdk.KEY_t, Gdk.KEY_T) and self.grid_context == "live":
            self._new_view_tab()
            return True
        if ctrl and keyval in (Gdk.KEY_s, Gdk.KEY_S):
            self.save_view_tab()
            return True
        if ctrl and keyval in (Gdk.KEY_l, Gdk.KEY_L):
            self.lock_client()
            return True
        if keyval == Gdk.KEY_space and self.bar_mode == "playback":
            self.bar_play_pause()
            return True
        return False

    # ================================================================== модули
    def _show_module(self, key):
        """Открыть раздел вкладкой (или окно «Система» для разделов конфигурации)."""
        key = MODULE_ALIASES.get(key, key)
        if key != shell.HOME and not dash.module_allowed(self.session, key):
            self.notify("Нет прав на этот раздел", error=True)
            return
        if key in SYSTEM_MODULES:
            section, _, sub = SYSTEM_MODULES[key].partition(":")
            self.open_system(section, sub or None)
            return
        if not shell.is_tab(key):
            key = "main_view"
        self.module_tabs.open(key)
        self._render_module_tabs()
        self._activate_module_page(key)

    def _activate_module_page(self, key):
        page = shell.page_name(key)
        if page == shell.HOME:
            self._render_home()
            self.page_stack.set_visible_child_name(shell.HOME)
        elif page in shell.WORKSPACE_PAGES:
            self.page_stack.set_visible_child_name("workspace")
            self._apply_workspace_mode(page)
        else:
            self.stack.set_visible_child_name(page)
            self.page_stack.set_visible_child_name("modules")
            self._refresh_module_page(page)
        self._apply_side_panels()

    def _refresh_module_page(self, page):
        if page == "archive":
            self._refresh_archive_choices()
        elif page == "emap":
            self._refresh_maps()
        elif page == "access":
            self.refresh_access_center()
        elif page == "dashboard":
            self._render_report()
        elif page == "alarms":
            self._render_event_center()
        elif page == "local_files":
            self._render_local_files()
        elif page == "board":
            self._render_board()
        elif page == "parking":
            self._render_parking()
        elif page == "wall":
            self._render_wall()
        elif page == "patrol":
            self._render_patrol()
        elif page == "evidence":
            self._render_evidence()

    def _workspace_shown(self):
        return shell.page_name(self.module_tabs.active) in shell.WORKSPACE_PAGES

    def _module_page_shown(self, page):
        """Открыта ли сейчас вкладка со страницей модуля page (имя страницы Gtk.Stack)."""
        return shell.page_name(self.module_tabs.active) == page

    def _apply_workspace_mode(self, mode):
        """«Главный просмотр» — только живое видео без шкалы; «Удалённое воспроизведение» — со шкалой."""
        playback = mode == "playback"
        self.view_strip.set_visible(not playback)
        self.top_bar_row.set_visible(playback)
        self.timeline_line.set_visible(playback)
        self.playback_controls.set_visible(playback)
        self.bar_date_button.set_visible(playback)
        # Режим задаёт вкладка; кнопки живого просмотра в воспроизведении не нужны.
        self.live_mode_button.set_visible(False)
        self.playback_mode_button.set_visible(False)
        for widget in (self.instant_button, self.auto_switch_button, self.auto_interval_choice):
            widget.set_visible(not playback)
        if not playback:
            self.timeline_area.set_visible(True)
        else:
            self.timeline_area.set_visible(not self.bar_collapsed)
        if playback and not self.session.can("playback"):
            self.notify("Нет прав на воспроизведение", error=True)
            self.close_module_tab("playback")
            return
        self._switch_grid("playback" if playback else "live")
        self._syncing_tab = True
        try:
            self.set_bar_mode(mode)
        finally:
            self._syncing_tab = False

    def _sync_tab_with_mode(self):
        """Воспроизведение запущено из поиска, карты, шкалы — показать вкладку воспроизведения."""
        if getattr(self, "_syncing_tab", False) or "module_tabs" not in self.__dict__:
            return
        wanted = "playback" if self.bar_mode == "playback" else "main_view"
        if self.module_tabs.active != wanted:
            self._show_module(wanted)

    def _apply_side_panels(self):
        if "left_revealer" in self.__dict__:
            self._apply_adaptive(self._last_width or self.get_width() or 1600)

    def _render_module_tabs(self):
        W.clear(self.module_tab_box)
        home = W.button("⌂", lambda: self._show_module(shell.HOME), flat=True, tooltip="Главная: выбор раздела")
        home.add_css_class("module-tab")
        if self.module_tabs.active == shell.HOME:
            home.add_css_class("active")
        self.module_tab_box.append(home)
        for key in self.module_tabs.tabs:
            item = shell.module(key)
            tab = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            tab.add_css_class("view-tab")
            tab.add_css_class("module-tab")
            if key == self.module_tabs.active:
                tab.add_css_class("active")
            tab.append(W.button(f"{item.icon} {item.title}", lambda k=key: self._show_module(k), flat=True))
            tab.append(W.button("✕", lambda k=key: self.close_module_tab(k), "tab-close", "Закрыть раздел",
                                flat=True))
            self.module_tab_box.append(tab)

    def close_module_tab(self, key):
        if key not in self.module_tabs.tabs:
            return
        active = self.module_tabs.close(key)
        # Закрыли вкладку — закрываются и её окна с видео.
        if key == "main_view":
            self._stop_grid("live")
        elif key == "playback":
            self._stop_grid("playback")
        self._render_module_tabs()
        self._activate_module_page(active)

    def _render_home(self):
        W.clear(self.home_box)
        W.margins(self.home_box, 24)
        self.home_box.append(W.label("Sentinel PRO — центр управления безопасностью", "home-title"))
        self.home_box.append(W.label("Выберите раздел — он откроется отдельной вкладкой.", "muted"))
        for section, items in shell.sections():
            allowed = [m for m in items if dash.module_allowed(self.session, m.key)]
            if not allowed:
                continue
            self.home_box.append(self._home_section_header(section))
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_homogeneous(False)
            flow.set_max_children_per_line(8)
            flow.set_min_children_per_line(1)
            flow.set_column_spacing(10)
            flow.set_row_spacing(10)
            for item in allowed:
                tile = Gtk.Button()
                tile.add_css_class("home-tile")
                tile.set_halign(Gtk.Align.START)
                tile.set_overflow(Gtk.Overflow.HIDDEN)     # картинка скругляется вместе с плиткой
                body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
                art = Gtk.Box()
                art.add_css_class("home-art")
                art.set_overflow(Gtk.Overflow.HIDDEN)
                art.append(self._module_picture(item))
                body.append(art)
                caption = W.label(item.title, "home-tile-title", xalign=0.5, wrap=True)
                caption.set_max_width_chars(22)
                caption.set_width_chars(22)
                caption.set_vexpand(True)
                caption.set_valign(Gtk.Align.CENTER)
                body.append(caption)
                tile.set_child(body)
                tile.set_tooltip_text(item.title if item.page else item.title + " (окно «Система»)")
                tile.connect("clicked", lambda _b, k=item.key: self._show_module(k))
                flow.append(tile)
            self.home_box.append(flow)
        tools = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        if self.session.can("live"):
            tools.append(W.button("Окно просмотра на другом экране…", self.open_view_window, flat=True))
        tools.append(W.button("Раздел при запуске…", self.open_local_settings, flat=True))
        self.home_box.append(tools)

    @staticmethod
    def _home_section_header(section):
        """Заголовок группы на Главной: крупное название на цветной разделительной линии."""
        index = list(module_art.ACCENTS).index(section) if section in module_art.ACCENTS else 0
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        row.add_css_class("home-section")
        row.add_css_class(f"home-section-{index}")
        row.set_margin_top(6)
        lead = Gtk.Box()
        lead.add_css_class("home-section-lead")
        lead.set_valign(Gtk.Align.CENTER)
        row.append(lead)
        title = W.label(section, "home-section-title")
        row.append(title)
        line = Gtk.Box()
        line.add_css_class("home-section-line")
        line.set_hexpand(True)
        line.set_valign(Gtk.Align.CENTER)
        row.append(line)
        return row

    def _module_picture(self, item):
        """Иллюстрация раздела для плитки (SVG → текстура); при ошибке — крупный значок."""
        cache = self.__dict__.setdefault("_module_textures", {})
        texture = cache.get(item.key)
        if texture is None:
            markup = module_art.svg(item.key, item.section)
            try:
                texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(markup.encode())) if markup else None
            except (GLib.Error, TypeError, AttributeError):
                texture = None
            cache[item.key] = texture or False
        if not texture:
            return W.label(item.icon, "home-tile-icon", xalign=0.5)
        picture = Gtk.Picture.new_for_paintable(_HalfSizePaintable(texture))
        picture.set_can_shrink(True)
        picture.set_size_request(240, 160)
        return picture

    def _activate_tab(self, key):  # совместимость со старым API вкладок модулей
        self._show_module(key)

    def open_server_dialog(self):
        if not self.session.can("devices"):
            self.notify("Нет прав на управление устройствами", error=True)
            return
        import sentinel_cloud_ui
        sentinel_cloud_ui.open_server_dialog(self)

    def open_hikconnect(self):
        self.open_system("devices", "hikconnect")

    def open_system(self, section=None, sub=None):
        from sentinel_system import SystemWindow
        if self.system_window is None:
            self.system_window = SystemWindow(self)
        if sub and sub.startswith("recording:"):
            device = next((d for d in self.devices if d["id"] == int(sub.split(":", 1)[1])), None)
            self.system_window.open("devices")
            if device:
                self.system_window.show_recording_config(device)
            return
        self.system_window.open(section, sub)

    def _set_insecure_basic(self, value):
        from sentinel_protocols import set_allow_insecure_basic
        self.allow_insecure_basic = bool(value)
        set_allow_insecure_basic(self.allow_insecure_basic)
        storage.set_setting("allow_insecure_basic", "1" if value else "0")

    def capabilities(self):
        return storage.get_json_setting("capability", {"video": True, "access": True, "alarm": True})

    def apply_capabilities(self):
        self._render_shortcuts()
        self.right_panel.set_visible(self.capabilities().get("alarm", True))
        self._fill_resource_list()
