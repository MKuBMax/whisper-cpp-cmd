"""Unified native window controller smoke test."""

from config.settings import Settings
from ui.dashboard_window import DashboardWindowController
from ui.status_bar import StatusBarController


class DummyApp:
    settings = Settings()


def test_dashboard_controller_init():
    app = DummyApp()
    dash = DashboardWindowController.alloc().initWithApp_(app)
    assert dash is not None
    assert dash.app is app


def test_explicit_close_action_keeps_app_running():
    closed = []
    controller = StatusBarController.alloc().init()
    controller.app = type("App", (), {"close_dashboard": lambda _self: closed.append(True)})()
    assert controller.respondsToSelector_("closeDashboard:")
    controller.closeDashboard_(None)
    assert closed == [True]


def test_stats_menu_item_wired_to_show_stats():
    """统计面板入口：952a416 精简菜单时曾丢失，这里钉住回归。"""
    opened = []
    app = type("App", (), {"show_stats": lambda _self: opened.append(True)})()
    controller = StatusBarController.alloc().initWithApp_(app)

    item = controller.status_menu.itemWithTitle_("统计面板…")
    assert item is not None
    assert str(item.action()) == "showStats:"
    assert item.target() is controller

    controller.showStats_(None)
    assert opened == [True]
