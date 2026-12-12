"""Core SlopTypeLess application controller and recording state machine.

Supports both trigger modes:
- "toggle" (default): Press hotkey once to start recording (with top-of-screen overlay),
  press again to stop and transcribe. Accidental double-taps shorter than min_hold_seconds
  are discarded without calling the API.
- "hold": Classic Push-to-Talk (hold hotkey to record, release to stop and transcribe).
"""

from __future__ import annotations

from enum import Enum
import logging
import os
from pathlib import Path
import threading
from typing import Optional

from . import __app_name__
from .audio import AudioRecorder, AudioRecorderError, RecordingResult
from .autostart import is_autostart_enabled, set_autostart_enabled
from .clipboard import paste_text_and_restore, try_paste_and_detect_consumption
from .config import AppConfig, load_config, save_config
from .dashboard import DashboardCallbacks
from .feedback import SoundFeedback
from .focus import detect_editable_focus
from .history import HistoryStore
from .hotkey import GlobalHotkeyListener
from .logging_setup import get_log_file_path
from .transcriber import ConnectionTestResult, GeminiTranscriber, TranscriptionError
from .tray import SystemTrayController, TrayState
from .ui import UIManager

logger = logging.getLogger(__name__)


class AppState(Enum):
    IDLE = "idle"
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"


