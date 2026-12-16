"""Архив: страница поиска, временная шкала, воспроизведение и экспорт клипов."""
from __future__ import annotations

import shutil
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from gi.repository import GLib, Gst, Gtk

import sentinel_alarms as alarms
import sentinel_archive as archive
import sentinel_protocols as protocols
import sentinel_vendors as vendors
from sentinel_common import EXPORT_NO_DATA_SECONDS, make_label
from sentinel_protocols import FfmpegJob
from sentinel_storage import load_devices


class ArchiveMixin:
    def _archive_page(self):
        page = self._page("ВОСПРОИЗВЕДЕНИЕ", "Архив", "Удалённый поиск и воспроизведение записей")
        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        body.set_vexpand(True)
        body.set_hexpand(True)
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sidebar.set_size_request(300, -1)
        sidebar.add_css_class("section-card")
        sidebar.append(make_label("Найти запись", "section-heading"))
        form = Gtk.Grid(column_spacing=8, row_spacing=8)
        form.set_margin_start(12)
        form.set_margin_end(12)
        form.set_margin_bottom(8)
        form.set_margin_top(4)
        self.archive_device = Gtk.DropDown.new_from_strings([])
        self.archive_choice_devices = []
        now = datetime.now().replace(second=0, microsecond=0)
        self.archive_start = Gtk.Entry(text=(now - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M"))
        self.archive_end = Gtk.Entry(text=now.strftime("%Y-%m-%d %H:%M"))
        self.archive_scope = Gtk.DropDown.new_from_strings(
            ["Только этот канал", "Все каналы регистратора", "Все камеры области"])
        self.archive_record_type = Gtk.DropDown.new_from_strings(list(archive.RECORD_TYPES.values()))
        self._field(form, "Канал", self.archive_device, 0)
        self._field(form, "Где искать", self.archive_scope, 1)
        self._field(form, "Тип записи", self.archive_record_type, 2)
        self._field(form, "Начало (локальное время)", self.archive_start, 3)
        self._field(form, "Конец (локальное время)", self.archive_end, 4)
        sidebar.append(form)
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        actions.set_halign(Gtk.Align.END)
        actions.set_margin_start(8)
        actions.set_margin_end(8)
        actions.set_margin_bottom(8)
        actions.append(self._button("⌕ Найти", self.search_archive))
        actions.append(self._button("▶ Интервал", self.play_archive, primary=True))
        sidebar.append(actions)
        hint = make_label("Для поиска используются сохранённые учётные данные устройства.", "muted")
        hint.set_wrap(True)
        hint.set_margin_start(12)
        hint.set_margin_end(12)
        sidebar.append(hint)
        results_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        results_panel.append(make_label("Найденные записи", "section-heading"))
        self.archive_results = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.archive_results.set_margin_start(8)
        self.archive_results.set_margin_end(8)
        self.archive_results.set_margin_bottom(8)
        self.archive_results.append(make_label("Задайте интервал и нажмите «Найти».", "muted"))
        results_scroll = Gtk.ScrolledWindow()
        results_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        results_scroll.set_vexpand(True)
        results_scroll.set_child(self.archive_results)
        results_panel.append(results_scroll)
        results_panel.set_vexpand(True)
        sidebar.append(results_panel)
        body.append(sidebar)

        player = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        player.add_css_class("section-card")
        player.set_hexpand(True)
        player.set_vexpand(True)
        self.archive_video_host = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.archive_video_host.set_hexpand(True)
        self.archive_video_host.set_vexpand(True)
        self.archive_video_overlay = Gtk.Overlay()
        self.archive_video_overlay.set_hexpand(True)
        self.archive_video_overlay.set_vexpand(True)
        self.archive_video_overlay.set_child(make_label(
            "Видео воспроизводится в выбранном окне видеосетки (нижняя полоса «Воспроизведение»).", "muted"))
        self.archive_video_host.append(self.archive_video_overlay)
        player.append(self.archive_video_host)
        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        controls.set_margin_start(8)
        controls.set_margin_end(8)
        controls.set_margin_bottom(8)
        self.archive_play_button = Gtk.Button(label="▶")
        self.archive_play_button.set_tooltip_text("Воспроизвести или приостановить")
        self.archive_play_button.connect("clicked", lambda *_: self._toggle_archive_playback())
        controls.append(self.archive_play_button)
        stop = Gtk.Button(label="■")
        stop.set_tooltip_text("Остановить воспроизведение")
        stop.connect("clicked", lambda *_: self._stop_archive_playback())
        controls.append(stop)
        self.archive_time_label = make_label("Выберите запись на временной шкале", "muted")
        self.archive_time_label.set_hexpand(True)
        controls.append(self.archive_time_label)
        self.archive_speed_choice = Gtk.DropDown.new_from_strings(["0.5×", "1×", "2×", "4×"])
        self.archive_speed_choice.set_selected(1)
        self.archive_speed_choice.set_tooltip_text("Скорость воспроизведения")
        self.archive_speed_choice.connect("notify::selected", self._set_archive_speed)
        controls.append(self.archive_speed_choice)
        playback_controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        playback_controls.add_css_class("archive-controls")
        playback_controls.set_margin_start(8)
        playback_controls.set_margin_end(8)
        playback_controls.set_margin_bottom(8)
        playback_controls.append(controls)
        self.archive_timeline = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1000, 1)
        self.archive_timeline.set_draw_value(False)
        self.archive_timeline.set_hexpand(True)
        self.archive_timeline.set_margin_start(4)
        self.archive_timeline.set_margin_end(4)
        self.archive_timeline.connect("value-changed", self._seek_archive_timeline)
        playback_controls.append(self.archive_timeline)
        timeline_labels = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        timeline_labels.set_margin_start(4)
        timeline_labels.set_margin_end(4)
        self.archive_range_start_label = make_label("", "muted")
        self.archive_range_middle_label = make_label("", "muted")
        self.archive_range_end_label = make_label("", "muted")
        self.archive_range_middle_label.set_xalign(0.5)
        self.archive_range_end_label.set_xalign(1)
        for label in (self.archive_range_start_label, self.archive_range_middle_label,
                      self.archive_range_end_label):
            label.set_hexpand(True)
            timeline_labels.append(label)
        playback_controls.append(timeline_labels)
        playback_controls.set_halign(Gtk.Align.FILL)
        playback_controls.set_valign(Gtk.Align.END)
        playback_controls.set_can_target(True)
        self.archive_video_overlay.add_overlay(playback_controls)
        body.append(player)
        page.append(body)
        self.archive_matches = []
        self.archive_current_match = None
        self.archive_playback_source = 0
        self.archive_seek_source = 0
        self.archive_query_token = None
        self.archive_timeline_updating = False
        self._update_archive_timeline_marks()
        return page

    def _refresh_archive_choices(self):
        selected = self.archive_device.get_selected()
        selected_id = (
            self.archive_choice_devices[selected]["id"]
            if selected < len(self.archive_choice_devices) else None
        )
        self.devices = load_devices()
        strings = [f"{d['name']} · {d['host']} CH {d['channel']}" for d in self.devices]
        self.archive_device.set_model(Gtk.StringList.new(strings))
        self.archive_choice_devices = list(self.devices)
        next_selected = next((index for index, device in enumerate(self.devices)
                              if device["id"] == selected_id), 0)
        if self.devices:
            self.archive_device.set_selected(next_selected)
        self.alarm_device.set_model(Gtk.StringList.new(strings))
        if hasattr(self, "access_device"):
            self.access_device.set_model(Gtk.StringList.new(strings))

    def _open_archive_for_device(self, device):
        if not device:
            self.notify("В этом окне нет активной камеры")
            return
        self._refresh_archive_choices()
        index = next((i for i, item in enumerate(self.devices) if item["id"] == device["id"]), None)
        if index is None:
            self.notify("Устройство больше не находится в каталоге")
            return
        self.archive_device.set_selected(index)
        self._show_module("archive")

    def start_live(self, device, credentials):
        self.session_credentials[device["id"]] = dict(credentials)
        free = next((i for i in range(self.layout_count) if i not in self.streams), self.selected_slot)
        self._start_preview(free, device, credentials)

    def play_archive(self):
        selected = self.archive_device.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION or selected >= len(self.archive_choice_devices):
            if not self.archive_choice_devices:
                self.notify("Сначала добавьте устройство")
                return
            self.notify("Выберите устройство")
            return
        device = self.archive_choice_devices[selected]
        try:
            start, end = self._archive_form_interval()
        except ValueError as exc:
            self.notify(str(exc))
            return
        self._credentials_dialog("Архив · " + device["name"], device, self._launch_archive, (start, end))

    def search_archive(self):
        selected = self.archive_device.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION or selected >= len(self.archive_choice_devices):
            if not self.archive_choice_devices:
                self.notify("Сначала добавьте устройство")
                return
            self.notify("Выберите устройство")
            return
        device = self.archive_choice_devices[selected]
        try:
            start, end = self._archive_form_interval()
        except ValueError as exc:
            self.notify(str(exc))
            return
        self._credentials_dialog("Поиск архива · " + device["name"], device, self._search_archive, (start, end))

    def _archive_form_interval(self):
        try:
            start = datetime.fromisoformat(self.archive_start.get_text().strip())
            end = datetime.fromisoformat(self.archive_end.get_text().strip())
        except ValueError as exc:
            raise ValueError("Введите дату и время в формате ГГГГ-ММ-ДД ЧЧ:ММ") from exc
        start = start.astimezone()
        end = end.astimezone()
        if end <= start:
            raise ValueError("Конец интервала должен быть позже начала")
        return (start.strftime("%Y-%m-%d %H:%M:%S"),
                end.strftime("%Y-%m-%d %H:%M:%S"))

    def _search_archive(self, device, credentials):
        start_text = credentials.pop("start")
        end_text = credentials.pop("end")
        scope = ("channel", "device", "area")[min(2, self.archive_scope.get_selected())]
        record_type = list(archive.RECORD_TYPES)[min(len(archive.RECORD_TYPES) - 1,
                                                     self.archive_record_type.get_selected())]
        targets = []
        for camera in archive.scope_devices(self.devices, device, scope) or [device]:
            same_device = camera["host"] == device["host"] and camera.get("sdk_port") == device.get("sdk_port")
            targets.append((camera, dict(credentials) if same_device else self._get_device_credentials(camera)))
        token = uuid.uuid4().hex
        self.archive_query_token = token
        self.archive_matches = []
        self._update_archive_timeline_marks()
        self._clear_box(self.archive_results)
        self.archive_results.append(make_label(f"Идёт поиск… камер: {len(targets)}", "muted"))
        threading.Thread(target=self._archive_search_worker,
            args=(targets, start_text, end_text, record_type, token), daemon=True).start()

    def _archive_search_worker(self, targets, start_text, end_text, record_type, token):
        try:
            start = datetime.fromisoformat(start_text).astimezone()
            end = datetime.fromisoformat(end_text).astimezone()
            if end <= start:
                raise ValueError("Конец интервала должен быть позже начала")
            results, problems = [], []
            for device, credentials in targets:
                if token != self.archive_query_token:
                    return
                if not vendors.supports(device, "search"):
                    problems.append(f"{device['name']}: " + vendors.unsupported_text(device, "поиск записей"))
                    continue
                if not credentials or not credentials.get("username"):
                    problems.append(f"{device['name']}: нет сохранённого пароля")
                    continue
                try:
                    found = self.isapi_search_recordings(device, credentials, start, end, record_type=record_type)
                except Exception as exc:
                    problems.append(f"{device['name']}: {exc}")
                    continue
                results.append((device, [{"start": s.isoformat(timespec="seconds"), "end": e.isoformat(timespec="seconds"),
                                          "uri": uri, "kind": kind, "device": device, "credentials": credentials}
                                         for s, e, uri, kind in found if uri]))
            if problems and not any(items for _d, items in results):
                raise ValueError("; ".join(problems[:3]))
            GLib.idle_add(self._show_archive_results, token, results, problems)
        except Exception as exc:
            GLib.idle_add(self._archive_search_error, token, str(exc))

    def _show_archive_results(self, token, results, problems=()):
        if token != self.archive_query_token:
            return GLib.SOURCE_REMOVE
        groups = archive.group_by_camera(results)
        self.archive_matches = [m for _device, items in groups for m in items]
        self.archive_groups = groups
        self._clear_box(self.archive_results)
        if problems:
            warning = make_label("Не все камеры проверены: " + "; ".join(problems[:3]), "muted")
            warning.set_wrap(True)
            self.archive_results.append(warning)
        if not groups:
            self.archive_results.append(make_label("Записей на выбранном интервале не найдено.", "muted"))
            self._update_archive_timeline_marks()
            return GLib.SOURCE_REMOVE
        for device, matches in groups:
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            expander = Gtk.Expander(label=f"{device['name']}  ·  {len(matches)}")
            expander.set_expanded(len(groups) <= 3)
            expander.set_child(inner)
            head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            expander.set_hexpand(True)
            head.append(expander)
            export_all = Gtk.Button(label="⇩ Все")
            export_all.set_tooltip_text("Экспортировать все записи камеры одним пакетом")
            export_all.set_valign(Gtk.Align.START)
            export_all.connect("clicked", lambda _b, d=device, m=matches: self.export_evidence(d, m))
            head.append(export_all)
            self.archive_results.append(head)
            for match in matches:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                row.set_margin_top(3)
                row.set_margin_bottom(3)
                row.set_margin_start(12)
                dot = make_label("●", f"rec-{match['kind']}")
                dot.set_tooltip_text(archive.RECORD_TYPES.get(match["kind"], ""))
                row.append(dot)
                label = make_label(
                    f"{self._archive_datetime(match['start']).strftime('%m-%d %H:%M:%S')}  –  "
                    f"{self._archive_datetime(match['end']).strftime('%H:%M:%S')}", "muted")
                label.set_hexpand(True)
                row.append(label)
                play = Gtk.Button(label="▶")
                play.set_tooltip_text("Просмотр")
                play.connect("clicked", lambda _button, m=match: self._play_search_match(m))
                row.append(play)
                export = Gtk.Button(label="⇩")
                export.set_tooltip_text("Экспорт: видео MP4, плеер, контрольные суммы")
                export.connect("clicked", lambda _button, m=match: self._export_search_match(m))
                row.append(export)
                inner.append(row)
        self._update_archive_timeline_marks()
        return GLib.SOURCE_REMOVE

    def _archive_search_error(self, token, message):
        if token != self.archive_query_token:
            return GLib.SOURCE_REMOVE
        self._clear_box(self.archive_results)
        self.archive_results.append(make_label("Поиск завершился с ошибкой.", "muted"))
        self.notify(f"Ошибка поиска архива: {message}")
        return GLib.SOURCE_REMOVE

    def _play_search_match(self, match):
        try:
            self._start_archive_playback(match)
        except Exception as exc:
            self.notify(str(exc))

    def _update_archive_timeline_marks(self):
        scale = self.archive_timeline
        scale.clear_marks()
        try:
            range_start, range_end = self._archive_form_interval()
            range_start = datetime.fromisoformat(range_start).astimezone()
            range_end = datetime.fromisoformat(range_end).astimezone()
            span = (range_end - range_start).total_seconds()
        except (ValueError, AttributeError):
            return
        if span <= 0:
            return
        self.archive_range_start_label.set_text(range_start.strftime("%m-%d %H:%M"))
        self.archive_range_middle_label.set_text(
            (range_start + (range_end - range_start) / 2).strftime("%m-%d %H:%M"))
        self.archive_range_end_label.set_text(range_end.strftime("%m-%d %H:%M"))
        for match in self.archive_matches:
            try:
                clip_start = self._archive_datetime(match["start"])
                clip_end = self._archive_datetime(match["end"])
            except (KeyError, ValueError):
                continue
            if clip_end <= range_start or clip_start >= range_end:
                continue
            begin = max(range_start, clip_start)
            finish = min(range_end, clip_end)
            start_fraction = (begin - range_start).total_seconds() / span
            end_fraction = (finish - range_start).total_seconds() / span
            scale.add_mark(start_fraction * 1000, Gtk.PositionType.BOTTOM, "")
            scale.add_mark(end_fraction * 1000, Gtk.PositionType.BOTTOM, "")
        self._set_archive_timeline_position(range_start, span)

    def _set_archive_timeline_position(self, range_start=None, span=None):
        if self.archive_seek_source:
            return
        state = self.streams.get(getattr(self, "archive_player_slot", -1))
        if not state or not state.get("playback") or not state.get("archive_start"):
            self.archive_timeline_updating = True
            self.archive_timeline.set_value(0)
            self.archive_timeline_updating = False
            return
        if range_start is None or span is None:
            try:
                start_text, end_text = self._archive_form_interval()
                range_start = datetime.fromisoformat(start_text).astimezone()
                range_end = datetime.fromisoformat(end_text).astimezone()
                span = (range_end - range_start).total_seconds()
            except ValueError:
                return
        if span <= 0:
            return
        elapsed = state.get("archive_elapsed", 0.0)
        if not state.get("archive_paused"):
            elapsed += (
                time.monotonic() - state.get("archive_clock", time.monotonic())
            ) * state.get("archive_speed", 1.0)
        position = state["archive_start"] + timedelta(seconds=elapsed)
        value = (position - range_start).total_seconds() / span * 1000
        self.archive_timeline_updating = True
        self.archive_timeline.set_value(min(1000, max(0, value)))
        self.archive_timeline_updating = False

    def _seek_archive_timeline(self, scale):
        if self.archive_timeline_updating or not self.archive_matches:
            return
        if self.archive_seek_source:
            GLib.source_remove(self.archive_seek_source)
        fraction = scale.get_value() / 1000
        self.archive_seek_source = GLib.timeout_add(350, self._seek_archive_position, fraction)

    def _seek_archive_position(self, fraction):
        self.archive_seek_source = 0
        try:
            range_start, range_end = self._archive_form_interval()
            range_start = datetime.fromisoformat(range_start).astimezone()
            range_end = datetime.fromisoformat(range_end).astimezone()
            target = range_start + (range_end - range_start) * fraction
            match = next((item for item in self.archive_matches
                          if self._archive_datetime(item["start"]) <= target <
                          self._archive_datetime(item["end"])), None)
            if not match:
                self.notify("В этой позиции нет записи")
                return GLib.SOURCE_REMOVE
            self._start_archive_playback(match, seek_to=target)
        except (ValueError, KeyError) as exc:
            self.notify(f"Не удалось перейти к выбранному времени: {exc}")
        return GLib.SOURCE_REMOVE

    def _toggle_archive_playback(self):
        slot = getattr(self, "archive_player_slot", self.selected_slot)
        state = self.streams.get(slot)
        if not state or not state.get("playback"):
            if self.archive_current_match:
                try:
                    self._start_archive_playback(self.archive_current_match)
                except Exception as exc:
                    self.notify(f"Не удалось возобновить архив: {exc}")
            else:
                self.notify("Сначала найдите запись или задайте интервал")
            return
        if state.get("archive_paused"):
            if state["pipeline"].set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
                self.notify("Не удалось продолжить воспроизведение архива")
                return
            state["archive_clock"] = time.monotonic()
            state["archive_paused"] = False
            self.archive_play_button.set_label("Ⅱ")
        else:
            state["archive_elapsed"] += (
                time.monotonic() - state["archive_clock"]) * state.get("archive_speed", 1.0)
            if state["pipeline"].set_state(Gst.State.PAUSED) == Gst.StateChangeReturn.FAILURE:
                self.notify("Не удалось приостановить воспроизведение архива")
                return
            state["archive_paused"] = True
            self.archive_play_button.set_label("▶")
        self._update_archive_timeline_marks()

    def _stop_archive_playback(self):
        if self.archive_seek_source:
            GLib.source_remove(self.archive_seek_source)
            self.archive_seek_source = 0
        if self.archive_playback_source:
            GLib.source_remove(self.archive_playback_source)
            self.archive_playback_source = 0
        slot = getattr(self, "archive_player_slot", self.selected_slot)
        if slot in self.streams and self.streams[slot].get("playback"):
            self._stop_stream(slot)
        self.archive_play_button.set_label("▶")
        self.archive_time_label.set_text("Воспроизведение остановлено")
        self._update_archive_timeline_marks()

    def _set_archive_speed(self, choice, _property):
        state = self.streams.get(getattr(self, "archive_player_slot", -1))
        if not state or not state.get("playback"):
            return
        rates = (0.5, 1.0, 2.0, 4.0)
        selected = choice.get_selected()
        if selected >= len(rates):
            return
        rate = rates[selected]
        old_rate = state.get("archive_speed", 1.0)
        if rate == old_rate:
            return
        if not state.get("archive_paused"):
            state["archive_elapsed"] += (
                time.monotonic() - state["archive_clock"]) * old_rate
        try:
            supported = state["pipeline"].seek(
                rate, Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE,
                Gst.SeekType.NONE, 0, Gst.SeekType.NONE, 0)
        except (GLib.Error, TypeError, ValueError, RuntimeError) as exc:
            supported = False
            error = str(exc)
        else:
            error = "устройство или RTSP-сервер отклонил изменение скорости"
        if not supported:
            self.archive_speed_choice.set_selected(rates.index(old_rate))
            self.notify(f"Изменение скорости недоступно: {error}")
            if not state.get("archive_paused"):
                state["archive_clock"] = time.monotonic()
            return
        state["archive_speed"] = rate
        if not state.get("archive_paused"):
            state["archive_clock"] = time.monotonic()

    def _update_archive_playback(self):
        slot = getattr(self, "archive_player_slot", -1)
        state = self.streams.get(slot)
        if not state or not state.get("playback"):
            self.archive_playback_source = 0
            self.archive_play_button.set_label("▶")
            return GLib.SOURCE_REMOVE
        elapsed = state.get("archive_elapsed", 0.0)
        if not state.get("archive_paused"):
            elapsed += (time.monotonic() - state["archive_clock"]) * state.get("archive_speed", 1.0)
        duration = (state["archive_end"] - state["archive_start"]).total_seconds()
        if elapsed >= duration:
            state["archive_elapsed"] = duration
            self._stop_stream(slot)
            self.archive_playback_source = 0
            self.archive_play_button.set_label("▶")
            self.archive_time_label.set_text(state["archive_end"].strftime("%Y-%m-%d %H:%M:%S"))
            self._update_archive_timeline_marks()
            return GLib.SOURCE_REMOVE
        position = state["archive_start"] + timedelta(seconds=elapsed)
        self.archive_time_label.set_text(position.strftime("%Y-%m-%d %H:%M:%S"))
        self._set_archive_timeline_position()
        return GLib.SOURCE_CONTINUE

    @staticmethod
    def _archive_datetime(value):
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()

    def _start_archive_playback(self, match, seek_to=None):
        device = match["device"]
        credentials = match["credentials"]
        start = self._archive_datetime(match["start"])
        end = self._archive_datetime(match["end"])
        if seek_to is not None:
            start = seek_to.astimezone()
        if end <= start:
            raise ValueError("Выбранная позиция находится за концом записи")
        interval = (start.strftime("%Y-%m-%d %H:%M:%S"),
                    end.strftime("%Y-%m-%d %H:%M:%S"))
        direct_uri = None
        if seek_to is None and match.get("uri"):
            direct_uri = self._authenticate_device_uri(match["uri"], device, credentials)
        self.open_playback_tab(start)
        if self.maximized_slot is not None:
            self._restore_maximized_slot()
        slot = min(self.selected_slot, self.layout_count - 1)
        previous_slot = getattr(self, "archive_player_slot", None)
        if (previous_slot is not None and previous_slot != slot
                and previous_slot in self.streams
                and self.streams[previous_slot].get("playback")):
            self._stop_stream(previous_slot)
        if self.archive_seek_source:
            GLib.source_remove(self.archive_seek_source)
            self.archive_seek_source = 0
        if self.archive_playback_source:
            GLib.source_remove(self.archive_playback_source)
            self.archive_playback_source = 0
        self.archive_player_slot = slot
        self.archive_current_match = match
        self._start_preview(slot, device, credentials, interval,
                            direct_uri=direct_uri, stream_override="main")
        state = self.streams[slot]
        state["archive_start"] = start
        state["archive_end"] = end
        state["archive_elapsed"] = 0.0
        state["archive_speed"] = 1.0
        state["archive_clock"] = time.monotonic()
        state["archive_paused"] = False
        self.archive_play_button.set_label("Ⅱ")
        self.archive_time_label.set_text(start.strftime("%Y-%m-%d %H:%M:%S"))
        self.archive_speed_choice.set_selected(1)
        self.archive_playback_source = GLib.timeout_add(250, self._update_archive_playback)
        self._set_archive_timeline_position()

    def _export_search_match(self, match):
        self.export_evidence(match["device"], [match])

    def export_evidence(self, device, matches):
        """Пакет доказательств: MP4 по каждой записи, index.html-плеер, manifest.json, SHA256SUMS и ZIP."""
        if not self.session.can("playback"):
            self.notify("Нет прав на экспорт записей", error=True)
            return
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.notify("Для экспорта записи установите FFmpeg")
            return
        if not matches:
            return
        first = self._archive_datetime(matches[0]["start"])
        root = getattr(self, "record_folder", Path.home() / "Videos" / "Sentinel") / "Evidence"
        folder = archive.package_folder(root, device, first)
        folder.mkdir(parents=True, exist_ok=True)
        clips = []
        for index, match in enumerate(matches, 1):
            start, end = self._archive_datetime(match["start"]), self._archive_datetime(match["end"])
            camera = match["device"]
            clips.append({"file": archive.clip_filename(index, camera, start), "camera": camera["name"],
                          "host": camera["host"], "channel": camera["channel"], "start": start, "end": end,
                          "kind": match.get("kind", "continuous"), "_match": match})
        self.notify(f"Экспорт начат: {len(clips)} зап. → {folder}")
        self._export_next_clip(ffmpeg, folder, clips, 0)

    def _export_next_clip(self, ffmpeg, folder, clips, index):
        if index >= len(clips):
            public = [{k: v for k, v in c.items() if not k.startswith("_")} for c in clips]
            try:
                manifest, bundle = archive.finalize_package(folder, public, self.session.username)
            except OSError as exc:
                self.notify(f"Экспорт: не удалось записать пакет: {exc}", error=True)
                return
            alarms.log_operation(self.session.username, "Экспорт записей", str(folder),
                                 f"клипов: {len(manifest['clips'])}")
            if not manifest["clips"]:
                self.notify("Экспорт не удался: устройство не отдало видео", error=True)
            else:
                self.notify(f"Экспорт готов: {len(manifest['clips'])} из {len(clips)} · "
                            f"{bundle or folder}")
                self.offer_add_to_case(folder, "export", f"Экспорт {public[0]['camera']} "
                                       f"{public[0]['start']:%d.%m.%Y %H:%M}", {"clips": len(manifest["clips"])})
            return
        clip = clips[index]
        match = clip["_match"]
        try:
            uri = self._authenticate_device_uri(match["uri"], match["device"], match["credentials"])
            duration = (clip["end"] - clip["start"]).total_seconds()
            job = FfmpegJob(ffmpeg, uri, str(folder / clip["file"]), on_error=self._ffmpeg_failed,
                            command=lambda list_path, out=folder / clip["file"], d=duration:
                            archive.ffmpeg_export_command(ffmpeg, list_path, out, d))
        except (OSError, ValueError) as exc:
            self.notify(f"Экспорт {clip['camera']}: {exc}", error=True)
            GLib.idle_add(self._export_next_clip, ffmpeg, folder, clips, index + 1)
            return

        output = folder / clip["file"]
        started = time.monotonic()

        def wait():
            if job.poll() is None:
                # Регистратор недоступен или не отдаёт видео: FFmpeg ждёт бесконечно — не держим экспорт.
                if (time.monotonic() - started > EXPORT_NO_DATA_SECONDS
                        and (not output.exists() or output.stat().st_size == 0)):
                    job.stop()
                    self.notify(f"Экспорт {clip['camera']}: регистратор не отдал видео за "
                                f"{EXPORT_NO_DATA_SECONDS} с ({match['device']['host']}:"
                                f"{match['device'].get('rtsp_port', 554)})", error=True)
                    GLib.timeout_add_seconds(1, wait_stopped)
                    return GLib.SOURCE_REMOVE
                return GLib.SOURCE_CONTINUE
            self._export_next_clip(ffmpeg, folder, clips, index + 1)
            return GLib.SOURCE_REMOVE

        def wait_stopped():
            if job.poll() is None:
                return GLib.SOURCE_CONTINUE
            try:
                output.unlink()
            except FileNotFoundError:
                pass
            self._export_next_clip(ffmpeg, folder, clips, index + 1)
            return GLib.SOURCE_REMOVE
        GLib.timeout_add_seconds(1, wait)

    def _authenticate_device_uri(self, uri, device, credentials):
        return protocols.playback_uri_for_device(uri, device, credentials)

    def _launch_archive(self, device, credentials):
        interval = (credentials.pop("start"), credentials.pop("end"))
        self.session_credentials[device["id"]] = dict(credentials)
        self._start_archive_playback({
            "device": device, "credentials": credentials,
            "start": interval[0], "end": interval[1],
        })
