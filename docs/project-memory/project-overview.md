# 项目概览与架构

CmdTalk 是一个 macOS 本地语音输入菜单栏 App，使用 Python + py2app，目标平台是 Apple Silicon。

核心流程：

1. 按住右 Command。
2. 使用 sounddevice 录音。
3. 把处理后的 WAV 交给常驻 MLX Audio worker，在 Apple Silicon 本地运行 Whisper。
4. 在当前光标处插入文本，按 iTerm2 原生、CGEvent、System Events、AX 等路径逐级回退。
5. 使用 OpenCC 做简繁归一。
6. 经过保守的空录音保护后写入 history.json，并把性能记录追加到 perf.jsonl。

模型位于 models/，当前推荐 `whisper-large-v3-turbo-asr-fp16`。旧 GGML 文件不会被当作可用模型。

## 核心代码区域

- app/controller.py：应用协调器和状态机，当前仍是较大的单体文件。
- ui/status_bar.py：菜单栏 NSMenu。
- ui/overlay_window.py：录音浮窗。
- core/pipeline.py、core/model.py、core/mlx_worker.py：转写管线和可重启的 MLX Audio 推理进程。
- core/vad_audio.py：用 MLX Audio Silero VAD 时间戳截取语音片段。
- core/audio_source.py、core/audio_worker.py：采集客户端和隔离的音频 worker。
- core/clipboard.py：剪贴板与文本插入。
- core/output.py：输出格式化、历史记录和日志。
- core/audio_quality.py：VAD 之外的数字静音/无效采样检查。
- core/stats.py、core/update_checker.py：统计汇总和 GitHub Release 更新检查。
- config/settings.py：活配置。

## 硬约束

- 本地优先：音频和文本不上传。
- 推理只通过本地 worker IPC，不启动 HTTP 推理服务；模型权重在 App Support 中常驻，闲置释放时退出 worker 释放 Metal 内存。
- whisper.cpp、ggml 和 Homebrew whisper runtime 已从项目运行依赖和 standalone 包移除。
- 单用户、单人维护。
- 优先最小、可回滚的改动。
- 不为了不可能场景增加复杂错误处理。
- 不引入强制云端 LLM、常驻麦克风或额外重依赖来解决局部问题。
