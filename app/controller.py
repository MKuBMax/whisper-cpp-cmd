#!/usr/bin/env python3
"""
应用控制器 - 协调菜单栏 UI、配置和识别流水线
"""

import sys
import threading
import queue
import time
import logging
import os
import subprocess
from contextlib import contextmanager
from datetime import datetime

from pynput import keyboard
import objc
import AppKit
from Foundation import NSObject
from PyObjCTools import AppHelper

from app.permissions import (
    PermissionManager,
    PermissionRequestEffect,
    PermissionRequestResult,
    PermissionState,
    Quartz,
    _IOHID_REQUEST_ACCESS,
)

@contextmanager
def _empty_pynput_keycode_context():
    """跳过 Darwin listener 启动时不必要的 Carbon 键盘布局查询。

    pynput 的 macOS listener 在后台线程初始化时会调用
    ``TISCopyCurrentKeyboardInputSource``。macOS 26 要求这条输入源查询在
    主线程/指定队列上执行，后台调用会触发 ``dispatch_assert_queue_fail``
    直接终止整个 App。listener 自己处理事件时使用
    ``CGEventKeyboardGetUnicodeString``，不会读取这个 context，因此空 context
    不影响当前的按键识别。
    """
    yield (None, None)


def _new_keyboard_listener(**callbacks):
    """创建不会触发 macOS 26 Carbon 后台线程断言的键盘 listener。"""
    listener_class = keyboard.Listener
    if sys.platform != "darwin" or listener_class.__module__ != "pynput.keyboard._darwin":
        return listener_class(**callbacks)

    class SafeDarwinKeyboardListener(listener_class):
        def _run(self):
            # ``pynput.keyboard._darwin.Listener._run`` 通过模块级名称查找
            # keycode_context；仅在这个 listener 的线程生命周期内替换它。
            import importlib

            darwin_module = importlib.import_module("pynput.keyboard._darwin")
            original_context = darwin_module.keycode_context
            darwin_module.keycode_context = _empty_pynput_keycode_context
            try:
                return super()._run()
            finally:
                darwin_module.keycode_context = original_context

    return SafeDarwinKeyboardListener(**callbacks)

from config.settings import Settings
from core.hotkeys import (
    LEGACY_HOTKEY_LABELS,
    custom_hotkey_keycode,
    custom_hotkey_modifiers,
    format_hotkey,
    is_valid_hotkey,
    parse_hotkey,
)
from config.paths import (
    app_executable,
    audio_archive_dir,
    is_standalone_bundle,
    logs_dir,
    runtime_root,
    update_helper_path,
)
from config.version import APP_VERSION, UPDATE_REPOSITORY
from core.audio_archive import AudioArchive
from core.dictation_trace import DictationTrace, read_trace_log_lines
from core.live_transcription_preview import LiveTranscriptionPreview
from core.pipeline import Pipeline, PipelineConfig, AudioConfig
from core.perf_log import append_perf_log, truncate_error
from core.stats import (
    format_perf_detail,
    format_stats,
    load_perf_records,
    summarize_perf_records,
)
from core.update_checker import (
    cleanup_staged_app,
    fetch_latest_release,
    find_macos_asset,
    is_newer,
    launch_update_helper,
    read_code_signature,
    stage_release_app,
)
from core import login_item
from ui.status_bar import StatusBarController
from ui.overlay_window import RecordingOverlay
from ui.settings_window import SettingsWindowController
from ui.dashboard_window import DashboardWindowController
from ui.audio_recording_window import AudioRecordingWindowController
from core.model_download import ModelDownload, RECOMMENDED_MODEL
from ui.stats_window import StatsWindowController
from ui.onboarding_window import OnboardingWindowController
from app import diagnostics

# MLX Audio Whisper 推荐模型页；如需国内镜像可改此常量
MODEL_DOWNLOAD_URL = "https://huggingface.co/mlx-community/whisper-large-v3-turbo-asr-fp16"
UPDATE_API_URL = f"https://api.github.com/repos/{UPDATE_REPOSITORY}/releases/latest"
_APP_BUNDLE_ID = "com.mkbm.cmdtalk"

# watchdog 触发阈值 = 转录超时 + 宽限，避免正常长转录被误判卡死
_WATCHDOG_GRACE_SECONDS = 15.0
# 主线程 watchdog：NSTimer 1s tick，心跳停滞超过此秒数判定主线程冻结（runloop 卡在同步 C 调用）。
# 10s 容忍系统短暂卡顿（Dock 动画/WindowServer），Pa_OpenStream 级冻结持续数十秒故延迟可接受。
_MAIN_THREAD_WATCHDOG_THRESHOLD = 10.0
_WATCHDOG_POLL_INTERVAL = 5.0  # watchdog 轮询间隔
_UPDATE_CHECK_INTERVAL_SECONDS = 24 * 60 * 60

# 可配置录音触发键：名称 → 菜单标签（Key 对象由名称 getattr 得到）
_HOTKEY_LABELS = LEGACY_HOTKEY_LABELS
_HOTKEY_KEYS = {name: getattr(keyboard.Key, name) for name in _HOTKEY_LABELS}
# macOS virtual key codes used only by the release watchdog.  pynput remains
# the source of the press/release events; Quartz is a fallback for the rare
# short-tap case where the event tap reports the press but drops the release.
_HOTKEY_KEYCODES = {
    "cmd_r": 54,
    "cmd_l": 55,
    "alt_r": 61,
    "alt_l": 58,
    "shift_r": 60,
    "shift_l": 56,
    "ctrl_r": 62,
    "ctrl_l": 59,
    "f13": 105,
    "f14": 107,
}
_HOTKEY_FLAG_MASKS = {
    "cmd_r": "kCGEventFlagMaskCommand",
    "cmd_l": "kCGEventFlagMaskCommand",
    "alt_r": "kCGEventFlagMaskAlternate",
    "alt_l": "kCGEventFlagMaskAlternate",
    "shift_r": "kCGEventFlagMaskShift",
    "shift_l": "kCGEventFlagMaskShift",
    "ctrl_r": "kCGEventFlagMaskControl",
    "ctrl_l": "kCGEventFlagMaskControl",
}
_HOTKEY_MODIFIER_FLAGS = {
    "command": "kCGEventFlagMaskCommand",
    "option": "kCGEventFlagMaskAlternate",
    "shift": "kCGEventFlagMaskShift",
    "control": "kCGEventFlagMaskControl",
}
_HOTKEY_RELEASE_POLL_SECONDS = 0.15

# 显式状态机：合法状态 + 允许的转移（from → {to}）。
# 偏离此表的转移在 _set_state 打 WARNING（但仍执行，不改行为），用于早一步暴露
# 状态/线程类 bug。processing → recording 在正确代码里不应发生（worker 串行，
# release 跑完置 idle 才会处理下一个 press）。
_STATES = {"idle", "recording", "processing", "error", "paused"}
_TRANSITIONS = {
    "idle":       {"recording", "processing", "paused", "error", "idle"},
    "recording":  {"processing", "paused", "error", "recording", "idle"},
    "processing": {"idle", "error", "paused", "processing"},
    "error":      {"idle", "paused", "error", "recording", "processing"},
    "paused":     {"idle", "recording", "processing", "error", "paused"},
}


class _SystemSleepWakeObserver(NSObject):
    """NSWorkspace 睡眠/唤醒通知中继，把通知回调到普通 Python 可调用对象。"""

    def initWithHandler_(self, handler):
        self = objc.super(_SystemSleepWakeObserver, self).init()
        if self is None:
            return None
        self._handler = handler
        return self

    def onSleep_(self, _notification):
        try:
            self._handler("sleep")
        except Exception:
            logging.getLogger(__name__).exception("处理系统睡眠通知异常")

    def onWake_(self, _notification):
        try:
            self._handler("wake")
        except Exception:
            logging.getLogger(__name__).exception("处理系统唤醒通知异常")

class _SignalPump(NSObject):
    """空操作定时器目标：让主线程定期回到 Python，以便及时处理待处理信号。

    PyObjC 的 Python 信号处理器在 NSApp.run() 阻塞期间不会主动触发；
    没有 tick 的话，kill 发的 SIGTERM 可能延迟数十秒才被处理。
    """

    def tick_(self, _sender):
        # 只写心跳。主线程卡在同步 C 调用时 NSTimer 不 fire，watchdog 靠心跳停滞判断。
        # 权限刷新不放这里：每秒检查会把未就绪的 event tap 反复拆再建。
        app = getattr(self, "_app_ref", None)
        if app is not None:
            try:
                app._main_thread_heartbeat = time.monotonic()
            except Exception:
                pass  # tick_ 是诊断辅助，异常不应影响 runloop


class _AppDelegate(NSObject):
    """NSApplication 委托：兜住退出、Dock 点击与 Dock 右键菜单。"""

    def applicationShouldTerminate_(self, sender):
        app = getattr(self, "_app_ref", None)
        if app is not None and app._is_running:
            app.shutdown()
        return AppKit.NSTerminateNow

    def applicationDockMenu_(self, sender):
        """用户在 Dock 图标上右键时，返回完整的控制菜单。"""
        app = getattr(self, "_app_ref", None)
        if app is not None and getattr(app, "status_bar", None) is not None:
            return app.status_bar.status_menu
        return None

    def applicationDidBecomeActive_(self, notification):
        """从系统设置回到 App 时静默刷新权限，不走每秒泵。"""
        app = getattr(self, "_app_ref", None)
        if app is not None and getattr(app, "_is_running", False):
            app.refresh_accessibility_permission_status()

    def applicationShouldHandleReopen_hasVisibleWindows_(self, sender, flag):
        """用户点击 Dock 图标时，唤起控制中心或向导窗口。"""
        app = getattr(self, "_app_ref", None)
        if app is not None:
            if not getattr(app.settings, "onboarding_completed", False):
                app.open_onboarding()
            else:
                app.open_dashboard()
        return True


_TerminationDelegate = _AppDelegate


