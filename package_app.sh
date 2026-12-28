#!/bin/bash
# 构建 Apple Silicon standalone 分发包。模型首次启动时由 App 本地下载。
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_NAME="CmdTalk"
ARM64_PYTHON="${CMDTALK_PYTHON:-$PROJECT_DIR/.venv-arm64/bin/python}"
RELEASE_DIR="$PROJECT_DIR/release"
PACKAGE_NAME="$APP_NAME-macOS-arm64"
PACKAGE_DIR="$RELEASE_DIR/$PACKAGE_NAME"
ZIP_PATH="$RELEASE_DIR/$PACKAGE_NAME.zip"
SIGNING_IDENTITY="${CMDTALK_SIGNING_IDENTITY:-}"
NOTARY_PROFILE="${CMDTALK_NOTARY_PROFILE:-}"
NOTARIZE="${CMDTALK_NOTARIZE:-false}"
VERSION_OVERRIDE="${CMDTALK_VERSION:-}"
WORK_DIR="$(mktemp -d "/tmp/$APP_NAME.distribution.XXXXXX")"
PY2APP_BUILD_DIR="$WORK_DIR/py2app-build"
PY2APP_DIST_DIR="$WORK_DIR/py2app-dist"
ICON_SOURCE="$PROJECT_DIR/icons/app_icon.png"
ICON_ASSET_DIR="$PROJECT_DIR/.py2app-assets"
ICON_PATH="$ICON_ASSET_DIR/${APP_NAME}.icns"
ICONSET_DIR="$WORK_DIR/${APP_NAME}.iconset"
MLX_NAMESPACE_SHIM=""

cleanup() {
    if [ -n "$MLX_NAMESPACE_SHIM" ]; then
        rm -f "$MLX_NAMESPACE_SHIM"
    fi
    rm -rf "$WORK_DIR"
}
trap cleanup EXIT

case "$NOTARIZE" in
    true|TRUE|yes|YES|1)
        if [ -z "$SIGNING_IDENTITY" ] || [ -z "$NOTARY_PROFILE" ]; then
            echo "❌ 公证需要 CMDTALK_SIGNING_IDENTITY 和 CMDTALK_NOTARY_PROFILE。" >&2
            exit 1
        fi
        if ! command -v xcrun >/dev/null 2>&1 || ! xcrun notarytool help >/dev/null 2>&1; then
            echo "❌ 公证需要包含 notarytool 的 Xcode Command Line Tools。" >&2
            exit 1
        fi
        if ! command -v spctl >/dev/null 2>&1; then
            echo "❌ 公证验收需要 macOS spctl。" >&2
            exit 1
        fi
        ;;
esac

if ! command -v codesign >/dev/null 2>&1; then
    echo "❌ standalone 分发包需要 codesign（Xcode Command Line Tools）。" >&2
    exit 1
fi
if [ -n "$SIGNING_IDENTITY" ]; then
    if ! command -v security >/dev/null 2>&1 || ! security find-identity -v -p codesigning 2>/dev/null \
        | grep -Fq "\"$SIGNING_IDENTITY\""; then
        echo "❌ 钥匙串中找不到指定的 codesigning identity：$SIGNING_IDENTITY" >&2
        exit 1
    fi
fi
if [ "$(uname -m)" != "arm64" ]; then
    echo "❌ 当前只构建 Apple Silicon 包（需要在 arm64 Mac 上运行）。" >&2
    exit 1
fi
if [ ! -x "$ARM64_PYTHON" ]; then
    echo "❌ 找不到项目 Python：$ARM64_PYTHON" >&2
    echo "   请按 docs/project-memory/project-python-env.md 安装依赖。" >&2
    exit 1
fi
if [ -n "$VERSION_OVERRIDE" ]; then
    if ! "$ARM64_PYTHON" -c \
        'import re, sys; pattern = r"^v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*)?$"; raise SystemExit(0 if re.fullmatch(pattern, sys.argv[1]) else 1)' \
        "$VERSION_OVERRIDE"; then
        echo "❌ CMDTALK_VERSION 必须是三段 SemVer（例如 1.2.3-beta.1）。" >&2
        exit 1
    fi
fi

sign_app() {
    local app_path="$1"
    if [ -n "$SIGNING_IDENTITY" ]; then
        codesign --force --deep --options runtime --timestamp --sign "$SIGNING_IDENTITY" "$app_path"
    else
        codesign --force --deep --sign - "$app_path"
    fi
}

# standalone 构建用当前 PNG 重新生成 icns，避免沿用旧图标。
mkdir -p "$ICON_ASSET_DIR" "$ICONSET_DIR"
if [ -f "$ICON_SOURCE" ]; then
    for size in 16 32 128 256 512; do
        sips -z "$size" "$size" "$ICON_SOURCE" --out "$ICONSET_DIR/icon_${size}x${size}.png" >/dev/null
        sips -z "$((size * 2))" "$((size * 2))" "$ICON_SOURCE" --out "$ICONSET_DIR/icon_${size}x${size}@2x.png" >/dev/null
    done
    iconutil -c icns "$ICONSET_DIR" -o "$ICON_PATH"
fi

