#!/usr/bin/env python3
"""
听写链路追踪上下文。

除 trace_id 前缀外还记录：
- 松键时刻（released_at）：首字延迟 first_char_ms 的度量起点；
- perf_logged：本次听写是否已写入 perf.jsonl，防止失败路径重复计数。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import os
import time
import uuid

from config.paths import logs_dir


TRACE_LOG_NAME = "whisper-cpp-cmd.log"
TRACE_LOG_TAIL_BYTES = 1_000_000


@dataclass
class DictationTrace:
    trace_id: str
    started_at: float
    started_wall: datetime
    released_at: float | None = None
    perf_logged: bool = False

    @classmethod
    def create(cls) -> "DictationTrace":
        return cls(
            trace_id=uuid.uuid4().hex[:8],
            started_at=time.perf_counter(),
            started_wall=datetime.now(),
        )

    def mark_released(self) -> None:
        """记录松键时刻；幂等，以第一次标记为准。

        正常路径由监听线程在收到 release 事件时标记；事件丢失时
        watchdog 恢复路径与 worker 兜底也会调用，互相不覆盖时间戳。
        """
        if self.released_at is None:
            self.released_at = time.perf_counter()

    def since_release_ms(self) -> float | None:
        """距松键的毫秒数；未标记松键时返回 None。"""
        if self.released_at is None:
            return None
        return (time.perf_counter() - self.released_at) * 1000.0

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self.started_at) * 1000.0

    def prefix(self, stage: str | None = None) -> str:
        stage_part = f" {stage}" if stage else ""
        return f"[dictation:{self.trace_id}{stage_part} +{self.elapsed_ms():.1f}ms]"


def read_trace_log_lines(trace_id: str, max_lines: int = 40) -> list[str]:
    """从应用日志（含一份轮转备份）截取某个 trace 的相关行，供统计详情展示。"""
    if not trace_id or not isinstance(trace_id, str):
        return []
    marker = f"[dictation:{trace_id}"
    directory = logs_dir()
    for name in (TRACE_LOG_NAME, f"{TRACE_LOG_NAME}.1"):
        matched = [
            line.rstrip("\n")
            for line in _read_log_tail(os.path.join(directory, name))
            if marker in line
        ]
        if matched:
            return matched[-max_lines:]
    return []


def _read_log_tail(path: str, max_bytes: int = TRACE_LOG_TAIL_BYTES) -> list[str]:
    try:
        size = os.path.getsize(path)
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            if size > max_bytes:
                handle.seek(size - max_bytes)
                handle.readline()  # 丢弃可能被截断的首行
            return handle.readlines()
    except OSError:
        return []
