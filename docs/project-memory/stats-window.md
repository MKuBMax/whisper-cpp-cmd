# 听写统计面板

2026-12-31 按主窗口的界面语言重排；数据来源和表格结构不变。

## 数据来源

- 全部来自本机 `logs/perf.jsonl`，经 controller 的 `get_perf_records` / `get_perf_summary` /
  `get_perf_detail` 读取；不上网、不上传。
- 概览指标由 `core.stats.summarize_perf_records` 汇总，行文案由 `format_summary_values`
  给出，表格单元格由 `describe_perf_record` 给出。改字段要同时看
  [听写可观测性](perf-observability.md) 里的字段同步禁区。
- 记录顺序是新→旧，第 0 行是最近一次。

## 窗口结构（2026-12-31 重排）

- 尺寸 760×640，内容与主窗口同一套令牌：`ui.theme` 取配色，`ui.chrome.ChromeKit`
  画卡片、字距标签和 chip。**不要在 `ui/stats_window.py` 里再写颜色或 hover/pressed 逻辑。**
- 页面骨架：标题（21pt，`TRACKING_DISPLAY`）+ 一行说明数据来源 + 自绘 hairline，
  右上角是「刷新」chip。往下三张玻璃卡片：概览、最近听写、单次听写详情。
- 概览是 3 列 2 行的「指标名 + 值」，指标名用 `TRACKING_KICKER`。
- 表头自绘（10pt + kicker 字距），`setHeaderView_(None)`：默认 `NSTableHeaderCell`
  在玻璃卡片上压不住，字号也对不上。表格背景设成透明，否则会在卡片上挖一个洞。
- 按钮走 `_chip`，所以可见文字不在 `NSButton.title` 上；改文案要动 `_chip_parts`
  或重建 chip，不要 `setTitle_`。
- 窗口固定 Dark Aqua（`theme.style_window`）。以前没设外观，系统浅色下统计面板是浅的、
  主窗口是深的，同一个 App 两种窗口。

## 测试

- `tests/test_stats_window.py`：表格列数、概览取值、单元格文案、选中联动详情与音频按钮、
  空记录占位。
- `tests/test_ui_language.py`：两个窗口共用令牌、Dark Aqua、三张玻璃卡片、表格透明背景、
  chip 语言、`ChromeKit` 的 ObjC 回调转发。

## 验收

2026-12-31 用户在真实 DEV App 中验收通过，没有提出问题。验收前屏幕锁定，所以这一轮
没有截图归档。若后续发现表格在玻璃卡片上对比度不够，先调 `theme` 里的实色令牌，
不要给表格单独写回一个不透明底色。