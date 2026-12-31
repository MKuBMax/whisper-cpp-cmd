"""主窗口构建冒烟测试：自定义绘制不能只在真机里才炸。"""

import types

import AppKit
import pytest

from app.permissions import PermissionState
from config.settings import Settings
from ui import motion
from ui.dashboard_window import (
    CHIP_HOVER_BORDER,
    CHIP_HOVER_FILL,
    CONTENT_X,
    CONTENT_WIDTH,
    NAV_INDICATOR,
    PAGE_HEIGHT,
    PAGE_TOP,
    ROW_HOVER_FILL,
    ROW_PRESSED_FILL,
    WINDOW_HEIGHT,
    DashboardWindowController,
)


_PERMISSIONS = {
    "microphone": PermissionState("granted"),
    "accessibility": PermissionState("granted"),
    "input_monitoring": PermissionState("granted"),
    "screen_capture": PermissionState("needed"),
}


def _fake_app(tmp_path, settings=None):
    settings = settings or Settings(
        models_dir=str(tmp_path),
        onboarding_completed=True,
        audio_device_name="MacBook Pro麦克风",
    )
    return types.SimpleNamespace(
        settings=settings,
        _logger=types.SimpleNamespace(
            exception=lambda *args, **kwargs: None,
            info=lambda *args, **kwargs: None,
            warning=lambda *args, **kwargs: None,
        ),
        _permissions=lambda: types.SimpleNamespace(
            identity={"name": "CmdTalk DEV", "path": "/tmp/CmdTalkDev.app"}),
        get_permission_details=lambda: dict(_PERMISSIONS),
        get_permission_status=lambda: {key: state.granted for key, state in _PERMISSIONS.items()},
        get_required_permission_issue=lambda states=None: None,
        get_microphone_capture_readiness=lambda: {"status": "ready", "detail": "", "ready": True},
        _keyboard_listener_is_healthy=lambda: True,
        refresh_accessibility_permission_status=lambda: None,
        _model_download=types.SimpleNamespace(active=False, message="", progress=0.0),
        _pipeline_transitioning=False,
        _state="idle",
        _paused=False,
        _model_setup_required=False,
        _last_transcript="今天天气不错。",
        pipeline=types.SimpleNamespace(is_initialized=True, is_recording=False),
        status_bar=types.SimpleNamespace(
            login_at_startup_item=None, audio_archive_submenu=None),
        _get_available_microphones=lambda: [
            {"title": "系统默认", "value": "__default__", "selected": True},
            {"title": "MacBook Pro麦克风", "value": "MacBook Pro麦克风", "selected": False},
        ],
        _get_language_options=lambda: [
            {"title": "中文", "value": "zh", "selected": True}],
        _get_chinese_script_options=lambda: [
            {"title": "简体", "value": "simplified", "selected": True}],
    )


def _frames(view):
    """Yield (label, frame) for a view and its descendants, in page-local terms."""
    for subview in view.subviews():
        yield (subview.identifier() or subview.className(), subview.frame())
        yield from _frames(subview)


def _painted(controller, trigger):
    """最后一次真实画出去的状态：(mode, fill, border, radius, border_width)。"""
    return controller._chrome_painted[trigger]


def _content_point(controller, view):
    """把一个控件的中心点换算到窗口内容坐标，供按下回调用。"""
    content = controller.window.contentView()
    rect = content.convertRect_fromView_(view.bounds(), view)
    return AppKit.NSMakePoint(rect.origin.x + rect.size.width / 2,
                              rect.origin.y + rect.size.height / 2)


class _Prefs:
    def __init__(self, reduce_motion=False, reduce_transparency=False,
                 increase_contrast=False):
        self.reduce_motion = reduce_motion
        self.reduce_transparency = reduce_transparency
        self.increase_contrast = increase_contrast


def test_dashboard_builds_every_page_inside_the_content_column(tmp_path):
    controller = DashboardWindowController.alloc().initWithApp_(_fake_app(tmp_path))
    controller.show()
    try:
        assert controller.window is not None
        assert len(controller._page_views) == 4
        assert len(controller._nav_rows) == 4
        for index, page in enumerate(controller._page_views):
            for name, frame in _frames(page):
                assert frame.origin.x >= -0.5, (index, name, frame)
                assert frame.origin.y >= -0.5, (index, name, frame)
                assert frame.origin.x + frame.size.width <= CONTENT_WIDTH + 0.5, (index, name, frame)
                assert frame.origin.y + frame.size.height <= PAGE_HEIGHT + 0.5, (index, name, frame)
    finally:
        controller.close_(None)