rm -rf "$RELEASE_DIR"
mkdir -p "$PACKAGE_DIR"
cd "$PROJECT_DIR"
# MLX ships `mlx` as a PEP 420 namespace package. py2app 0.28 cannot resolve
# namespace roots in its package collector, so add a temporary initializer while
# it copies the full package (including core.so and mlx/lib resources).
MLX_PACKAGE_DIR="$("$ARM64_PYTHON" -c 'import importlib.util; s = importlib.util.find_spec("mlx"); print(next(iter(s.submodule_search_locations), "") if s else "")')"
if [ -n "$MLX_PACKAGE_DIR" ] && [ -d "$MLX_PACKAGE_DIR" ] && [ ! -e "$MLX_PACKAGE_DIR/__init__.py" ]; then
    MLX_NAMESPACE_SHIM="$MLX_PACKAGE_DIR/__init__.py"
    : > "$MLX_NAMESPACE_SHIM"
fi
"$ARM64_PYTHON" setup.py py2app \
    --dist-dir "$PY2APP_DIST_DIR" \
    --bdist-base "$PY2APP_BUILD_DIR"

ditto "$PY2APP_DIST_DIR/$APP_NAME.app" "$PACKAGE_DIR/$APP_NAME.app"
FINAL_APP="$PACKAGE_DIR/$APP_NAME.app"

BUNDLE_ALIAS="$(/usr/libexec/PlistBuddy -c 'Print :PyOptions:alias' \
    "$FINAL_APP/Contents/Info.plist" 2>/dev/null || true)"
if [ "$BUNDLE_ALIAS" != "false" ]; then
    echo "❌ py2app 没有生成 standalone App（PyOptions:alias=$BUNDLE_ALIAS）。" >&2
    exit 1
fi
if [ ! -d "$FINAL_APP/Contents/Frameworks/Python.framework" ] || \
    [ ! -d "$FINAL_APP/Contents/Resources/lib" ]; then
    echo "❌ standalone App 缺少内置 Python.framework 或 Resources/lib。" >&2
    exit 1
fi
while IFS= read -r -d '' link; do
    link_target="$(readlink "$link")"
    case "$link_target" in
        "$PROJECT_DIR"|"$PROJECT_DIR"/*|"$ARM64_PYTHON"|"$ARM64_PYTHON"/*)
            echo "❌ standalone App 仍包含指向项目环境的链接：$link -> $link_target" >&2
            exit 1
            ;;
    esac
done < <(find "$FINAL_APP" -type l -print0)

if [ -n "$VERSION_OVERRIDE" ]; then
    printf '%s\n' "$VERSION_OVERRIDE" >"$FINAL_APP/Contents/Resources/VERSION"
    chmod 644 "$FINAL_APP/Contents/Resources/VERSION"
fi
cp "$PROJECT_DIR/distribution/README.md" "$PACKAGE_DIR/README.md"
cp "$PROJECT_DIR/distribution/Prepare CmdTalk.command" "$PACKAGE_DIR/Prepare CmdTalk.command"
cp "$PROJECT_DIR/distribution/THIRD_PARTY_NOTICES.txt" "$PACKAGE_DIR/THIRD_PARTY_NOTICES.txt"
chmod +x "$PACKAGE_DIR/Prepare CmdTalk.command"

sign_app "$FINAL_APP"
codesign --verify --deep --strict "$FINAL_APP"
if find "$FINAL_APP" -type f \( -name '*whisper-server*' -o -name '*libwhisper*' -o -name '*libggml*' \) -print -quit | grep -q .; then
    echo "❌ standalone App 仍包含 whisper.cpp/ggml 运行时文件。" >&2
    exit 1
fi
if find "$FINAL_APP" -type f -name '*.so' -exec file {} \; | grep -v 'arm64' >/dev/null; then
    echo "❌ standalone App 存在非 arm64 Python 扩展。" >&2
    exit 1
fi

ditto -c -k --norsrc --noextattr --noqtn --keepParent "$PACKAGE_DIR" "$ZIP_PATH"
if unzip -Z1 "$ZIP_PATH" | grep -Eq '(^|/)(\._|__MACOSX/)'; then
    echo "❌ 分发 zip 包含 Finder AppleDouble 元数据：$ZIP_PATH" >&2
    exit 1
fi

case "$NOTARIZE" in
    true|TRUE|yes|YES|1)
        echo "正在提交 Apple notarization..."
        xcrun notarytool submit "$ZIP_PATH" --keychain-profile "$NOTARY_PROFILE" --wait
        xcrun stapler staple "$FINAL_APP"
        xcrun stapler validate "$FINAL_APP"
        codesign --verify --deep --strict "$FINAL_APP"
        spctl --assess --type execute --verbose "$FINAL_APP"
        rm -f "$ZIP_PATH"
        ditto -c -k --keepParent "$PACKAGE_DIR" "$ZIP_PATH"
        ;;
esac

echo
echo "✅ 已生成 standalone 分发包："
echo "   App：$FINAL_APP"
echo "   Zip：$ZIP_PATH"
echo "   引擎：MLX Audio（推理依赖已内置，Whisper 模型首次启动时本地下载）"
if [ -n "$SIGNING_IDENTITY" ]; then
    echo "   签名：Developer ID（$SIGNING_IDENTITY）"
else
    echo "   签名：ad hoc（未配置 Developer ID）"
fi
if [[ "$NOTARIZE" =~ ^(true|TRUE|yes|YES|1)$ ]]; then
    echo "   公证：已提交并 stapled"
else
    echo "   公证：未启用"
fi
