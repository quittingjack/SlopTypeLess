"""Global Windows low-level keyboard hook (WH_KEYBOARD_LL) for Push-to-Talk.

Key design guarantees:
1. Completely swallows both press and release events of the trigger key (default Right Alt)
   so Windows NEVER activates the foreground window's top menu bar (SC_KEYMENU) and the
   cursor stays focused in the active input box.
2. Filters OS key-repeat events while the trigger key is held down.
3. Dispatches user callbacks asynchronously on a worker thread so the Win32 hook
   callback always returns within microseconds and never gets silently unhooked by Windows.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import queue
import threading
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# Win32 constants
WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012

LLKHF_INJECTED = 0x00000010
LLKHF_LOWER_IL_INJECTED = 0x00000002

# 64-bit safe Win32 pointer/result types
LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
HHOOK = ctypes.c_void_p
HINSTANCE = ctypes.c_void_p


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


LowLevelKeyboardProc = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, WPARAM, LPARAM)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.SetWindowsHookExW.argtypes = [
    ctypes.c_int,
    LowLevelKeyboardProc,
    HINSTANCE,
    wintypes.DWORD,
]
user32.SetWindowsHookExW.restype = HHOOK

user32.UnhookWindowsHookEx.argtypes = [HHOOK]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL

user32.CallNextHookEx.argtypes = [HHOOK, ctypes.c_int, WPARAM, LPARAM]
user32.CallNextHookEx.restype = LRESULT

user32.GetMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
]
user32.GetMessageW.restype = wintypes.BOOL

user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL

user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT

user32.PostThreadMessageW.argtypes = [
    wintypes.DWORD,
    wintypes.UINT,
    WPARAM,
    LPARAM,
]
user32.PostThreadMessageW.restype = wintypes.BOOL

user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short

kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD

kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = HINSTANCE


class PushToTalkStateMachine:
    """Pure, unit-testable state machine for PTT press/release & repeat filtering."""

    def __init__(self, target_vk: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._target_vk = target_vk
        self._clock = clock
        self._is_pressed = False
        self._press_timestamp: float = 0.0
        self._lock = threading.Lock()

    @property
    def target_vk(self) -> int:
        with self._lock:
            return self._target_vk

    @property
    def is_pressed(self) -> bool:
        with self._lock:
            return self._is_pressed

    def update_target_vk(self, new_vk: int) -> None:
        with self._lock:
            self._target_vk = new_vk
            self._is_pressed = False
            self._press_timestamp = 0.0

    def force_release(self) -> Optional[float]:
        """Force-reset pressed state (e.g. watchdog if Ctrl+Alt+Del swallowed keyup)."""
        with self._lock:
            if not self._is_pressed:
                return None
            self._is_pressed = False
            return max(0.0, self._clock() - self._press_timestamp)

    def handle_key_event(
        self,
        vk_code: int,
        msg: int,
        flags: int,
    ) -> tuple[bool, Optional[str], float]:
        """Process a low-level keyboard event.

        Returns:
            (should_swallow, event_action, duration_seconds)
            where event_action is "press", "release", or None.
        """
        # Ignore synthetic / injected keystrokes (e.g. our own SendInput)
        if flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED):
            return False, None, 0.0

        with self._lock:
            if vk_code != self._target_vk:
                return False, None, 0.0

            if msg in (WM_KEYDOWN, WM_SYSKEYDOWN):
                if not self._is_pressed:
                    self._is_pressed = True
                    self._press_timestamp = self._clock()
                    return True, "press", 0.0
                # Filter OS auto-repeat while still swallowing the keystroke
                return True, None, 0.0

            if msg in (WM_KEYUP, WM_SYSKEYUP):
                if self._is_pressed:
                    self._is_pressed = False
                    duration = max(0.0, self._clock() - self._press_timestamp)
                    return True, "release", duration
                # Swallow stray keyup of the trigger key to prevent Alt menu activation
                return True, None, 0.0

            return False, None, 0.0


class GlobalHotkeyListener:
    """Background Windows WH_KEYBOARD_LL listener for Push-to-Talk."""

    def __init__(
        self,
        target_vk: int,
        on_press: Callable[[], None],
        on_release: Callable[[float], None],
    ) -> None:
        self._state = PushToTalkStateMachine(target_vk)
        self._on_press = on_press
        self._on_release = on_release

        self._event_queue: queue.Queue[Optional[tuple[str, float]]] = queue.Queue()
        self._hook_handle: Optional[HHOOK] = None
        self._hook_thread: Optional[threading.Thread] = None
        self._dispatch_thread: Optional[threading.Thread] = None
        self._hook_thread_id: int = 0
        self._ready_event = threading.Event()
        self._start_error: Optional[Exception] = None
        self._stop_requested = threading.Event()
        # Keep strong reference to ctypes callback to prevent GC while hooked
        self._hook_proc_ref: Optional[LowLevelKeyboardProc] = None

    def start(self) -> None:
        """Install the global keyboard hook and start dispatching events."""
        if self._hook_thread and self._hook_thread.is_alive():
            return

        self._stop_requested.clear()
        self._ready_event.clear()
        self._start_error = None

        self._dispatch_thread = threading.Thread(
            target=self._dispatch_loop,
            name="HotkeyDispatcher",
            daemon=True,
        )
        self._dispatch_thread.start()

        self._hook_thread = threading.Thread(
            target=self._hook_loop,
            name="Win32KeyboardHook",
            daemon=True,
        )
        self._hook_thread.start()

        self._ready_event.wait(timeout=5.0)
        if self._start_error is not None:
            raise self._start_error

    def stop(self) -> None:
        """Unhook the keyboard hook and stop background threads cleanly."""
        self._stop_requested.set()
        if self._hook_thread_id:
            user32.PostThreadMessageW(self._hook_thread_id, WM_QUIT, 0, 0)
        self._event_queue.put(None)

        if self._hook_thread and self._hook_thread.is_alive():
            self._hook_thread.join(timeout=2.0)
        if self._dispatch_thread and self._dispatch_thread.is_alive():
            self._dispatch_thread.join(timeout=2.0)

        self._hook_thread = None
        self._dispatch_thread = None
        self._hook_thread_id = 0

    def update_hotkey(self, new_vk: int) -> None:
        """Hot-swap the trigger key without reinstalling the OS hook."""
        self._state.update_target_vk(new_vk)
        logger.info("Updated Push-to-Talk trigger VK to 0x%02X", new_vk)

    def is_physically_pressed(self) -> bool:
        """Check via Win32 GetAsyncKeyState whether the trigger key is currently down."""
        return bool(user32.GetAsyncKeyState(self._state.target_vk) & 0x8000)

    def force_release_if_stuck(self) -> None:
        """Reset pressed state if the OS dropped a keyup (e.g. UAC / Ctrl+Alt+Del)."""
        if self._state.is_pressed and not self.is_physically_pressed():
            duration = self._state.force_release()
            if duration is not None:
                logger.warning("Detected stuck PTT key state; forcing release (%.2fs)", duration)
                self._event_queue.put(("release", duration))

    def _low_level_proc(self, n_code: int, w_param: int, l_param: int) -> int:
        if n_code >= 0 and l_param:
            kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            should_swallow, action, duration = self._state.handle_key_event(
                vk_code=int(kb.vkCode),
                msg=int(w_param),
                flags=int(kb.flags),
            )
            if action is not None:
                self._event_queue.put((action, duration))
            if should_swallow:
                # Returning non-zero swallows the key event completely so Alt never
                # activates the active window's menu bar or steals text cursor focus.
                return 1
        return int(user32.CallNextHookEx(self._hook_handle, n_code, w_param, l_param))

    def _hook_loop(self) -> None:
        self._hook_thread_id = int(kernel32.GetCurrentThreadId())
        self._hook_proc_ref = LowLevelKeyboardProc(self._low_level_proc)

        # For WH_KEYBOARD_LL, hMod=None works reliably without DLL injection;
        # fallback to GetModuleHandleW(None) if needed.
        hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hook_proc_ref, None, 0)
        if not hook:
            h_mod = kernel32.GetModuleHandleW(None)
            hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hook_proc_ref, h_mod, 0)

        if not hook:
            err = ctypes.get_last_error()
            self._start_error = OSError(
                f"無法安裝全域鍵盤掛鉤 (WH_KEYBOARD_LL)，錯誤代碼：{err}"
            )
            self._ready_event.set()
            return

        self._hook_handle = hook
        logger.info(
            "Global WH_KEYBOARD_LL hook installed (trigger VK=0x%02X)",
            self._state.target_vk,
        )
        self._ready_event.set()

        msg = wintypes.MSG()
        try:
            while not self._stop_requested.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if self._hook_handle:
                user32.UnhookWindowsHookEx(self._hook_handle)
                self._hook_handle = None
            logger.info("Global WH_KEYBOARD_LL hook uninstalled")

    def _dispatch_loop(self) -> None:
        while not self._stop_requested.is_set():
            try:
                item = self._event_queue.get(timeout=0.5)
            except queue.Empty:
                continue

            if item is None:
                break

            action, duration = item
            try:
                if action == "press":
                    self._on_press()
                elif action == "release":
                    self._on_release(duration)
            except Exception:
                logger.exception("Unhandled error inside hotkey %s handler", action)
