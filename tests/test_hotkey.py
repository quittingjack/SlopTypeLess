"""Unit tests for PushToTalkStateMachine (Alt swallowing & repeat filtering)."""

from sloptypeless.hotkey import (
    LLKHF_INJECTED,
    PushToTalkStateMachine,
    WM_KEYDOWN,
    WM_KEYUP,
    WM_SYSKEYDOWN,
    WM_SYSKEYUP,
)

VK_RMENU = 0xA5
VK_LMENU = 0xA4


def test_right_alt_swallowed_and_repeats_filtered():
    now = [10.0]
    sm = PushToTalkStateMachine(VK_RMENU, clock=lambda: now[0])

    # Initial Right Alt press -> swallowed & emits "press"
    swallow, action, dur = sm.handle_key_event(VK_RMENU, WM_SYSKEYDOWN, 0)
    assert swallow is True
    assert action == "press"
    assert dur == 0.0

    # Key auto-repeat while held -> swallowed, NO duplicate press emitted
    now[0] = 10.3
    swallow, action, dur = sm.handle_key_event(VK_RMENU, WM_SYSKEYDOWN, 0)
    assert swallow is True
    assert action is None

    # Release Right Alt -> swallowed (prevents menu bar activation!) & emits "release"
    now[0] = 11.25
    swallow, action, dur = sm.handle_key_event(VK_RMENU, WM_SYSKEYUP, 0)
    assert swallow is True
    assert action == "release"
    assert abs(dur - 1.25) < 1e-6

    # Stray keyup -> swallowed, no event
    swallow, action, _ = sm.handle_key_event(VK_RMENU, WM_KEYUP, 0)
    assert swallow is True
    assert action is None


def test_other_keys_and_injected_events_pass_through():
    sm = PushToTalkStateMachine(VK_RMENU)

    # Left Alt passes through untouched (Alt+Tab, Alt+F4 stay intact)
    swallow, action, _ = sm.handle_key_event(VK_LMENU, WM_SYSKEYDOWN, 0)
    assert swallow is False
    assert action is None

    # Injected Right Alt event passes through
    swallow, action, _ = sm.handle_key_event(VK_RMENU, WM_KEYDOWN, LLKHF_INJECTED)
    assert swallow is False
    assert action is None


def test_update_target_vk_and_force_release():
    now = [5.0]
    sm = PushToTalkStateMachine(VK_RMENU, clock=lambda: now[0])
    sm.handle_key_event(VK_RMENU, WM_SYSKEYDOWN, 0)
    assert sm.is_pressed is True

    now[0] = 6.5
    dur = sm.force_release()
    assert dur is not None and abs(dur - 1.5) < 1e-6
    assert sm.is_pressed is False

    sm.update_target_vk(0x78)  # F9
    assert sm.target_vk == 0x78
    swallow, action, _ = sm.handle_key_event(0x78, WM_KEYDOWN, 0)
    assert swallow is True
    assert action == "press"
