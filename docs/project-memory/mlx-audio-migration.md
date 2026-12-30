# MLX Audio 推理引擎

更新于 2026-12-28。CmdTalk 的 Whisper 推理和 Silero VAD 已从 whisper.cpp 迁移到 MLX Audio。应用不再调用 `whisper-cli` 或 `whisper-server`，standalone 包也不再带入 ggml/whisper 动态库。

## 运行方式

- `core/model.py` 通过 JSON Lines stdin/stdout IPC 管理 `core/mlx_worker.py`。DEV 使用 `.venv-arm64/bin/python -m core.mlx_worker`；standalone App 通过自身启动器和 `--cmdtalk-mlx-worker` 启动相同 worker。
- worker 是独立常驻进程，Whisper 和按需加载的 VAD 共用一个 MLX/Metal context。这样保持推理与 UI、音频采集 worker 隔离，也能通过终止 worker 释放 Metal 内存或打断卡住的推理。
- 加载模型时先下载到同一 models 目录下的临时目录，完整校验 `config.json` 和 safetensors 权重后写入 `cmdtalk_model.json`，最后原子改名。App 只列出 manifest 有效的 MLX 模型。
- Hugging Face 辅助缓存设在 `~/Library/Application Support/CmdTalk/models/huggingface/`。Whisper 权重目前约 1.61 GB，不随 standalone 包分发。

## 处理链路

1. 既有隔离 audio worker 采集 16 kHz 单声道音频。
2. 开启系统音频参考消除时，按已验收的常驻 sysref + STFT Wiener + 频点相干流程先消除扬声器串音。
3. 现有 Processor 再执行归一化与静音处理。
4. 开启 VAD 时，MLX Audio Silero VAD 在本地 worker 运行；时间戳裁剪后的 speech-only WAV 送给 Whisper，并和预处理音频一起归档。预览功能也用相同 VAD worker。
5. Whisper 使用当前中文/自动语言设置和 initial prompt；VAD 后音频不超过 2 秒时关闭时间戳解码，并只让高重复压缩率触发重解码。较长音频保留时间戳，并沿用压缩率与平均对数概率两种回退条件。温度候选为 `0.0, 0.2, 0.4, 0.6, 0.8, 1.0`。候选仍交给现有简繁转换、历史和粘贴流程，不做重复文本过滤。

VAD 参数沿用 MLX Audio Silero 默认值并在调用时明确传入：阈值 `0.5`、最短语音 `250 ms`、最短静音合并 `100 ms`、语音边界扩展 `30 ms`。VAD 权重只有启用 VAD 或实时预览第一次请求时才下载。

## 超时和恢复

- 推理超时由 `transcription_timeout` 和现有 watchdog 共同约束。watchdog 调用 `ModelEngine.interrupt_backend()` 时直接终止 MLX worker，让 Metal context 和模型内存一同释放。
- 下一次 `ensure_loaded()` 按保存的模型目录、语言和 prompt 重启 worker。模型文件不重新下载。
- 若热键开始录音时 worker 已释放，App 在麦克风采集成功后启动后台预热；录音和模型加载并行。松键后的预处理阶段等待这次预热完成，避免把冷加载时间留到最终转写请求后。实时预览在同一窗口等待模型就绪再解码。
- App 启动时按 PPID 清理 crash/kill -9 后遗留的 `--cmdtalk-mlx-worker`。旧版 `whisper-server` 仅保留启动期兼容清理，不再用于识别。
- 空闲自动释放同样退出 worker；下次唤醒会重新加载模型。

## 依赖与约束

- 使用 `mlx-audio[stt]==0.6.13`、MLX 和项目 Python 3.14 arm64 环境。
- 当前依赖解析出的 MLX wheel 面向 macOS 27 或更新版本；Intel Mac 不支持。
- standalone 构建通过 py2app 携带 MLX Audio 和 Python 依赖，不需要 Homebrew whisper-cpp、ggml、CMake 或 libomp。
- 用户磁盘上的旧 `ggml-*.bin` 不会被 CmdTalk 删除，但不会被新模型管理器识别或加载。

## 验收重点

- 纯逻辑测试覆盖模型 manifest、取消/失败时临时目录清理、VAD 时间戳裁剪、worker 协议、重启和 watchdog 中断。
- 真机冒烟需分别确认 worker 能导入 MLX、能从模型目录加载 Whisper、能识别中文音频、能按需加载 Silero VAD，以及释放/重载后 worker PID 与内存状态正确。
- 打包检查确认 standalone App 无 `whisper-server`、`libwhisper` 或 `libggml` 文件，运行不依赖 Homebrew；模型不打入 zip。

## 本机验收记录

2026-12-28，Apple Silicon / macOS 27.3.1，`mlx-audio 0.6.13`：

