"""界面视觉语言：配色、材质、字距和窗口外观的唯一定义处。

主窗口、统计面板和录音浮窗都从这里取令牌，不要在各自的文件里再写一份颜色。
手感（动画、可打断、系统辅助设置降级）在 `ui.motion`，控件行为在 `ui.chrome`。

配色沿用 2026-12-30 定下的深色玻璃方向：窗口固定 Dark Aqua，文字走语义色，
侧栏/卡片/浮层用原生玻璃材质，强调色只有一个青色系。
"""
from __future__ import annotations

import AppKit

# 窗口外观：全app 固定深色，避免系统浅色外观下同一个 App 出现两种窗口。
APPEARANCE_DARK = "NSAquaDark"
WINDOW_FILL = (0.075, 0.085, 0.105, 1.0)

# 玻璃面：卡片、瓷砖、分隔线。alpha 都很低，靠材质透出背景。
CARD_RADIUS = 14.0
CARD_FILL = (1.0, 1.0, 1.0, 0.05)
CARD_BORDER = (1.0, 1.0, 1.0, 0.11)
HAIRLINE = (1.0, 1.0, 1.0, 0.08)
TILE_RADIUS = 12.0
TILE_FILL = (1.0, 1.0, 1.0, 0.07)
TILE_BORDER = (1.0, 1.0, 1.0, 0.14)
ROW_RADIUS = 10.0

# 强调色与状态色。语义状态点只在需要区分成功/待授权/失败时用颜色。
ACCENT = (0.22, 0.80, 0.84)
ACCENT_TEXT = (0.45, 0.90, 0.92)
ACCENT_DEEP = (0.10, 0.42, 0.46)
WARN = (0.98, 0.76, 0.30)
DANGER = (0.96, 0.48, 0.42)
SUCCESS = (0.32, 0.85, 0.48)
MUTED = (0.62, 0.66, 0.72)
BARE = (0.0, 0.0, 0.0, 0.0)

STATUS_TINTS = {
    "granted": SUCCESS,
    "needed": WARN,
    "waiting": WARN,
    "denied": DANGER,
    "restricted": DANGER,
    "unknown": MUTED,
}

# 交互态：按下比悬停更实，选中用强调色。反馈发生在按下那一刻，所以必须有
# pressed 态，优先级 pressed > selected > hover > normal。
ROW_HOVER_FILL = (1.0, 1.0, 1.0, 0.07)
ROW_HOVER_BORDER = (1.0, 1.0, 1.0, 0.10)
ROW_SELECTED_FILL = (0.10, 0.42, 0.46, 0.34)
ROW_SELECTED_BORDER = (0.22, 0.80, 0.84, 0.50)
ROW_PRESSED_FILL = (1.0, 1.0, 1.0, 0.13)
ROW_PRESSED_BORDER = (1.0, 1.0, 1.0, 0.18)
CHIP_RADIUS = 9.0
CHIP_PRIMARY_FILL = (0.10, 0.42, 0.46, 0.36)
CHIP_PRIMARY_BORDER = (0.22, 0.80, 0.84, 0.55)
CHIP_QUIET_FILL = (1.0, 1.0, 1.0, 0.07)
CHIP_QUIET_BORDER = (1.0, 1.0, 1.0, 0.14)
CHIP_HOVER_FILL = (1.0, 1.0, 1.0, 0.15)
CHIP_HOVER_BORDER = (1.0, 1.0, 1.0, 0.22)
CHIP_PRESSED_FILL = (1.0, 1.0, 1.0, 0.22)
CHIP_PRESSED_BORDER = (1.0, 1.0, 1.0, 0.28)

# 浮层里的选项卡：浮层本身是玻璃面，里面不能再叠浅色半透明，所以用实色底板。
POPOVER_FILL = (0.16, 0.19, 0.24, 0.96)
POPOVER_BORDER = (0.42, 0.62, 0.67, 0.38)
OPTION_FILL = (0.10, 0.12, 0.15, 0.9)
OPTION_BORDER = (1.0, 1.0, 1.0, 0.12)
OPTION_SELECTED_FILL = (0.035, 0.35, 0.38, 0.9)
OPTION_SELECTED_BORDER = (0.20, 0.78, 0.82, 0.95)
# 同一强调色的较淡版本，用于计数、轨道图标这类次级信息。
ACCENT_DIM = (0.25, 0.79, 0.82, 0.72)

# 字距按字号走：大字收紧、小字略松、正文接近 0。一个固定值总有一处是错的。
TRACKING_DISPLAY = -0.4   # 21pt 页面标题
TRACKING_TITLE = -0.2     # 16pt 侧栏标题
TRACKING_KICKER = 0.4     # 9-10pt 小型标签

# 录音浮窗（瓷白→深色玻璃 2026-12-31 改）：固定色，不随系统外观变化。
PILL_FILL = (0.11, 0.12, 0.15, 1.0)
PILL_BORDER = (1.0, 1.0, 1.0, 0.16)
PILL_INK = (0.93, 0.94, 0.96, 1.0)
PILL_INK_SECONDARY = (0.66, 0.69, 0.74, 1.0)
PILL_CONFIRM_FILL = (0.22, 0.80, 0.84, 1.0)
PILL_CONFIRM_INK = (0.05, 0.09, 0.10, 1.0)
PILL_DOT = (0.95, 0.36, 0.34, 1.0)


def tint(rgb):
    """(r, g, b) 和 (r, g, b, a) 两种写法都收，一个强调色就能到处用。"""
    alpha = rgb[3] if len(rgb) > 3 else 1.0
    return AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(rgb[0], rgb[1], rgb[2], alpha)


def cg(rgb):
    return tint(rgb).CGColor()


def status_tint(status):
    return STATUS_TINTS.get(status, STATUS_TINTS["unknown"])


def lighten(rgb, amount=0.07, blue_bias=0.0):
    """在同一个色相上抬亮度，用于 hover/pressed 派生色。"""
    alpha = rgb[3] if len(rgb) > 3 else 1.0
    return (min(1.0, rgb[0] + amount), min(1.0, rgb[1] + amount),
            min(1.0, rgb[2] + amount + blue_bias), alpha)


def style_window(window, title):
    """统一窗口外观：固定深色、同一个底色、可重复打开。"""
    window.setTitle_(title)
    window.setAppearance_(
        AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua))
    window.setBackgroundColor_(tint(WINDOW_FILL))
    window.setReleasedWhenClosed_(False)