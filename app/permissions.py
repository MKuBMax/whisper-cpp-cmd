"""Current-process macOS permissions. Probes never request access.

No grants are stored in config: DEV and standalone have separate TCC identities.
Only explicit user actions invoke requests; capture readiness is separate from grants.
"""
from dataclasses import dataclass, replace
import ctypes
import logging
import threading
import time
from typing import Literal
import objc
import AppKit
from Foundation import NSURL, NSBundle
from PyObjCTools import AppHelper

try:
    import ApplicationServices
except ImportError:  # pragma: no cover - macOS runtime dependency
    ApplicationServices = None

try:
    import Quartz
except ImportError:  # pragma: no cover - macOS runtime dependency
    Quartz = None

try:
    # CGEventTap 的“输入监控”请求在不同 macOS 版本上的 UI 行为并不一致。
    # IOHIDRequestAccess 是 Apple 为 HID 监听提供的请求入口；项目不依赖
    # PyObjC 的 IOKit 包，因此直接加载系统框架，避免增加运行时依赖。
    _IOKIT = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
    _IOHID_CHECK_ACCESS = _IOKIT.IOHIDCheckAccess
    _IOHID_CHECK_ACCESS.argtypes = [ctypes.c_uint32]
    _IOHID_CHECK_ACCESS.restype = ctypes.c_uint32
    _IOHID_REQUEST_ACCESS = _IOKIT.IOHIDRequestAccess
    _IOHID_REQUEST_ACCESS.argtypes = [ctypes.c_uint32]
    _IOHID_REQUEST_ACCESS.restype = ctypes.c_bool
except (AttributeError, OSError):  # pragma: no cover - macOS runtime dependency
    _IOKIT = None
    _IOHID_CHECK_ACCESS = None
    _IOHID_REQUEST_ACCESS = None

_IOHID_REQUEST_TYPE_LISTEN_EVENT = 1
_IOHID_ACCESS_TYPE_GRANTED = 0
_INPUT_MONITORING_SETTINGS_URLS = (
    # macOS 13+ 的 System Settings 扩展 URL。
    "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_ListenEvent",
    # macOS 12 及更早版本，以及部分系统升级后的兼容 URL。
    "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent",
)
_MICROPHONE_SETTINGS_URLS = (
    "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_Microphone",
    "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone",
)
_ACCESSIBILITY_SETTINGS_URLS = (
    "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_Accessibility",
    "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
)

# AVAudioApplication/AVAudioSession use four-character enum values on macOS.
# Keep the numeric 2 fallback for older bindings that expose the enum as 0/1/2.
_AUDIO_RECORD_PERMISSION_GRANTED = int.from_bytes(b"grnt", "big")
_AUDIO_RECORD_PERMISSION_UNDETERMINED = int.from_bytes(b"undt", "big")

# 本项目通过 Objective-C runtime 动态取得 AVFAudio 类，没有安装
# pyobjc-framework-AVFAudio，因此 PyObjC 不会自带这个 block 的元数据。
# requestRecordPermissionWithCompletionHandler: 的回调是 void (^)(BOOL)。
_AUDIO_PERMISSION_REQUEST_METADATA = {
    "arguments": {
        2: {
            "callable": {
                "retval": {"type": b"v"},
                "arguments": {
                    0: {"type": b"^v"},
                    1: {"type": b"Z"},
                },
            },
        },
    },
}


@dataclass(frozen=True)
class PermissionState:
    status: str
    required: bool = False

    @property
    def granted(self):
        return self.status == "granted"

    @property
    def label(self):
        return {"granted": "已允许", "needed": "尚未允许", "denied": "已拒绝", "unknown": "无法确认", "waiting": "等待系统确认", "restricted": "系统限制"}[self.status]

    def action_for(self, permission: str | None) -> str:
        if self.status == "granted":
            return "已允许"
        if self.status == "waiting":
            return "等待确认…"
        if self.status == "restricted":
            return "系统限制"
        if permission == "screen_capture":
            return "申请权限"
        if self.status == "needed":
            if permission in {"accessibility", "input_monitoring"}:
                return "打开设置"
            return "允许"
        return "打开设置"


