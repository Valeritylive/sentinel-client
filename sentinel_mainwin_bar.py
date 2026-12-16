"""Главное окно: нижняя панель, временная шкала и управление воспроизведением."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta

from gi.repository import GLib

import sentinel_alarms as alarms
import sentinel_recording as recording
import sentinel_timeline as tl
import sentinel_vendors as vendors
import sentinel_views as views

from sentinel_mainwin_consts import SPEEDS


class PlaybackBarMixin:
    # ================================================================== нижняя полоса
    def set_bar_mode(self, mode):
        if mode == self.bar_mode:
            return
        if mode == "playback" and not self.session.can("playback"):
            self.notify("Нет прав на воспроизведение", error=True)
            self._update_bar_controls()
            return
        self.bar_mode = mode
        self.sync_playback.set_visible(mode == "playback")
        self._update_bar_controls()
        model = self.timeline.model
        if mode == "live":
            model.cursor = datetime.now().astimezone()
        else:
            state = self.streams.get(self.selected_slot)
            if state and state.get("playback") and state.get("archive_start"):
                model.cursor = self._slot_position(state)
            elif model.cursor > datetime.now().astimezone() - timedelta(minutes=1):
                model.cursor = datetime.now().astimezone() - timedelta(minutes=5)
        model.center = model.cursor
        self._load_timeline_segments()
        self.timeline.queue_draw()
        self._sync_tab_with_mode()

    def _update_bar_controls(self):
        playback = self.bar_mode == "playback"
        for widget in (self.bar_stop_button, self.bar_play_button, self.bar_speed_label):
            widget.set_sensitive(playback)
        if self.live_mode_button.get_active() == playback:
            (self.playback_mode_button if playback else self.live_mode_button).set_active(True)

    def toggle_bar_collapsed(self):
        self.bar_collapsed = not self.bar_collapsed
        self.timeline_area.set_visible(not self.bar_collapsed)
        self.bar_collapse_button.set_label("⌃" if self.bar_collapsed else "⌄")

    def _set_timeline_filter(self, key):
        self.timeline.model.filter = key
        self.timeline.queue_draw()

    def zoom_timeline(self, direction):
        self.timeline.model.zoom(direction, self.timeline.model.cursor)
        self.zoom_label.set_text(tl.ZOOM_TITLES[self.timeline.model.span])
        self.timeline.queue_draw()
        self._load_timeline_segments()

    def _goto_picked_date(self):
        date = self.bar_calendar.get_date()
        try:
            hours, minutes, seconds = (int(p) for p in self.bar_time_entry.get_text().split(":"))
            moment = datetime(date.get_year(), date.get_month(), date.get_day_of_month(),
                              hours, minutes, seconds).astimezone()
        except (ValueError, TypeError) as exc:
            self.notify(f"Неверное время: {exc}", error=True)
            return
        self.timeline.model.center = moment
        self.timeline.model.cursor = moment
        if self.bar_mode != "playback":
            self.playback_mode_button.set_active(True)
        self.timeline_seek(moment)

    def _planned_cameras(self):
        """{окно: id камеры} — что должно стоять в окнах текущей сетки."""
        if self.__dict__.get("grid_context", "live") == "playback":
            return dict(self.playback_planned)
        tab = self.view_tabs.current() if hasattr(self, "view_tabs") else None
        return {m["slot"]: m["device_id"] for m in (tab.mapping if tab else []) if m["kind"] == views.KIND_CAMERA}

    def _playback_targets(self):
        """[(slot, device, credentials)] для воспроизведения: выбранное окно или все при синхронном режиме."""
        slots = range(self.layout_count) if self.sync_playback.get_active() else [self.selected_slot]
        targets = []
        planned = self._planned_cameras()
        for slot in slots:
            state = self.streams.get(slot)
            device = state["base_device"] if state else next(
                (d for d in self.devices if d["id"] == planned.get(slot)), None)
            if device is None:
                continue
            credentials = state["credentials"] if state else self._get_device_credentials(device)
            if credentials:
                targets.append((slot, device, dict(credentials)))
        return targets

    def timeline_seek(self, moment):
        carried = None
        if self.__dict__.get("grid_context", "live") != "playback":
            # Воспроизведение начато из живого просмотра (событие, карта, дата):
            # те же камеры открываются в тех же окнах сетки воспроизведения.
            carried = self._playback_targets()
            self.open_playback_tab()
            if self.bar_mode != "playback":
                return
            if carried:
                need = max(slot for slot, _d, _c in carried) + 1
                if need > self.layout_count:
                    count = next((c for c in (1, 4, 9, 16, 25, 36, 49, 64) if c >= need), 64)
                    self._set_layout(None, count)
                carried = [t for t in carried if t[0] < self.layout_count]
                for slot, device, _c in carried:
                    self.playback_planned[slot] = device["id"]
                if carried:
                    self._select_slot(carried[0][0])
        targets = carried if carried else self._playback_targets()
        if not targets:
            self.notify("Выберите окно с камерой для воспроизведения")
            return
        moment = moment.astimezone()
        self.timeline.model.cursor = moment
        for slot, device, credentials in targets:
            try:
                self._play_slot_at(slot, device, credentials, moment)
            except Exception as exc:
                self.notify(f"{device['name']}: {exc}", error=True)
        self.bar_play_button.set_label("Ⅱ")
        self.timeline.queue_draw()

    def _play_slot_at(self, slot, device, credentials, moment):
        _start, day_end = tl.day_bounds(moment)
        end = max(day_end, moment + timedelta(minutes=10))
        local_path, offset = (None, 0.0)
        model = self.timeline.model
        segment = model.segment_at(moment) if self._timeline_device() is device or (
            self._timeline_device() or {}).get("id") == device["id"] else None
        prefer_local = segment is not None and segment.kind == "local" and not any(
            s.kind == "continuous" and s.contains(moment) for s in model.segments)
        if not vendors.supports(device, "playback") or prefer_local:
            local_path, offset = recording.segment_for(recording.storage_root(), device["id"], moment)
            if local_path is None:
                raise ValueError("Для этой камеры нет записи на выбранное время")
        if local_path is not None:
            self._start_preview(slot, device, credentials, direct_uri=local_path.as_uri(), stream_override="main")
            state = self.streams[slot]
            if offset > 1:
                GLib.timeout_add(700, self._seek_local, state, offset)
        else:
            interval = (moment.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S"))
            self._start_preview(slot, device, credentials, interval, stream_override="main")
            state = self.streams[slot]
        state.update({"archive_start": moment, "archive_end": end, "archive_elapsed": 0.0,
                      "archive_speed": 1.0, "archive_clock": time.monotonic(),
                      "archive_paused": False, "local_file": local_path})
        self.bar_speed_label.set_text("1x")

    def _seek_local(self, state, offset):
        try:
            from gi.repository import Gst
            state["pipeline"].seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                                          int(offset * Gst.SECOND))
        except Exception:
            pass
        return False

    def _slot_position(self, state):
        elapsed = state.get("archive_elapsed", 0.0)
        if not state.get("archive_paused"):
            elapsed += (time.monotonic() - state.get("archive_clock", 0)) * state.get("archive_speed", 1.0)
        return state["archive_start"] + timedelta(seconds=max(0.0, elapsed))

    def _active_playback_slots(self):
        if self.sync_playback.get_active():
            return [s for s, st in self.streams.items() if st.get("playback") and st.get("archive_start")]
        state = self.streams.get(self.selected_slot)
        return [self.selected_slot] if state and state.get("playback") and state.get("archive_start") else []

    def bar_play_pause(self):
        from gi.repository import Gst
        slots = self._active_playback_slots()
        if not slots:
            self.timeline_seek(self.timeline.model.cursor)
            return
        pause = not self.streams[slots[0]].get("archive_paused")
        now = time.monotonic()
        for slot in slots:
            state = self.streams[slot]
            if pause and not state.get("archive_paused"):
                state["archive_elapsed"] += (now - state["archive_clock"]) * state.get("archive_speed", 1.0)
                state["pipeline"].set_state(Gst.State.PAUSED)
                state["archive_paused"] = True
            elif not pause and state.get("archive_paused"):
                state["pipeline"].set_state(Gst.State.PLAYING)
                state["archive_clock"] = now
                state["archive_paused"] = False
        self.bar_play_button.set_label("▶" if pause else "Ⅱ")

    def bar_jump(self, seconds):
        slots = self._active_playback_slots()
        if not slots:
            return
        moment = self._slot_position(self.streams[slots[0]]) + timedelta(seconds=seconds)
        self.timeline_seek(moment)

    def bar_step(self):
        from gi.repository import Gst
        for slot in self._active_playback_slots():
            state = self.streams[slot]
            if not state.get("archive_paused"):
                self.bar_play_pause()
            state["pipeline"].send_event(Gst.Event.new_step(Gst.Format.BUFFERS, 1, 1.0, True, False))
            state["archive_elapsed"] += 0.04

    def bar_speed(self, direction):
        from gi.repository import Gst
        slots = self._active_playback_slots()
        if not slots:
            return
        current = self.streams[slots[0]].get("archive_speed", 1.0)
        index = SPEEDS.index(current) if current in SPEEDS else 2
        rate = SPEEDS[max(0, min(len(SPEEDS) - 1, index + direction))]
        if rate == current:
            return
        now = time.monotonic()
        for slot in slots:
            state = self.streams[slot]
            try:
                ok = state["pipeline"].seek(rate, Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE,
                                            Gst.SeekType.NONE, 0, Gst.SeekType.NONE, 0)
            except Exception:
                ok = False
            if not ok:
                self.notify("Устройство не поддерживает изменение скорости", error=True)
                return
            if not state.get("archive_paused"):
                state["archive_elapsed"] += (now - state["archive_clock"]) * state.get("archive_speed", 1.0)
                state["archive_clock"] = now
            state["archive_speed"] = rate
        self.bar_speed_label.set_text(f"{rate:g}x")

    def stop_playback_mode(self):
        """■ на шкале: остановить воспроизведение во всех окнах (вкладка остаётся открытой)."""
        for slot, state in list(self.streams.items()):
            if state.get("playback"):
                self._stop_stream(slot)

    def _timeline_tick(self):
        if getattr(self, "_closing", False):
            return False
        model = self.timeline.model
        state = self.streams.get(self.selected_slot)
        if state and state.get("playback") and state.get("archive_start"):
            model.cursor = self._slot_position(state)
        elif self.bar_mode == "live":
            model.cursor = datetime.now().astimezone().replace(microsecond=0)
        if not (model.start < model.cursor < model.end) and self.timeline._drag_center is None:
            model.center = model.cursor
        self.bar_date_button.set_label(tl.format_position(model.cursor) + " ⌄")
        self.timeline.queue_draw()
        return True

    # ------------------------------------------------------------------ записи для шкалы
    def _timeline_device(self):
        state = self.streams.get(self.selected_slot)
        if state:
            return state["base_device"]
        planned = self._planned_cameras()
        return next((d for d in self.devices if d["id"] == planned.get(self.selected_slot)), None)

    def _load_timeline_segments(self):
        if not hasattr(self, "timeline"):
            return
        device = self._timeline_device()
        model = self.timeline.model
        if device is None:
            model.segments = []
            self.timeline.set_label("")
            self.timeline.queue_draw()
            return
        self.timeline.set_label(device["name"])
        day_start, day_end = tl.day_bounds(model.center)
        key = (device["id"], day_start.date().isoformat())
        cached = self.timeline_cache.get(key)
        if cached and time.monotonic() - cached[0] < 60:
            model.segments = cached[1]
            self.timeline.queue_draw()
            return
        token = object()
        self.timeline_token = token
        credentials = None
        try:
            credentials = self._get_device_credentials(device)
        except Exception:
            credentials = None
        threading.Thread(target=self._timeline_worker, args=(device, credentials, day_start, day_end, key, token),
                         daemon=True).start()

    def _timeline_worker(self, device, credentials, day_start, day_end, key, token):
        segments = []
        if vendors.supports(device, "search") and credentials:
            try:
                for start, end, uri, kind in self.search_recordings(device, credentials, day_start, day_end):
                    segments.append(tl.Segment(start, end, kind, uri))
            except Exception:
                pass
        for began, finish, path in recording.list_segments(recording.storage_root(), device["id"], day_start, day_end):
            segments.append(tl.Segment(began, finish, "local", path))
        try:
            for event in alarms.load_events(limit=2000, since=day_start.isoformat(timespec="seconds"),
                                            until=day_end.isoformat(timespec="seconds")):
                if event["device_id"] != device["id"] and event["device_name"] != device.get("host_name"):
                    continue
                moment = datetime.fromisoformat(event["time"].replace("Z", "+00:00")).astimezone()
                event = dict(event, title=alarms.event_title(event["event_type"]))
                segments.append(tl.Segment(moment - timedelta(seconds=5), moment + timedelta(seconds=10),
                                           event["category"] if event["category"] in ("person", "vehicle") else "event",
                                           {"moment": moment, "event": event}))
        except Exception:
            pass
        merged = tl.merge_segments(segments)
        GLib.idle_add(self._timeline_loaded, key, merged, token)

    def open_timeline_marker(self, segment):
        """Щелчок по маркеру события: перемотать к моменту (за 5 с до него) и открыть карточку."""
        payload = segment.payload if isinstance(segment.payload, dict) else {}
        self.timeline_seek(segment.moment - timedelta(seconds=5))
        event = payload.get("event")
        if event:
            self.show_event_card(event, segment.moment)
