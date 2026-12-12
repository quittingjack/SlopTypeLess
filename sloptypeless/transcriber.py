"""Google Gemini API audio transcription & text polishing client.

Uses pure Python stdlib HTTPS (urllib + ssl + json + base64) so it carries zero
unsigned native binaries and runs cleanly even under strict Windows App Control.

Supports:
1. Dedicated transcription models (default: `gemini-transcribe-1`) via the Gemini
   Interactions API (`POST /v1beta/interactions`) with `transcription_config.mode = "smart"`,
   automatic graceful retry if `system_instruction` is unsupported by an ASR endpoint,
   and automatic fallback to `:generateContent` if needed.
2. General multimodal Gemini models (`gemini-2.5-flash`, `gemini-3.5-flash`, etc.) via
   `POST /v1beta/models/{model}:generateContent` with inline audio bytes and the
   Traditional Chinese (Taiwan) polishing system prompt.
"""

from __future__ import annotations

from dataclasses import dataclass
import base64
import json
import logging
import re
import socket
import ssl
import time
from typing import Any, Callable, Optional
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

from .config import AppConfig

logger = logging.getLogger(__name__)

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"


@dataclass
class ConnectionTestResult:
    """Result of testing Gemini API key & model connectivity."""

    ok: bool
    status: str  # "connected" | "warning" | "error" | "missing_key"
    message: str
    latency_ms: int = 0


