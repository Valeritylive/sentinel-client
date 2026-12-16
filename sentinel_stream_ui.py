"""GStreamer-конвейер плитки: запуск, кадры, ошибки, облачные повторы, запись."""
from __future__ import annotations

import shutil
import time
from datetime import datetime
from pathlib import Path

from gi.repository import Gdk, GLib, Gst

import sentinel_hikconnect as hikconnect
import sentinel_protocols as protocols
import sentinel_storage as storage
import sentinel_vendors as vendors
from sentinel_protocols import FfmpegJob


class StreamMixin:
    def _start_preview(self, slot_index, device, credentials, playback=None, direct_uri=None,
                       stream_override=None):
        if slot_index >= self.layout_count:
            raise ValueError("Выберите видимое окно")
        if slot_index in self.streams:
            self._stop_stream(slot_index)
        if slot_index in getattr(self, "slot_resources", {}):
            self._clear_resource(slot_index)
        base_device = dict(device)
        preview_device = dict(device)
        if stream_override is not None:
            preview_device["stream"] = stream_override
        elif vendors.supports(device, "playback") and playback:
            # Архив NVR есть только у основного потока: tracks/X02 регистратор отклоняет (400).
            preview_device["stream"] = protocols.archive_stream()
        elif vendors.supports(device, "streams") and not playback and not direct_uri:
            preview_device["stream"] = self._desired_stream(slot_index)
        cloud = None
        if self._use_cloud_stream(preview_device, credentials, playback, direct_uri):
            cloud = self._open_cloud_stream(preview_device)
            uri = cloud.uri
        else:
            uri = direct_uri or self._stream_url(preview_device, credentials, playback)
        sink = Gst.ElementFactory.make("appsink", f"sentinel-video-{slot_index}")
        archive = playback is not None or direct_uri is not None
        pipeline = None
        for factory in protocols.player_factories(archive):
            pipeline = Gst.ElementFactory.make(factory, f"sentinel-player-{slot_index}")
            if pipeline:
                break
        if not sink or not pipeline:
            if cloud:
                cloud.stop()
            raise RuntimeError("GStreamer playbin3/playbin/appsink недоступен. Установите GStreamer base/good plugins.")
        sink.set_property("emit-signals", True)
        sink.set_property("max-buffers", 1)
        sink.set_property("drop", True)
        # Облако присылает кадры пачками с метками времени FFmpeg: показываем по мере прихода.
        sink.set_property("sync", cloud is None)
        sink.set_property("caps", Gst.Caps.from_string("video/x-raw,format=RGBA"))
        state = {"pipeline": pipeline, "sink": sink, "device": preview_device,
                 "base_device": base_device, "configured_stream": base_device.get("stream", "main"),
                 "playback": playback is not None or direct_uri is not None,
                 "playback_interval": playback,
                 "credentials": dict(credentials),
                 "uri": uri, "slot": slot_index, "recording": None, "last_frame_time": 0, "cloud": cloud,
                 "digital_zoom": 1.0, "digital_x": 0.5, "digital_y": 0.5,
                 "frame_interval": 0.25 if (
                     getattr(self, "silent_stream_errors", False)
                     or (self.layout_count >= 9 and slot_index != self.maximized_slot)
                 ) else 0.04}
        sink.connect("new-sample", self._on_new_sample, state)
        pipeline.set_property("uri", uri)
        if archive and protocols.archive_rtsp_options(uri):
            pipeline.connect("source-setup", self._archive_source_setup, uri)
        elif not archive:
            options = protocols.live_rtsp_options(uri, self.rtsp_transport())
            if options:
                pipeline.connect("source-setup", self._live_source_setup, options)
        pipeline.set_property("video-sink", sink)
        pipeline.set_property("mute", True)
        pipeline.set_property("volume", 1.0)
        bus = pipeline.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._on_pipeline_message, state)
        self.streams[slot_index] = state
        self.video_slots[slot_index]["device"] = preview_device
        mode = "ARCHIVE" if state["playback"] else "LIVE"
        source = "Облако P2P" if cloud else preview_device["host"]
        self.video_slots[slot_index]["caption"].set_text(
            f"● {mode}   {preview_device['name']}  ·  {source} CH {preview_device['channel']}")
        placeholder = self.video_slots[slot_index]["placeholder"]
        if cloud:
            # Облако отдаёт первый кадр через 5–15 секунд: показываем, что идёт подключение.
            placeholder.set_text(f"{slot_index + 1}\n\nПодключение через облако P2P…")
            placeholder.set_visible(True)
            state["cloud_phase"] = cloud.phase
            state["cloud_phase_since"] = time.monotonic()
            GLib.timeout_add_seconds(2, self._cloud_first_frame_timeout, state)
        else:
            placeholder.set_visible(False)
        self._select_slot(slot_index)
        if pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            self._stop_stream(slot_index)
            raise RuntimeError("Не удалось запустить поток. Проверьте RTSP-порт, учётные данные и доступность камеры.")
        if not state["playback"]:
            self._mark_view_dirty()
        self._update_stream_count()
        self._sync_tile_toolbar(slot_index)
        if hasattr(self, "timeline"):
            self._load_timeline_segments()

    @staticmethod
    def rtsp_transport():
        """Транспорт RTSP живого видео из настроек (TCP по умолчанию)."""
        return protocols.normalize_rtsp_transport(storage.get_setting(protocols.RTSP_TRANSPORT_SETTING, "tcp"))

    @staticmethod
    def _live_source_setup(_pipeline, source, options):
        for name, value in options:
            if source.find_property(name) is not None:
                Gst.util_set_object_arg(source, name, value)

    @staticmethod
    def _archive_source_setup(_pipeline, source, uri):
        """rtspsrc архива: Range: clock=… вместо npt, иначе NVR играет файл с начала."""
        for name, value in protocols.archive_rtsp_options(uri):
            if source.find_property(name) is not None:
                Gst.util_set_object_arg(source, name, value)

    def _on_new_sample(self, sink, state):
        sample = sink.emit("pull-sample")
        if not sample:
            return Gst.FlowReturn.ERROR
        now = time.monotonic()
        if now - state["last_frame_time"] < state["frame_interval"]:
            return Gst.FlowReturn.OK
        if state.get("paint_pending"):
            return Gst.FlowReturn.OK  # UI has not drawn the previous frame yet: drop this one
        state["last_frame_time"] = now
        structure = sample.get_caps().get_structure(0)
        width_ok, width = structure.get_int("width")
        height_ok, height = structure.get_int("height")
        if not width_ok or not height_ok:
            return Gst.FlowReturn.ERROR
        buffer = sample.get_buffer()
        success, mapped = buffer.map(Gst.MapFlags.READ)
        if not success:
            return Gst.FlowReturn.ERROR
        try:
            rgba = bytes(mapped.data)
        finally:
            buffer.unmap(mapped)
        state["paint_pending"] = True
        GLib.idle_add(self._paint_sample, state, width, height, rgba)
        return Gst.FlowReturn.OK

    def _paint_sample(self, state, width, height, rgba):
        state["paint_pending"] = False
        slot_index = state["slot"]
        if self.streams.get(slot_index) is not state or slot_index >= len(self.video_slots):
            return GLib.SOURCE_REMOVE
        slot = self.video_slots[slot_index]
        if slot["placeholder"].get_visible():
            slot["placeholder"].set_visible(False)
        aspect_ratio = width / height if height else 16 / 9
        if abs(slot["aspect_ratio"] - aspect_ratio) > 0.01:
            slot["aspect_ratio"] = aspect_ratio
            slot["aspect_frame"].set_ratio(aspect_ratio)
            if self.maximized_slot == slot_index:
                self._fit_maximized_slot()
        zoom = state.get("digital_zoom", 1.0)
        if zoom > 1.001:
            crop_width = max(1, int(width / zoom)); crop_height = max(1, int(height / zoom))
            center_x = state.get("digital_x", 0.5); center_y = state.get("digital_y", 0.5)
            left = max(0, min(width - crop_width, int(center_x * width - crop_width / 2)))
            top = max(0, min(height - crop_height, int(center_y * height - crop_height / 2)))
            rgba = b"".join(rgba[(top + row) * width * 4 + left * 4:
                                   (top + row) * width * 4 + (left + crop_width) * 4]
                            for row in range(crop_height))
            width, height = crop_width, crop_height
        texture = Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.R8G8B8A8,
                                       GLib.Bytes.new(rgba), width * 4)
        self.video_slots[slot_index]["picture"].set_paintable(texture)
        return GLib.SOURCE_REMOVE

    def _on_pipeline_message(self, _bus, message, state):
        if message.type not in (Gst.MessageType.ERROR, Gst.MessageType.EOS):
            return
        # При обрыве GStreamer присылает несколько ERROR подряд (каждый элемент конвейера):
        # реагируем только на первый, иначе пользователь получает стопку одинаковых сообщений.
        if state.get("ended"):
            return
        state["ended"] = True
        if message.type == Gst.MessageType.ERROR:
            error, _debug = message.parse_error()
            slot = state["slot"]
            if self.streams.get(slot) is state:
                GLib.idle_add(self._stream_failed, slot, str(error), state)
        elif state.get("cloud") and self.streams.get(state["slot"]) is state:
            GLib.idle_add(self._stream_failed, state["slot"], "облако закрыло поток", state)
        else:
            GLib.idle_add(self._stop_stream_if_current, state)

    CLOUD_FIRST_FRAME_SECONDS = 45

    def _cloud_first_frame_timeout(self, state):
        """Следит за подключением через облако: очередь не считается, на договор и первый кадр — 45 с."""
        slot = state["slot"]
        if self.streams.get(slot) is not state or state["last_frame_time"]:
            return GLib.SOURCE_REMOVE
        cloud = state.get("cloud")
        phase = cloud.phase if cloud is not None else "connecting"
        now = time.monotonic()
        if phase != state.get("cloud_phase"):
            state["cloud_phase"], state["cloud_phase_since"] = phase, now
            if slot < len(self.video_slots):
                text = ("Ожидание очереди облака P2P…" if phase == "queued"
                        else "Подключение через облако P2P…")
                self.video_slots[slot]["placeholder"].set_text(f"{slot + 1}\n\n{text}")
        if phase == "queued":
            return GLib.SOURCE_CONTINUE
        if now - state.get("cloud_phase_since", now) >= self.CLOUD_FIRST_FRAME_SECONDS:
            self._stream_failed(slot, f"нет кадров {self.CLOUD_FIRST_FRAME_SECONDS} секунд", state)
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    CLOUD_RETRY_DELAYS = (5, 15, 30)

    @property
    def _cloud_attempts(self):
        attempts = getattr(self, "_cloud_attempts_map", None)
        if attempts is None:
            attempts = self._cloud_attempts_map = {}
        return attempts

    def _schedule_cloud_retry(self, slot, device, state):
        """Временная ошибка облака: окно само подключится снова (5, 15, 30 с). False — попытки кончились."""
        key = (slot, device.get("id"))
        attempt = self._cloud_attempts.get(key, 0)
        if state.get("last_frame_time"):
            attempt = 0                     # видео уже шло: обрыв, а не отказ — начинаем счёт заново
        if attempt >= len(self.CLOUD_RETRY_DELAYS):
            return False
        self._cloud_attempts[key] = attempt + 1
        delay = self.CLOUD_RETRY_DELAYS[attempt]
        credentials = dict(state.get("credentials") or {})
        stream = (state.get("device") or {}).get("stream")
        if slot < len(self.video_slots):
            self.video_slots[slot]["placeholder"].set_text(
                f"{slot + 1}\n\n{device.get('name', '')}\nПовторное подключение через {delay} с…")

        epoch = getattr(self, "_cloud_retry_epoch", 0)

        def retry():
            if epoch != getattr(self, "_cloud_retry_epoch", 0):
                return GLib.SOURCE_REMOVE   # вид сменили или окна закрыли
            if slot in self.streams or slot >= getattr(self, "layout_count", 0):
                return GLib.SOURCE_REMOVE   # окно уже занято другим потоком
            if self.video_slots[slot].get("device") is not None:
                return GLib.SOURCE_REMOVE
            try:
                self._start_preview(slot, device, credentials, stream_override=stream)
            except Exception as exc:
                self.video_slots[slot]["placeholder"].set_text(f"{slot + 1}\n\n{exc}")
            return GLib.SOURCE_REMOVE

        GLib.timeout_add_seconds(delay, retry)
        return True

    def _notify_cloud_failure(self, code, text):
        """Одно уведомление на причину за 15 секунд, а не по одному на каждое окно."""
        now = time.monotonic()
        recent = getattr(self, "_cloud_notified", {})
        self._cloud_notified = recent
        if now - recent.get(code, -1e9) < 15:
            return
        recent[code] = now
        self.notify(text, error=True)

    def _stop_stream_if_current(self, state):
        if self.streams.get(state["slot"]) is state:
            self._stop_stream(state["slot"])
        return GLib.SOURCE_REMOVE

    def _stream_failed(self, slot, message, state=None):
        if state is not None and self.streams.get(slot) is not state:
            return GLib.SOURCE_REMOVE  # окно уже занято другим потоком
        device = (state or {}).get("base_device") or (state or {}).get("device")
        cloud = (state or {}).get("cloud")
        if cloud is not None:
            error = cloud.error()
            self._stop_stream(slot)
            text = f"{(device or {}).get('name', '')}: облачное видео недоступно — {error or message}"
            if error is not None and error.code == "runtime":
                self._install_cloud_runtime()
            if (error is not None and error.code in ("encrypted", "bad_code") and device
                    and not getattr(self, "silent_stream_errors", False)):
                self._ask_validate_code(slot, device, state, error)
                return GLib.SOURCE_REMOVE
            retryable = error.retryable if error is not None else True
            if device and retryable and self._schedule_cloud_retry(slot, device, state):
                return GLib.SOURCE_REMOVE
            self._cloud_attempts.pop((slot, device.get("id") if device else None), None)
            if slot < len(self.video_slots):
                # Причина остаётся в окне: при 30 камерах уведомления перекрывают друг друга.
                reason = error.title if error is not None else message
                name = (device or {}).get("name", "")
                self.video_slots[slot]["placeholder"].set_text(f"{slot + 1}\n\n{name}\n{reason}")
            if not getattr(self, "silent_stream_errors", False):
                self._notify_cloud_failure(error.code if error is not None else "failed", text)
            return GLib.SOURCE_REMOVE
        hint = hikconnect.stream_failure_hint(device, message)
        if (hint and device and not state.get("playback") and hikconnect.is_private_host(device.get("host"))
                and not self._cloud_preferred(device)):
            # Прямой адрес из облака P2P недоступен: дальше этот регистратор смотрим через облако.
            storage.set_setting(f"cloud_video:{device['cloud_serial']}", "1")
            credentials = state.get("credentials") or {}
            stream = state.get("device", {}).get("stream")
            self._stop_stream(slot)
            try:
                self._start_preview(slot, device, credentials, stream_override=stream)
                self.notify(f"{device.get('host_name') or device['name']}: прямого доступа нет, "
                            "видео идёт через облако P2P")
                return GLib.SOURCE_REMOVE
            except Exception as exc:
                hint = f"{hint}\n{exc}"
        self._stop_stream(slot)
        if hint and not getattr(self, "silent_stream_errors", False):
            self.notify(hint, error=True)
            return GLib.SOURCE_REMOVE
        if getattr(self, "silent_stream_errors", False):
            if slot < len(self.video_slots):
                self.video_slots[slot]["placeholder"].set_text(f"{slot + 1}\n\nПоток недоступен")
        else:
            self.notify(f"Поток недоступен: {message}")
        return GLib.SOURCE_REMOVE

    def _stop_stream(self, slot):
        state = self.streams.pop(slot, None)
        if not state:
            return GLib.SOURCE_REMOVE
        if not state.get("playback") and not getattr(self, "_closing", False):
            self._mark_view_dirty()
        if state.get("recording") and state["recording"].poll() is None:
            state["recording"].stop()
        if hasattr(self, "record_button") and slot == getattr(self, "selected_slot", slot):
            self._set_record_button_label("● Запись")
        state["pipeline"].set_state(Gst.State.NULL)
        state["pipeline"].get_bus().remove_signal_watch()
        if state.get("cloud") is not None:
            state["cloud"].stop()
        if slot < len(self.video_slots):
            item = self.video_slots[slot]
            item["picture"].set_paintable(None)
            item["placeholder"].set_text(f"{slot + 1}\n\nНет видеопотока")
            item["placeholder"].set_visible(True)
            item["caption"].set_text("")
            item["device"] = None
            self._sync_tile_toolbar(slot)
        self._update_stream_count()
        return GLib.SOURCE_REMOVE

    def stop_all_streams(self):
        self._cloud_retry_epoch = getattr(self, "_cloud_retry_epoch", 0) + 1   # отменить ожидающие повторы
        self._cloud_attempts.clear()
        if getattr(self, "auto_switch_source", 0):
            GLib.source_remove(self.auto_switch_source)
            self.auto_switch_source = 0
            self.auto_switch_button.set_label("⟳")
        for slot in list(self.streams):
            self._stop_stream(slot)

    def capture_selected(self):
        if self.selected_slot not in self.streams:
            self.notify("Сначала выберите окно с активным потоком")
            return
        texture = self.video_slots[self.selected_slot]["picture"].get_paintable()
        if not isinstance(texture, Gdk.Texture):
            self.notify("Кадр потока ещё не получен")
            return
        folder = getattr(self, "capture_folder", getattr(getattr(self, "parent_window", None), "capture_folder", Path.home() / "Pictures" / "Sentinel"))
        folder.mkdir(parents=True, exist_ok=True)
        filename = folder / datetime.now().strftime("capture_%Y%m%d_%H%M%S.png")
        self.notify("Снимок сохранён" if texture.save_to_png(str(filename)) else "Не удалось сохранить снимок")

    def toggle_audio(self):
        state = self.streams.get(self.selected_slot)
        if not state:
            self.notify("Выберите активный поток")
            return
        enabled = not state.get("audio_enabled", False)
        state["pipeline"].set_property("mute", not enabled)
        state["audio_enabled"] = enabled
        audio_label = "🔊" if enabled else "🔇"
        if not getattr(self, "compact_audio_button", False):
            audio_label += " Звук"
        self.audio_button.set_label(audio_label)
        self._sync_tile_toolbar(self.selected_slot)

    def toggle_recording(self):
        state = self.streams.get(self.selected_slot)
        if not state:
            self.notify("Сначала запустите поток в выбранном окне")
            return
        recording = state.get("recording")
        if recording and recording.poll() is None:
            recording.stop()
            state["recording"] = None
            self._set_record_button_label("● Запись")
            self._sync_tile_toolbar(self.selected_slot)
            self.notify("Запись остановлена")
            return
        if state.get("cloud") is not None:
            self.notify("Запись облачного потока P2P пока не поддерживается")
            return
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.notify("Для записи установите FFmpeg")
            return
        folder = getattr(self, "record_folder", getattr(getattr(self, "parent_window", None), "record_folder", Path.home() / "Videos" / "Sentinel"))
        folder.mkdir(parents=True, exist_ok=True)
        filename = folder / datetime.now().strftime("record_%Y%m%d_%H%M%S.mkv")
        try:
            state["recording"] = FfmpegJob(ffmpeg, state["uri"], str(filename), on_error=self._ffmpeg_failed)
        except OSError as exc:
            self.notify(f"Не удалось запустить FFmpeg: {exc}")
            return
        self._set_record_button_label("■ Остановить запись")
        self._sync_tile_toolbar(self.selected_slot)
        self.notify("Запись начата")

    def _ffmpeg_failed(self, code, details):
        message = f"FFmpeg завершился с ошибкой (код {code})" + (f": {details}" if details else "")
        GLib.idle_add(self.notify, message)

    def instant_playback(self, seconds):
        state = self.streams.get(self.selected_slot)
        if not state:
            self.notify("Сначала запустите поток в выбранном окне")
            return
        end = datetime.now().astimezone().replace(microsecond=0)
        start = datetime.fromtimestamp(end.timestamp() - seconds).strftime("%Y-%m-%d %H:%M:%S")
        self._start_preview(self.selected_slot, state["device"], state["credentials"], (start, end.strftime("%Y-%m-%d %H:%M:%S")))

    def toggle_auto_switch(self):
        if self.auto_switch_source:
            GLib.source_remove(self.auto_switch_source)
            self.auto_switch_source = 0
            self.auto_switch_button.set_label("⟳")
            return
        if not self.devices:
            self.notify("Сначала добавьте камеры")
            return
        self.auto_switch_button.set_label("Ⅱ")
        self.auto_switch_source = GLib.timeout_add_seconds(self.auto_switch_interval, self._auto_switch_tick)
        self._auto_switch_tick()

    def _auto_switch_tick(self):
        if not self.devices:
            return GLib.SOURCE_CONTINUE
        for _ in range(len(self.devices)):
            device = self.devices[self.auto_switch_index % len(self.devices)]
            self.auto_switch_index += 1
            credentials = self.session_credentials.get(device["id"])
            if credentials:
                self._start_preview(self.selected_slot, device, credentials)
                return GLib.SOURCE_CONTINUE
        self.notify("Откройте каждую камеру один раз, чтобы сохранить учётные данные до конца сеанса; затем доступно автопереключение")
        GLib.source_remove(self.auto_switch_source)
        self.auto_switch_source = 0
        self.auto_switch_button.set_label("⟳")
        return GLib.SOURCE_REMOVE

    def _update_stream_count(self):
        count = len(self._all_grid_states()) if hasattr(self, "_all_grid_states") else len(self.streams)
        if hasattr(self, "monitor_windows"):
            count += sum(len(window.streams) for window in self.monitor_windows)
        if hasattr(self, "stream_count_label"):
            self.stream_count_label.set_text(f"{count} потоков")
        if "active_markers" in self.__dict__:
            self._update_active_markers()
        self._update_dashboard()
        self._update_status_bar()
        active = self.streams.get(getattr(self, "selected_slot", -1))
        if hasattr(self, "ptz_buttons"):
            enabled = bool(active and vendors.supports(active["device"], "ptz"))
            for button in self.ptz_buttons:
                button.set_sensitive(enabled)
        if hasattr(self, "audio_button"):
            self.audio_button.set_sensitive(active is not None)
            audio_label = "🔊" if active and active.get("audio_enabled") else "🔇"
            if not getattr(self, "compact_audio_button", False):
                audio_label += " Звук"
            self.audio_button.set_label(audio_label)
        if hasattr(self, "record_button"):
            recording = active.get("recording") if active else None
            if not recording or recording.poll() is not None:
                self._set_record_button_label("● Запись")
        return GLib.SOURCE_CONTINUE
