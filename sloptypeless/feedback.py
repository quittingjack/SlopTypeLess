"""Subtle, non-blocking synthesized audio feedback chimes using winsound."""

from __future__ import annotations

import io
import logging
import math
import struct
import wave
import winsound

logger = logging.getLogger(__name__)


def _synthesize_tone_wav(
    notes: list[tuple[float, float]],
    sample_rate: int = 22050,
    volume: float = 0.14,
) -> bytes:
    """Synthesize a soft multi-note sine chime into an in-memory WAV buffer."""
    frames = bytearray()
    for freq_hz, duration_s in notes:
        total_samples = max(1, int(sample_rate * duration_s))
        fade_samples = max(1, min(total_samples // 4, int(sample_rate * 0.008)))
        for i in range(total_samples):
            # Smooth fade-in and fade-out to avoid audible clicks
            env = 1.0
            if i < fade_samples:
                env = i / fade_samples
            elif i >= total_samples - fade_samples:
                env = (total_samples - 1 - i) / fade_samples

            sample = math.sin(2.0 * math.pi * freq_hz * (i / sample_rate))
            pcm = int(max(-1.0, min(1.0, sample * volume * env)) * 32767)
            frames.extend(struct.pack("<h", pcm))

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return buf.getvalue()


class SoundFeedback:
    """Plays whisper-soft, asynchronous start/stop/error notification chimes."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self._start_wav = _synthesize_tone_wav([(587.33, 0.045), (783.99, 0.055)], volume=0.12)
        self._stop_wav = _synthesize_tone_wav([(783.99, 0.040), (523.25, 0.055)], volume=0.10)
        self._error_wav = _synthesize_tone_wav([(330.0, 0.07), (261.63, 0.11)], volume=0.14)

    def _play(self, wav_data: bytes) -> None:
        if not self.enabled:
            return
        try:
            flags = winsound.SND_MEMORY | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            winsound.PlaySound(wav_data, flags)
        except Exception as exc:
            logger.debug("Sound playback skipped: %s", exc)

    def play_start(self) -> None:
        self._play(self._start_wav)

    def play_stop(self) -> None:
        self._play(self._stop_wav)

    def play_error(self) -> None:
        self._play(self._error_wav)