class TranscriptionError(RuntimeError):
    """User-facing transcription failure with a clear Traditional Chinese message."""

    def __init__(self, message: str, status_code: Optional[int] = None, detail: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail


def clean_transcript_text(text: str) -> str:
    """Normalize final transcript text while preserving genuine user punctuation."""
    cleaned = text.strip()
    if not cleaned:
        return ""

    # Strip accidental Markdown code fences if a general LLM wraps the answer
    fence_match = re.fullmatch(r"```(?:\w+)?\s*\n?(.*?)\n?\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    # Strip wrapping straight double-quotes if the entire result was quoted verbatim
    if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"' and cleaned.count('"') == 2:
        cleaned = cleaned[1:-1].strip()

    return cleaned


def extract_text_from_interactions_response(data: dict[str, Any]) -> str:
    """Extract concatenated model text from a Gemini Interactions API JSON response."""
    direct = data.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct

    # Current Interactions API format: steps[].type == "model_output" -> content[].type == "text"
    steps = data.get("steps")
    if isinstance(steps, list):
        text_parts: list[str] = []
        collecting = False
        for step in reversed(steps):
            if not isinstance(step, dict):
                continue
            step_type = step.get("type")
            if step_type == "user_input":
                break
            if step_type == "thought":
                continue
            if step_type != "model_output":
                if collecting:
                    break
                continue

            content = step.get("content")
            if not isinstance(content, list):
                continue
            should_stop = False
            for item in reversed(content):
                if not isinstance(item, dict):
                    continue
                if item.get("type") != "text":
                    if collecting:
                        should_stop = True
                        break
                    continue
                collecting = True
                chunk = item.get("text")
                if isinstance(chunk, str):
                    text_parts.append(chunk)
            if should_stop:
                break

        if text_parts:
            return "".join(reversed(text_parts))

    # Alternate Interactions API format: outputs[] -> {type: "text", text: "..."}
    outputs = data.get("outputs")
    if isinstance(outputs, list):
        parts = [
            item.get("text", "")
            for item in outputs
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
        ]
        if parts:
            return "".join(parts)

    return ""


def extract_text_from_generate_content_response(data: dict[str, Any]) -> str:
    """Extract final non-thought text from a Gemini generateContent JSON response."""
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return ""

    first = candidates[0]
    if not isinstance(first, dict):
        return ""
    content = first.get("content")
    if not isinstance(content, dict):
        return ""
    parts = content.get("parts")
    if not isinstance(parts, list):
        return ""

    texts: list[str] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        if part.get("thought") is True:
            continue
        txt = part.get("text")
        if isinstance(txt, str):
            texts.append(txt)
    return "".join(texts)


def _extract_api_error_message(raw_body: str) -> str:
    try:
        parsed = json.loads(raw_body)
        # Interactions API errors may be wrapped in a top-level list: [{"error": {...}}]
        if isinstance(parsed, list) and parsed:
            parsed = parsed[0]
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err.get("status") or raw_body).strip()
            if isinstance(err, str):
                return err.strip()
    except Exception:
        pass
    return raw_body.strip()[:300]


def _classify_http_error(status: int, raw_body: str, model: str) -> TranscriptionError:
    detail = _extract_api_error_message(raw_body)
    if status in (401, 403):
        return TranscriptionError(
            "Gemini API Key 無效或權限不足，請檢查設定檔或環境變數 GEMINI_API_KEY。",
            status_code=status,
            detail=detail,
        )
    if status == 402:
        return TranscriptionError(
            f"Gemini API 帳戶額度不足或模型「{model}」需啟用付費計費（HTTP 402），請至 Google AI Studio 檢查帳單或更換其他模型。",
            status_code=status,
            detail=detail,
        )
    if status == 404:
        return TranscriptionError(
            f"找不到指定的模型「{model}」，請於設定檔確認模型名稱是否正確。",
            status_code=status,
            detail=detail,
        )
    if status == 429:
        return TranscriptionError(
            "已超過 Gemini API 呼叫頻率或配額上限，請稍後再試。",
            status_code=status,
            detail=detail,
        )
    if status == 400:
        return TranscriptionError(
            f"Gemini API 請求參數錯誤：{detail or '請檢查模型設定與音訊格式'}",
            status_code=status,
            detail=detail,
        )
    if status >= 500:
        return TranscriptionError(
            f"Gemini 服務暫時無法使用（HTTP {status}），請稍後再試。",
            status_code=status,
            detail=detail,
        )
    return TranscriptionError(
        f"Gemini API 回傳異常（HTTP {status}）：{detail}",
        status_code=status,
        detail=detail,
    )


class GeminiTranscriber:
    """Sends recorded WAV audio to Google Gemini API for transcription & polishing."""

    def __init__(
        self,
        config: AppConfig,
        http_post: Optional[Callable[[str, dict[str, Any], dict[str, str], float], dict[str, Any]]] = None,
        http_get: Optional[Callable[[str, dict[str, str], float], dict[str, Any]]] = None,
    ) -> None:
        self._config = config
        self._ssl_context = ssl.create_default_context()
        self._http_post = http_post or self._default_http_post
        self._http_get = http_get or self._default_http_get
        self._no_sys_instruction_models: set[str] = set()

    def update_config(self, config: AppConfig) -> None:
        self._config = config

    def _default_http_get(
        self,
        url: str,
        headers: dict[str, str],
        timeout: float,
    ) -> dict[str, Any]:
        req = urllib_request.Request(url=url, headers=headers, method="GET")
        try:
            with urllib_request.urlopen(req, timeout=timeout, context=self._ssl_context) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib_error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            raise _classify_http_error(exc.code, err_body, self._config.model) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise TranscriptionError(
                f"連線至 Gemini API 逾時（超過 {int(timeout)} 秒），請檢查網路狀態。"
            ) from exc
        except urllib_error.URLError as exc:
            raise TranscriptionError(
                f"無法連線至 Gemini API，請檢查網路連線：{exc.reason}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise TranscriptionError("Gemini API 回傳了無法解析的回應內容。") from exc

    def test_connection(self, timeout: float = 10.0) -> ConnectionTestResult:
        """Verify Gemini API key validity and model availability without consuming audio tokens."""
        api_key, source = self._config.resolve_api_key()
        if not api_key:
            return ConnectionTestResult(
                ok=False,
                status="missing_key",
                message="尚未設定 Gemini API Key（請填入下方欄位或設定環境變數 GEMINI_API_KEY）。",
            )

        headers = {"x-goog-api-key": api_key}
        model_id = urllib_parse.quote(self._config.model, safe="")
        model_url = f"{GEMINI_API_BASE}/models/{model_id}"
        t0 = time.monotonic()

        try:
            self._http_get(model_url, headers, timeout)
            ms = int((time.monotonic() - t0) * 1000)
            return ConnectionTestResult(
                ok=True,
                status="connected",
                message=f"API 已連線（{source}）· 模型 {self._config.model} 可用 · {ms} ms",
                latency_ms=ms,
            )
        except TranscriptionError as exc:
            if exc.status_code == 404:
                # Some dedicated/preview models may not appear on GET /models/{id};
                # verify whether the API key itself is valid against GET /models?pageSize=1
                try:
                    self._http_get(f"{GEMINI_API_BASE}/models?pageSize=1", headers, timeout)
                    ms = int((time.monotonic() - t0) * 1000)
                    return ConnectionTestResult(
                        ok=True,
                        status="warning",
                        message=(
                            f"API Key 驗證成功（{ms} ms），但清單未列出「{self._config.model}」；"
                            "若轉錄出現 404 可改選 gemini-2.5-flash 或 gemini-3.5-flash。"
                        ),
                        latency_ms=ms,
                    )
                except TranscriptionError as key_exc:
                    return ConnectionTestResult(
                        ok=False,
                        status="error",
                        message=str(key_exc),
                    )
            return ConnectionTestResult(
                ok=False,
                status="error",
                message=str(exc),
            )

    def _default_http_post(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str],
        timeout: float,
    ) -> dict[str, Any]:
        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib_request.Request(
            url=url,
            data=body_bytes,
            headers=headers,
            method="POST",
        )
        try:
            with urllib_request.urlopen(req, timeout=timeout, context=self._ssl_context) as resp:
                resp_bytes = resp.read()
                return json.loads(resp_bytes.decode("utf-8"))
        except urllib_error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            raise _classify_http_error(exc.code, err_body, self._config.model) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise TranscriptionError(
                f"連線至 Gemini API 逾時（超過 {int(timeout)} 秒），請檢查網路狀態。"
            ) from exc
        except urllib_error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise TranscriptionError(
                    f"連線至 Gemini API 逾時（超過 {int(timeout)} 秒），請檢查網路狀態。"
                ) from exc
            raise TranscriptionError(
                f"無法連線至 Gemini API，請檢查網路連線：{exc.reason}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise TranscriptionError("Gemini API 回傳了無法解析的回應內容。") from exc

    def _should_use_interactions(self) -> bool:
        mode = self._config.api_mode
        if mode == "interactions":
            return True
        if mode == "generate_content":
            return False
        # Auto: dedicated transcription models (e.g. gemini-transcribe-1) use Interactions API
        return "transcribe" in self._config.model.lower()

    def _build_interactions_payload(
        self,
        audio_b64: str,
        include_system_instruction: bool = True,
    ) -> dict[str, Any]:
        transcription_cfg: dict[str, Any] = {
            "mode": "smart",
        }
        if self._config.language_codes:
            transcription_cfg["language_codes"] = list(self._config.language_codes)
        if self._config.custom_vocabulary:
            transcription_cfg["custom_vocabulary"] = list(self._config.custom_vocabulary)

        payload: dict[str, Any] = {
            "model": self._config.model,
            "input": [
                {
                    "type": "audio",
                    "data": audio_b64,
                    "mime_type": "audio/wav",
                }
            ],
            "generation_config": {
                "transcription_config": transcription_cfg,
            },
            "store": False,
        }
        if include_system_instruction and self._config.system_prompt.strip():
            payload["system_instruction"] = self._config.system_prompt.strip()
        return payload

    def _build_generate_content_payload(
        self,
        audio_b64: str,
        include_system_instruction: bool = True,
    ) -> dict[str, Any]:
        user_prompt = (
            "請將以下語音轉錄並潤飾為可直接使用的繁體中文（台灣慣用語）純文字，"
            "保留英文專有名詞與技術術語，去除口語贅字並加上正確標點符號，不要加任何額外說明。"
        )
        if self._config.custom_vocabulary:
            vocab = "、".join(self._config.custom_vocabulary)
            user_prompt += f"\n可能出現的專有名詞參考：{vocab}"

        sys_prompt = self._config.system_prompt.strip()
        if not include_system_instruction and sys_prompt:
            user_prompt = f"{sys_prompt}\n\n{user_prompt}"

        payload: dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": user_prompt},
                        {
                            "inlineData": {
                                "mimeType": "audio/wav",
                                "data": audio_b64,
                            }
                        },
                    ],
                }
            ],
            "generationConfig": {
                "temperature": 0.1,
            },
        }
        if include_system_instruction and sys_prompt:
            payload["systemInstruction"] = {
                "parts": [{"text": sys_prompt}]
            }
        return payload

    @staticmethod
    def _is_system_instruction_unsupported(exc: TranscriptionError) -> bool:
        if exc.status_code != 400:
            return False
        detail_lower = exc.detail.lower()
        return any(
            token in detail_lower
            for token in ("developer instruction", "system instruction", "system_instruction", "systeminstruction")
        )

    def _model_supports_system_instruction(self) -> bool:
        model_lower = self._config.model.lower()
        # Dedicated ASR models (e.g. gemini-transcribe-1) use transcription_config
        # and do not accept system/developer instructions.
        if "transcribe" in model_lower:
            return False
        return model_lower not in self._no_sys_instruction_models

    def _call_interactions(self, audio_b64: str, headers: dict[str, str], timeout: float) -> str:
        url = f"{GEMINI_API_BASE}/interactions"
        include_sys = self._model_supports_system_instruction()
        payload = self._build_interactions_payload(audio_b64, include_system_instruction=include_sys)
        try:
            data = self._http_post(url, payload, headers, timeout)
            return extract_text_from_interactions_response(data)
        except TranscriptionError as exc:
            # Dedicated ASR models or certain endpoints reject system/developer instructions
            if "system_instruction" in payload and self._is_system_instruction_unsupported(exc):
                self._no_sys_instruction_models.add(self._config.model.lower())
                logger.info(
                    "Model %s rejected system/developer instruction on Interactions API; retrying with smart transcription_config",
                    self._config.model,
                )
                retry_payload = self._build_interactions_payload(
                    audio_b64, include_system_instruction=False
                )
                data = self._http_post(url, retry_payload, headers, timeout)
                return extract_text_from_interactions_response(data)
            raise

    def _call_generate_content(self, audio_b64: str, headers: dict[str, str], timeout: float) -> str:
        model_id = urllib_parse.quote(self._config.model, safe="")
        url = f"{GEMINI_API_BASE}/models/{model_id}:generateContent"
        include_sys = self._model_supports_system_instruction()
        payload = self._build_generate_content_payload(audio_b64, include_system_instruction=include_sys)
        try:
            data = self._http_post(url, payload, headers, timeout)
            return extract_text_from_generate_content_response(data)
        except TranscriptionError as exc:
            # Some models (e.g. Gemma / specialized endpoints) forbid systemInstruction;
            # inline the instruction into the user prompt and retry cleanly.
            if "systemInstruction" in payload and self._is_system_instruction_unsupported(exc):
                self._no_sys_instruction_models.add(self._config.model.lower())
                logger.info(
                    "Model %s rejected developer/system instruction on generateContent; retrying with inline user prompt",
                    self._config.model,
                )
                retry_payload = self._build_generate_content_payload(
                    audio_b64, include_system_instruction=False
                )
                data = self._http_post(url, retry_payload, headers, timeout)
                return extract_text_from_generate_content_response(data)
            raise

    def transcribe(self, wav_bytes: bytes) -> str:
        """Transcribe WAV audio bytes into polished Traditional Chinese text."""
        if not wav_bytes:
            return ""

        api_key, _source = self._config.resolve_api_key()
        if not api_key:
            raise TranscriptionError(
                "尚未設定 Gemini API Key，請開啟設定檔填入 gemini_api_key 或設定環境變數 GEMINI_API_KEY。"
            )

        audio_b64 = base64.b64encode(wav_bytes).decode("ascii")
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }
        timeout = float(self._config.request_timeout_seconds)

        if self._should_use_interactions():
            try:
                raw_text = self._call_interactions(audio_b64, headers, timeout)
            except TranscriptionError as exc:
                # In auto mode, fall back to :generateContent if the model isn't served on /interactions
                if self._config.api_mode == "auto" and exc.status_code in (400, 404):
                    logger.info(
                        "Interactions API returned HTTP %s for %s; falling back to generateContent",
                        exc.status_code,
                        self._config.model,
                    )
                    raw_text = self._call_generate_content(audio_b64, headers, timeout)
                else:
                    raise
        else:
            raw_text = self._call_generate_content(audio_b64, headers, timeout)

        return clean_transcript_text(raw_text)