PermissionRequestOutcome = Literal[
    "already_granted",
    "already_pending",
    "prompt_started",
    "granted",
    "prompt_finished",
    "settings_opened",
    "failed",
    "unsupported",
]


@dataclass(frozen=True)
class PermissionRequestEffect:
    """The action attempted by a permission request, independent of its grant state."""

    prompt_started: bool = False
    opened_system_settings: bool = False
    error: str | None = None


@dataclass(frozen=True)
class PermissionRequestResult:
    """An explicit result for a permission action plus the latest observed system state."""

    permission: str
    outcome: PermissionRequestOutcome
    state: PermissionState
    prompt_started: bool = False
    opened_system_settings: bool = False
    pending: bool = False
    error: str | None = None

    @property
    def granted(self) -> bool:
        return self.state.granted

    def with_latest_state(self, state: PermissionState) -> "PermissionRequestResult":
        """Refresh an in-flight result when the system permission state changes."""
        if state.granted:
            outcome = (
                self.outcome
                if self.outcome in {"already_granted", "granted"}
                else "granted"
            )
            return replace(self, outcome=outcome, state=state, pending=False)
        if self.pending and state.status != "waiting":
            return replace(
                self,
                outcome="prompt_finished",
                state=state,
                pending=False,
            )
        return replace(self, state=state)

    @property
    def message(self) -> str:
        names = {
            "microphone": "麦克风",
            "accessibility": "辅助功能",
            "input_monitoring": "输入监控",
            "screen_capture": "屏幕与系统音频录制",
        }
        name = names.get(self.permission, "系统")
        if self.outcome == "already_granted":
            return f"当前应用已获得{name}权限。"
        if self.outcome == "granted":
            return f"macOS 已授予本应用{name}权限。"
        if self.outcome == "already_pending":
            return f"macOS 正在确认{name}权限，请稍候。"
        if self.outcome == "unsupported":
            return f"不支持请求权限类型：{self.permission}。"
        if self.opened_system_settings:
            return f"已打开系统设置中的{name}权限页；完成授权后返回此页检查。"
        if self.error:
            if self.prompt_started:
                return f"已发起{name}权限请求，但{self.error}。"
            return f"未能发起{name}权限请求：{self.error}"
        if self.outcome == "prompt_finished" or self.prompt_started or self.pending:
            if self.state.status == "waiting":
                return f"已向 macOS 发起{name}权限请求，等待系统确认。"
            if self.state.status == "unknown":
                return f"已发起{name}权限请求，但当前状态无法确认。"
            if self.state.status == "denied":
                return f"{name}权限请求已结束，当前状态为已拒绝；可在系统设置中更改。"
            if self.state.status == "restricted":
                return f"{name}权限请求已结束，但系统限制了此权限。"
            return f"请求已结束，但当前仍未检测到{name}授权；可在系统设置中继续。"
        return f"未能发起{name}权限请求。"


