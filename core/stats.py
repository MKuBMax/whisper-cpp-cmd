"""从本地 perf.jsonl 汇总听写统计，并提供统计窗口的纯文本格式化。

汇总同时给出平均值与 p50/p95 分位数：平均值会被个别极端听写拉偏，
分位数更能代表日常体验。失败按 failure_reason 枚举分类（见
core.perf_log.FAILURE_REASONS），旧记录没有该字段时计入 unknown。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import math
import os
from typing import Iterable

from .perf_log import failure_reason_label


# 分段耗时的展示顺序与中文标签；键与 core/pipeline.py 的 mark_stage 一致。
STAGE_LABELS: tuple[tuple[str, str], ...] = (
    ("capture_stop", "停止采集"),
    ("ref_fetch", "切取系统参考"),
    ("ref_cancel", "参考消除"),
    ("preprocess", "预处理"),
    ("backend_wait", "等待模型就绪"),
    ("vad", "VAD 切分"),
    ("archive", "音频归档"),
    ("transcribe", "模型转录"),
    ("output", "输出处理"),
    ("paste", "粘贴交付"),
)

DELIVERY_LABELS: dict[str, str] = {
    "sent": "已发送到输入光标",
    "copied": "已复制到剪贴板",
    "failed": "交付失败",
    "none": "未交付",
}


@dataclass(frozen=True)
class StatsSummary:
    total: int = 0
    successful: int = 0
    failed: int = 0
    total_audio_seconds: float = 0.0
    average_processing_seconds: float = 0.0
    average_rtf: float = 0.0
    average_first_char_ms: float = 0.0
    total_text_chars: int = 0
    last_7_days: tuple[tuple[str, int], ...] = ()
    median_processing_seconds: float = 0.0
    p95_processing_seconds: float = 0.0
    median_rtf: float = 0.0
    p95_rtf: float = 0.0
    median_first_char_ms: float = 0.0
    p95_first_char_ms: float = 0.0
    failure_reasons: tuple[tuple[str, int], ...] = ()

    @property
    def success_rate(self) -> float:
        return self.successful / self.total if self.total else 0.0


def load_perf_records(path: str) -> list[dict]:
    if not path or not os.path.exists(path):
        return []
    records: list[dict] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    value = json.loads(line)
                except (TypeError, ValueError):
                    continue
                if isinstance(value, dict):
                    records.append(value)
    except OSError:
        return []
    return records


def _coerce_success(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return math.isfinite(float(value)) and bool(value)
        except (TypeError, ValueError, OverflowError):
            return False
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


def _percentile(values: list[float], q: float) -> float:
    """线性插值分位数（与 numpy 默认算法一致）；空列表返回 0.0。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * q
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[int(position)]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def summarize_perf_records(records: Iterable[dict], now: datetime | None = None) -> StatsSummary:
    rows = [row for row in records if isinstance(row, dict)]
    total = len(rows)
    successful = sum(1 for row in rows if _coerce_success(row.get("success")))
    failed = total - successful

    def number(name: str) -> list[float]:
        values: list[float] = []
        for row in rows:
            try:
                value = float(row.get(name, 0.0))
            except (TypeError, ValueError):
                continue
            if math.isfinite(value) and value >= 0:
                values.append(value)
        return values

    processing = number("processing_s")
    rtf = number("rtf")
    first_char = [value for value in number("first_char_ms") if value > 0]
    text_chars = number("text_len")

    failure_counter: Counter = Counter()
    for row in rows:
        if _coerce_success(row.get("success")):
            continue
        reason = row.get("failure_reason")
        reason = reason.strip() if isinstance(reason, str) and reason.strip() else "unknown"
        failure_counter[reason] += 1
    failure_reasons = tuple(
        sorted(failure_counter.items(), key=lambda item: (-item[1], item[0]))
    )

    reference = now or datetime.now()
    reference_timezone = reference.tzinfo
    if reference_timezone is not None:
        reference = reference.astimezone(reference_timezone).replace(tzinfo=None)
    cutoff = reference - timedelta(days=6)
    days = Counter()
    for row in rows:
        raw_ts = row.get("ts")
        try:
            timestamp = datetime.fromisoformat(str(raw_ts))
        except (TypeError, ValueError):
            continue
        if timestamp.tzinfo is not None:
            # perf.jsonl historically used local naive timestamps; accept newer
            # aware records too, normalizing them to the reference local clock
            # before comparing so a mixed file cannot crash the stats window.
            timestamp = timestamp.astimezone(reference_timezone).replace(tzinfo=None)
        if timestamp >= cutoff:
            days[timestamp.date().isoformat()] += 1
    day_values = tuple(
        (
            (reference.date() - timedelta(days=offset)).isoformat(),
            days.get((reference.date() - timedelta(days=offset)).isoformat(), 0),
        )
        for offset in range(6, -1, -1)
    )

    return StatsSummary(
        total=total,
        successful=successful,
        failed=failed,
        total_audio_seconds=sum(number("duration_s")),
        average_processing_seconds=sum(processing) / len(processing) if processing else 0.0,
        average_rtf=sum(rtf) / len(rtf) if rtf else 0.0,
        average_first_char_ms=sum(first_char) / len(first_char) if first_char else 0.0,
        total_text_chars=int(sum(text_chars)),
        last_7_days=day_values,
        median_processing_seconds=_percentile(processing, 0.5),
        p95_processing_seconds=_percentile(processing, 0.95),
        median_rtf=_percentile(rtf, 0.5),
        p95_rtf=_percentile(rtf, 0.95),
        median_first_char_ms=_percentile(first_char, 0.5),
        p95_first_char_ms=_percentile(first_char, 0.95),
        failure_reasons=failure_reasons,
    )


