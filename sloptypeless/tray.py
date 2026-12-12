"""Windows System Tray icon, dynamic state visualization, context menu, and notifications."""

from __future__ import annotations

from enum import Enum
import logging
from typing import Callable, Optional

from PIL import Image, ImageDraw
import pystray

from . import __app_name__

logger = logging.getLogger(__name__)


class TrayState(Enum):
    IDLE = "idle"
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"
    ERROR = "error"


_STATE_COLORS: dict[TrayState, tuple[str, str, str]] = {
    # (circle_fill, ring_color, glyph_color)
    TrayState.IDLE: ("#2563EB", "#60A5FA", "#FFFFFF"),
    TrayState.RECORDING: ("#DC2626", "#FCA5A5", "#FFFFFF"),
    TrayState.TRANSCRIBING: ("#D97706", "#FDE68A", "#FFFFFF"),
    TrayState.ERROR: ("#7F1D1D", "#F87171", "#FFFFFF"),
}

_STATE_LABELS: dict[TrayState, str] = {
    TrayState.IDLE: "待機中",
    TrayState.RECORDING: "錄音中...",
    TrayState.TRANSCRIBING: "轉錄處理中...",
    TrayState.ERROR: "發生錯誤",
}


def render_tray_icon(state: TrayState, size: int = 64) -> Image.Image:
    """Render a crisp anti-aliased microphone tray icon for the given state."""
    scale = 4
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    fill, ring, glyph = _STATE_COLORS[state]

    # Outer ring + filled circular badge
    margin = int(s * 0.05)
    ring_w = int(s * 0.07)
    draw.ellipse(
        [margin, margin, s - margin, s - margin],
        fill=fill,
        outline=ring,
        width=ring_w,
    )

    if state == TrayState.ERROR:
        # Exclamation mark glyph
        cx = s // 2
        bar_w = int(s * 0.11)
        draw.rounded_rectangle(
            [cx - bar_w // 2, int(s * 0.24), cx + bar_w // 2, int(s * 0.58)],
            radius=bar_w // 2,
            fill=glyph,
        )
        dot_r = int(s * 0.065)
        dot_y = int(s * 0.72)
        draw.ellipse([cx - dot_r, dot_y - dot_r, cx + dot_r, dot_y + dot_r], fill=glyph)
    else:
        # Microphone capsule
        cx = s // 2
        cap_w = int(s * 0.22)
        cap_top = int(s * 0.20)
        cap_bot = int(s * 0.54)
        draw.rounded_rectangle(
            [cx - cap_w // 2, cap_top, cx + cap_w // 2, cap_bot],
            radius=cap_w // 2,
            fill=glyph,
        )

        # U-shaped mic cradle arc
        arc_r = int(s * 0.20)
        arc_top = int(s * 0.36)
        arc_bot = arc_top + arc_r * 2
        stroke = max(2, int(s * 0.055))
        draw.arc(
            [cx - arc_r, arc_top, cx + arc_r, arc_bot],
            start=0,
            end=180,
            fill=glyph,
            width=stroke,
        )

        # Mic stem & base
        stem_top = arc_bot - stroke // 2
        stem_bot = int(s * 0.79)
        draw.line([cx, stem_top, cx, stem_bot], fill=glyph, width=stroke)
        base_half = int(s * 0.13)
        draw.line([cx - base_half, stem_bot, cx + base_half, stem_bot], fill=glyph, width=stroke)

    return img.resize((size, size), Image.Resampling.LANCZOS)


class SystemTrayController:
    """Manages the Windows system tray icon, menu, state updates, and notifications."""

    def __init__(
        self,
        hotkey_label: str,
        trigger_mode: str,
        on_open_dashboard: Callable[[], None],
        on_open_config: Callable[[], None],
        on_reload_config: Callable[[], None],
        on_toggle_autostart: Callable[[], None],
        is_autostart_checked: Callable[[], bool],
        on_open_log: Callable[[], None],
        on_exit: Callable[[], None],
    ) -> None:
        self._state = TrayState.IDLE
        self._hotkey_label = hotkey_label
        self._trigger_mode = trigger_mode
        self._icons: dict[TrayState, Image.Image] = {
            st: render_tray_icon(st) for st in TrayState
        }

        self._on_open_dashboard = on_open_dashboard
        self._on_open_config = on_open_config
        self._on_reload_config = on_reload_config
        self._on_toggle_autostart = on_toggle_autostart
        self._is_autostart_checked = is_autostart_checked
        self._on_open_log = on_open_log
        self._on_exit = on_exit

        menu = pystray.Menu(
            pystray.MenuItem(self._status_menu_text, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "開啟主視窗 (設定與統計)",
                self._wrap(self._on_open_dashboard),
                default=True,
            ),
            pystray.MenuItem("開啟設定檔 (config.json)", self._wrap(self._on_open_config)),
            pystray.MenuItem("重新載入設定", self._wrap(self._on_reload_config)),
            pystray.MenuItem(
                "開機自動啟動",
                self._wrap(self._on_toggle_autostart),
                checked=lambda _item: self._is_autostart_checked(),
            ),
            pystray.MenuItem("開啟記錄檔 (Log)", self._wrap(self._on_open_log)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("結束", self._wrap(self._on_exit)),
        )

        self._icon = pystray.Icon(
            name=__app_name__,
            icon=self._icons[TrayState.IDLE],
            title=self._tooltip_text(),
            menu=menu,
        )

    @staticmethod
    def _wrap(callback: Callable[[], None]) -> Callable[[pystray.Icon, pystray.MenuItem], None]:
        def _handler(_icon: pystray.Icon, _item: pystray.MenuItem) -> None:
            try:
                callback()
            except Exception:
                logger.exception("Tray menu callback failed")

        return _handler

    def _status_menu_text(self, _item: pystray.MenuItem) -> str:
        label = _STATE_LABELS[self._state]
        return f"狀態：{label}  [{self._hotkey_label}]"

    def _tooltip_text(self) -> str:
        label = _STATE_LABELS[self._state]
        if self._trigger_mode == "hold":
            action_hint = f"按住 {self._hotkey_label} 錄音"
        else:
            action_hint = f"按一下 {self._hotkey_label} 開始/結束錄音"
        return f"{__app_name__} — {label} ({action_hint})"

    def start(self) -> None:
        """Start the system tray icon on its own background thread."""
        self._icon.run_detached()

    def stop(self) -> None:
        """Remove and stop the system tray icon cleanly."""
        try:
            self._icon.stop()
        except Exception:
            logger.debug("Error stopping tray icon", exc_info=True)

    def set_hotkey_info(self, hotkey_label: str, trigger_mode: str) -> None:
        self._hotkey_label = hotkey_label
        self._trigger_mode = trigger_mode
        self._refresh_visuals()

    def set_state(self, state: TrayState) -> None:
        self._state = state
        self._refresh_visuals()

    def _refresh_visuals(self) -> None:
        try:
            self._icon.icon = self._icons[self._state]
            self._icon.title = self._tooltip_text()
            self._icon.update_menu()
        except Exception:
            logger.debug("Failed to refresh tray icon visuals", exc_info=True)

    def notify(self, message: str, title: str = __app_name__) -> None:
        """Display a native Windows system notification from the tray icon.

        Windows NOTIFYICONDATAW enforces strict length limits:
        szInfo <= 255 chars, szInfoTitle <= 63 chars.
        """
        safe_title = (title or __app_name__).strip()
        if len(safe_title) > 60:
            safe_title = safe_title[:57] + "..."

        safe_msg = " ".join(str(message).split())
        if len(safe_msg) > 240:
            safe_msg = safe_msg[:237] + "..."

        try:
            self._icon.notify(safe_msg, safe_title)
        except Exception:
            logger.warning("System notification failed (%s: %s)", safe_title, safe_msg, exc_info=True)
