"""Unit tests for WAV encoding helper."""

import io
import wave
import numpy as np

from sloptypeless.audio import (
    encode_pcm16_to_wav,
    list_input_devices,
    resample_pcm16,
)


def test_encode_pcm16_to_wav_produces_valid_riff():
    samples = np.zeros(16000, dtype=np.int16)
    samples[100] = 12345
    wav_bytes = encode_pcm16_to_wav(samples, sample_rate=16000, channels=1)
    assert wav_bytes[:4] == b"RIFF"

    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.getnframes() == 16000


def test_resample_pcm16_downsamples_48k_to_16k():
    src = np.linspace(-10000, 10000, num=48000, dtype=np.int16)
    dst = resample_pcm16(src, src_rate=48000, dst_rate=16000)
    assert dst.dtype == np.int16
    assert len(dst) == 16000


def test_list_input_devices_returns_clean_unique_names():
    devs = list_input_devices()
    names = [d.name.lower() for d in devs]
    assert len(names) == len(set(names))


def test_audio_recorder_default_device_start_and_stop():
    import time
    from sloptypeless.audio import AudioRecorder

    rec = AudioRecorder(sample_rate=16000, device=None)
    rec.start()
    time.sleep(0.15)
    result = rec.stop()
    assert result is not None
    assert result.sample_rate == 16000
    assert result.wav_bytes[:4] == b"RIFF"
