# CmdTalk

CmdTalk 是一个本地优先的 macOS 菜单栏语音输入工具。

按住右 Command 键说话，松开后自动转写，并把文字输入到录音开始时的光标位置。
没有可编辑光标时，文字会保留在剪贴板，并在屏幕上短暂提示。

## 功能

- 使用 MLX Audio Whisper 在 Apple Silicon 本机完成语音转写，推理 worker 常驻并可自动重启
- 默认使用中文识别，并支持切换模型、识别语言和中文简繁体输出
- 默认采用“松开后一次识别”的快速模式；旧的预览配置也会在松开时安全交付最终结果
- 可选 Silero VAD 静音裁剪
- 系统音频参考消除：播放音乐时录音，只转写人声，不转写扬声器里的歌词
- 可编辑术语表，改善专有名词识别
- 支持自定义麦克风和录音热键
- 支持录音浮窗
- 支持自动粘贴和登录 macOS 后自动启动
- 首次启动使用一个原生窗口完成模型下载、权限检查和输入偏好设置
- 提供本地统计面板和 GitHub Releases 更新检查
- 支持 macOS 菜单栏运行

## 下载和使用

当前提供 Apple Silicon（arm64）测试版，可在 [Releases](https://github.com/MKuBMax/whisper-cpp-cmd/releases) 下载。

1. 将 `CmdTalk.app` 拖到“应用程序”文件夹并启动。
2. 打开“听写”页的模型下拉菜单，选择“下载 Whisper Turbo…”，等待约 1.6 GB 的模型下载完成。下载完成后 App 会自动加载模型。模型保存在：

   ```text
   ~/Library/Application Support/CmdTalk/models/
   ```

   旧 GGML 模型不能由 MLX Audio 使用；新模型目录含 `cmdtalk_model.json`、`config.json` 和 safetensors 权重。
3. 按窗口提示允许麦克风和辅助功能权限。辅助功能权限用于监听右 Command 和确认当前输入框；输入监控权限只在系统要求时补充开启。
4. 在任意可编辑输入框中按住右 Command 说话，松开后文字会输入到录音开始时的光标。桌面、Finder、密码框等无法确认光标的位置会自动复制到剪贴板。
5. 从菜单栏图标或 Dock 重新打开主窗口，可切换麦克风、识别语言、模型和其他偏好。默认语言为“中文”；需要中英混合内容时可手动选择“自动识别（多语言）”。模型下拉菜单也可重新加载 Turbo，或在下载期间取消下载。

模型下载页面：[MLX Whisper Large v3 Turbo](https://huggingface.co/mlx-community/whisper-large-v3-turbo-asr-fp16)

启用 VAD 时，App 在 MLX worker 中加载 MLX Audio Silero VAD；实时预览也复用同一 worker。首次运行需要下载 Whisper 模型，VAD 权重会在首次需要时单独下载。识别完成后，模型和音频都留在本机。停止录音后还会做一次保守的空录音保护：只跳过数字静音/无效采样，模型返回的非空结果不会因为置信度被拦截。

“统计面板”读取本地 `logs/perf.jsonl`，展示听写次数、成功率、处理耗时/首字延迟/RTF 的 p50 与 p95、失败原因分类和最近 7 天使用量；选中单次听写可查看分段耗时、关联音频和日志片段。所有数据都在本机，不会上报。App 默认每天后台检查一次 GitHub Releases，只有发现新版本才提示；可以在设置窗口关闭自动检查。

## 权限

首次运行通常需要允许：

- 麦克风
- 辅助功能

首次开启“系统音频参考消除”时，还需要允许屏幕录制权限。系统音频参考只抓系统输出声音，不录画面，用于抵消扬声器串入麦克风的音乐。

如果右 Command 没有反应，请在“系统设置 → 隐私与安全性”中确认当前的 `CmdTalk.app` 已获得辅助功能权限；系统若单独要求输入监控，再按窗口提示开启。菜单栏和主窗口中的权限状态可以帮助确认当前授权情况。

默认测试包使用 ad hoc 签名，首次打开可能需要在“系统设置 → 隐私与安全性”中点击“仍要打开”。正式发布时可用 Apple Developer ID 签名并公证，见下方“签名和公证”。

## 开发与发布

### 本地开发（默认）

前提是已准备好项目 `.venv-arm64` 环境，包含 py2app 和运行依赖（见[Python 环境](docs/project-memory/project-python-env.md)）。启动脚本负责构建 App，不负责创建 Python 环境。在项目根目录运行：

```bash
bash run_dev_app.sh
```

脚本会先停止正在运行的正式版和旧 DEV，再重新构建并启动 DEV App。DEV 与正式版同一时间只运行一个；修改源码后重新运行此命令即可加载改动。裸 Python 启动方式 `run_dev.sh` 已下线。

| 版本 | App 位置 | 启动方式 |
| --- | --- | --- |
| DEV 开发版 | `<项目目录>/build/dev/CmdTalkDev.app` | 在项目根目录运行 `bash run_dev_app.sh` |
| 正式版 | `/Applications/CmdTalk.app` | 从“应用程序”文件夹打开已安装的 App |

切回已经安装的正式版时，先退出 DEV，再从“应用程序”打开正式版，无需重新打包。

DEV App 保存在项目目录，脚本不会把它安装到“应用程序”文件夹。它使用 py2app alias 模式，直接引用项目源码和 `.venv-arm64`，仅用于本机开发，不用于分发。构建产物不提交 Git；开发环境准备好后，无论首次构建还是清理产物后，运行上面的命令即可生成。

要在 Finder 中找到 DEV App，可在项目根目录运行：

```bash
open -R build/dev/CmdTalkDev.app
```

也可以在 Finder 按 `⌘⇧G`，输入 `<项目目录>/build/dev/` 的实际路径。

DEV 与正式版使用不同的 App 身份，麦克风和辅助功能权限需要分别授权；两者默认共用 `~/Library/Application Support/CmdTalk/` 中的配置、日志和历史。模型和历史的实际路径以配置中的路径为准。

启动后等待 10–15 秒，再确认进程持续存活且本次启动的日志出现“应用已启动，进入事件循环”。具体位置和检查命令见[开发与部署流程](docs/project-memory/project-dev-workflow.md)与[重启后的验证](docs/project-memory/restart-verify-process.md)。

### 正式发布（需要明确授权）

只有明确准备发布或安装正式版时，才进行本机 standalone 打包与安装（会替换 `/Applications` 中的 App）：

```bash
bash ship_app.sh
```

`ship_app.sh` 会调用 `build_app.sh`/`package_app.sh` 生成 standalone 包，替换 `/Applications/CmdTalk.app` 并启动。日常开发、调试和功能试用使用上面的 DEV 入口；代码提交不会自动触发发布。

在发布模式下，只构建 standalone 分发包、不替换 `/Applications`：

```bash
bash build_app.sh
```

构建机需要 Apple Silicon、macOS 27 或更新版本、项目 `.venv-arm64` 和网络连接。生成的 zip 位于：

```text
release/CmdTalk-macOS-arm64.zip
```

分发包已经包含 Python、MLX Audio、MLX 和推理依赖，但不包含约 1.6 GB 的 Whisper 模型；首次启动时由 App 从 Hugging Face 下载模型。同事不需要安装 Homebrew。

版本号统一保存在仓库根目录的 `VERSION`（当前值以该文件为准）。构建时可以用 `CMDTALK_VERSION=1.2.3` 临时覆盖；必须是三段 SemVer，预发布标签可选。旧变量 `WHISPER_CPP_CMD_VERSION` 仍兼容。

### 签名和公证

没有 Apple Developer ID 时，`package_app.sh` 会生成可校验完整性的 ad hoc 签名包。正式分发时，在已登录 Apple 账号且钥匙串中有 `Developer ID Application` 证书的构建机上设置：

```bash
export CMDTALK_SIGNING_IDENTITY="Developer ID Application: Your Name (TEAMID)"
export CMDTALK_NOTARY_PROFILE="cmdtalk-notary"
export CMDTALK_NOTARIZE=true
bash package_app.sh
```

`CMDTALK_NOTARY_PROFILE` 是用 `xcrun notarytool store-credentials` 保存到钥匙串的 profile 名称。脚本会在公证完成后 stapling，并重新验证 App；未设置 `CMDTALK_NOTARIZE=true` 时只签名不提交公证。旧版 `WHISPER_CPP_CMD_*` 构建变量仍可用。

更新器只对 standalone App 生效，不会替换开发用 alias 包。下载时检查 GitHub HTTPS 重定向、zip 路径/符号链接、App 结构和 `codesign --verify --deep --strict`；已配置 Developer ID 的安装还要求新包与当前 App 使用同一个 Team ID。当前 App 退出后由 App 内独立 helper 完成替换，保留 `.previous`；新版本无法启动时会保留 `.failed.*` 并自动恢复旧版本。

## 隐私

录音和转写全部在本机完成，音频和转写文本不会上传，也没有遥测和云端 LLM。首次下载模型需要联网；模型、配置、历史记录和日志保存在本机：

```text
~/Library/Application Support/CmdTalk/
```

为排查识别问题，App 会保存每次录音的原始音频、交给本地识别引擎的处理后音频，以及启用 VAD 时的实际语音片段音频，同时保存识别结果和模型、语言、VAD 等元数据。音频为 WAV，元数据为 JSON；目录最多保留最近 10 条逻辑记录，新记录写入后自动删除更早的记录。从菜单栏“最近语音记录”中选择一条，可分别播放原始、送入引擎和 VAD 后音频；子菜单底部可以在 Finder 中打开或手动删除文件。归档保存在：

```text
~/Library/Application Support/CmdTalk/audio-recordings/
```

## License

本项目使用 [MIT License](LICENSE)。第三方组件和模型说明见 [THIRD_PARTY_NOTICES.txt](distribution/THIRD_PARTY_NOTICES.txt)。
