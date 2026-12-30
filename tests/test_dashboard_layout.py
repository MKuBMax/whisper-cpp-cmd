"""主窗口构建冒烟测试：自定义绘制不能只在真机里才炸。"""

import types

from app.permissions import PermissionState
from config.settings import Settings
from ui.dashboard_window import (
    CONTENT_X,
    CONTENT_WIDTH,
    PAGE_HEIGHT,
    PAGE_TOP,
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
            for row_index, row in enumerate(controller._nav_rows):
                selected = row_index == index
                assert row["bar"].isHidden() is not selected
                assert controller._chrome_modes[row["button"]] == (
                    "selected" if selected else "normal")
                fill, _, _, _ = controller._chrome_styles[row["button"]][1][
                    controller._chrome_modes[row["button"]]]
                assert (fill[3] > 0) is selected, (index, row_index, fill)
        assert controller._page_title.stringValue() == "记录与维护"
    finally:
        controller.close_(None)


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