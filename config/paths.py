#!/usr/bin/env python3
"""运行时路径。

裸源码运行（run_dev.sh / pytest）把配置、模型和日志放在仓库根目录。
py2app standalone 正式包和本地 DEV alias 包都把可变数据放到用户的
``~/Library/Application Support/CmdTalk``，两者共用同一套数据，
DEV 的 bundle 身份仅用于系统授权隔离。首次启动时会把旧的
``WhisperCppCmd`` 数据目录原子迁移到新目录，并保留旧路径兼容链接。
"""

from __future__ import annotations

import os
import shutil
import sys
from typing import Optional


APP_NAME = "CmdTalk"
DEV_APP_NAME = "CmdTalkDev"
DEV_BUNDLE_ID = "com.mkbm.cmdtalk.dev"
LEGACY_DATA_DIR_NAME = "WhisperCppCmd"
DATA_DIR_ENV = "CMDTALK_DATA_DIR"
LEGACY_DATA_DIR_ENV = "WHISPER_CPP_CMD_DATA_DIR"
CLI_PATH_ENV = "CMDTALK_WHISPER_CLI"
LEGACY_CLI_PATH_ENV = "WHISPER_CPP_CMD_WHISPER_CLI"


def project_root() -> str:
    """返回源码项目根目录。"""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _bundle_resource_path() -> str:
    """返回 py2app 设置的资源目录，非 App 进程返回空字符串。"""
    candidate = os.environ.get("RESOURCEPATH", "")
    if candidate and os.path.isdir(candidate):
        return os.path.realpath(candidate)
    return ""


def is_standalone_bundle() -> bool:
    """判断当前是否运行在 py2app standalone App 中。

    alias 包没有自己的 ``Resources/lib`` 和 ``Contents/Frameworks``；这两个
    目录是 standalone 包的稳定特征，也避免仅凭 ``sys.frozen`` 误判开发包。
    """
    resource_dir = _bundle_resource_path()
    if not resource_dir:
        return False
    return (
        os.path.isdir(os.path.join(resource_dir, "lib"))
        and os.path.isdir(
            os.path.join(resource_dir, os.pardir, "Frameworks", "Python.framework")
        )
    )


def resource_root() -> str:
    """返回只读资源根目录（源码根目录或 App 的 Contents/Resources）。"""
    if is_standalone_bundle():
        return _bundle_resource_path()
    return project_root()


def is_dev_bundle() -> bool:
    """判断当前是否运行在本地 DEV alias App 中。

    DEV 包与正式版共用同一套数据目录，bundle 身份仅用于系统授权隔离。
    alias 包没有 Resources/lib 和 Frameworks/Python.framework，但 __boot__.py
    存在；裸源码运行没有 RESOURCEPATH。两者都不满足 standalone 条件。"""
    resource_dir = _bundle_resource_path()
    if not resource_dir:
        return False
    if is_standalone_bundle():
        return False
    bundle_id = ""
    plist_path = os.path.join(
        os.path.dirname(resource_dir), "Info.plist"
    )
    try:
        import plistlib

        with open(plist_path, "rb") as stream:
            bundle_id = str(plistlib.load(stream).get("CFBundleIdentifier", ""))
    except (OSError, ValueError):
        bundle_id = ""
    if bundle_id == DEV_BUNDLE_ID:
        return True
    app_dir = os.path.dirname(os.path.dirname(resource_dir))
    return os.path.basename(app_dir) == f"{DEV_APP_NAME}.app"


def runtime_root() -> str:
    """返回可写运行时数据根目录。"""
    override = os.environ.get(DATA_DIR_ENV) or os.environ.get(LEGACY_DATA_DIR_ENV)
    if override:
        return os.path.abspath(os.path.expanduser(override))
    if is_standalone_bundle() or is_dev_bundle():
        return _bundle_data_root()
    return project_root()


