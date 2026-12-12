"""TypeLess-inspired local dark-mode dashboard window for SlopTypeLess.

Runs on the main Tkinter thread inside UIManager. Closing the window minimizes it
to the Windows System Tray while voice dictation continues running in the background.
"""

from __future__ import annotations

import ctypes
import logging
import threading
import tkinter as tk
from tkinter import ttk
from typing import Callable, Optional

from PIL import ImageTk

from . import __app_name__, __version__
from .audio import AudioDeviceInfo, AudioRecorderError, MicLevelMonitor, list_input_devices
from .clipboard import set_clipboard_text
from .config import (
    DEFAULT_MODEL,
    DEFAULT_SYSTEM_PROMPT,
    AppConfig,
    format_hotkey_display,
)
from .history import (
    HistoryEntry,
    UsageStats,
    format_char_count,
    format_duration_short,
)
from .transcriber import ConnectionTestResult
from .tray import TrayState, render_tray_icon

logger = logging.getLogger(__name__)

# Color palette inspired by Typeless dark mode
BG_CANVAS = "#19191B"
BG_SIDEBAR = "#202024"
BG_CARD = "#25252A"
BG_CARD_ALT = "#2B2B31"
BG_INPUT = "#18181C"
BG_KEYCAP = "#1B1B20"
BORDER_SUBTLE = "#33333B"
BORDER_KEYCAP = "#50505E"
NAV_ACTIVE = "#2E2E36"
NAV_HOVER = "#27272E"

FG_PRIMARY = "#F4F4F6"
FG_SECONDARY = "#A1A1AA"
FG_MUTED = "#71717A"

ACCENT_BLUE = "#3B6EF6"
ACCENT_BLUE_HOVER = "#2D5BE0"
COLOR_GREEN = "#22C55E"
COLOR_AMBER = "#F59E0B"
COLOR_RED = "#EF4444"

DEFAULT_MIC_LABEL = "系統預設麥克風"

PRESET_MODELS = [
    "gemini-transcribe-1",
    "gemini-3.5-transcribe",
    "gemini-2.5-flash",
    "gemini-3.5-flash",
    "gemini-3.8-flash",
    "gemini-flash-latest",
]

PRESET_HOTKEYS = [
    ("Right Alt", "right_alt"),
    ("Left Alt", "left_alt"),
    ("Right Ctrl", "right_ctrl"),
    ("Left Ctrl", "left_ctrl"),
    ("Right Shift", "right_shift"),
    ("Caps Lock", "caps_lock"),
    ("F8", "f8"),
    ("F9", "f9"),
    ("F10", "f10"),
    ("F13", "f13"),
    ("Insert", "insert"),
    ("Pause", "pause"),
    ("Scroll Lock", "scroll_lock"),
]


def _apply_dark_title_bar(win: tk.Toplevel) -> None:
    """Enable Windows 10/11 dark title bar (DWMWA_USE_IMMERSIVE_DARK_MODE)."""
    try:
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        value = ctypes.c_int(1)
        dwmapi = ctypes.windll.dwmapi
        for attr in (20, 19):
            res = dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_int(attr),
                ctypes.byref(value),
                ctypes.sizeof(value),
            )
            if res == 0:
                break
    except Exception:
        logger.debug("Dark title bar attribute not supported", exc_info=True)


def _configure_dark_ttk_styles(root: tk.Misc) -> None:
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass

    style.configure(
        "Dark.TCombobox",
        fieldbackground=BG_INPUT,
        background=BG_CARD_ALT,
        foreground=FG_PRIMARY,
        arrowcolor=FG_SECONDARY,
        bordercolor=BORDER_SUBTLE,
        lightcolor=BORDER_SUBTLE,
        darkcolor=BORDER_SUBTLE,
        selectbackground=ACCENT_BLUE,
        selectforeground="#FFFFFF",
        padding=6,
    )
    style.map(
        "Dark.TCombobox",
        fieldbackground=[("readonly", BG_INPUT), ("disabled", BG_CARD)],
        foreground=[("readonly", FG_PRIMARY)],
        background=[("active", NAV_ACTIVE)],
    )
    style.configure(
        "Dark.Vertical.TScrollbar",
        background=BG_CARD_ALT,
        troughcolor=BG_CANVAS,
        bordercolor=BG_CANVAS,
        arrowcolor=FG_MUTED,
        relief="flat",
    )


class DashboardCallbacks:
    """Bridge callbacks provided by SlopTypeLessApp to the Dashboard UI."""

    def __init__(
        self,
        get_config: Callable[[], AppConfig],
        apply_config: Callable[[AppConfig], None],
        test_api_connection: Callable[[], ConnectionTestResult],
        get_stats_and_history: Callable[[], tuple[UsageStats, list[HistoryEntry]]],
        clear_history: Callable[[], None],
        is_autostart_enabled: Callable[[], bool],
        set_autostart_enabled: Callable[[bool], None],
        open_config_file: Callable[[], None],
        open_log_file: Callable[[], None],
        on_minimized_to_tray: Callable[[], None],
    ) -> None:
        self.get_config = get_config
        self.apply_config = apply_config
        self.test_api_connection = test_api_connection
        self.get_stats_and_history = get_stats_and_history
        self.clear_history = clear_history
        self.is_autostart_enabled = is_autostart_enabled
        self.set_autostart_enabled = set_autostart_enabled
        self.open_config_file = open_config_file
        self.open_log_file = open_log_file
        self.on_minimized_to_tray = on_minimized_to_tray


