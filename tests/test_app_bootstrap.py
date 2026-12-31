import os
import pathlib
import sys
from types import SimpleNamespace

import pytest

import app_bootstrap


def test_mlx_worker_flag_dispatches_to_bundle_worker(monkeypatch):
    calls = []
    worker_module = SimpleNamespace(main=lambda: calls.append(list(sys.argv)) or 0)
    monkeypatch.setitem(sys.modules, "core.mlx_worker", worker_module)
    monkeypatch.setattr(
        sys,
        "argv",
        ["/Applications/CmdTalk.app/Contents/MacOS/CmdTalk",
         "--cmdtalk-mlx-worker", "--models-dir", "/models"],
    )

    with pytest.raises(SystemExit) as error:
        app_bootstrap._run_mlx_worker()

    assert error.value.code == 0
    assert calls == [["/Applications/CmdTalk.app/Contents/MacOS/CmdTalk", "--models-dir", "/models"]]


def test_bootstrap_forces_utf8_before_importing_the_app(monkeypatch, tmp_path):
    """回归：LaunchServices 启动的 GUI 没有 LANG，内置解释器按 ASCII 解码，
    mlx_audio 里不带 encoding 的 read_text 会让模型加载失败。"""
    from config import runtime_locale

    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.delenv("LANG", raising=False)
    assert runtime_locale.force_utf8_locale()
    assert os.environ["PYTHONUTF8"] == "1"
    assert os.environ["LANG"]

    # 已有的 locale 设置不被覆盖。
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    runtime_locale.force_utf8_locale()
    assert os.environ["LANG"] == "zh_CN.UTF-8"

    # 修正之后带破折号的 UTF-8 文件能被不带 encoding 的读取读回来。
    sample = tmp_path / "utils.py"
    sample.write_bytes("MODEL = 'x'  # 破折号 — 说明\n".encode("utf-8"))
    assert "破折号" in sample.read_text()


def test_main_applies_the_same_fix_before_importing_the_controller():
    """裸源码与 DEV alias 入口不经过 app_bootstrap，必须自己兜一次。"""
    source = pathlib.Path("main.py").read_text(encoding="utf-8")
    fix = source.index("force_utf8_locale()")
    controller = source.index("from app.controller import")
    assert fix < controller