class PermissionManager:
    def __init__(self, on_change):
        self.on_change = on_change
        self._logger = logging.getLogger(__name__)
        self._pending = {}
        self._states = {}
        self._probe_errors = set()
        self._screen_capture_request_result = None
        self._completed_request_result = None

    @property
    def identity(self):
        bundle = NSBundle.mainBundle()
        info = bundle.infoDictionary() or {}
        return {"name": str(info.get("CFBundleDisplayName") or info.get("CFBundleName") or "Python"),
                "bundle_id": str(bundle.bundleIdentifier() or "unbundled"),
                "path": str(bundle.bundlePath())}

    def screen_capture_granted(self):
        try:
            return bool(Quartz.CGPreflightScreenCaptureAccess())
        except Exception:
            self._probe_errors.add("screen_capture")
            return False

    def refresh(self):
        self._probe_errors.clear()
        value = self._microphone_permission_value()
        mic = ("granted" if value in {_AUDIO_RECORD_PERMISSION_GRANTED, 2} else
               "needed" if value in {_AUDIO_RECORD_PERMISSION_UNDETERMINED, 0} else
               "denied" if value in {int.from_bytes(b"deny", "big"), 1} else "unknown")
        statuses = {"microphone": mic,
                    "accessibility": "granted" if self._has_accessibility_permission() else "needed",
                    "input_monitoring": "granted" if self._has_input_monitoring_permission() else "needed",
                    "screen_capture": "granted" if self.screen_capture_granted() else "needed"}
        for key in self._probe_errors:
            statuses[key] = "unknown"
        now = time.monotonic()
        for key, deadline in list(self._pending.items()):
            if statuses[key] == "granted" or now >= deadline:
                self._pending.pop(key, None)
            else:
                statuses[key] = "waiting"
        states = {k: PermissionState(v, k in {"microphone", "accessibility"}) for k, v in statuses.items()}
        if states != self._states:
            self._logger.info("当前进程权限：app=%s bundle=%s states=%s", self.identity["name"], self.identity["bundle_id"], statuses)
        self._states = states
        return self._states

    def request(self, key: str) -> PermissionRequestResult:
        states = self.refresh()
        if key not in states:
            return PermissionRequestResult(
                str(key), "unsupported", PermissionState("unknown"),
                error="未知的权限类型",
            )
        if states[key].granted:
            return PermissionRequestResult(key, "already_granted", states[key])
        if key in self._pending:
            return PermissionRequestResult(
                key, "already_pending", states[key], pending=True
            )

        effect = PermissionRequestEffect()
        if key == "microphone":
            if states[key].status == "needed":
                self._pending[key] = time.monotonic() + 30
            effect = self._request_microphone_permission()
            if not effect.prompt_started:
                self._pending.pop(key, None)
        elif key == "accessibility":
            prompt_available = bool(
                ApplicationServices is not None
                and hasattr(ApplicationServices, "AXIsProcessTrustedWithOptions")
            )
            prompt_started = False
            current_trusted = False
            if prompt_available:
                current_trusted = self._has_accessibility_permission(prompt=True)
                prompt_started = not current_trusted and "accessibility" not in self._probe_errors
            opened = False if current_trusted else self._open_accessibility_settings()
            effect = PermissionRequestEffect(
                prompt_started=prompt_started,
                opened_system_settings=opened,
                error=None if opened or current_trusted else "无法打开系统设置",
            )
        elif key == "input_monitoring":
            opened = self._open_input_monitoring_settings()
            effect = PermissionRequestEffect(
                opened_system_settings=opened,
                error=None if opened else "无法打开系统设置",
            )
        else:
            requester = getattr(Quartz, "CGRequestScreenCaptureAccess", None) if Quartz else None
            if requester is None:
                opened = self._open_privacy_settings(
                    ("x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",),
                    "屏幕与系统音频录制",
                )
                effect = PermissionRequestEffect(
                    opened_system_settings=opened,
                    error=None if opened else "当前系统不支持屏幕录制请求，且无法打开系统设置",
                )
            else:
                self._pending[key] = time.monotonic() + 30

                def request_screen():
                    request_error = None
                    try:
                        requester()
                    except Exception as exc:
                        request_error = str(exc)
                        self._logger.exception("请求系统音频捕捉权限失败")
                    finally:
                        AppHelper.callAfter(self._screen_request_finished, request_error)

                # CGRequestScreenCaptureAccess can wait for system UI; keep it off AppKit's main loop.
                thread = threading.Thread(target=request_screen, name="ScreenPermission", daemon=True)
                try:
                    thread.start()
                    effect = PermissionRequestEffect(prompt_started=True)
                except Exception as exc:
                    self._pending.pop(key, None)
                    self._logger.exception("启动屏幕录制权限请求线程失败")
                    opened = self._open_privacy_settings(
                        ("x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",),
                        "屏幕与系统音频录制",
                    )
                    effect = PermissionRequestEffect(
                        opened_system_settings=opened,
                        error=None if opened else str(exc),
                    )

        self.on_change()
        current_state = self.refresh()[key]
        pending = key in self._pending
        if current_state.granted:
            outcome = "granted"
        elif pending:
            outcome = "prompt_started" if effect.prompt_started else "already_pending"
        elif effect.opened_system_settings:
            outcome = "settings_opened"
        elif effect.prompt_started:
            outcome = "prompt_finished"
        else:
            outcome = "failed"
        result = PermissionRequestResult(
            permission=key,
            outcome=outcome,
            state=current_state,
            prompt_started=effect.prompt_started,
            opened_system_settings=effect.opened_system_settings,
            pending=pending,
            error=effect.error,
        )
        if key == "screen_capture" and pending:
            self._screen_capture_request_result = result
        return result

    def _screen_request_finished(self, request_error: str | None = None):
        self._pending.pop("screen_capture", None)
        granted = self.screen_capture_granted()
        opened_settings = False
        if not granted:
            opened_settings = self._open_privacy_settings(
                ("x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",),
                "屏幕与系统音频录制",
            )
        state = self.refresh()["screen_capture"]
        initial_result = self._screen_capture_request_result
        self._screen_capture_request_result = None
        if initial_result is not None:
            error = request_error
            if not state.granted and not opened_settings:
                error = "无法打开系统设置" if error is None else f"权限请求失败：{error}；无法打开系统设置"
            outcome = (
                "granted" if state.granted
                else "settings_opened" if opened_settings
                else "failed"
            )
            self._completed_request_result = replace(
                initial_result,
                outcome=outcome,
                state=state,
                opened_system_settings=opened_settings,
                pending=False,
                error=error,
            )
        self.on_change()

    def take_completed_request_result(self) -> PermissionRequestResult | None:
        result = self._completed_request_result
        self._completed_request_result = None
        return result

    def _has_accessibility_permission(self, prompt: bool = False) -> bool:
        if ApplicationServices is None:
            self._probe_errors.add("accessibility")
            self._logger.warning("macOS 辅助功能 API 不可用，无法确认权限")
            return False

        try:
            if prompt and hasattr(ApplicationServices, "AXIsProcessTrustedWithOptions"):
                return bool(
                    ApplicationServices.AXIsProcessTrustedWithOptions(
                        {ApplicationServices.kAXTrustedCheckOptionPrompt: True}
                    )
                )
            return bool(ApplicationServices.AXIsProcessTrusted())
        except Exception as e:
            self._probe_errors.add("accessibility")
            self._logger.warning("检查辅助功能权限失败：%s", e)
            return False


    def _has_input_monitoring_permission(self, prompt: bool = False) -> bool:
        """检查/请求单独的「输入监控」权限状态。

        macOS 将后台监听键盘与辅助功能拆成两项隐私权限。当前 pynput 的
        listen-only CGEventTap 在辅助功能已授权时可以工作，因此这里的输入
        监控结果用于准确展示和引导用户，不作为监听器启动的硬门槛。
        """
        try:
            if prompt:
                # IOHIDRequestAccess 在部分 macOS/无 TTY 启动路径会同步等待
                # 系统授权 UI，若在 NSRunLoop 启动前调用会把整个 App 卡住。
                # 这里的“请求”统一交给调用方打开系统设置，保持主线程可用；
                # 静默状态仍由 IOHIDCheckAccess/Quartz 查询。
                return False
            if not prompt and _IOHID_CHECK_ACCESS is not None:
                return int(
                    _IOHID_CHECK_ACCESS(_IOHID_REQUEST_TYPE_LISTEN_EVENT)
                ) == _IOHID_ACCESS_TYPE_GRANTED

            if Quartz is None:
                self._probe_errors.add("input_monitoring")
                self._logger.warning("Quartz 输入监控 API 不可用，无法确认权限")
                return False
            check = (
                getattr(Quartz, "CGRequestListenEventAccess", None)
                if prompt
                else getattr(Quartz, "CGPreflightListenEventAccess", None)
            )
            if check is None:
                self._probe_errors.add("input_monitoring")
                self._logger.warning("当前 macOS 未提供输入监控权限 API")
                return False
            return bool(check())
        except Exception as exc:
            self._probe_errors.add("input_monitoring")
            self._logger.warning("检查输入监控权限失败：%s", exc)
            return False


    def _audio_permission_class(self):
        """返回可读取麦克风授权状态的 AVAudio 类。"""
        for class_name in ("AVAudioApplication", "AVAudioSession"):
            try:
                audio_class = objc.lookUpClass(class_name)
                shared = getattr(audio_class, "sharedInstance", None)
                if shared is not None:
                    return class_name, audio_class
            except Exception:
                continue
        return None


    def _audio_permission_object(self):
        """返回可读取麦克风授权状态的 AVAudio 对象。"""
        audio_info = self._audio_permission_class()
        if audio_info is None:
            return None
        _, audio_class = audio_info
        try:
            return audio_class.sharedInstance()
        except Exception:
            return None


    def _microphone_permission_value(self):
        audio_object = self._audio_permission_object()
        if audio_object is None:
            self._logger.warning("AVAudio 权限 API 不可用，无法确认麦克风权限")
            return None
        try:
            record_permission = getattr(audio_object, "recordPermission", None)
            value = record_permission() if callable(record_permission) else record_permission
            return int(value)
        except Exception as exc:
            self._logger.warning("检查麦克风权限失败：%s", exc)
            return None


    def _has_microphone_permission(self) -> bool:
        """静默检查当前 App 的麦克风权限。"""
        value = self._microphone_permission_value()
        return value in {_AUDIO_RECORD_PERMISSION_GRANTED, 2}


    def _request_microphone_permission(self) -> PermissionRequestEffect:
        """请求麦克风权限，返回是否发起系统提示或转到设置。"""
        value = self._microphone_permission_value()
        if value in {_AUDIO_RECORD_PERMISSION_GRANTED, 2}:
            return PermissionRequestEffect()

        audio_info = self._audio_permission_class()
        audio_class = audio_info[1] if audio_info is not None else None
        if audio_info is not None and audio_info[0] == "AVAudioApplication":
            # 动态 runtime 类没有 AVFAudio 的 PyObjC metadata；补上 block
            # 签名，否则会在真实 App 中抛出 “block, but no signature available”。
            try:
                objc.registerMetaDataForSelector(
                    b"AVAudioApplication",
                    b"requestRecordPermissionWithCompletionHandler:",
                    _AUDIO_PERMISSION_REQUEST_METADATA,
                )
            except Exception:
                self._logger.exception("注册 AVAudio 麦克风授权回调签名失败")

        request = getattr(audio_class, "requestRecordPermissionWithCompletionHandler_", None)
        if audio_class is not None and request is not None and value in {
            _AUDIO_RECORD_PERMISSION_UNDETERMINED,
            0,
        }:
            def completed(_granted):
                self._microphone_permission_callback = None
                self._pending.pop("microphone", None)
                AppHelper.callAfter(self.on_change)

            try:
                # 这是 AVAudioApplication 的类方法，不能从 sharedInstance
                # 返回的实例上调用。
                self._microphone_permission_callback = completed
                request(completed)
                self._logger.info("请求 macOS 麦克风授权")
                return PermissionRequestEffect(prompt_started=True)
            except Exception:
                self._logger.exception("请求 macOS 麦克风授权失败")

        self._pending.pop("microphone", None)
        opened = self._open_microphone_settings()
        return PermissionRequestEffect(
            opened_system_settings=opened,
            error=None if opened else "无法打开系统设置",
        )


    def _open_privacy_settings(self, urls, label: str) -> bool:
        """打开指定的系统隐私页面，作为系统请求无 UI 时的兜底。"""
        workspace = AppKit.NSWorkspace.sharedWorkspace()
        for raw_url in urls:
            try:
                url = NSURL.URLWithString_(raw_url)
                if url is not None and workspace.openURL_(url):
                    self._logger.info("已打开 macOS %s 设置：%s", label, raw_url)
                    return True
            except Exception:
                self._logger.exception("打开 macOS %s 设置失败：%s", label, raw_url)
        self._logger.warning("无法打开 macOS %s 设置，请在系统设置 → 隐私与安全性中手动处理", label)
        return False


    def _open_input_monitoring_settings(self) -> bool:
        """打开系统设置的“输入监控”页面。"""
        return self._open_privacy_settings(_INPUT_MONITORING_SETTINGS_URLS, "输入监控")


    def _open_microphone_settings(self) -> bool:
        """打开系统设置的“麦克风”页面。"""
        return self._open_privacy_settings(_MICROPHONE_SETTINGS_URLS, "麦克风")


    def _open_accessibility_settings(self) -> bool:
        """打开系统设置的“辅助功能”页面。"""
        return self._open_privacy_settings(_ACCESSIBILITY_SETTINGS_URLS, "辅助功能")


