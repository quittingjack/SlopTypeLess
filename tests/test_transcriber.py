"""Unit tests for GeminiTranscriber request routing, parsing, fallbacks, and error handling."""

import pytest

from sloptypeless.config import AppConfig
from sloptypeless.transcriber import (
    GeminiTranscriber,
    TranscriptionError,
    clean_transcript_text,
    extract_text_from_generate_content_response,
    extract_text_from_interactions_response,
)


def test_clean_transcript_text():
    assert clean_transcript_text("  你好，這是測試。  ") == "你好，這是測試。"
    assert clean_transcript_text('"這是一段文字"') == "這是一段文字"
    assert clean_transcript_text("```\n使用 Python 與 Docker 部署。\n```") == "使用 Python 與 Docker 部署。"
    assert clean_transcript_text("") == ""


def test_extract_text_from_interactions_steps_and_outputs():
    steps_resp = {
        "status": "completed",
        "steps": [
            {"type": "user_input", "content": [{"type": "audio"}]},
            {"type": "thought", "content": [{"type": "text", "text": "internal"}]},
            {
                "type": "model_output",
                "content": [
                    {"type": "text", "text": "今天要用 "},
                    {"type": "text", "text": "Gemini API 測試。"},
                ],
            },
        ],
    }
    assert extract_text_from_interactions_response(steps_resp) == "今天要用 Gemini API 測試。"

    outputs_resp = {
        "outputs": [{"type": "text", "text": "直接輸出結果。"}]
    }
    assert extract_text_from_interactions_response(outputs_resp) == "直接輸出結果。"


def test_extract_text_from_generate_content_skips_thought():
    resp = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"thought": True, "text": "thinking..."},
                        {"text": "這是一段順稿後的繁體中文。"},
                    ]
                }
            }
        ]
    }
    assert extract_text_from_generate_content_response(resp) == "這是一段順稿後的繁體中文。"


def test_transcribe_uses_interactions_for_transcribe_model():
    calls = []

    def fake_post(url, payload, headers, timeout):
        calls.append((url, payload, headers))
        return {
            "steps": [
                {"type": "model_output", "content": [{"type": "text", "text": "測試成功！"}]}
            ]
        }

    cfg = AppConfig(gemini_api_key="test-key", model="gemini-transcribe-1")
    t = GeminiTranscriber(cfg, http_post=fake_post)
    result = t.transcribe(b"RIFF....")

    assert result == "測試成功！"
    assert len(calls) == 1
    url, payload, headers = calls[0]
    assert url.endswith("/v1beta/interactions")
    assert payload["model"] == "gemini-transcribe-1"
    assert payload["generation_config"]["transcription_config"]["mode"] == "smart"
    assert headers["x-goog-api-key"] == "test-key"


def test_transcribe_retries_without_system_instruction_on_400():
    calls = []

    def fake_post(url, payload, headers, timeout):
        calls.append((url, payload))
        if len(calls) == 1:
            raise TranscriptionError("bad request", status_code=400, detail="system_instruction not supported")
        return {"output_text": "重試後成功。"}

    cfg = AppConfig(gemini_api_key="test-key", model="gemini-3.5-flash", api_mode="interactions")
    t = GeminiTranscriber(cfg, http_post=fake_post)
    assert t.transcribe(b"RIFF....") == "重試後成功。"
    assert len(calls) == 2
    assert "system_instruction" in calls[0][1]
    assert "system_instruction" not in calls[1][1]


def test_transcribe_falls_back_to_generate_content_on_404():
    calls = []

    def fake_post(url, payload, headers, timeout):
        calls.append(url)
        if url.endswith("/interactions"):
            raise TranscriptionError("not found", status_code=404, detail="not found")
        return {"candidates": [{"content": {"parts": [{"text": "Fallback OK"}]}}]}

    cfg = AppConfig(gemini_api_key="test-key", model="gemini-transcribe-1", api_mode="auto")
    t = GeminiTranscriber(cfg, http_post=fake_post)
    assert t.transcribe(b"RIFF....") == "Fallback OK"
    assert calls[0].endswith("/interactions")
    assert ":generateContent" in calls[1]


def test_transcribe_uses_generate_content_for_general_models():
    calls = []

    def fake_post(url, payload, headers, timeout):
        calls.append((url, payload))
        return {"candidates": [{"content": {"parts": [{"text": "Flash 轉錄完成。"}]}}]}

    cfg = AppConfig(gemini_api_key="test-key", model="gemini-2.5-flash")
    t = GeminiTranscriber(cfg, http_post=fake_post)
    assert t.transcribe(b"RIFF....") == "Flash 轉錄完成。"
    assert len(calls) == 1
    assert "/models/gemini-2.5-flash:generateContent" in calls[0][0]


