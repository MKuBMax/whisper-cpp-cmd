#!/usr/bin/env python3
"""GUI 进程的 UTF-8 兜底。

CmdTalk 由 LaunchServices 启动时没有 TTY，也没有可靠的 ``LANG``/``LC_CTYPE``。
py2app standalone 包内置的解释器在这种情况下把首选编码当成 ASCII（实测
``PYTHONUTF8=1`` 和外层 ``LANG`` 都拦不住，见 docs/project-memory/
gui-subprocess-ascii-decode-trap.md），于是任何不带 encoding 的读取都会炸：

- ``mlx_audio/registry.py`` 用 ``Path.read_text()`` 读 ``stt/utils.py``，文件里的
  破折号直接抛 ``UnicodeDecodeError: 'ascii' codec ...``，模型加载失败；
- 子进程继承同样的环境，worker 里同样的读取会再次失败。

修法是在导入其他模块之前把当前进程的 LC_CTYPE 设成 UTF-8 locale，并把
``PYTHONUTF8``/``LANG`` 写进环境供子进程继承。必须在解释器已完成初始化的前提下
尽早调用，所以入口（``app_bootstrap.py``、``main.py``）在最顶部就调它。
"""

from __future__ import annotations

import locale
import os

_UTF8_LOCALES = ("en_US.UTF-8", "C.UTF-8")


def force_utf8_locale() -> str:
    """把当前进程切到 UTF-8，并让子进程继承；返回实际生效的编码名。"""
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("LANG", _UTF8_LOCALES[0])
    for name in _UTF8_LOCALES:
        try:
            locale.setlocale(locale.LC_CTYPE, name)
        except locale.Error:
            continue
        break
    return locale.getpreferredencoding(False)