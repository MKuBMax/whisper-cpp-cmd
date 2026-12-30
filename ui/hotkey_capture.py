"""A small native field that records a global dictation shortcut."""

import AppKit
import objc

from core.hotkeys import (
    MODIFIER_KEYCODE_FLAGS,
    MODIFIER_KEYCODE_NAMES,
    make_custom_hotkey,
)


_FLAG_BY_MODIFIER = {
    "command": AppKit.NSEventModifierFlagCommand,
    "option": AppKit.NSEventModifierFlagOption,
    "shift": AppKit.NSEventModifierFlagShift,
    "control": AppKit.NSEventModifierFlagControl,
}
_RELEVANT_MODIFIER_MASK = sum(_FLAG_BY_MODIFIER.values())


class HotkeyCaptureField(AppKit.NSTextField):
    """Captures a key-down chord and the existing modifier-only shortcuts."""

    def initWithFrame_delegate_(self, frame, delegate):
        self = objc.super(HotkeyCaptureField, self).initWithFrame_(frame)
        if self is None:
            return None
        self.delegate = delegate
        self._recording = False
        self._last_modifier_flags = 0
        self._modifier_session_codes = set()
        self.setEditable_(False)
        self.setSelectable_(False)
        self.setBezeled_(True)
        self.setBezelStyle_(AppKit.NSTextFieldRoundedBezel)
        self.setDrawsBackground_(True)
        self.setBackgroundColor_(
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.15, 0.18, 0.22, 1.0)
        )
        self.setTextColor_(AppKit.NSColor.labelColor())
        self.setFont_(AppKit.NSFont.systemFontOfSize_weight_(13, AppKit.NSFontWeightSemibold))
        self.setAlignment_(AppKit.NSTextAlignmentCenter)
        return self

    def acceptsFirstResponder(self):
        return True

    @objc.python_method
    def begin_recording(self):
        self._recording = True
        self._last_modifier_flags = 0
        self._modifier_session_codes.clear()
        self.setStringValue_("按下快捷键；Esc 取消")

    @objc.python_method
    def end_recording(self):
        self._recording = False
        self._modifier_session_codes.clear()
        self._last_modifier_flags = 0

    def keyDown_(self, event):
        if not self._recording:
            return
        keycode = int(event.keyCode())
        if keycode == 53:
            self.delegate.cancelHotkeyRecording_(self)
            return
        if keycode in MODIFIER_KEYCODE_NAMES:
            return
        event_flags = int(event.modifierFlags())
        modifiers = {
            name for name, flag in _FLAG_BY_MODIFIER.items()
            if event_flags & flag
        }
        value = make_custom_hotkey(keycode, modifiers)
        if value is not None:
            self.delegate.hotkeyCaptureDidRecord_(value)

    def flagsChanged_(self, event):
        if not self._recording:
            return
        keycode = int(event.keyCode())
        modifier = MODIFIER_KEYCODE_FLAGS.get(keycode)
        flags = int(event.modifierFlags()) & _RELEVANT_MODIFIER_MASK
        if modifier is not None:
            flag = _FLAG_BY_MODIFIER[modifier]
            was_down = bool(self._last_modifier_flags & flag)
            is_down = bool(flags & flag)
            if is_down:
                self._modifier_session_codes.add(keycode)
            elif was_down:
                self._modifier_session_codes.add(keycode)

        if flags == 0 and self._last_modifier_flags != 0:
            candidates = set(self._modifier_session_codes)
            self._modifier_session_codes.clear()
            if len(candidates) == 1:
                value = MODIFIER_KEYCODE_NAMES.get(next(iter(candidates)))
                if value is not None:
                    self.delegate.hotkeyCaptureDidRecord_(value)
                    self._last_modifier_flags = flags
                    return
        self._last_modifier_flags = flags