def test_selecting_a_page_moves_the_selection_frame(tmp_path):
    """回归：选中框曾经只在构建时画给第一行，其他行选中后完全看不见。"""
    controller = DashboardWindowController.alloc().initWithApp_(_fake_app(tmp_path))
    controller.show()
    try:
        for index in range(4):
            controller._select_page(index, refresh=False)
            assert controller._selected_page == index
            indicator = controller._nav_indicator.frame()
            for row_index, row in enumerate(controller._nav_rows):
                selected = row_index == index
                fill, _, _, _ = controller._chrome_styles[row["button"]][1][
                    controller._chrome_modes[row["button"]]]
                assert (fill[3] > 0) is selected, (index, row_index, fill)
                if selected:
                    # 选中竖条只有一条，必须停在选中行的槽位上。
                    assert indicator.origin.x == NAV_INDICATOR[0]
                    assert abs(indicator.origin.y - row["bar_y"]) <= 34.0
        assert controller._page_title.stringValue() == "记录与维护"
    finally:
        controller.close_(None)


def test_selection_indicator_slides_and_lands_on_the_row(tmp_path):
    """apple-design：选中态要在行间移动，而不是一行隐藏另一行闪现。"""
    controller = DashboardWindowController.alloc().initWithApp_(_fake_app(tmp_path))
    controller.show()
    try:
        first = controller._nav_rows[0]
        last = controller._nav_rows[-1]
        assert controller._nav_indicator.frame().origin.y == pytest.approx(first["bar_y"])

        controller._select_page(3, refresh=False)
        # 模型 frame 立即到位，spring 只负责渲染，所以动画丢了也不会错位。
        assert controller._nav_indicator.frame().origin.y == pytest.approx(last["bar_y"])
        assert "cmdtalk-slide" in (controller._nav_indicator.layer().animationKeys() or ())

        # 连点两页不会堆动画：同一个 key 的新动画直接替换旧的。
        controller._select_page(1, refresh=False)
        controller._select_page(2, refresh=False)
        assert controller._nav_indicator.frame().origin.y == pytest.approx(
            controller._nav_rows[2]["bar_y"])
    finally:
        controller.close_(None)


def test_reduce_motion_drops_the_slide(tmp_path, monkeypatch):
    """减弱动态效果：去掉滑动和 spring，只留短的交叉淡入。"""
    monkeypatch.setattr(motion, "preferences", lambda: _Prefs(reduce_motion=True))
    controller = DashboardWindowController.alloc().initWithApp_(_fake_app(tmp_path))
    controller.show()
    try:
        controller._select_page(2, refresh=False)
        page = controller._page_views[2]
        assert not page.isHidden()
        assert page.alphaValue() == 1.0
        assert "cmdtalk-slide" not in (page.layer().animationKeys() or ())
        assert "cmdtalk-fade" in (page.layer().animationKeys() or ())
        assert controller._nav_indicator.layer().animationKeys() is None
        assert controller._nav_indicator.frame().origin.y == pytest.approx(
            controller._nav_rows[2]["bar_y"])
    finally:
        controller.close_(None)


def test_pressed_state_wins_while_the_button_is_down(tmp_path):
    """apple-design：反馈发生在按下那一刻，拖开作废，松手回到悬停/选中态。"""
    controller = DashboardWindowController.alloc().initWithApp_(_fake_app(tmp_path))
    controller.show()
    try:
        row = controller._nav_rows[2]["button"]
        chip = controller._pause_button
        point = _content_point(controller, row)
        chip_point = _content_point(controller, chip)
        chrome = controller._chrome_styles[row][0]

        controller._press_begin_at(point)
        assert controller._pressed_trigger is row
        assert _painted(controller, row)[0] == "pressed"
        assert _painted(controller, row)[1] == ROW_PRESSED_FILL

        # 拖出控件就取消按压
        controller._press_move_at(AppKit.NSMakePoint(point.x, point.y + 200))
        assert controller._pressed_trigger is None
        assert _painted(controller, row)[0] == "normal"
        assert _painted(controller, row)[1][3] == 0.0

        # 按在 chip 上：可见文字不在按钮上，也要能命中
        controller._press_begin_at(chip_point)
        assert controller._pressed_trigger is chip
        assert _painted(controller, chip)[0] == "pressed"
        controller._press_end_at(chip_point)
        assert controller._pressed_trigger is None
        assert _painted(controller, chip)[0] == "hover"
        assert _painted(controller, chip)[1][3] == pytest.approx(CHIP_HOVER_FILL[3])

        # 悬停态比常态实一点，但低于按下态
        controller.mouseEntered_(row)
        assert _painted(controller, row)[0] == "hover"
        assert _painted(controller, row)[1][3] == pytest.approx(ROW_HOVER_FILL[3])
        assert ROW_HOVER_FILL[3] < ROW_PRESSED_FILL[3]
        controller.mouseExited_(row)
        assert _painted(controller, row)[0] == "normal"
    finally:
        controller.close_(None)


