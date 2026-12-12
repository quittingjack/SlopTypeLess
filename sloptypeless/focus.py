"""Smart Windows focus detection: distinguishes editable text inputs from non-editable surfaces.

Combines:
1. Windows UI Automation (IUIAutomation::GetFocusedElement) — works across Chrome/Edge/Firefox,
   Electron apps (VS Code, Discord, Slack, Teams, Notion), Word, Notepad, LINE, Windows Terminal,
   and native Win32/WPF/UWP controls.
2. Win32 GetGUIThreadInfo & window-class heuristics — catches classic Win32 carets, legacy
   consoles (ConsoleWindowClass), Scintilla editors, and explicitly rejects desktop/shell surfaces.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import logging
import os
from pathlib import Path
from typing import Optional

from .logging_setup import get_app_data_dir

logger = logging.getLogger(__name__)

# UI Automation Property & Pattern IDs (from UIAutomationClient.h)
UIA_EDIT_CONTROL_TYPE_ID = 50004
UIA_DOCUMENT_CONTROL_TYPE_ID = 50030
UIA_COMBOBOX_CONTROL_TYPE_ID = 50003
UIA_CUSTOM_CONTROL_TYPE_ID = 50025
UIA_WINDOW_CONTROL_TYPE_ID = 50032
UIA_PANE_CONTROL_TYPE_ID = 50033
UIA_TEXT_CONTROL_TYPE_ID = 50020
UIA_GROUP_CONTROL_TYPE_ID = 50026

UIA_VALUE_PATTERN_ID = 10002
UIA_TEXT_PATTERN2_ID = 10024

UIA_HAS_KEYBOARD_FOCUS_PROP_ID = 30008
UIA_IS_VALUE_PATTERN_AVAILABLE_PROP_ID = 30043
UIA_VALUE_IS_READONLY_PROP_ID = 30046
UIA_IS_TEXT_EDIT_PATTERN_AVAILABLE_PROP_ID = 30119
UIA_ARIA_ROLE_PROP_ID = 30101
UIA_ARIA_PROPERTIES_PROP_ID = 30102
UIA_TREE_SCOPE_DESCENDANTS = 4

GUI_CARETBLINKING = 0x00000001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# Window classes that are definitely non-editable desktop/shell chrome
_DESKTOP_SHELL_CLASSES = {
    "progman",
    "workerw",
    "shell_traywnd",
    "shell_secondarytraywnd",
    "notifyiconoverflowwindow",
}

# Window / control classes known to accept direct text input (terminals, classic editors)
_EDITABLE_CLASS_NAMES = {
    "edit",
    "richedit",
    "richedit20a",
    "richedit20w",
    "richedit50w",
    "richeditd2dpt",
    "scintilla",
    "consolewindowclass",
    "cascadia_hosting_window_class",
    "termcontrol",
    "mintty",
    "_wwg",  # Microsoft Word document canvas
}

# ARIA roles indicating an editable input field in web browsers / Electron
_EDITABLE_ARIA_ROLES = {
    "textbox",
    "searchbox",
    "combobox",
    "spinbutton",
}

# Browser / webview host classes where a bare UIA Document without editable signals
# means the user is simply viewing a static webpage (Scenario B), NOT typing.
_BROWSER_HOST_CLASSES = {
    "chrome_widgetwin_1",
    "mozillawindowclass",
    "applicationframewindow",
}


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", wintypes.RECT),
    ]


user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND

user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD

user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GUITHREADINFO)]
user32.GetGUIThreadInfo.restype = wintypes.BOOL

user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int

kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE

kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL


@dataclass
class FocusInfo:
    """Result of evaluating whether the current foreground focus accepts text input."""

    is_editable: bool
    reason: str
    should_probe_paste: bool = False
    process_name: str = ""
    window_class: str = ""
    uia_control_type: Optional[int] = None
    uia_class_name: str = ""
    uia_aria_role: str = ""


def _get_window_class(hwnd: int) -> str:
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    length = user32.GetClassNameW(hwnd, buf, len(buf))
    return buf.value[:length] if length > 0 else ""


def _get_process_name(pid: int) -> str:
    if not pid:
        return ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value[: size.value]).name
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _get_gui_caret_info(thread_id: int) -> tuple[bool, bool, str]:
    """Return (has_caret, is_caret_blinking, focus_hwnd_class)."""
    info = GUITHREADINFO()
    info.cbSize = ctypes.sizeof(GUITHREADINFO)
    if not user32.GetGUIThreadInfo(thread_id, ctypes.byref(info)):
        return False, False, ""
    has_caret = bool(info.hwndCaret)
    blinking = bool(info.flags & GUI_CARETBLINKING)
    focus_cls = _get_window_class(info.hwndFocus) if info.hwndFocus else ""
    return has_caret, blinking, focus_cls


def evaluate_focus_signals(
    *,
    fg_class: str,
    process_name: str,
    has_win32_caret: bool,
    caret_blinking: bool,
    focus_hwnd_class: str,
    uia_enabled: Optional[bool] = None,
    uia_control_type: Optional[int] = None,
    uia_class_name: str = "",
    uia_has_value_pattern: Optional[bool] = None,
    uia_is_readonly: Optional[bool] = None,
    uia_has_text_edit_pattern: Optional[bool] = None,
    uia_aria_role: str = "",
    uia_aria_properties: str = "",
    uia_has_active_caret: Optional[bool] = None,
) -> FocusInfo:
    """Pure decision logic evaluating combined UIA + Win32 focus signals."""
    fg_lower = fg_class.lower()
    proc_lower = process_name.lower()
    uia_cls_lower = uia_class_name.lower()
    focus_cls_lower = focus_hwnd_class.lower()
    aria_role_lower = uia_aria_role.lower().strip()
    aria_props_lower = uia_aria_properties.lower()

    def make(editable: bool, reason: str, probe: bool = False) -> FocusInfo:
        return FocusInfo(
            is_editable=editable,
            reason=reason,
            should_probe_paste=probe,
            process_name=process_name,
            window_class=fg_class,
            uia_control_type=uia_control_type,
            uia_class_name=uia_class_name,
            uia_aria_role=uia_aria_role,
        )

    # Disabled UIA element can never receive text
    if uia_enabled is False:
        return make(False, "uia_disabled")

    # 1. Explicit UIA Edit control (text inputs, textareas, address bar, VS Code editor)
    if uia_control_type == UIA_EDIT_CONTROL_TYPE_ID:
        if uia_is_readonly is True:
            return make(False, "uia_edit_readonly")
        return make(True, "uia_edit")

    # 2. Explicit editable ARIA roles (web/Electron contenteditable, searchbox, etc.)
    if aria_role_lower in _EDITABLE_ARIA_ROLES:
        if uia_is_readonly is True or "readonly=true" in aria_props_lower:
            return make(False, "uia_aria_readonly")
        return make(True, f"uia_aria_role:{aria_role_lower}")

    # 3. Desktop & shell chrome without an Edit control -> NOT editable
    if fg_lower in _DESKTOP_SHELL_CLASSES:
        return make(False, f"desktop_shell:{fg_class}")

    # 4. Known terminal / classic editor classes
    if (
        fg_lower in _EDITABLE_CLASS_NAMES
        or focus_cls_lower in _EDITABLE_CLASS_NAMES
        or uia_cls_lower in _EDITABLE_CLASS_NAMES
    ):
        return make(True, "known_editor_or_terminal_class")

    if proc_lower in ("windowsterminal.exe", "conhost.exe", "alacritty.exe", "wezterm-gui.exe"):
        return make(True, f"terminal_process:{process_name}")

    # 5. UIA ComboBox (editable only when ValuePattern is writable)
    if uia_control_type == UIA_COMBOBOX_CONTROL_TYPE_ID:
        if uia_has_value_pattern and uia_is_readonly is False:
            return make(True, "uia_editable_combobox")
        return make(False, "uia_readonly_combobox")

    # 6. UIA Document (Word, Win11 Notepad, contenteditable rich editors, OR static web pages)
    if uia_control_type == UIA_DOCUMENT_CONTROL_TYPE_ID:
        if uia_is_readonly is True:
            return make(False, "uia_document_readonly")
        if uia_has_value_pattern and uia_is_readonly is False:
            return make(True, "uia_document_writable_value")
        if uia_has_text_edit_pattern is True:
            return make(True, "uia_document_text_edit_pattern")
        if "multiline=true" in aria_props_lower or "contenteditable" in aria_props_lower:
            return make(True, "uia_document_aria_editable")
        # In browsers, a plain Document without ValuePattern/TextEditPattern/ARIA role
        # is typically a read-only webpage.
        if fg_lower in _BROWSER_HOST_CLASSES:
            return make(False, "browser_readonly_document")
        if uia_has_active_caret is True or (has_win32_caret and caret_blinking):
            return make(True, "uia_document_active_caret")
        return make(False, "uia_document_not_editable")

    # 7. Other UIA controls that explicitly expose writable ValuePattern or TextEditPattern
    if uia_has_text_edit_pattern is True and uia_is_readonly is not True:
        return make(True, "uia_text_edit_pattern")
    if (
        uia_control_type in (UIA_CUSTOM_CONTROL_TYPE_ID, UIA_GROUP_CONTROL_TYPE_ID, UIA_TEXT_CONTROL_TYPE_ID)
        and uia_has_value_pattern is True
        and uia_is_readonly is False
    ):
        return make(True, "uia_writable_value_pattern")

    # 8. Classic Win32 / Qt / Java Swing apps that maintain an active Win32 caret
    if has_win32_caret and caret_blinking and fg_lower not in _BROWSER_HOST_CLASSES:
        return make(True, "win32_active_caret")

    # 9. Uncertain container/custom-rendered canvas (e.g. Godot, Unity, Unreal, ImGui, SDL)
    #    where UIA exposes only an outer Window/Pane/Custom/Group or no control type.
    #    Caller can attempt a delayed-rendering Ctrl+V probe and fall back to Scenario B
    #    if nothing reads the clipboard.
    probe_eligible = (
        proc_lower != "explorer.exe"
        and fg_lower not in _DESKTOP_SHELL_CLASSES
        and uia_control_type in (
            None,
            UIA_WINDOW_CONTROL_TYPE_ID,
            UIA_PANE_CONTROL_TYPE_ID,
            UIA_CUSTOM_CONTROL_TYPE_ID,
            UIA_GROUP_CONTROL_TYPE_ID,
        )
    )
    return make(False, "no_editable_focus_detected", probe=probe_eligible)


def _configure_comtypes_gen_dir() -> None:
    """Ensure comtypes writes generated typelib wrappers to a writable AppData cache."""
    try:
        import comtypes.client

        cache_dir = get_app_data_dir() / "comtypes_gen"
        cache_dir.mkdir(parents=True, exist_ok=True)
        comtypes.client.gen_dir = str(cache_dir)
    except Exception:
        logger.debug("Could not set comtypes gen_dir", exc_info=True)


def _query_uia_focused_signals() -> dict[str, object]:
    """Query Windows UI Automation for the currently focused element's properties."""
    signals: dict[str, object] = {}
    _configure_comtypes_gen_dir()

    import comtypes
    import comtypes.client

    comtypes.CoInitialize()
    try:
        uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
        automation = comtypes.client.CreateObject(
            uia_mod.CUIAutomation,
            interface=uia_mod.IUIAutomation,
        )
        element = automation.GetFocusedElement()
        if not element:
            return signals

        # AccessKit-based apps (e.g. Godot with accessibility enabled) may return the outer
        # Window (50032) from GetFocusedElement() even when an inner Edit has keyboard focus.
        try:
            if int(element.CurrentControlType) == UIA_WINDOW_CONTROL_TYPE_ID:
                cond = automation.CreatePropertyCondition(UIA_HAS_KEYBOARD_FOCUS_PROP_ID, True)
                focused_desc = element.FindFirst(UIA_TREE_SCOPE_DESCENDANTS, cond)
                if focused_desc:
                    element = focused_desc
        except Exception:
            pass

        try:
            signals["uia_enabled"] = bool(element.CurrentIsEnabled)
        except Exception:
            pass
        try:
            signals["uia_control_type"] = int(element.CurrentControlType)
        except Exception:
            pass
        try:
            signals["uia_class_name"] = str(element.CurrentClassName or "")
        except Exception:
            pass
        try:
            signals["uia_has_value_pattern"] = bool(
                element.GetCurrentPropertyValue(UIA_IS_VALUE_PATTERN_AVAILABLE_PROP_ID)
            )
        except Exception:
            pass
        try:
            if signals.get("uia_has_value_pattern"):
                signals["uia_is_readonly"] = bool(
                    element.GetCurrentPropertyValue(UIA_VALUE_IS_READONLY_PROP_ID)
                )
        except Exception:
            pass
        try:
            signals["uia_has_text_edit_pattern"] = bool(
                element.GetCurrentPropertyValue(UIA_IS_TEXT_EDIT_PATTERN_AVAILABLE_PROP_ID)
            )
        except Exception:
            pass
        try:
            aria_role = element.GetCurrentPropertyValue(UIA_ARIA_ROLE_PROP_ID)
            if isinstance(aria_role, str):
                signals["uia_aria_role"] = aria_role
        except Exception:
            pass
        try:
            aria_props = element.GetCurrentPropertyValue(UIA_ARIA_PROPERTIES_PROP_ID)
            if isinstance(aria_props, str):
                signals["uia_aria_properties"] = aria_props
        except Exception:
            pass

        # Check TextPattern2 active caret when element is a Document without clear ValuePattern
        if (
            signals.get("uia_control_type") == UIA_DOCUMENT_CONTROL_TYPE_ID
            and not signals.get("uia_has_value_pattern")
            and not signals.get("uia_has_text_edit_pattern")
        ):
            try:
                pattern_unk = element.GetCurrentPattern(UIA_TEXT_PATTERN2_ID)
                if pattern_unk:
                    tp2 = pattern_unk.QueryInterface(uia_mod.IUIAutomationTextPattern2)
                    is_active, _caret_range = tp2.GetCaretRange()
                    signals["uia_has_active_caret"] = bool(is_active)
            except Exception:
                pass
    except Exception as exc:
        logger.debug("UIA focused element query failed: %s", exc)
    finally:
        try:
            comtypes.CoUninitialize()
        except Exception:
            pass

    return signals


