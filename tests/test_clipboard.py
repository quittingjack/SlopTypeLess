"""Live Windows clipboard snapshot/restore and delayed-rendering probe tests."""

import threading
import time

from sloptypeless.clipboard import (
    get_clipboard_text,
    restore_clipboard,
    set_clipboard_text,
    snapshot_clipboard,
    try_paste_and_detect_consumption,
)


def test_clipboard_snapshot_and_restore_preserves_original_text():
    # Save whatever the user currently has on the clipboard first so we leave it untouched
    real_user_snapshot = snapshot_clipboard()
    try:
        set_clipboard_text("原始使用者剪貼簿內容 123", exclude_from_history=True)
        snap = snapshot_clipboard()

        seq = set_clipboard_text("暫時貼上的轉錄文字", exclude_from_history=True)
        assert get_clipboard_text() == "暫時貼上的轉錄文字"

        restored = restore_clipboard(snap, expected_seq=seq)
        assert restored is True
        assert get_clipboard_text() == "原始使用者剪貼簿內容 123"
    finally:
        restore_clipboard(real_user_snapshot)


def test_clipboard_restore_skips_when_externally_modified():
    real_user_snapshot = snapshot_clipboard()
    try:
        set_clipboard_text("初始內容", exclude_from_history=True)
        snap = snapshot_clipboard()

        seq = set_clipboard_text("暫時內容", exclude_from_history=True)
        # Simulate user copying something new before restore fires
        set_clipboard_text("使用者新複製的內容", exclude_from_history=True)

        restored = restore_clipboard(snap, expected_seq=seq)
        assert restored is False
        assert get_clipboard_text() == "使用者新複製的內容"
    finally:
        restore_clipboard(real_user_snapshot)


def test_delayed_render_probe_detects_consumption_and_restores_clipboard():
    real_user_snapshot = snapshot_clipboard()
    try:
        set_clipboard_text("原本剪貼簿保留文字", exclude_from_history=True)
        received: list[str | None] = []

        def simulate_target_paste() -> None:
            # Simulate a target process (e.g. Godot TextEdit) reading clipboard on another thread
            def _reader() -> None:
                time.sleep(0.02)
                received.append(get_clipboard_text())

            threading.Thread(target=_reader, daemon=True).start()

        consumed = try_paste_and_detect_consumption(
            "語音輸入進 Godot 回饋框！",
            restore_delay_ms=200,
            pre_check_ms=25,
            send_paste_fn=simulate_target_paste,
        )
        assert consumed is True
        assert received == ["語音輸入進 Godot 回饋框！"]
        assert get_clipboard_text() == "原本剪貼簿保留文字"
    finally:
        restore_clipboard(real_user_snapshot)


def test_delayed_render_probe_returns_false_when_unread_and_restores_clipboard():
    real_user_snapshot = snapshot_clipboard()
    try:
        set_clipboard_text("未讀回退原內容", exclude_from_history=True)
        called = []

        consumed = try_paste_and_detect_consumption(
            "沒有人會讀這段文字",
            restore_delay_ms=100,
            pre_check_ms=20,
            send_paste_fn=lambda: called.append(True),
        )
        assert called == [True]
        assert consumed is False
        assert get_clipboard_text() == "未讀回退原內容"
    finally:
        restore_clipboard(real_user_snapshot)


def test_delayed_render_probe_ignores_pre_paste_clipboard_monitor():
    real_user_snapshot = snapshot_clipboard()
    try:
        set_clipboard_text("監聽器干擾前原內容", exclude_from_history=True)
        paste_called = []

        # Simulate a rogue clipboard monitor reading clipboard 5ms after arming (before Ctrl+V)
        def _rogue_monitor() -> None:
            time.sleep(0.008)
            get_clipboard_text()

        threading.Thread(target=_rogue_monitor, daemon=True).start()

        consumed = try_paste_and_detect_consumption(
            "會被背景監聽搶讀的文字",
            restore_delay_ms=100,
            pre_check_ms=60,
            send_paste_fn=lambda: paste_called.append(True),
        )
        assert consumed is False
        assert paste_called == []
        assert get_clipboard_text() == "監聽器干擾前原內容"
    finally:
        restore_clipboard(real_user_snapshot)