def test_requested_style_is_recorded_before_the_surface_pass(tmp_path, monkeypatch):
    """记录的样式是请求值；降低透明度在真正绘制时才把面做实。"""
    monkeypatch.setattr(motion, "preferences", lambda: _Prefs(reduce_transparency=True))
    controller = DashboardWindowController.alloc().initWithApp_(_fake_app(tmp_path))
    controller.show()
    try:
        controller.mouseEntered_(controller._pause_button)
        assert _painted(controller, controller._pause_button)[1][3] == \
            pytest.approx(CHIP_HOVER_FILL[3])
        fill, border = motion.surface(CHIP_HOVER_FILL, CHIP_HOVER_BORDER)
        assert fill[3] == pytest.approx(CHIP_HOVER_FILL[3] + 0.14)
        assert border[3] == pytest.approx(CHIP_HOVER_BORDER[3])
    finally:
        controller.close_(None)

    contrast = DashboardWindowController.alloc().initWithApp_(_fake_app(tmp_path))
    monkeypatch.setattr(motion, "preferences",
                        lambda: _Prefs(increase_contrast=True))
    contrast.show()
    try:
        row = contrast._nav_rows[1]["button"]
        # 常态导航行是 BARE 描边：加对比度也不能凭空画出一圈边。
        assert contrast._chrome_styles[row][0].layer().borderWidth() == 0.0
        fill, border = motion.surface((1.0, 1.0, 1.0, 0.0), (1.0, 1.0, 1.0, 0.14))
        assert fill[3] == 0.0
        assert border[3] == pytest.approx(0.14 + 0.22)
        # 已经有描边的控件在绘制时提亮。
        assert motion.surface(CHIP_HOVER_FILL, CHIP_HOVER_BORDER)[1][3] == \
            pytest.approx(CHIP_HOVER_BORDER[3] + 0.22)
    finally:
        contrast.close_(None)


def test_hover_and_leave_keep_the_row_state(tmp_path):
    """悬停反馈走 tracking area 回调；离开后必须回到选中/普通态。"""
    controller = DashboardWindowController.alloc().initWithApp_(_fake_app(tmp_path))
    controller.show()
    try:
        controller._select_page(1, refresh=False)
        selected_row = controller._nav_rows[1]["button"]
        quiet_row = controller._nav_rows[3]["button"]

        controller.mouseEntered_(quiet_row)
        assert controller._chrome_styles[quiet_row][0].layer().borderWidth() > 0
        controller.mouseExited_(quiet_row)
        assert controller._chrome_styles[quiet_row][0].layer().borderWidth() == 0

        # 悬停不能盖掉选中态
        controller.mouseEntered_(selected_row)
        fill, border, _, _ = controller._chrome_styles[selected_row][1]["selected"]
        assert fill[3] > 0 and border[3] > 0
        controller.mouseExited_(selected_row)
        assert controller._chrome_modes[selected_row] == "selected"

        # 未注册的视图收到回调不应报错
        controller.mouseEntered_(controller._page_title)
        controller.mouseExited_(controller._page_title)
    finally:
        controller.close_(None)


def test_chip_icon_sits_next_to_its_label(tmp_path):
    """回归：NSButton 会把图标钉在左边、标题单独居中，中间留一大段空白。"""
    controller = DashboardWindowController.alloc().initWithApp_(_fake_app(tmp_path))
    controller.show()
    try:
        for button in (controller._pause_button, controller._reload,
                       controller._copy_result_button):
            parts = controller._chip_parts[button]
            x, y, width, height = parts["rect"]
            icon_at, icon_size = parts["icon"].frame()
            label_at, label_size = parts["text"].frame()
            assert parts["symbol"]
            assert label_at.x - (icon_at.x + icon_size.width) == 7
            left = icon_at.x - x
            right = x + width - (label_at.x + label_size.width)
            assert abs(left - right) <= 0.6, (left, right)
            # 图标与文字垂直居中
            assert abs((icon_at.y + icon_size.height / 2)
                       - (label_at.y + label_size.height / 2)) <= 1.0
    finally:
        controller.close_(None)


def test_window_uses_the_shared_layout_tokens(tmp_path):
    controller = DashboardWindowController.alloc().initWithApp_(_fake_app(tmp_path))
    controller.show()
    try:
        frame = controller.window.contentView().frame()
        assert frame.size.width >= CONTENT_X + CONTENT_WIDTH
        assert frame.size.height >= PAGE_TOP
        assert WINDOW_HEIGHT > PAGE_TOP > PAGE_HEIGHT
    finally:
        controller.close_(None)