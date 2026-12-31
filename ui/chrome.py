"""自绘控件语言：字距标签、玻璃卡片、悬停/按下 chrome 和 chip。

主窗口和统计面板共用这一套，避免两个窗口各写一份 hover/pressed 逻辑。用法是当
作普通 Python 混入类放在 NSObject 之后：

    class StatsWindowController(NSObject, ChromeKit):
        def initWithApp_(self, app):
            ...
            ChromeKit.__init__(self)

**ObjC 会调用的 selector 必须留在控制器上**：PyObjC 只为 ObjC 子类自己定义的
方法生成 selector，混入类里的 `mouseEntered:` 不会被导出，所以跟踪区回调要靠
控制器上的两行转发。其余方法只被 Python 代码调用，放在混入类里没问题。

透明无边框 NSButton 不会自己画按下状态，行内可见文字和图标也不在按钮上，所以
按下反馈用本地鼠标监听反查指针下的控件，只重画、不拦截事件。
"""
from __future__ import annotations

import AppKit
import objc

from ui import motion
from ui import theme


class CardStack:
    """自上而下发放卡片矩形，让一页保持同一个节奏，不用手写绝对 y 坐标。"""

    def __init__(self, width, top, gap=14.0):
        self.width = width
        self.gap = gap
        self.cursor = top

    def card(self, height):
        y = self.cursor - height
        self.cursor = y - self.gap
        return (0, y, self.width, height)


