"""perf.jsonl 汇总测试。"""

from datetime import datetime

from core.stats import (
    describe_perf_record,
    format_perf_detail,
    format_stage_breakdown,
    format_stats,
    format_summary_values,
    summarize_perf_records,
)


def test_summarize_perf_records():
    summary = summarize_perf_records(
        [
            {
                "ts": "2026-08-28T12:00:00",
                "success": True,
                "duration_s": 4,
                "processing_s": 1,
                "rtf": 0.25,
                "first_char_ms": 500,
                "text_len": 10,
            },
            {
                "ts": "2026-08-27T12:00:00",
                "success": False,
                "duration_s": 2,
                "processing_s": 2,
                "rtf": 1.0,
                "first_char_ms": None,
                "text_len": 0,
            },
        ],
        now=datetime(2026, 8, 28, 13, 0),
    )

    assert summary.total == 2
    assert summary.successful == 1
    assert summary.failed == 1
    assert summary.total_audio_seconds == 6
    assert summary.average_processing_seconds == 1.5
    assert summary.average_rtf == 0.625
    assert summary.average_first_char_ms == 500
    assert summary.total_text_chars == 10
    assert summary.last_7_days[-1] == ("2026-08-28", 1)
    assert summary.last_7_days[-2] == ("2026-08-27", 1)


def test_format_stats_is_readable():
    text = format_stats(summarize_perf_records([]))

    assert "听写次数：0" in text
    assert "最近 7 天" in text


def test_summarize_ignores_non_finite_metrics_and_string_false():
    summary = summarize_perf_records(
        [
            {
                "success": "false",
                "processing_s": "nan",
                "rtf": "inf",
                "duration_s": "-inf",
                "first_char_ms": "nan",
                "text_len": "nan",
            },
            {"success": "true", "processing_s": 2, "rtf": 0.5, "duration_s": 1},
            "not-a-record",
        ],
        now=datetime(2026, 8, 28, 13, 0),
    )

    assert summary.total == 2
    assert summary.successful == 1
    assert summary.failed == 1
    assert summary.average_processing_seconds == 2
    assert summary.average_rtf == 0.5


def test_summarize_accepts_timezone_aware_timestamps():
    summary = summarize_perf_records(
        [{"ts": "2026-08-28T12:00:00+08:00", "success": True}],
        now=datetime.fromisoformat("2026-08-28T13:00:00+08:00"),
    )

    assert summary.last_7_days[-1] == ("2026-08-28", 1)


def test_summarize_reports_percentiles():
    records = [
        {"ts": "2026-08-28T12:00:00", "success": True, "processing_s": value, "rtf": value / 10, "first_char_ms": value * 100}
        for value in (1.0, 2.0, 3.0, 4.0)
    ]
    summary = summarize_perf_records(records, now=datetime(2026, 8, 28, 13, 0))

    assert summary.median_processing_seconds == 2.5
    assert abs(summary.p95_processing_seconds - 3.85) < 1e-9
    assert summary.median_rtf == 0.25
    assert summary.median_first_char_ms == 250.0
    assert summary.average_processing_seconds == 2.5


def test_summarize_counts_failure_reasons_sorted_by_count():
    records = [
        {"success": False, "failure_reason": "too_short"},
        {"success": False, "failure_reason": "transcribe_error"},
        {"success": False, "failure_reason": "too_short"},
        {"success": False},  # 旧记录没有 failure_reason → unknown
        {"success": True},
    ]
    summary = summarize_perf_records(records)

    assert summary.failed == 4
    codes = [code for code, _ in summary.failure_reasons]
    assert codes[0] == "too_short"
    assert summary.failure_reasons[0] == ("too_short", 2)
    assert ("unknown", 1) in summary.failure_reasons
    assert ("transcribe_error", 1) in summary.failure_reasons


def test_format_stats_includes_percentiles_and_failure_breakdown():
    records = [
        {"ts": "2026-08-28T12:00:00", "success": True, "processing_s": 1.0, "rtf": 0.2, "first_char_ms": 300},
        {"ts": "2026-08-28T12:01:00", "success": False, "failure_reason": "mic_permission"},
    ]
    text = format_stats(summarize_perf_records(records, now=datetime(2026, 8, 28, 13, 0)))

    assert "处理耗时 p50/p95" in text
    assert "首字延迟 p50/p95" in text
    assert "RTF p50/p95" in text
    assert "失败原因：缺少麦克风权限 ×1" in text


def test_format_stats_empty_has_no_failure_line():
    text = format_stats(summarize_perf_records([]))
    assert "失败原因" not in text