- 394 项 pytest 全部通过；`compileall`、`git diff --check` 和 shell 语法检查通过。
- 下载并校验 `whisper-large-v3-turbo-asr-fp16`（约 1.62 GB）。5.22 秒系统中文 TTS 音频被识别为“你好,CMD Talk,本地语音识别功能测试。”；推理耗时 3.00 秒。这只验证了转写链路，不代表真实语音准确率基准；样例中的逗号仍是半角。
- Whisper worker 冷加载耗时 3.59 秒。首次 Silero VAD（含首次权重下载）耗时 8.68 秒，识别出 2 段语音。
- 释放后 worker PID 从 66667 更换为 66671，1.18 秒完成模型重载；重新转写和 VAD 均通过。
- 通过 `bash run_dev_app.sh` 启动 DEV App；主程序进入事件循环，MLX worker 成功加载同一模型。standalone 发布包未构建，本次保持开发模式。
- 随后检查到一次 1.28 秒录音被模型扩写成 223 字“下期”循环。用同一归档音频做了直接推理 A/B：1.214 秒 VAD 裁剪音频 + App 实际 34 字 initial prompt + `temperature=0.0`，得到 223 字循环，压缩率 31.86；同一 VAD 音频去掉 prompt 或在前面补回 66 ms 静音都不循环，未裁剪模型输入 + 同一 prompt 也不循环。这表明短 VAD 输入与 instruction 风格 prompt 的组合触发了异常。
- 该次历史对照中 worker 显式传入 `temperature=0.0`，MLX Audio 因而只运行温度 0 的一次解码；虽然压缩率远高于其 2.4 阈值，温度列表中没有后续候选可回退。用默认温度列表时循环消失，但当时输出变成另一段无关文本，因此单独开启 fallback 不能视为准确率已验证。
- 2026-12-30：按用户要求启用完整温度候选列表，并通过本地 worker IPC 重跑 DEV 配置下的 6 段归档 Whisper 音频。重复扩写指标定义为输出至少 30 字且重复三字片段占比不低于 50%；第一次 worker 对照为 0/6，但 0.702 秒样本有一次输出 279 字、重复三字占比 0.026。再测时同一 0.702 秒音频在带时间戳完整回退下出现 34 字重复（重复度 0.625），说明采样结果并不稳定。
- Whisper 会把不足 30 秒的音频补进 30 秒编码窗口。对 0.702 秒样本，完整温度回退的 10 次独立解码都返回了超过实际录音时长的结束时间，范围 4.26–29.98 秒；温度 1.0 的单次解码也出现 12.66–18.86 秒结束时间。这给短音频扩写提供了直接机制证据：时间戳解码能把静音补齐区当作可继续生成的时间轴，高温候选可能在此区间继续采样。关闭时间戳后，同一短音频输出回到 7–9 字、结束时间与音频时长一致；6 段对照中重复判定为 0/6，但另一段 2.676 秒音频输出 54 字。因此关闭时间戳是待评估方向，不能据此认定短句扩写已解决。
- 完整回退仍有明显语义风险：同一短录音的候选长度和结束时间大幅变化，最初一次出现 279 字；有限到 `0.4` 的温度列表在对照中仍出现重复，只保留术语表的 prompt 也曾产生 222 字重复。归档没有人工参考文本，无法给这些候选评分。未新增或扩展任何输出过滤。
- 按用户要求，2026-12-30 起 DEV worker 对不超过 2 秒的模型输入关闭时间戳解码，阈值按传入 worker 的 VAD 后音频数组时长判断。用真实 worker IPC 重跑同一组 6 段：0.70、1.22、1.89 秒 3 段使用无时间戳解码；2.16、2.68、2.81 秒 3 段保留时间戳。此次 6 段均未超过 50 字、未达到重复扩写判定；中位请求耗时 1.58 秒、最慢 4.69 秒。现有无声判断没有改变任何输出。解码输出不做文本长度或重复过滤。
- 随后进一步调整短句回退：对不超过 2 秒的输入传入 `logprob_threshold=None`，保留默认压缩率阈值 2.4；这样短句只会在解码确实高度重复时触发温度回退，低平均对数概率单独不再把候选推到高温。真实 worker IPC 重跑 6 段，字符数依次为 11、7、11、16、2、28；重复扩写 0/6、超过 50 字 0/6，现有静音判断没有改动输出。中位请求耗时 0.56 秒，最慢 5.03 秒（较长输入仍使用原回退路径）。短句输出仍是原始模型候选，不做后处理过滤。
- 2026-12-30 DEV App 实际试用：启动后用户测试了 10 次短句。原录音时长 0.592–1.456 秒，VAD 后 0.302–1.006 秒；全部成功，输出长度 2–13 字，重复三字片段占比均为 0。9 次模型耗时为 0.338–0.367 秒，另 1 次为 1.054 秒；现有无声判断均未拦截输出。