def detect_editable_focus(own_pid: Optional[int] = None) -> FocusInfo:
    """Inspect the active Windows focus and return whether text can be pasted directly."""
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return FocusInfo(is_editable=False, reason="no_foreground_window")

    pid_val = wintypes.DWORD(0)
    thread_id = int(user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val)))
    pid = int(pid_val.value)

    if own_pid is None:
        own_pid = os.getpid()
    if pid == own_pid:
        return FocusInfo(is_editable=False, reason="own_process_window")

    fg_class = _get_window_class(hwnd)
    process_name = _get_process_name(pid)
    has_caret, caret_blinking, focus_hwnd_class = _get_gui_caret_info(thread_id)
    uia_signals = _query_uia_focused_signals()

    result = evaluate_focus_signals(
        fg_class=fg_class,
        process_name=process_name,
        has_win32_caret=has_caret,
        caret_blinking=caret_blinking,
        focus_hwnd_class=focus_hwnd_class,
        uia_enabled=uia_signals.get("uia_enabled"),  # type: ignore[arg-type]
        uia_control_type=uia_signals.get("uia_control_type"),  # type: ignore[arg-type]
        uia_class_name=str(uia_signals.get("uia_class_name", "")),
        uia_has_value_pattern=uia_signals.get("uia_has_value_pattern"),  # type: ignore[arg-type]
        uia_is_readonly=uia_signals.get("uia_is_readonly"),  # type: ignore[arg-type]
        uia_has_text_edit_pattern=uia_signals.get("uia_has_text_edit_pattern"),  # type: ignore[arg-type]
        uia_aria_role=str(uia_signals.get("uia_aria_role", "")),
        uia_aria_properties=str(uia_signals.get("uia_aria_properties", "")),
        uia_has_active_caret=uia_signals.get("uia_has_active_caret"),  # type: ignore[arg-type]
    )
    logger.info(
        "Focus detection: editable=%s probe=%s reason=%s proc=%s class=%s uia_type=%s uia_cls=%s aria=%s",
        result.is_editable,
        result.should_probe_paste,
        result.reason,
        result.process_name,
        result.window_class,
        result.uia_control_type,
        result.uia_class_name,
        result.uia_aria_role,
    )
    return result