def format_stats(summary: StatsSummary) -> str:
    days = "  ".join(f"{day[5:]}: {count}" for day, count in summary.last_7_days)
    lines = [
        f"听写次数：{summary.total}",
        f"成功率：{summary.success_rate:.1%}（成功 {summary.successful}，失败 {summary.failed}）",
        f"累计录音：{summary.total_audio_seconds / 60:.1f} 分钟",
        f"累计输出：{summary.total_text_chars} 字符",
        f"平均处理耗时：{summary.average_processing_seconds:.2f} 秒",
        f"平均 RTF：{summary.average_rtf:.2f}x",
        f"平均首字延迟：{summary.average_first_char_ms:.0f} ms",
        f"处理耗时 p50/p95：{summary.median_processing_seconds:.2f}s / {summary.p95_processing_seconds:.2f}s",
        f"首字延迟 p50/p95：{summary.median_first_char_ms:.0f}ms / {summary.p95_first_char_ms:.0f}ms",
        f"RTF p50/p95：{summary.median_rtf:.2f}x / {summary.p95_rtf:.2f}x",
    ]
    if summary.failure_reasons:
        breakdown = "、".join(
            f"{failure_reason_label(code)} ×{count}" for code, count in summary.failure_reasons
        )
        lines.append(f"失败原因：{breakdown}")
    lines.append("")
    lines.append(f"最近 7 天：\n{days}")
    return "\n".join(lines)


def format_summary_values(summary: StatsSummary) -> dict[str, str]:
    """统计面板顶部指标区的键值对；键与窗口布局一一对应。"""
    if summary.failure_reasons:
        failures = "、".join(
            f"{failure_reason_label(code)} ×{count}"
            for code, count in summary.failure_reasons[:3]
        )
    else:
        failures = "无"
    return {
        "total": str(summary.total),
        "success": f"{summary.success_rate:.1%}（成功 {summary.successful} / 失败 {summary.failed}）",
        "processing": (
            f"{summary.median_processing_seconds:.2f}s / {summary.p95_processing_seconds:.2f}s"
        ),
        "first_char": (
            f"{summary.median_first_char_ms:.0f}ms / {summary.p95_first_char_ms:.0f}ms"
        ),
        "rtf": f"{summary.median_rtf:.2f}x / {summary.p95_rtf:.2f}x",
        "failures": failures,
    }


def _format_seconds(value: object) -> str:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(seconds) or seconds < 0:
        return "—"
    if seconds >= 1:
        return f"{seconds:.2f}s"
    return f"{seconds * 1000:.0f}ms"


