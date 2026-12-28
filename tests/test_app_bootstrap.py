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
