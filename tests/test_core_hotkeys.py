from core.hotkeys import (
    format_hotkey,
    is_valid_hotkey,
    make_custom_hotkey,
    parse_hotkey,
)


def test_custom_hotkey_round_trip_and_display():
    value = make_custom_hotkey(49, {"command", "shift"})

    assert value == "custom:49:shift+command"
    assert parse_hotkey(value) == {
        "kind": "custom",
        "name": value,
        "keycode": 49,
        "modifiers": frozenset({"command", "shift"}),
    }
    assert format_hotkey(value) == "⇧⌘Space"


def test_legacy_modifier_keys_are_valid_and_keep_labels():
    assert is_valid_hotkey("cmd_r")
    assert is_valid_hotkey("alt_l")
    assert format_hotkey("alt_l") == "左 Option"


def test_custom_hotkey_rejects_modifier_keys_and_invalid_modifiers():
    assert make_custom_hotkey(54, {"command"}) is None
    assert make_custom_hotkey(49, {"caps_lock"}) is None
    assert not is_valid_hotkey("custom:49:command+command")
    assert not is_valid_hotkey("custom:128:command")
