"""按键链路失败也要计入 perf.jsonl：成功率分母完整、同一 trace 不重复计数。"""

import json
import logging
import threading
from types import SimpleNamespace

from PyObjCTools import AppHelper

from app.controller import VoiceInputApp
from config.settings import Settings
from core.dictation_trace import DictationTrace


def _make_app(monkeypatch, tmp_path):
    app = VoiceInputApp.__new__(VoiceInputApp)
    app.settings = Settings()
    app._logger = logging.getLogger("test_perf_failures")
    app._perf_log_path = str(tmp_path / "perf.jsonl")
    app._current_trace = None
    app._last_result = ""
    app._state = "idle"
    app._paused = False
    app._backend_released = False
    app._overlay = None
    app.status_bar = None
    app.pipeline = None
    app._refresh_status_bar_details = lambda: None
    app._schedule_idle_release_timer = lambda: None
    app._set_state = lambda state: None
    app._start_sysref = lambda: None
    app._stop_sysref_into_pipeline = lambda: None
    app._has_microphone_permission = lambda: True
    app.get_permission_details = lambda: {
        "microphone": SimpleNamespace(status="needed", granted=False),
    }
    app._microphone_capture_lock = threading.Lock()
    app._microphone_prepare_operation_lock = threading.Lock()
    app._microphone_capture_status = "not_checked"
    app._microphone_capture_detail = ""
    app._microphone_preparation_thread = None
    app._last_microphone_permission_status = None
    app._prepare_microphone_capture = lambda _pipeline: True
    app.open_dashboard = lambda: None
    monkeypatch.setattr(AppHelper, "callAfter", lambda fn, *args: fn(*args))
    return app


def _read_records(app):
    with open(app._perf_log_path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def test_press_without_pipeline_logs_failure(monkeypatch, tmp_path):
    app = _make_app(monkeypatch, tmp_path)
    trace = DictationTrace.create()

    app._handle_press(trace)

    records = _read_records(app)
    assert len(records) == 1
    assert records[0]["success"] is False
    assert records[0]["failure_reason"] == "no_pipeline"
    assert records[0]["trace_id"] == trace.trace_id
    assert trace.perf_logged is True


def test_press_without_mic_permission_logs_failure(monkeypatch, tmp_path):
    app = _make_app(monkeypatch, tmp_path)
    app.pipeline = SimpleNamespace(
        is_recording=False,
        is_initialized=True,
        trace=None,
        audio_source=SimpleNamespace(trace=None, virtual_device_suspect=False),
        model_engine=SimpleNamespace(trace=None),
    )
    app._has_microphone_permission = lambda: False
    trace = DictationTrace.create()

    app._handle_press(trace)

    records = _read_records(app)
    assert len(records) == 1
    assert records[0]["failure_reason"] == "mic_permission"


def test_press_recording_start_failure_logs_failure(monkeypatch, tmp_path):
    app = _make_app(monkeypatch, tmp_path)
    app.pipeline = SimpleNamespace(
        is_recording=False,
        is_initialized=True,
        trace=None,
        start_recording=lambda *, audio_source_prepared=False: False,
        audio_source=SimpleNamespace(trace=None, virtual_device_suspect=False),
        model_engine=SimpleNamespace(trace=None, is_loaded=True),
    )
    trace = DictationTrace.create()

    app._handle_press(trace)

    records = _read_records(app)
    assert len(records) == 1
    assert records[0]["failure_reason"] == "recording_start_failed"
    assert "录音启动失败" in records[0]["error"]


def test_release_exception_logs_failure_and_marks_released(monkeypatch, tmp_path):
    app = _make_app(monkeypatch, tmp_path)

    def boom(*_args, **_kwargs):
        raise RuntimeError("backend died")

    app.pipeline = SimpleNamespace(
        is_recording=True,
        is_initialized=True,
        trace=None,
        stop_recording=boom,
        clipboard=SimpleNamespace(last_delivery="none"),
        audio_source=SimpleNamespace(trace=None, overflow=False),
        model_engine=SimpleNamespace(trace=None, is_loaded=True),
    )
    trace = DictationTrace.create()

    app._handle_release(trace)

    # worker 兜底标记松键时刻，首字延迟仍有起点
    assert trace.released_at is not None
    records = _read_records(app)
    assert len(records) == 1
    assert records[0]["failure_reason"] == "release_exception"
    assert "backend died" in records[0]["error"]
    assert records[0]["success"] is False


def test_failure_not_double_counted_after_perf_logged(monkeypatch, tmp_path):
    app = _make_app(monkeypatch, tmp_path)
    trace = DictationTrace.create()

    app._log_perf_failure(trace, "no_pipeline")
    app._log_perf_failure(trace, "worker_exception")  # 同一次听写只记一次

    records = _read_records(app)
    assert len(records) == 1
    assert records[0]["failure_reason"] == "no_pipeline"


def test_perf_detail_falls_back_to_trace_id_for_legacy_records(tmp_path, monkeypatch):
    """旧 perf 记录没有 recording_id；归档元数据带 trace_id，应能回退匹配。"""
    import numpy as np

    from app.controller import VoiceInputApp
    from core.audio_archive import AudioArchive

    monkeypatch.setenv("WHISPER_CPP_CMD_DATA_DIR", str(tmp_path / "data"))
    app = VoiceInputApp.__new__(VoiceInputApp)
    app._logger = logging.getLogger("test")
    app._perf_log_path = str(tmp_path / "perf.jsonl")
    app.audio_archive = AudioArchive(directory=str(tmp_path / "archive"))
    # 归档里有一条 trace=legacy01 的记录
    entry = app.audio_archive.save_pending(
        np.full(1600, 0.02, dtype=np.float32), 16000,
        {"trace_id": "legacy01", "model": "m", "language": "zh"},
    )
    app.audio_archive.finish(entry, {"status": "success", "success": True})

    detail = app.get_perf_detail({"trace_id": "legacy01", "success": True})
    assert detail["has_audio"] is True
    assert detail["recording_id"] == entry.recording_id

    missing = app.get_perf_detail({"trace_id": "nosuch", "success": True})
    assert missing["has_audio"] is False
    assert missing["recording_id"] is None