def _bundle_data_root() -> str:
    """返回 CmdTalk 数据目录，并在需要时迁移旧版目录。

    rename 在同一卷上是原子的；旧路径随后作为相对 symlink 保留，便于尚未
    更新的 WhisperCppCmd 安装继续读取同一份配置和模型。
    """
    support_dir = os.path.expanduser("~/Library/Application Support")
    current = os.path.join(support_dir, APP_NAME)
    legacy = os.path.join(support_dir, LEGACY_DATA_DIR_NAME)
    if os.path.lexists(current):
        return current
    if not os.path.isdir(legacy) or os.path.islink(legacy):
        return current

    try:
        os.rename(legacy, current)
    except OSError:
        # 新路径不可创建时继续使用现有数据，不能让升级导致设置丢失。
        return legacy

    try:
        os.symlink(APP_NAME, legacy, target_is_directory=True)
    except OSError:
        # 若兼容链接无法创建，尽量恢复旧路径并继续使用它，避免旧安装
        # 因一次目录迁移而失去模型和配置。
        try:
            os.rename(current, legacy)
            return legacy
        except OSError:
            pass
    return current


def logs_dir() -> str:
    return os.path.join(runtime_root(), "logs")


def audio_archive_dir() -> str:
    """返回最近识别音频的本地归档目录。"""
    return os.path.join(runtime_root(), "audio-recordings")


def models_dir() -> str:
    return os.path.join(runtime_root(), "models")


def config_path() -> str:
    return os.path.join(runtime_root(), "config.json")


def history_path() -> str:
    return os.path.join(runtime_root(), "history.json")


def glossary_path() -> str:
    return os.path.join(runtime_root(), "glossary.txt")


def resource_path(*parts: str) -> str:
    return os.path.join(resource_root(), *parts)


def update_helper_path() -> Optional[str]:
    """查找 standalone 包内或源码目录中的更新替换 helper。"""
    candidates = (
        resource_path("update_app.sh"),
        resource_path("distribution", "update_app.sh"),
    )
    for path in candidates:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def app_executable() -> Optional[str]:
    """返回当前 py2app App 自身的可执行文件路径。

    alias 和 standalone 都会设置 ``RESOURCEPATH``；区别只在资源布局，
    因此登录启动需要的可执行文件路径可以共用这条解析逻辑。
    DEV 包的可执行文件名为 CmdTalkDev，正式包为 CmdTalk，
    按 bundle 实际名称解析，避免 DEV 误报正式版路径。
    """
    resource_dir = _bundle_resource_path()
    if not resource_dir:
        return None
    macos_dir = os.path.join(resource_dir, os.pardir, "MacOS")
    candidates = (DEV_APP_NAME, APP_NAME)
    for name in candidates:
        path = os.path.realpath(os.path.join(macos_dir, name))
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def bundled_whisper_cli_path() -> Optional[str]:
    """返回 App 内置的 whisper-cli；开发包没有该资源时返回 None。"""
    path = resource_path("whisper-runtime", "bin", "whisper-cli")
    if os.path.isfile(path) and os.access(path, os.X_OK):
        return path
    return None


def default_whisper_cli_path() -> str:
    """按「显式环境变量 → App 内置 → 常见本机安装」顺序找 whisper-cli。"""
    override = os.environ.get(CLI_PATH_ENV) or os.environ.get(LEGACY_CLI_PATH_ENV)
    if override:
        return os.path.abspath(os.path.expanduser(override))

    bundled = bundled_whisper_cli_path()
    if bundled:
        return bundled

    candidates = [
        "/opt/homebrew/bin/whisper-cli",
        "/usr/local/bin/whisper-cli",
        shutil.which("whisper-cli"),
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate

    # 保留一个清晰、可诊断的默认值；真正加载时会给出缺少二进制的错误。
    return "/opt/homebrew/bin/whisper-cli"


def ensure_runtime_dirs() -> None:
    """创建 App 需要的可写目录。"""
    os.makedirs(logs_dir(), exist_ok=True)
    os.makedirs(models_dir(), exist_ok=True)
