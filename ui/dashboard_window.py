"""One native window for setup, readiness and everyday preferences."""
import time
import AppKit
import objc
from Foundation import NSObject, NSTimer, NSBundle
from core.model_download import RECOMMENDED_MODEL
from core.hotkeys import format_hotkey
from ui.hotkey_capture import HotkeyCaptureField

# ---------------------------------------------------------------- layout tokens
# One set of numbers for the whole window: sidebar, header, cards and rows all read
# from here so pages stay on the same grid instead of hand-placed magic offsets.
WINDOW_WIDTH = 880
WINDOW_HEIGHT = 620
SIDEBAR_WIDTH = 204
CONTENT_X = 228
CONTENT_WIDTH = 624
CONTENT_BOTTOM = 24
HEADER_RULE = WINDOW_HEIGHT - 96
PAGE_TOP = WINDOW_HEIGHT - 112
PAGE_HEIGHT = PAGE_TOP - CONTENT_BOTTOM

CARD_RADIUS = 14
CARD_GAP = 14
CARD_FILL = (1.0, 1.0, 1.0, 0.05)
CARD_BORDER = (1.0, 1.0, 1.0, 0.11)
HAIRLINE = (1.0, 1.0, 1.0, 0.08)

NAV_ROW_HEIGHT = 38
NAV_ROW_GAP = 6

ACCENT = (0.22, 0.80, 0.84)
ACCENT_TEXT = (0.45, 0.90, 0.92)
WARN = (0.98, 0.76, 0.30)
BARE = (0.0, 0.0, 0.0, 0.0)
ROW_HOVER_FILL = (1.0, 1.0, 1.0, 0.07)
ROW_HOVER_BORDER = (1.0, 1.0, 1.0, 0.10)
ROW_SELECTED_FILL = (0.10, 0.42, 0.46, 0.34)
ROW_SELECTED_BORDER = (0.22, 0.80, 0.84, 0.50)
CHIP_PRIMARY_FILL = (0.10, 0.42, 0.46, 0.36)
CHIP_PRIMARY_BORDER = (0.22, 0.80, 0.84, 0.55)
CHIP_QUIET_FILL = (1.0, 1.0, 1.0, 0.07)
CHIP_QUIET_BORDER = (1.0, 1.0, 1.0, 0.14)
CHIP_HOVER_FILL = (1.0, 1.0, 1.0, 0.15)
CHIP_HOVER_BORDER = (1.0, 1.0, 1.0, 0.22)
TILE_FILL = (1.0, 1.0, 1.0, 0.07)
TILE_BORDER = (1.0, 1.0, 1.0, 0.14)
STATUS_TINTS = {
    "granted": (0.32, 0.85, 0.48),
    "needed": WARN,
    "waiting": WARN,
    "denied": (0.96, 0.48, 0.42),
    "restricted": (0.96, 0.48, 0.42),
    "unknown": (0.62, 0.66, 0.72),
}
PAGE_SYMBOLS = ("waveform", "lock.shield", "slider.horizontal.3", "clock.arrow.circlepath")
PAGE_SUBTITLES = (
    "按住快捷键说话，松开后自动写入光标处。",
    "听写需要麦克风与辅助功能；DEV 与正式版分别授权。",
    "麦克风、识别语言、快捷键与窗口行为。",
    "记录、统计、术语表、更新与诊断。",
)


def _tint(rgb):
    """Accept both (r, g, b) and (r, g, b, a) tokens so one accent works everywhere."""
    alpha = rgb[3] if len(rgb) > 3 else 1.0
    return AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(rgb[0], rgb[1], rgb[2], alpha)


def _status_tint(status):
    return STATUS_TINTS.get(status, STATUS_TINTS["unknown"])


class _CardStack:
    """Hands out card rectangles top-down so a page keeps one rhythm."""

    def __init__(self, width, gap=CARD_GAP):
        self.width = width
        self.gap = gap
        self.cursor = PAGE_HEIGHT

    def card(self, height):
        y = self.cursor - height
        self.cursor = y - self.gap
        return (0, y, self.width, height)