class DashboardWindow:
    """Main local settings, microphone selector, API tester, history, and stats window."""

    def __init__(self, root: tk.Tk, callbacks: DashboardCallbacks) -> None:
        self._root = root
        self._cb = callbacks
        self._win: Optional[tk.Toplevel] = None
        self._active_tab = "home"
        self._first_minimize_notified = False
        self._app_state = "idle"

        # Connection test state
        self._api_status = "unknown"  # "connected" | "warning" | "error" | "missing_key" | "testing" | "unknown"
        self._api_message = "尚未測試連線"
        self._testing_api = False

        # Live microphone test monitor
        self._mic_monitor = MicLevelMonitor()
        self._mic_meter_job: Optional[str] = None
        self._input_devices: list[AudioDeviceInfo] = []

        # Keep Tk image references alive
        self._brand_photo: Optional[ImageTk.PhotoImage] = None

        # Widget references refreshed dynamically
        self._nav_buttons: dict[str, tk.Frame] = {}
        self._nav_labels: dict[str, tk.Label] = {}
        self._pages: dict[str, tk.Frame] = {}

        # Sidebar API badge widgets
        self._sidebar_dot: Optional[tk.Label] = None
        self._sidebar_api_status: Optional[tk.Label] = None
        self._sidebar_model_lbl: Optional[tk.Label] = None
        self._sidebar_test_btn: Optional[tk.Button] = None

        # Home widgets
        self._home_hotkey_keycap: Optional[tk.Label] = None
        self._home_mode_desc: Optional[tk.Label] = None
        self._toggle_mode_btn: Optional[tk.Button] = None
        self._hold_mode_btn: Optional[tk.Button] = None
        self._mic_var: Optional[tk.StringVar] = None
        self._mic_combo: Optional[ttk.Combobox] = None
        self._mic_test_btn: Optional[tk.Button] = None
        self._mic_meter_canvas: Optional[tk.Canvas] = None
        self._mic_meter_bar_id: Optional[int] = None
        self._mic_status_lbl: Optional[tk.Label] = None

        self._api_key_var: Optional[tk.StringVar] = None
        self._api_key_entry: Optional[tk.Entry] = None
        self._api_key_shown = False
        self._model_var: Optional[tk.StringVar] = None
        self._home_api_dot: Optional[tk.Label] = None
        self._home_api_msg: Optional[tk.Label] = None
        self._home_save_test_btn: Optional[tk.Button] = None

        # Stats widgets
        self._stat_duration_lbl: Optional[tk.Label] = None
        self._stat_chars_lbl: Optional[tk.Label] = None
        self._stat_cpm_lbl: Optional[tk.Label] = None
        self._stat_saved_lbl: Optional[tk.Label] = None
        self._stat_sessions_lbl: Optional[tk.Label] = None
        self._live_state_dot: Optional[tk.Label] = None
        self._live_state_lbl: Optional[tk.Label] = None

        self._autostart_var: Optional[tk.BooleanVar] = None
        self._hud_var: Optional[tk.BooleanVar] = None
        self._sound_var: Optional[tk.BooleanVar] = None

        # History & Dictionary containers
        self._history_list_frame: Optional[tk.Frame] = None
        self._dict_entry_var: Optional[tk.StringVar] = None
        self._dict_list_frame: Optional[tk.Frame] = None

        # Advanced settings vars
        self._adv_hotkey_var: Optional[tk.StringVar] = None
        self._adv_mode_var: Optional[tk.StringVar] = None
        self._adv_overlay_pos_var: Optional[tk.StringVar] = None
        self._adv_api_mode_var: Optional[tk.StringVar] = None
        self._adv_min_hold_var: Optional[tk.StringVar] = None
        self._adv_timeout_var: Optional[tk.StringVar] = None
        self._adv_paste_delay_var: Optional[tk.StringVar] = None
        self._adv_force_popup_var: Optional[tk.BooleanVar] = None
        self._adv_prompt_text: Optional[tk.Text] = None
        self._adv_save_status: Optional[tk.Label] = None

    def show(self, auto_test_api: bool = False) -> None:
        """Create (if needed) and show/raise the dashboard window."""
        if self._win is None or not self._win.winfo_exists():
            self._build_window()
        else:
            self._sync_from_state()

        assert self._win is not None
        self._win.deiconify()
        self._win.lift()
        self._win.focus_force()

        if auto_test_api and self._api_status == "unknown":
            cfg = self._cb.get_config()
            key, _ = cfg.resolve_api_key()
            if key:
                self._trigger_api_test()
            else:
                self._update_api_status_ui(
                    "missing_key",
                    "尚未設定 Gemini API Key，請填入後點擊「儲存並測試連線」。",
                )

    def hide(self) -> None:
        self.stop_mic_test()
        if self._win is not None and self._win.winfo_exists():
            self._win.withdraw()

    def destroy(self) -> None:
        self.stop_mic_test()
        if self._win is not None:
            try:
                if self._win.winfo_exists():
                    self._win.destroy()
            except Exception:
                pass
            self._win = None

    def stop_mic_test(self) -> None:
        """Ensure the temporary mic level tester releases the mic cleanly."""
        if self._mic_meter_job is not None:
            try:
                self._root.after_cancel(self._mic_meter_job)
            except Exception:
                pass
            self._mic_meter_job = None
        self._mic_monitor.stop()
        if self._mic_test_btn is not None and self._mic_test_btn.winfo_exists():
            self._mic_test_btn.configure(text="測試麥克風", bg=BG_CARD_ALT)
        if self._mic_meter_canvas is not None and self._mic_meter_canvas.winfo_exists():
            if self._mic_meter_bar_id is not None:
                self._mic_meter_canvas.coords(self._mic_meter_bar_id, 0, 0, 0, 10)

    def notify_app_state(self, state: str) -> None:
        self._app_state = state
        if state == "recording":
            # Never let the UI mic tester conflict with real dictation recording
            self.stop_mic_test()
        self._update_live_state_label()

    def refresh_data(self) -> None:
        """Refresh statistics, history, and config values if window is instantiated."""
        if self._win is None or not self._win.winfo_exists():
            return
        self._sync_from_state()

    # --- Window Construction ---

    def _build_window(self) -> None:
        _configure_dark_ttk_styles(self._root)

        win = tk.Toplevel(self._root)
        win.title(f"{__app_name__}")
        win.configure(bg=BG_CANVAS)
        win.geometry("980x640")
        win.minsize(840, 560)
        win.protocol("WM_DELETE_WINDOW", self._on_close_to_tray)

        # Configure Tk dropdown listbox colors globally for dark comboboxes
        win.option_add("*TCombobox*Listbox.background", BG_CARD)
        win.option_add("*TCombobox*Listbox.foreground", FG_PRIMARY)
        win.option_add("*TCombobox*Listbox.selectBackground", ACCENT_BLUE)
        win.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")

        try:
            brand_img = render_tray_icon(TrayState.IDLE, size=28)
            self._brand_photo = ImageTk.PhotoImage(brand_img)
            win.iconphoto(False, self._brand_photo)
        except Exception:
            self._brand_photo = None

        self._win = win
        _apply_dark_title_bar(win)

        # Center window on screen
        win.update_idletasks()
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        x = max(20, (sw - 980) // 2)
        y = max(20, (sh - 640) // 2)
        win.geometry(f"980x640+{x}+{y}")

        # Main 2-pane layout: Left Sidebar + Right Content Area
        sidebar = tk.Frame(win, bg=BG_SIDEBAR, width=212)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        divider = tk.Frame(win, bg="#2A2A30", width=1)
        divider.pack(side="left", fill="y")

        content_host = tk.Frame(win, bg=BG_CANVAS)
        content_host.pack(side="left", fill="both", expand=True)

        self._build_sidebar(sidebar)
        self._build_home_page(content_host)
        self._build_history_page(content_host)
        self._build_dictionary_page(content_host)
        self._build_settings_page(content_host)

        self._select_tab("home")
        self._sync_from_state()

    def _on_close_to_tray(self) -> None:
        self.hide()
        if not self._first_minimize_notified:
            self._first_minimize_notified = True
            self._cb.on_minimized_to_tray()

    def _build_sidebar(self, parent: tk.Frame) -> None:
        # Brand header ("SlopTypeLess  Local")
        brand_row = tk.Frame(parent, bg=BG_SIDEBAR)
        brand_row.pack(fill="x", padx=16, pady=(20, 18))

        if self._brand_photo is not None:
            tk.Label(brand_row, image=self._brand_photo, bg=BG_SIDEBAR).pack(side="left", padx=(0, 8))

        tk.Label(
            brand_row,
            text=__app_name__,
            fg=FG_PRIMARY,
            bg=BG_SIDEBAR,
            font=("Segoe UI", 12, "bold"),
        ).pack(side="left")

        badge = tk.Label(
            brand_row,
            text="Local",
            fg=FG_SECONDARY,
            bg="#2E2E36",
            padx=6,
            pady=1,
            font=("Segoe UI", 8, "bold"),
        )
        badge.pack(side="left", padx=(6, 0))

        # Navigation items
        nav_items = [
            ("home", "⌂   首頁"),
            ("history", "⏱   歷史紀錄"),
            ("dictionary", "🕮   自訂字典"),
            ("settings", "⚙   進階設定"),
        ]
        nav_box = tk.Frame(parent, bg=BG_SIDEBAR)
        nav_box.pack(fill="x", padx=12)

        for key, label in nav_items:
            row = tk.Frame(nav_box, bg=BG_SIDEBAR, cursor="hand2")
            row.pack(fill="x", pady=2)
            lbl = tk.Label(
                row,
                text=label,
                fg=FG_SECONDARY,
                bg=BG_SIDEBAR,
                anchor="w",
                padx=12,
                pady=9,
                font=("Microsoft JhengHei UI", 10),
                cursor="hand2",
            )
            lbl.pack(fill="x")

            def _bind_nav(tab_key: str, frame: tk.Frame, text_lbl: tk.Label) -> None:
                for w in (frame, text_lbl):
                    w.bind("<Button-1>", lambda _e, k=tab_key: self._select_tab(k))
                    w.bind(
                        "<Enter>",
                        lambda _e, k=tab_key, f=frame, l=text_lbl: (
                            (f.configure(bg=NAV_HOVER), l.configure(bg=NAV_HOVER))
                            if self._active_tab != k
                            else None
                        ),
                    )
                    w.bind(
                        "<Leave>",
                        lambda _e, k=tab_key, f=frame, l=text_lbl: (
                            (f.configure(bg=BG_SIDEBAR), l.configure(bg=BG_SIDEBAR))
                            if self._active_tab != k
                            else None
                        ),
                    )

            _bind_nav(key, row, lbl)
            self._nav_buttons[key] = row
            self._nav_labels[key] = lbl

        # Spacer pushes API status card to bottom of sidebar
        tk.Frame(parent, bg=BG_SIDEBAR).pack(fill="both", expand=True)

        # Bottom-left API Connection Card (replaces SaaS upgrade card)
        api_card = tk.Frame(
            parent,
            bg=BG_CARD,
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
        )
        api_card.pack(fill="x", padx=12, pady=(8, 12))

        status_row = tk.Frame(api_card, bg=BG_CARD)
        status_row.pack(fill="x", padx=12, pady=(12, 4))

        self._sidebar_dot = tk.Label(
            status_row,
            text="●",
            fg=FG_MUTED,
            bg=BG_CARD,
            font=("Segoe UI", 10),
        )
        self._sidebar_dot.pack(side="left", padx=(0, 5))

        self._sidebar_api_status = tk.Label(
            status_row,
            text="API 尚未測試",
            fg=FG_PRIMARY,
            bg=BG_CARD,
            font=("Microsoft JhengHei UI", 9, "bold"),
        )
        self._sidebar_api_status.pack(side="left")

        self._sidebar_model_lbl = tk.Label(
            api_card,
            text=DEFAULT_MODEL,
            fg=FG_MUTED,
            bg=BG_CARD,
            anchor="w",
            font=("Consolas", 8),
        )
        self._sidebar_model_lbl.pack(fill="x", padx=12, pady=(0, 10))

        self._sidebar_test_btn = tk.Button(
            api_card,
            text="測試 API 連線",
            command=self._trigger_api_test,
            bg=ACCENT_BLUE,
            fg="#FFFFFF",
            activebackground=ACCENT_BLUE_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            borderwidth=0,
            pady=7,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9, "bold"),
        )
        self._sidebar_test_btn.pack(fill="x", padx=12, pady=(0, 12))

        # Bottom mini utility bar
        bottom_bar = tk.Frame(parent, bg=BG_SIDEBAR)
        bottom_bar.pack(fill="x", padx=14, pady=(0, 12))

        cfg_link = tk.Label(
            bottom_bar,
            text="設定檔",
            fg=FG_MUTED,
            bg=BG_SIDEBAR,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 8),
        )
        cfg_link.pack(side="left")
        cfg_link.bind("<Button-1>", lambda _e: self._cb.open_config_file())

        log_link = tk.Label(
            bottom_bar,
            text="記錄檔",
            fg=FG_MUTED,
            bg=BG_SIDEBAR,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 8),
        )
        log_link.pack(side="left", padx=(12, 0))
        log_link.bind("<Button-1>", lambda _e: self._cb.open_log_file())

        tk.Label(
            bottom_bar,
            text=f"v{__version__}",
            fg=FG_MUTED,
            bg=BG_SIDEBAR,
            font=("Segoe UI", 8),
        ).pack(side="right")

    def _select_tab(self, tab_key: str) -> None:
        self._active_tab = tab_key
        for k, page in self._pages.items():
            if k == tab_key:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()

        for k, frame in self._nav_buttons.items():
            lbl = self._nav_labels[k]
            if k == tab_key:
                frame.configure(bg=NAV_ACTIVE)
                lbl.configure(bg=NAV_ACTIVE, fg=FG_PRIMARY, font=("Microsoft JhengHei UI", 10, "bold"))
            else:
                frame.configure(bg=BG_SIDEBAR)
                lbl.configure(bg=BG_SIDEBAR, fg=FG_SECONDARY, font=("Microsoft JhengHei UI", 10))

        if tab_key == "history":
            self._render_history_list()
        elif tab_key == "dictionary":
            self._render_dictionary_list()

    # --- Helpers ---

    @staticmethod
    def _make_card(parent: tk.Misc) -> tk.Frame:
        return tk.Frame(
            parent,
            bg=BG_CARD,
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
        )

    @staticmethod
    def _make_keycap(parent: tk.Misc, text: str) -> tk.Label:
        return tk.Label(
            parent,
            text=text,
            fg=FG_PRIMARY,
            bg=BG_KEYCAP,
            highlightbackground=BORDER_KEYCAP,
            highlightthickness=1,
            padx=12,
            pady=4,
            font=("Segoe UI", 9, "bold"),
        )

    # --- Tab 1: Home (Typeless-Inspired Overview) ---

    def _build_home_page(self, parent: tk.Frame) -> None:
        page = tk.Frame(parent, bg=BG_CANVAS)
        self._pages["home"] = page

        # Hero title
        hero = tk.Frame(page, bg=BG_CANVAS)
        hero.pack(fill="x", padx=28, pady=(24, 16))
        tk.Label(
            hero,
            text="說話，不要打字",
            fg=FG_PRIMARY,
            bg=BG_CANVAS,
            font=("Microsoft JhengHei UI", 24, "bold"),
        ).pack(side="left")

        # 2-column body: main column (left) + stats column (right)
        body = tk.Frame(page, bg=BG_CANVAS)
        body.pack(fill="both", expand=True, padx=28, pady=(0, 20))

        left_col = tk.Frame(body, bg=BG_CANVAS)
        left_col.pack(side="left", fill="both", expand=True, padx=(0, 18))

        right_col = tk.Frame(body, bg=BG_CANVAS, width=230)
        right_col.pack(side="right", fill="y")
        right_col.pack_propagate(False)

        # ---- Card 1: Hotkey Overview (Typeless style) ----
        hk_card = self._make_card(left_col)
        hk_card.pack(fill="x", pady=(0, 14))

        row1 = tk.Frame(hk_card, bg=BG_CARD)
        row1.pack(fill="x", padx=18, pady=(14, 10))
        r1_left = tk.Frame(row1, bg=BG_CARD)
        r1_left.pack(side="left", fill="x", expand=True)
        tk.Label(
            r1_left,
            text="語音口述",
            fg=FG_PRIMARY,
            bg=BG_CARD,
            anchor="w",
            font=("Microsoft JhengHei UI", 11, "bold"),
        ).pack(fill="x")
        self._home_mode_desc = tk.Label(
            r1_left,
            text="按一下開啟錄音，再按一下結束 · 雜亂的想法 → 清晰的文字",
            fg=FG_SECONDARY,
            bg=BG_CARD,
            anchor="w",
            font=("Microsoft JhengHei UI", 9),
        )
        self._home_mode_desc.pack(fill="x", pady=(2, 0))
        self._home_hotkey_keycap = self._make_keycap(row1, "Right Alt")
        self._home_hotkey_keycap.pack(side="right", padx=(10, 0))

        tk.Frame(hk_card, bg="#303038", height=1).pack(fill="x", padx=18)

        row2 = tk.Frame(hk_card, bg=BG_CARD)
        row2.pack(fill="x", padx=18, pady=10)
        r2_left = tk.Frame(row2, bg=BG_CARD)
        r2_left.pack(side="left", fill="x", expand=True)
        tk.Label(
            r2_left,
            text="懸浮預覽視窗",
            fg=FG_PRIMARY,
            bg=BG_CARD,
            anchor="w",
            font=("Microsoft JhengHei UI", 10, "bold"),
        ).pack(fill="x")
        tk.Label(
            r2_left,
            text="非輸入框自動彈出 · Enter 複製並關閉 · Esc 直接關閉",
            fg=FG_SECONDARY,
            bg=BG_CARD,
            anchor="w",
            font=("Microsoft JhengHei UI", 9),
        ).pack(fill="x", pady=(2, 0))
        keycap_pair = tk.Frame(row2, bg=BG_CARD)
        keycap_pair.pack(side="right")
        self._make_keycap(keycap_pair, "Enter").pack(side="left", padx=(0, 6))
        self._make_keycap(keycap_pair, "Esc").pack(side="left")

        tk.Frame(hk_card, bg="#303038", height=1).pack(fill="x", padx=18)

        row3 = tk.Frame(hk_card, bg=BG_CARD)
        row3.pack(fill="x", padx=18, pady=(10, 14))
        tk.Label(
            row3,
            text="錄音觸發方式",
            fg=FG_SECONDARY,
            bg=BG_CARD,
            font=("Microsoft JhengHei UI", 9, "bold"),
        ).pack(side="left")

        mode_seg = tk.Frame(row3, bg=BG_INPUT, padx=3, pady=3)
        mode_seg.pack(side="right")
        self._toggle_mode_btn = tk.Button(
            mode_seg,
            text="點擊切換 (Toggle)",
            command=lambda: self._quick_set_trigger_mode("toggle"),
            relief="flat",
            borderwidth=0,
            padx=10,
            pady=4,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9),
        )
        self._toggle_mode_btn.pack(side="left", padx=(0, 2))
        self._hold_mode_btn = tk.Button(
            mode_seg,
            text="按住說話 (Hold)",
            command=lambda: self._quick_set_trigger_mode("hold"),
            relief="flat",
            borderwidth=0,
            padx=10,
            pady=4,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9),
        )
        self._hold_mode_btn.pack(side="left")

        # ---- Card 2: Microphone Selection & Live Test ----
        mic_card = self._make_card(left_col)
        mic_card.pack(fill="x", pady=(0, 14))

        mic_hdr = tk.Frame(mic_card, bg=BG_CARD)
        mic_hdr.pack(fill="x", padx=18, pady=(14, 8))
        tk.Label(
            mic_hdr,
            text="🎙  麥克風設定",
            fg=FG_PRIMARY,
            bg=BG_CARD,
            font=("Microsoft JhengHei UI", 10, "bold"),
        ).pack(side="left")

        refresh_btn = tk.Button(
            mic_hdr,
            text="重新偵測裝置",
            command=self._refresh_microphones,
            bg=BG_CARD_ALT,
            fg=FG_SECONDARY,
            activebackground=NAV_ACTIVE,
            activeforeground=FG_PRIMARY,
            relief="flat",
            borderwidth=0,
            padx=10,
            pady=3,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 8),
        )
        refresh_btn.pack(side="right")

        mic_row = tk.Frame(mic_card, bg=BG_CARD)
        mic_row.pack(fill="x", padx=18, pady=(0, 10))

        self._mic_var = tk.StringVar(value=DEFAULT_MIC_LABEL)
        self._mic_combo = ttk.Combobox(
            mic_row,
            textvariable=self._mic_var,
            state="readonly",
            style="Dark.TCombobox",
            font=("Microsoft JhengHei UI", 9),
        )
        self._mic_combo.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self._mic_combo.bind("<<ComboboxSelected>>", self._on_microphone_selected)

        self._mic_test_btn = tk.Button(
            mic_row,
            text="測試麥克風",
            command=self._toggle_mic_test,
            bg=BG_CARD_ALT,
            fg=FG_PRIMARY,
            activebackground=NAV_ACTIVE,
            activeforeground=FG_PRIMARY,
            relief="flat",
            borderwidth=0,
            padx=14,
            pady=6,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9),
        )
        self._mic_test_btn.pack(side="right")

        # Live audio input level meter bar
        meter_row = tk.Frame(mic_card, bg=BG_CARD)
        meter_row.pack(fill="x", padx=18, pady=(0, 12))
        self._mic_meter_canvas = tk.Canvas(
            meter_row,
            height=8,
            bg=BG_INPUT,
            highlightthickness=0,
            bd=0,
        )
        self._mic_meter_canvas.pack(fill="x")
        self._mic_meter_bar_id = self._mic_meter_canvas.create_rectangle(
            0, 0, 0, 8, fill=COLOR_GREEN, outline=""
        )

        self._mic_status_lbl = tk.Label(
            mic_card,
            text="選擇麥克風後會自動套用；點擊「測試麥克風」可檢視收音音量。",
            fg=FG_MUTED,
            bg=BG_CARD,
            anchor="w",
            font=("Microsoft JhengHei UI", 8),
        )
        self._mic_status_lbl.pack(fill="x", padx=18, pady=(0, 12))

        # ---- Card 3: Gemini API Quick Setup & Connection Check ----
        api_card = self._make_card(left_col)
        api_card.pack(fill="x")

        api_hdr = tk.Frame(api_card, bg=BG_CARD)
        api_hdr.pack(fill="x", padx=18, pady=(14, 10))
        tk.Label(
            api_hdr,
            text="🔌  Gemini API 連線",
            fg=FG_PRIMARY,
            bg=BG_CARD,
            font=("Microsoft JhengHei UI", 10, "bold"),
        ).pack(side="left")

        # API Key row
        key_row = tk.Frame(api_card, bg=BG_CARD)
        key_row.pack(fill="x", padx=18, pady=(0, 8))
        tk.Label(
            key_row,
            text="API Key",
            fg=FG_SECONDARY,
            bg=BG_CARD,
            width=8,
            anchor="w",
            font=("Microsoft JhengHei UI", 9),
        ).pack(side="left")

        self._api_key_var = tk.StringVar()
        self._api_key_entry = tk.Entry(
            key_row,
            textvariable=self._api_key_var,
            show="•",
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            insertbackground=FG_PRIMARY,
            relief="flat",
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            font=("Consolas", 9),
        )
        self._api_key_entry.pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 6))

        eye_btn = tk.Button(
            key_row,
            text="顯示",
            command=self._toggle_api_key_visibility,
            bg=BG_CARD_ALT,
            fg=FG_SECONDARY,
            activebackground=NAV_ACTIVE,
            activeforeground=FG_PRIMARY,
            relief="flat",
            borderwidth=0,
            padx=10,
            pady=5,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 8),
        )
        eye_btn.pack(side="right")
        self._eye_btn = eye_btn

        # Model row
        model_row = tk.Frame(api_card, bg=BG_CARD)
        model_row.pack(fill="x", padx=18, pady=(0, 10))
        tk.Label(
            model_row,
            text="轉錄模型",
            fg=FG_SECONDARY,
            bg=BG_CARD,
            width=8,
            anchor="w",
            font=("Microsoft JhengHei UI", 9),
        ).pack(side="left")

        self._model_var = tk.StringVar(value=DEFAULT_MODEL)
        model_combo = ttk.Combobox(
            model_row,
            textvariable=self._model_var,
            values=PRESET_MODELS,
            style="Dark.TCombobox",
            font=("Consolas", 9),
        )
        model_combo.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self._home_save_test_btn = tk.Button(
            model_row,
            text="儲存並測試連線",
            command=self._save_quick_api_and_test,
            bg=ACCENT_BLUE,
            fg="#FFFFFF",
            activebackground=ACCENT_BLUE_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            borderwidth=0,
            padx=14,
            pady=6,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9, "bold"),
        )
        self._home_save_test_btn.pack(side="right")

        # Connection status feedback row
        status_row = tk.Frame(api_card, bg=BG_CARD)
        status_row.pack(fill="x", padx=18, pady=(0, 14))
        self._home_api_dot = tk.Label(
            status_row,
            text="●",
            fg=FG_MUTED,
            bg=BG_CARD,
            font=("Segoe UI", 10),
        )
        self._home_api_dot.pack(side="left", padx=(0, 6))
        self._home_api_msg = tk.Label(
            status_row,
            text="留空時自動讀取系統環境變數 GEMINI_API_KEY",
            fg=FG_SECONDARY,
            bg=BG_CARD,
            anchor="w",
            justify="left",
            wraplength=460,
            font=("Microsoft JhengHei UI", 8),
        )
        self._home_api_msg.pack(side="left", fill="x", expand=True)

        # ---- Right Column: Usage Statistics Card (Typeless style) ----
        stats_card = self._make_card(right_col)
        stats_card.pack(fill="x", pady=(0, 14))

        def _stat_row(icon: str, initial: str) -> tk.Label:
            r = tk.Frame(stats_card, bg=BG_CARD)
            r.pack(fill="x", padx=16, pady=6)
            tk.Label(
                r,
                text=icon,
                fg=FG_SECONDARY,
                bg=BG_CARD,
                width=2,
                font=("Segoe UI", 11),
            ).pack(side="left", padx=(0, 8))
            lbl = tk.Label(
                r,
                text=initial,
                fg=FG_PRIMARY,
                bg=BG_CARD,
                anchor="w",
                font=("Microsoft JhengHei UI", 10, "bold"),
            )
            lbl.pack(side="left", fill="x", expand=True)
            return lbl

        tk.Frame(stats_card, bg=BG_CARD, height=6).pack()
        self._stat_duration_lbl = _stat_row("⏱", "0 sec")
        self._stat_chars_lbl = _stat_row("🎙", "0 字")
        self._stat_cpm_lbl = _stat_row("⚡", "-- 每分鐘字數")
        self._stat_saved_lbl = _stat_row("⏳", "0 sec 節省")
        self._stat_sessions_lbl = _stat_row("✓", "0 次轉錄")
        tk.Frame(stats_card, bg=BG_CARD, height=8).pack()

        # ---- Right Column Card 2: Quick System Toggles ----
        sys_card = self._make_card(right_col)
        sys_card.pack(fill="x")

        state_row = tk.Frame(sys_card, bg=BG_CARD)
        state_row.pack(fill="x", padx=16, pady=(14, 10))
        self._live_state_dot = tk.Label(
            state_row,
            text="●",
            fg=COLOR_GREEN,
            bg=BG_CARD,
            font=("Segoe UI", 10),
        )
        self._live_state_dot.pack(side="left", padx=(0, 6))
        self._live_state_lbl = tk.Label(
            state_row,
            text="背景監聽待機中",
            fg=FG_PRIMARY,
            bg=BG_CARD,
            font=("Microsoft JhengHei UI", 9, "bold"),
        )
        self._live_state_lbl.pack(side="left")

        tk.Frame(sys_card, bg="#303038", height=1).pack(fill="x", padx=16, pady=(0, 8))

        self._autostart_var = tk.BooleanVar(value=False)
        self._hud_var = tk.BooleanVar(value=True)
        self._sound_var = tk.BooleanVar(value=True)

        def _make_check(text: str, var: tk.BooleanVar, cmd: Callable[[], None]) -> None:
            cb = tk.Checkbutton(
                sys_card,
                text=text,
                variable=var,
                command=cmd,
                bg=BG_CARD,
                fg=FG_SECONDARY,
                activebackground=BG_CARD,
                activeforeground=FG_PRIMARY,
                selectcolor=BG_INPUT,
                anchor="w",
                cursor="hand2",
                font=("Microsoft JhengHei UI", 9),
            )
            cb.pack(fill="x", padx=14, pady=3)

        _make_check("開機自動啟動", self._autostart_var, self._on_toggle_autostart)
        _make_check("錄音懸浮膠囊 (Overlay)", self._hud_var, self._on_toggle_quick_options)
        _make_check("提示音回饋", self._sound_var, self._on_toggle_quick_options)

        tk.Label(
            sys_card,
            text="關閉視窗會常駐於右下角系統匣",
            fg=FG_MUTED,
            bg=BG_CARD,
            anchor="w",
            font=("Microsoft JhengHei UI", 8),
        ).pack(fill="x", padx=16, pady=(10, 14))

    # --- Tab 2: History ---

    def _build_history_page(self, parent: tk.Frame) -> None:
        page = tk.Frame(parent, bg=BG_CANVAS)
        self._pages["history"] = page

        hdr = tk.Frame(page, bg=BG_CANVAS)
        hdr.pack(fill="x", padx=28, pady=(24, 14))
        tk.Label(
            hdr,
            text="歷史紀錄",
            fg=FG_PRIMARY,
            bg=BG_CANVAS,
            font=("Microsoft JhengHei UI", 20, "bold"),
        ).pack(side="left")

        tk.Button(
            hdr,
            text="清空歷史紀錄",
            command=self._on_clear_history,
            bg=BG_CARD_ALT,
            fg=FG_SECONDARY,
            activebackground=NAV_ACTIVE,
            activeforeground=FG_PRIMARY,
            relief="flat",
            borderwidth=0,
            padx=12,
            pady=5,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9),
        ).pack(side="right")

        scroll_host = tk.Frame(page, bg=BG_CANVAS)
        scroll_host.pack(fill="both", expand=True, padx=28, pady=(0, 20))

        canvas = tk.Canvas(scroll_host, bg=BG_CANVAS, highlightthickness=0, bd=0)
        scrollbar = ttk.Scrollbar(
            scroll_host,
            orient="vertical",
            command=canvas.yview,
            style="Dark.Vertical.TScrollbar",
        )
        list_frame = tk.Frame(canvas, bg=BG_CANVAS)

        win_id = canvas.create_window((0, 0), window=list_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        list_frame.bind(
            "<Configure>",
            lambda _e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(win_id, width=e.width),
        )
        canvas.bind_all(
            "<MouseWheel>",
            lambda e: canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
            if self._active_tab == "history"
            else None,
        )

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self._history_list_frame = list_frame

    def _render_history_list(self) -> None:
        if self._history_list_frame is None or not self._history_list_frame.winfo_exists():
            return
        for child in self._history_list_frame.winfo_children():
            child.destroy()

        _stats, entries = self._cb.get_stats_and_history()
        if not entries:
            tk.Label(
                self._history_list_frame,
                text="目前還沒有轉錄紀錄。按下熱鍵開始口述後，結果會自動記錄在這裡。",
                fg=FG_MUTED,
                bg=BG_CANVAS,
                pady=40,
                font=("Microsoft JhengHei UI", 10),
            ).pack()
            return

        for entry in entries[:60]:
            card = self._make_card(self._history_list_frame)
            card.pack(fill="x", pady=(0, 10))

            meta = tk.Frame(card, bg=BG_CARD)
            meta.pack(fill="x", padx=14, pady=(10, 4))

            mode_badge = "直接貼上" if entry.delivery_mode == "paste" else "懸浮視窗"
            tk.Label(
                meta,
                text=f"{entry.timestamp}  ·  {entry.duration_seconds:.1f}s  ·  {entry.char_count} 字  ·  {mode_badge}",
                fg=FG_MUTED,
                bg=BG_CARD,
                font=("Microsoft JhengHei UI", 8),
            ).pack(side="left")

            copy_btn = tk.Button(
                meta,
                text="複製",
                bg=BG_CARD_ALT,
                fg=FG_PRIMARY,
                activebackground=ACCENT_BLUE,
                activeforeground="#FFFFFF",
                relief="flat",
                borderwidth=0,
                padx=10,
                pady=2,
                cursor="hand2",
                font=("Microsoft JhengHei UI", 8),
            )

            def _bind_copy(btn: tk.Button, txt: str) -> None:
                def _do() -> None:
                    try:
                        set_clipboard_text(txt, exclude_from_history=False)
                        btn.configure(text="已複製 ✓", bg=COLOR_GREEN, fg="#FFFFFF")
                        self._root.after(
                            1200,
                            lambda: btn.configure(text="複製", bg=BG_CARD_ALT, fg=FG_PRIMARY)
                            if btn.winfo_exists()
                            else None,
                        )
                    except Exception:
                        pass

                btn.configure(command=_do)

            _bind_copy(copy_btn, entry.text)
            copy_btn.pack(side="right")

            tk.Label(
                card,
                text=entry.text,
                fg=FG_PRIMARY,
                bg=BG_CARD,
                anchor="w",
                justify="left",
                wraplength=650,
                font=("Microsoft JhengHei UI", 10),
            ).pack(fill="x", padx=14, pady=(2, 12))

    # --- Tab 3: Custom Vocabulary Dictionary ---

    def _build_dictionary_page(self, parent: tk.Frame) -> None:
        page = tk.Frame(parent, bg=BG_CANVAS)
        self._pages["dictionary"] = page

        hdr = tk.Frame(page, bg=BG_CANVAS)
        hdr.pack(fill="x", padx=28, pady=(24, 6))
        tk.Label(
            hdr,
            text="自訂字典（專有名詞強化）",
            fg=FG_PRIMARY,
            bg=BG_CANVAS,
            font=("Microsoft JhengHei UI", 20, "bold"),
        ).pack(side="left")

        tk.Label(
            page,
            text="加入常用的英文縮寫、專案代號、人名或技術術語，系統會在轉錄時優先辨識這些詞彙。",
            fg=FG_SECONDARY,
            bg=BG_CANVAS,
            anchor="w",
            font=("Microsoft JhengHei UI", 9),
        ).pack(fill="x", padx=28, pady=(0, 14))

        add_card = self._make_card(page)
        add_card.pack(fill="x", padx=28, pady=(0, 14))
        add_row = tk.Frame(add_card, bg=BG_CARD)
        add_row.pack(fill="x", padx=14, pady=12)

        self._dict_entry_var = tk.StringVar()
        entry = tk.Entry(
            add_row,
            textvariable=self._dict_entry_var,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            insertbackground=FG_PRIMARY,
            relief="flat",
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            font=("Microsoft JhengHei UI", 10),
        )
        entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 10))
        entry.bind("<Return>", lambda _e: self._on_add_vocab())

        tk.Button(
            add_row,
            text="新增詞彙",
            command=self._on_add_vocab,
            bg=ACCENT_BLUE,
            fg="#FFFFFF",
            activebackground=ACCENT_BLUE_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            borderwidth=0,
            padx=16,
            pady=6,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9, "bold"),
        ).pack(side="right")

        self._dict_list_frame = tk.Frame(page, bg=BG_CANVAS)
        self._dict_list_frame.pack(fill="both", expand=True, padx=28, pady=(0, 20))

    def _render_dictionary_list(self) -> None:
        if self._dict_list_frame is None or not self._dict_list_frame.winfo_exists():
            return
        for child in self._dict_list_frame.winfo_children():
            child.destroy()

        vocab = self._cb.get_config().custom_vocabulary
        if not vocab:
            tk.Label(
                self._dict_list_frame,
                text="尚未加入任何自訂詞彙（例如：SlopTypeLess、Kubernetes、FastAPI）。",
                fg=FG_MUTED,
                bg=BG_CANVAS,
                pady=30,
                font=("Microsoft JhengHei UI", 10),
            ).pack()
            return

        for word in vocab:
            row = self._make_card(self._dict_list_frame)
            row.pack(fill="x", pady=(0, 6))
            inner = tk.Frame(row, bg=BG_CARD)
            inner.pack(fill="x", padx=14, pady=8)
            tk.Label(
                inner,
                text=word,
                fg=FG_PRIMARY,
                bg=BG_CARD,
                font=("Microsoft JhengHei UI", 10),
            ).pack(side="left")
            tk.Button(
                inner,
                text="移除",
                command=lambda w=word: self._on_remove_vocab(w),
                bg=BG_CARD_ALT,
                fg=FG_SECONDARY,
                activebackground=COLOR_RED,
                activeforeground="#FFFFFF",
                relief="flat",
                borderwidth=0,
                padx=10,
                pady=2,
                cursor="hand2",
                font=("Microsoft JhengHei UI", 8),
            ).pack(side="right")

    # --- Tab 4: Advanced Settings ---

    def _build_settings_page(self, parent: tk.Frame) -> None:
        page = tk.Frame(parent, bg=BG_CANVAS)
        self._pages["settings"] = page

        hdr = tk.Frame(page, bg=BG_CANVAS)
        hdr.pack(fill="x", padx=28, pady=(24, 14))
        tk.Label(
            hdr,
            text="進階設定",
            fg=FG_PRIMARY,
            bg=BG_CANVAS,
            font=("Microsoft JhengHei UI", 20, "bold"),
        ).pack(side="left")

        card = self._make_card(page)
        card.pack(fill="both", expand=True, padx=28, pady=(0, 20))

        grid = tk.Frame(card, bg=BG_CARD)
        grid.pack(fill="x", padx=18, pady=(16, 10))
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(3, weight=1)

        def _lbl(r: int, c: int, text: str) -> None:
            tk.Label(
                grid,
                text=text,
                fg=FG_SECONDARY,
                bg=BG_CARD,
                anchor="w",
                font=("Microsoft JhengHei UI", 9),
            ).grid(row=r, column=c, sticky="w", padx=(0 if c == 0 else 16, 8), pady=6)

        self._adv_hotkey_var = tk.StringVar()
        _lbl(0, 0, "觸發熱鍵")
        ttk.Combobox(
            grid,
            textvariable=self._adv_hotkey_var,
            values=[f"{label} ({code})" for label, code in PRESET_HOTKEYS],
            style="Dark.TCombobox",
            font=("Microsoft JhengHei UI", 9),
        ).grid(row=0, column=1, sticky="ew", pady=6)

        self._adv_mode_var = tk.StringVar()
        _lbl(0, 2, "觸發模式")
        ttk.Combobox(
            grid,
            textvariable=self._adv_mode_var,
            values=["toggle", "hold"],
            state="readonly",
            style="Dark.TCombobox",
            font=("Consolas", 9),
        ).grid(row=0, column=3, sticky="ew", pady=6)

        self._adv_overlay_pos_var = tk.StringVar()
        _lbl(1, 0, "Overlay 位置")
        ttk.Combobox(
            grid,
            textvariable=self._adv_overlay_pos_var,
            values=["top", "bottom"],
            state="readonly",
            style="Dark.TCombobox",
            font=("Consolas", 9),
        ).grid(row=1, column=1, sticky="ew", pady=6)

        self._adv_api_mode_var = tk.StringVar()
        _lbl(1, 2, "API 呼叫模式")
        ttk.Combobox(
            grid,
            textvariable=self._adv_api_mode_var,
            values=["auto", "interactions", "generate_content"],
            state="readonly",
            style="Dark.TCombobox",
            font=("Consolas", 9),
        ).grid(row=1, column=3, sticky="ew", pady=6)

        self._adv_min_hold_var = tk.StringVar()
        _lbl(2, 0, "最短錄音秒數")
        tk.Entry(
            grid,
            textvariable=self._adv_min_hold_var,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            insertbackground=FG_PRIMARY,
            relief="flat",
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            font=("Consolas", 9),
        ).grid(row=2, column=1, sticky="ew", ipady=5, pady=6)

        self._adv_timeout_var = tk.StringVar()
        _lbl(2, 2, "API 逾時秒數")
        tk.Entry(
            grid,
            textvariable=self._adv_timeout_var,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            insertbackground=FG_PRIMARY,
            relief="flat",
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            font=("Consolas", 9),
        ).grid(row=2, column=3, sticky="ew", ipady=5, pady=6)

        self._adv_paste_delay_var = tk.StringVar()
        _lbl(3, 0, "剪貼簿還原(ms)")
        tk.Entry(
            grid,
            textvariable=self._adv_paste_delay_var,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            insertbackground=FG_PRIMARY,
            relief="flat",
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            font=("Consolas", 9),
        ).grid(row=3, column=1, sticky="ew", ipady=5, pady=6)

        self._adv_force_popup_var = tk.BooleanVar()
        tk.Checkbutton(
            grid,
            text="一律以置頂懸浮視窗輸出（強制情境 B）",
            variable=self._adv_force_popup_var,
            bg=BG_CARD,
            fg=FG_SECONDARY,
            activebackground=BG_CARD,
            activeforeground=FG_PRIMARY,
            selectcolor=BG_INPUT,
            anchor="w",
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9),
        ).grid(row=3, column=2, columnspan=2, sticky="w", padx=(16, 0), pady=6)

        # System Prompt editor
        prompt_hdr = tk.Frame(card, bg=BG_CARD)
        prompt_hdr.pack(fill="x", padx=18, pady=(8, 4))
        tk.Label(
            prompt_hdr,
            text="順稿系統提示詞（System Prompt）",
            fg=FG_SECONDARY,
            bg=BG_CARD,
            font=("Microsoft JhengHei UI", 9, "bold"),
        ).pack(side="left")

        tk.Button(
            prompt_hdr,
            text="還原預設",
            command=self._reset_default_prompt,
            bg=BG_CARD_ALT,
            fg=FG_SECONDARY,
            activebackground=NAV_ACTIVE,
            activeforeground=FG_PRIMARY,
            relief="flat",
            borderwidth=0,
            padx=10,
            pady=2,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 8),
        ).pack(side="right")

        self._adv_prompt_text = tk.Text(
            card,
            height=7,
            wrap="word",
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            insertbackground=FG_PRIMARY,
            relief="flat",
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            padx=10,
            pady=8,
            font=("Microsoft JhengHei UI", 9),
        )
        self._adv_prompt_text.pack(fill="both", expand=True, padx=18, pady=(0, 12))

        footer = tk.Frame(card, bg=BG_CARD)
        footer.pack(fill="x", padx=18, pady=(0, 14))

        self._adv_save_status = tk.Label(
            footer,
            text="",
            fg=COLOR_GREEN,
            bg=BG_CARD,
            font=("Microsoft JhengHei UI", 9),
        )
        self._adv_save_status.pack(side="left")

        tk.Button(
            footer,
            text="儲存並套用設定",
            command=self._on_save_advanced_settings,
            bg=ACCENT_BLUE,
            fg="#FFFFFF",
            activebackground=ACCENT_BLUE_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            borderwidth=0,
            padx=18,
            pady=7,
            cursor="hand2",
            font=("Microsoft JhengHei UI", 9, "bold"),
        ).pack(side="right")

    # --- Sync & Actions ---

    def _sync_from_state(self) -> None:
        cfg = self._cb.get_config()

        # Hotkey & mode overview
        if self._home_hotkey_keycap:
            self._home_hotkey_keycap.configure(text=cfg.hotkey_label)
        if self._home_mode_desc:
            if cfg.trigger_mode == "toggle":
                self._home_mode_desc.configure(
                    text="按一下開始錄音，再按一下結束 · 雜亂的想法 → 清晰的文字"
                )
            else:
                self._home_mode_desc.configure(
                    text="按住開始錄音，放開立即結束 · 雜亂的想法 → 清晰的文字"
                )
        if self._toggle_mode_btn and self._hold_mode_btn:
            is_toggle = cfg.trigger_mode == "toggle"
            self._toggle_mode_btn.configure(
                bg=ACCENT_BLUE if is_toggle else BG_INPUT,
                fg="#FFFFFF" if is_toggle else FG_SECONDARY,
            )
            self._hold_mode_btn.configure(
                bg=ACCENT_BLUE if not is_toggle else BG_INPUT,
                fg="#FFFFFF" if not is_toggle else FG_SECONDARY,
            )

        # Microphones
        self._refresh_microphones(silent=True)

        # Quick API fields
        if self._api_key_var is not None:
            self._api_key_var.set(cfg.gemini_api_key)
        if self._model_var is not None:
            self._model_var.set(cfg.model)
        if self._sidebar_model_lbl is not None:
            self._sidebar_model_lbl.configure(text=cfg.model)

        # Toggles
        if self._autostart_var is not None:
            self._autostart_var.set(self._cb.is_autostart_enabled())
        if self._hud_var is not None:
            self._hud_var.set(cfg.show_status_hud)
        if self._sound_var is not None:
            self._sound_var.set(cfg.sound_feedback)

        # Usage stats
        stats, _entries = self._cb.get_stats_and_history()
        if self._stat_duration_lbl:
            self._stat_duration_lbl.configure(text=format_duration_short(stats.total_audio_seconds))
        if self._stat_chars_lbl:
            self._stat_chars_lbl.configure(text=format_char_count(stats.total_characters))
        if self._stat_cpm_lbl:
            cpm = int(round(stats.chars_per_minute))
            self._stat_cpm_lbl.configure(text=f"{cpm} 每分鐘字數" if cpm > 0 else "-- 每分鐘字數")
        if self._stat_saved_lbl:
            self._stat_saved_lbl.configure(
                text=f"{format_duration_short(stats.estimated_saved_seconds)} 節省"
            )
        if self._stat_sessions_lbl:
            self._stat_sessions_lbl.configure(text=f"{stats.total_sessions} 次轉錄")

        self._update_live_state_label()

        # Advanced fields
        if self._adv_hotkey_var is not None:
            matched = next(
                (f"{lbl} ({code})" for lbl, code in PRESET_HOTKEYS if code == cfg.hotkey.lower()),
                cfg.hotkey,
            )
            self._adv_hotkey_var.set(matched)
        if self._adv_mode_var is not None:
            self._adv_mode_var.set(cfg.trigger_mode)
        if self._adv_overlay_pos_var is not None:
            self._adv_overlay_pos_var.set(cfg.overlay_position)
        if self._adv_api_mode_var is not None:
            self._adv_api_mode_var.set(cfg.api_mode)
        if self._adv_min_hold_var is not None:
            self._adv_min_hold_var.set(str(cfg.min_hold_seconds))
        if self._adv_timeout_var is not None:
            self._adv_timeout_var.set(str(cfg.request_timeout_seconds))
        if self._adv_paste_delay_var is not None:
            self._adv_paste_delay_var.set(str(cfg.paste_restore_delay_ms))
        if self._adv_force_popup_var is not None:
            self._adv_force_popup_var.set(cfg.force_popup_window)
        if self._adv_prompt_text is not None:
            self._adv_prompt_text.delete("1.0", "end")
            self._adv_prompt_text.insert("1.0", cfg.system_prompt)

        if self._active_tab == "history":
            self._render_history_list()
        elif self._active_tab == "dictionary":
            self._render_dictionary_list()

    def _update_live_state_label(self) -> None:
        if self._live_state_dot is None or self._live_state_lbl is None:
            return
        if not self._live_state_dot.winfo_exists():
            return
        mapping = {
            "idle": (COLOR_GREEN, "背景監聽待機中"),
            "recording": (COLOR_RED, "正在錄音中..."),
            "transcribing": (COLOR_AMBER, "Gemini 轉錄處理中..."),
        }
        color, label = mapping.get(self._app_state, (COLOR_GREEN, "背景監聽待機中"))
        self._live_state_dot.configure(fg=color)
        self._live_state_lbl.configure(text=label)

    def _refresh_microphones(self, silent: bool = False) -> None:
        self._input_devices = list_input_devices()
        options = [DEFAULT_MIC_LABEL] + [d.name for d in self._input_devices]
        if self._mic_combo is not None:
            self._mic_combo.configure(values=options)

        cfg = self._cb.get_config()
        selected = DEFAULT_MIC_LABEL
        if cfg.audio_device is not None:
            if isinstance(cfg.audio_device, str) and cfg.audio_device in options:
                selected = cfg.audio_device
            elif isinstance(cfg.audio_device, int):
                for d in self._input_devices:
                    if d.index == cfg.audio_device:
                        selected = d.name
                        break
            elif isinstance(cfg.audio_device, str):
                # Keep custom configured name visible if temporarily unplugged
                options.append(cfg.audio_device)
                if self._mic_combo is not None:
                    self._mic_combo.configure(values=options)
                selected = cfg.audio_device

        if self._mic_var is not None:
            self._mic_var.set(selected)
        if not silent and self._mic_status_lbl is not None:
            self._mic_status_lbl.configure(
                text=f"已偵測到 {len(self._input_devices)} 個可用麥克風裝置。",
                fg=FG_SECONDARY,
            )

    def _on_microphone_selected(self, _event: Optional[tk.Event] = None) -> None:
        if self._mic_var is None:
            return
        chosen = self._mic_var.get()
        was_testing = self._mic_monitor.is_running
        if was_testing:
            self.stop_mic_test()

        cfg = AppConfig.from_dict(self._cb.get_config().to_dict())
        cfg.audio_device = None if chosen == DEFAULT_MIC_LABEL else chosen
        self._cb.apply_config(cfg)

        if self._mic_status_lbl is not None:
            self._mic_status_lbl.configure(text=f"已切換麥克風：{chosen}", fg=COLOR_GREEN)
        if was_testing:
            self._toggle_mic_test()

    def _toggle_mic_test(self) -> None:
        if self._mic_monitor.is_running:
            self.stop_mic_test()
            if self._mic_status_lbl is not None:
                self._mic_status_lbl.configure(text="已停止麥克風測試。", fg=FG_MUTED)
            return

        cfg = self._cb.get_config()
        try:
            self._mic_monitor.start(device=cfg.audio_device)
        except AudioRecorderError as exc:
            if self._mic_status_lbl is not None:
                self._mic_status_lbl.configure(text=str(exc), fg=COLOR_RED)
            return

        if self._mic_test_btn is not None:
            self._mic_test_btn.configure(text="停止測試", bg=COLOR_RED)
        if self._mic_status_lbl is not None:
            self._mic_status_lbl.configure(
                text="麥克風收音測試中，請說話確認下方音量條有跳動...",
                fg=COLOR_GREEN,
            )
        self._tick_mic_meter()

    def _tick_mic_meter(self) -> None:
        self._mic_meter_job = None
        if not self._mic_monitor.is_running:
            return
        if self._mic_meter_canvas is not None and self._mic_meter_canvas.winfo_exists():
            lvl = self._mic_monitor.level
            width = max(1, self._mic_meter_canvas.winfo_width())
            bar_w = int(width * min(1.0, lvl))
            color = COLOR_RED if lvl > 0.85 else (COLOR_AMBER if lvl > 0.6 else COLOR_GREEN)
            if self._mic_meter_bar_id is not None:
                self._mic_meter_canvas.coords(self._mic_meter_bar_id, 0, 0, bar_w, 8)
                self._mic_meter_canvas.itemconfigure(self._mic_meter_bar_id, fill=color)
        self._mic_meter_job = self._root.after(45, self._tick_mic_meter)

    def _toggle_api_key_visibility(self) -> None:
        self._api_key_shown = not self._api_key_shown
        if self._api_key_entry is not None:
            self._api_key_entry.configure(show="" if self._api_key_shown else "•")
        if hasattr(self, "_eye_btn"):
            self._eye_btn.configure(text="隱藏" if self._api_key_shown else "顯示")

    def _save_quick_api_and_test(self) -> None:
        if self._api_key_var is None or self._model_var is None:
            return
        cfg = AppConfig.from_dict(self._cb.get_config().to_dict())
        cfg.gemini_api_key = self._api_key_var.get().strip()
        cfg.model = self._model_var.get().strip() or DEFAULT_MODEL
        try:
            cfg.validate()
            self._cb.apply_config(cfg)
        except Exception as exc:
            self._update_api_status_ui("error", f"設定無效：{exc}")
            return

        if self._sidebar_model_lbl is not None:
            self._sidebar_model_lbl.configure(text=cfg.model)
        self._trigger_api_test()

    def _trigger_api_test(self) -> None:
        if self._testing_api:
            return
        self._testing_api = True
        self._update_api_status_ui("testing", "正在連線至 Google Gemini API 驗證...")

        def _worker() -> None:
            result = self._cb.test_api_connection()
            self._root.after(0, lambda: self._finish_api_test(result))

        threading.Thread(target=_worker, name="APIConnectionTest", daemon=True).start()

    def _finish_api_test(self, result: ConnectionTestResult) -> None:
        self._testing_api = False
        self._update_api_status_ui(result.status, result.message)

    def _update_api_status_ui(self, status: str, message: str) -> None:
        self._api_status = status
        self._api_message = message

        dot_colors = {
            "connected": COLOR_GREEN,
            "warning": COLOR_AMBER,
            "testing": ACCENT_BLUE,
            "error": COLOR_RED,
            "missing_key": COLOR_AMBER,
            "unknown": FG_MUTED,
        }
        sidebar_texts = {
            "connected": "API 已連線",
            "warning": "Key 有效（注意模型）",
            "testing": "連線測試中...",
            "error": "API 連線失敗",
            "missing_key": "尚未設定 API Key",
            "unknown": "API 尚未測試",
        }
        color = dot_colors.get(status, FG_MUTED)
        short_lbl = sidebar_texts.get(status, "API 狀態")

        if self._sidebar_dot and self._sidebar_dot.winfo_exists():
            self._sidebar_dot.configure(fg=color)
        if self._sidebar_api_status and self._sidebar_api_status.winfo_exists():
            self._sidebar_api_status.configure(text=short_lbl)
        if self._home_api_dot and self._home_api_dot.winfo_exists():
            self._home_api_dot.configure(fg=color)
        if self._home_api_msg and self._home_api_msg.winfo_exists():
            self._home_api_msg.configure(
                text=message,
                fg=COLOR_RED if status == "error" else (COLOR_GREEN if status == "connected" else FG_SECONDARY),
            )

    def _quick_set_trigger_mode(self, mode: str) -> None:
        cfg = AppConfig.from_dict(self._cb.get_config().to_dict())
        cfg.trigger_mode = mode
        self._cb.apply_config(cfg)
        self._sync_from_state()

    def _on_toggle_autostart(self) -> None:
        if self._autostart_var is None:
            return
        try:
            self._cb.set_autostart_enabled(bool(self._autostart_var.get()))
        except Exception as exc:
            logger.warning("Autostart toggle failed: %s", exc)
            self._autostart_var.set(self._cb.is_autostart_enabled())

    def _on_toggle_quick_options(self) -> None:
        if self._hud_var is None or self._sound_var is None:
            return
        cfg = AppConfig.from_dict(self._cb.get_config().to_dict())
        cfg.show_status_hud = bool(self._hud_var.get())
        cfg.sound_feedback = bool(self._sound_var.get())
        self._cb.apply_config(cfg)

    def _on_clear_history(self) -> None:
        self._cb.clear_history()
        self._render_history_list()

    def _on_add_vocab(self) -> None:
        if self._dict_entry_var is None:
            return
        word = self._dict_entry_var.get().strip()
        if not word:
            return
        cfg = AppConfig.from_dict(self._cb.get_config().to_dict())
        if word not in cfg.custom_vocabulary:
            cfg.custom_vocabulary.append(word)
            self._cb.apply_config(cfg)
        self._dict_entry_var.set("")
        self._render_dictionary_list()

    def _on_remove_vocab(self, word: str) -> None:
        cfg = AppConfig.from_dict(self._cb.get_config().to_dict())
        cfg.custom_vocabulary = [w for w in cfg.custom_vocabulary if w != word]
        self._cb.apply_config(cfg)
        self._render_dictionary_list()

    def _reset_default_prompt(self) -> None:
        if self._adv_prompt_text is not None:
            self._adv_prompt_text.delete("1.0", "end")
            self._adv_prompt_text.insert("1.0", DEFAULT_SYSTEM_PROMPT)

    def _on_save_advanced_settings(self) -> None:
        try:
            cfg = AppConfig.from_dict(self._cb.get_config().to_dict())
            raw_hk = (self._adv_hotkey_var.get() if self._adv_hotkey_var else "right_alt").strip()
            # Extract code from "Right Alt (right_alt)" format if present
            if "(" in raw_hk and raw_hk.endswith(")"):
                raw_hk = raw_hk[raw_hk.rfind("(") + 1 : -1].strip()
            cfg.hotkey = raw_hk
            cfg.trigger_mode = self._adv_mode_var.get() if self._adv_mode_var else cfg.trigger_mode
            cfg.overlay_position = (
                self._adv_overlay_pos_var.get() if self._adv_overlay_pos_var else cfg.overlay_position
            )
            cfg.api_mode = self._adv_api_mode_var.get() if self._adv_api_mode_var else cfg.api_mode
            cfg.min_hold_seconds = float(self._adv_min_hold_var.get()) if self._adv_min_hold_var else cfg.min_hold_seconds
            cfg.request_timeout_seconds = float(self._adv_timeout_var.get()) if self._adv_timeout_var else cfg.request_timeout_seconds
            cfg.paste_restore_delay_ms = int(self._adv_paste_delay_var.get()) if self._adv_paste_delay_var else cfg.paste_restore_delay_ms
            cfg.force_popup_window = bool(self._adv_force_popup_var.get()) if self._adv_force_popup_var else cfg.force_popup_window
            if self._adv_prompt_text is not None:
                cfg.system_prompt = self._adv_prompt_text.get("1.0", "end-1c").strip()

            cfg.validate()
            self._cb.apply_config(cfg)
            self._sync_from_state()
            if self._adv_save_status is not None:
                self._adv_save_status.configure(
                    text=f"✓ 已套用設定（熱鍵：{format_hotkey_display(cfg.hotkey)}）",
                    fg=COLOR_GREEN,
                )
        except Exception as exc:
            if self._adv_save_status is not None:
                self._adv_save_status.configure(text=f"儲存失敗：{exc}", fg=COLOR_RED)