def test_format_summary_values_keys():
    records = [
        {"success": True, "processing_s": 1.0, "rtf": 0.2, "first_char_ms": 300, "duration_s": 2},
        {"success": False, "failure_reason": "too_short", "processing_s": 1.0, "rtf": 0.2, "first_char_ms": 300},
    ]
    values = format_summary_values(summarize_perf_records(records))

    assert values["total"] == "2"
    assert values["success"] == "50.0%（成功 1 / 失败 1）"
    assert values["processing"] == "1.00s / 1.00s"
    assert values["first_char"] == "300ms / 300ms"
    assert values["rtf"] == "0.20x / 0.20x"
    assert values["failures"] == "录音太短 ×1"


def test_format_summary_values_empty_failures():
    values = format_summary_values(summarize_perf_records([]))
    assert values["failures"] == "无"
    assert values["total"] == "0"


def test_describe_perf_record_success_row():
    record = {
        "ts": "2026-12-09T14:33:21",
        "success": True,
        "no_speech": False,
        "duration_s": 3.2,
        "processing_s": 1.05,
        "rtf": 0.33,
        "first_char_ms": 420,
    }
    cells = describe_perf_record(record)

    assert cells["time"] == "12-09 14:33:21"
    assert cells["duration"] == "3.20s"
    assert cells["processing"] == "1.05s"
    assert cells["rtf"] == "0.33x"
    assert cells["first_char"] == "420ms"
    assert cells["status"] == "成功"


def test_describe_perf_record_failure_and_no_speech_rows():
    failed = describe_perf_record({"success": False, "failure_reason": "too_short", "ts": "bad-ts"})
    assert failed["status"] == "失败：录音太短"
    assert failed["time"] == "bad-ts"
    assert failed["first_char"] == "—"

    silent = describe_perf_record({"success": True, "no_speech": True})
    assert silent["status"] == "未检测到语音"

    unknown_reason = describe_perf_record({"success": False, "failure_reason": "brand_new_code"})
    assert unknown_reason["status"] == "失败：brand_new_code"


def test_format_stage_breakdown_order_and_unknown_keys():
    stages = {
        "transcribe": 1.5,
        "mystery": 0.05,
        "capture_stop": 0.052,
        "transcribe_x": 2.0,
    }
    rows = format_stage_breakdown(stages)
    labels = [label for label, _ in rows]

    assert labels[:3] == ["停止采集", "模型转录", "mystery"]
    assert labels[3] == "transcribe_x"
    assert rows[0][1] == "52ms"
    assert rows[1][1] == "1.50s"
    assert format_stage_breakdown(None) == []
    assert format_stage_breakdown("nope") == []


def test_format_perf_detail_contains_sections_and_audio_state():
    record = {
        "ts": "2026-12-09T14:33:21",
        "model": "large-v3",
        "language": "zh",
        "mode": "quick",
        "use_vad": True,
        "duration_s": 3.2,
        "processing_s": 1.05,
        "rtf": 0.33,
        "first_char_ms": 420,
        "delivery": "sent",
        "text_len": 12,
        "success": True,
        "trace_id": "aaa11111",
        "recording_id": "rec-42",
        "stages": {"capture_stop": 0.05, "transcribe": 0.9},
        "error": None,
    }
    text = format_perf_detail(record, log_lines=["[dictation:aaa11111 press +0.1ms]"], has_audio=True)

    assert "时间：12-09 14:33:21" in text
    assert "模型：large-v3" in text
    assert "VAD：开" in text
    assert "首字 420ms" in text
    assert "交付：已发送到输入光标" in text
    assert "状态：成功" in text
    assert "trace_id：aaa11111" in text
    assert "rec-42（有音频）" in text
    assert "分段耗时：" in text
    assert "停止采集" in text
    assert "模型转录" in text
    assert "日志片段（最近 1 行）：" in text
    assert "[dictation:aaa11111 press +0.1ms]" in text


def test_format_perf_detail_failure_shows_error_and_cleaned_audio():
    record = {
        "success": False,
        "failure_reason": "transcribe_error",
        "error": "模型未加载",
        "recording_id": "rec-9",
        "delivery": "none",
        "stages": {},
    }
    text = format_perf_detail(record, has_audio=False)

    assert "状态：失败：模型识别失败" in text
    assert "错误：模型未加载" in text
    assert "rec-9（音频已清理）" in text
    assert "分段耗时：" not in text


def test_format_perf_detail_tolerates_non_dict():
    assert "暂无" not in format_perf_detail(None)