class DashboardWindowController(NSObject):
    def initWithApp_(self, app):
        self = objc.super(DashboardWindowController, self).init()
        if self is None:
            return None
        self.app = app
        self.window = None
        self._permission_status_labels = {}
        self._permission_buttons = {}
        self._model_names = []
        self._choice_tiles = {}
        self._choice_popover = None
        self._active_choice_key = None
        self._active_choice_options = []
        self._page_views = []
        self._page_buttons = []
        self._nav_rows = []
        self._permission_dots = {}
        self._selected_page = 0
        self._chrome_styles = {}
        self._chrome_modes = {}
        self._chip_parts = {}
        self._hotkey_capture_field = None
        self._hotkey_recording = False
        self._permission_timer = None
        self._permission_request_result = None
        self._permission_request_result_expires_at = None
        return self

    @objc.python_method
    def show(self):
        if self.window is None:
            try:
                self._build_window()
            except Exception:
                self.app._logger.exception("CmdTalk 控制窗口构建失败")
                raise
        self.app.refresh_accessibility_permission_status()
        self.refresh()
        if self._permission_timer is None:
            self._permission_timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                2.0, self, "pollPermissions:", None, True)
        self.window.makeKeyAndOrderFront_(None)
        AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        self.app._logger.info(
            "CmdTalk 控制窗口已显示：visible=%s frame=%s",
            self.window.isVisible(), self.window.frame()
        )

    @objc.python_method
    def _label(self, title, x, y, w, h=18, size=13, secondary=False, parent=None,
               weight=None, align=None):
        label = AppKit.NSTextField.labelWithString_(title)
        label.setFrame_(AppKit.NSMakeRect(x, y, w, h))
        label.setFont_(AppKit.NSFont.systemFontOfSize_weight_(size, weight) if weight
                       else AppKit.NSFont.systemFontOfSize_(size))
        label.setTextColor_(
            AppKit.NSColor.secondaryLabelColor() if secondary else AppKit.NSColor.labelColor())
        if align is not None:
            label.setAlignment_(align)
        (parent or self.window.contentView()).addSubview_(label)
        return label

    @objc.python_method
    def _multiline(self, text, x, y, w, h, size=13, lines=2, parent=None, secondary=False):
        label = self._label(text, x, y, w, h, size, secondary, parent)
        label.setUsesSingleLineMode_(False)
        label.setLineBreakMode_(AppKit.NSLineBreakByWordWrapping)
        label.setMaximumNumberOfLines_(lines)
        return label

    # -- chrome ------------------------------------------------------------
    @objc.python_method
    def _paint_chrome_layer(self, view, fill, border, radius, border_width):
        layer = view.layer()
        layer.setCornerRadius_(radius)
        layer.setMasksToBounds_(True)
        layer.setBackgroundColor_(_tint(fill).CGColor())
        layer.setBorderWidth_(border_width if border[3] > 0 else 0.0)
        layer.setBorderColor_(_tint(border).CGColor())

    @objc.python_method
    def _chrome(self, parent, x, y, width, height, radius, fill, border, border_width=0.8):
        view = AppKit.NSView.alloc().initWithFrame_(AppKit.NSMakeRect(x, y, width, height))
        view.setWantsLayer_(True)
        self._paint_chrome_layer(view, fill, border, radius, border_width)
        parent.addSubview_(view)
        return view

    @objc.python_method
    def _register_chrome(self, trigger, view, states, mode="normal"):
        """Bind one hoverable trigger to its background so states stay in sync."""
        self._chrome_styles[trigger] = (view, states)
        self._chrome_modes[trigger] = mode
        area = AppKit.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            trigger.bounds(),
            AppKit.NSTrackingMouseEnteredAndExited | AppKit.NSTrackingActiveInActiveApp,
            self, None)
        trigger.addTrackingArea_(area)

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
        if hovered and mode != "selected":
            mode = "hover"
        fill, border, radius, border_width = states.get(mode) or states["normal"]
        self._paint_chrome_layer(view, fill, border, radius, border_width)

    def mouseEntered_(self, sender):
        if sender in self._chrome_styles:
            self._repaint_chrome(sender, True)

    def mouseExited_(self, sender):
        if sender in self._chrome_styles:
            self._repaint_chrome(sender, False)

    @objc.python_method
    def _card(self, parent, rect, title=None, subtitle=None):
        x, y, width, height = rect
        panel = AppKit.NSVisualEffectView.alloc().initWithFrame_(
            AppKit.NSMakeRect(x, y, width, height))
        panel.setMaterial_(AppKit.NSVisualEffectMaterialPopover)
        panel.setBlendingMode_(AppKit.NSVisualEffectBlendingModeWithinWindow)
        panel.setState_(AppKit.NSVisualEffectStateFollowsWindowActiveState)
        panel.setWantsLayer_(True)
        panel.layer().setCornerRadius_(CARD_RADIUS)
        panel.layer().setMasksToBounds_(True)
        panel.layer().setBackgroundColor_(_tint(CARD_FILL).CGColor())
        panel.layer().setBorderWidth_(0.8)
        panel.layer().setBorderColor_(_tint(CARD_BORDER).CGColor())
        parent.addSubview_(panel)
        if title:
            self._label(title, x + 18, y + height - 30, width - 36, 20, 14,
                        weight=AppKit.NSFontWeightSemibold, parent=parent)
        if subtitle:
            self._label(subtitle, x + 18, y + height - 50, width - 36, 16, 11, True, parent=parent)
        return panel

    @objc.python_method
    def _text_with_symbol(self, parent, x, y, width, height, title, symbol=None,
                          size=12, weight=None, tint=None,
                          align=AppKit.NSCenterTextAlignment, glyph=14, gap=7):
        """Lay out one symbol + text group by hand and return (label, icon).

        ``NSButton`` pins the image to the leading edge and centres the title on its
        own, which leaves a wide gap between the two. Measuring the text here keeps the
        pair attached no matter how long the label is.
        """
        label = self._label(title, x, y, width, 16, size, False, parent,
                            weight=weight, align=align)
        if tint is not None:
            label.setTextColor_(_tint(tint))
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
                _tint(tint) if tint is not None else AppKit.NSColor.labelColor())
            parent.addSubview_(icon)
            label.setAlignment_(AppKit.NSLeftTextAlignment)
            start += glyph + gap
        label.setFrame_(AppKit.NSMakeRect(start, text_y, text_width, text_height))
        return label, icon

    @objc.python_method
    def _chip(self, parent, title, action, x, y, width, height=32, symbol=None, style="quiet"):
        fill, border = (
            (CHIP_PRIMARY_FILL, CHIP_PRIMARY_BORDER) if style == "primary"
            else (CHIP_QUIET_FILL, CHIP_QUIET_BORDER)
        )
        radius = 9
        chrome = self._chrome(parent, x, y, width, height, radius, fill, border)
        button = AppKit.NSButton.buttonWithTitle_target_action_("", self, action)
        parts = {"title": title, "symbol": symbol, "style": style,
                 "rect": (x, y, width, height), "text": None, "icon": None}
        self._chip_parts[button] = parts
        # Parts first, button last: the transparent button has to stay on top so the
        # label and glyph never swallow the click.
        self._paint_chip_parts(parts, parent)
        button.setFrame_(AppKit.NSMakeRect(x, y, width, height))
        button.setBordered_(False)
        button.setAccessibilityLabel_(title)
        parent.addSubview_(button)
        self._register_chrome(button, chrome, {
            "normal": (fill, border, radius, 0.8),
            "hover": (CHIP_HOVER_FILL, CHIP_HOVER_BORDER, radius, 0.8),
        })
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
            ACCENT_TEXT if parts["style"] == "primary" else None)

    @objc.python_method
    def _set_chip_title(self, button, title, symbol=None):
        """Relabel a chip in place; the visible text lives beside the button."""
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
        """One card row: title over description on the left, actions on the right."""
        used = sum(chip[2] + 8 for chip in chips)
        text_width = max(180.0, width - 20 - used)
        detail_y = y + (height - 38) / 2
        self._label(title, x, detail_y + 20, text_width, 18, 13,
                    weight=AppKit.NSFontWeightMedium, parent=parent)
        self._label(detail, x, detail_y, text_width, 16, 11, True, parent=parent)
        cursor = x + width - used
        for label, action, chip_width, symbol, style in chips:
            cursor += 8
            self._chip(parent, label, action, cursor, y + (height - 32) / 2, chip_width, 32,
                       symbol, style)
            cursor += chip_width

    @objc.python_method
    def _build_window(self):
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, WINDOW_WIDTH, WINDOW_HEIGHT),
            AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable,
            AppKit.NSBackingStoreBuffered, False)
        self.window.setTitle_(self.app._permissions().identity["name"])
        self.window.setAppearance_(
            AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua)
        )
        self.window.setBackgroundColor_(
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.075, 0.085, 0.105, 1.0)
        )
        self.window.setReleasedWhenClosed_(False)
        self.window.setDelegate_(self)
        self.window.center()

        content = self.window.contentView()
        self._page_titles = ("听写", "系统权限", "输入偏好", "记录与维护")
        self._build_sidebar(content)
        self._page_title = self._label(
            self._page_titles[0], CONTENT_X, WINDOW_HEIGHT - 58, 460, 30, 21,
            weight=AppKit.NSFontWeightSemibold, parent=content)
        self._page_subtitle = self._label(
            PAGE_SUBTITLES[0], CONTENT_X, WINDOW_HEIGHT - 82, 580, 18, 12, True, parent=content)
        self._add_separator(content, HEADER_RULE, x=CONTENT_X, width=CONTENT_WIDTH)

        self._page_views = [
            AppKit.NSView.alloc().initWithFrame_(
                AppKit.NSMakeRect(CONTENT_X, CONTENT_BOTTOM, CONTENT_WIDTH, PAGE_HEIGHT))
            for _ in range(4)
        ]
        for index, page in enumerate(self._page_views):
            page.setHidden_(index != 0)
            content.addSubview_(page)

        self._build_dictation_page(self._page_views[0])
        self._build_permissions_page(self._page_views[1])
        self._build_preferences_page(self._page_views[2])
        self._build_tools_page(self._page_views[3])
        self._select_page(0, refresh=False)

    @objc.python_method
    def _build_sidebar(self, content):
        sidebar = AppKit.NSVisualEffectView.alloc().initWithFrame_(
            AppKit.NSMakeRect(0, 0, SIDEBAR_WIDTH, WINDOW_HEIGHT)
        )
        sidebar.setMaterial_(AppKit.NSVisualEffectMaterialSidebar)
        sidebar.setBlendingMode_(AppKit.NSVisualEffectBlendingModeWithinWindow)
        sidebar.setState_(AppKit.NSVisualEffectStateFollowsWindowActiveState)
        content.addSubview_(sidebar)

        icon = AppKit.NSImageView.alloc().initWithFrame_(
            AppKit.NSMakeRect(20, WINDOW_HEIGHT - 66, 38, 38))
        icon.setImage_(AppKit.NSApplication.sharedApplication().applicationIconImage())
        icon.setImageScaling_(AppKit.NSImageScaleProportionallyUpOrDown)
        sidebar.addSubview_(icon)
        self._label("CmdTalk", 66, WINDOW_HEIGHT - 50, 122, 22, 16,
                    weight=AppKit.NSFontWeightSemibold, parent=sidebar)
        self._label("本地语音输入", 67, WINDOW_HEIGHT - 70, 122, 16, 11, True, parent=sidebar)

        top = WINDOW_HEIGHT - 118
        for index, (title, symbol) in enumerate(zip(self._page_titles, PAGE_SYMBOLS)):
            y = top - (index + 1) * NAV_ROW_HEIGHT - index * NAV_ROW_GAP
            self._build_nav_row(sidebar, index, title, symbol, y)

        self._build_sidebar_hotkey(sidebar)
        self._add_separator(sidebar, 84, x=14, width=SIDEBAR_WIDTH - 28)
        self._build_nav_row(sidebar, None, "退出 CmdTalk", "power", 22, height=34, quiet=True)

        self._chrome(content, SIDEBAR_WIDTH - 1, 0, 1, WINDOW_HEIGHT, 0.5, HAIRLINE, BARE, 0.0)

    @objc.python_method
    def _build_nav_row(self, parent, index, title, symbol, y, height=None, quiet=False):
        """One sidebar row: painted chrome, tinted glyph, semibold label when selected."""
        height = height or NAV_ROW_HEIGHT
        width = SIDEBAR_WIDTH - 24
        chrome = self._chrome(parent, 12, y, width, height, 10, BARE, BARE, 0.0)
        bar = self._chrome(parent, 20, y + (height - 14) / 2, 3, 14, 1.5, ACCENT, BARE, 0.0)
        bar.setHidden_(True)
        glyph = AppKit.NSImageView.alloc().initWithFrame_(
            AppKit.NSMakeRect(36, y + (height - 16) / 2, 16, 16))
        glyph.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            symbol, title))
        glyph.setContentTintColor_(AppKit.NSColor.secondaryLabelColor())
        parent.addSubview_(glyph)
        label = self._label(title, 60, y + (height - 18) / 2, width - 50, 18,
                            12 if quiet else 13, True, parent=parent)
        button = AppKit.NSButton.buttonWithTitle_target_action_(
            "", self, "quitApp:" if index is None else "selectPage:")
        button.setFrame_(AppKit.NSMakeRect(12, y, width, height))
        button.setBordered_(False)
        button.setAccessibilityLabel_(title)
        if index is not None:
            button.setButtonType_(AppKit.NSButtonTypeOnOff)
            button.setTag_(index)
        parent.addSubview_(button)
        self._register_chrome(button, chrome, {
            "normal": (BARE, BARE, 10, 0.0),
            "hover": (ROW_HOVER_FILL, ROW_HOVER_BORDER, 10, 0.8),
            "selected": (ROW_SELECTED_FILL, ROW_SELECTED_BORDER, 10, 0.9),
        })
        row = {"index": index, "button": button, "chrome": chrome,
               "bar": bar, "glyph": glyph, "label": label}
        if index is None:
            self._sidebar_quit = row
        else:
            self._nav_rows.append(row)
            self._page_buttons.append(button)

    @objc.python_method
    def _build_sidebar_hotkey(self, sidebar):
        self._chrome(sidebar, 12, 96, SIDEBAR_WIDTH - 24, 62, 12, TILE_FILL, TILE_BORDER)
        self._label("快捷键", 26, 130, SIDEBAR_WIDTH - 52, 14, 10, True, parent=sidebar)
        self._sidebar_hotkey = self._label(
            "右 Command", 26, 108, SIDEBAR_WIDTH - 52, 18, 13,
            weight=AppKit.NSFontWeightSemibold, parent=sidebar)
        self._sidebar_hotkey.setUsesSingleLineMode_(True)
        self._sidebar_hotkey.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)

    @objc.python_method
    def _add_separator(self, parent, y, x=18, width=580):
        # A painted hairline instead of NSBox: the box separator nearly disappears
        # over the glass cards, so rows lost their visual separation.
        self._chrome(parent, x, y, width, 1, 0.5, HAIRLINE, BARE, 0.0)

    @objc.python_method
    def _add_choice_tile(self, parent, key, title, symbol, x, y, width, height=88):
        """Tile that opens the choice popover; wide tiles give the value its own line."""
        wide = width >= 320
        tile = self._chrome(parent, x, y, width, height, 12, TILE_FILL, TILE_BORDER)
        if wide:
            icon_frame = (x + 16, y + (height - 18) / 2, 18, 18)
            kicker_frame = (x + 44, y + height - 28, width - 104, 14)
            value_frame = (x + 44, y + 11, width - 100, 20)
            arrow_frame = (x + width - 30, y + (height - 15) / 2, 15, 15)
            value_size = 14
        else:
            icon_frame = (x + 14, y + height - 31, 15, 15)
            kicker_frame = (x + 35, y + height - 31, width - 64, 15)
            value_frame = (x + 14, y + 13, width - 28, 20)
            arrow_frame = (x + width - 27, y + height - 30, 13, 13)
            value_size = 13

        icon = AppKit.NSImageView.alloc().initWithFrame_(
            AppKit.NSMakeRect(*icon_frame))
        icon.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            symbol, title))
        icon.setContentTintColor_(_tint(ACCENT))
        parent.addSubview_(icon)
        title_label = self._label(title, *kicker_frame, 10, True, parent=parent)
        value_label = self._label("选择…", *value_frame, value_size, False, parent=parent)
        value_label.setFont_(AppKit.NSFont.systemFontOfSize_weight_(
            value_size, AppKit.NSFontWeightSemibold))
        value_label.setUsesSingleLineMode_(True)
        value_label.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)

        arrow = AppKit.NSImageView.alloc().initWithFrame_(AppKit.NSMakeRect(*arrow_frame))
        arrow.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            "chevron.down.circle.fill", "展开选项"))
        arrow.setContentTintColor_(
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.22, 0.78, 0.82, 0.85))
        parent.addSubview_(arrow)

        button = AppKit.NSButton.buttonWithTitle_target_action_("", self, "openChoice:")
        button.setFrame_(AppKit.NSMakeRect(x, y, width, height))
        button.setBordered_(False)
        button.setIdentifier_(key)
        button.setAccessibilityLabel_(title)
        parent.addSubview_(button)
        self._choice_tiles[key] = {
            "panel": tile,
            "button": button,
            "title": title_label,
            "value": value_label,
        }
        return tile

    @objc.python_method
    def _choice_options(self, key):
        settings = self.app.settings
        if key == "model":
            options = [
                {"title": name, "value": name, "selected": name == settings.current_model}
                for name in self._model_names
            ]
            downloader = self.app._model_download
            if downloader.active:
                action_title = "取消模型下载"
                action_value = "__cancel_recommended_download__"
            elif settings.model_exists(RECOMMENDED_MODEL):
                action_title = "加载 Whisper Turbo"
                action_value = "__load_recommended_model__"
            else:
                action_title = "下载 Whisper Turbo…"
                action_value = "__download_recommended_model__"
            if not options:
                options.append({"title": "尚未下载模型", "value": None, "enabled": False})
            options.append({"title": action_title, "value": action_value, "symbol": "arrow.down.circle"})
            return options
        if key == "microphone":
            return self.app._get_available_microphones()
        if key == "language":
            return self.app._get_language_options()
        if key == "script":
            return self.app._get_chinese_script_options()
        return []

    @objc.python_method
    def _sync_choice_tile(self, key, options, value=None):
        tile = self._choice_tiles[key]
        options = list(options or [])
        if value is None:
            selected = next((item for item in options if item.get("selected")), None)
            value = selected.get("title") if selected is not None else "暂无可用选项"
        tile["value"].setStringValue_(str(value))
        tile["button"].setAccessibilityValue_(str(value))
        tile["button"].setEnabled_(bool(options))

    def openChoice_(self, sender):
        key = str(sender.identifier())
        options = self._choice_options(key)
        if not options:
            return
        if self._choice_popover is not None and self._choice_popover.isShown():
            self._choice_popover.close()

        selected_index = next(
            (index for index, option in enumerate(options) if option.get("selected")),
            None,
        )
        current_option = options[selected_index] if selected_index is not None else None
        action_values = {
            "__cancel_recommended_download__",
            "__load_recommended_model__",
            "__download_recommended_model__",
        }
        selectable = [
            (index, option)
            for index, option in enumerate(options)
            if option.get("enabled", True)
            and option.get("value") is not None
            and option.get("value") not in action_values
        ]
        actions = [
            (index, option)
            for index, option in enumerate(options)
            if option.get("value") in action_values
        ]
        available_count = len(selectable)
        if not selectable:
            unavailable = next((item for item in options if item.get("value") is None), None)
            if unavailable is not None:
                selectable = [(options.index(unavailable), unavailable)]

        columns = 2
        rows = max(1, (len(selectable) + columns - 1) // columns)
        width = 500
        height = 94 + rows * 60 + max(0, rows - 1) * 8 + (52 if actions else 18)
        height = min(430, max(230, height))
        root = AppKit.NSVisualEffectView.alloc().initWithFrame_(
            AppKit.NSMakeRect(0, 0, width, height)
        )
        root.setMaterial_(AppKit.NSVisualEffectMaterialPopover)
        root.setBlendingMode_(AppKit.NSVisualEffectBlendingModeWithinWindow)
        root.setState_(AppKit.NSVisualEffectStateActive)
        root.setAppearance_(AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua))
        root.setWantsLayer_(True)
        root.layer().setCornerRadius_(14)
        root.layer().setMasksToBounds_(True)
        root.layer().setBackgroundColor_(
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(0.16, 0.19, 0.24, 0.9).CGColor()
        )
        root.layer().setBorderWidth_(0.8)
        root.layer().setBorderColor_(
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(
                0.42, 0.62, 0.67, 0.38
            ).CGColor()
        )

        labels = {
            "model": ("语音模型", "LOCAL ENGINE", "cpu"),
            "microphone": ("麦克风", "INPUT SOURCE", "mic.fill"),
            "language": ("识别语言", "TRANSCRIPTION", "globe"),
            "script": ("中文输出", "TEXT FORMAT", "character.textbox"),
        }
        title, category, symbol = labels.get(key, ("选择", "CMDTALK", "slider.horizontal.3"))
        accent = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(
            0.20, 0.78, 0.82, 1.0
        )
        secondary_accent = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(
            0.25, 0.79, 0.82, 0.72
        )

        # The left rail is a live summary of the value currently driving the pipeline.
        active_panel = AppKit.NSView.alloc().initWithFrame_(
            AppKit.NSMakeRect(14, 14, 146, height - 28)
        )
        active_panel.setWantsLayer_(True)
        active_panel.layer().setCornerRadius_(12)
        active_panel.layer().setBackgroundColor_(
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(
                0.045, 0.31, 0.34, 0.42
            ).CGColor()
        )
        active_panel.layer().setBorderWidth_(0.9)
        active_panel.layer().setBorderColor_(
            AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(
                0.18, 0.75, 0.79, 0.48
            ).CGColor()
        )
        root.addSubview_(active_panel)

        active_icon = AppKit.NSImageView.alloc().initWithFrame_(
            AppKit.NSMakeRect(18, height - 66, 24, 24)
        )
        active_icon.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            symbol, title
        ))
        active_icon.setContentTintColor_(accent)
        active_panel.addSubview_(active_icon)
        active_kicker = self._label(
            "CURRENT", 18, height - 94, 108, 14, 9, True, active_panel
        )
        active_kicker.setTextColor_(secondary_accent)
        active_kicker.setFont_(AppKit.NSFont.systemFontOfSize_weight_(
            9, AppKit.NSFontWeightSemibold
        ))
        active_name = self._label(
            current_option.get("title", "未选择") if current_option else "未选择",
            18, height - 150, 112, 46, 14, False, active_panel
        )
        active_name.setFont_(AppKit.NSFont.systemFontOfSize_weight_(
            14, AppKit.NSFontWeightSemibold
        ))
        active_name.setUsesSingleLineMode_(False)
        active_name.setLineBreakMode_(AppKit.NSLineBreakByWordWrapping)
        active_state = self._label(
            "当前正在使用", 18, 20, 112, 18, 10, True, active_panel
        )
        active_state.setTextColor_(AppKit.NSColor.secondaryLabelColor())
        waveform = AppKit.NSImageView.alloc().initWithFrame_(
            AppKit.NSMakeRect(18, 46, 112, 20)
        )
        waveform.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            "waveform.path", "CmdTalk 音频信号"
        ))
        waveform.setContentTintColor_(secondary_accent)
        active_panel.addSubview_(waveform)

        heading = self._label(title, 180, height - 32, 300, 20, 15, False, root)
        heading.setFont_(AppKit.NSFont.systemFontOfSize_weight_(
            15, AppKit.NSFontWeightSemibold
        ))
        count_label = self._label(
            f"{available_count} 个选项 · 点击切换" if available_count else "暂无本地模型 · 下载后可离线使用",
            180, height - 54, 300, 16, 10, True, root
        )
        count_label.setTextColor_(secondary_accent)

        separator = AppKit.NSBox.alloc().initWithFrame_(
            AppKit.NSMakeRect(168, 14, 1, height - 28)
        )
        separator.setBoxType_(AppKit.NSBoxSeparator)
        root.addSubview_(separator)

        self._active_choice_key = key
        self._active_choice_options = options
        item_width = 150
        item_height = 60
        for position, (index, option) in enumerate(selectable):
            row = position // columns
            column = position % columns
            x = 180 + column * (item_width + 10)
            y = height - 80 - (row + 1) * item_height - row * 8
            selected = bool(option.get("selected"))
            tile = AppKit.NSView.alloc().initWithFrame_(
                AppKit.NSMakeRect(x, y, item_width, item_height)
            )
            tile.setWantsLayer_(True)
            tile.layer().setCornerRadius_(10)
            if selected:
                tile.layer().setBackgroundColor_(
                    AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(
                        0.035, 0.35, 0.38, 0.68
                    ).CGColor()
                )
                tile.layer().setBorderWidth_(1.1)
                tile.layer().setBorderColor_(accent.CGColor())
            else:
                tile.layer().setBackgroundColor_(
                    AppKit.NSColor.colorWithCalibratedWhite_alpha_(0.17, 0.76).CGColor()
                )
                tile.layer().setBorderWidth_(0.8)
                tile.layer().setBorderColor_(
                    AppKit.NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.10).CGColor()
                )
            root.addSubview_(tile)

            position_label = self._label(
                f"{position + 1:02d}", 12, 40, 28, 12, 9, True, tile
            )
            position_label.setFont_(AppKit.NSFont.systemFontOfSize_weight_(
                9, AppKit.NSFontWeightMedium
            ))
            position_label.setTextColor_(secondary_accent if selected else AppKit.NSColor.tertiaryLabelColor())
            item_title = self._label(
                str(option.get("title", "")), 12, 10, item_width - 38, 28, 12, False, tile
            )
            item_title.setFont_(AppKit.NSFont.systemFontOfSize_weight_(
                12, AppKit.NSFontWeightSemibold if selected else AppKit.NSFontWeightMedium
            ))
            item_title.setUsesSingleLineMode_(False)
            item_title.setLineBreakMode_(AppKit.NSLineBreakByWordWrapping)
            check = AppKit.NSImageView.alloc().initWithFrame_(
                AppKit.NSMakeRect(item_width - 26, item_height - 22, 14, 14)
            )
            if selected:
                check.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
                    "checkmark.circle.fill", "当前选择"
                ))
                check.setContentTintColor_(accent)
            tile.addSubview_(check)

            button = AppKit.NSButton.buttonWithTitle_target_action_(
                "", self, "chooseChoiceOption:"
            )
            button.setFrame_(AppKit.NSMakeRect(0, 0, item_width, item_height))
            button.setTag_(index)
            button.setBordered_(False)
            button.setAccessibilityLabel_(str(option.get("title", "选项")))
            button.setAccessibilityValue_("已选中" if selected else "可选")
            button.setEnabled_(option.get("enabled", True))
            tile.addSubview_(button)

        for action_index, option in actions:
            action_button = AppKit.NSButton.buttonWithTitle_target_action_(
                "", self, "chooseChoiceOption:"
            )
            action_button.setFrame_(AppKit.NSMakeRect(180, 16, 310, 38))
            action_button.setTag_(action_index)
            action_button.setBordered_(False)
            action_button.setAccessibilityLabel_(str(option.get("title", "动作")))
            root.addSubview_(action_button)
            self._text_with_symbol(
                root, 180, 16, 310, 38, str(option.get("title", "动作")),
                option.get("symbol", "arrow.up.right.circle"), 12,
                AppKit.NSFontWeightSemibold, ACCENT, AppKit.NSLeftTextAlignment)

        controller = AppKit.NSViewController.alloc().init()
        controller.setView_(root)
        popover = AppKit.NSPopover.alloc().init()
        popover.setAppearance_(AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua))
        popover.setBehavior_(AppKit.NSPopoverBehaviorTransient)
        popover.setAnimates_(True)
        popover.setContentViewController_(controller)
        popover.setContentSize_(AppKit.NSMakeSize(width, height))
        self._choice_popover = popover
        popover.showRelativeToRect_ofView_preferredEdge_(
            sender.bounds(), sender, AppKit.NSRectEdgeMaxY
        )

    def chooseChoiceOption_(self, sender):
        index = int(sender.tag())
        if index < 0 or index >= len(self._active_choice_options):
            return
        option = self._active_choice_options[index]
        if not option.get("enabled", True):
            return
        key = self._active_choice_key
        value = option.get("value")
        if key == "model":
            if value == "__cancel_recommended_download__":
                self.app._model_download.cancel()
            elif value == "__load_recommended_model__":
                self.app.load_model_async(RECOMMENDED_MODEL)
            elif value == "__download_recommended_model__":
                self.app.download_recommended_model()
            elif value is not None and str(value) in self._model_names:
                self.app.load_model_async(str(value))
        elif key == "microphone":
            self.app.select_microphone(None if value == "__default__" else str(value))
        elif key == "language" and value is not None:
            self.app.select_language(str(value))
        elif key == "script" and value is not None:
            self.app.select_chinese_script(str(value))
        if self._choice_popover is not None:
            self._choice_popover.close()
        self.refresh()

    @objc.python_method
    def _add_switch(self, page, title, action, x, y, width):
        self._label(title, x, y + 8, width - 46, 18, 12, parent=page)
        toggle = AppKit.NSSwitch.alloc().initWithFrame_(
            AppKit.NSMakeRect(x + width - 40, y + 5, 38, 22))
        toggle.setControlSize_(AppKit.NSSmallControlSize)
        toggle.setTarget_(self)
        toggle.setAction_(action)
        page.addSubview_(toggle)
        return toggle

    @objc.python_method
    def _build_dictation_page(self, page):
        stack = _CardStack(CONTENT_WIDTH)

        rect = stack.card(66)
        x, y, width, height = rect
        self._card(page, rect)
        self._status_dot = self._chrome(page, x + 18, y + 39, 10, 10, 5, ACCENT, BARE, 0.0)
        self._status = self._label(
            "正在检查…", x + 38, y + 34, width - 56, 20, 13,
            weight=AppKit.NSFontWeightMedium, parent=page)
        self._instruction = self._label("", x + 38, y + 12, width - 56, 18, 11, True, parent=page)

        rect = stack.card(172)
        x, y, width, height = rect
        self._card(page, rect)
        self._model_tile = self._add_choice_tile(
            page, "model", "当前模型", "waveform", x + 18, y + 92, width - 36, 62)
        self._model_detail = self._label(
            "首次下载后可离线使用", x + 18, y + 62, width - 36, 18, 11, True, parent=page)
        self._chip(page, "打开模型文件夹", "openModelsFolder:", x + 18, y + 18, 158, 32, "folder")
        self._reload = self._chip(
            page, "重新加载模型", "reloadModel:", x + 184, y + 18, 146, 32, "arrow.clockwise",
            style="primary")

        rect = stack.card(118)
        x, y, width, height = rect
        self._card(page, rect, "听写控制")
        self._copy_result_button = self._chip(
            page, "复制最近结果", "copyLastResult:", x + 18, y + 42, 186, 32, "doc.on.clipboard")
        self._pause_button = self._chip(
            page, "暂停监听", "togglePause:", x + 212, y + 42, 148, 32, "pause.fill",
            style="primary")
        self._label("没有可编辑输入光标时，识别结果会复制到剪贴板。",
                    x + 18, y + 14, width - 36, 18, 11, True, parent=page)

        rect = stack.card(86)
        x, y, width, height = rect
        self._card(page, rect)
        self._label("最近识别结果", x + 18, y + 56, width - 36, 16, 11, True, parent=page)
        self._recent_transcript = self._multiline(
            "还没有识别记录。", x + 18, y + 14, width - 36, 36, 13, 2, parent=page)

    @objc.python_method
    def _status_pill(self, page, key, x, y, width, height, title):
        """Right-hand control of a permission row: status dot, state text, action."""
        radius = height / 2
        chrome = self._chrome(page, x, y, width, height, radius, CHIP_QUIET_FILL, CHIP_QUIET_BORDER)
        dot = self._chrome(page, x + 14, y + (height - 8) / 2, 8, 8, 4,
                           STATUS_TINTS["needed"], BARE, 0.0)
        label = self._label("检查中", x + 28, y + (height - 18) / 2, width - 40, 18, 12,
                            weight=AppKit.NSFontWeightMedium, parent=page)
        button = AppKit.NSButton.buttonWithTitle_target_action_("", self, "openPermission:")
        button.setFrame_(AppKit.NSMakeRect(x, y, width, height))
        button.setBordered_(False)
        button.setIdentifier_(key)
        button.setAccessibilityLabel_(title)
        page.addSubview_(button)
        self._register_chrome(button, chrome, {
            "normal": (CHIP_QUIET_FILL, CHIP_QUIET_BORDER, radius, 0.8),
            "hover": (CHIP_HOVER_FILL, CHIP_HOVER_BORDER, radius, 0.8),
        })
        self._permission_status_labels[key] = label
        self._permission_dots[key] = dot
        self._permission_buttons[key] = button
        return button

    @objc.python_method
    def _build_permissions_page(self, page):
        stack = _CardStack(CONTENT_WIDTH)
        rect = stack.card(350)
        x, y, width, height = rect
        identity = self.app._permissions().identity
        self._card(page, rect, "授权状态", f"当前应用：{identity['name']}")
        rows = (
            ("microphone", "麦克风 · 必需", "录音与本地识别都靠它"),
            ("accessibility", "辅助功能 · 必需", "全局快捷键与自动输入"),
            ("input_monitoring", "输入监控 · 可选", "快捷键监听的备用授权"),
            ("screen_capture", "屏幕与系统音频 · 可选", "只用于系统音频参考消除"),
        )
        row_height, row_gap = 62, 8
        cursor = y + height - 60
        for index, (key, title, detail) in enumerate(rows):
            row_y = cursor - (index + 1) * row_height - index * row_gap
            self._label(title, x + 18, row_y + 40, 300, 18, 13,
                        weight=AppKit.NSFontWeightMedium, parent=page)
            self._label(detail, x + 18, row_y + 18, 320, 16, 11, True, parent=page)
            self._status_pill(page, key, x + width - 18 - 120, row_y + 22, 120, 34, title)
            if index:
                self._add_separator(page, row_y + row_height + 4, x=x + 18, width=width - 36)

        rect = stack.card(120)
        x, y, width, height = rect
        self._card(page, rect)
        self._permission_hint = self._multiline(
            "麦克风用于录音；辅助功能用于快捷键和自动输入。DEV 与正式版分别授权。",
            x + 18, y + 62, width - 36, 38, 12, 2, parent=page)
        self._chip(page, "定位当前 App", "revealApp:", x + 18, y + 16, 152, 32, "mappin")
        self._chip(page, "重新检查", "refreshPermissions:", x + 178, y + 16, 128, 32,
                   "arrow.clockwise", style="primary")

    @objc.python_method
    def _build_preferences_page(self, page):
        stack = _CardStack(CONTENT_WIDTH)
        rect = stack.card(156)
        x, y, width, height = rect
        self._card(page, rect, "音频与识别")
        tile_width = (width - 36 - 24) / 3
        for index, (key, title, symbol) in enumerate((
            ("microphone", "麦克风", "mic.fill"),
            ("language", "识别语言", "globe"),
            ("script", "中文输出", "character.textbox"),
        )):
            self._add_choice_tile(
                page, key, title, symbol, x + 18 + index * (tile_width + 12), y + 20,
                tile_width, 92)

        rect = stack.card(124)
        x, y, width, height = rect
        self._card(page, rect, "录音快捷键")
        self._hotkey_capture_field = HotkeyCaptureField.alloc().initWithFrame_delegate_(
            AppKit.NSMakeRect(x + 18, y + 50, 178, 32), self)
        self._hotkey_capture_field.setStringValue_("右 Command")
        page.addSubview_(self._hotkey_capture_field)
        self._record_hotkey_button = self._chip(
            page, "更改…", "recordHotkey:", x + 206, y + 50, 92, 32, "record.circle",
            style="primary")
        self._reset_hotkey_button = self._chip(
            page, "恢复默认", "resetHotkey:", x + 306, y + 50, 110, 32)
        self._label("支持单键与组合键；与系统快捷键冲突时可另录一组。",
                    x + 18, y + 16, width - 36, 18, 11, True, parent=page)

        rect = stack.card(170)
        x, y, width, height = rect
        self._card(page, rect, "窗口与行为")
        column = (width - 36 - 20) / 2
        self._login_switch = self._add_switch(
            page, "登录时启动", "toggleLoginAtStartup:", x + 18, y + 84, column)
        self._dock_switch = self._add_switch(
            page, "在 Dock 显示", "toggleShowInDock:", x + 38 + column, y + 84, column)
        self._overlay_switch = self._add_switch(
            page, "显示录音浮窗", "toggleOverlay:", x + 18, y + 28, column)
        self._ref_cancel_switch = self._add_switch(
            page, "系统音频参考消除", "toggleRefCancel:", x + 38 + column, y + 28, column)

    @objc.python_method
    def _build_tools_page(self, page):
        stack = _CardStack(CONTENT_WIDTH)
        rect = stack.card(210)
        x, y, width, height = rect
        self._card(page, rect, "听写记录")
        self._row(page, x + 18, y + 104, width - 36, 62, "统计面板",
                  "使用次数、时长与识别速度",
                  (("打开统计", "showStats:", 124, "chart.bar", "quiet"),))
        self._add_separator(page, y + 91, x=x + 18, width=width - 36)
        self._row(page, x + 18, y + 16, width - 36, 62, "最近语音记录",
                  "本机录音与识别文本",
                  (("打开记录", "showAudioArchive:", 124, "waveform", "quiet"),))

        rect = stack.card(260)
        x, y, width, height = rect
        self._card(page, rect, "应用维护")
        self._row(page, x + 18, y + 160, width - 36, 62, "检查更新", "获取最新正式版",
                  (("检查更新…", "checkForUpdates:", 124, "arrow.down.circle", "quiet"),))
        self._add_separator(page, y + 154, x=x + 18, width=width - 36)
        self._row(page, x + 18, y + 88, width - 36, 62, "诊断报告", "运行日志与本机环境",
                  (("导出…", "exportDiagnostic:", 124, "doc.text.magnifyingglass", "quiet"),))
        self._add_separator(page, y + 82, x=x + 18, width=width - 36)
        self._row(page, x + 18, y + 16, width - 36, 62, "术语表", "专有名词与拼写偏好",
                  (("编辑术语表…", "editGlossary:", 124, "square.and.pencil", "quiet"),
                   ("应用术语表", "reloadGlossary:", 124, "arrow.clockwise", "primary")))

    @objc.python_method
    def _set_checkbox(self, checkbox, enabled):
        checkbox.setState_(
            AppKit.NSControlStateValueOn if enabled else AppKit.NSControlStateValueOff
        )

    @objc.python_method
    def refresh(self):
        if self.window is None:
            return
        settings = self.app.settings
        self._sidebar_hotkey.setStringValue_(format_hotkey(settings.hotkey))
        self._instruction.setStringValue_(f"按住 {format_hotkey(settings.hotkey)} 说话，松开后自动输入。")
        permissions = self.app.get_permission_details()
        self._last_permission_snapshot = {
            key: state.status for key, state in permissions.items()
        }
        self.update_permission_status(permissions)
        names = sorted(settings.list_available_models())
        self._model_names = names
        busy = getattr(self.app, "_pipeline_transitioning", False)
        active = self.app._state in {"recording", "processing"}
        downloader = self.app._model_download
        self._sync_choice_tile(
            "model", self._choice_options("model"),
            settings.current_model if names else "尚未下载模型"
        )
        self._choice_tiles["model"]["button"].setEnabled_(not busy and not active)
        self._reload.setEnabled_(bool(names) and not busy and not active and not downloader.active)
        self._copy_result_button.setEnabled_(bool(getattr(self.app, "_last_transcript", "")))
        paused = bool(self.app._paused)
        self._set_chip_title(
            self._pause_button,
            "恢复监听" if paused else "暂停监听",
            "play.fill" if paused else "pause.fill",
        )

        for key in ("microphone", "language", "script"):
            options = self._choice_options(key)
            self._sync_choice_tile(key, options)
            self._choice_tiles[key]["button"].setEnabled_(
                not busy and not active and bool(options)
            )
        if not self._hotkey_recording:
            self._hotkey_capture_field.setStringValue_(format_hotkey(settings.hotkey))
        self._set_chip_title(
            self._record_hotkey_button, "取消" if self._hotkey_recording else "更改…")
        self._record_hotkey_button.setEnabled_(not busy and not active or self._hotkey_recording)
        self._reset_hotkey_button.setEnabled_(not busy and not active and settings.hotkey != "cmd_r")
        self._hotkey_capture_field.setEnabled_(not busy and not active or self._hotkey_recording)

        login_item = getattr(self.app.status_bar, "login_at_startup_item", None)
        login_enabled = bool(
            login_item is not None
            and login_item.state() == AppKit.NSControlStateValueOn
        )
        self._set_checkbox(self._login_switch, login_enabled)
        self._set_checkbox(self._dock_switch, bool(settings.show_in_dock))
        self._set_checkbox(self._overlay_switch, bool(settings.show_overlay))
        self._set_checkbox(self._ref_cancel_switch, bool(settings.ref_cancel))
        self._login_switch.setEnabled_(not busy and not active)
        self._dock_switch.setEnabled_(not busy and not active)
        self._overlay_switch.setEnabled_(not busy and not active)
        self._ref_cancel_switch.setEnabled_(not busy and not active)

        pipeline = self.app.pipeline
        model_ready = bool(pipeline and pipeline.is_initialized and not self.app._model_setup_required)
        microphone_capture = self.app.get_microphone_capture_readiness()
        permission_issue = self.app.get_required_permission_issue(permissions)
        if downloader.message:
            self._model_detail.setStringValue_(downloader.message)
        elif model_ready:
            self._model_detail.setStringValue_("MLX 本地识别 · 模型常驻就绪")
        else:
            self._model_detail.setStringValue_("请先将 MLX 模型放入模型文件夹")
        if busy:
            state = "正在加载模型…"
        elif not model_ready:
            state = "打开语音模型卡片，选择本地模型或下载推荐模型"
        elif permission_issue:
            state = permission_issue
        elif microphone_capture["status"] == "preparing":
            state = "正在准备麦克风输入…"
        elif microphone_capture["status"] == "unavailable":
            state = "麦克风权限已允许，但音频输入设备未就绪"
        elif not self.app._keyboard_listener_is_healthy():
            state = "辅助功能已允许，但快捷键监听器未就绪"
        else:
            state = {"recording": "正在听你说话…", "processing": "正在识别…", "paused": "已暂停 · 在听写页恢复", "error": "上次录音未完成，请重试"}.get(self.app._state, "已就绪 · 随时按住快捷键开始")
        self._status.setStringValue_(state)

        attention = bool(
            busy
            or not model_ready
            or permission_issue
            or microphone_capture["status"] in {"preparing", "unavailable"}
            or not self.app._keyboard_listener_is_healthy()
            or self.app._state in {"paused", "error"}
        )
        self._paint_chrome_layer(
            self._status_dot, WARN if attention else ACCENT, BARE, 5, 0.0)

        preview = (getattr(self.app, "_last_transcript", "") or "").strip()
        self._recent_transcript.setStringValue_(preview or "还没有识别记录。")
        self._recent_transcript.setTextColor_(
            AppKit.NSColor.labelColor() if preview else AppKit.NSColor.tertiaryLabelColor())

    @objc.python_method
    def update_permission_status(self, statuses):
        details = statuses or self.app.get_permission_details()
        for key, label in self._permission_status_labels.items():
            state = details[key]
            label.setStringValue_(state.label)
            button = self._permission_buttons[key]
            actionable = state.status not in {"granted", "waiting", "restricted"}
            button.setAccessibilityValue_(state.action_for(key))
            button.setEnabled_(actionable)
            tint = _status_tint(state.status)
            self._permission_dots[key].layer().setBackgroundColor_(_tint(tint).CGColor())
            # Granted rows read as a calm status capsule; rows that still need work
            # keep the tint so the action is obvious.
            self._set_chrome_normal(
                button,
                (tint[0], tint[1], tint[2], 0.14 if actionable else 0.09),
                (tint[0], tint[1], tint[2], 0.38 if actionable else 0.20),
                17.0, 0.8)
            self._repaint_chrome(button)
        if getattr(self.app, "_sysref_start_failed", False):
            hint = "系统参考采集未启动；授权后请重新检查，必要时重启当前 App。"
        elif self.app.settings.ref_cancel and not details["screen_capture"].granted:
            hint = "系统参考消除待授权；普通听写可用。授权后返回此页检查。"
        else:
            hint = "DEV 与正式版分别授权；只需为当前应用操作。"
        result = self._permission_request_result
        if result is not None:
            current_state = details.get(result.permission)
            if (current_state is None
                    or (result.outcome in {"already_granted", "granted"}
                        and not current_state.granted)):
                self._permission_request_result = None
                self._permission_request_result_expires_at = None
            else:
                was_pending = result.pending
                result = result.with_latest_state(current_state)
                now = time.monotonic()
                if was_pending and not result.pending:
                    self._permission_request_result_expires_at = now + 8.0
                expires_at = self._permission_request_result_expires_at
                if not result.pending and expires_at is not None and now >= expires_at:
                    self._permission_request_result = None
                    self._permission_request_result_expires_at = None
                else:
                    self._permission_request_result = result
                    hint = result.message
        self._permission_hint.setStringValue_(hint)

    @objc.python_method
    def show_permission_request_result(self, result):
        self._permission_request_result = result
        self._permission_request_result_expires_at = (
            None if result.pending else time.monotonic() + 8.0
        )
        if self.window is not None and self.window.isVisible():
            self.refresh()

    def _select_page(self, selected, refresh=True):
        selected = max(0, min(int(selected), len(self._page_views) - 1))
        self._selected_page = selected
        for index, page in enumerate(self._page_views):
            page.setHidden_(index != selected)
        for row in self._nav_rows:
            index = row["index"]
            is_selected = index == selected
            row["button"].setState_(
                AppKit.NSControlStateValueOn if is_selected else AppKit.NSControlStateValueOff
            )
            row["bar"].setHidden_(not is_selected)
            row["glyph"].setContentTintColor_(
                _tint(ACCENT) if is_selected else AppKit.NSColor.secondaryLabelColor())
            row["label"].setFont_(AppKit.NSFont.systemFontOfSize_weight_(
                13, AppKit.NSFontWeightSemibold if is_selected else AppKit.NSFontWeightRegular))
            row["label"].setTextColor_(
                AppKit.NSColor.labelColor() if is_selected else AppKit.NSColor.secondaryLabelColor())
            # The row background is repainted from the mode, never baked once at build
            # time: that is why only the first row used to show a selection frame.
            self._set_chrome_mode(row["button"], "selected" if is_selected else "normal")
        self._page_title.setStringValue_(self._page_titles[selected])
        self._page_subtitle.setStringValue_(PAGE_SUBTITLES[selected])
        if refresh:
            self.refresh()

    def selectPage_(self, sender):
        self._select_page(sender.tag())

    def recordHotkey_(self, sender):
        if self._hotkey_recording:
            self.cancelHotkeyRecording_(sender)
            return
        if self.app._state in {"recording", "processing"} or getattr(self.app, "_pipeline_transitioning", False):
            return
        self._hotkey_recording = True
        self.app.begin_hotkey_capture()
        self._hotkey_capture_field.begin_recording()
        self._set_chip_title(self._record_hotkey_button, "取消")
        self._reset_hotkey_button.setEnabled_(False)
        self.window.makeFirstResponder_(self._hotkey_capture_field)

    def hotkeyCaptureDidRecord_(self, value):
        try:
            self.app.select_hotkey(str(value))
        finally:
            self._finish_hotkey_recording()

    def cancelHotkeyRecording_(self, sender):
        self._finish_hotkey_recording()

    def _finish_hotkey_recording(self):
        if self._hotkey_capture_field is not None:
            self._hotkey_capture_field.end_recording()
        self._hotkey_recording = False
        self.app.end_hotkey_capture()
        self.refresh()

    def resetHotkey_(self, sender):
        self.cancelHotkeyRecording_(sender)
        self.app.select_hotkey("cmd_r")
        self.refresh()

    def openPermission_(self, sender):
        self.app.request_permission(str(sender.identifier()))

    def refreshPermissions_(self, sender):
        self.app._sysref_start_failed = False
        self.app.refresh_accessibility_permission_status()

    def pollPermissions_(self, sender):
        if self.window is None or not self.window.isVisible():
            return
        statuses = self.app.get_permission_status()
        if statuses != getattr(self, "_last_permission_snapshot", None):
            self.app.refresh_accessibility_permission_status()
        self.refresh()

    def revealApp_(self, sender):
        path = self.app._permissions().identity["path"]
        AppKit.NSWorkspace.sharedWorkspace().selectFile_inFileViewerRootedAtPath_(path, "")

    def toggleLoginAtStartup_(self, sender):
        self.app.toggle_login_at_startup()
        self.refresh()

    def toggleShowInDock_(self, sender):
        self.app.toggle_show_in_dock()
        self.refresh()

    def toggleOverlay_(self, sender):
        self.app.toggle_overlay()
        self.refresh()

    def toggleRefCancel_(self, sender):
        self.app.toggle_ref_cancel()
        self.refresh()

    def editGlossary_(self, sender):
        self.app.edit_glossary()

    def reloadGlossary_(self, sender):
        self.app.reload_glossary()

    def reloadModel_(self, sender):
        name = self.app.settings.current_model
        if name not in self._model_names and self._model_names:
            name = self._model_names[0]
        self.app.load_model_async(name, force=True)

    def openModelsFolder_(self, sender):
        self.app.open_models_folder()

    def copyLastResult_(self, sender):
        self.app.copy_last_result()

    def togglePause_(self, sender):
        self.app.toggle_pause()
        self.refresh()

    def showStats_(self, sender):
        self.app.show_stats()

    def checkForUpdates_(self, sender):
        self.app.check_for_updates()

    def exportDiagnostic_(self, sender):
        self.app.export_diagnostic_report()

    def showAudioArchive_(self, sender):
        menu = self.app.status_bar.audio_archive_submenu
        event = AppKit.NSApplication.sharedApplication().currentEvent()
        if event is not None:
            AppKit.NSMenu.popUpContextMenu_withEvent_forView_(menu, event, self.window.contentView())
        else:
            frame = sender.frame()
            point = AppKit.NSMakePoint(frame.origin.x, frame.origin.y + frame.size.height)
            menu.popUpMenuPositioningItem_atLocation_inView_(None, point, self.window.contentView())

    def quitApp_(self, sender):
        self.app.shutdown()

    def inputMonitoring_(self, sender):
        self.app.check_input_monitoring_permission()

    def showPreferences_(self, sender):
        if self.window is None:
            self.show()
        self._select_page(2)

    def close_(self, sender):
        if self.window is None:
            return
        # ``performClose_`` can be ignored for a non-document utility window
        # when the app is a menu-bar accessory. Explicitly order it out so the
        # window never traps the user in onboarding, while the app keeps
        # running in the menu bar/Dock.
        self.window.orderOut_(None)
        self.windowWillClose_(None)

    def cancelOperation_(self, sender):
        self.close_(sender)

    def windowWillClose_(self, notification):
        if self._hotkey_recording:
            self._finish_hotkey_recording()
        if self._permission_timer is not None:
            self._permission_timer.invalidate()
            self._permission_timer = None
        self.app.settings.onboarding_completed = True
        self.app.settings.save()
