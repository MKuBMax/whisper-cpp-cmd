#!/bin/bash
# 开发模式：构建并启动本地 DEV 启动器 App（py2app alias，引用源码）。
# 不替换 /Applications/CmdTalk.app；正式发布仍走 ship_app.sh。
# DEV 与正式版共用正式版数据目录（~/Library/Application Support/CmdTalk
# 下的 config.json、日志、历史；模型与历史路径由 config 内的绝对路径决定），
# 同时只跑一个：启动 DEV 前先停掉正式版和旧 DEV。
# 用法：bash run_dev_app.sh
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
DEV_APP_NAME="CmdTalkDev"
DEV_APP="$PROJECT_DIR/build/dev/${DEV_APP_NAME}.app"
DEV_EXECUTABLE="$DEV_APP/Contents/MacOS/$DEV_APP_NAME"
FORMAL_MATCH="/Applications/CmdTalk.app/Contents/MacOS/CmdTalk"
ARM64_PYTHON="${CMDTALK_PYTHON:-${WHISPER_CPP_CMD_PYTHON:-$PROJECT_DIR/.venv-arm64/bin/python}}"
BUILD_DIR="$PROJECT_DIR/.py2app-build-dev"
DIST_DIR="$PROJECT_DIR/.py2app-dist-dev"
ICON_SOURCE="$PROJECT_DIR/icons/app_icon.png"
ICONSET_DIR="$PROJECT_DIR/.py2app-assets/CmdTalk.iconset"
ICON_PATH="$PROJECT_DIR/.py2app-assets/CmdTalk.icns"

echo "==> 停止正式版和旧 DEV（DEV 与正式版同时只跑一个）"
bash "$PROJECT_DIR/scripts/single_instance.sh" || exit 1

if [ ! -x "$ARM64_PYTHON" ]; then
  echo "❌ 找不到项目 Python：$ARM64_PYTHON" >&2
  exit 1
fi

# Source edits need only a restart. Reuse the bundle so TCC sees a stable launcher.
cd "$PROJECT_DIR"
mkdir -p "$ICONSET_DIR"
for size in 16 32 128 256 512; do
  sips -z "$size" "$size" "$ICON_SOURCE" --out "$ICONSET_DIR/icon_${size}x${size}.png" >/dev/null
  sips -z "$((size * 2))" "$((size * 2))" "$ICON_SOURCE" --out "$ICONSET_DIR/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET_DIR" -o "$ICON_PATH"
DEV_BUILD_FINGERPRINT="$("$ARM64_PYTHON" - <<'PYBUILD'
import hashlib
import importlib.metadata
import pathlib
import sys
fingerprint = hashlib.sha256()
for name in ("setup_dev.py", "app_bootstrap.py", "VERSION", ".py2app-assets/CmdTalk.icns"):
    path = pathlib.Path(name)
    fingerprint.update(name.encode())
    fingerprint.update(path.read_bytes() if path.exists() else b"missing")
fingerprint.update((sys.executable + sys.version + importlib.metadata.version("py2app")).encode())
print(fingerprint.hexdigest())
PYBUILD
)"
DEV_PREVIOUS_FINGERPRINT="$(cat "$DEV_APP/Contents/dev-build-fingerprint" 2>/dev/null || true)"
if [ ! -x "$DEV_EXECUTABLE" ] || [ "$DEV_BUILD_FINGERPRINT" != "$DEV_PREVIOUS_FINGERPRINT" ]; then
  # alias 构建只写 build/dev，不碰 release/ 和 /Applications。
  rm -rf "$BUILD_DIR" "$DIST_DIR" "$DEV_APP"
  "$ARM64_PYTHON" setup_dev.py py2app -A \
    --dist-dir "$DIST_DIR" \
    --bdist-base "$BUILD_DIR" >/tmp/whisper_dev_app_build.log 2>&1 || {
    tail -30 /tmp/whisper_dev_app_build.log >&2
    exit 1
  }
  ditto "$DIST_DIR/$DEV_APP_NAME.app" "$DEV_APP"
  printf '%s\n' "$DEV_BUILD_FINGERPRINT" > "$DEV_APP/Contents/dev-build-fingerprint"
else
  echo "==> 复用 DEV 启动器（保留权限身份，加载最新源码）"
fi

BUNDLE_ALIAS="$(/usr/libexec/PlistBuddy -c 'Print :PyOptions:alias' \
  "$DEV_APP/Contents/Info.plist" 2>/dev/null || true)"
if [ "$BUNDLE_ALIAS" != "true" ]; then
  echo "❌ DEV App 不是 alias 模式（PyOptions:alias=$BUNDLE_ALIAS），拒绝启动。" >&2
  exit 1
fi

echo "==> 启动 DEV App：$DEV_APP"
open "$DEV_APP"
echo "✅ DEV App 已启动（alias 引用源码，改完代码重跑本脚本即生效）"
echo "   首次运行需在系统设置中为 CmdTalkDev 允许麦克风和辅助功能。"