class SlopTypeLessApp:
    """Coordinates hotkey listener, audio capture, Gemini API, focus routing, tray & UI."""

    def __init__(
        self,
        config: AppConfig,
        config_path: Path,
        start_minimized: bool = False,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self._start_minimized = start_minimized

        self._state = AppState.IDLE
        self._state_lock = threading.Lock()
        self._max_record_timer: Optional[threading.Timer] = None
        self._error_reset_timer: Optional[threading.Timer] = None
        self._shutting_down = False

        self.history = HistoryStore()
        self.feedback = SoundFeedback(enabled=config.sound_feedback)
        self.recorder = AudioRecorder(
            sample_rate=config.sample_rate,
            device=config.audio_device,
        )
        self.transcriber = GeminiTranscriber(config)

        dashboard_callbacks = DashboardCallbacks(
            get_config=lambda: self.config,
            apply_config=self.apply_config,
            test_api_connection=self.test_api_connection,
            get_stats_and_history=self.history.get_snapshot,
            clear_history=self.history.clear_entries,
            is_autostart_enabled=is_autostart_enabled,
            set_autostart_enabled=self._set_autostart_from_ui,
            open_config_file=self.open_config_file,
            open_log_file=self.open_log_file,
            on_minimized_to_tray=self._on_dashboard_minimized,
        )
        self.ui = UIManager(
            on_copy_error=lambda msg: self._notify_error(msg),
            get_audio_level=lambda: self.recorder.current_level,
            dashboard_callbacks=dashboard_callbacks,
            on_overlay_cancel=self.cancel_recording,
            on_overlay_confirm=self.finish_recording,
        )
        self.tray = SystemTrayController(
            hotkey_label=config.hotkey_label,
            trigger_mode=config.trigger_mode,
            on_open_dashboard=self.open_dashboard,
            on_open_config=self.open_config_file,
            on_reload_config=self.reload_config,
            on_toggle_autostart=self.toggle_autostart,
            is_autostart_checked=is_autostart_enabled,
            on_open_log=self.open_log_file,
            on_exit=self.shutdown,
        )
        self.hotkey_listener = GlobalHotkeyListener(
            target_vk=config.hotkey_vk,
            on_press=self._on_hotkey_press,
            on_release=self._on_hotkey_release,
        )

    def run(self) -> None:
        """Start background services and enter the main-thread UI loop."""
        logger.info(
            "Starting %s (model=%s, hotkey=%s [0x%02X], mode=%s, minimized=%s, config=%s)",
            __app_name__,
            self.config.model,
            self.config.hotkey_label,
            self.config.hotkey_vk,
            self.config.trigger_mode,
            self._start_minimized,
            self.config_path,
        )
        self.tray.start()
        try:
            self.hotkey_listener.start()
        except Exception as exc:
            logger.exception("Failed to start global hotkey listener")
            self.tray.notify(f"無法啟動全域熱鍵監聽：{exc}")
            self.tray.stop()
            raise

        api_key, key_source = self.config.resolve_api_key()
        if api_key:
            logger.info("Gemini API key loaded from %s", key_source)
        elif self._start_minimized:
            self.tray.notify(
                "尚未設定 Gemini API Key，請點選系統匣開啟主視窗填入，或設定環境變數 GEMINI_API_KEY。",
                title=f"{__app_name__} 需要設定",
            )

        if not self._start_minimized:
            self.ui.show_dashboard(auto_test_api=True)

        try:
            self.ui.run_mainloop()
        finally:
            self._cleanup()

    def shutdown(self) -> None:
        """Initiate a clean shutdown from any thread."""
        if self._shutting_down:
            return
        self._shutting_down = True
        logger.info("Shutdown requested")
        self.ui.shutdown()

    def _cleanup(self) -> None:
        self._cancel_timers()
        try:
            self.hotkey_listener.stop()
        except Exception:
            logger.debug("Error stopping hotkey listener", exc_info=True)
        self.recorder.abort()
        self.tray.stop()
        logger.info("%s exited cleanly", __app_name__)

    # --- Dashboard & Tray Actions ---

    def open_dashboard(self) -> None:
        self.ui.show_dashboard(auto_test_api=True)

    def _on_dashboard_minimized(self) -> None:
        self.tray.notify("已縮小至右下角系統匣繼續在背景待命，點選系統匣圖示可隨時開啟主視窗。")

    def test_api_connection(self) -> ConnectionTestResult:
        return self.transcriber.test_connection()

    def apply_config(self, new_cfg: AppConfig) -> None:
        """Persist updated config to config.json and hot-apply all runtime components."""
        new_cfg.validate()
        save_config(new_cfg, self.config_path)
        self.config = new_cfg
        self.feedback.enabled = new_cfg.sound_feedback
        self.recorder.configure(new_cfg.sample_rate, new_cfg.audio_device)
        self.transcriber.update_config(new_cfg)
        self.hotkey_listener.update_hotkey(new_cfg.hotkey_vk)
        self.tray.set_hotkey_info(new_cfg.hotkey_label, new_cfg.trigger_mode)
        logger.info(
            "Applied config (model=%s, hotkey=%s, mode=%s, mic=%r)",
            new_cfg.model,
            new_cfg.hotkey_label,
            new_cfg.trigger_mode,
            new_cfg.audio_device,
        )

    def open_config_file(self) -> None:
        try:
            if not self.config_path.exists():
                load_config(self.config_path, create_if_missing=True)
            os.startfile(str(self.config_path))
        except Exception as exc:
            logger.exception("Failed to open config file")
            self._notify_error(f"無法開啟設定檔：{exc}")

    def open_log_file(self) -> None:
        try:
            log_path = get_log_file_path()
            if log_path.exists():
                os.startfile(str(log_path))
            else:
                self.tray.notify("目前尚未產生記錄檔。")
        except Exception as exc:
            logger.exception("Failed to open log file")
            self._notify_error(f"無法開啟記錄檔：{exc}")

    def reload_config(self) -> None:
        """Hot-reload config.json without restarting the background service."""
        try:
            new_cfg, path = load_config(self.config_path, create_if_missing=True)
        except Exception as exc:
            logger.warning("Config reload failed: %s", exc)
            self._notify_error(f"重新載入設定失敗：{exc}")
            return

        self.config = new_cfg
        self.config_path = path
        self.feedback.enabled = new_cfg.sound_feedback
        self.recorder.configure(new_cfg.sample_rate, new_cfg.audio_device)
        self.transcriber.update_config(new_cfg)
        self.hotkey_listener.update_hotkey(new_cfg.hotkey_vk)
        self.tray.set_hotkey_info(new_cfg.hotkey_label, new_cfg.trigger_mode)
        self.ui.refresh_dashboard()

        mode_label = "點擊切換" if new_cfg.trigger_mode == "toggle" else "按住說話"
        logger.info(
            "Reloaded config (model=%s, hotkey=%s [0x%02X], mode=%s)",
            new_cfg.model,
            new_cfg.hotkey_label,
            new_cfg.hotkey_vk,
            new_cfg.trigger_mode,
        )
        self.tray.notify(
            f"設定已重新載入！熱鍵：{new_cfg.hotkey_label}（{mode_label}），模型：{new_cfg.model}"
        )

    def _set_autostart_from_ui(self, enabled: bool) -> None:
        set_autostart_enabled(enabled)
        self.tray._refresh_visuals()

    def toggle_autostart(self) -> None:
        try:
            new_state = not is_autostart_enabled()
            set_autostart_enabled(new_state)
            self.tray._refresh_visuals()
            self.ui.refresh_dashboard()
            status_text = "已啟用開機自動啟動" if new_state else "已取消開機自動啟動"
            self.tray.notify(status_text)
        except Exception as exc:
            logger.exception("Failed to toggle Windows autostart")
            self._notify_error(f"更新開機自動啟動失敗：{exc}")

    # --- Recording Lifecycle ---

    def _cancel_timers(self) -> None:
        if self._max_record_timer is not None:
            self._max_record_timer.cancel()
            self._max_record_timer = None
        if self._error_reset_timer is not None:
            self._error_reset_timer.cancel()
            self._error_reset_timer = None

    def _set_tray_error_flash(self) -> None:
        if self._error_reset_timer is not None:
            self._error_reset_timer.cancel()
        self.tray.set_state(TrayState.ERROR)

        def _restore() -> None:
            with self._state_lock:
                if self._state == AppState.IDLE:
                    self.tray.set_state(TrayState.IDLE)

        self._error_reset_timer = threading.Timer(3.0, _restore)
        self._error_reset_timer.daemon = True
        self._error_reset_timer.start()

    def _notify_error(self, message: str) -> None:
        self.feedback.play_error()
        self._set_tray_error_flash()
        self.tray.notify(message, title=f"{__app_name__} 錯誤")

    def _on_hotkey_press(self) -> None:
        if self.config.trigger_mode == "toggle":
            with self._state_lock:
                current = self._state
            if current == AppState.IDLE:
                self._start_recording()
            elif current == AppState.RECORDING:
                self._stop_recording_and_transcribe(self.recorder.elapsed_seconds)
            else:
                logger.debug("Ignoring toggle press while transcribing")
        else:
            self._start_recording()

    def _on_hotkey_release(self, hold_duration: float) -> None:
        if self.config.trigger_mode == "hold":
            self._stop_recording_and_transcribe(hold_duration)

    def cancel_recording(self) -> None:
        """Discard the active recording immediately (triggered by Overlay 'X' button)."""
        if self._max_record_timer is not None:
            self._max_record_timer.cancel()
            self._max_record_timer = None

        with self._state_lock:
            if self._state != AppState.RECORDING:
                return
            self._state = AppState.IDLE
            self.recorder.abort()

        self.ui.hide_hud()
        self.ui.notify_app_state("idle")
        self.tray.set_state(TrayState.IDLE)
        self.feedback.play_stop()
        logger.info("Recording cancelled via overlay button")

    def finish_recording(self) -> None:
        """Finish and transcribe the active recording (triggered by Overlay checkmark button)."""
        with self._state_lock:
            if self._state != AppState.RECORDING:
                return
        self._stop_recording_and_transcribe(self.recorder.elapsed_seconds)

    def _start_recording(self) -> None:
        with self._state_lock:
            if self._state != AppState.IDLE:
                logger.debug("Ignoring start request while in state %s", self._state.value)
                return
            self._state = AppState.RECORDING

        self.ui.stop_mic_test_now()
        self.ui.notify_app_state("recording")
        try:
            self.recorder.start()
        except AudioRecorderError as exc:
            with self._state_lock:
                self._state = AppState.IDLE
            self.ui.notify_app_state("idle")
            self.ui.hide_hud()
            self._notify_error(str(exc))
            return

        self.tray.set_state(TrayState.RECORDING)
        if self.config.show_status_hud:
            if self.config.trigger_mode == "toggle":
                hint = f"再按 {self.config.hotkey_label} 結束"
            else:
                hint = f"放開 {self.config.hotkey_label} 結束"
            self.ui.show_recording_overlay(hint=hint, position=self.config.overlay_position)
        self.feedback.play_start()

        # Safety watchdog to auto-stop if user forgets to toggle off or exceeds max duration
        if self._max_record_timer is not None:
            self._max_record_timer.cancel()
        self._max_record_timer = threading.Timer(
            self.config.max_record_seconds,
            self._on_max_duration_reached,
        )
        self._max_record_timer.daemon = True
        self._max_record_timer.start()

    def _on_max_duration_reached(self) -> None:
        logger.warning(
            "Max recording duration (%.1fs) reached; auto-stopping",
            self.config.max_record_seconds,
        )
        if self.config.trigger_mode == "hold":
            self.hotkey_listener.force_release_if_stuck()
        with self._state_lock:
            if self._state != AppState.RECORDING:
                return
        self._stop_recording_and_transcribe(self.config.max_record_seconds)

    def _stop_recording_and_transcribe(self, duration_seconds: float) -> None:
        if self._max_record_timer is not None:
            self._max_record_timer.cancel()
            self._max_record_timer = None

        with self._state_lock:
            if self._state != AppState.RECORDING:
                return
            recording = self.recorder.stop()

            effective_duration = max(
                duration_seconds,
                recording.duration_seconds if recording else 0.0,
            )

            # Discard accidental short taps / double-taps shorter than min_hold_seconds
            if effective_duration < self.config.min_hold_seconds:
                self._state = AppState.IDLE
                logger.debug(
                    "Discarding short recording (%.3fs < %.3fs)",
                    effective_duration,
                    self.config.min_hold_seconds,
                )
                self.ui.hide_hud()
                self.ui.notify_app_state("idle")
                self.tray.set_state(TrayState.IDLE)
                return

            if recording is None or not recording.wav_bytes:
                self._state = AppState.IDLE
                self.ui.hide_hud()
                self.ui.notify_app_state("idle")
                self.tray.set_state(TrayState.IDLE)
                self._notify_error("未錄製到音訊資料，請確認麥克風運作正常。")
                return

            self._state = AppState.TRANSCRIBING

        self.tray.set_state(TrayState.TRANSCRIBING)
        self.ui.notify_app_state("transcribing")
        if self.config.show_status_hud:
            self.ui.show_transcribing_overlay(position=self.config.overlay_position)
        self.feedback.play_stop()

        worker = threading.Thread(
            target=self._process_recording,
            args=(recording,),
            name="GeminiTranscriptionWorker",
            daemon=True,
        )
        worker.start()

    def _process_recording(self, recording: RecordingResult) -> None:
        try:
            text = self.transcriber.transcribe(recording.wav_bytes)
        except TranscriptionError as exc:
            logger.warning("Transcription failed: %s (detail=%s)", exc, exc.detail)
            with self._state_lock:
                self._state = AppState.IDLE
            self.ui.hide_hud()
            self.ui.notify_app_state("idle")
            self._notify_error(str(exc))
            return
        except Exception as exc:
            logger.exception("Unexpected error during transcription")
            with self._state_lock:
                self._state = AppState.IDLE
            self.ui.hide_hud()
            self.ui.notify_app_state("idle")
            self._notify_error(f"語音轉錄發生未預期錯誤：{exc}")
            return

        with self._state_lock:
            self._state = AppState.IDLE
        self.ui.hide_hud()
        self.ui.notify_app_state("idle")
        self.tray.set_state(TrayState.IDLE)

        if not text:
            logger.info("Transcription returned empty text (likely silence)")
            self.tray.notify("未偵測到有效語音內容。")
            return

        delivery_mode = self._deliver_transcript(text)
        try:
            self.history.record(
                text=text,
                duration_seconds=recording.duration_seconds,
                model=self.config.model,
                delivery_mode=delivery_mode,
            )
            self.ui.refresh_dashboard()
        except Exception:
            logger.debug("Failed to record history entry", exc_info=True)

    def _deliver_transcript(self, text: str) -> str:
        """Route transcribed text to Scenario A (direct paste), delayed-render probe, or Scenario B (popup)."""
        if self.config.force_popup_window:
            logger.info("force_popup_window enabled -> routing to Scenario B")
            self.ui.show_result_popup(text)
            return "popup"

        focus = detect_editable_focus()
        if focus.is_editable:
            logger.info("Scenario A (%s): pasting %d chars", focus.reason, len(text))
            try:
                paste_text_and_restore(
                    text,
                    restore_delay_ms=self.config.paste_restore_delay_ms,
                )
                return "paste"
            except Exception as exc:
                logger.exception("Paste failed; falling back to Scenario B popup")
                self._notify_error(f"自動貼上失敗，已改為彈出視窗顯示：{exc}")
                self.ui.show_result_popup(text)
                return "popup"

        if focus.should_probe_paste:
            logger.info(
                "Uncertain focus (%s, proc=%s, class=%s): probing paste via delayed clipboard rendering",
                focus.reason,
                focus.process_name,
                focus.window_class,
            )
            try:
                consumed = try_paste_and_detect_consumption(
                    text,
                    restore_delay_ms=self.config.paste_restore_delay_ms,
                )
            except Exception:
                logger.exception("Delayed-render paste probe failed; falling back to Scenario B popup")
                consumed = False

            if consumed:
                logger.info(
                    "Scenario A-probe (%s): target consumed %d chars from clipboard",
                    focus.reason,
                    len(text),
                )
                return "paste"

            logger.info(
                "Scenario B-probe (%s): clipboard not read by target -> showing floating popup",
                focus.reason,
            )
            self.ui.show_result_popup(text)
            return "popup"

        logger.info("Scenario B (%s): showing floating popup", focus.reason)
        self.ui.show_result_popup(text)
        return "popup"
