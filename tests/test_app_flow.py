"""State-machine flow tests for SlopTypeLessApp (toggle mode & hold mode)."""

from pathlib import Path
from unittest.mock import MagicMock

from sloptypeless.app import AppState, SlopTypeLessApp
from sloptypeless.audio import RecordingResult
from sloptypeless.config import AppConfig
from sloptypeless.focus import FocusInfo


def _make_mocked_app(tmp_path: Path, trigger_mode: str = "toggle") -> SlopTypeLessApp:
    cfg = AppConfig(
        gemini_api_key="dummy-key",
        trigger_mode=trigger_mode,
        min_hold_seconds=0.4,
        show_status_hud=True,
        overlay_position="top",
        sound_feedback=False,
    )
    app = SlopTypeLessApp.__new__(SlopTypeLessApp)
    app.config = cfg
    app.config_path = tmp_path / "config.json"
    app._state = AppState.IDLE
    app._state_lock = __import__("threading").Lock()
    app._max_record_timer = None
    app._error_reset_timer = None
    app._shutting_down = False

    app.feedback = MagicMock()
    app.recorder = MagicMock()
    app.recorder.elapsed_seconds = 1.5
    app.recorder.stop.return_value = RecordingResult(
        wav_bytes=b"RIFF....",
        duration_seconds=1.5,
        rms_level=0.1,
        peak_level=0.3,
        sample_rate=16000,
    )
    app.transcriber = MagicMock()
    app.transcriber.transcribe.return_value = "測試轉錄文字。"
    app.ui = MagicMock()
    app.tray = MagicMock()
    app.hotkey_listener = MagicMock()
    return app


def test_toggle_mode_press_starts_overlay_second_press_stops(tmp_path: Path):
    app = _make_mocked_app(tmp_path, trigger_mode="toggle")

    # 1st press: start recording & display top overlay
    app._on_hotkey_press()
    assert app._state == AppState.RECORDING
    app.recorder.start.assert_called_once()
    app.ui.show_recording_overlay.assert_called_once_with(
        hint="再按 Right Alt 結束",
        position="top",
    )

    # Key release after 1st press MUST NOT stop recording in toggle mode
    app._on_hotkey_release(0.12)
    assert app._state == AppState.RECORDING
    app.recorder.stop.assert_not_called()

    # 2nd press: stop recording, switch overlay to transcribing
    app._on_hotkey_press()
    app.recorder.stop.assert_called_once()
    app.ui.show_transcribing_overlay.assert_called_once_with(position="top")


def test_overlay_cancel_and_confirm_buttons(tmp_path: Path):
    app = _make_mocked_app(tmp_path, trigger_mode="toggle")
    app._on_hotkey_press()
    assert app._state == AppState.RECORDING

    # Clicking 'X' cancels recording cleanly without transcribing
    app.cancel_recording()
    assert app._state == AppState.IDLE
    app.recorder.abort.assert_called_once()
    app.ui.hide_hud.assert_called()
    app.ui.show_transcribing_overlay.assert_not_called()

    # Clicking checkmark finishes recording and triggers transcription
    app._on_hotkey_press()
    assert app._state == AppState.RECORDING
    app.finish_recording()
    app.ui.show_transcribing_overlay.assert_called_once_with(position="top")


def test_toggle_mode_discards_accidental_quick_double_tap(tmp_path: Path):
    app = _make_mocked_app(tmp_path, trigger_mode="toggle")
    app.recorder.elapsed_seconds = 0.15
    app.recorder.stop.return_value = RecordingResult(
        wav_bytes=b"RIFF",
        duration_seconds=0.15,
        rms_level=0.01,
        peak_level=0.02,
        sample_rate=16000,
    )

    app._on_hotkey_press()
    assert app._state == AppState.RECORDING

    app._on_hotkey_press()
    assert app._state == AppState.IDLE
    app.ui.hide_hud.assert_called()
    app.ui.show_transcribing_overlay.assert_not_called()


def test_delivery_routing_scenario_a_and_b(tmp_path: Path, monkeypatch):
    app = _make_mocked_app(tmp_path, trigger_mode="toggle")
    pasted = []

    monkeypatch.setattr(
        "sloptypeless.app.paste_text_and_restore",
        lambda text, restore_delay_ms=200: pasted.append(text),
    )

    # Scenario A: editable focus -> paste directly
    monkeypatch.setattr(
        "sloptypeless.app.detect_editable_focus",
        lambda: FocusInfo(is_editable=True, reason="uia_edit"),
    )
    app._deliver_transcript("直接輸入到文字框")
    assert pasted == ["直接輸入到文字框"]
    app.ui.show_result_popup.assert_not_called()

    # Scenario B: non-editable focus -> floating always-on-top popup
    monkeypatch.setattr(
        "sloptypeless.app.detect_editable_focus",
        lambda: FocusInfo(is_editable=False, reason="desktop_shell:Progman"),
    )
    app._deliver_transcript("顯示於懸浮視窗")
    app.ui.show_result_popup.assert_called_once_with("顯示於懸浮視窗")


def test_delivery_routing_uncertain_focus_probes_paste_and_falls_back(tmp_path: Path, monkeypatch):
    app = _make_mocked_app(tmp_path, trigger_mode="toggle")
    probed = []

    monkeypatch.setattr(
        "sloptypeless.app.detect_editable_focus",
        lambda: FocusInfo(
            is_editable=False,
            should_probe_paste=True,
            reason="no_editable_focus_detected",
            process_name="Godot_v4.7.2-stable_win64.exe",
            window_class="Engine",
        ),
    )

    # Probe consumed -> silent paste, no popup
    monkeypatch.setattr(
        "sloptypeless.app.try_paste_and_detect_consumption",
        lambda text, restore_delay_ms=200: (probed.append(text), True)[1],
    )
    mode = app._deliver_transcript("進到 Godot 回饋框")
    assert mode == "paste"
    assert probed == ["進到 Godot 回饋框"]
    app.ui.show_result_popup.assert_not_called()

    # Probe unread -> fall back to Scenario B popup
    monkeypatch.setattr(
        "sloptypeless.app.try_paste_and_detect_consumption",
        lambda text, restore_delay_ms=200: False,
    )
    mode = app._deliver_transcript("遊戲裡沒點輸入框")
    assert mode == "popup"
    app.ui.show_result_popup.assert_called_once_with("遊戲裡沒點輸入框")
