"""Current-process macOS permissions. Probes never request access.

No grants are stored in config: DEV and standalone have separate TCC identities.
Only explicit user actions invoke requests; capture readiness is separate from grants.
"""
from dataclasses import dataclass
import ctypes
import logging
import threading
import time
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

    @property
    def action(self):
        if self.status == "granted":
            return "已允许"
        if self.status == "waiting":
            return "等待确认…"
        return "允许" if self.status == "needed" else "打开设置"


class PermissionManager:
    def __init__(self, on_change):
        self.on_change = on_change
        self._logger = logging.getLogger(__name__)
        self._pending = {}
        self._states = {}
        self._probe_errors = set()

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

    def request(self, key):
        states = self.refresh()
        if key not in states or states[key].granted or key in self._pending:
            return bool(key in states and states[key].granted)
        if key == "microphone":
            if states[key].status == "needed":
                self._pending[key] = time.monotonic() + 30
            self._request_microphone_permission()
        elif key == "accessibility":
            self._has_accessibility_permission(prompt=True)
            self._open_accessibility_settings()
        elif key == "input_monitoring":
            self._open_input_monitoring_settings()
        else:
            self._pending[key] = time.monotonic() + 30
            # CGRequest may wait for system UI: keep AppKit's main loop alive.
            def request_screen():
                try:
                    Quartz.CGRequestScreenCaptureAccess()
                except Exception:
                    self._logger.exception("请求系统音频捕捉权限失败")
                finally:
                    AppHelper.callAfter(self._screen_request_finished)
            threading.Thread(target=request_screen, name="ScreenPermission", daemon=True).start()
        self.on_change()
        return self.refresh()[key].granted

    def _screen_request_finished(self):
        self._pending.pop("screen_capture", None)
        if not self.screen_capture_granted():
            self._open_privacy_settings(("x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",), "屏幕与系统音频录制")
        self.on_change()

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


    def _request_microphone_permission(self) -> bool:
        """请求麦克风权限；页面保持打开，由回调触发状态刷新。"""
        value = self._microphone_permission_value()
        if value in {_AUDIO_RECORD_PERMISSION_GRANTED, 2}:
            return True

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
                return False
            except Exception:
                self._logger.exception("请求 macOS 麦克风授权失败")

        self._pending.pop("microphone", None)
        self._open_microphone_settings()
        return False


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


