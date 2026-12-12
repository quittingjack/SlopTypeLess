"""Unit tests for local history and usage statistics store."""

from pathlib import Path

from sloptypeless.history import (
    HistoryStore,
    count_effective_chars,
    format_char_count,
    format_duration_short,
)


def test_formatting_helpers():
    assert count_effective_chars("你好 世界！ API ") == 8
    assert format_duration_short(0) == "0 sec"
    assert format_duration_short(45) == "45 sec"
    assert format_duration_short(21 * 60) == "21 min"
    assert format_duration_short(86 * 60) == "1 hr 26 min"
    assert format_char_count(128) == "128 字"
    assert format_char_count(2900) == "2.9K 字"


def test_history_store_records_persists_and_clears(tmp_path: Path):
    store_path = tmp_path / "history.json"
    store = HistoryStore(store_path)

    store.record(
        text="今天要來測試語音轉文字功能。",
        duration_seconds=4.0,
        model="gemini-transcribe-1",
        delivery_mode="paste",
    )
    store.record(
        text="這是第二段語音測試！",
        duration_seconds=2.5,
        model="gemini-transcribe-1",
        delivery_mode="popup",
    )

    stats, entries = store.get_snapshot()
    assert stats.total_sessions == 2
    assert abs(stats.total_audio_seconds - 6.5) < 1e-6
    assert stats.total_characters == count_effective_chars("今天要來測試語音轉文字功能。") + count_effective_chars("這是第二段語音測試！")
    assert stats.chars_per_minute > 0
    assert stats.estimated_saved_seconds > 0
    assert len(entries) == 2
    assert entries[0].text == "這是第二段語音測試！"

    # Reload from disk
    reloaded = HistoryStore(store_path)
    stats2, entries2 = reloaded.get_snapshot()
    assert stats2.total_sessions == 2
    assert len(entries2) == 2

    # Clearing history preserves cumulative lifetime stats
    reloaded.clear_entries()
    stats3, entries3 = reloaded.get_snapshot()
    assert stats3.total_sessions == 2
    assert len(entries3) == 0
