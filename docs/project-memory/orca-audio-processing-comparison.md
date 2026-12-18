# ORCA 与 WhisperCppCmd 音频处理对比

本文记录对 ORCA（[stablyai/orca](https://github.com/stablyai/orca)）当前 GitHub 实现的只读源码核对，并与本项目当前代码默认值对比。包含 ORCA 本地 Whisper 与云端路径；源码会持续变化，涉及实现时应重新核对链接。

## 调用方式与模型驻留图

![ORCA 与 WhisperCppCmd 本地 Whisper 调用方式、驻留与卸载对比](orca-local-whisper-lifecycle.png)

## 关键结论

- ORCA 的 Whisper Tiny、Whisper Large v3 Turbo 是本地模型选项；云端转写是 OpenAI 或 OpenAI 兼容服务选项。选择云端时，音频会上传到配置的服务。
- ORCA 本地 Whisper 由 `transcribe-cpp` 在本机推理，样本按模型采样率重采样；本地 recognizer 未做峰值/响度归一化。
- ORCA 本地 Silero VAD 用于停顿切分；VAD 文件落盘后自动启用，尚未下载或不可用时回退为长度/停止时解码。
- ORCA 云端客户端负责把录音块重采样到 16 kHz、编码为单声道 PCM16 WAV 并上传。该客户端代码没有做峰值归一化、静音裁剪或客户端 VAD。
- 本项目默认在本机以 16 kHz 采集，先可选系统音频参考消除，再执行带峰值阈值的归一化，最后提交给本机 whisper-server。VAD 默认关闭。
- 语言方面，本项目默认固定传 `zh`；ORCA 的云端客户端只在上层提供语言时才传语言字段。不能仅凭云端客户端代码断言 ORCA 全局默认语言是什么，且用户可在 Voice 设置中选择语言。

## 默认值逐项对照

| 项目 | ORCA 本地 Whisper | 本项目默认 |
|---|---|---|
| 模型执行位置 | 本机 `transcribe-cpp`，GGUF 模型在本机加载；Whisper Tiny / Large v3 Turbo | 本机 whisper.cpp `whisper-server`，模型文件本地加载 |
| 输入采样率 | 按输入样本率重采样到模型采样率；目录模型为 16 kHz | 采集配置为 16,000 Hz |
| 重采样方式 | `stt-audio-resample.ts` 线性插值 | 默认采集即 16 kHz，通常无需额外重采样 |
| 波形归一化 | recognizer 路径未做峰值或响度归一化 | `ProcessorConfig.normalize=True`；峰值大于 0.02 时除以峰值归一化，否则保留原幅度 |
| VAD / 停顿分段 | Silero VAD 独立于 Whisper 模型。模型文件可用时自动加载；不可用时回退。语音阈值 0.5，静音阈值 0.35，静音 0.6 秒切段，预滚 0.4 秒，最短语音 0.25 秒 | `use_vad=False`；开启后使用 Silero VAD，由 whisper-server 执行 |
| 静音处理 | VAD 分段时，段前最多保留 0.4 秒预滚，静音达到 0.6 秒结束短语 | `remove_silence=False`；默认不裁剪首尾静音 |
| 系统回声/串音参考消除 | 未见对应步骤 | `ref_cancel=False`；用户开启时在 Processor 归一化之前执行参考消除 |
| 语言 | Voice 设置选择；本地 recognizer 仅在所选语言受模型支持时传给模型，否则省略 | 默认 `zh`，随本机服务启动参数 `-l zh` 传递 |
| 提示词 | 支持时可传术语上下文 prompt；不是音频归一化 | 默认中文转写提示可作为模型初始 prompt 传入，并可能附加术语表 |
| 数据位置 | 本机录音与本机推理 | 本机录音与本机推理 |

## 处理顺序

### ORCA 本地 Whisper

1. 本机 speech worker 加载 GGUF 模型和 `transcribe-cpp` session。
2. 输入浮点样本按模型采样率重采样；路径不执行峰值/响度归一化。
3. 本机 Silero VAD 在有模型文件时检测语音和停顿，保留 0.4 秒预滚；静音概率连续低于 0.35 达 0.6 秒时结束一个短语。VAD 文件不可用时仍可识别，但短语提交时机退化为长度上限或停止录音。
4. 语言从 Voice 设置取得，仅当模型能力支持时传入；模型结果在本机增量提交，停顿时完成短语插入。

### ORCA 云端（补充）

1. 录音浮点块重采样到 16 kHz，最多累计 10 分钟。
2. 编码为单声道 PCM16 WAV；编码裁剪超出浮点范围的样本，不做响度归一化。
3. multipart 上传到配置的云端目标；配有 API Key 时使用 Bearer 认证。
4. 读取 JSON 响应中的 `text`；上传客户端本身不做 VAD。

### WhisperCppCmd

1. sounddevice/audio worker 以 16 kHz 采集麦克风。
2. 检查空录音；若开启参考消除，在 Processor 归一化之前运行系统音频参考消除。
3. Processor 默认执行带 0.02 峰值门槛的峰值归一化；静音裁剪默认关闭。
4. 若启用 VAD，whisper-server 使用 Silero VAD；默认关闭。
5. WAV 经本机 HTTP `/inference` 发送到本机 whisper-server，使用本机模型识别。
6. 默认识别语言为 `zh`；结果与观测数据保存在本机。

## 语言设置的边界

ORCA 设置提供 Dictation language。本地 recognizer 将设置值与模型支持语言匹配后传给模型；无匹配值则省略。本项目默认 `language="zh"`，在 whisper-server 启动命令中传入 `-l zh`，用户可在应用设置更改。云端语言字段行为见本专题的云端客户端源码，不代表本地路径。

本项目设置默认 `language="zh"`，在 whisper-server 启动命令中固定传入 `-l zh`。用户可在应用设置更改识别语言。

## 相关源码

- ORCA [云端转写客户端](https://github.com/stablyai/orca/blob/main/src/main/speech/openai-transcription-client.ts)：重采样后的样本累计、PCM16 WAV、multipart 字段、语言字段、Bearer 认证、JSON 响应。
- ORCA [本地 Whisper recognizer](https://github.com/stablyai/orca/blob/main/src/main/speech/stt-transcribe-cpp-recognizer.ts)：`transcribe-cpp` 模型/session、语言匹配、重采样与 VAD 接线。
- ORCA [Silero VAD 停顿分段器](https://github.com/stablyai/orca/blob/main/src/main/speech/stt-vad-pause-segmenter.ts)：概率阈值、静音切段、预滚、最短语音和失败回退。
- ORCA [VAD 模型管理](https://github.com/stablyai/orca/blob/main/src/main/speech/speech-vad-model.ts)：VAD 文件后台下载与缺失时处理。
- ORCA [重采样实现](https://github.com/stablyai/orca/blob/main/src/main/speech/stt-audio-resample.ts)：线性插值到目标采样率。
- ORCA [云端目标解析](https://github.com/stablyai/orca/blob/main/src/main/speech/cloud-transcription-target.ts)：OpenAI 固定端点与兼容服务 URL、模型名和 Key。
- ORCA [模型目录](https://github.com/stablyai/orca/blob/main/src/main/speech/model-catalog.ts)：区分本地 Whisper 与云端模型。
- 本项目：`config/settings.py`、`core/pipeline.py`、`core/processor.py`、`core/model.py`、`core/vad_audio.py`。
- 本项目专题：[扬声器串扰与系统参考消除](music-bleed-ref-cancel.md)、[最近识别音频归档](audio-archive.md)。