class VoiceInputApp:
    """语音输入应用控制器"""

    def __init__(self):
        self._logger = logging.getLogger(__name__)
        self.settings = Settings.load()
        self.audio_archive = AudioArchive()
        self._sysref = None
        self._sysref_start_failed = False
        self._sysref_lock = threading.Lock()
        self._sysref_skip_segment = False
        self.pipeline: Pipeline = None
        self.listener: keyboard.Listener | None = None
        self.status_bar: StatusBarController | None = None
        self._is_running = False
        self._shutdown_lock = threading.Lock()
        self._state = "idle"
        self._last_result = "无"
        self._last_transcript = ""
        self._model_setup_required = False
        self._error_reset_timer: threading.Timer | None = None
        self._paused = False
        self._idle_release_timer: threading.Timer | None = None
        self._countdown_refresh_timer: threading.Timer | None = None
        self._idle_release_deadline: float | None = None
        self._backend_released = False
        self._pipeline_transitioning = False
        self._backend_warmup_thread: threading.Thread | None = None
        self._backend_warmup_lock = threading.Lock()
        self._current_trace: DictationTrace | None = None
        self._active_trace: DictationTrace | None = None
        self._active_trace_lock = threading.Lock()
        self._hotkey_capture_active = False
        self._hotkey_release_timer: threading.Timer | None = None
        self._dictation_queue: queue.Queue | None = None
        self._dictation_worker: threading.Thread | None = None
        self._worker_heartbeat: float = time.monotonic()
        self._worker_busy: bool = False
        self._watchdog_dumped: bool = False
        self._watchdog_thread: threading.Thread | None = None
        self._watchdog_stop = threading.Event()
        # 主线程 watchdog：心跳由信号泵 tick_ 更新，停滞超阈值即 runloop 冻结
        self._main_thread_heartbeat: float | None = None
        self._main_thread_dumped: bool = False
        self._main_thread_healthy_streak: int = 0
        self._sleep_wake_observer = None
        self._signal_pump: _SignalPump | None = None
        # 监听器的授权闸门缓存；权限 UI 始终使用 PermissionState，查询未知时保留上次闸门状态。
        self._accessibility_trusted: bool | None = None
        self._input_monitoring_trusted: bool | None = None
        self._permission_repair_alert_key = None
        self._microphone_capture_lock = threading.Lock()
        self._microphone_prepare_operation_lock = threading.Lock()
        self._microphone_capture_status = "not_checked"
        self._microphone_capture_detail = ""
        self._microphone_preparation_thread: threading.Thread | None = None
        self._last_microphone_permission_status: str | None = None
        self._overlay: RecordingOverlay | None = None
        self._capsule_generation: int = 0  # 单胶囊代次：每次按下自增，旧结果定时凭代次失效
        self._live_preview: LiveTranscriptionPreview | None = None
        self._model_download = ModelDownload()
        self._model_loader_thread = None
        self._settings_window: SettingsWindowController | None = None
        self._dashboard_window: DashboardWindowController | None = None
        self._stats_window: StatsWindowController | None = None
        self._audio_recording_window: AudioRecordingWindowController | None = None
        self._onboarding_window: OnboardingWindowController | None = None
        self._update_thread: threading.Thread | None = None
        self._perf_log_path = os.path.join(
            logs_dir(), "perf.jsonl",
        )

    def initialize(self) -> bool:
        """初始化应用"""
        self._logger.info(
            "应用初始化：model=%s language=%s backend=%s auto_release=%s",
            self.settings.current_model,
            self.settings.language,
            "mlx-audio",
            self.settings.auto_release_minutes,
        )
        print("\n🎙️  语音输入工具（菜单栏模式）")
        print("=" * 50)

        os.makedirs(self.settings.models_dir, exist_ok=True)
        if not self.settings.model_exists():
            print(f"❌ 模型文件不存在：{self.settings.get_model_path()}")
            self._model_setup_required = True


        ns_app = AppKit.NSApplication.sharedApplication()
        policy = (
            AppKit.NSApplicationActivationPolicyRegular
            if getattr(self.settings, "show_in_dock", True)
            else AppKit.NSApplicationActivationPolicyAccessory
        )
        ns_app.setActivationPolicy_(policy)
        self.status_bar = StatusBarController.alloc().initWithApp_(self)
        try:
            self._overlay = RecordingOverlay.alloc().init()
            self._overlay.setLevelProvider_(self._overlay_levels)
            self._overlay.setFollowMouse_(self.settings.overlay_follow_mouse)
            self._overlay.setCancelHandler_(self._cancel_from_overlay)
            self._overlay.setFinishHandler_(self._finish_from_overlay)
        except Exception:
            self._logger.exception("录音浮窗构建失败，将禁用")
            self._overlay = None

        self._refresh_status_bar_details()
        self._refresh_status_bar_dynamic_details()
        threading.Thread(
            target=self._prewarm_audio_devices,
            name="AudioDeviceWarmup",
            daemon=True,
        ).start()

        self.print_status_to_console()
        return True

    def print_status_to_console(self):
        """打印状态信息"""
        pipeline_status = self.pipeline.get_status() if self.pipeline else {}
        print(f"当前模型：{self.settings.current_model}")
        language_labels = {
            "auto": "自动识别（多语言）",
            "zh": "中文",
            "en": "English",
            "ja": "日本語",
            "ko": "한국어",
        }
        print(f"识别语言：{language_labels.get(self.settings.language, self.settings.language)}")
        print(f"中文脚本：{self.settings.chinese_script}")
        print(f"录音采样率：{self.settings.sample_rate}Hz")
        print("后端：MLX Audio")
        if pipeline_status:
            print(
                f"后端健康：{'正常' if pipeline_status.get('backend_healthy') else '异常'}"
                f" ({pipeline_status.get('backend_detail', '-')})"
            )

        if self.settings.audio_device_name:
            current_index = self.settings.get_audio_device_index()
            if current_index is not None:
                print(f"麦克风：{self.settings.audio_device_name} (索引：{current_index})")
            else:
                print(f"⚠️  未找到设备：{self.settings.audio_device_name}")
        else:
            print("麦克风：系统默认")

        print("\n可用模型:")
        for model in self.settings.list_available_models():
            marker = "●" if model == self.settings.current_model else " "
            print(f"  [{marker}] {model}")

        print("\n操作说明:")
        print("  • 按住 右 Command 键 - 开始录音")
        print("  • 松开 右 Command 键 - 转录并插入")
        print("  • 菜单栏图标 - 显示程序运行状态")
        print("  • Ctrl+C - 退出程序")
        print("=" * 50)

    def _run_on_main_thread(self, func):
        """将函数调度到主线程执行并返回结果，用于 PortAudio 流创建等线程敏感操作。"""
        if threading.current_thread() is threading.main_thread():
            return func()

        result = [None]
        exception = [None]
        event = threading.Event()

        def wrapper():
            try:
                result[0] = func()
            except Exception as e:
                exception[0] = e
            finally:
                event.set()

        AppHelper.callAfter(wrapper)
        if not event.wait(timeout=10.0):
            if not self._watchdog_dumped:  # 主线程 watchdog 已 dump 则跳过（避免重复）
                self._dump_all_thread_stacks("主线程调度超时")
            raise TimeoutError("主线程调度超时")
        if exception[0] is not None:
            raise exception[0]
        return result[0]

    def _dump_all_thread_stacks(self, reason: str) -> None:
        """主线程调度超时等卡死场景：dump 全线程 Python 栈到日志，定位主线程卡在哪个 C 调用。

        主线程冻结时卡在同步 C 调用（如 Pa_OpenStream），Python 栈顶即停留于进入该调用前
        的最后一行，足以坐实卡死位置。faulthandler 为标准库，函数内 import 避免影响启动。
        """
        import faulthandler
        import io
        buf = io.StringIO()
        faulthandler.dump_traceback(file=buf, all_threads=True)
        self._logger.error(
            "==== 全线程栈 dump：%s ====\n%s==== 栈 dump 结束 ====",
            reason,
            buf.getvalue(),
        )

    def _create_pipeline(self) -> bool:
        self._logger.info(
            "创建流水线：backend=%s model=%s language=%s device=%s",
            "mlx-audio",
            self.settings.current_model,
            self.settings.language,
            self.settings.audio_device_name or "default",
        )
        pipeline_config = PipelineConfig(
            audio=AudioConfig(
                sample_rate=self.settings.sample_rate,
                block_size=256,
                latency='low',
                device_name=self.settings.audio_device_name,
                max_recording_seconds=self.settings.max_recording_seconds,
            ),
            model_backend='mlx-audio',
            model_path=self.settings.get_model_path(),
            model_name=self.settings.current_model,
            language=self.settings.language,
        )

        pipeline_config.output.history_file = self.settings.history_file
        pipeline_config.output.verbose = self.settings.verbose
        pipeline_config.output.auto_paste = self.settings.auto_paste
        pipeline_config.output.chinese_script = self.settings.chinese_script
        pipeline_config.clipboard.paste_delay = self.settings.paste_delay
        pipeline_config.transcription_prompt = self.settings.get_transcription_prompt()
        pipeline_config.transcription_timeout = self.settings.transcription_timeout
        pipeline_config.use_vad = self.settings.use_vad
        pipeline_config.ref_cancel = self.settings.ref_cancel

        self.pipeline = Pipeline(pipeline_config)
        self.pipeline.audio_archive = self.audio_archive
        self.pipeline.before_transcribe = self._wait_for_backend_warmup
        self.pipeline.fetch_ref_audio = self._end_sysref_segment
        self.pipeline.trace = None
        self.pipeline.audio_source.trace = None
        self.pipeline.model_engine.trace = None
        loaded = self.pipeline.initialize()
        if loaded:
            self._ensure_sysref_running()
        if not loaded:
            failed_pipeline = self.pipeline
            self.pipeline = None
            try:
                failed_pipeline.shutdown()
            except Exception:
                self._logger.warning("清理失败的流水线失败", exc_info=True)
        return loaded

    def open_dashboard(self) -> None:
        if getattr(self, "_dashboard_window", None) is None:
            self._dashboard_window = DashboardWindowController.alloc().initWithApp_(self)
        self._dashboard_window.show()

    def open_settings(self) -> None:
        self.open_dashboard()

    def close_dashboard(self) -> None:
        dashboard = getattr(self, "_dashboard_window", None)
        if dashboard is not None:
            dashboard.close_(None)

    def load_model_async(self, name, force: bool = False):
        name = str(name or "").strip()
        if not name or name not in self.settings.list_available_models():
            self._logger.warning("忽略不存在的模型：%s", name)
            self._model_setup_required = True
            self._last_result = "错误：模型文件不存在"
            self._refresh_status_bar_details()
            return False
        if (
            not force
            and name == self.settings.current_model
            and self.pipeline is not None
            and self.pipeline.is_initialized
        ):
            return True
        if (self._pipeline_transitioning or self._worker_busy
                or self._state in {"recording", "processing"}):
            return False
        previous_model = self.settings.current_model
        self._pipeline_transitioning = True
        self._set_state("processing")

        def work():
            try:
                self.settings.current_model = name
                loaded = self._rebuild_pipeline()
                restored = False
                if not loaded and name != previous_model and self.settings.model_exists(previous_model):
                    self._logger.warning("模型加载失败，尝试恢复上一模型：%s", previous_model)
                    self.settings.current_model = previous_model
                    restored = self._rebuild_pipeline()
                if loaded:
                    self.settings.save()
                else:
                    self.settings.current_model = previous_model
                    self.settings.save()
                    if restored:
                        self._logger.info("已恢复上一模型：%s", previous_model)
                if not loaded and self._is_running:
                    AppHelper.callAfter(self.open_dashboard)
            except Exception:
                self._logger.exception("模型加载失败")
                self.settings.current_model = previous_model
                self.settings.save()
                self._model_setup_required = True
                self._set_state("error")
                if self._is_running:
                    AppHelper.callAfter(self.open_dashboard)
            finally:
                self._pipeline_transitioning = False
                self._refresh_status_bar_details()
        self._model_loader_thread = threading.Thread(target=work, name="ModelLoader", daemon=True)
        self._model_loader_thread.start()
        return True

    def download_recommended_model(self):
        if self.settings.model_exists(RECOMMENDED_MODEL):
            return self.load_model_async(RECOMMENDED_MODEL)
        def completed(success):
            if success:
                self._model_download.message = ""
            if success and self._is_running:
                AppHelper.callAfter(self.load_model_async, RECOMMENDED_MODEL)
            dashboard = getattr(self, "_dashboard_window", None)
            if dashboard is not None and self._is_running:
                AppHelper.callAfter(dashboard.refresh)
        started = self._model_download.start(
            self.settings.models_dir,
            completed,
            updated=self._model_download_updated,
        )
        return started

    def _model_download_updated(self):
        dashboard = getattr(self, "_dashboard_window", None)
        if dashboard is not None and self._is_running:
            AppHelper.callAfter(dashboard.refresh)

    def apply_app_settings(self, values: dict) -> None:
        """保存设置窗口中的应用级选项。"""
        if "update_check_enabled" in values:
            self.settings.update_check_enabled = bool(values["update_check_enabled"])
        if "show_in_dock" in values:
            new_val = bool(values["show_in_dock"])
            if new_val != getattr(self.settings, "show_in_dock", True):
                self.settings.show_in_dock = new_val
                app = AppKit.NSApplication.sharedApplication()
                if self.settings.show_in_dock:
                    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
                else:
                    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
        self.settings.__post_init__()
        self.settings.save()
        self._refresh_status_bar_details()

    def get_stats_text(self) -> str:
        summary = summarize_perf_records(load_perf_records(self._perf_log_path))
        return f"CmdTalk {APP_VERSION}\n\n{format_stats(summary)}"

    def get_perf_summary(self):
        """统计面板概览指标（含 p50/p95 与失败分类）。"""
        return summarize_perf_records(load_perf_records(self._perf_log_path))

    def get_perf_records(self, limit: int = 100) -> list[dict]:
        """最近的 perf 记录，新在前；供统计表格展示。"""
        records = load_perf_records(self._perf_log_path)
        records.reverse()
        if limit and limit > 0:
            records = records[:limit]
        return records

    def get_perf_detail(self, record: dict) -> dict:
        """单次听写详情：格式化文本 + 音频可用性，供详情区与按钮使用。"""
        record = record if isinstance(record, dict) else {}
        recording_id = record.get("recording_id")
        has_audio = False
        if recording_id:
            try:
                has_audio = self.audio_archive.get_recording(recording_id) is not None
            except Exception:
                has_audio = False
        trace_id = record.get("trace_id")
        if not has_audio and trace_id:
            # 旧 perf 记录没有 recording_id；归档元数据一直带 trace_id，
            # 回退按 trace 匹配，让最近的旧听写也能打开对应音频。
            try:
                for entry in self.audio_archive.list_recent():
                    if entry.get("trace_id") == trace_id:
                        recording_id = entry.get("recording_id") or recording_id
                        has_audio = True
                        break
            except Exception:
                pass
        log_lines = read_trace_log_lines(trace_id) if trace_id else []
        text = format_perf_detail(record, log_lines=log_lines, has_audio=has_audio)
        return {"text": text, "recording_id": recording_id, "has_audio": has_audio}

    def show_stats(self) -> None:
        if self._stats_window is None:
            self._stats_window = StatsWindowController.alloc().initWithApp_(self)
        self._stats_window.show()

    def get_recent_audio_records(self) -> list[dict]:
        return self.audio_archive.list_recent()

    def show_audio_recording(self, recording_id: str) -> None:
        record = self.audio_archive.get_recording(recording_id)
        if self._audio_recording_window is None:
            self._audio_recording_window = AudioRecordingWindowController.alloc().initWithApp_(self)
        self._audio_recording_window.show_recording(record)

    def open_onboarding(self) -> None:
        self.open_dashboard()
        self._onboarding_window = self._dashboard_window

    def show_onboarding_if_needed(self) -> None:
        self._check_accessibility_permission()
        permissions = self.get_permission_status()
        required_granted = all(
            permissions.get(key) in (True, "granted")
            for key in ("microphone", "accessibility")
        )
        if (not self.settings.onboarding_completed or not self.settings.model_exists()
                or not required_granted):
            self.open_onboarding()

    def _check_for_updates_if_due(self) -> None:
        """每天最多自动检查一次；自动检查不打扰用户显示“已最新”。"""
        if not self.settings.update_check_enabled:
            return
        try:
            last_checked = datetime.fromisoformat(self.settings.last_update_check_at).timestamp()
        except (TypeError, ValueError, OverflowError):
            last_checked = 0.0
        if time.time() - last_checked < _UPDATE_CHECK_INTERVAL_SECONDS:
            return
        self.settings.last_update_check_at = datetime.now().isoformat(timespec="seconds")
        self.settings.save()
        self.check_for_updates(silent=True)

    def check_for_updates(self, silent: bool = False) -> None:
        """后台检查 GitHub Release；用户确认后下载并安装。"""
        self._logger.info("开始检查更新：current=%s", APP_VERSION)

        def worker():
            try:
                release = fetch_latest_release(UPDATE_API_URL)
                newer = is_newer(APP_VERSION, release)
                AppHelper.callAfter(self._show_update_result, release, newer, "", silent)
            except Exception as exc:
                self._logger.info("检查更新失败：%s", exc)
                AppHelper.callAfter(self._show_update_result, None, False, str(exc), silent)

        threading.Thread(target=worker, name="UpdateChecker", daemon=True).start()

    def _show_update_result(self, release, newer: bool, error: str, silent: bool = False):
        if error:
            if silent:
                return
            self._show_simple_alert("检查更新失败", f"暂时无法连接 GitHub Releases。\n\n{error}")
            return
        if release is None:
            if silent:
                return
            self._show_simple_alert("检查更新失败", "GitHub 没有返回可用版本信息。")
            return
        if not newer:
            if silent:
                return
            self._show_simple_alert("已是最新版本", f"当前版本：{APP_VERSION}\n最新发布：{release.tag_name}")
            return

        asset = find_macos_asset(release)
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(f"发现新版本 {release.tag_name}")
        alert.setInformativeText_(f"当前版本：{APP_VERSION}\n{release.name}")
        if asset is None:
            alert.addButtonWithTitle_("打开下载页")
            alert.addButtonWithTitle_("稍后")
            should_open = alert.runModal() == AppKit.NSAlertFirstButtonReturn
        else:
            alert.addButtonWithTitle_("下载并安装")
            alert.addButtonWithTitle_("打开下载页")
            alert.addButtonWithTitle_("稍后")
            response = alert.runModal()
            if response == AppKit.NSAlertFirstButtonReturn:
                self._download_update(release)
                return
            should_open = response == AppKit.NSAlertSecondButtonReturn
        if should_open and release.html_url:
            import webbrowser
            webbrowser.open(release.html_url)

    def _download_update(self, release) -> None:
        if self._update_thread is not None and self._update_thread.is_alive():
            self._show_simple_alert("更新正在下载", "请稍候，当前已经有一个更新任务在进行。")
            return

        if not is_standalone_bundle():
            # alias App 的 executable 指向源码/构建目录；让它走自动替换会
            # 破坏开发环境，也无法保证新旧 bundle 的签名连续性。
            self._show_simple_alert(
                "当前版本不支持自动安装",
                "自动更新仅在 standalone 分发包中可用，请打开正式安装的 App。",
            )
            return

        def worker():
            staged_app = ""
            updates_root = os.path.join(runtime_root(), "updates")
            try:
                current_executable = app_executable()
                if not current_executable:
                    raise RuntimeError("当前运行环境找不到可用的 App executable")
                # .../CmdTalk.app/Contents/MacOS/CmdTalk
                current_app = os.path.abspath(
                    os.path.dirname(os.path.dirname(os.path.dirname(current_executable)))
                )
                if os.path.basename(current_app) != "CmdTalk.app":
                    raise RuntimeError("当前 App bundle 路径无效")

                # 固定更新签名连续性：Developer ID 安装要求同 Team ID；早期
                # ad hoc 包则只接受 ad hoc 更新。helper 退出前会再次验证，防止
                # staged 文件在下载完成后被替换造成 TOCTOU 绕过。
                current_signature = read_code_signature(current_app)
                signature_policy = {
                    "trusted_team_id": current_signature.team_identifier or None,
                    "require_developer_id": bool(current_signature.team_identifier),
                    "require_adhoc": bool(current_signature.adhoc),
                }
                helper = update_helper_path()
                if not helper:
                    raise RuntimeError("当前运行环境找不到可用的更新 helper")
                staged_app = stage_release_app(
                    release,
                    updates_root,
                    **signature_policy,
                )
                AppHelper.callAfter(self._confirm_install_update, current_app, staged_app, helper)
            except Exception as exc:
                if staged_app:
                    cleanup_staged_app(staged_app, updates_root)
                self._logger.info("下载更新失败：%s", exc)
                AppHelper.callAfter(
                    self._show_simple_alert,
                    "下载更新失败",
                    str(exc),
                )

        self._update_thread = threading.Thread(target=worker, name="UpdateDownloader", daemon=True)
        self._update_thread.start()

    def _confirm_install_update(self, current_app: str, staged_app: str, helper: str) -> None:
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_("更新包已准备好")
        alert.setInformativeText_("安装更新会关闭并重新打开 CmdTalk。旧版本会保留为 .previous 备份。")
        alert.addButtonWithTitle_("现在安装")
        alert.addButtonWithTitle_("取消")
        if alert.runModal() != AppKit.NSAlertFirstButtonReturn:
            cleanup_staged_app(staged_app, os.path.dirname(staged_app))
            return
        try:
            launch_update_helper(helper, current_app, staged_app)
            self.shutdown()
        except Exception as exc:
            cleanup_staged_app(staged_app, os.path.dirname(staged_app))
            self._logger.exception("启动更新 helper 失败")
            self._show_simple_alert("安装更新失败", str(exc))

    def _show_simple_alert(self, title: str, message: str) -> None:
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(title)
        alert.setInformativeText_(message)
        alert.addButtonWithTitle_("好")
        alert.runModal()

    def _prewarm_audio_devices(self):
        if self.pipeline is None:
            return
        try:
            self._logger.info("预热音频设备列表")
            _ = self.pipeline.audio_source.available_devices
        except Exception as e:
            self._logger.warning("预热音频设备列表失败：%s", e)

    def _start_backend_warmup(self):
        if self.pipeline is None or self.pipeline.model_engine.is_loaded:
            return

        with self._backend_warmup_lock:
            thread = self._backend_warmup_thread
            if thread is not None and thread.is_alive():
                return

            trace = self._current_trace

            def worker():
                try:
                    self._logger.info(
                        "%s 后台唤醒后端开始",
                        trace.prefix("backend_warmup") if trace else "[backend_warmup]",
                    )
                    self._ensure_backend_ready()
                    self._logger.info(
                        "%s 后台唤醒后端完成：loaded=%s recording=%s",
                        trace.prefix("backend_warmup") if trace else "[backend_warmup]",
                        self.pipeline.model_engine.is_loaded if self.pipeline else None,
                        self.pipeline.is_recording if self.pipeline else None,
                    )
                finally:
                    with self._backend_warmup_lock:
                        if self._backend_warmup_thread is threading.current_thread():
                            self._backend_warmup_thread = None

            self._backend_warmup_thread = threading.Thread(
                target=worker,
                name="BackendWarmup",
                daemon=True,
            )
            self._backend_warmup_thread.start()

    def _wait_for_backend_warmup(self, timeout: float = 15.0):
        with self._backend_warmup_lock:
            thread = self._backend_warmup_thread

        if thread is None or not thread.is_alive():
            return

        thread.join(timeout=timeout)

    def _rebuild_pipeline(self) -> bool:
        if self.pipeline and self.pipeline.is_recording:
            print("❌ 录音中无法切换该配置")
            return False

        if not self.settings.model_exists():
            print(f"❌ 模型文件不存在：{self.settings.get_model_path()}")
            self._model_setup_required = True
            self._last_result = "错误：模型文件不存在"
            self._set_state("error")
            self._refresh_status_bar_details()
            return False

        self._cancel_error_reset_timer()
        self._cancel_idle_release_timer()

        with self._microphone_prepare_operation_lock:
            if self.pipeline:
                self.pipeline.shutdown()
                self.pipeline = None
        with self._microphone_capture_lock:
            self._microphone_capture_status = "not_checked"
            self._microphone_capture_detail = ""

        if not self._create_pipeline():
            self._model_setup_required = True
            self._last_result = "错误：转写引擎重启失败"
            self._set_state("error")
            self._refresh_status_bar_details()
            return False

        if not self._is_running:
            self.pipeline.shutdown()
            return False
        self._backend_released = False
        self._model_setup_required = False
        # 只有 TCC 明确报告麦克风已允许，才打开 PortAudio 输入流。
        # 保留启动预热以保护首词延迟；未授权时绝不尝试打开设备。
        if self._has_microphone_permission():
            self._last_microphone_permission_status = "granted"
            self._prepare_microphone_capture(self.pipeline, allow_transition=True)
        else:
            microphone = self.get_permission_details()["microphone"]
            self._last_microphone_permission_status = microphone.status
            self._set_microphone_capture_permission_gate(microphone)
        self._set_state("paused" if self._paused else "idle")
        self._refresh_status_bar_details()
        self._refresh_status_bar_dynamic_details()
        self._schedule_idle_release_timer()
        return True

    def _get_available_microphones(self):
        devices = [{
            "title": "系统默认",
            "value": "__default__",
            "selected": self.settings.audio_device_name is None
        }]
        if self.pipeline is None:
            return devices

        for dev in self.pipeline.audio_source.available_devices:
            name = dev['name']
            devices.append({
                "title": name,
                "value": name,
                "selected": name == self.settings.audio_device_name
            })
        return devices

    def _get_model_options(self):
        current = self.settings.current_model
        return [
            {"title": model, "value": model, "selected": model == current}
            for model in self.settings.list_available_models()
        ]

    def _get_language_options(self):
        labels = {
            "zh": "中文",
            "en": "English",
            "ja": "日本語",
            "ko": "한국어",
            "auto": "自动识别（多语言）",
        }
        return [
            {"title": label, "value": code, "selected": code == self.settings.language}
            for code, label in labels.items()
        ]

    def _get_chinese_script_options(self):
        labels = {
            "simplified": "简体",
            "traditional": "繁体",
            "auto": "自动",
        }
        return [
            {"title": label, "value": code, "selected": code == self.settings.chinese_script}
            for code, label in labels.items()
        ]

    def _set_state(self, state: str):
        """切换状态。胶囊可见性由 _capsule_* 方法单独管理，见 _capsule_show_recording 等。"""
        prev = self._state
        if state not in _STATES:
            self._logger.warning("未知状态被拒绝：%s（当前保持 %s）", state, prev)
            return
        if state not in _TRANSITIONS.get(prev, set()):
            trace_id = self._current_trace.trace_id if self._current_trace else "-"
            self._logger.warning(
                "非法状态转移：%s → %s（不在转移表内）trace=%s",
                prev, state, trace_id,
            )
        self._state = state
        self._logger.info("状态切换：%s → %s", prev, state)
        self._cancel_error_reset_timer()
        if self.status_bar is not None:
            AppHelper.callAfter(self.status_bar.setState_, state)
        if state == "error":
            self._schedule_error_reset()

    def _capsule_show_recording(self):
        """单胶囊状态机：录音中。generation+1 让旧结果定时失效，新 show 无条件接管。"""
        if self._overlay is None or not self.settings.show_overlay:
            return
        self._capsule_generation += 1
        set_generation = getattr(self._overlay, "setPreviewGeneration_", None)
        if callable(set_generation):
            AppHelper.callAfter(set_generation, self._capsule_generation)
        AppHelper.callAfter(self._overlay.show)

    def _on_live_preview_text(self, text: str, generation: int) -> None:
        if (
            self._overlay is None
            or not self.settings.show_overlay
            or generation != self._capsule_generation
            or self._state not in {"recording", "processing"}
        ):
            return
        AppHelper.callAfter(self._overlay.setPreviewText_, text, generation)

    def _start_live_preview(self) -> None:
        """Decode completed phrases provisionally; final full-clip decode stays unchanged."""
        if self.pipeline is None or self._overlay is None or not self.settings.show_overlay:
            return
        generation = self._capsule_generation
        reference_audio_provider = None
        if getattr(self.settings, "ref_cancel", False):
            with self._sysref_lock:
                cap = self._sysref
                reference_ready = (
                    cap is not None
                    and cap.active
                    and not self._sysref_skip_segment
                )
            if reference_ready:
                reference_audio_provider = self._get_live_sysref_reference
            else:
                # Headphones do not create speaker bleed.  Other sysref
                # failures must keep the preview closed instead of decoding
                # uncancelled speaker audio.
                try:
                    from core.sysref import default_output_device_name, is_headphone_output

                    headphones = is_headphone_output(default_output_device_name())
                except Exception:
                    headphones = False
                if not headphones:
                    self._on_live_preview_text(
                        "系统参考音频暂不可用，松键后显示结果", generation,
                    )
                    return
        audio_source = getattr(self.pipeline, "audio_source", None)
        model_engine = getattr(self.pipeline, "model_engine", None)
        processor = getattr(self.pipeline, "processor", None)
        if not all((audio_source, model_engine, processor)) or not callable(
            getattr(audio_source, "get_buffer_from", None)
        ):
            return
        preview = LiveTranscriptionPreview(
            audio_source=audio_source,
            model_engine=model_engine,
            processor=processor,
            sample_rate=self.settings.sample_rate,
            on_text=lambda text: self._on_live_preview_text(text, generation),
            on_error=lambda message: self._on_live_preview_text(message, generation),
            reference_audio_provider=reference_audio_provider,
        )
        self._live_preview = preview
        preview.start()

    def _get_live_sysref_reference(
        self, mic_sample_offset: int, max_samples: int,
    ):
        """Return a read-only sysref tail for the current uncommitted mic phrase."""
        with self._sysref_lock:
            cap = self._sysref
            if cap is None or self._sysref_skip_segment or not cap.active:
                return None
            return cap.get_segment_snapshot_from_mic_offset(
                mic_sample_offset,
                max_samples=max_samples,
            )

    def _stop_live_preview(self, *, publish_pending: bool = False) -> None:
        preview = getattr(self, "_live_preview", None)
        self._live_preview = None
        if preview is not None:
            preview.stop(timeout=1.0, publish_pending=publish_pending)

    def _finish_from_overlay(self) -> None:
        """The pill check button finishes the take like releasing the hotkey."""
        trace = self._take_active_trace()
        if trace is None or self._dictation_queue is None:
            return
        trace.mark_released()
        self._dictation_queue.put(("release", trace))

    def _cancel_from_overlay(self) -> None:
        """The pill close button discards the active take."""
        trace = self._take_active_trace()
        if trace is None or self._dictation_queue is None:
            return
        trace.mark_released()
        self._dictation_queue.put(("cancel", trace))

    def _capsule_show_busy(self):
        """单胶囊状态机：识别中，常驻直到结果到达。generation 不变，仍是本次录音。"""
        if self._overlay is None or not self.settings.show_overlay:
            return
        show_processing = getattr(self._overlay, "show_processing", None)
        if callable(show_processing):
            AppHelper.callAfter(
                show_processing, "正在识别…", self._capsule_generation,
            )
        else:
            AppHelper.callAfter(
                self._overlay.show_status,
                "正在识别…", None, self._capsule_generation,
            )

    def _capsule_show_result(self, message):
        """单胶囊状态机：结果提示 1 秒后自动熄灭。generation 快照随调用带入 overlay，
        旧结果定时到点时 generation 已变，直接丢弃，不存在误杀。"""
        if self._overlay is None or not self.settings.show_overlay:
            return
        AppHelper.callAfter(self._overlay.show_status, message, 1.0, self._capsule_generation)

    def _capsule_show_final_result(self, message):
        """Keep final dictation feedback in the expanded pill instead of flashing a blank compact bar."""
        if self._overlay is None or not self.settings.show_overlay:
            return
        show_result = getattr(self._overlay, "show_result_status", None)
        if callable(show_result):
            AppHelper.callAfter(
                show_result, message, 1.3, self._capsule_generation,
            )
        else:
            self._capsule_show_result(message)

    def _capsule_hide(self):
        if self._overlay is None:
            return
        AppHelper.callAfter(self._overlay.hide)

    def _refresh_status_bar_details(self):
        if self.status_bar is None:
            return

        if self.pipeline is None:
            backend_text = "等待模型"
        else:
            status = self.pipeline.get_status()
            backend_text = status.get('backend', '-') or '-'
            backend_detail = status.get('backend_detail', '')
            if self._backend_released:
                backend_detail = "已释放"
            if backend_detail:
                backend_text = f"{backend_text} / {backend_detail}"

        AppHelper.callAfter(self.status_bar.setModelName_, self.settings.current_model)
        AppHelper.callAfter(self.status_bar.setBackendStatus_, backend_text)
        AppHelper.callAfter(self.status_bar.setLastResult_, self._truncate_menu_text(getattr(self, "_last_transcript", "") or "无"))
        AppHelper.callAfter(self.status_bar.setPaused_, self._paused)
        AppHelper.callAfter(
            self.status_bar.setReleaseBackendEnabled_,
            bool(self.pipeline is not None and not self._backend_released),
        )
        AppHelper.callAfter(self.status_bar.setAutoReleaseMinutes_, self.settings.auto_release_minutes)
        AppHelper.callAfter(self.status_bar.setAutoReleaseCountdown_, self._get_auto_release_countdown_text())
        AppHelper.callAfter(self.status_bar.setAutoPaste_, self.settings.auto_paste)
        AppHelper.callAfter(self.status_bar.setLoginAtStartup_, login_item.is_enabled())
        if hasattr(self.status_bar, "setShowInDock_"):
            AppHelper.callAfter(self.status_bar.setShowInDock_, getattr(self.settings, "show_in_dock", True))
        AppHelper.callAfter(self.status_bar.setVad_, self.settings.use_vad)
        AppHelper.callAfter(self.status_bar.setOverlay_, self.settings.show_overlay)
        AppHelper.callAfter(self.status_bar.setOverlayFollowMouse_, self.settings.overlay_follow_mouse)
        if hasattr(self.status_bar, "setRefCancel_"):
            AppHelper.callAfter(self.status_bar.setRefCancel_, self.settings.ref_cancel)
        AppHelper.callAfter(self.status_bar.setChineseScriptOptions_, self._get_chinese_script_options())

    def _refresh_status_bar_dynamic_details(self):
        if self.status_bar is None:
            return

        AppHelper.callAfter(self.status_bar.setModelOptions_, self._get_model_options())
        AppHelper.callAfter(self.status_bar.setMicOptions_, self._get_available_microphones())
        AppHelper.callAfter(self.status_bar.setLanguageOptions_, self._get_language_options())
        AppHelper.callAfter(self.status_bar.setHistoryItems_, self.get_recent_history())
        AppHelper.callAfter(self.status_bar.setHotkeyOptions_, self._get_hotkey_options())

    def _refresh_status_bar_countdown(self):
        if self.status_bar is None:
            return
        AppHelper.callAfter(self.status_bar.setAutoReleaseCountdown_, self._get_auto_release_countdown_text())

    def _truncate_menu_text(self, text: str, max_length: int = 28) -> str:
        text = text.strip() if text else "无"
        if len(text) <= max_length:
            return text
        return text[: max_length - 1] + "…"

    def truncate_menu_text(self, text: str, max_length: int = 28) -> str:
        return self._truncate_menu_text(text, max_length)

    def _permissions(self):
        manager = getattr(self, "_permission_manager", None)
        if manager is None:
            manager = PermissionManager(self.refresh_accessibility_permission_status)
            self._permission_manager = manager
        return manager

    def get_permission_details(self) -> dict[str, PermissionState]:
        return self._permissions().refresh()

    def get_required_permission_issue(
        self, states: dict[str, PermissionState] | None = None
    ) -> str | None:
        states = states or self.get_permission_details()
        statuses = {states[key].status for key in ("microphone", "accessibility")}
        if "unknown" in statuses:
            return "无法确认必需权限状态"
        if "waiting" in statuses:
            return "等待系统授权"
        if "restricted" in statuses:
            return "系统限制了必需权限"
        if "denied" in statuses:
            return "必需权限已拒绝，请打开设置"
        if "needed" in statuses:
            return "还需要允许下方系统权限"
        return None

    def get_microphone_capture_readiness(self) -> dict[str, str | bool]:
        """音频设备打开结果，与 macOS 麦克风授权状态分开报告。"""
        with self._microphone_capture_lock:
            return {
                "status": self._microphone_capture_status,
                "detail": self._microphone_capture_detail,
                "ready": self._microphone_capture_status == "ready",
            }

    def _set_microphone_capture_readiness(self, status: str, detail: str = "") -> None:
        with self._microphone_capture_lock:
            self._microphone_capture_status = status
            self._microphone_capture_detail = detail

    def _set_microphone_capture_permission_gate(self, permission: PermissionState) -> None:
        status = {
            "unknown": "permission_unknown",
            "waiting": "permission_pending",
        }.get(permission.status, "blocked")
        self._set_microphone_capture_readiness(status, permission.status)

    def _prepare_microphone_capture(self, pipeline=None, *, allow_transition: bool = False) -> bool:
        """打开输入流；所有进入此方法的路径都先通过 TCC 麦克风授权闸门。"""
        with self._microphone_prepare_operation_lock:
            pipeline = pipeline or self.pipeline
            if pipeline is None or pipeline is not self.pipeline:
                return False
            if self._pipeline_transitioning and not allow_transition:
                self._set_microphone_capture_readiness("not_checked", "流水线正在切换")
                return False

            if not self._has_microphone_permission():
                permission = self.get_permission_details()["microphone"]
                self._set_microphone_capture_permission_gate(permission)
                return False

            self._set_microphone_capture_readiness("preparing")
            try:
                ready = bool(pipeline.audio_source.start(self.settings.audio_device_name))
            except Exception as exc:
                self._logger.warning("麦克风输入流准备失败：%s", exc, exc_info=True)
                ready = False
            if ready:
                if not self._has_microphone_permission():
                    permission_after_open = self.get_permission_details()["microphone"]
                    if permission_after_open.status in {"needed", "denied", "restricted"}:
                        pipeline.audio_source.stop()
                        self._logger.warning(
                            "打开麦克风流后授权状态变为 %s，已释放输入流",
                            permission_after_open.status,
                        )
                    else:
                        self._logger.warning(
                            "打开麦克风流后的授权状态无法确认：%s；本次不开始录音",
                            permission_after_open.status,
                        )
                    self._set_microphone_capture_permission_gate(permission_after_open)
                    return False
                self._set_microphone_capture_readiness("ready")
                self._logger.info("麦克风输入流已准备：permission=granted")
            else:
                self._set_microphone_capture_readiness("unavailable", "音频输入设备无法打开")
                self._logger.warning("麦克风已授权，但音频输入流未能打开")
            return ready

    def _schedule_microphone_capture_preparation(self) -> None:
        """用户在系统设置授予麦克风后，后台恢复首词预热。"""
        pipeline = self.pipeline
        if not self._is_running or pipeline is None or self._pipeline_transitioning:
            return
        permission = self._permissions().refresh()["microphone"]
        if not permission.granted:
            self._set_microphone_capture_permission_gate(permission)
            return

        with self._microphone_capture_lock:
            if (pipeline is not self.pipeline or self._pipeline_transitioning
                    or self._microphone_capture_status in {"ready", "preparing"}):
                return
            thread = self._microphone_preparation_thread
            if thread is not None and thread.is_alive():
                return

            def prepare():
                try:
                    self._prepare_microphone_capture(pipeline)
                finally:
                    with self._microphone_capture_lock:
                        if self._microphone_preparation_thread is threading.current_thread():
                            self._microphone_preparation_thread = None

            self._microphone_capture_status = "preparing"
            self._microphone_capture_detail = ""
            thread = threading.Thread(target=prepare, name="MicrophonePrewarm", daemon=True)
            self._microphone_preparation_thread = thread
            thread.start()

    def _schedule_unauthorized_microphone_close(self, pipeline) -> None:
        """TCC 授权被撤销后后台释放空闲输入流，不阻塞 AppKit 主线程。"""
        def close_if_still_unauthorized():
            with self._microphone_prepare_operation_lock:
                if pipeline is not self.pipeline or pipeline.is_recording:
                    return
                permission = self._permissions().refresh()["microphone"]
                if permission.status not in {"needed", "denied", "restricted"}:
                    return
                pipeline.audio_source.stop()

        threading.Thread(
            target=close_if_still_unauthorized,
            name="MicrophonePermissionClose",
            daemon=True,
        ).start()

    def _has_accessibility_permission(self, prompt=False):
        return self._permissions()._has_accessibility_permission(prompt=prompt)

    def _set_accessibility_permission_status(self, status: str):
        if self.status_bar is None:
            return
        # 权限检查发生在主线程（启动、菜单回调、NSTimer tick）。这里直接更新，
        # 避免 callAfter 排队造成菜单短暂显示旧的“已允许”状态。
        if threading.current_thread() is threading.main_thread():
            self.status_bar.setAccessibilityPermission_(str(status))
        else:
            AppHelper.callAfter(self.status_bar.setAccessibilityPermission_, str(status))

    def _set_input_monitoring_permission_status(self, status: str):
        if self.status_bar is None:
            return
        if threading.current_thread() is threading.main_thread():
            self.status_bar.setInputMonitoringPermission_(str(status))
        else:
            AppHelper.callAfter(self.status_bar.setInputMonitoringPermission_, str(status))

    def _has_input_monitoring_permission(self, prompt=False):
        return self._permissions()._has_input_monitoring_permission(prompt=prompt)


    def _has_microphone_permission(self):
        return self._permissions()._has_microphone_permission()

    def _request_microphone_permission(self) -> PermissionRequestEffect:
        return self._permissions()._request_microphone_permission()

    def _open_input_monitoring_settings(self):
        return self._permissions()._open_input_monitoring_settings()

    def _open_microphone_settings(self):
        return self._permissions()._open_microphone_settings()

    def _open_accessibility_settings(self):
        return self._permissions()._open_accessibility_settings()

    def get_permission_status(self) -> dict[str, str]:
        """返回原始授权状态；调用方不能把 denied/unknown/needed 折叠成布尔值。"""
        return {key: state.status for key, state in self.get_permission_details().items()}

    def request_permission(self, permission: str) -> PermissionRequestResult:
        result = self._permissions().request(str(permission or ""))
        self._present_permission_request_result(result)
        return result

    def _present_permission_request_result(self, result: PermissionRequestResult) -> None:
        """Send the same permission outcome to the menu and permission window."""
        status_bar = getattr(self, "status_bar", None)
        present_in_status_bar = getattr(status_bar, "show_permission_request_result", None)
        if callable(present_in_status_bar):
            present_in_status_bar(result)

        dashboard = getattr(self, "_dashboard_window", None)
        present_in_dashboard = getattr(dashboard, "show_permission_request_result", None)
        if callable(present_in_dashboard):
            present_in_dashboard(result)

    def check_input_monitoring_permission(self) -> PermissionRequestResult:
        """菜单与权限页使用相同的请求入口。"""
        return self.request_permission("input_monitoring")

    def _keyboard_listener_is_healthy(self) -> bool:
        """判断 pynput 监听器是否真的建立了 event tap，而不只是线程存活。"""
        listener = getattr(self, "listener", None)
        if listener is None:
            return False
        try:
            if not listener.is_alive():
                return False
        except Exception:
            return False
        if getattr(listener, "IS_TRUSTED", True) is False:
            return False
        # Fake listener/test double 不一定有 _loop；真实 pynput listener 有该字段。
        if hasattr(listener, "_loop") and getattr(listener, "_loop", None) is None:
            return False
        return True

    def _current_app_bundle_path(self) -> str:
        executable = app_executable()
        if executable:
            # .../CmdTalk.app/Contents/MacOS/CmdTalk
            return os.path.dirname(os.path.dirname(os.path.dirname(executable)))
        return "当前正在运行的 CmdTalk.app"

    def _show_permission_repair_guidance(self) -> None:
        """记录权限异常，由常驻欢迎页展示，不再弹出一次性对话框。"""
        if not getattr(self, "_is_running", False):
            return

        missing = []
        accessibility = self.get_permission_details()["accessibility"]
        accessibility_trusted = accessibility.granted
        listener_exists = getattr(self, "listener", None) is not None
        listener_healthy = self._keyboard_listener_is_healthy() if listener_exists else True

        if accessibility.status == "unknown":
            missing.append("辅助功能权限状态无法确认")
        elif not accessibility_trusted:
            missing.append("辅助功能权限")
        # 当前 macOS 在辅助功能已授权时可以让 pynput 的 event tap 工作；
        # 单独的输入监控未授权只有在它同时造成监听器异常时才需要弹出修复指引。
        if accessibility_trusted and listener_exists and not listener_healthy:
            missing.append("全局键盘监听器")

        if not missing:
            self._permission_repair_alert_key = None
            return

        alert_key = tuple(missing)
        if alert_key == self._permission_repair_alert_key:
            return
        self._permission_repair_alert_key = alert_key
        self._logger.info(
            "权限状态待处理：%s；由常驻欢迎页显示，当前不弹出一次性对话框",
            "、".join(missing),
        )
        onboarding = getattr(self, "_onboarding_window", None)
        if onboarding is not None:
            onboarding.update_permission_status(self.get_permission_details())

    def _stop_keyboard_listener(self):
        previous = self.listener
        self.listener = None
        if previous is None:
            return
        try:
            previous.stop()
            previous.join(timeout=1.0)
        except Exception:
            self._logger.exception("停止全局热键监听器失败")

    def _restart_keyboard_listener(self):
        """重建 pynput 监听器。

        pynput 在启动时没有辅助功能权限时会创建一个无法收到事件的 event tap；
        用户稍后在系统设置里授权后，旧 tap 不会可靠地恢复，必须新建监听器。
        输入监控状态单独展示和请求；在当前 macOS 上，辅助功能授权已经足以
        让这个 listen-only event tap 工作。
        """
        if not getattr(self, "_accessibility_trusted", False):
            self._logger.info(
                "全局热键监听器暂不启动：accessibility=%s input_monitoring=%s",
                getattr(self, "_accessibility_trusted", None),
                getattr(self, "_input_monitoring_trusted", None),
            )
            return
        if not getattr(self, "_input_monitoring_trusted", False):
            self._logger.info(
                "输入监控尚未单独授权：当前监听由辅助功能权限提供"
            )

        self._stop_keyboard_listener()

        self.listener = _new_keyboard_listener(
            on_press=self._on_press,
            on_release=self._on_release,
        )
        self.listener.start()
        try:
            # 等待 pynput 完成 CGEventTap 初始化，再记录真实状态；仅看
            # Thread.is_alive() 只能说明线程存在，不能说明 event tap 已建立。
            self.listener.wait()
        except Exception:
            self._logger.exception("等待全局热键监听器就绪失败")
        self._logger.info(
            "全局热键监听器已启动：target=%s trusted=%s listener_trusted=%s running=%s alive=%s event_tap=%s",
            getattr(getattr(self, "settings", None), "hotkey", "?"),
            self._accessibility_trusted,
            getattr(self.listener, "IS_TRUSTED", None),
            getattr(self.listener, "running", None),
            self.listener.is_alive(),
            getattr(self.listener, "_loop", None) is not None,
        )

    def _check_accessibility_permission(self, *, trusted=None) -> bool:
        """更新系统权限状态，并单独协调依赖辅助功能权限的监听器。"""
        states = self._permissions().refresh()
        accessibility_state = states["accessibility"]
        input_monitoring_state = states["input_monitoring"]
        previous_accessibility_trusted = getattr(self, "_accessibility_trusted", None)
        accessibility_probe = (
            bool(trusted)
            if trusted is not None
            else self._has_accessibility_permission(prompt=False)
        )
        input_monitoring_probe = self._has_input_monitoring_permission(prompt=False)

        if accessibility_state.status == "unknown":
            accessibility_trusted = previous_accessibility_trusted
        else:
            accessibility_trusted = accessibility_probe

        input_monitoring_trusted = (
            input_monitoring_probe
            if input_monitoring_state.status != "unknown"
            else getattr(self, "_input_monitoring_trusted", None)
        )

        self._accessibility_trusted = accessibility_trusted
        self._input_monitoring_trusted = input_monitoring_trusted
        self._set_accessibility_permission_status(accessibility_state.status)
        self._set_input_monitoring_permission_status(input_monitoring_state.status)

        # 授权发生在 App 已经运行之后：重新创建 event tap，避免旧监听器仍停留
        # 在“未受信任”状态。启动阶段 listener 尚未创建，不会重复启动。
        if (
            accessibility_trusted
            and getattr(self, "_is_running", False)
            and (
                getattr(self, "listener", None) is None
                or not previous_accessibility_trusted
                or not self._keyboard_listener_is_healthy()
            )
        ):
            self._restart_keyboard_listener()
        elif (accessibility_state.status in {"needed", "denied", "restricted"}
              and not accessibility_trusted
              and getattr(self, "listener", None) is not None):
            self._stop_keyboard_listener()

        if getattr(self, "_is_running", False) and getattr(self, "listener", None) is not None:
            self._show_permission_repair_guidance()

        return bool(accessibility_trusted)

    def _print_permission_guidance_if_needed(self):
        # 每次启动都做静默检查。权限引导由常驻欢迎页负责，不再额外弹出
        # 一次性 App Alert 或触发“前往后结束”的临时流程。
        self._check_accessibility_permission()
        states = self.get_permission_details()
        accessibility = states["accessibility"]
        input_monitoring = states["input_monitoring"]
        if accessibility.granted:
            return

        if accessibility.status == "unknown":
            self._logger.warning("无法确认辅助功能权限：不推断为已拒绝或未允许")
            return
        if accessibility.status in {"needed", "denied", "restricted"}:
            self._logger.warning("缺少辅助功能权限：右 Command 热键监听将不可用")
        if input_monitoring.status == "unknown":
            self._logger.info("无法确认输入监控权限；辅助功能权限仍是当前监听器的主要门槛")
        elif not input_monitoring.granted:
            self._logger.info("输入监控尚未单独授权：当前右 Command 监听仍由辅助功能权限提供")

        if accessibility.status in {"needed", "denied", "restricted"}:
            print("⚠️  当前 App 未获得辅助功能权限，右 Command 热键不会生效")
            print("   请在「系统设置 → 隐私与安全性 → 辅助功能」允许当前正在运行的 App")
        if input_monitoring.status in {"needed", "denied"}:
            print("   可在「系统设置 → 隐私与安全性 → 输入监控」单独允许当前正在运行的 App")
        print("   请在欢迎页点击对应权限行的“打开设置”；授权后页面会自动刷新")

    def check_accessibility_permission(self) -> PermissionRequestResult:
        """由菜单栏状态项触发：重新检查并打开系统授权页面。"""
        return self.request_permission("accessibility")

    def request_permissions(self):
        """打开统一权限页，由用户逐项授权，避免叠加系统弹窗。"""
        self.open_dashboard()

    def refresh_accessibility_permission_status(self):
        """菜单打开时静默刷新权限状态，不主动弹出系统授权引导。"""
        self._check_accessibility_permission()
        completed_request_result = self._permissions().take_completed_request_result()
        microphone = self.get_permission_details()["microphone"]
        previous_microphone_status = self._last_microphone_permission_status
        self._last_microphone_permission_status = microphone.status
        if microphone.granted:
            if previous_microphone_status != "granted":
                self._schedule_microphone_capture_preparation()
        else:
            self._set_microphone_capture_permission_gate(microphone)
            if (previous_microphone_status == "granted" and self.pipeline is not None
                    and not self.pipeline.is_recording
                    and microphone.status in {"needed", "denied", "restricted"}):
                self._schedule_unauthorized_microphone_close(self.pipeline)
        if getattr(self, "pipeline", None) is not None:
            if self._permissions().screen_capture_granted():
                self._ensure_sysref_running()
            elif getattr(self, "_sysref", None) is not None:
                self._shutdown_sysref()
        dashboard = getattr(self, "_dashboard_window", None)
        if dashboard is not None and dashboard.window is not None and dashboard.window.isVisible():
            dashboard.refresh()
        onboarding = getattr(self, "_onboarding_window", None)
        if onboarding is not None:
            onboarding.update_permission_status(self.get_permission_details())
        if completed_request_result is not None:
            self._present_permission_request_result(completed_request_result)

    def _schedule_error_reset(self):
        self._error_reset_timer = threading.Timer(1.5, self._reset_error_state_if_needed)
        self._error_reset_timer.daemon = True
        self._error_reset_timer.start()

    def _cancel_error_reset_timer(self):
        if self._error_reset_timer is not None:
            self._error_reset_timer.cancel()
            self._error_reset_timer = None

    def _schedule_idle_release_timer(self):
        self._cancel_idle_release_timer()
        if self.settings.auto_release_minutes <= 0:
            return
        if self.pipeline is None or self.pipeline.is_recording or self._backend_released:
            return

        delay_seconds = self.settings.auto_release_minutes * 60
        self._idle_release_deadline = time.time() + delay_seconds

        self._idle_release_timer = threading.Timer(
            delay_seconds,
            self._auto_release_backend
        )
        self._idle_release_timer.daemon = True
        self._idle_release_timer.start()
        self._schedule_countdown_refresh()
        self._refresh_status_bar_details()

    def _cancel_idle_release_timer(self):
        if self._idle_release_timer is not None:
            self._idle_release_timer.cancel()
            self._idle_release_timer = None
        self._idle_release_deadline = None
        self._cancel_countdown_refresh()

    def _schedule_countdown_refresh(self):
        self._cancel_countdown_refresh()
        if self._idle_release_deadline is None:
            return
        self._countdown_refresh_timer = threading.Timer(1.0, self._refresh_countdown)
        self._countdown_refresh_timer.daemon = True
        self._countdown_refresh_timer.start()

    def _cancel_countdown_refresh(self):
        if self._countdown_refresh_timer is not None:
            self._countdown_refresh_timer.cancel()
            self._countdown_refresh_timer = None

    def _refresh_countdown(self):
        self._countdown_refresh_timer = None
        self._refresh_status_bar_countdown()
        if self._idle_release_deadline is not None and not self._backend_released:
            self._schedule_countdown_refresh()

    def _get_auto_release_countdown_text(self) -> str:
        if self.settings.auto_release_minutes <= 0:
            return "关闭"
        if self._backend_released:
            return "已释放"
        if self.pipeline is not None and self.pipeline.is_recording:
            return "录音中"
        if self._idle_release_deadline is None:
            return "待机"

        remaining = max(0, int(self._idle_release_deadline - time.time()))
        minutes, seconds = divmod(remaining, 60)
        if minutes > 0:
            return f"{minutes:02d}:{seconds:02d}"
        return f"{seconds} 秒"

    def _auto_release_backend(self):
        self._idle_release_timer = None
        self._idle_release_deadline = None
        if self._pipeline_transitioning:
            self._logger.info("自动释放被忽略：后端重建中")
            return
        if self.pipeline is None or self.pipeline.is_recording:
            return
        self._logger.info("自动释放触发")
        self.release_backend_resources(manual=False)

    def _reset_error_state_if_needed(self):
        self._error_reset_timer = None
        if self._state == "error" and self.pipeline is not None and not self.pipeline.is_recording:
            self._set_state("paused" if self._paused else "idle")
            self._refresh_status_bar_details()
            self._schedule_idle_release_timer()

    def toggle_pause(self):
        self._paused = not self._paused
        next_state = "paused" if self._paused else "idle"
        if self.pipeline and self.pipeline.is_recording:
            next_state = "recording"
        self._set_state(next_state)
        self._refresh_status_bar_details()
        self._schedule_idle_release_timer()
        self._logger.info("暂停状态切换：%s", self._paused)
        print("⏸️ 已暂停监听" if self._paused else "▶️ 已恢复监听")

    def toggle_auto_paste(self):
        self.settings.auto_paste = not self.settings.auto_paste
        self.settings.save()
        if self.pipeline is not None:
            self.pipeline.config.output.auto_paste = self.settings.auto_paste
        self._refresh_status_bar_details()
        self._logger.info("自动粘贴切换：%s", self.settings.auto_paste)
        print("📌 已开启自动粘贴" if self.settings.auto_paste else "📌 已关闭自动粘贴")

    def toggle_login_at_startup(self):
        """切换用户登录启动项；不影响当前已运行的 App。"""
        try:
            if login_item.is_enabled():
                login_item.disable()
            else:
                login_item.enable()
        except Exception as exc:
            self._logger.exception("开机启动切换失败")
            print(f"❌ 开机启动切换失败：{exc}")
            self._refresh_status_bar_details()
            return

        enabled = login_item.is_enabled()
        self._refresh_status_bar_details()
        self._logger.info("开机启动切换：%s", enabled)
        print(f"🚀 开机启动已{'开启' if enabled else '关闭'}（下次登录生效）")

    def toggle_show_in_dock(self):
        """切换是否在 Dock 栏常驻显示图标。"""
        self.settings.show_in_dock = not getattr(self.settings, "show_in_dock", True)
        self.settings.save()
        app = AppKit.NSApplication.sharedApplication()
        if self.settings.show_in_dock:
            app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
        else:
            app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
        self._refresh_status_bar_details()
        self._logger.info("Dock 图标显示切换：%s", self.settings.show_in_dock)
        print(f"🖥️ Dock 栏图标已{'开启' if self.settings.show_in_dock else '关闭'}")

    def toggle_vad(self):
        if self.pipeline is not None and self.pipeline.is_recording:
            print("❌ 录音中无法切换 VAD")
            return
        self.settings.use_vad = not self.settings.use_vad
        self.settings.save()
        self._logger.info("VAD 切换：%s", self.settings.use_vad)
        # VAD 使用 MLX worker，配置变化后重建流水线使其生效。
        self._pipeline_transitioning = True
        self._set_state("processing")
        self._refresh_status_bar_details()
        try:
            if self._rebuild_pipeline():
                print(f"🔇 VAD 已{'开启' if self.settings.use_vad else '关闭'}")
        finally:
            self._pipeline_transitioning = False

    def _overlay_levels(self):
        """供浮窗读取最近 180ms 麦克风音频，按时间分成五段 RMS。"""
        if self.pipeline is None:
            return (0.0,) * 5
        try:
            return self.pipeline.audio_source.get_recent_levels(count=5, seconds=0.18)
        except Exception:
            return (0.0,) * 5

    def toggle_overlay(self):
        self.settings.show_overlay = not self.settings.show_overlay
        self.settings.save()
        self._refresh_status_bar_details()
        if not self.settings.show_overlay:
            self._capsule_hide()
        self._logger.info("录音浮窗切换：%s", self.settings.show_overlay)
        print(f"🪧 录音浮窗已{'开启' if self.settings.show_overlay else '关闭'}")

    def toggle_overlay_follow_mouse(self):
        self.settings.overlay_follow_mouse = not self.settings.overlay_follow_mouse
        self.settings.save()
        # 直接驱动浮窗：_refresh_status_bar_details 只刷新菜单勾选态、不碰浮窗本身，
        # 故需单独驱动 setFollowMouse_ 让浮窗即时生效（含录音中途切换的 snap）
        if self._overlay is not None:
            AppHelper.callAfter(self._overlay.setFollowMouse_, self.settings.overlay_follow_mouse)
        self._refresh_status_bar_details()
        self._logger.info("浮窗跟随鼠标切换：%s", self.settings.overlay_follow_mouse)
        print(f"🖱️ 浮窗跟随鼠标已{'开启' if self.settings.overlay_follow_mouse else '关闭'}")

    def toggle_ref_cancel(self):
        if self.pipeline is not None and self.pipeline.is_recording:
            print("❌ 录音中无法切换系统音频参考消除")
            return
        self.settings.ref_cancel = not self.settings.ref_cancel
        self.settings.save()
        if self.pipeline is not None:
            self.pipeline.config.ref_cancel = self.settings.ref_cancel
        if self.settings.ref_cancel:
            self._sysref_start_failed = False
            self._ensure_sysref_running()
        else:
            self._shutdown_sysref()
        self._refresh_status_bar_details()
        self._logger.info("系统音频参考消除切换：%s", self.settings.ref_cancel)
        print(f"🔇 系统音频参考消除已{'开启' if self.settings.ref_cancel else '关闭'}")

    def _ensure_sysref_running(self):
        """开关打开且扬声器输出时预热常驻采集。不阻塞按键。"""
        if not self.settings.ref_cancel:
            return
        if not self._permissions().screen_capture_granted():
            return
        if getattr(self, "_sysref_start_failed", False):
            return
        try:
            from core.sysref import (
                SysRefCapture,
                default_output_device_name,
                helper_available,
                is_headphone_output,
            )
            if is_headphone_output(default_output_device_name()):
                self._logger.info("sysref 未预热：耳机输出不串音")
                return
            if not helper_available():
                self._logger.info("sysref helper 不存在，跳过系统参考采集")
                return
            with self._sysref_lock:
                cap = self._sysref
                if cap is not None and cap.active:
                    return
                cap = SysRefCapture()
                self._sysref = cap
            thread = threading.Thread(
                target=self._start_sysref_async, args=(cap,), name="SysRefStart", daemon=True
            )
            thread.start()
        except Exception:
            self._logger.warning("系统参考采集启动失败，回退原声", exc_info=True)
            with self._sysref_lock:
                self._sysref = None

    def _start_sysref_async(self, cap):
        try:
            if not cap.start():
                self._sysref_start_failed = True
                with self._sysref_lock:
                    if self._sysref is cap:
                        self._sysref = None
        except Exception:
            self._sysref_start_failed = True
            self._logger.warning("系统参考采集后台启动失败，回退原声", exc_info=True)
            with self._sysref_lock:
                if self._sysref is cap:
                    self._sysref = None

    def _start_sysref(self):
        """录音开始：在常驻流上切一段。耳机跳过本段，不拆流。"""
        self._sysref_skip_segment = True
        if not self.settings.ref_cancel:
            return
        try:
            from core.sysref import default_output_device_name, is_headphone_output
            if is_headphone_output(default_output_device_name()):
                self._logger.info("sysref 本段跳过：耳机输出不串音")
                return
            with self._sysref_lock:
                cap = self._sysref
            if cap is None or not cap.active:
                self._ensure_sysref_running()
                with self._sysref_lock:
                    cap = self._sysref
            if cap is None or not cap.active:
                self._logger.info("sysref 本段跳过：采集未就绪")
                return
            cap.begin_segment()
            self._sysref_skip_segment = False
        except Exception:
            self._logger.warning("系统参考切段失败，回退原声", exc_info=True)
            self._sysref_skip_segment = True

    def _end_sysref_segment(self):
        """麦克风停后再切本段 PCM。helper 继续跑。"""
        if self._sysref_skip_segment:
            return None
        with self._sysref_lock:
            cap = self._sysref
        if cap is None:
            return None
        try:
            ref = cap.end_segment()
        except Exception:
            self._logger.warning("系统参考切段结束失败，回退原声", exc_info=True)
            return None
        if ref is not None:
            self._logger.info("系统参考音频就绪：samples=%s", len(ref))
        return ref

    def _stop_sysref_into_pipeline(self):
        """录音启动失败时丢掉本段，helper 继续跑。"""
        if self.pipeline is not None:
            self.pipeline.config.ref_audio = None
        self._end_sysref_segment()

    def _shutdown_sysref(self):
        with self._sysref_lock:
            cap, self._sysref = self._sysref, None
        if cap is None:
            return
        try:
            cap.shutdown()
        except Exception:
            self._logger.warning("系统参考采集关闭失败", exc_info=True)

    def copy_text(self, text: str):
        if not text or self.pipeline is None:
            return False
        ok = self.pipeline.clipboard.copy(text)
        if ok:
            print(f"📋 已复制：{self._truncate_menu_text(text, 60)}")
        return ok

    def copy_last_result(self):
        text = getattr(self, "_last_transcript", "")
        if not text:
            return False
        ok = self.copy_text(text)
        if ok and self._state not in {"recording", "processing"}:
            self._capsule_show_result("已复制到剪贴板")
        return ok

    def get_recent_history(self, count: int = 20):
        if self.pipeline is None:
            return []
        history = self.pipeline.output_handler.get_history(count)
        return list(reversed(history))

    def release_backend_resources(self, manual: bool):
        if (
            self.pipeline is None
            or self.pipeline.is_recording
            or self._backend_released
            or self._pipeline_transitioning
        ):
            return
        self._cancel_idle_release_timer()
        self._logger.info("释放后端资源：manual=%s", manual)
        self.pipeline.release_backend_resources()
        self._backend_released = True
        self._refresh_status_bar_details()
        reason = "手动" if manual else "自动"
        print(f"🧹 已{reason}释放后端资源")

    def _ensure_backend_ready(self) -> bool:
        if self.pipeline is None:
            return False
        if self._pipeline_transitioning:
            self._logger.info("后端重建中，跳过后端就绪检查")
            return False
        self._cancel_idle_release_timer()
        self._logger.info("确保后端就绪")
        if self.pipeline.ensure_backend_ready():
            self._backend_released = False
            self._refresh_status_bar_details()
            return True
        return False

    def set_auto_release_minutes(self, minutes: int):
        self.settings.auto_release_minutes = max(0, min(1440, minutes))
        self.settings.save()
        self._refresh_status_bar_details()
        self._schedule_idle_release_timer()
        self._logger.info("自动释放分钟数：%s", self.settings.auto_release_minutes)
        if self.settings.auto_release_minutes <= 0:
            print("🕒 已关闭自动释放")
        else:
            print(f"🕒 自动释放已设置为 {self.settings.auto_release_minutes} 分钟")

    def select_model(self, model_name: str):
        self.load_model_async(model_name)

    def reload_glossary(self):
        self.load_model_async(self.settings.current_model, force=True)

    def edit_glossary(self):
        """用默认文本编辑器打开术语表；首次打开时写入格式说明头。"""
        path = self.settings.glossary_file
        try:
            if not os.path.exists(path):
                with open(path, 'w', encoding='utf-8') as f:
                    f.write("# 术语表：每行一个专有名词/术语（如 CmdTalk、PyObjC、Karpathy）。\n")
                    f.write("# 以 # 开头的行与空行会被忽略；改完保存后点菜单「重载术语表」生效。\n")
                    f.write("# 提示：术语表会作为 MLX Audio Whisper 的 initial_prompt；建议只放高频专有名词。\n")
            subprocess.Popen(['open', '-t', path])
            self._logger.info("打开术语表：%s", path)
        except Exception as e:
            self._logger.warning("打开术语表失败：%s", e)
            print(f"⚠️  打开术语表失败：{e}")

    def select_microphone(self, device_name: str | None):
        if self._pipeline_transitioning or self._worker_busy or self._state in {"recording", "processing"}:
            return
        if device_name == self.settings.audio_device_name:
            return
        self.settings.audio_device_name = device_name
        self.load_model_async(self.settings.current_model, force=True)

    def select_language(self, language: str):
        if self._pipeline_transitioning or self._worker_busy or self._state in {"recording", "processing"}:
            return
        if language == self.settings.language:
            return
        self.settings.language = language
        self.load_model_async(self.settings.current_model, force=True)

    def select_chinese_script(self, script: str):
        if script == self.settings.chinese_script:
            return
        self.settings.chinese_script = script
        self.settings.save()
        if self.pipeline is not None:
            self.pipeline.config.output.chinese_script = script
        self._logger.info("切换中文脚本：%s", script)
        self._refresh_status_bar_details()
        print(f"🈶 已切换中文脚本：{script}")

    def _get_hotkey_options(self):
        options = [
            {"title": label, "value": name, "selected": name == self.settings.hotkey}
            for name, label in _HOTKEY_LABELS.items()
        ]
        if self.settings.hotkey not in _HOTKEY_LABELS:
            options.append({
                "title": format_hotkey(self.settings.hotkey),
                "value": self.settings.hotkey,
                "selected": True,
            })
        return options

    def select_hotkey(self, name: str):
        if not is_valid_hotkey(name) or name == self.settings.hotkey:
            return
        self.settings.hotkey = name
        self.settings.save()
        self._logger.info("热键切换：%s (%s)", name, format_hotkey(name))
        self._refresh_status_bar_dynamic_details()
        print(f"⌨️ 热键已切换为 {format_hotkey(name)}（即时生效）")

    def begin_hotkey_capture(self):
        self._hotkey_capture_active = True

    def end_hotkey_capture(self):
        self._hotkey_capture_active = False

    def _hotkey_target(self):
        """当前预设单键的 pynput 对象；自定义组合键由 keycode 匹配。"""
        spec = parse_hotkey(getattr(self.settings, "hotkey", "cmd_r"))
        if spec is None:
            return keyboard.Key.cmd_r
        if spec["kind"] == "custom":
            return None
        return _HOTKEY_KEYS.get(spec["name"], keyboard.Key.cmd_r)

    @staticmethod
    def _keycode_for_key(key):
        keycode = getattr(key, "vk", None)
        if keycode is None:
            value = getattr(key, "value", None)
            if isinstance(value, int):
                keycode = value
            elif value is not None:
                keycode = getattr(value, "vk", None)
        if keycode is None and getattr(key, "name", None) == "space":
            # pynput maps the macOS Space key to Key.space (value=" ") rather
            # than KeyCode.from_vk(49), unlike the other printable keys.
            keycode = 49
        try:
            return int(keycode) if keycode is not None else None
        except (TypeError, ValueError):
            return None

    def _current_hotkey_modifiers(self):
        if Quartz is None:
            return None
        try:
            flags = Quartz.CGEventSourceFlagsState(
                Quartz.kCGEventSourceStateHIDSystemState,
            )
        except Exception:
            self._logger.debug("读取组合键 modifier 状态失败", exc_info=True)
            return None
        modifiers = set()
        for name, flag_name in _HOTKEY_MODIFIER_FLAGS.items():
            mask = getattr(Quartz, flag_name, None)
            if mask is not None and flags & mask:
                modifiers.add(name)
        return frozenset(modifiers)

    def _hotkey_matches_press(self, key):
        spec = parse_hotkey(getattr(self.settings, "hotkey", "cmd_r"))
        if spec is None:
            return key == keyboard.Key.cmd_r
        if spec["kind"] != "custom":
            return key == self._hotkey_target()
        if self._keycode_for_key(key) != custom_hotkey_keycode(self.settings.hotkey):
            return False
        modifiers = self._current_hotkey_modifiers()
        return modifiers is not None and modifiers == custom_hotkey_modifiers(self.settings.hotkey)

    def _hotkey_matches_release(self, key):
        spec = parse_hotkey(getattr(self.settings, "hotkey", "cmd_r"))
        if spec is not None and spec["kind"] == "custom":
            return self._keycode_for_key(key) == custom_hotkey_keycode(self.settings.hotkey)
        return key == self._hotkey_target()

    def _hotkey_is_down(self):
        """读取当前热键的物理状态，作为 pynput 释放事件的兜底。"""
        if Quartz is None:
            # 没有 Quartz 时不能安全判断“仍按住”，宁可让 watchdog 不介入，
            # 也不能把正常的长按误判成已经释放。
            return True
        if getattr(self, "_accessibility_trusted", True) is False:
            return True

        hotkey_name = getattr(self.settings, "hotkey", "cmd_r")
        spec = parse_hotkey(hotkey_name)
        if spec is None:
            hotkey_name = "cmd_r"
            spec = parse_hotkey(hotkey_name)
        if spec["kind"] == "custom":
            try:
                key_down = Quartz.CGEventSourceKeyState(
                    Quartz.kCGEventSourceStateHIDSystemState,
                    spec["keycode"],
                )
                flags = Quartz.CGEventSourceFlagsState(
                    Quartz.kCGEventSourceStateHIDSystemState,
                )
                modifiers_down = all(
                    bool(flags & getattr(Quartz, _HOTKEY_MODIFIER_FLAGS[name]))
                    for name in spec["modifiers"]
                )
                return bool(key_down and modifiers_down)
            except Exception:
                self._logger.debug("读取组合键物理状态失败", exc_info=True)
                return True

        flag_name = _HOTKEY_FLAG_MASKS.get(hotkey_name)
        if flag_name is not None:
            flag_mask = getattr(Quartz, flag_name, None)
            if flag_mask is not None:
                try:
                    flags = Quartz.CGEventSourceFlagsState(
                        Quartz.kCGEventSourceStateHIDSystemState,
                    )
                    return bool(flags & flag_mask)
                except Exception:
                    self._logger.debug("读取热键 modifier 状态失败", exc_info=True)
                    return True

        keycode = spec["keycode"] if spec["kind"] == "key" else _HOTKEY_KEYCODES.get(hotkey_name)
        if keycode is None:
            return True
        try:
            return bool(
                Quartz.CGEventSourceKeyState(
                    Quartz.kCGEventSourceStateHIDSystemState,
                    keycode,
                )
            )
        except Exception:
            self._logger.debug("读取热键物理状态失败", exc_info=True)
            return True

    def _take_active_trace(self, expected=None):
        """原子地取出当前录音上下文，并取消对应的释放 watchdog。"""
        with self._active_trace_lock:
            trace = self._active_trace
            if trace is None or (expected is not None and trace is not expected):
                return None
            self._active_trace = None
            timer = self._hotkey_release_timer
            self._hotkey_release_timer = None
        if timer is not None:
            timer.cancel()
        return trace

    def _schedule_hotkey_release_watchdog(self, trace):
        """轮询物理按键，补回可能丢失的极短按键释放事件。"""
        timer = threading.Timer(
            _HOTKEY_RELEASE_POLL_SECONDS,
            self._check_hotkey_release,
            args=(trace,),
        )
        timer.daemon = True
        with self._active_trace_lock:
            if self._active_trace is not trace:
                return
            previous = self._hotkey_release_timer
            self._hotkey_release_timer = timer
        if previous is not None:
            previous.cancel()
        timer.start()

    def _cancel_hotkey_release_watchdog(self):
        with self._active_trace_lock:
            timer = getattr(self, "_hotkey_release_timer", None)
            self._hotkey_release_timer = None
        if timer is not None:
            timer.cancel()

    def _check_hotkey_release(self, trace):
        """若监听器漏掉 release，按物理状态补发一次同一 trace 的 release。"""
        with self._active_trace_lock:
            if self._active_trace is not trace:
                return

        if self._hotkey_is_down():
            self._schedule_hotkey_release_watchdog(trace)
            return

        trace = self._take_active_trace(expected=trace)
        if trace is None:
            return
        trace.mark_released()
        self._logger.warning(
            "%s 未收到按键释放事件，物理按键已抬起，自动补发释放",
            trace.prefix("release_recover"),
        )
        if self._dictation_queue is not None:
            self._dictation_queue.put(("release", trace))

    def _on_press(self, key):
        """按键按下事件（pynput 监听线程）：只做轻量检查并投递事件，重操作交给 DictationWorker。"""
        if getattr(self, "_hotkey_capture_active", False):
            return
        if self._paused:
            return
        if self.pipeline is None:
            return
        if self._hotkey_matches_press(key):
            if self._state == "processing" or getattr(self, "_worker_busy", False):
                return
            if getattr(self, "_pipeline_transitioning", False):
                self._logger.info("按键按下忽略：后端重建中")
                return
            with self._active_trace_lock:
                if self._active_trace is not None:
                    return
                trace = DictationTrace.create()
                self._active_trace = trace
            if self._dictation_queue is None:
                self._take_active_trace(expected=trace)
                self._logger.info("%s 按键按下忽略：DictationWorker 尚未就绪", trace.prefix("press"))
                return
            self._logger.info(
                "%s 按键按下：%s",
                trace.prefix("press") if trace else "[press]",
                format_hotkey(self.settings.hotkey),
            )
            self._dictation_queue.put(("press", trace))
            self._schedule_hotkey_release_watchdog(trace)

    def _on_release(self, key):
        """按键释放事件（pynput 监听线程）：投递事件后立即返回，不等待转录。"""
        if getattr(self, "_hotkey_capture_active", False):
            return
        if self._hotkey_matches_release(key):
            trace = self._take_active_trace()
            if trace is None:
                return
            trace.mark_released()
            self._logger.info(
                "%s 按键释放：%s",
                trace.prefix("release") if trace else "[release]",
                format_hotkey(self.settings.hotkey),
            )
            if self._dictation_queue is not None:
                self._dictation_queue.put(("release", trace))

    def _dictation_worker_loop(self):
        """DictationWorker 线程：串行消费按键事件并执行重操作，保证不阻塞监听线程。"""
        while True:
            task = self._dictation_queue.get()
            if task is None:
                break
            kind, trace = task
            # 心跳：每个任务开始时刷新，供 watchdog 判断 worker 是否卡死
            self._worker_heartbeat = time.monotonic()
            self._watchdog_dumped = False
            self._worker_busy = True
            try:
                if self._pipeline_transitioning:
                    self._logger.info("%s worker 跳过：后端重建中", trace.prefix(kind) if trace else f"[{kind}]")
                    continue
                if kind == "press":
                    self._handle_press(trace)
                elif kind == "release":
                    self._handle_release(trace)
                elif kind == "cancel":
                    self._handle_cancel(trace)
            except Exception as e:
                self._logger.exception("dictation worker 处理 %s 异常", kind)
                self._log_perf_failure(trace, "worker_exception", error=str(e))
                self._set_state("error")
                self._capsule_show_result("录音未完成，请重试")
            finally:
                self._worker_busy = False

    def _handle_press(self, trace):
        """worker：处理按键按下（开始录音等重操作）。"""
        self._current_trace = trace
        if self.pipeline is None:
            self._current_trace = None
            self._last_result = "请先在模型目录放入模型，并从菜单重新加载模型"
            self._log_perf_failure(trace, "no_pipeline", error=self._last_result)
            AppHelper.callAfter(self._refresh_status_bar_details)
            return
        if not self._has_microphone_permission():
            microphone = self.get_permission_details()["microphone"]
            self._current_trace = None
            microphone_was_granted = self._last_microphone_permission_status == "granted"
            messages = {
                "needed": "请先在权限页允许麦克风",
                "denied": "麦克风权限已拒绝，请在权限页打开系统设置",
                "waiting": "正在等待系统确认麦克风权限",
                "restricted": "麦克风权限受到系统限制",
                "unknown": "无法确认麦克风权限，请在权限页重新检查",
            }
            self._last_result = messages.get(microphone.status, "麦克风权限尚未就绪")
            self._set_microphone_capture_permission_gate(microphone)
            self._last_microphone_permission_status = microphone.status
            if (microphone_was_granted and not self.pipeline.is_recording
                    and microphone.status in {"needed", "denied", "restricted"}):
                self._schedule_unauthorized_microphone_close(self.pipeline)
            self._logger.info(
                "录音未启动：麦克风授权状态=%s，未打开音频输入流",
                microphone.status,
            )
            self._log_perf_failure(trace, "mic_permission", error=self._last_result)
            AppHelper.callAfter(self.open_dashboard)
            self._capsule_show_result(self._last_result)
            return
        self._last_microphone_permission_status = "granted"
        if not self._prepare_microphone_capture(self.pipeline):
            self._current_trace = None
            if not self._has_microphone_permission():
                microphone = self.get_permission_details()["microphone"]
                microphone_was_granted = self._last_microphone_permission_status == "granted"
                self._last_microphone_permission_status = microphone.status
                self._set_microphone_capture_permission_gate(microphone)
                if (microphone_was_granted and not self.pipeline.is_recording
                        and microphone.status in {"needed", "denied", "restricted"}):
                    self._schedule_unauthorized_microphone_close(self.pipeline)
                messages = {
                    "needed": "请先在权限页允许麦克风",
                    "denied": "麦克风权限已拒绝，请在权限页打开系统设置",
                    "waiting": "正在等待系统确认麦克风权限",
                    "restricted": "麦克风权限受到系统限制",
                    "unknown": "无法确认麦克风权限，请在权限页重新检查",
                }
                self._last_result = messages.get(microphone.status, "麦克风权限尚未就绪")
                self._log_perf_failure(trace, "mic_permission", error=self._last_result)
            else:
                self._last_result = "麦克风权限已允许，但音频输入设备未就绪"
                self._logger.warning("录音未启动：mic permission=granted，capture readiness=unavailable")
                self._log_perf_failure(trace, "recording_start_failed", error=self._last_result)
            AppHelper.callAfter(self.open_dashboard)
            self._capsule_show_result(self._last_result)
            self._set_state("error")
            return
        self.pipeline.trace = trace
        self.pipeline.audio_source.trace = trace
        self.pipeline.model_engine.trace = trace
        self._logger.info(
            "%s 按键按下上下文：paused=%s state=%s recording=%s pipeline_init=%s backend_released=%s",
            trace.prefix("press") if trace else "[press]",
            self._paused,
            self._state,
            self.pipeline.is_recording if self.pipeline else None,
            self.pipeline.is_initialized if self.pipeline else None,
            self._backend_released,
        )
        self._logger.info("%s 按键按下：右Command（worker 处理）", trace.prefix("press") if trace else "[press]")
        if not self.pipeline.is_recording:
            self._start_sysref()
            if self.pipeline.start_recording(audio_source_prepared=True):
                self._backend_released = False
                # 单胶囊：按下即 show，不等首帧。开头 90ms 由流预热兜住。
                self._set_state("recording")
                self._capsule_show_recording()
                self._refresh_status_bar_details()
                print("\n🎤 录音中...")
                if self.pipeline.audio_source.fell_back_to_default:
                    print("   ⚠️ 指定麦克风不可用，已回退到系统默认设备")
                self._logger.info("%s 录音开始成功", trace.prefix("recording_start") if trace else "[recording_start]")
                if not self.pipeline.model_engine.is_loaded:
                    self._start_backend_warmup()
                self._start_live_preview()
            else:
                self._set_microphone_capture_readiness("unavailable", "录音流启动失败")
                self._stop_sysref_into_pipeline()
                if self.pipeline.audio_source.virtual_device_suspect:
                    self._last_result = "音频卡死，疑似虚拟声卡(向日葵等)；建议退出虚拟声卡或重启 coreaudiod"
                    print("\n❌ 录音启动失败（疑似虚拟声卡，详见日志）")
                else:
                    self._last_result = "错误：录音启动失败"
                    print("\n❌ 录音启动失败")
                self._log_perf_failure(
                    trace, "recording_start_failed", error=self._last_result
                )
                self._set_state("error")
                self._refresh_status_bar_details()

    def _handle_release(self, trace):
        """worker：处理按键释放（停止录音、转录、粘贴等重操作）。"""
        self._current_trace = trace
        if trace is not None:
            # 监听线程正常已标记；这里是 watchdog 丢事件时的兜底，幂等不覆盖。
            trace.mark_released()
        if self.pipeline is None:
            self._current_trace = None
            return
        self._logger.info(
            "%s 按键释放上下文：paused=%s state=%s recording=%s pipeline_init=%s backend_released=%s",
            trace.prefix("release") if trace else "[release]",
            self._paused,
            self._state,
            self.pipeline.is_recording if self.pipeline else None,
            self.pipeline.is_initialized if self.pipeline else None,
            self._backend_released,
        )
        self._logger.info("%s 按键释放：右Command（worker 处理）", trace.prefix("release") if trace else "[release]")
        if self.pipeline.is_recording:
            self._stop_live_preview(publish_pending=True)
            self._logger.info("%s 已停止采集，识别前确认后台就绪", trace.prefix("release") if trace else "[release]")
            self._set_state("processing")
            self._capsule_show_busy()
            print("⏳ 转录中...")
            self._logger.info("%s 开始 stop_recording", trace.prefix("stop_recording") if trace else "[stop_recording]")

            try:
                result = self.pipeline.stop_recording(paste_output=True)
            except Exception as e:
                self._logger.exception("stop_recording 异常")
                self._log_perf_failure(trace, "release_exception", error=str(e))
                self._capsule_show_final_result("识别未完成，请重试")
                self._last_result = f"错误：{e}"
                self._set_state("error")
                self._refresh_status_bar_details()
                self._schedule_idle_release_timer()
                self._current_trace = None
                return

            self._log_perf(result, trace)
            if self._overlay is not None:
                delivery = getattr(self.pipeline.clipboard, "last_delivery", "none")
                message = ("未检测到语音" if result.no_speech else
                           "已复制到剪贴板" if delivery == "copied" else
                           "已发送到输入光标" if delivery == "sent" else
                           "复制失败，可从菜单栏复制最近结果" if result.success else
                           "识别失败，请重试")
                self._capsule_show_final_result(message)
            overflow = self.pipeline.audio_source.overflow
            if result.success:
                no_speech = bool(getattr(result, "no_speech", False))
                self._logger.info(
                    "%s stop_recording 完成：no_speech=%s recording_duration=%.2fs processing_time=%.2fs rtf=%.2fx text_len=%s",
                    trace.prefix("stop_recording") if trace else "[stop_recording]",
                    no_speech,
                    result.recording_duration,
                    result.processing_time,
                    result.rtf,
                    len(result.text or ""),
                )
                if no_speech:
                    print(f"⏱️  录音：{result.recording_duration:.2f}秒 → ⚪ 未检测到语音")
                    self._last_result = "未检测到语音"
                else:
                    print(f"⏱️  录音：{result.recording_duration:.2f}秒 → ✅ {result.processing_time:.2f}秒 (RTF: {result.rtf:.2f}x)")
                    print(f"   「{result.text}」")
                    self._last_result = result.text
                    self._last_transcript = result.text
                if overflow:
                    print(f"   ⚠️ 已达最大录音时长 {self.settings.max_recording_seconds:.0f}s，超出部分已截断")
                    self._logger.warning(
                        "%s 录音达到最大时长上限已截断：max=%ss",
                        trace.prefix("stop_recording") if trace else "[stop_recording]",
                        self.settings.max_recording_seconds,
                    )
                self._set_state("idle")
            else:
                self._logger.info(
                    "%s stop_recording 失败：error=%s processing_time=%.2fs",
                    trace.prefix("stop_recording") if trace else "[stop_recording]",
                    result.error,
                    result.processing_time,
                )
                print(f"❌ {result.error}")
                self._last_result = f"错误：{result.error}"
                self._set_state("error")
            self._refresh_status_bar_details()
            self._schedule_idle_release_timer()
            self._logger.info("%s 本次听写流程结束", trace.prefix("complete") if trace else "[complete]")
        self._current_trace = None
        if self.pipeline is not None:
            self.pipeline.trace = None
            self.pipeline.audio_source.trace = None
            self.pipeline.model_engine.trace = None

    def _handle_cancel(self, trace):
        """Stop capture and discard the take when the floating pill's × is clicked."""
        self._current_trace = trace
        self._stop_live_preview()
        if self.pipeline is None:
            self._current_trace = None
            return
        if not self.pipeline.is_recording:
            self._current_trace = None
            return

        self._set_state("processing")
        try:
            cancelled = self.pipeline.cancel_recording()
        except Exception:
            self._logger.exception("取消录音失败")
            self._capsule_show_result("取消失败，请松开快捷键")
            self._set_state("error")
            self._schedule_idle_release_timer()
            return
        else:
            if cancelled:
                self._last_result = "已取消"
                self._capsule_show_result("已取消")
                self._set_state("idle")
                self._refresh_status_bar_details()
                self._schedule_idle_release_timer()
        finally:
            self._current_trace = None
            if self.pipeline is not None:
                self.pipeline.trace = None
                self.pipeline.audio_source.trace = None
                self.pipeline.model_engine.trace = None

    def export_diagnostic_report(self, reason: str = "manual"):
        """导出诊断报告（手动触发，主线程执行，worker 卡死时也能跑）。"""
        try:
            path = diagnostics.dump_report(self, reason)
            self._logger.info("诊断报告已导出：reason=%s path=%s", reason, path)
            print(f"\n📋 诊断报告已导出：{path}")
        except Exception as e:
            self._logger.exception("导出诊断报告失败")
            print(f"\n❌ 导出诊断报告失败：{e}")

    def open_models_folder(self):
        """在 Finder 中打开模型文件夹。"""
        import os
        import subprocess
        models_dir = self.settings.models_dir
        try:
            os.makedirs(models_dir, exist_ok=True)
            subprocess.run(["open", models_dir], check=False)
            self._logger.info("打开模型文件夹：%s", models_dir)
        except Exception as e:
            self._logger.warning("打开模型文件夹失败：%s", e)
            print(f"❌ 打开模型文件夹失败：{e}")

    def open_audio_archive_folder(self):
        """在 Finder 中打开最近识别音频的本地归档目录。"""
        path = audio_archive_dir()
        try:
            os.makedirs(path, mode=0o700, exist_ok=True)
            os.chmod(path, 0o700)
            subprocess.run(["open", path], check=False)
            self._logger.info("打开最近语音记录目录：%s", path)
        except Exception as e:
            self._logger.warning("打开最近语音记录目录失败：%s", e)
            print(f"❌ 打开最近语音记录目录失败：{e}")

    def open_model_download_page(self):
        """打开浏览器跳转到模型下载页。"""
        import webbrowser
        try:
            webbrowser.open(MODEL_DOWNLOAD_URL)
            self._logger.info("打开模型下载页：%s", MODEL_DOWNLOAD_URL)
        except Exception as e:
            self._logger.warning("打开下载页失败：%s", e)
            print(f"❌ 打开下载页失败：{e}")

    def reload_model(self):
        self.load_model_async(self.settings.current_model, force=True)

    def _perf_base_record(self, trace):
        """perf 记录的公共字段；成功与失败记录共用同一套键。"""
        return {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "trace_id": trace.trace_id if trace else None,
            "model": self.settings.current_model,
            "language": self.settings.language,
            "mode": self.settings.dictation_mode,
            "use_vad": self.settings.use_vad,
        }

    def _log_perf(self, result, trace):
        """把本次听写的性能数据追加到 perf.jsonl（延迟/RTF/分段耗时基线）。"""
        try:
            first_char_ms = getattr(result, "first_char_ms", None)
            record = self._perf_base_record(trace)
            record.update({
                "duration_s": round(result.recording_duration, 3),
                "processing_s": round(result.processing_time, 3),
                "rtf": round(result.rtf, 3),
                "text_len": len(result.text or ""),
                "no_speech": bool(getattr(result, "no_speech", False)),
                "first_char_ms": round(first_char_ms, 1) if first_char_ms is not None else None,
                "success": result.success,
                "failure_reason": getattr(result, "failure_reason", None),
                "recording_id": getattr(result, "recording_id", None),
                "delivery": getattr(result, "delivery", None),
                "stages": getattr(result, "stages", None) or {},
                "error": truncate_error(getattr(result, "error", None)),
            })
            if trace is not None:
                trace.perf_logged = True
            append_perf_log(self._perf_log_path, record)
        except Exception:
            self._logger.debug("写 perf 日志失败", exc_info=True)

    def _log_perf_failure(self, trace, reason, error=None):
        """未进入 pipeline 的听写失败也计入 perf.jsonl，成功率才完整。

        同一 trace 只记一次（trace.perf_logged），避免按键链路多处
        异常处理重复计数。
        """
        try:
            if trace is not None and getattr(trace, "perf_logged", False):
                return
            record = self._perf_base_record(trace)
            record.update({
                "duration_s": 0.0,
                "processing_s": 0.0,
                "rtf": 0.0,
                "text_len": 0,
                "no_speech": False,
                "first_char_ms": None,
                "success": False,
                "failure_reason": reason,
                "recording_id": None,
                "delivery": None,
                "stages": {},
                "error": truncate_error(error),
            })
            if trace is not None:
                trace.perf_logged = True
            append_perf_log(self._perf_log_path, record)
        except Exception:
            self._logger.debug("写 perf 失败日志出错", exc_info=True)

    def _register_system_sleep_wake(self):
        """注册系统睡眠/唤醒通知，醒来后失效设备缓存避免录音失灵。"""
        try:
            observer = _SystemSleepWakeObserver.alloc().initWithHandler_(self._on_system_sleep_wake)
            nc = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
            nc.addObserver_selector_name_object_(
                observer, "onSleep:", AppKit.NSWorkspaceWillSleepNotification, None
            )
            nc.addObserver_selector_name_object_(
                observer, "onWake:", AppKit.NSWorkspaceDidWakeNotification, None
            )
            self._sleep_wake_observer = observer
            self._logger.info("已注册系统睡眠/唤醒通知")
        except Exception:
            self._logger.exception("注册系统睡眠/唤醒通知失败")

    def _on_system_sleep_wake(self, event: str):
        """系统睡眠/唤醒处理（NSWorkspace 通知回调，主线程）。

        唤醒后只失效设备缓存并回到 idle：死流由下次录音经音频设备容错(A7)重建，
        卡死的后端由 watchdog 自愈(A5)处理，避免在这里做有风险的主动重建。
        """
        if self.pipeline is None:
            return
        try:
            if event == "sleep":
                self._logger.info("系统即将睡眠")
                self.pipeline.audio_source.invalidate_devices()
                # 录音中不主动释放后端，避免丢失进行中的听写；空闲则释放节省资源
                if not self.pipeline.is_recording:
                    self.release_backend_resources(manual=False)
            elif event == "wake":
                self._logger.info("系统已唤醒，失效设备缓存")
                self.pipeline.audio_source.invalidate_devices()
                self._set_state("paused" if self._paused else "idle")
                self._refresh_status_bar_details()
        except Exception:
            self._logger.exception("处理系统睡眠/唤醒事件异常")

    def _start_signal_pump(self):
        """启动 NSTimer 让主线程每秒回到 Python，及时处理 SIGTERM 等待处理信号。"""
        pump = _SignalPump.alloc().init()
        pump._app_ref = self  # 让 tick_ 更新主线程心跳，供 watchdog 检测冻结
        AppKit.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            1.0, pump, "tick:", None, True
        )
        self._signal_pump = pump
        self._logger.info("信号泵已启动（1s tick）")

    def _watchdog_loop(self):
        """后台监控：worker 转录卡死则 dump+自愈；主线程冻结则主动 dump 栈诊断。"""
        threshold = self.settings.transcription_timeout + _WATCHDOG_GRACE_SECONDS
        while not self._watchdog_stop.wait(_WATCHDOG_POLL_INTERVAL):
            try:
                now = time.monotonic()
                # worker 心跳检测（转录卡死）：dump + 自愈打断后端
                if (
                    self._worker_busy
                    and not self._watchdog_dumped
                    and now - self._worker_heartbeat > threshold
                ):
                    self._watchdog_dumped = True
                    self._logger.warning(
                        "watchdog：worker 无响应超过 %.0fs（转录超时+宽限），自动导出诊断报告",
                        threshold,
                    )
                    diagnostics.dump_report(self, f"watchdog: worker 无响应超过 {threshold:.0f}s")
                    # 自愈：强制停止 MLX worker，打断卡住的 Metal 推理，
                    # 触发其异常路径与重试/被动重启恢复（commit 56a34c9 防卡死闭环）
                    if self.pipeline is not None:
                        self._logger.warning("watchdog：强制停止后端以打断卡死的转录")
                        self.pipeline.model_engine.interrupt_backend()
                # 主线程心跳检测（runloop 冻结）：仅诊断，无法自愈
                self._evaluate_main_thread_watchdog(now)
            except Exception:
                self._logger.exception("watchdog 异常")

    def _evaluate_main_thread_watchdog(self, now: float) -> None:
        """主线程心跳检测：runloop 冻结（NSTimer 不 fire）则 dump 栈诊断。

        主线程冻结时卡在同步 C 调用（如 Pa_OpenStream），Python 层无法自愈
        （runloop 本身卡死），故仅 dump。设 _watchdog_dumped=True 抑制 worker
        watchdog 与 _run_on_main_thread 的重复 dump（主线程冻结时它们必然也卡）。
        连续 2 轮健康才重置 _main_thread_dumped，防 ping-pong 抖动日志洪水。
        """
        hb = self._main_thread_heartbeat
        if hb is None:  # runEventLoop 尚未开始 tick，启动宽限
            return
        elapsed = now - hb
        if elapsed > _MAIN_THREAD_WATCHDOG_THRESHOLD:
            if not self._main_thread_dumped:
                self._main_thread_dumped = True
                self._watchdog_dumped = True  # 抑制 worker watchdog / _run_on_main_thread 重复 dump
                self._main_thread_healthy_streak = 0
                self._logger.warning(
                    "watchdog：主线程冻结，心跳停滞 %.1fs，导出诊断报告（仅诊断，无法自愈）",
                    elapsed,
                )
                diagnostics.dump_report(self, f"watchdog: 主线程冻结，心跳停滞 {elapsed:.1f}s")
        elif elapsed < _WATCHDOG_POLL_INTERVAL:
            self._main_thread_healthy_streak += 1
            if self._main_thread_healthy_streak >= 2 and self._main_thread_dumped:
                self._main_thread_dumped = False
                self._main_thread_healthy_streak = 0
                self._logger.info("主线程心跳恢复，重置 watchdog dump 标记")
        else:
            self._main_thread_healthy_streak = 0  # 灰色区间（poll~阈值），既不冻结也不健康

    def run(self):
        """运行应用"""
        if not self.initialize():
            sys.exit(1)

        self._is_running = True
        self._set_state("paused" if self._paused else "idle")
        self._refresh_status_bar_details()
        self._schedule_idle_release_timer()
        # DictationWorker：串行执行录音启停等重操作，避免阻塞 pynput 按键监听线程
        self._dictation_queue = queue.Queue()
        self._dictation_worker = threading.Thread(
            target=self._dictation_worker_loop,
            name="DictationWorker",
            daemon=True,
        )
        self._dictation_worker.start()

        # DictationWatchdog：监控 worker 心跳，卡死时自动导出诊断报告
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop,
            name="DictationWatchdog",
            daemon=True,
        )
        self._watchdog_thread.start()

        self._restart_keyboard_listener()

        self._register_system_sleep_wake()
        self._start_signal_pump()

        # 首次启动向导在事件循环准备好后弹出，避免阻塞初始化和热键监听。
        AppHelper.callAfter(self.show_onboarding_if_needed)
        if self.settings.model_exists():
            AppHelper.callAfter(self.load_model_async, self.settings.current_model)
        # 权限 API 可能触发系统授权 UI，不能在进入 NSRunLoop 前同步调用；否则
        # 首次启动会卡在权限请求，向导和菜单栏都无法出现。
        AppHelper.callAfter(self._print_permission_guidance_if_needed)
        AppHelper.callAfter(self._check_for_updates_if_due)

        app = AppKit.NSApplication.sharedApplication()
        policy = (
            AppKit.NSApplicationActivationPolicyRegular
            if getattr(self.settings, "show_in_dock", True)
            else AppKit.NSApplicationActivationPolicyAccessory
        )
        app.setActivationPolicy_(policy)
        if self.status_bar is not None:
            self.refresh_status_bar_health()

        # 注册应用委托：处理终止、Dock 点击与 Dock 菜单
        self._term_delegate = _AppDelegate.alloc().init()
        self._term_delegate._app_ref = self  # 强引用持有，防 PyObjC 弱引用回收
        app.setDelegate_(self._term_delegate)
        main_menu = AppKit.NSMenu.alloc().init()
        root_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("CmdTalk", None, "")
        app_menu = AppKit.NSMenu.alloc().init()
        root_item.setSubmenu_(app_menu)
        main_menu.addItem_(root_item)
        for title, action, key in (("打开 CmdTalk…", "openDashboard:", ","), ("关闭窗口", "closeDashboard:", "w"), ("退出 CmdTalk", "quitApp:", "q")):
            menu_item = app_menu.addItemWithTitle_action_keyEquivalent_(title, action, key)
            menu_item.setTarget_(self.status_bar)
        app.setMainMenu_(main_menu)
        AppHelper.callLater(2.0, self.status_bar.log_screen_position)

        self._logger.info("应用已启动，进入事件循环")
        if self._model_setup_required:
            print("\n⚠️  App 已启动，但尚未加载模型；请先放入模型并从菜单栏重新加载")
        elif self.pipeline is None or not self.pipeline.is_initialized:
            print("\n⏳ App 已启动，模型正在后台加载")
        else:
            print("\n✅ 就绪，菜单栏图标已显示，按住右 Command 开始录音")
        print("   使用菜单栏图标或 Ctrl+C 退出\n")

        AppHelper.runEventLoop()

    def refresh_status_bar_health(self):
        """Keep the menu item configured and record its actual screen health."""
        status_bar = getattr(self, "status_bar", None)
        if status_bar is None:
            return None
        return status_bar.ensure_visible()

    def shutdown(self):
        """关闭应用（atexit / signal / NSApplicationDelegate 三入口，幂等 + 锁防并发重入）"""
        with self._shutdown_lock:
            if not self._is_running:
                try:
                    AppHelper.stopEventLoop()
                except Exception:
                    pass
                return
            self._is_running = False

        # 锁外执行耗时清理（worker join / _stop_server wait），避免与 watchdog 互相死锁
        self._logger.info("开始关闭应用")
        if getattr(self, "_model_download", None) is not None:
            self._model_download.cancel()
        if self._sleep_wake_observer is not None:
            try:
                AppKit.NSWorkspace.sharedWorkspace().notificationCenter().removeObserver_(self._sleep_wake_observer)
            except Exception:
                self._logger.warning("注销系统睡眠/唤醒通知失败", exc_info=True)
            self._sleep_wake_observer = None
        self._set_state("idle")
        self._cancel_error_reset_timer()
        self._cancel_idle_release_timer()
        self._cancel_hotkey_release_watchdog()

        if self.listener:
            self.listener.stop()
            self.listener = None

        # 停止 watchdog（先于 worker，避免 worker 退出期间被误判卡死）
        self._watchdog_stop.set()
        if self._watchdog_thread is not None:
            self._watchdog_thread.join(timeout=1.0)
            self._watchdog_thread = None

        # 停止 dictation worker：投递哨兵并限时等待，避免与 pipeline.shutdown() 竞争
        if self._dictation_queue is not None:
            self._dictation_queue.put(None)
        if self._dictation_worker is not None:
            self._dictation_worker.join(timeout=2.0)
            self._dictation_worker = None
            self._dictation_queue = None

        loader = getattr(self, "_model_loader_thread", None)
        if loader is not None and loader.is_alive():
            loader.join(timeout=2.0)
        self._shutdown_sysref()
        if self.pipeline:
            self._stop_live_preview()
            self.pipeline.shutdown()

        self._refresh_status_bar_details()

        AppHelper.stopEventLoop()
        self._logger.info("应用关闭完成")
