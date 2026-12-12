"""Configuration management, validation, and hotkey virtual-key mapping."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import logging
import os
from pathlib import Path
import sys
from typing import Any, Optional, Union

from .logging_setup import get_app_data_dir

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-transcribe-1"

DEFAULT_SYSTEM_PROMPT = (
    "你是一位專業的繁體中文（台灣慣用語）語音口述轉錄與文字順稿助手。\n"
    "請將語音內容精準轉錄並整理為自然流暢的書面文字，嚴格遵守以下規則：\n"
    "1. 一律使用繁體中文與台灣常用詞彙（例如：軟體、程式碼、資料庫、伺服器、影片、網路）。\n"
    "2. 精準保留語音中夾雜的英文專有名詞、品牌名稱、程式碼識別字與技術術語（例如：API、Git、Docker、Python、React、Gemini）。\n"
    "3. 自動移除口語贅字、猶豫詞與無意義重複（例如：「嗯」、「啊」、「呃」、「那個」、「就是」、「然後」、「對啊」等），"
    "並修正明顯的口誤或自我更正（只保留說話者最終想表達的內容）。\n"
    "4. 補上正確且符合台灣習慣的標點符號，必要時適當分段。\n"
    "5. 僅輸出最終可直接使用的純文字結果，絕對不可加入任何開場白、解釋、前後引號或 Markdown 標記。\n"
    "6. 若語音中沒有任何可辨識的說話內容，請回傳空字串。"
)

# Windows Virtual-Key (VK) codes for supported Push-to-Talk trigger keys
HOTKEY_VK_MAP: dict[str, int] = {
    "right_alt": 0xA5,      # VK_RMENU
    "ralt": 0xA5,
    "alt_gr": 0xA5,
    "left_alt": 0xA4,       # VK_LMENU
    "lalt": 0xA4,
    "right_ctrl": 0xA3,     # VK_RCONTROL
    "rctrl": 0xA3,
    "left_ctrl": 0xA2,      # VK_LCONTROL
    "lctrl": 0xA2,
    "right_shift": 0xA1,    # VK_RSHIFT
    "rshift": 0xA1,
    "left_shift": 0xA0,     # VK_LSHIFT
    "lshift": 0xA0,
    "caps_lock": 0x14,      # VK_CAPITAL
    "capslock": 0x14,
    "scroll_lock": 0x91,    # VK_SCROLL
    "scrolllock": 0x91,
    "pause": 0x13,          # VK_PAUSE
    "insert": 0x2D,         # VK_INSERT
    "apps": 0x5D,           # VK_APPS (Menu key)
    "menu": 0x5D,
    "tilde": 0xC0,          # VK_OEM_3 (` ~)
    "grave": 0xC0,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
    "f13": 0x7C,
    "f14": 0x7D,
    "f15": 0x7E,
    "f16": 0x7F,
    "f17": 0x80,
    "f18": 0x81,
    "f19": 0x82,
    "f20": 0x83,
    "f21": 0x84,
    "f22": 0x85,
    "f23": 0x86,
    "f24": 0x87,
    "num_lock": 0x90,       # VK_NUMLOCK
    "numpad0": 0x60,
    "space": 0x20,
}

HOTKEY_DISPLAY_NAMES: dict[int, str] = {
    0xA5: "Right Alt",
    0xA4: "Left Alt",
    0xA3: "Right Ctrl",
    0xA2: "Left Ctrl",
    0xA1: "Right Shift",
    0xA0: "Left Shift",
    0x14: "Caps Lock",
    0x91: "Scroll Lock",
    0x13: "Pause",
    0x2D: "Insert",
    0x5D: "Menu (Apps)",
    0xC0: "Grave (`)",
    0x90: "Num Lock",
    0x60: "Numpad 0",
    0x20: "Space",
}
for _i in range(1, 25):
    HOTKEY_DISPLAY_NAMES[0x6F + _i] = f"F{_i}"


def parse_hotkey_vk(hotkey: Union[str, int]) -> int:
    """Convert a hotkey name or numeric VK code into a Windows Virtual-Key int."""
    if isinstance(hotkey, int):
        if 1 <= hotkey <= 254:
            return hotkey
        raise ValueError(f"無效的虛擬鍵碼：{hotkey}（必須介於 1–254）")

    raw = str(hotkey).strip()
    if not raw:
        raise ValueError("觸發按鍵設定不可為空")

    normalized = raw.lower().replace("-", "_").replace(" ", "_")
    if normalized in HOTKEY_VK_MAP:
        return HOTKEY_VK_MAP[normalized]

    # Support explicit hex ("0xA5") or decimal ("165") VK code
    try:
        vk = int(normalized, 0)
        if 1 <= vk <= 254:
            return vk
    except ValueError:
        pass

    raise ValueError(
        f"不支援的觸發按鍵「{raw}」。"
        "常用選項：right_alt, right_ctrl, right_shift, caps_lock, pause, insert, f8, f13~f24 或 0xA5 等 VK 鍵碼。"
    )


def format_hotkey_display(hotkey: Union[str, int]) -> str:
    """Return a clean human-readable label for a configured hotkey."""
    try:
        vk = parse_hotkey_vk(hotkey)
        return HOTKEY_DISPLAY_NAMES.get(vk, f"VK 0x{vk:02X}")
    except ValueError:
        return str(hotkey)


def get_app_base_dir() -> Path:
    """Return directory containing the executable (frozen) or project root (source)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_config_path() -> Path:
    """Determine active config.json path.

    Priority:
      1. SLOPTYPELESS_CONFIG environment variable (if set)
      2. Portable config.json next to executable / project root (if it already exists)
      3. %APPDATA%\\SlopTypeLess\\config.json
    """
    env_override = os.environ.get("SLOPTYPELESS_CONFIG", "").strip()
    if env_override:
        return Path(env_override).expanduser().resolve()

    portable = get_app_base_dir() / "config.json"
    if portable.exists():
        return portable

    return get_app_data_dir() / "config.json"


