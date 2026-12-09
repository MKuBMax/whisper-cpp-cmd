"""C3: perf 日志单测。"""

import json
import logging
import os

from core.perf_log import append_perf_log


# ---------------- append_perf_log ----------------

def test_append_writes_valid_json(tmp_path):
    path = str(tmp_path / "perf.jsonl")
    append_perf_log(path, {"ts": "2026-06-28T12:00:00", "model": "large-v3", "rtf": 0.3})
    lines = open(path, encoding="utf-8").read().splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["model"] == "large-v3" and rec["rtf"] == 0.3


def test_append_appends_multiple(tmp_path):
    path = str(tmp_path / "perf.jsonl")
    append_perf_log(path, {"i": 1})
    append_perf_log(path, {"i": 2})
    lines = open(path, encoding="utf-8").read().splitlines()
    assert len(lines) == 2
    assert [json.loads(l)["i"] for l in lines] == [1, 2]


def test_append_creates_missing_dir(tmp_path):
    path = str(tmp_path / "sub" / "perf.jsonl")
    append_perf_log(path, {"ok": True})
    assert os.path.exists(path)


def test_append_handles_unicode(tmp_path):
    path = str(tmp_path / "perf.jsonl")
    append_perf_log(path, {"text": "你好世界"})
    rec = json.loads(open(path, encoding="utf-8").read())
    assert rec["text"] == "你好世界"


# ---------------- controller._log_perf ----------------

class _FakeResult:
    recording_duration = 2.5
    processing_time = 1.0
    rtf = 0.4
    text = "你好"
    success = True
    first_char_ms = 432.19
    recording_id = "rec-42"
    failure_reason = None
    delivery = "sent"
    stages = {"capture_stop": 0.05, "transcribe": 0.8}
    error = None


class _FakeTrace:
    trace_id = "abc12345"


def _make_app():
    from app.controller import VoiceInputApp
    from config.settings import Settings
    app = VoiceInputApp.__new__(VoiceInputApp)
    app.settings = Settings()
    app.settings.use_vad = True
    app._logger = logging.getLogger("test")
    app._perf_log_path = "/tmp/test_perf.jsonl"
    return app


def test_log_perf_builds_full_record(monkeypatch):
    captured = []
    monkeypatch.setattr("app.controller.append_perf_log", lambda path, rec: captured.append(rec))
    app = _make_app()
    trace = _FakeTrace()
    app._log_perf(_FakeResult(), trace)
    assert len(captured) == 1
    rec = captured[0]
    assert rec["trace_id"] == "abc12345"
    assert rec["model"] == app.settings.current_model
    assert rec["mode"] == "quick"
    assert rec["use_vad"] is True
    assert rec["duration_s"] == 2.5
    assert rec["processing_s"] == 1.0
    assert rec["rtf"] == 0.4
    assert rec["text_len"] == 2
    assert rec["first_char_ms"] == 432.2
    assert rec["success"] is True
    assert rec["recording_id"] == "rec-42"
    assert rec["delivery"] == "sent"
    assert rec["failure_reason"] is None
    assert rec["stages"]["transcribe"] == 0.8
    assert "ts" in rec
    # 写入后 trace 标记为已记录，防止失败路径重复计数
    assert trace.perf_logged is True


def test_log_perf_tolerates_legacy_results_without_new_fields(monkeypatch):
    captured = []
    monkeypatch.setattr("app.controller.append_perf_log", lambda path, rec: captured.append(rec))
    app = _make_app()

    class LegacyResult:
        recording_duration = 1.0
        processing_time = 0.5
        rtf = 0.5
        text = "旧"
        success = True

    app._log_perf(LegacyResult(), None)
    rec = captured[0]
    assert rec["first_char_ms"] is None
    assert rec["recording_id"] is None
    assert rec["delivery"] is None
    assert rec["failure_reason"] is None
    assert rec["stages"] == {}
    assert rec["error"] is None


def test_log_perf_truncates_long_error(monkeypatch):
    captured = []
    monkeypatch.setattr("app.controller.append_perf_log", lambda path, rec: captured.append(rec))
    app = _make_app()

    class FailedResult(_FakeResult):
        success = False
        failure_reason = "transcribe_error"
        error = "错" * 500

    app._log_perf(FailedResult(), _FakeTrace())
    rec = captured[0]
    assert len(rec["error"]) == 200
    assert rec["failure_reason"] == "transcribe_error"


def test_log_perf_failure_writes_failed_record(monkeypatch):
    captured = []
    monkeypatch.setattr("app.controller.append_perf_log", lambda path, rec: captured.append(rec))
    app = _make_app()
    trace = _FakeTrace()

    app._log_perf_failure(trace, "mic_permission", error="请先在权限页允许麦克风")

    assert len(captured) == 1
    rec = captured[0]
    assert rec["success"] is False
    assert rec["failure_reason"] == "mic_permission"
    assert rec["trace_id"] == "abc12345"
    assert rec["duration_s"] == 0.0
    assert rec["first_char_ms"] is None
    assert rec["stages"] == {}
    assert rec["error"] == "请先在权限页允许麦克风"
    assert trace.perf_logged is True


def test_log_perf_failure_dedupes_per_trace(monkeypatch):
    captured = []
    monkeypatch.setattr("app.controller.append_perf_log", lambda path, rec: captured.append(rec))
    app = _make_app()
    trace = _FakeTrace()

    app._log_perf_failure(trace, "recording_start_failed")
    app._log_perf_failure(trace, "worker_exception")  # 同一 trace 不应重复计数

    assert len(captured) == 1
    assert captured[0]["failure_reason"] == "recording_start_failed"


def test_log_perf_failure_survives_write_errors(monkeypatch):
    def boom(path, rec):
        raise OSError("disk full")
    monkeypatch.setattr("app.controller.append_perf_log", boom)
    app = _make_app()
    app._log_perf_failure(_FakeTrace(), "no_pipeline")  # 不应抛异常


def test_log_perf_swallows_errors(monkeypatch):
    """写 perf 失败不应影响听写主流程。"""
    def boom(path, rec):
        raise OSError("disk full")
    monkeypatch.setattr("app.controller.append_perf_log", boom)
    app = _make_app()
    app._log_perf(_FakeResult(), _FakeTrace())  # 不应抛异常
