"""Unit tests for smart editable-focus detection (Scenario A vs Scenario B)."""

from sloptypeless.focus import (
    UIA_COMBOBOX_CONTROL_TYPE_ID,
    UIA_DOCUMENT_CONTROL_TYPE_ID,
    UIA_EDIT_CONTROL_TYPE_ID,
    UIA_PANE_CONTROL_TYPE_ID,
    UIA_WINDOW_CONTROL_TYPE_ID,
    evaluate_focus_signals,
)


def test_chrome_input_box_is_editable():
    res = evaluate_focus_signals(
        fg_class="Chrome_WidgetWin_1",
        process_name="chrome.exe",
        has_win32_caret=False,
        caret_blinking=False,
        focus_hwnd_class="Chrome_RenderWidgetHostHWND",
        uia_enabled=True,
        uia_control_type=UIA_EDIT_CONTROL_TYPE_ID,
        uia_has_value_pattern=True,
        uia_is_readonly=False,
    )
    assert res.is_editable is True


def test_chrome_readonly_webpage_routes_to_scenario_b():
    res = evaluate_focus_signals(
        fg_class="Chrome_WidgetWin_1",
        process_name="chrome.exe",
        has_win32_caret=False,
        caret_blinking=False,
        focus_hwnd_class="Chrome_RenderWidgetHostHWND",
        uia_enabled=True,
        uia_control_type=UIA_DOCUMENT_CONTROL_TYPE_ID,
        uia_has_value_pattern=False,
        uia_has_text_edit_pattern=False,
    )
    assert res.is_editable is False


def test_chrome_contenteditable_textbox_is_editable():
    res = evaluate_focus_signals(
        fg_class="Chrome_WidgetWin_1",
        process_name="chrome.exe",
        has_win32_caret=False,
        caret_blinking=False,
        focus_hwnd_class="Chrome_RenderWidgetHostHWND",
        uia_enabled=True,
        uia_control_type=UIA_DOCUMENT_CONTROL_TYPE_ID,
        uia_aria_role="textbox",
    )
    assert res.is_editable is True


def test_desktop_and_fullscreen_game_route_to_scenario_b():
    desktop = evaluate_focus_signals(
        fg_class="Progman",
        process_name="explorer.exe",
        has_win32_caret=False,
        caret_blinking=False,
        focus_hwnd_class="SysListView32",
        uia_enabled=True,
        uia_control_type=UIA_PANE_CONTROL_TYPE_ID,
    )
    assert desktop.is_editable is False

    game = evaluate_focus_signals(
        fg_class="UnrealWindow",
        process_name="Game.exe",
        has_win32_caret=False,
        caret_blinking=False,
        focus_hwnd_class="UnrealWindow",
        uia_enabled=True,
        uia_control_type=UIA_PANE_CONTROL_TYPE_ID,
    )
    assert game.is_editable is False


def test_terminals_and_classic_editors_are_editable():
    wt = evaluate_focus_signals(
        fg_class="CASCADIA_HOSTING_WINDOW_CLASS",
        process_name="WindowsTerminal.exe",
        has_win32_caret=False,
        caret_blinking=False,
        focus_hwnd_class="Windows.UI.Input.InputSite.WindowClass",
    )
    assert wt.is_editable is True

    win32_caret = evaluate_focus_signals(
        fg_class="SunAwtFrame",
        process_name="idea64.exe",
        has_win32_caret=True,
        caret_blinking=True,
        focus_hwnd_class="SunAwtCanvas",
    )
    assert win32_caret.is_editable is True


def test_readonly_edit_and_combobox_rejected():
    ro_edit = evaluate_focus_signals(
        fg_class="Dialog",
        process_name="app.exe",
        has_win32_caret=False,
        caret_blinking=False,
        focus_hwnd_class="Edit",
        uia_enabled=True,
        uia_control_type=UIA_EDIT_CONTROL_TYPE_ID,
        uia_has_value_pattern=True,
        uia_is_readonly=True,
    )
    assert ro_edit.is_editable is False

    ro_combo = evaluate_focus_signals(
        fg_class="Dialog",
        process_name="app.exe",
        has_win32_caret=False,
        caret_blinking=False,
        focus_hwnd_class="ComboBox",
        uia_enabled=True,
        uia_control_type=UIA_COMBOBOX_CONTROL_TYPE_ID,
        uia_has_value_pattern=True,
        uia_is_readonly=True,
    )
    assert ro_combo.is_editable is False
    assert ro_combo.should_probe_paste is False


def test_godot_and_custom_canvas_windows_are_marked_for_delayed_render_probe():
    godot = evaluate_focus_signals(
        fg_class="Engine",
        process_name="Godot_v4.7.2-stable_win64.exe",
        has_win32_caret=False,
        caret_blinking=False,
        focus_hwnd_class="Engine",
        uia_enabled=True,
        uia_control_type=UIA_WINDOW_CONTROL_TYPE_ID,
        uia_class_name="Engine",
        uia_aria_role="region",
    )
    assert godot.is_editable is False
    assert godot.should_probe_paste is True

    # Desktop, static webpage, and Explorer tray buttons MUST NOT probe with Ctrl+V
    desktop = evaluate_focus_signals(
        fg_class="Progman",
        process_name="explorer.exe",
        has_win32_caret=False,
        caret_blinking=False,
        focus_hwnd_class="SysListView32",
        uia_enabled=True,
        uia_control_type=UIA_PANE_CONTROL_TYPE_ID,
    )
    assert desktop.should_probe_paste is False

    tray_btn = evaluate_focus_signals(
        fg_class="TopLevelWindowForOverflowXamlIsland",
        process_name="explorer.exe",
        has_win32_caret=False,
        caret_blinking=False,
        focus_hwnd_class="TopLevelWindowForOverflowXamlIsland",
        uia_enabled=True,
        uia_control_type=50000,  # UIA Button
        uia_class_name="SystemTray.NormalButton",
    )
    assert tray_btn.is_editable is False
    assert tray_btn.should_probe_paste is False

    static_web = evaluate_focus_signals(
        fg_class="Chrome_WidgetWin_1",
        process_name="chrome.exe",
        has_win32_caret=False,
        caret_blinking=False,
        focus_hwnd_class="Chrome_RenderWidgetHostHWND",
        uia_enabled=True,
        uia_control_type=UIA_DOCUMENT_CONTROL_TYPE_ID,
        uia_has_value_pattern=False,
        uia_has_text_edit_pattern=False,
    )
    assert static_web.is_editable is False
    assert static_web.should_probe_paste is False
