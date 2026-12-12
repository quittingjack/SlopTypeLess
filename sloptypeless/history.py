"""Local usage statistics and recent transcription history persistence."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import json
import logging
from pathlib import Path
import threading
from typing import Optional
import uuid

from .logging_setup import get_app_data_dir

logger = logging.getLogger(__name__)

MAX_HISTORY_ENTRIES = 200
BASELINE_TYPING_CPM = 45.0  # Assumed manual typing speed (chars/min) for time-saved estimate


@dataclass
class HistoryEntry:
    id: str
    timestamp: str
    text: str
    duration_seconds: float
    char_count: int
    model: str
    delivery_mode: str  # "paste" | "popup"


@dataclass
class UsageStats:
    total_sessions: int = 0
    total_audio_seconds: float = 0.0
    total_characters: int = 0

    @property
    def chars_per_minute(self) -> float:
        if self.total_audio_seconds <= 1.0 or self.total_characters <= 0:
            return 0.0
        return self.total_characters / (self.total_audio_seconds / 60.0)

    @property
    def estimated_saved_seconds(self) -> float:
        if self.total_characters <= 0:
            return 0.0
        manual_seconds = (self.total_characters / BASELINE_TYPING_CPM) * 60.0
        return max(0.0, manual_seconds - self.total_audio_seconds)


def count_effective_chars(text: str) -> int:
    """Count meaningful characters (excluding whitespace) for dictation statistics."""
    return sum(1 for ch in text if not ch.isspace())


def format_duration_short(seconds: float) -> str:
    """Format seconds into a compact human-readable string like Typeless ('21 min', '1 hr 26 min')."""
    total_sec = max(0, int(round(seconds)))
    if total_sec < 60:
        return f"{total_sec} sec"
    total_min = total_sec // 60
    if total_min < 60:
        return f"{total_min} min"
    hours, mins = divmod(total_min, 60)
    if mins == 0:
        return f"{hours} hr"
    return f"{hours} hr {mins} min"


def format_char_count(count: int) -> str:
    """Format character count compactly ('128 字' or '2.9K 字')."""
    if count >= 10000:
        return f"{count / 1000.0:.1f}K 字"
    if count >= 1000:
        return f"{count / 1000.0:.1f}K 字"
    return f"{count} 字"


class HistoryStore:
    """Thread-safe local JSON store for dictation history and cumulative usage statistics."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = path or (get_app_data_dir() / "history.json")
        self._lock = threading.Lock()
        self._stats = UsageStats()
        self._entries: list[HistoryEntry] = []
        self._load()

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            stats_raw = raw.get("stats", {})
            if isinstance(stats_raw, dict):
                self._stats = UsageStats(
                    total_sessions=int(stats_raw.get("total_sessions", 0)),
                    total_audio_seconds=float(stats_raw.get("total_audio_seconds", 0.0)),
                    total_characters=int(stats_raw.get("total_characters", 0)),
                )
            entries_raw = raw.get("entries", [])
            if isinstance(entries_raw, list):
                loaded: list[HistoryEntry] = []
                for item in entries_raw[:MAX_HISTORY_ENTRIES]:
                    if isinstance(item, dict) and isinstance(item.get("text"), str):
                        loaded.append(
                            HistoryEntry(
                                id=str(item.get("id") or uuid.uuid4().hex[:8]),
                                timestamp=str(item.get("timestamp", "")),
                                text=item["text"],
                                duration_seconds=float(item.get("duration_seconds", 0.0)),
                                char_count=int(item.get("char_count", count_effective_chars(item["text"]))),
                                model=str(item.get("model", "")),
                                delivery_mode=str(item.get("delivery_mode", "paste")),
                            )
                        )
                self._entries = loaded
        except Exception as exc:
            logger.warning("Failed to load history store from %s: %s", self._path, exc)

    def _save_locked(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "stats": asdict(self._stats),
                "entries": [asdict(e) for e in self._entries[:MAX_HISTORY_ENTRIES]],
            }
            self._path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("Failed to persist history store: %s", exc)

    def record(
        self,
        *,
        text: str,
        duration_seconds: float,
        model: str,
        delivery_mode: str,
    ) -> HistoryEntry:
        """Record a completed transcription into history and update cumulative statistics."""
        chars = count_effective_chars(text)
        entry = HistoryEntry(
            id=uuid.uuid4().hex[:10],
            timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            text=text,
            duration_seconds=max(0.0, float(duration_seconds)),
            char_count=chars,
            model=model,
            delivery_mode=delivery_mode,
        )
        with self._lock:
            self._stats.total_sessions += 1
            self._stats.total_audio_seconds += entry.duration_seconds
            self._stats.total_characters += chars
            self._entries.insert(0, entry)
            if len(self._entries) > MAX_HISTORY_ENTRIES:
                self._entries = self._entries[:MAX_HISTORY_ENTRIES]
            self._save_locked()
        return entry

    def get_snapshot(self) -> tuple[UsageStats, list[HistoryEntry]]:
        with self._lock:
            stats_copy = UsageStats(
                total_sessions=self._stats.total_sessions,
                total_audio_seconds=self._stats.total_audio_seconds,
                total_characters=self._stats.total_characters,
            )
            return stats_copy, list(self._entries)

    def delete_entry(self, entry_id: str) -> None:
        with self._lock:
            self._entries = [e for e in self._entries if e.id != entry_id]
            self._save_locked()

    def clear_entries(self) -> None:
        with self._lock:
            self._entries = []
            self._save_locked()

    def reset_stats(self) -> None:
        with self._lock:
            self._stats = UsageStats()
            self._save_locked()