def test_transcribe_missing_api_key_raises(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    cfg = AppConfig(gemini_api_key="")
    t = GeminiTranscriber(cfg)
    with pytest.raises(TranscriptionError, match="API Key"):
        t.transcribe(b"RIFF....")


def test_connection_check_variants(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    # Missing key
    t_missing = GeminiTranscriber(AppConfig(gemini_api_key=""))
    res = t_missing.test_connection()
    assert res.ok is False
    assert res.status == "missing_key"

    # Connected directly
    t_ok = GeminiTranscriber(
        AppConfig(gemini_api_key="valid-key", model="gemini-transcribe-1"),
        http_get=lambda url, headers, timeout: {"name": "models/gemini-transcribe-1"},
    )
    res_ok = t_ok.test_connection()
    assert res_ok.ok is True
    assert res_ok.status == "connected"

    # Model 404, but API key valid on /models?pageSize=1
    def fake_get_404_then_ok(url, headers, timeout):
        if "pageSize=1" in url:
            return {"models": [{"name": "models/gemini-2.5-flash"}]}
        raise TranscriptionError("not found", status_code=404)

    t_warn = GeminiTranscriber(
        AppConfig(gemini_api_key="valid-key", model="custom-preview-model"),
        http_get=fake_get_404_then_ok,
    )
    res_warn = t_warn.test_connection()
    assert res_warn.ok is True
    assert res_warn.status == "warning"

    # Invalid API key (401)
    def fake_get_401(url, headers, timeout):
        raise TranscriptionError("API Key 無效", status_code=401)

    t_err = GeminiTranscriber(
        AppConfig(gemini_api_key="bad-key"),
        http_get=fake_get_401,
    )
    res_err = t_err.test_connection()
    assert res_err.ok is False
    assert res_err.status == "error"


def test_classify_http_402_array_error_body():
    from sloptypeless.transcriber import _classify_http_error

    raw = '[{"error": {"code": 402, "message": "Your prepayment credits are depleted."}}]'
    err = _classify_http_error(402, raw, "gemini-transcribe-1")
    assert err.status_code == 402
    assert "HTTP 402" in str(err)
    assert err.detail == "Your prepayment credits are depleted."


def test_developer_instruction_not_enabled_retries_cleanly():
    # 1. Dedicated transcribe model omits system_instruction up front (1-shot, zero extra round-trip)
    tcalls = []

    def fake_transcribe(url, payload, headers, timeout):
        tcalls.append(payload)
        return {"output_text": "一次請求即完成轉錄。"}

    t0 = GeminiTranscriber(
        AppConfig(gemini_api_key="k", model="gemini-transcribe-1"),
        http_post=fake_transcribe,
    )
    assert t0.transcribe(b"RIFF....") == "一次請求即完成轉錄。"
    assert len(tcalls) == 1
    assert "system_instruction" not in tcalls[0]

    # 2. Interactions API model that unexpectedly rejects Developer instruction -> retries cleanly
    icalls = []

    def fake_interactions(url, payload, headers, timeout):
        icalls.append(payload)
        if len(icalls) == 1:
            raise TranscriptionError(
                "bad request",
                status_code=400,
                detail="Developer instruction is not enabled for this model",
            )
        return {"output_text": "已成功繞過 Developer instruction 限制。"}

    t1 = GeminiTranscriber(
        AppConfig(gemini_api_key="k", model="custom-asr-model", api_mode="interactions"),
        http_post=fake_interactions,
    )
    assert t1.transcribe(b"RIFF....") == "已成功繞過 Developer instruction 限制。"
    assert "system_instruction" in icalls[0]
    assert "system_instruction" not in icalls[1]

    # 3. generateContent API (e.g. Gemma) -> moves instruction into user prompt and caches
    gcalls = []

    def fake_generate(url, payload, headers, timeout):
        gcalls.append(payload)
        if len(gcalls) == 1:
            raise TranscriptionError(
                "bad request",
                status_code=400,
                detail="Developer instruction is not enabled for this model",
            )
        return {"candidates": [{"content": {"parts": [{"text": "改由 user prompt 轉錄成功。"}]}}]}

    t2 = GeminiTranscriber(
        AppConfig(gemini_api_key="k", model="gemma-4-26b-a4b-it"),
        http_post=fake_generate,
    )
    assert t2.transcribe(b"RIFF....") == "改由 user prompt 轉錄成功。"
    assert "systemInstruction" in gcalls[0]
    assert "systemInstruction" not in gcalls[1]
    assert "繁體中文" in gcalls[1]["contents"][0]["parts"][0]["text"]