class ChromeKit:
    """给宿主窗口提供 `_label` / `_card` / `_chip` / `_chrome` 等方法。

    宿主需要提供 `self.window`（NSWindow）和 `self.app._logger`。
    """

    def __init__(self):
        # trigger -> (背景视图, {状态: (fill, border, radius, border_width)})
        self._chrome_styles = {}
        self._chrome_modes = {}
        # 最近一次真正画出去的状态，方便调试和测试核对。
        self._chrome_painted = {}
        self._chip_parts = {}
        self._label_tracking = {}
        self._pressed_trigger = None
        self._mouse_monitor = None
        self._mouse_feedback_failed = False
        self._transient_chrome = []

    # -- 文字 ------------------------------------------------------------
    @objc.python_method
    def _label(self, title, x, y, w, h=18, size=13, secondary=False, parent=None,
               weight=None, align=None, tracking=None):
        label = AppKit.NSTextField.labelWithString_(title)
        label.setFrame_(AppKit.NSMakeRect(x, y, w, h))
        label.setFont_(AppKit.NSFont.systemFontOfSize_weight_(size, weight) if weight
                       else AppKit.NSFont.systemFontOfSize_(size))
        label.setTextColor_(
            AppKit.NSColor.secondaryLabelColor() if secondary else AppKit.NSColor.labelColor())
        if align is not None:
            label.setAlignment_(align)
        if tracking:
            # 记下字距，之后改文字时重画，否则 setStringValue_ 会把属性串换回默认字距。
            self._track(label, tracking)
        (parent or self.window.contentView()).addSubview_(label)
        return label

    @objc.python_method
    def _multiline(self, text, x, y, w, h, size=13, lines=2, parent=None, secondary=False):
        label = self._label(text, x, y, w, h, size, secondary, parent)
        label.setUsesSingleLineMode_(False)
        label.setLineBreakMode_(AppKit.NSLineBreakByWordWrapping)
        label.setMaximumNumberOfLines_(lines)
        return label

    @objc.python_method
    def _track(self, label, tracking):
        """记下字距并重画；颜色或字号改完之后调用才能拿到正确的属性。"""
        self._label_tracking[label] = tracking
        self._apply_tracking(label)

    @objc.python_method
    def _apply_tracking(self, label):
        tracking = self._label_tracking.get(label)
        if not tracking:
            return
        attributes = {AppKit.NSKernAttributeName: tracking}
        font = label.font()
        if font is not None:
            attributes[AppKit.NSFontAttributeName] = font
        color = label.textColor()
        if color is not None:
            attributes[AppKit.NSForegroundColorAttributeName] = color
        label.setAttributedStringValue_(
            AppKit.NSAttributedString.alloc().initWithString_attributes_(
                label.stringValue(), attributes))

    @objc.python_method
    def _set_text(self, label, value):
        """改文字并保留这个标签的字距。"""
        label.setStringValue_(value)
        self._apply_tracking(label)

    # -- chrome ----------------------------------------------------------
    @objc.python_method
    def _paint_chrome_layer(self, view, fill, border, radius, border_width):
        fill, border = motion.surface(fill, border)
        layer = view.layer()
        layer.setCornerRadius_(radius)
        layer.setMasksToBounds_(True)
        layer.setBackgroundColor_(theme.tint(fill).CGColor())
        layer.setBorderWidth_(border_width if border[3] > 0 else 0.0)
        layer.setBorderColor_(theme.tint(border).CGColor())

    @objc.python_method
    def _chrome(self, parent, x, y, width, height, radius, fill, border, border_width=0.8):
        view = AppKit.NSView.alloc().initWithFrame_(AppKit.NSMakeRect(x, y, width, height))
        view.setWantsLayer_(True)
        self._paint_chrome_layer(view, fill, border, radius, border_width)
        parent.addSubview_(view)
        return view

    @objc.python_method
    def _register_chrome(self, trigger, view, states, mode="normal", transient=False):
        """把一个可交互控件绑到它的背景上，状态变化时一起重画。"""
        self._chrome_styles[trigger] = (view, states)
        self._chrome_modes[trigger] = mode
        if transient:
            # 浮层每次打开重建，旧控件的窗口会消失；记下它们以便下次打开前清掉。
            self._transient_chrome.append(trigger)
        area = AppKit.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            trigger.bounds(),
            AppKit.NSTrackingMouseEnteredAndExited | AppKit.NSTrackingActiveInActiveApp,
            self, None)
        trigger.addTrackingArea_(area)

    @objc.python_method
    def _drop_transient_chrome(self):
        for trigger in self._transient_chrome:
            self._chrome_styles.pop(trigger, None)
            self._chrome_modes.pop(trigger, None)
            self._chrome_painted.pop(trigger, None)
            if trigger is self._pressed_trigger:
                self._pressed_trigger = None
        self._transient_chrome = []

    @objc.python_method
    def _set_chrome_mode(self, trigger, mode):
        self._chrome_modes[trigger] = mode
        self._repaint_chrome(trigger)

    @objc.python_method
    def _set_chrome_normal(self, trigger, fill, border, radius, border_width):
        entry = self._chrome_styles.get(trigger)
        if entry is None:
            return
        _, states = entry
        states["normal"] = (fill, border, radius, border_width)

    @objc.python_method
    def _repaint_chrome(self, trigger, hovered=False):
        entry = self._chrome_styles.get(trigger)
        if entry is None:
            return
        view, states = entry
        mode = self._chrome_modes.get(trigger, "normal")
        if trigger is self._pressed_trigger and "pressed" in states:
            # 按住优先于悬停和选中：手指还在屏幕上时不能看起来像没反应。
            mode = "pressed"
        elif hovered and mode != "selected":
            mode = "hover"
        fill, border, radius, border_width = states.get(mode) or states["normal"]
        self._chrome_painted[trigger] = (mode, fill, border, radius, border_width)
        self._paint_chrome_layer(view, fill, border, radius, border_width)

    @objc.python_method
    def _chrome_entered(self, sender):
        if sender in self._chrome_styles:
            self._repaint_chrome(sender, True)

    @objc.python_method
    def _chrome_exited(self, sender):
        if sender in self._chrome_styles:
            self._repaint_chrome(sender, False)

    # -- 按下反馈 --------------------------------------------------------
    @objc.python_method
    def _install_mouse_feedback(self):
        """本地鼠标监听只用来画 pressed 态，不拦截事件。"""
        if self._mouse_monitor is not None:
            return
        mask = (AppKit.NSEventMaskLeftMouseDown | AppKit.NSEventMaskLeftMouseUp
                | AppKit.NSEventMaskLeftMouseDragged)
        self._mouse_monitor = AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            mask, self._mouse_feedback_handler)

    @objc.python_method
    def _remove_mouse_feedback(self):
        if self._mouse_monitor is not None:
            AppKit.NSEvent.removeMonitor_(self._mouse_monitor)
            self._mouse_monitor = None

    @objc.python_method
    def _mouse_feedback_handler(self, event):
        try:
            self._apply_mouse_feedback(event)
        except Exception:
            # 按下反馈只是手感层，绝不能因为坐标换算失败或控件已销毁而影响真正的
            # 事件派发；只报一次，避开每次点击刷日志。
            self._pressed_trigger = None
            if not self._mouse_feedback_failed:
                self._mouse_feedback_failed = True
                self.app._logger.warning("CmdTalk 按下反馈失败，已忽略", exc_info=True)
        return event

    @objc.python_method
    def _apply_mouse_feedback(self, event):
        kind = event.type()
        if kind not in (AppKit.NSEventTypeLeftMouseDown, AppKit.NSEventTypeLeftMouseUp,
                        AppKit.NSEventTypeLeftMouseDragged):
            return
        # 浮层自成一个窗口，所以坐标要按事件自己的窗口换算。
        window = event.window()
        content = window.contentView() if window is not None else None
        if content is None:
            return
        point = content.convertPoint_fromView_(event.locationInWindow(), None)
        if kind == AppKit.NSEventTypeLeftMouseDown:
            self._press_begin_at(point, window, content)
        elif kind == AppKit.NSEventTypeLeftMouseUp:
            self._press_end_at(point, window, content)
        else:
            self._press_move_at(point, window, content)

    @objc.python_method
    def _trigger_at(self, point, window=None, content=None):
        """窗口坐标下的点落在哪个已注册控件上；后注册的在上层，优先命中。"""
        if window is None:
            window = self.window
            content = window.contentView() if window is not None else None
        if content is None:
            return None
        for trigger in reversed(list(self._chrome_styles)):
            if trigger.window() is not window:
                continue
            rect = content.convertRect_fromView_(trigger.bounds(), trigger)
            if (rect.origin.x <= point.x <= rect.origin.x + rect.size.width
                    and rect.origin.y <= point.y <= rect.origin.y + rect.size.height):
                return trigger
        return None

    @objc.python_method
    def _press_begin_at(self, point, window=None, content=None):
        trigger = self._trigger_at(point, window, content)
        if trigger is None or trigger is self._pressed_trigger:
            return
        previous, self._pressed_trigger = self._pressed_trigger, trigger
        if previous is not None:
            self._repaint_chrome(previous)
        self._repaint_chrome(trigger)

    @objc.python_method
    def _press_move_at(self, point, window=None, content=None):
        """按住后拖开就取消：手势可以拖出目标作废。"""
        trigger = self._pressed_trigger
        if trigger is None:
            return
        if self._trigger_at(point, window, content) is trigger:
            return
        self._pressed_trigger = None
        self._repaint_chrome(trigger)

    @objc.python_method
    def _press_end_at(self, point, window=None, content=None):
        trigger = self._pressed_trigger
        if trigger is None:
            return
        self._pressed_trigger = None
        self._repaint_chrome(trigger, self._trigger_at(point, window, content) is trigger)

    # -- 卡片与组合控件 --------------------------------------------------
    @objc.python_method
    def _card(self, parent, rect, title=None, subtitle=None):
        x, y, width, height = rect
        panel = AppKit.NSVisualEffectView.alloc().initWithFrame_(
            AppKit.NSMakeRect(x, y, width, height))
        panel.setMaterial_(AppKit.NSVisualEffectMaterialPopover)
        panel.setBlendingMode_(AppKit.NSVisualEffectBlendingModeWithinWindow)
        panel.setState_(AppKit.NSVisualEffectStateFollowsWindowActiveState)
        panel.setWantsLayer_(True)
        fill, border = motion.surface(theme.CARD_FILL, theme.CARD_BORDER)
        panel.layer().setCornerRadius_(theme.CARD_RADIUS)
        panel.layer().setMasksToBounds_(True)
        panel.layer().setBackgroundColor_(theme.tint(fill).CGColor())
        panel.layer().setBorderWidth_(0.8)
        panel.layer().setBorderColor_(theme.tint(border).CGColor())
        parent.addSubview_(panel)
        if title:
            self._label(title, x + 18, y + height - 30, width - 36, 20, 14,
                        weight=AppKit.NSFontWeightSemibold, parent=parent)
        if subtitle:
            self._label(subtitle, x + 18, y + height - 50, width - 36, 16, 11, True,
                        parent=parent)
        return panel

    @objc.python_method
    def _add_separator(self, parent, y, x=18, width=580):
        # 自绘 hairline 而不是 NSBox 分隔符：后者在玻璃卡片上几乎看不见。
        return self._chrome(parent, x, y, width, 1, 0.5, theme.HAIRLINE, theme.BARE, 0.0)

    @objc.python_method
    def _text_with_symbol(self, parent, x, y, width, height, title, symbol=None,
                          size=12, weight=None, tint=None,
                          align=AppKit.NSCenterTextAlignment, glyph=14, gap=7):
        """手工排一组「图标 + 文字」并返回 (label, icon)。

        NSButton 会把图标钉在前边缘、标题单独居中，中间裂开一大段空白；这里先量
        文字宽度再整组排，标签多长都贴着。
        """
        label = self._label(title, x, y, width, 16, size, False, parent,
                            weight=weight, align=align)
        if tint is not None:
            label.setTextColor_(theme.tint(tint))
        label.sizeToFit()
        _, measured = label.frame()
        text_width, text_height = measured.width, measured.height
        text_y = y + (height - text_height) / 2
        icon = None
        start = x
        if symbol:
            group = glyph + gap + text_width
            start = x + (width - group) / 2 if align == AppKit.NSCenterTextAlignment else x
            icon = AppKit.NSImageView.alloc().initWithFrame_(
                AppKit.NSMakeRect(start, y + (height - glyph) / 2, glyph, glyph))
            icon.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
                symbol, title))
            icon.setContentTintColor_(
                theme.tint(tint) if tint is not None else AppKit.NSColor.labelColor())
            parent.addSubview_(icon)
            label.setAlignment_(AppKit.NSLeftTextAlignment)
            start += glyph + gap
        label.setFrame_(AppKit.NSMakeRect(start, text_y, text_width, text_height))
        return label, icon

    @objc.python_method
    def _chip_states(self, fill, border, radius):
        """quiet/primary 控件的三态表；自定义背景（如状态胶囊）也能用。"""
        return {
            "normal": (fill, border, radius, 0.8),
            "hover": (theme.CHIP_HOVER_FILL, theme.CHIP_HOVER_BORDER, radius, 0.8),
            "pressed": (theme.CHIP_PRESSED_FILL, theme.CHIP_PRESSED_BORDER, radius, 0.8),
        }

    @objc.python_method
    def _chip(self, parent, title, action, x, y, width, height=32, symbol=None,
              style="quiet"):
        fill, border = (
            (theme.CHIP_PRIMARY_FILL, theme.CHIP_PRIMARY_BORDER) if style == "primary"
            else (theme.CHIP_QUIET_FILL, theme.CHIP_QUIET_BORDER)
        )
        radius = theme.CHIP_RADIUS
        plate = self._chrome(parent, x, y, width, height, radius, fill, border)
        button = AppKit.NSButton.buttonWithTitle_target_action_("", self, action)
        parts = {"title": title, "symbol": symbol, "style": style,
                 "rect": (x, y, width, height), "text": None, "icon": None}
        self._chip_parts[button] = parts
        # 先画可见部件，最后放透明按钮：按钮要在最上层才不会吞掉点击。
        self._paint_chip_parts(parts, parent)
        button.setFrame_(AppKit.NSMakeRect(x, y, width, height))
        button.setBordered_(False)
        button.setAccessibilityLabel_(title)
        parent.addSubview_(button)
        self._register_chrome(button, plate, self._chip_states(fill, border, radius))
        return button

    @objc.python_method
    def _paint_chip_parts(self, parts, parent):
        if parts["text"] is not None:
            parts["text"].removeFromSuperview()
            parts["text"] = None
        if parts["icon"] is not None:
            parts["icon"].removeFromSuperview()
            parts["icon"] = None
        x, y, width, height = parts["rect"]
        parts["text"], parts["icon"] = self._text_with_symbol(
            parent, x, y, width, height, parts["title"], parts["symbol"], 12,
            AppKit.NSFontWeightMedium,
            theme.ACCENT_TEXT if parts["style"] == "primary" else None)

    @objc.python_method
    def _set_chip_title(self, button, title, symbol=None):
        """就地改 chip 文案；可见文字和图标不在按钮上。"""
        parts = self._chip_parts.get(button)
        if parts is None:
            return
        parts["title"] = title
        if symbol is not None:
            parts["symbol"] = symbol
        button.setAccessibilityLabel_(title)
        self._paint_chip_parts(parts, button.superview())

    @objc.python_method
    def _row(self, parent, x, y, width, height, title, detail, chips=()):
        """卡片里的一行：左边标题加说明，右边动作。"""
        used = sum(chip[2] + 8 for chip in chips)
        text_width = max(180.0, width - 20 - used)
        detail_y = y + (height - 38) / 2
        self._label(title, x, detail_y + 20, text_width, 18, 13,
                    weight=AppKit.NSFontWeightMedium, parent=parent)
        self._label(detail, x, detail_y, text_width, 16, 11, True, parent=parent)
        cursor = x + width - used
        for label, action, chip_width, symbol, style in chips:
            cursor += 8
            self._chip(parent, label, action, cursor, y + (height - 32) / 2, chip_width,
                       32, symbol, style)
            cursor += chip_width