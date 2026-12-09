# 听写可观测性：perf.jsonl 扩展字段与统计面板

2026-12-09 落地。目标：把"哪段慢、哪段丢、为什么失败"从翻日志变成看数据，
服务真机验收和日常使用诊断。本地优先，所有数据都在本机，不上报。

## 数据链路

三层数据以 `trace_id` 互链：

- `logs/perf.jsonl`：每次听写一行聚合度量（controller `_log_perf` / `_log_perf_failure` 写入）。
- `core/dictation_trace.py`：trace_id 前缀贯穿日志各阶段；`released_at` 记录松键时刻，
  `perf_logged` 防止同一次听写在多个失败处理路径重复计数。
- `audio-recordings/`：归档元数据里已有 `trace_id`；perf 记录新增 `recording_id`，
  两个方向都能关联到同一次听写的音频。

## perf 记录字段（新增部分）

旧记录缺新字段时读取方一律 `.get()` 回退，统计窗口对旧数据兼容
（首字延迟显示 `—`、失败原因计入"未分类"）。

- `first_char_ms`：松键 → 交付完成（粘贴/复制返回）。只在 pipeline 实际调用
  `clipboard.insert` 且 trace 标记过松键时有值；未粘贴、无文本或失败时为 `null`。
- `stages`：分段耗时（秒），键与 `core/pipeline.py` 的 `mark_stage` 一致：
  `capture_stop / ref_fetch / ref_cancel / preprocess / backend_wait / vad / archive /
  transcribe / output / paste`。早退路径携带已发生的分段。
- `failure_reason`：枚举见 `core/perf_log.py` 的 `FAILURE_REASONS`。pipeline 内部失败
  （not_recording / no_audio / too_short / invalid_audio / transcribe_error / exception）
  由 `PipelineResult.failure_reason` 携带；未进入 pipeline 的按键链路失败
  （no_pipeline / mic_permission / recording_start_failed / release_exception /
  worker_exception）由 controller `_log_perf_failure` 写入。
- `delivery`：`sent / copied / failed / none`，来自 `clipboard.last_delivery`，
  只在尝试粘贴时取值，避免读到上一次听写的残留状态。
- `recording_id`、`error`（截断 200 字符）。

## 松键标记点（首字延迟的起点）

`mark_released()` 幂等、第一次生效：监听线程 `_on_release` 最先标记；
事件丢失时 watchdog `_check_hotkey_release` 补标记；worker `_handle_release`
开头兜底。三处共用同一时间戳语义，不会互相覆盖。

## 统计窗口

`ui/stats_window.py`：概览指标（次数、成功率、处理耗时/首字延迟/RTF 的 p50/p95、
失败原因 top3）+ 最近 100 条听写表格（cell-based NSTableView）+ 单次详情
（分段耗时、归档关联、按 trace_id 从日志尾部截取的相关行）。详情里
"打开对应音频"复用既有的音频归档播放窗口；归档只保留最近 10 条，
更早的记录显示"音频已清理"。

格式化逻辑都在 `core/stats.py` 纯函数里（`format_summary_values`、
`describe_perf_record`、`format_stage_breakdown`、`format_perf_detail`），
窗口只做 AppKit 绑定，便于无 GUI 回归。

## 维护边界

- 新增失败原因必须同时登记 `FAILURE_REASONS`，统计侧对未知代码回退原值。
- `stages` 键改名要同步 `core/stats.py` 的 `STAGE_LABELS`，否则详情里显示原始键。
- `_log_perf_failure` 的 `perf_logged` 去重不要移除：按键链路 press/release/worker
  多处都会触达失败处理，去掉后一次按键可能记多条失败、污染成功率。
- 首字延迟只在真实交付时记录；不要用"输出处理完成"冒充交付，二者语义不同。
- 日志片段读取限制在尾部 1MB、最多 40 行，且只查当前日志和一份轮转备份；
  不要改成全量扫描。
