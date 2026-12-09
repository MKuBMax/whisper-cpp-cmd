#!/usr/bin/env python3
"""
结构化性能日志（JSONL）：每次听写追加一行，作为延迟/RTF 度量基线。

追加写、不轮转——logs/ 已 gitignore，体积增长很慢（~150B/次），
需要时可手动清空 perf.jsonl。

记录字段（新增字段对旧记录向后兼容，读取方一律用 .get()）：
- 基础：ts / trace_id / model / language / mode / use_vad / duration_s /
  processing_s / rtf / text_len / no_speech / first_char_ms / success
- 扩展：recording_id（音频归档互链）、failure_reason（失败原因枚举）、
  delivery（sent/copied/failed/none）、stages（分段耗时，秒）、error（截断文本）

trace_id 与音频归档元数据里的 trace_id 相同，recording_id 与归档
recording_id 相同，两个方向都能关联到同一次听写。
"""

import json
import os
import threading

_lock = threading.Lock()

# 失败原因枚举：pipeline 与 controller 共用，统计窗口据此分类展示。
# 新增原因必须同时在这里登记，读取方对未知代码回退为原值。
FAILURE_REASONS: dict[str, str] = {
    # pipeline.stop_recording 内部
    "not_recording": "未录音",
    "no_audio": "没有录音数据",
    "too_short": "录音太短",
    "invalid_audio": "录音数据无效",
    "transcribe_error": "模型识别失败",
    "exception": "流水线处理异常",
    # controller 按键链路（未进入 pipeline 的失败）
    "no_pipeline": "管线未就绪",
    "mic_permission": "缺少麦克风权限",
    "recording_start_failed": "录音启动失败",
    "release_exception": "释放处理异常",
    "worker_exception": "按键处理异常",
    # 旧记录或未知来源
    "unknown": "未分类",
}


def failure_reason_label(code: object) -> str:
    """把失败原因代码转成可读标签；未知代码回退为原值。"""
    if not isinstance(code, str) or not code.strip():
        return FAILURE_REASONS["unknown"]
    code = code.strip()
    return FAILURE_REASONS.get(code, code)


def truncate_error(error: object, limit: int = 200) -> str | None:
    """错误文本截断后写入 perf 记录，避免超长堆栈撑爆日志。"""
    if error is None:
        return None
    text = str(error).strip()
    if not text:
        return None
    return text[:limit]


def append_perf_log(path: str, record: dict) -> None:
    """追加一行 JSON 到 perf 日志（线程安全）。"""
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
    with _lock:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
            f.flush()
