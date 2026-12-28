# CmdTalk macOS（Apple Silicon）

这是 Apple Silicon macOS standalone 分发包。运行时包含 Python、MLX Audio、MLX 和所需推理依赖；Whisper 模型不随 App 提供，首次启动时从 Hugging Face 下载到本机。当前 MLX wheel 要求 macOS 27 或更新版本。

## 安装和首次运行

1. 把 CmdTalk.app 拖到“应用程序”文件夹（也可以直接在当前目录运行）。
2. 双击 CmdTalk.app，在“听写”页打开模型下拉菜单并选择“下载 Whisper Turbo…”。模型约 1.6 GB，完整下载后可以离线识别；下载完成后 App 会自动加载模型。下载文件保存在：

   `~/Library/Application Support/CmdTalk/models/whisper-large-v3-turbo-asr-fp16/`

3. 按窗口提示允许麦克风和辅助功能权限。辅助功能权限用于监听右 Command 和确认当前输入框；输入监控权限只在系统要求时补充开启。
4. 在任意可编辑输入框中按住右 Command 说话，松开后文字会输入到录音开始时的光标。桌面、Finder、密码框等无法确认光标的位置会自动复制到剪贴板。
5. 从菜单栏图标或 Dock 重新打开主窗口，可切换麦克风、识别语言、中文输出方式、快捷键和其他输入偏好。默认语言为中文，需要中英混合内容时可手动选择“自动识别（多语言）”。

默认识别模型：[MLX Whisper Large v3 Turbo](https://huggingface.co/mlx-community/whisper-large-v3-turbo-asr-fp16)。旧 GGML 模型不能直接用于 MLX Audio；可从模型下拉菜单下载或切换本地模型，下载进行中也可从该菜单取消。

启用 VAD 后，MLX Audio 会在首次使用时下载 Silero 权重。VAD 使用阈值 0.5、最短语音 250 ms、静音合并 100 ms、语音边界扩展 30 ms。录音浮窗实时预览和正式转写共用常驻 MLX worker。

## 运行时数据和隐私

可变数据保存在 `~/Library/Application Support/CmdTalk/`，包括模型、配置、历史、术语表、日志和最近识别音频。卸载 App 不会自动删除这些数据。

模型下载需要联网。音频和转写文本留在本机，不会发送到云端。

## macOS 安全提示

默认构建使用 ad hoc 签名，未配置 Developer ID 时可能需要在“系统设置 → 隐私与安全性”中手动允许打开。当前只支持 Apple Silicon（arm64）。

## 正式签名和公证

在构建机钥匙串中准备 `Developer ID Application` 证书，并先用 `xcrun notarytool store-credentials cmdtalk-notary ...` 保存公证凭据，然后执行：

```bash
CMDTALK_SIGNING_IDENTITY="Developer ID Application: Your Name (TEAMID)" \
CMDTALK_NOTARY_PROFILE="cmdtalk-notary" \
CMDTALK_NOTARIZE=true \
bash package_app.sh
```

脚本会签名 App、提交 zip、公证完成后 stapling，并验证最终包。没有证书或 profile 时不要打开 `CMDTALK_NOTARIZE`。

仓库根目录的 `VERSION` 是版本唯一来源；临时发布版本可通过 `CMDTALK_VERSION=1.2.3` 覆盖（必须是三段 SemVer）。

## 更新

「检查更新…」会检查 GitHub Releases。存在匹配的 arm64 zip 且签名校验通过时，可下载并在退出当前 App 后安装；开发用 alias 包不会自动替换。更新器校验 HTTPS 下载、zip 路径、App 结构和签名连续性；新版本无法启动时会恢复旧版本。
