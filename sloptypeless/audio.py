"""Low-latency microphone audio recording, device discovery, resampling, and WAV encoding."""

from __future__ import annotations

from dataclasses import dataclass
import io
import logging
import threading
import time
from typing import Optional, Union
import wave

import numpy as np
import sounddevice as sd

logger = logging.getLogger(__name__)


class AudioRecorderError(RuntimeError):
    """Raised when the microphone cannot be opened or fails during capture."""


@dataclass
class AudioDeviceInfo:
    """Human-friendly metadata for an available Windows microphone input device."""

    index: int
    name: str
    host_api: str
    default_samplerate: int
    is_default: bool = False


@dataclass
class RecordingResult:
    """Captured audio payload and basic diagnostic metrics."""

    wav_bytes: bytes
    duration_seconds: float
    rms_level: float
    peak_level: float
    sample_rate: int


def resample_pcm16(pcm: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Linearly resample 1D int16 PCM audio from src_rate to dst_rate."""
    arr = np.asarray(pcm, dtype=np.int16).reshape(-1)
    if src_rate == dst_rate or arr.size == 0 or src_rate <= 0 or dst_rate <= 0:
        return arr
    new_len = max(1, int(round(arr.size * (dst_rate / float(src_rate)))))
    old_x = np.linspace(0.0, 1.0, num=arr.size, endpoint=False)
    new_x = np.linspace(0.0, 1.0, num=new_len, endpoint=False)
    resampled = np.interp(new_x, old_x, arr.astype(np.float32))
    return np.clip(np.round(resampled), -32768, 32767).astype(np.int16)


def encode_pcm16_to_wav(pcm: np.ndarray, sample_rate: int, channels: int = 1) -> bytes:
    """Encode a 1D or 2D int16 numpy array into standard RIFF WAV bytes in memory."""
    arr = np.asarray(pcm, dtype=np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(arr.tobytes())
    return buf.getvalue()


def list_input_devices() -> list[AudioDeviceInfo]:
    """List physical Windows microphone devices cleanly without host-API duplicates.

    Prefers Windows WASAPI (which preserves full untruncated device names), falling
    back to MME or all host APIs if WASAPI has no input devices.
    """
    try:
        hostapis = list(sd.query_hostapis())
        devices = list(sd.query_devices())
    except Exception as exc:
        logger.warning("Failed to query audio devices: %s", exc)
        return []

    def _collect_for_api(api_keyword: Optional[str]) -> list[AudioDeviceInfo]:
        results: list[AudioDeviceInfo] = []
        seen_names: set[str] = set()
        for idx, dev in enumerate(devices):
            if int(dev.get("max_input_channels", 0)) <= 0:
                continue
            api_idx = int(dev.get("hostapi", -1))
            if api_idx < 0 or api_idx >= len(hostapis):
                continue
            api_info = hostapis[api_idx]
            api_name = str(api_info.get("name", ""))
            if api_keyword and api_keyword.lower() not in api_name.lower():
                continue

            name = str(dev.get("name", "")).strip()
            if not name:
                continue
            # Skip generic Windows sound mapper alias when real devices exist
            if "sound mapper" in name.lower() or "音效對應表" in name:
                continue
            key = name.lower()
            if key in seen_names:
                continue
            seen_names.add(key)

            is_default = int(api_info.get("default_input_device", -1)) == idx
            results.append(
                AudioDeviceInfo(
                    index=idx,
                    name=name,
                    host_api=api_name,
                    default_samplerate=int(round(float(dev.get("default_samplerate", 16000)))),
                    is_default=is_default,
                )
            )
        return results

    wasapi_devs = _collect_for_api("WASAPI")
    if wasapi_devs:
        return wasapi_devs
    mme_devs = _collect_for_api("MME")
    if mme_devs:
        return mme_devs
    return _collect_for_api(None)


def resolve_input_device_index(device_spec: Optional[Union[int, str]]) -> Optional[int]:
    """Resolve a configured device (None, index, or name) to a valid PortAudio index."""
    if device_spec is None:
        return None
    if isinstance(device_spec, int):
        return device_spec

    target = str(device_spec).strip()
    if not target:
        return None

    # Allow numeric string index
    if target.isdigit():
        return int(target)

    # First search clean WASAPI/preferred list by exact name
    preferred = list_input_devices()
    for dev in preferred:
        if dev.name.lower() == target.lower():
            return dev.index
    for dev in preferred:
        if target.lower() in dev.name.lower() or dev.name.lower() in target.lower():
            return dev.index

    # Fallback: search all PortAudio input devices
    try:
        for idx, dev in enumerate(sd.query_devices()):
            if int(dev.get("max_input_channels", 0)) > 0:
                if target.lower() in str(dev.get("name", "")).lower():
                    return idx
    except Exception:
        pass
    return None


def _open_input_stream_with_fallback(
    device_index: Optional[int],
    desired_rate: int,
    callback,
) -> tuple[sd.InputStream, int]:
    """Open an InputStream at desired_rate, falling back to device native rate if required."""
    try:
        stream = sd.InputStream(
            samplerate=desired_rate,
            channels=1,
            dtype="int16",
            device=device_index,
            callback=callback,
        )
        stream.start()
        return stream, desired_rate
    except Exception as first_exc:
        # WASAPI devices often require their native shared-mode rate (e.g. 48000 / 44100 Hz)
        try:
            dev_info = sd.query_devices(device_index, kind="input")
            native_rate = int(round(float(dev_info.get("default_samplerate", 48000))))
            if native_rate > 0 and native_rate != desired_rate:
                logger.info(
                    "Device %r rejected %d Hz; falling back to native %d Hz",
                    device_index,
                    desired_rate,
                    native_rate,
                )
                stream = sd.InputStream(
                    samplerate=native_rate,
                    channels=1,
                    dtype="int16",
                    device=device_index,
                    callback=callback,
                )
                stream.start()
                return stream, native_rate
        except Exception:
            pass
        raise first_exc


class AudioRecorder:
    """Thread-safe audio recorder backed by PortAudio (sounddevice)."""

    def __init__(
        self,
        sample_rate: int = 16000,
        device: Optional[Union[int, str]] = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.device = device
        self._lock = threading.Lock()
        self._chunks: list[np.ndarray] = []
        self._stream: Optional[sd.InputStream] = None
        self._capture_rate: int = sample_rate
        self._started_at: float = 0.0
        self._recording = False
        self._current_level: float = 0.0

    def configure(self, sample_rate: int, device: Optional[Union[int, str]]) -> None:
        with self._lock:
            self.sample_rate = sample_rate
            self.device = device

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._recording

    @property
    def current_level(self) -> float:
        """Return live normalized microphone volume in [0.0, 1.0] for UI visualizer."""
        with self._lock:
            return self._current_level if self._recording else 0.0

    @property
    def elapsed_seconds(self) -> float:
        """Return current recording duration in seconds while active."""
        with self._lock:
            if not self._recording:
                return 0.0
            return max(0.0, time.monotonic() - self._started_at)

    def _audio_callback(self, indata: np.ndarray, frames: int, time_info, status) -> None:
        if status:
            logger.debug("Audio input status: %s", status)
        float_chunk = indata.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(float_chunk ** 2))) if float_chunk.size else 0.0
        level = min(1.0, rms * 7.5)
        with self._lock:
            if self._recording:
                self._chunks.append(indata.copy())
                self._current_level = self._current_level * 0.45 + level * 0.55

    def start(self) -> None:
        """Open the input stream and begin capturing audio."""
        with self._lock:
            if self._recording:
                return
            self._chunks = []
            desired_rate = self.sample_rate
            device_spec = self.device

        resolved_idx = resolve_input_device_index(device_spec)
        if device_spec is not None and resolved_idx is None:
            logger.warning(
                "Configured microphone %r not found; falling back to Windows default",
                device_spec,
            )

        try:
            if resolved_idx is None:
                raw_default = sd.default.device
                default_in = (
                    raw_default[0]
                    if hasattr(raw_default, "__getitem__")
                    else raw_default
                )
                if default_in is None or (isinstance(default_in, int) and default_in < 0):
                    raise AudioRecorderError("找不到預設麥克風輸入裝置，請檢查 Windows 音效設定。")

            stream, capture_rate = _open_input_stream_with_fallback(
                device_index=resolved_idx,
                desired_rate=desired_rate,
                callback=self._audio_callback,
            )
        except AudioRecorderError:
            raise
        except Exception as exc:
            logger.exception("Failed to start audio capture")
            raise AudioRecorderError(
                f"無法開啟麥克風錄音（請確認麥克風已連接且具備存取權限）：{exc}"
            ) from exc

        with self._lock:
            self._stream = stream
            self._capture_rate = capture_rate
            self._started_at = time.monotonic()
            self._current_level = 0.0
            self._recording = True
        logger.debug(
            "Audio recording started (capture_rate=%d, target_rate=%d, device=%r -> idx=%r)",
            capture_rate,
            desired_rate,
            device_spec,
            resolved_idx,
        )

    def stop(self) -> Optional[RecordingResult]:
        """Stop capturing, release the microphone, and return 16kHz WAV bytes."""
        with self._lock:
            if not self._recording:
                return None
            self._recording = False
            self._current_level = 0.0
            stream = self._stream
            self._stream = None
            started_at = self._started_at
            capture_rate = self._capture_rate
            target_rate = self.sample_rate

        if stream is not None:
            try:
                stream.stop()
            except Exception as exc:
                logger.warning("Error stopping audio stream: %s", exc)
            try:
                stream.close()
            except Exception as exc:
                logger.warning("Error closing audio stream: %s", exc)

        elapsed = max(0.0, time.monotonic() - started_at)
        with self._lock:
            chunks = self._chunks
            self._chunks = []

        if not chunks:
            return RecordingResult(
                wav_bytes=b"",
                duration_seconds=elapsed,
                rms_level=0.0,
                peak_level=0.0,
                sample_rate=target_rate,
            )

        pcm = np.concatenate(chunks, axis=0).reshape(-1)
        actual_duration = len(pcm) / float(capture_rate) if capture_rate > 0 else elapsed
        if capture_rate != target_rate:
            pcm = resample_pcm16(pcm, src_rate=capture_rate, dst_rate=target_rate)

        float_samples = pcm.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(float_samples ** 2))) if len(float_samples) else 0.0
        peak = float(np.max(np.abs(float_samples))) if len(float_samples) else 0.0
        wav_bytes = encode_pcm16_to_wav(pcm, sample_rate=target_rate, channels=1)

        logger.debug(
            "Audio recording stopped (duration=%.2fs, bytes=%d, rms=%.4f, peak=%.4f)",
            actual_duration,
            len(wav_bytes),
            rms,
            peak,
        )
        return RecordingResult(
            wav_bytes=wav_bytes,
            duration_seconds=max(elapsed, actual_duration),
            rms_level=rms,
            peak_level=peak,
            sample_rate=target_rate,
        )

    def abort(self) -> None:
        """Stop and discard any active recording safely."""
        try:
            self.stop()
        except Exception:
            logger.debug("Ignoring error during audio abort", exc_info=True)


class MicLevelMonitor:
    """Lightweight temporary microphone monitor for live volume testing in the UI."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stream: Optional[sd.InputStream] = None
        self._level: float = 0.0
        self._running = False

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def level(self) -> float:
        with self._lock:
            return self._level if self._running else 0.0

    def _cb(self, indata: np.ndarray, frames: int, time_info, status) -> None:
        float_chunk = indata.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(float_chunk ** 2))) if float_chunk.size else 0.0
        lvl = min(1.0, rms * 8.0)
        with self._lock:
            if self._running:
                self._level = self._level * 0.4 + lvl * 0.6

    def start(self, device: Optional[Union[int, str]] = None) -> None:
        self.stop()
        resolved_idx = resolve_input_device_index(device)
        try:
            stream, _rate = _open_input_stream_with_fallback(
                device_index=resolved_idx,
                desired_rate=16000,
                callback=self._cb,
            )
        except Exception as exc:
            raise AudioRecorderError(f"無法開啟麥克風測試：{exc}") from exc

        with self._lock:
            self._stream = stream
            self._level = 0.0
            self._running = True

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._level = 0.0
            stream = self._stream
            self._stream = None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