def _format_ms(value: object) -> str:
    try:
        milliseconds = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(milliseconds) or milliseconds <= 0:
        return "—"
    return f"{milliseconds:.0f}ms"


def _format_rtf(value: object) -> str:
    try:
        rtf = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(rtf) or rtf < 0:
        return "—"
    return f"{rtf:.2f}x"


def _format_time(ts: object) -> str:
    text = str(ts) if ts else ""
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return text or "—"
    return parsed.strftime("%m-%d %H:%M:%S")


def format_perf_status(record: dict) -> str:
    if not _coerce_success(record.get("success")):
        return f"失败：{failure_reason_label(record.get('failure_reason'))}"
    if record.get("no_speech"):
        return "未检测到语音"
    return "成功"


def describe_perf_record(record: dict) -> dict[str, str]:
    """把一条 perf 记录转成统计表格各列的展示文本。"""
    return {
        "time": _format_time(record.get("ts")),
        "duration": _format_seconds(record.get("duration_s")),
        "processing": _format_seconds(record.get("processing_s")),
        "rtf": _format_rtf(record.get("rtf")),
        "first_char": _format_ms(record.get("first_char_ms")),
        "status": format_perf_status(record),
    }


def format_stage_breakdown(stages: object) -> list[tuple[str, str]]:
    """分段耗时 → [(中文标签, 文本)]；按流水线顺序，未知键排在最后。"""
    if not isinstance(stages, dict):
        return []
    rows: list[tuple[str, str]] = []
    seen: set[str] = set()
    for key, label in STAGE_LABELS:
        if key in stages:
            rows.append((label, _format_seconds(stages[key])))
            seen.add(key)
    for key in sorted(stages):
        if key not in seen:
            rows.append((str(key), _format_seconds(stages[key])))
    return rows


def format_perf_detail(record: dict, log_lines: Iterable[str] = (), has_audio: bool = False) -> str:
    """单次听写详情：基本信息 + 分段耗时 + 日志片段。"""
    if not isinstance(record, dict):
        record = {}
    lines = [f"时间：{_format_time(record.get('ts'))}"]
    model = record.get("model") or "—"
    language = record.get("language") or "—"
    mode = record.get("mode") or "—"
    vad = "开" if record.get("use_vad") else "关"
    lines.append(f"模型：{model}  语言：{language}  模式：{mode}  VAD：{vad}")
    lines.append(
        f"录音：{_format_seconds(record.get('duration_s'))} → "
        f"处理 {_format_seconds(record.get('processing_s'))}"
        f"（RTF {_format_rtf(record.get('rtf'))}）"
        f"  首字 {_format_ms(record.get('first_char_ms'))}"
    )
    delivery = DELIVERY_LABELS.get(str(record.get("delivery") or "none"), "未交付")
    lines.append(f"交付：{delivery}  输出：{int(record.get('text_len') or 0)} 字符")
    lines.append(f"状态：{format_perf_status(record)}")
    error = record.get("error")
    if not _coerce_success(record.get("success")) and error:
        lines.append(f"错误：{error}")
    identifiers = []
    if record.get("trace_id"):
        identifiers.append(f"trace_id：{record['trace_id']}")
    if record.get("recording_id"):
        audio_note = "有音频" if has_audio else "音频已清理"
        identifiers.append(f"归档：{record['recording_id']}（{audio_note}）")
    if identifiers:
        lines.append("  ".join(identifiers))
    breakdown = format_stage_breakdown(record.get("stages"))
    if breakdown:
        lines.append("")
        lines.append("分段耗时：")
        width = max(len(label) for label, _ in breakdown)
        for label, text in breakdown:
            lines.append(f"  {label}{' ' * (width - len(label))}  {text}")
    lines = list(lines)
    snippet = [str(line).rstrip("\n") for line in log_lines if str(line).strip()]
    if snippet:
        lines.append("")
        lines.append(f"日志片段（最近 {len(snippet)} 行）：")
        lines.extend(f"  {line}" for line in snippet)
    return "\n".join(lines)
