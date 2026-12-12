"""Main-thread tkinter UI: TypeLess-style Bottom Recording Capsule, Dashboard & Result Popup.

Architecture:
- Tkinter runs on the process main thread with a hidden root window.
- Any background thread can safely invoke UI operations via thread-safe queue methods.
- Recording Overlay renders a crisp 4x-supersampled TypeLess-style monochrome capsule
  nestled just above the Windows taskbar (bottom-center by default) with:
  - Left dark circle 'X' button (click to cancel recording without calling API)
  - Center 10-bar live anti-aliased white voice waveform (bell-curve silhouette)
  - Right white circle checkmark button (click to finish & transcribe immediately)
  Uses Win32 WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW so showing or clicking
  the capsule NEVER steals keyboard focus from the user's active input box.
- ResultPopup (Scenario B) is always-on-top, editable, focused for instant keyboard action:
  - Enter (or Copy button): copy text to clipboard and close immediately
  - Shift+Enter: insert a newline while editing
  - Esc (or Close button): close immediately without modifying the clipboard
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import math
import queue
import time
import tkinter as tk
from typing import Callable, Optional

from PIL import Image, ImageDraw, ImageTk

from .clipboard import set_clipboard_text
from .dashboard import DashboardCallbacks, DashboardWindow

logger = logging.getLogger(__name__)

# Win32 constants for non-focus-stealing always-on-top overlay & multi-monitor positioning
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
HWND_TOPMOST = -1
SW_SHOWNOACTIVATE = 4
MONITOR_DEFAULTTONEAREST = 2

_CHROMA_KEY = "#010101"
_CHROMA_RGB = (1, 1, 1)

# Symmetrical bell-curve silhouette weights for the 10 TypeLess-style waveform bars
_WAVE_ENVELOPE = [0.24, 0.36, 0.54, 0.78, 1.00, 0.96, 0.76, 0.52, 0.34, 0.22]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
user32.MonitorFromPoint.restype = wintypes.HMONITOR
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
user32.GetMonitorInfoW.restype = wintypes.BOOL
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
user32.SetWindowPos.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.GetParent.argtypes = [wintypes.HWND]
user32.GetParent.restype = wintypes.HWND

if hasattr(user32, "GetWindowLongPtrW"):
    _GetWindowLong = user32.GetWindowLongPtrW
    _SetWindowLong = user32.SetWindowLongPtrW
    _GetWindowLong.argtypes = [wintypes.HWND, ctypes.c_int]
    _GetWindowLong.restype = ctypes.c_ssize_t
    _SetWindowLong.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _SetWindowLong.restype = ctypes.c_ssize_t
else:
    _GetWindowLong = user32.GetWindowLongW
    _SetWindowLong = user32.SetWindowLongW
    _GetWindowLong.argtypes = [wintypes.HWND, ctypes.c_int]
    _GetWindowLong.restype = wintypes.LONG
    _SetWindowLong.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
    _SetWindowLong.restype = wintypes.LONG


def _get_active_monitor_work_area(root: tk.Tk) -> tuple[int, int, int, int]:
    """Return (left, top, width, height) of the monitor work area containing the cursor."""
    pt = wintypes.POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        hmon = user32.MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST)
        if hmon:
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcWork
                return r.left, r.top, r.right - r.left, r.bottom - r.top
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def _make_window_no_activate(win: tk.Toplevel) -> int:
    """Apply non-activating, always-on-top, tool-window styles (clickable without stealing focus)."""
    try:
        win.update_idletasks()
        hwnd = win.winfo_id()
        parent = user32.GetParent(hwnd)
        target_hwnd = int(parent if parent else hwnd)
        style = _GetWindowLong(target_hwnd, GWL_EXSTYLE)
        new_style = style | WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
        _SetWindowLong(target_hwnd, GWL_EXSTYLE, new_style)
        user32.SetWindowPos(
            target_hwnd,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
        return target_hwnd
    except Exception:
        logger.debug("Could not apply overlay extended styles", exc_info=True)
        return 0


class _CapsuleRenderer:
    """High-DPI 4x-supersampled Pillow renderer for the TypeLess-style monochrome capsule."""

    def __init__(self, width: int, height: int) -> None:
        self.w = width
        self.h = height
        self._scale = 3
        self._sw = width * self._scale
        self._sh = height * self._scale

        # Pre-render static bases for instant (<0.4ms) per-frame animation
        self._base_rec = self._build_base(mode="recording", hover=None)
        self._base_rec_cancel = self._build_base(mode="recording", hover="cancel")
        self._base_rec_confirm = self._build_base(mode="recording", hover="confirm")
        self._base_transcribing = self._build_base(mode="transcribing", hover=None)

    def _build_base(self, mode: str, hover: Optional[str]) -> Image.Image:
        s = self._scale
        sw, sh = self._sw, self._sh
        # Render on RGBA, then composite cleanly onto chroma-key background for crisp edges
        img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        pad = int(1 * s)
        border_w = max(2, int(1.4 * s))
        radius = (sh - pad * 2) // 2

        # Outer hairline border & pitch-black stadium capsule
        border_color = (78, 78, 88, 255) if mode == "recording" else (96, 130, 195, 255)
        draw.rounded_rectangle(
            [pad, pad, sw - pad - 1, sh - pad - 1],
            radius=radius,
            fill=(8, 8, 10, 255),
            outline=border_color,
            width=border_w,
        )

        cy = sh / 2.0
        btn_r = sh * 0.345
        left_cx = sh * 0.50
        right_cx = sw - sh * 0.50

        if mode == "recording":
            # Left circular Cancel ('X') button
            cancel_fill = (82, 82, 92, 255) if hover == "cancel" else (60, 60, 66, 255)
            draw.ellipse(
                [left_cx - btn_r, cy - btn_r, left_cx + btn_r, cy + btn_r],
                fill=cancel_fill,
            )
            x_arm = btn_r * 0.40
            x_stroke = max(2, int(2.1 * s))
            draw.line(
                [left_cx - x_arm, cy - x_arm, left_cx + x_arm, cy + x_arm],
                fill=(242, 242, 245, 255),
                width=x_stroke,
            )
            draw.line(
                [left_cx - x_arm, cy + x_arm, left_cx + x_arm, cy - x_arm],
                fill=(242, 242, 245, 255),
                width=x_stroke,
            )
            # Round off X line tips cleanly with small end-caps
            cap_r = x_stroke / 2.0
            for px, py in (
                (left_cx - x_arm, cy - x_arm),
                (left_cx + x_arm, cy + x_arm),
                (left_cx - x_arm, cy + x_arm),
                (left_cx + x_arm, cy - x_arm),
            ):
                draw.ellipse([px - cap_r, py - cap_r, px + cap_r, py + cap_r], fill=(242, 242, 245, 255))

            # Right circular Confirm (checkmark) button
            ok_fill = (224, 224, 232, 255) if hover == "confirm" else (255, 255, 255, 255)
            draw.ellipse(
                [right_cx - btn_r, cy - btn_r, right_cx + btn_r, cy + btn_r],
                fill=ok_fill,
            )
            c_stroke = max(2, int(2.3 * s))
            p1 = (right_cx - btn_r * 0.40, cy + btn_r * 0.02)
            p2 = (right_cx - btn_r * 0.10, cy + btn_r * 0.34)
            p3 = (right_cx + btn_r * 0.42, cy - btn_r * 0.30)
            draw.line([p1, p2, p3], fill=(10, 10, 14, 255), width=c_stroke, joint="curve")
            cap_r2 = c_stroke / 2.0
            for px, py in (p1, p2, p3):
                draw.ellipse([px - cap_r2, py - cap_r2, px + cap_r2, py + cap_r2], fill=(10, 10, 14, 255))
        else:
            # Transcribing mode: softly dimmed side buttons to indicate processing
            draw.ellipse(
                [left_cx - btn_r, cy - btn_r, left_cx + btn_r, cy + btn_r],
                fill=(32, 32, 38, 255),
            )
            draw.ellipse(
                [right_cx - btn_r, cy - btn_r, right_cx + btn_r, cy + btn_r],
                fill=(42, 46, 58, 255),
            )

        return img

    def render_frame(
        self,
        mode: str,
        bar_levels: list[float],
        hover: Optional[str] = None,
    ) -> Image.Image:
        """Composite live anti-aliased waveform bars onto the pre-rendered capsule."""
        if mode == "recording":
            if hover == "cancel":
                base = self._base_rec_cancel
            elif hover == "confirm":
                base = self._base_rec_confirm
            else:
                base = self._base_rec
        else:
            base = self._base_transcribing

        frame = base.copy()
        draw = ImageDraw.Draw(frame)

        s = self._scale
        sw, sh = self._sw, self._sh
        cy = sh / 2.0
        n_bars = len(bar_levels)

        # Span waveform neatly centered between left & right buttons
        wave_left = sh * 1.02
        wave_right = sw - sh * 1.02
        span = max(10.0, wave_right - wave_left)
        step = span / max(1, n_bars - 1)
        bar_w = max(2.0, min(step * 0.44, 2.6 * s))
        max_half_h = sh * 0.32
        min_half_h = max(bar_w * 0.65, sh * 0.055)

        for i, lvl in enumerate(bar_levels):
            bx = wave_left + i * step
            half_h = min_half_h + max(0.0, min(1.0, lvl)) * (max_half_h - min_half_h)
            x1 = bx - bar_w / 2.0
            x2 = bx + bar_w / 2.0
            y1 = cy - half_h
            y2 = cy + half_h

            if mode == "recording":
                fill = (255, 255, 255, 255)
            else:
                # Soft sky-white pulse during Gemini transcription
                bright = int(175 + 80 * max(0.0, min(1.0, lvl)))
                fill = (min(255, int(bright * 0.85)), min(255, int(bright * 0.94)), 255, 255)

            draw.rounded_rectangle([x1, y1, x2, y2], radius=bar_w / 2.0, fill=fill)

        # Downsample cleanly with LANCZOS for Retina-sharp anti-aliasing
        small = frame.resize((self.w, self.h), Image.Resampling.LANCZOS)

        # Flatten onto chroma-key RGB so Tkinter -transparentcolor cuts cleanly around capsule
        bg = Image.new("RGB", (self.w, self.h), _CHROMA_RGB)
        alpha = small.getchannel("A")
        # Crisp outer alpha mask prevents any dark halo on bright wallpapers
        mask = alpha.point(lambda a: 255 if a >= 96 else 0)
        bg.paste(small.convert("RGB"), (0, 0), mask)
        return bg


class UIManager:
    """Owns the main-thread Tk event loop, TypeLess Bottom Capsule, Dashboard, and Result Popup."""

    def __init__(
        self,
        on_copy_error: Optional[Callable[[str], None]] = None,
        get_audio_level: Optional[Callable[[], float]] = None,
        dashboard_callbacks: Optional[DashboardCallbacks] = None,
        on_overlay_cancel: Optional[Callable[[], None]] = None,
        on_overlay_confirm: Optional[Callable[[], None]] = None,
    ) -> None:
        self._queue: queue.Queue[tuple[str, tuple]] = queue.Queue()
        self._on_copy_error = on_copy_error
        self._get_audio_level = get_audio_level
        self._on_overlay_cancel = on_overlay_cancel
        self._on_overlay_confirm = on_overlay_confirm

        self._root = tk.Tk()
        self._root.title("SlopTypeLess")
        self._root.withdraw()

        self._dashboard: Optional[DashboardWindow] = (
            DashboardWindow(self._root, dashboard_callbacks)
            if dashboard_callbacks is not None
            else None
        )
        self._popup: Optional[tk.Toplevel] = None
        self._popup_text: Optional[tk.Text] = None

        # Compute crisp DPI-scaled compact capsule dimensions (matches TypeLess reference!)
        try:
            dpi_scale = max(1.0, min(2.5, self._root.winfo_fpixels("1i") / 96.0))
        except Exception:
            dpi_scale = 1.0
        self._dpi_scale = dpi_scale
        self._hud_w = int(round(148 * dpi_scale))
        self._hud_h = int(round(42 * dpi_scale))

        self._capsule_renderer: Optional[_CapsuleRenderer] = None
        self._hud: Optional[tk.Toplevel] = None
        self._hud_label: Optional[tk.Label] = None
        self._hud_photo: Optional[ImageTk.PhotoImage] = None
        self._hud_mode: Optional[str] = None  # None | "recording" | "transcribing"
        self._hud_position: str = "bottom"
        self._hud_hover: Optional[str] = None  # None | "cancel" | "confirm"
        self._hud_anim_job: Optional[str] = None
        self._hud_bar_levels: list[float] = [v * 0.25 for v in _WAVE_ENVELOPE]

        self._stopped = False
        self._root.after(25, self._drain_queue)

    def run_mainloop(self) -> None:
        """Start the blocking Tk event loop on the main thread."""
        self._root.mainloop()

    def shutdown(self) -> None:
        """Thread-safe request to close all windows and exit mainloop."""
        self._queue.put(("shutdown", ()))

    def show_recording_overlay(self, hint: str = "", position: str = "bottom") -> None:
        """Thread-safe request to display the TypeLess-style recording capsule."""
        self._queue.put(("show_recording", (hint, position)))

    def show_transcribing_overlay(self, position: str = "bottom") -> None:
        """Thread-safe request to display the transcribing wave animation."""
        self._queue.put(("show_transcribing", (position,)))

    def hide_hud(self) -> None:
        """Thread-safe request to hide the recording capsule."""
        self._queue.put(("hide_hud", ()))

    def show_result_popup(self, text: str) -> None:
        """Thread-safe request to open Scenario B always-on-top editable result popup."""
        self._queue.put(("show_popup", (text,)))

    def show_dashboard(self, auto_test_api: bool = False) -> None:
        """Thread-safe request to open or raise the main TypeLess-style dashboard."""
        self._queue.put(("show_dashboard", (auto_test_api,)))

    def refresh_dashboard(self) -> None:
        """Thread-safe request to refresh dashboard stats, history, and settings."""
        self._queue.put(("refresh_dashboard", ()))

    def notify_app_state(self, state: str) -> None:
        """Thread-safe request to update live recording/idle badge on dashboard."""
        self._queue.put(("notify_app_state", (state,)))

    def stop_mic_test_now(self) -> None:
        """Immediately release the dashboard's temporary mic monitor from any thread."""
        if self._dashboard is not None:
            self._dashboard._mic_monitor.stop()

    def _drain_queue(self) -> None:
        if self._stopped:
            return
        try:
            while True:
                cmd, args = self._queue.get_nowait()
                if cmd == "shutdown":
                    self._handle_shutdown()
                    return
                elif cmd == "show_recording":
                    if self._dashboard is not None:
                        self._dashboard.stop_mic_test()
                    self._handle_show_overlay("recording", position=args[1])
                elif cmd == "show_transcribing":
                    self._handle_show_overlay("transcribing", position=args[0])
                elif cmd == "hide_hud":
                    self._handle_hide_hud()
                elif cmd == "show_popup":
                    self._handle_show_popup(*args)
                elif cmd == "show_dashboard":
                    if self._dashboard is not None:
                        self._dashboard.show(auto_test_api=args[0])
                elif cmd == "refresh_dashboard":
                    if self._dashboard is not None:
                        self._dashboard.refresh_data()
                elif cmd == "notify_app_state":
                    if self._dashboard is not None:
                        self._dashboard.notify_app_state(args[0])
        except queue.Empty:
            pass
        except Exception:
            logger.exception("Error processing UI queue event")

        if not self._stopped:
            self._root.after(25, self._drain_queue)

    def _handle_shutdown(self) -> None:
        self._stopped = True
        if self._dashboard is not None:
            self._dashboard.destroy()
        self._close_popup()
        self._handle_hide_hud()
        try:
            self._root.quit()
            self._root.destroy()
        except Exception:
            pass

    # --- TypeLess-Style Bottom Recording / Transcribing Capsule ---

    def _hit_test_capsule(self, x: int, y: int) -> Optional[str]:
        """Determine whether (x, y) is over the left 'X' button or right checkmark button."""
        if self._hud_mode != "recording":
            return None
        cy = self._hud_h / 2.0
        btn_r = self._hud_h * 0.42
        left_cx = self._hud_h * 0.50
        right_cx = self._hud_w - self._hud_h * 0.50
        if (x - left_cx) ** 2 + (y - cy) ** 2 <= btn_r ** 2:
            return "cancel"
        if (x - right_cx) ** 2 + (y - cy) ** 2 <= btn_r ** 2:
            return "confirm"
        return None

    def _ensure_hud(self) -> None:
        if self._hud is not None and self._hud.winfo_exists():
            return

        if self._capsule_renderer is None:
            self._capsule_renderer = _CapsuleRenderer(self._hud_w, self._hud_h)

        hud = tk.Toplevel(self._root)
        hud.overrideredirect(True)
        hud.attributes("-topmost", True)
        hud.configure(bg=_CHROMA_KEY)
        try:
            hud.wm_attributes("-transparentcolor", _CHROMA_KEY)
        except Exception:
            pass

        lbl = tk.Label(hud, bg=_CHROMA_KEY, bd=0, highlightthickness=0)
        lbl.pack(fill="both", expand=True)

        def on_motion(event: tk.Event) -> None:
            hit = self._hit_test_capsule(event.x, event.y)
            if hit != self._hud_hover:
                self._hud_hover = hit
                lbl.configure(cursor="hand2" if hit else "")

        def on_leave(_event: tk.Event) -> None:
            if self._hud_hover is not None:
                self._hud_hover = None
                lbl.configure(cursor="")

        def on_click(event: tk.Event) -> None:
            hit = self._hit_test_capsule(event.x, event.y)
            if hit == "cancel" and self._on_overlay_cancel:
                self._on_overlay_cancel()
            elif hit == "confirm" and self._on_overlay_confirm:
                self._on_overlay_confirm()

        lbl.bind("<Motion>", on_motion)
        lbl.bind("<Leave>", on_leave)
        lbl.bind("<Button-1>", on_click)

        hud.withdraw()
        _make_window_no_activate(hud)

        self._hud = hud
        self._hud_label = lbl

    def _render_capsule_now(self) -> None:
        if (
            self._capsule_renderer is None
            or self._hud_label is None
            or not self._hud_label.winfo_exists()
            or self._hud_mode is None
        ):
            return
        pil_img = self._capsule_renderer.render_frame(
            mode=self._hud_mode,
            bar_levels=self._hud_bar_levels,
            hover=self._hud_hover,
        )
        photo = ImageTk.PhotoImage(pil_img)
        self._hud_label.configure(image=photo)
        self._hud_photo = photo  # Keep strong reference

    def _handle_show_overlay(self, mode: str, position: str) -> None:
        self._ensure_hud()
        assert self._hud is not None

        self._hud_mode = mode
        self._hud_position = position
        self._hud_hover = None
        if mode == "recording":
            self._hud_bar_levels = [v * 0.25 for v in _WAVE_ENVELOPE]

        self._render_capsule_now()

        # Position cleanly at bottom-center right above taskbar (default) or top-center
        w, h = self._hud_w, self._hud_h
        mon_x, mon_y, mon_w, mon_h = _get_active_monitor_work_area(self._root)
        pos_x = mon_x + (mon_w - w) // 2
        if position == "top":
            pos_y = mon_y + int(18 * self._dpi_scale)
        else:
            pos_y = mon_y + mon_h - h - int(8 * self._dpi_scale)
        self._hud.geometry(f"{w}x{h}+{pos_x}+{pos_y}")

        # Show without stealing focus via Win32 SW_SHOWNOACTIVATE
        target_hwnd = _make_window_no_activate(self._hud)
        if target_hwnd:
            user32.ShowWindow(target_hwnd, SW_SHOWNOACTIVATE)
            user32.SetWindowPos(
                target_hwnd,
                HWND_TOPMOST,
                pos_x,
                pos_y,
                w,
                h,
                SWP_NOACTIVATE,
            )
        else:
            self._hud.deiconify()

        self._schedule_overlay_animation()

    def _schedule_overlay_animation(self) -> None:
        if self._hud_anim_job is not None:
            try:
                self._root.after_cancel(self._hud_anim_job)
            except Exception:
                pass
            self._hud_anim_job = None
        if self._hud_mode is not None and not self._stopped:
            self._hud_anim_job = self._root.after(42, self._tick_overlay_animation)

    def _tick_overlay_animation(self) -> None:
        self._hud_anim_job = None
        if self._stopped or self._hud_mode is None:
            return

        now = time.monotonic()
        if self._hud_mode == "recording":
            mic_level = self._get_audio_level() if self._get_audio_level else 0.15
            # Smooth bell-curve voice waveform reacting organically to live mic volume
            for i, env in enumerate(_WAVE_ENVELOPE):
                # Subtle organic motion even during pauses; dramatic peaks when speaking
                ripple = 0.72 + 0.28 * math.sin(now * 11.5 + i * 0.85)
                energy = 0.10 + (mic_level ** 0.75) * 0.92
                target = max(0.05, min(1.0, energy * env * ripple))
                self._hud_bar_levels[i] = self._hud_bar_levels[i] * 0.42 + target * 0.58
        elif self._hud_mode == "transcribing":
            # Smooth traveling wave shimmer across the 10 bars while Gemini processes
            for i, env in enumerate(_WAVE_ENVELOPE):
                phase = (math.sin(now * 7.5 - i * 0.65) + 1.0) * 0.5
                self._hud_bar_levels[i] = (0.12 + 0.68 * phase) * (0.45 + 0.55 * env)

        self._render_capsule_now()
        self._hud_anim_job = self._root.after(42, self._tick_overlay_animation)

    def _handle_hide_hud(self) -> None:
        self._hud_mode = None
        self._hud_hover = None
        if self._hud_anim_job is not None:
            try:
                self._root.after_cancel(self._hud_anim_job)
            except Exception:
                pass
            self._hud_anim_job = None
        if self._hud is not None and self._hud.winfo_exists():
            self._hud.withdraw()

    # --- Scenario B: Always-on-Top Editable Result Popup ---

    def _close_popup(self) -> None:
        if self._popup is not None:
            try:
                if self._popup.winfo_exists():
                    self._popup.destroy()
            except Exception:
                pass
            self._popup = None
            self._popup_text = None

    def _handle_show_popup(self, text: str) -> None:
        self._close_popup()

        bg_outer = "#3B3B4A"
        bg_main = "#1E1E26"
        bg_header = "#252530"
        bg_input = "#14141A"
        fg_primary = "#F4F4F7"
        fg_muted = "#9CA3AF"
        accent_bg = "#2563EB"
        accent_hover = "#1D4ED8"
        close_bg = "#353545"
        close_hover = "#46465A"

        win = tk.Toplevel(self._root)
        win.title("SlopTypeLess — 轉錄結果")
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=bg_outer)

        container = tk.Frame(win, bg=bg_main)
        container.pack(fill="both", expand=True, padx=1, pady=1)

        # Draggable header bar
        header = tk.Frame(container, bg=bg_header, padx=14, pady=9)
        header.pack(fill="x")

        title_lbl = tk.Label(
            header,
            text="SlopTypeLess · 語音轉錄結果",
            fg=fg_primary,
            bg=bg_header,
            font=("Microsoft JhengHei UI", 10, "bold"),
        )
        title_lbl.pack(side="left")

        hint_lbl = tk.Label(
            header,
            text="Enter 複製 · Shift+Enter 換行 · Esc 關閉",
            fg=fg_muted,
            bg=bg_header,
            font=("Microsoft JhengHei UI", 8),
        )
        hint_lbl.pack(side="right")

        drag_state = {"x": 0, "y": 0}

        def start_drag(event: tk.Event) -> None:
            drag_state["x"] = event.x_root - win.winfo_x()
            drag_state["y"] = event.y_root - win.winfo_y()

        def on_drag(event: tk.Event) -> None:
            nx = event.x_root - drag_state["x"]
            ny = event.y_root - drag_state["y"]
            win.geometry(f"+{nx}+{ny}")

        for widget in (header, title_lbl, hint_lbl):
            widget.bind("<Button-1>", start_drag)
            widget.bind("<B1-Motion>", on_drag)

        # Editable text area with scrollbar
        body = tk.Frame(container, bg=bg_main, padx=14, pady=12)
        body.pack(fill="both", expand=True)

        text_frame = tk.Frame(body, bg="#2E2E3B", padx=1, pady=1)
        text_frame.pack(fill="both", expand=True)

        text_widget = tk.Text(
            text_frame,
            wrap="word",
            height=6,
            width=52,
            bg=bg_input,
            fg=fg_primary,
            insertbackground="#60A5FA",
            selectbackground="#2563EB",
            selectforeground="#FFFFFF",
            relief="flat",
            borderwidth=0,
            padx=10,
            pady=8,
            font=("Microsoft JhengHei UI", 11),
            undo=True,
        )
        scrollbar = tk.Scrollbar(text_frame, orient="vertical", command=text_widget.yview)
        text_widget.configure(yscrollcommand=scrollbar.set)
        text_widget.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        text_widget.insert("1.0", text)
        text_widget.mark_set("insert", "end")

        # Action bar
        footer = tk.Frame(container, bg=bg_main)
        footer.pack(fill="x", padx=14, pady=(0, 12))

        def do_copy(_event: Optional[tk.Event] = None) -> str:
            final_text = text_widget.get("1.0", "end-1c")
            try:
                set_clipboard_text(final_text, exclude_from_history=False)
            except Exception as exc:
                logger.exception("Failed to copy popup text to clipboard")
                if self._on_copy_error:
                    self._on_copy_error(f"複製到剪貼簿失敗：{exc}")
            self._close_popup()
            return "break"

        def do_close(_event: Optional[tk.Event] = None) -> str:
            self._close_popup()
            return "break"

        def on_return(event: tk.Event) -> Optional[str]:
            # Shift+Enter inserts a newline for editing; bare Enter copies & closes
            if event.state & 0x0001:
                return None
            return do_copy(event)

        def on_select_all(_event: tk.Event) -> str:
            text_widget.tag_add("sel", "1.0", "end-1c")
            return "break"

        close_btn = tk.Button(
            footer,
            text="關閉 (Esc)",
            command=do_close,
            bg=close_bg,
            fg=fg_primary,
            activebackground=close_hover,
            activeforeground=fg_primary,
            relief="flat",
            borderwidth=0,
            padx=16,
            pady=6,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9),
        )
        close_btn.pack(side="right", padx=(8, 0))

        copy_btn = tk.Button(
            footer,
            text="複製 (Enter)",
            command=do_copy,
            bg=accent_bg,
            fg="#FFFFFF",
            activebackground=accent_hover,
            activeforeground="#FFFFFF",
            relief="flat",
            borderwidth=0,
            padx=18,
            pady=6,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9, "bold"),
        )
        copy_btn.pack(side="right")

        # Keyboard bindings
        win.bind("<Escape>", do_close)
        text_widget.bind("<Escape>", do_close)
        text_widget.bind("<Return>", on_return)
        text_widget.bind("<KP_Enter>", on_return)
        text_widget.bind("<Control-a>", on_select_all)
        text_widget.bind("<Control-A>", on_select_all)

        # Position prominently on the active monitor
        win.update_idletasks()
        w = max(520, win.winfo_reqwidth())
        h = max(220, win.winfo_reqheight())
        mon_x, mon_y, mon_w, mon_h = _get_active_monitor_work_area(self._root)
        pos_x = mon_x + (mon_w - w) // 2
        pos_y = mon_y + int((mon_h - h) * 0.55)
        win.geometry(f"{w}x{h}+{pos_x}+{pos_y}")

        win.deiconify()
        win.lift()
        win.attributes("-topmost", True)
        try:
            hwnd = win.winfo_id()
            parent = user32.GetParent(hwnd)
            user32.SetForegroundWindow(parent if parent else hwnd)
        except Exception:
            pass
        win.focus_force()
        text_widget.focus_set()

        self._popup = win
        self._popup_text = text_widget
