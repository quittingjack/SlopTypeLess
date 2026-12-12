"""Win32 multi-format clipboard snapshot/restore and safe text paste via SendInput.

Features:
- Snapshots and restores ALL HGLOBAL-backed clipboard formats (plain text, RTF, HTML,
  DIB images, file drops CF_HDROP, etc.) so dictating never destroys user clipboard data.
- Marks temporary auto-paste data with Windows 10/11 clipboard history exclusion formats
  so dictated pastes never clutter Win+V Clipboard History or Cloud Clipboard.
- Guards restoration with GetClipboardSequenceNumber() so user-initiated copies during
  the restore window are never overwritten.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import logging
import struct
import threading
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# Standard clipboard formats
CF_TEXT = 1
CF_BITMAP = 2
CF_METAFILEPICT = 3
CF_SYLK = 4
CF_DIF = 5
CF_TIFF = 6
CF_OEMTEXT = 7
CF_DIB = 8
CF_PALETTE = 9
CF_PENDATA = 10
CF_RIFF = 11
CF_WAVE = 12
CF_UNICODETEXT = 13
CF_ENHMETAFILE = 14
CF_HDROP = 15
CF_LOCALE = 16
CF_DIBV5 = 17
CF_OWNERDISPLAY = 0x0080
CF_DSPTEXT = 0x0081
CF_DSPBITMAP = 0x0082
CF_DSPMETAFILEPICT = 0x0083
CF_DSPENHMETAFILE = 0x008E
CF_PRIVATEFIRST = 0x0200
CF_PRIVATELAST = 0x02FF
CF_GDIOBJFIRST = 0x0300
CF_GDIOBJLAST = 0x03FF

# Formats whose handle is NOT an HGLOBAL memory block (cannot be GlobalLock'd safely)
_NON_HGLOBAL_FORMATS = {
    CF_BITMAP,
    CF_METAFILEPICT,
    CF_PALETTE,
    CF_ENHMETAFILE,
    CF_OWNERDISPLAY,
    CF_DSPBITMAP,
    CF_DSPMETAFILEPICT,
    CF_DSPENHMETAFILE,
}

GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040
GHND = GMEM_MOVEABLE | GMEM_ZEROINIT

# SendInput constants & structs
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_V = 0x56
MAPVK_VK_TO_VSC = 0

# Delayed-rendering clipboard probe constants
WM_RENDERFORMAT = 0x0305
WM_RENDERALLFORMATS = 0x0306
WM_DESTROYCLIPBOARD = 0x0307
PM_REMOVE = 0x0001
QS_ALLINPUT = 0x04FF
HWND_MESSAGE = wintypes.HWND(-3)

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
HGLOBAL = ctypes.c_void_p
HANDLE = ctypes.c_void_p
HINSTANCE = ctypes.c_void_p
HICON = ctypes.c_void_p
HCURSOR = ctypes.c_void_p
HBRUSH = ctypes.c_void_p
HMENU = ctypes.c_void_p

WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", HINSTANCE),
        ("hIcon", HICON),
        ("hCursor", HCURSOR),
        ("hbrBackground", HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", HICON),
    ]

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wintypes.BOOL
user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
user32.EnumClipboardFormats.restype = wintypes.UINT
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, HANDLE]
user32.SetClipboardData.restype = HANDLE
user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
user32.RegisterClipboardFormatW.restype = wintypes.UINT
user32.GetClipboardSequenceNumber.argtypes = []
user32.GetClipboardSequenceNumber.restype = wintypes.DWORD

kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = HGLOBAL
kernel32.GlobalFree.argtypes = [HGLOBAL]
kernel32.GlobalFree.restype = HGLOBAL
kernel32.GlobalLock.argtypes = [HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [HGLOBAL]
kernel32.GlobalUnlock.restype = wintypes.BOOL
kernel32.GlobalSize.argtypes = [HGLOBAL]
kernel32.GlobalSize.restype = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("u", _INPUT_UNION),
    ]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    HMENU,
    HINSTANCE,
    ctypes.c_void_p,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL
user32.PeekMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.UINT,
]
user32.PeekMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.MsgWaitForMultipleObjects.argtypes = [
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.BOOL,
    wintypes.DWORD,
    wintypes.DWORD,
]
user32.MsgWaitForMultipleObjects.restype = wintypes.DWORD
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = HINSTANCE

# Registered Windows 10/11 clipboard privacy/history exclusion formats
_CF_EXCLUDE_MONITOR = user32.RegisterClipboardFormatW(
    "ExcludeClipboardContentFromMonitorProcessing"
)
_CF_CAN_INCLUDE_HISTORY = user32.RegisterClipboardFormatW(
    "CanIncludeInClipboardHistory"
)
_CF_CAN_UPLOAD_CLOUD = user32.RegisterClipboardFormatW(
    "CanUploadToCloudClipboard"
)


@dataclass
class ClipboardSnapshot:
    """Captured raw bytes of all HGLOBAL-backed clipboard formats."""

    formats: dict[int, bytes] = field(default_factory=dict)
    was_empty: bool = True


def _is_safe_hglobal_format(fmt: int) -> bool:
    if fmt in _NON_HGLOBAL_FORMATS:
        return False
    if CF_GDIOBJFIRST <= fmt <= CF_GDIOBJLAST:
        return False
    if CF_PRIVATEFIRST <= fmt <= CF_PRIVATELAST:
        return False
    return True


def _open_clipboard_with_retry(
    owner_hwnd: Optional[int] = None,
    retries: int = 12,
    delay_s: float = 0.015,
) -> bool:
    for _ in range(retries):
        if user32.OpenClipboard(owner_hwnd):
            return True
        time.sleep(delay_s)
    return False


def _alloc_hglobal_from_bytes(data: bytes) -> Optional[HGLOBAL]:
    size = max(1, len(data))
    h_mem = kernel32.GlobalAlloc(GHND, size)
    if not h_mem:
        return None
    ptr = kernel32.GlobalLock(h_mem)
    if not ptr:
        kernel32.GlobalFree(h_mem)
        return None
    try:
        if data:
            ctypes.memmove(ptr, data, len(data))
    finally:
        kernel32.GlobalUnlock(h_mem)
    return h_mem


def _set_format_bytes(fmt: int, data: bytes) -> bool:
    h_mem = _alloc_hglobal_from_bytes(data)
    if not h_mem:
        return False
    if not user32.SetClipboardData(fmt, h_mem):
        # Ownership stays with us on failure; free to avoid leak.
        kernel32.GlobalFree(h_mem)
        return False
    return True


def snapshot_clipboard() -> ClipboardSnapshot:
    """Capture a lossless snapshot of the current Windows clipboard."""
    snap = ClipboardSnapshot()
    if not _open_clipboard_with_retry():
        logger.warning("Could not open clipboard for snapshot")
        return snap

    try:
        fmt = user32.EnumClipboardFormats(0)
        if fmt != 0:
            snap.was_empty = False
        while fmt != 0:
            if _is_safe_hglobal_format(fmt):
                handle = user32.GetClipboardData(fmt)
                if handle:
                    size = int(kernel32.GlobalSize(handle))
                    if 0 < size <= 64 * 1024 * 1024:  # Cap individual format at 64 MB
                        ptr = kernel32.GlobalLock(handle)
                        if ptr:
                            try:
                                snap.formats[fmt] = ctypes.string_at(ptr, size)
                            finally:
                                kernel32.GlobalUnlock(handle)
            fmt = user32.EnumClipboardFormats(fmt)
    finally:
        user32.CloseClipboard()

    return snap


def get_clipboard_text() -> Optional[str]:
    """Read plain Unicode text currently on the Windows clipboard, if any."""
    if not _open_clipboard_with_retry():
        return None
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def set_clipboard_text(text: str, exclude_from_history: bool = False) -> int:
    """Set Windows clipboard text and return the resulting clipboard sequence number."""
    if not _open_clipboard_with_retry():
        raise RuntimeError("無法開啟系統剪貼簿，可能有其他程式正在鎖定剪貼簿。")

    try:
        user32.EmptyClipboard()
        encoded = (text + "\x00").encode("utf-16-le")
        if not _set_format_bytes(CF_UNICODETEXT, encoded):
            raise RuntimeError("寫入文字到剪貼簿失敗。")

        if exclude_from_history:
            zero_dword = struct.pack("<I", 0)
            if _CF_EXCLUDE_MONITOR:
                _set_format_bytes(_CF_EXCLUDE_MONITOR, b"\x01\x00\x00\x00")
            if _CF_CAN_INCLUDE_HISTORY:
                _set_format_bytes(_CF_CAN_INCLUDE_HISTORY, zero_dword)
            if _CF_CAN_UPLOAD_CLOUD:
                _set_format_bytes(_CF_CAN_UPLOAD_CLOUD, zero_dword)
    finally:
        user32.CloseClipboard()

    return int(user32.GetClipboardSequenceNumber())


def restore_clipboard(snapshot: ClipboardSnapshot, expected_seq: Optional[int] = None) -> bool:
    """Restore a previously captured clipboard snapshot if unmodified since expected_seq."""
    if expected_seq is not None:
        current_seq = int(user32.GetClipboardSequenceNumber())
        if current_seq != expected_seq:
            logger.debug(
                "Clipboard changed externally (expected=%d, current=%d); skipping restore",
                expected_seq,
                current_seq,
            )
            return False

    if not _open_clipboard_with_retry():
        logger.warning("Could not open clipboard for restore")
        return False

    try:
        user32.EmptyClipboard()
        if not snapshot.was_empty:
            for fmt, raw in snapshot.formats.items():
                # Skip history-exclusion flags when restoring normal content
                if fmt in (_CF_EXCLUDE_MONITOR, _CF_CAN_INCLUDE_HISTORY, _CF_CAN_UPLOAD_CLOUD):
                    continue
                _set_format_bytes(fmt, raw)
    finally:
        user32.CloseClipboard()

    return True


def _send_ctrl_v() -> None:
    """Synthesize a Ctrl+V keystroke via Win32 SendInput (with hardware scan codes)."""
    inputs = (INPUT * 4)()
    ctrl_scan = int(user32.MapVirtualKeyW(VK_CONTROL, MAPVK_VK_TO_VSC))
    v_scan = int(user32.MapVirtualKeyW(VK_V, MAPVK_VK_TO_VSC))

    # Ctrl down
    inputs[0].type = INPUT_KEYBOARD
    inputs[0].ki = KEYBDINPUT(wVk=VK_CONTROL, wScan=ctrl_scan, dwFlags=0, time=0, dwExtraInfo=0)

    # V down
    inputs[1].type = INPUT_KEYBOARD
    inputs[1].ki = KEYBDINPUT(wVk=VK_V, wScan=v_scan, dwFlags=0, time=0, dwExtraInfo=0)

    # V up
    inputs[2].type = INPUT_KEYBOARD
    inputs[2].ki = KEYBDINPUT(
        wVk=VK_V, wScan=v_scan, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0
    )

    # Ctrl up
    inputs[3].type = INPUT_KEYBOARD
    inputs[3].ki = KEYBDINPUT(
        wVk=VK_CONTROL, wScan=ctrl_scan, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0
    )

    sent = user32.SendInput(4, inputs, ctypes.sizeof(INPUT))
    if sent != 4:
        logger.warning("SendInput sent %d/4 events (last_error=%d)", sent, ctypes.get_last_error())


def paste_text_and_restore(text: str, restore_delay_ms: int = 200) -> None:
    """Paste text into the currently focused editable control and restore prior clipboard."""
    snapshot = snapshot_clipboard()
    seq = set_clipboard_text(text, exclude_from_history=True)
    try:
        # Tiny pause ensures clipboard change is visible before WM_PASTE arrives
        time.sleep(0.025)
        _send_ctrl_v()
        time.sleep(max(0.05, restore_delay_ms / 1000.0))
    finally:
        restore_clipboard(snapshot, expected_seq=seq)


@dataclass
class _DelayedRenderState:
    """Mutable per-probe state tracked by the hidden HWND_MESSAGE WndProc."""

    encoded_utf16: bytes
    paste_sent: bool = False
    pre_consumed: bool = False
    consumed_after_paste: bool = False
    lost_ownership: bool = False
    render_seq: Optional[int] = None


_PROBE_CLASS_NAME = "SlopTypeLessDelayedClipboardProbe"
_PROBE_LOCK = threading.Lock()
_PROBE_CLASS_REGISTERED = False
_ACTIVE_PROBES: dict[int, _DelayedRenderState] = {}


def _probe_wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
    if msg == WM_RENDERFORMAT and wparam == CF_UNICODETEXT:
        with _PROBE_LOCK:
            state = _ACTIVE_PROBES.get(int(hwnd))
        if state is not None:
            # Per Win32 contract, do NOT call OpenClipboard/CloseClipboard inside WM_RENDERFORMAT.
            _set_format_bytes(CF_UNICODETEXT, state.encoded_utf16)
            state.render_seq = int(user32.GetClipboardSequenceNumber())
            if state.paste_sent:
                state.consumed_after_paste = True
            else:
                state.pre_consumed = True
        return 0
    if msg == WM_RENDERALLFORMATS:
        return 0
    if msg == WM_DESTROYCLIPBOARD:
        with _PROBE_LOCK:
            state = _ACTIVE_PROBES.get(int(hwnd))
        if state is not None:
            state.lost_ownership = True
        return 0
    return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))


# Keep a permanent module-level reference so GC never frees the native callback
_PROBE_WNDPROC_CB = WNDPROC(_probe_wndproc)


def _ensure_probe_window_class() -> int:
    global _PROBE_CLASS_REGISTERED
    h_instance = kernel32.GetModuleHandleW(None)
    with _PROBE_LOCK:
        if not _PROBE_CLASS_REGISTERED:
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = _PROBE_WNDPROC_CB
            wc.hInstance = h_instance
            wc.lpszClassName = _PROBE_CLASS_NAME
            atom = user32.RegisterClassExW(ctypes.byref(wc))
            if not atom:
                err = ctypes.get_last_error()
                # ERROR_CLASS_ALREADY_EXISTS (1410) is harmless
                if err != 1410:
                    raise OSError(f"RegisterClassExW failed (error={err})")
            _PROBE_CLASS_REGISTERED = True
    return h_instance


def _pump_messages_until(
    duration_s: float,
    stop_when: Optional[Callable[[], bool]] = None,
) -> None:
    """Pump Win32 messages on the current thread so WM_RENDERFORMAT is served synchronously."""
    deadline = time.monotonic() + max(0.0, duration_s)
    msg = wintypes.MSG()
    while True:
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        if stop_when is not None and stop_when():
            return

        remaining_ms = int((deadline - time.monotonic()) * 1000.0)
        if remaining_ms <= 0:
            return
        user32.MsgWaitForMultipleObjects(0, None, False, min(remaining_ms, 25), QS_ALLINPUT)


def try_paste_and_detect_consumption(
    text: str,
    restore_delay_ms: int = 200,
    pre_check_ms: int = 30,
    send_paste_fn: Optional[Callable[[], None]] = None,
) -> bool:
    """Attempt Ctrl+V using Win32 delayed clipboard rendering and report if the target read it.

    Registers CF_UNICODETEXT with a NULL handle on a temporary HWND_MESSAGE owner window.
    Windows invokes WM_RENDERFORMAT synchronously ONLY when another process actually calls
    GetClipboardData(CF_UNICODETEXT) (e.g. a Godot TextEdit / Unity / ImGui input handling Ctrl+V).

    Returns True only when WM_RENDERFORMAT was triggered *after* Ctrl+V was sent (not preemptively
    by a background clipboard monitor), then restores the user's prior clipboard.
    """
    h_instance = _ensure_probe_window_class()
    snapshot = snapshot_clipboard()

    owner_hwnd = user32.CreateWindowExW(
        0,
        _PROBE_CLASS_NAME,
        "",
        0,
        0,
        0,
        0,
        0,
        HWND_MESSAGE,
        None,
        h_instance,
        None,
    )
    if not owner_hwnd:
        raise OSError(f"CreateWindowExW failed (error={ctypes.get_last_error()})")

    state = _DelayedRenderState(encoded_utf16=(text + "\x00").encode("utf-16-le"))
    with _PROBE_LOCK:
        _ACTIVE_PROBES[int(owner_hwnd)] = state

    armed_seq: Optional[int] = None
    try:
        if not _open_clipboard_with_retry(owner_hwnd=owner_hwnd):
            raise RuntimeError("無法開啟系統剪貼簿，可能有其他程式正在鎖定剪貼簿。")

        try:
            user32.EmptyClipboard()
            # Delayed rendering: declare CF_UNICODETEXT with NULL handle so WM_RENDERFORMAT
            # tells us if and when the target window actually reads the text.
            user32.SetClipboardData(CF_UNICODETEXT, None)

            zero_dword = struct.pack("<I", 0)
            if _CF_EXCLUDE_MONITOR:
                _set_format_bytes(_CF_EXCLUDE_MONITOR, b"\x01\x00\x00\x00")
            if _CF_CAN_INCLUDE_HISTORY:
                _set_format_bytes(_CF_CAN_INCLUDE_HISTORY, zero_dword)
            if _CF_CAN_UPLOAD_CLOUD:
                _set_format_bytes(_CF_CAN_UPLOAD_CLOUD, zero_dword)
        finally:
            user32.CloseClipboard()

        armed_seq = int(user32.GetClipboardSequenceNumber())

        # Brief pre-check: detect if a third-party clipboard monitor eagerly read before Ctrl+V
        if pre_check_ms > 0:
            _pump_messages_until(
                pre_check_ms / 1000.0,
                stop_when=lambda: state.pre_consumed or state.lost_ownership,
            )

        if state.pre_consumed:
            logger.debug(
                "Delayed-render clipboard was read before Ctrl+V (background clipboard monitor); "
                "cannot verify target paste reliably"
            )
            return False

        if state.lost_ownership:
            logger.debug("Lost clipboard ownership before sending Ctrl+V")
            return False

        state.paste_sent = True
        if send_paste_fn is not None:
            send_paste_fn()
        else:
            _send_ctrl_v()

        wait_ms = max(220, restore_delay_ms)
        _pump_messages_until(
            wait_ms / 1000.0,
            stop_when=lambda: state.consumed_after_paste or state.lost_ownership,
        )

        if state.consumed_after_paste:
            # Give the target process a brief grace window to finish reading before we restore
            _pump_messages_until(0.05)

        return state.consumed_after_paste
    finally:
        expected_seq = state.render_seq if state.render_seq is not None else armed_seq
        if expected_seq is not None and not state.lost_ownership:
            restore_clipboard(snapshot, expected_seq=expected_seq)
        with _PROBE_LOCK:
            _ACTIVE_PROBES.pop(int(owner_hwnd), None)
        user32.DestroyWindow(owner_hwnd)
