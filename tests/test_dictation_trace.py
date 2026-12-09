"""听写链路追踪上下文单测：松键时刻、perf 去重标记与日志片段读取。"""

import time

from core.dictation_trace import DictationTrace, read_trace_log_lines


def test_mark_released_is_idempotent_and_first_wins():
    trace = DictationTrace.create()
    assert trace.released_at is None
    assert trace.since_release_ms() is None

    trace.mark_released()
    first = trace.released_at
    assert first is not None
    time.sleep(0.001)
    trace.mark_released()  # watchdog 兜底重复标记不应覆盖
    assert trace.released_at == first
    assert trace.since_release_ms() > 0


def test_perf_logged_defaults_false():
    trace = DictationTrace.create()
    assert trace.perf_logged is False


def test_read_trace_log_lines_filters_by_trace_id(tmp_path, monkeypatch):
    monkeypatch.setattr("core.dictation_trace.logs_dir", lambda: str(tmp_path))
    (tmp_path / "whisper-cpp-cmd.log").write_text(
        "\n".join(
            [
                "2026-12-09 14:33:20,100 INFO [T] x: [dictation:aaa11111 press +0.1ms]",
                "2026-12-09 14:33:20,200 INFO [T] x: [dictation:bbb22222 press +0.2ms]",
                "2026-12-09 14:33:21,100 INFO [T] x: [dictation:aaa11111 release +1.0ms]",
                "no trace here",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    lines = read_trace_log_lines("aaa11111")
    assert len(lines) == 2
    assert all("dictation:aaa11111" in line for line in lines)
    assert read_trace_log_lines("missing") == []
    assert read_trace_log_lines("") == []
    assert read_trace_log_lines(None) == []


def test_read_trace_log_lines_caps_and_falls_back_to_rotation(tmp_path, monkeypatch):
    monkeypatch.setattr("core.dictation_trace.logs_dir", lambda: str(tmp_path))
    (tmp_path / "whisper-cpp-cmd.log").write_text("current log only\n", encoding="utf-8")
    (tmp_path / "whisper-cpp-cmd.log.1").write_text(
        "\n".join(f"[dictation:ccc33333 line {i} +{i}.0ms]" for i in range(60)) + "\n",
        encoding="utf-8",
    )

    lines = read_trace_log_lines("ccc33333", max_lines=10)
    assert len(lines) == 10
    assert lines[-1].endswith("+59.0ms]")


def test_read_trace_log_lines_missing_file_returns_empty(tmp_path, monkeypatch):
    monkeypatch.setattr("core.dictation_trace.logs_dir", lambda: str(tmp_path))
    assert read_trace_log_lines("aaa11111") == []