@dataclass
class AppConfig:
    """Application settings persisted in config.json."""

    gemini_api_key: str = ""
    model: str = DEFAULT_MODEL
    api_mode: str = "auto"  # "auto" | "interactions" | "generate_content"
    hotkey: str = "right_alt"
    trigger_mode: str = "toggle"  # "toggle" (按一下開始、再按一下結束) | "hold" (按住錄音、放開結束)
    min_hold_seconds: float = 0.4
    max_record_seconds: float = 180.0
    sample_rate: int = 16000
    audio_device: Optional[Union[int, str]] = None
    language_codes: list[str] = field(default_factory=lambda: ["zh-TW", "en-US"])
    custom_vocabulary: list[str] = field(default_factory=list)
    request_timeout_seconds: float = 30.0
    paste_restore_delay_ms: int = 200
    sound_feedback: bool = True
    show_status_hud: bool = True
    overlay_position: str = "bottom"  # "bottom" | "top"
    force_popup_window: bool = False
    system_prompt: str = DEFAULT_SYSTEM_PROMPT

    def validate(self) -> None:
        """Validate values and normalize bounds."""
        # Validate hotkey parses cleanly
        parse_hotkey_vk(self.hotkey)

        self.model = self.model.strip() or DEFAULT_MODEL

        self.api_mode = self.api_mode.strip().lower()
        if self.api_mode not in ("auto", "interactions", "generate_content"):
            raise ValueError(
                f"無效的 api_mode「{self.api_mode}」，必須為 auto、interactions 或 generate_content。"
            )

        self.trigger_mode = self.trigger_mode.strip().lower()
        if self.trigger_mode not in ("toggle", "hold"):
            raise ValueError(
                f"無效的 trigger_mode「{self.trigger_mode}」，必須為 toggle 或 hold。"
            )

        self.overlay_position = self.overlay_position.strip().lower()
        if self.overlay_position not in ("top", "bottom"):
            raise ValueError(
                f"無效的 overlay_position「{self.overlay_position}」，必須為 top 或 bottom。"
            )

        if self.min_hold_seconds < 0.05 or self.min_hold_seconds > 5.0:
            raise ValueError("min_hold_seconds 必須介於 0.05 與 5.0 之間。")
        if self.max_record_seconds < 5.0 or self.max_record_seconds > 600.0:
            raise ValueError("max_record_seconds 必須介於 5.0 與 600.0 之間。")
        if self.sample_rate not in (8000, 16000, 22050, 24000, 44100, 48000):
            raise ValueError(
                "sample_rate 必須為常見取樣率（建議 16000；支援 8000/16000/22050/24000/44100/48000）。"
            )
        if self.request_timeout_seconds < 3.0 or self.request_timeout_seconds > 180.0:
            raise ValueError("request_timeout_seconds 必須介於 3.0 與 180.0 之間。")
        if self.paste_restore_delay_ms < 50 or self.paste_restore_delay_ms > 2000:
            raise ValueError("paste_restore_delay_ms 必須介於 50 與 2000 之間。")

        if not isinstance(self.language_codes, list):
            self.language_codes = ["zh-TW", "en-US"]
        else:
            self.language_codes = [str(c).strip() for c in self.language_codes if str(c).strip()]

        if not isinstance(self.custom_vocabulary, list):
            self.custom_vocabulary = []
        else:
            self.custom_vocabulary = [str(w).strip() for w in self.custom_vocabulary if str(w).strip()]

    @property
    def hotkey_vk(self) -> int:
        return parse_hotkey_vk(self.hotkey)

    @property
    def hotkey_label(self) -> str:
        return format_hotkey_display(self.hotkey)

    def resolve_api_key(self) -> tuple[str, str]:
        """Return (api_key, source_description)."""
        if self.gemini_api_key and self.gemini_api_key.strip():
            return self.gemini_api_key.strip(), "config.json"

        env_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if env_key:
            return env_key, "env:GEMINI_API_KEY"

        fallback_key = os.environ.get("GOOGLE_API_KEY", "").strip()
        if fallback_key:
            return fallback_key, "env:GOOGLE_API_KEY"

        return "", ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        defaults = asdict(cls())
        merged: dict[str, Any] = {}
        for key, default_val in defaults.items():
            if key in data and data[key] is not None:
                merged[key] = data[key]
            elif key == "audio_device" and key in data:
                merged[key] = data[key]
            else:
                merged[key] = default_val
        cfg = cls(**merged)
        cfg.validate()
        return cfg


def save_config(config: AppConfig, path: Optional[Path] = None) -> Path:
    """Write configuration as formatted UTF-8 JSON."""
    target = path or get_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(config.to_dict(), ensure_ascii=False, indent=2) + "\n"
    target.write_text(content, encoding="utf-8")
    return target


def load_config(path: Optional[Path] = None, create_if_missing: bool = True) -> tuple[AppConfig, Path]:
    """Load and validate configuration from JSON, creating a default file if absent."""
    target = path or get_config_path()
    if not target.exists():
        cfg = AppConfig()
        if create_if_missing:
            save_config(cfg, target)
            logger.info("Created default config file at %s", target)
        return cfg, target

    raw_text = target.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"設定檔 JSON 格式錯誤（第 {exc.lineno} 行）：{exc.msg}") from exc

    if not isinstance(data, dict):
        raise ValueError("設定檔根節點必須是 JSON 物件（{ ... }）。")

    cfg = AppConfig.from_dict(data)
    return cfg, target
