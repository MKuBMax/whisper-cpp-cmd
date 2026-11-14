"""Permissions must be silent until an explicit action, and never fake readiness."""
import logging
import types

from app import permissions
from app.permissions import PermissionManager
from app.controller import VoiceInputApp


def manager(monkeypatch, microphone=b"grnt"):
    service = PermissionManager(lambda: None)
    monkeypatch.setattr(service, "_microphone_permission_value", lambda: int.from_bytes(microphone, "big"))
    monkeypatch.setattr(service, "_has_accessibility_permission", lambda prompt=False: True)
    monkeypatch.setattr(service, "_has_input_monitoring_permission", lambda prompt=False: False)
    monkeypatch.setattr(service, "screen_capture_granted", lambda: False)
    return service


def test_refresh_does_not_request_any_permission(monkeypatch):
    service = manager(monkeypatch, b"undt")
    def unexpected(*args):
        raise AssertionError("refresh must not ask for permission")
    monkeypatch.setattr(service, "_request_microphone_permission", unexpected)
    monkeypatch.setattr(service, "_open_privacy_settings", unexpected)
    states = service.refresh()
    assert states["microphone"].status == "needed"
    assert states["accessibility"].granted
    assert not states["input_monitoring"].required
    assert not states["screen_capture"].required


def test_microphone_denial_opens_settings_without_reprompt(monkeypatch):
    service = manager(monkeypatch, b"deny")
    opened = []
    monkeypatch.setattr(service, "_open_microphone_settings", lambda: opened.append(True))
    assert service.request("microphone") is False
    assert opened == [True]
    assert service.refresh()["microphone"].status == "denied"


def test_async_request_cannot_be_duplicated(monkeypatch):
    service = manager(monkeypatch, b"undt")
    requested = []
    monkeypatch.setattr(service, "_request_microphone_permission", lambda: requested.append(True))
    service.request("microphone")
    service.request("microphone")
    assert requested == [True]
    assert service.refresh()["microphone"].status == "waiting"
    service._pending["microphone"] = 0
    assert service.refresh()["microphone"].status == "needed"


def test_settings_opened_is_not_a_grant(monkeypatch):
    service = manager(monkeypatch)
    monkeypatch.setattr(service, "_has_accessibility_permission", lambda prompt=False: False)
    monkeypatch.setattr(service, "_open_accessibility_settings", lambda: True)
    assert service.request("accessibility") is False


def test_native_api_failure_is_unknown(monkeypatch):
    service = manager(monkeypatch)
    monkeypatch.setattr(service, "_has_accessibility_permission", types.MethodType(PermissionManager._has_accessibility_permission, service))
    monkeypatch.setattr(permissions, "ApplicationServices", None)
    assert service.refresh()["accessibility"].status == "unknown"


def test_native_screen_request_is_only_started_by_action(monkeypatch):
    service = manager(monkeypatch)
    threads = []
    class Thread:
        def __init__(self, **kwargs):
            threads.append(kwargs)
        def start(self):
            pass
    monkeypatch.setattr(permissions.threading, "Thread", Thread)
    service.refresh()
    assert not threads
    assert service.request("screen_capture") is False
    service.request("screen_capture")
    assert len(threads) == 1
    assert service.refresh()["screen_capture"].status == "waiting"


def test_helper_cannot_request_permission_in_background():
    app = VoiceInputApp.__new__(VoiceInputApp)
    app.settings = types.SimpleNamespace(ref_cancel=True)
    app._permissions = lambda: types.SimpleNamespace(screen_capture_granted=lambda: False)
    app._ensure_sysref_running()
    assert not hasattr(app, "_sysref")


def test_visible_poll_does_not_rebuild_listener_without_permission_change():
    from ui.dashboard_window import DashboardWindowController
    refreshed = []
    statuses = {"microphone": True, "accessibility": True}
    dash = DashboardWindowController.alloc().initWithApp_(types.SimpleNamespace(
        get_permission_status=lambda: dict(statuses),
        refresh_accessibility_permission_status=lambda: refreshed.append(True)))
    dash.window = types.SimpleNamespace(isVisible=lambda: True)
    dash._last_permission_snapshot = dict(statuses)
    dash.refresh = lambda: None
    dash.pollPermissions_(None)
    assert refreshed == []
    statuses["accessibility"] = False
    dash.pollPermissions_(None)
    assert refreshed == [True]
