"""共用界面语言的冒烟：主题令牌、控件混入和统计面板的外观一致性。"""

import types

import AppKit

from ui import theme
from ui.chrome import CardStack, ChromeKit
from ui.stats_window import StatsWindowController


def _fake_app():
    return types.SimpleNamespace(
        get_perf_records=lambda limit=100: [],
        get_perf_summary=lambda: {},
        get_perf_detail=lambda record: {},
        show_audio_recording=lambda recording_id: None,
        _logger=types.SimpleNamespace(warning=lambda *args, **kwargs: None),
    )


def test_theme_is_the_single_source_for_both_windows():
    """主窗口和统计面板必须取同一套令牌，不能再各写一份颜色。"""
    assert theme.CARD_FILL[3] < 0.2, "卡片应该是低透明度玻璃面"
    assert len(theme.ACCENT) == 3
    # 派生色只在同色相上抬亮度，不引入第二个强调色。
    lighter = theme.lighten(theme.OPTION_FILL, 0.07)
    assert lighter[0] > theme.OPTION_FILL[0]
    assert lighter[3] == theme.OPTION_FILL[3]
    # 没有 alpha 的令牌也当不透明处理。
    assert theme.tint(theme.ACCENT).alphaComponent() == 1.0


def test_chrome_kit_is_shared_and_forwards_objc_callbacks():
    """混入类提供控件语言；ObjC 回调要靠控制器上的转发。"""
    controller = StatsWindowController.alloc().initWithApp_(_fake_app())
    assert isinstance(controller, ChromeKit)
    controller._build_window()
    try:
        # 跟踪区回调走控制器转发，未注册的视图收到也不报错。
        controller.mouseEntered_(controller.refresh_button)
        controller.mouseExited_(controller.refresh_button)
        stray = AppKit.NSTextField.labelWithString_("未注册")
        controller.mouseEntered_(stray)
        controller.mouseExited_(stray)
        # 按下态由本地监听驱动，命中已注册 chip 后才记下。
        assert controller._chrome_styles[controller.refresh_button][1]["pressed"][3] > \
            theme.CHIP_HOVER_FILL[3]
        controller._press_begin_at(_center(controller, controller.refresh_button))
        assert controller._pressed_trigger is controller.refresh_button
        controller._press_end_at(_center(controller, controller.refresh_button))
        assert controller._pressed_trigger is None
    finally:
        controller.close_(None) if hasattr(controller, "close_") else None


def _center(controller, view):
    content = controller.window.contentView()
    rect = content.convertRect_fromView_(view.bounds(), view)
    return AppKit.NSMakePoint(rect.origin.x + rect.size.width / 2,
                              rect.origin.y + rect.size.height / 2)


def test_stats_window_uses_the_dark_appearance_and_cards():
    controller = StatsWindowController.alloc().initWithApp_(_fake_app())
    controller._build_window()
    try:
        window = controller.window
        appearance = window.appearance()
        assert appearance is not None
        assert appearance.name() == AppKit.NSAppearanceNameDarkAqua
        # 三张玻璃卡片 + 表头分隔线都是自绘/材质面，不是裸控件。
        panels = [view for view in window.contentView().subviews()
                  if isinstance(view, AppKit.NSVisualEffectView)]
        assert len(panels) == 3
        # 表格放进玻璃卡片里，背景必须透明，否则会在卡片上挖一个洞。
        assert controller.table.backgroundColor().alphaComponent() == 0.0
        assert controller.table.headerView() is None
        # 按钮走 chip 语言：可见文字不在按钮标题上。
        assert controller.refresh_button.title() == ""
        assert controller._chip_parts[controller.refresh_button]["title"] == "刷新"
    finally:
        controller.window.orderOut_(None)


def test_card_stack_hands_out_rects_top_down():
    stack = CardStack(600, 480, gap=14)
    first = stack.card(100)
    second = stack.card(80)
    assert first == (0, 380, 600, 100)
    assert second == (0, 286, 600, 80)