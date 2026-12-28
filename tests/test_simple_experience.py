"""Regressions for the simple dictation contract and first-run model setup."""
import json
import threading
from types import SimpleNamespace

from config.settings import Settings
from core.clipboard import Clipboard
from core.model_download import ModelDownload, RECOMMENDED_MODEL, _progress_class


def _stub_probe_log(monkeypatch, clipboard, snapshots):
    calls = {"index": 0}

    def fake_probe(phase):
        calls["index"] += 1
        snapshot = snapshots[min(calls["index"] - 1, len(snapshots) - 1)]
        return None if snapshot is None else dict(snapshot)

    monkeypatch.setattr(clipboard, "_probe_snapshot", fake_probe)


def test_no_cursor_copies_without_sending_keys(monkeypatch):
    clipboard = Clipboard()
    copied = []
    monkeypatch.setattr(clipboard, "copy", lambda text: copied.append(text) or True)
    _stub_probe_log(monkeypatch, clipboard, [None, None])
    monkeypatch.setattr(clipboard, "_paste_with_cg_event", lambda: (_ for _ in ()).throw(AssertionError("no cursor")))
    clipboard.capture_target()
    assert not clipboard.insert("你好")
    assert copied == ["你好"]
    assert clipboard.last_delivery == "copied"


def test_changed_focus_never_pastes_into_new_app(monkeypatch):
    clipboard = Clipboard()
    monkeypatch.setattr(clipboard, "copy", lambda text: True)
    _stub_probe_log(
        monkeypatch,
        clipboard,
        [
            {"pid": 12, "element": "original", "frontmost_app": "a", "bundle_id": "b", "role": "AXTextArea"},
            {"pid": 13, "element": "other", "frontmost_app": "a", "bundle_id": "b", "role": "AXTextArea"},
        ],
    )
    clipboard.capture_target()
    monkeypatch.setattr(clipboard, "_paste_with_cg_event", lambda: (_ for _ in ()).throw(AssertionError("focus changed")))
    assert not clipboard.insert("你好")
    assert clipboard.last_delivery == "copied"


def test_verified_cursor_gets_one_paste(monkeypatch):
    clipboard = Clipboard()
    sent = []
    monkeypatch.setattr(clipboard, "copy", lambda text: True)
    _stub_probe_log(
        monkeypatch,
        clipboard,
        [{"pid": 12, "element": "original", "frontmost_app": "a", "bundle_id": "b", "role": "AXTextArea"}],
    )
    monkeypatch.setattr("core.clipboard.CoreFoundation.CFEqual", lambda a, b: a == b)
    monkeypatch.setattr(clipboard, "_paste_with_cg_event", lambda: sent.append(True))
    clipboard.capture_target()
    assert clipboard.insert("你好 👋")
    assert sent == [True]
    assert clipboard.last_delivery == "sent"


def test_legacy_settings_migrate_to_release_to_transcribe(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"dictation_mode":"preview","show_floating_pill":true,"status_bar_show_title":true}')
    settings = Settings.load(str(path))
    assert settings.dictation_mode == "quick"
    assert not settings.show_floating_pill
    assert not settings.status_bar_show_title


def test_malformed_experience_version_still_uses_safe_defaults(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"experience_version":"broken","dictation_mode":"preview"}')
    settings = Settings.load(str(path))
    assert settings.experience_version == 1
    assert settings.dictation_mode == "quick"


def test_preview_mode_migrates_even_after_experience_version(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"experience_version":1,"dictation_mode":"preview"}')
    settings = Settings.load(str(path))
    assert settings.dictation_mode == "quick"


def _write_mlx_model(directory, name=RECOMMENDED_MODEL):
    model_dir = directory / name
    model_dir.mkdir(parents=True)
    (model_dir / "config.json").write_text("{}", encoding="utf-8")
    (model_dir / "model.safetensors").write_bytes(b"weights")
    (model_dir / "cmdtalk_model.json").write_text(
        json.dumps({"engine": "mlx-audio", "repo_id": "mlx-community/test"}),
        encoding="utf-8",
    )
    return model_dir


def test_legacy_ggml_and_partial_downloads_are_not_mlx_models(tmp_path):
    for name in ("ggml-silero-v6.2.0.bin", "ggml-large.bin.part", "ggml-small.bin"):
        (tmp_path / name).write_bytes(b"model")
    _write_mlx_model(tmp_path, "whisper-small")
    assert Settings(models_dir=str(tmp_path)).list_available_models() == ["whisper-small"]


def test_missing_manifest_or_weights_is_not_ready(tmp_path):
    (tmp_path / "ggml-large-v3.bin").write_bytes(b"")
    model_dir = tmp_path / "whisper-empty"
    model_dir.mkdir()
    (model_dir / "config.json").write_text("{}", encoding="utf-8")
    settings = Settings(models_dir=str(tmp_path))
    assert not settings.model_exists("whisper-empty")
    assert settings.list_available_models() == []


def test_failed_download_never_installs_partial_model(tmp_path, monkeypatch):
    def fail_download(*, local_dir, **_kwargs):
        partial = __import__("pathlib").Path(local_dir)
        partial.mkdir(parents=True)
        (partial / "partial.safetensors").write_bytes(b"short")
        raise OSError("network interrupted")

    monkeypatch.setattr("huggingface_hub.snapshot_download", fail_download)
    downloader = ModelDownload()
    done = threading.Event()
    results = []
    downloader.start(tmp_path, lambda success: (results.append(success), done.set()))
    assert done.wait(3)
    assert results == [False]
    assert list(tmp_path.iterdir()) == []
    assert not downloader.active


def test_model_download_progress_updates_dashboard_without_terminal_bar():
    downloader = ModelDownload()
    updates = []
    progress = _progress_class(downloader, lambda: updates.append(downloader.progress))
    bar = progress(total=10, unit="B", disable=False)
    try:
        assert bar.disable
        bar.update(4)
        assert downloader.progress == 0.4
        assert updates == [0.4]
    finally:
        bar.close()


def test_model_download_installs_atomically(tmp_path, monkeypatch):
    def successful_download(*, repo_id, local_dir, cache_dir, **_kwargs):
        assert repo_id == "mlx-community/whisper-large-v3-turbo-asr-fp16"
        assert __import__("pathlib").Path(cache_dir) == tmp_path / "huggingface"
        model_dir = __import__("pathlib").Path(local_dir)
        model_dir.mkdir(parents=True)
        (model_dir / "config.json").write_text("{}", encoding="utf-8")
        (model_dir / "model.safetensors").write_bytes(b"weights")
        return str(model_dir)

    monkeypatch.setattr("huggingface_hub.snapshot_download", successful_download)
    downloader = ModelDownload()
    done = threading.Event()
    results = []
    downloader.start(tmp_path, lambda success: (results.append(success), done.set()))
    assert done.wait(3)
    assert results == [True]
    settings = Settings(models_dir=str(tmp_path))
    assert settings.model_exists(RECOMMENDED_MODEL)
    assert settings.list_available_models() == [RECOMMENDED_MODEL]
    assert not list(tmp_path.glob(".*.download-*"))


def test_cancelled_download_removes_partial_and_can_retry(tmp_path, monkeypatch):
    downloader = ModelDownload()
    def cancelled_download(*, local_dir, tqdm_class, **_kwargs):
        partial = __import__("pathlib").Path(local_dir)
        partial.mkdir(parents=True)
        (partial / "partial.safetensors").write_bytes(b"partial")
        progress = tqdm_class(total=5, unit="B", disable=True)
        downloader.cancel()
        progress.update(1)

    monkeypatch.setattr("huggingface_hub.snapshot_download", cancelled_download)
    done = threading.Event()
    results = []
    downloader.start(tmp_path, lambda success: (results.append(success), done.set()))
    assert done.wait(3)
    assert results == [False]
    assert not downloader.active
    assert list(tmp_path.iterdir()) == []


def test_chinese_script_menu_action_reaches_app():
    from ui.status_bar import StatusBarController
    selected = []
    controller = StatusBarController.alloc().init()
    controller.app = SimpleNamespace(select_chinese_script=selected.append)
    assert controller.respondsToSelector_("selectChineseScript:")
    controller.selectChineseScript_(SimpleNamespace(representedObject=lambda: "traditional"))
    assert selected == ["traditional"]
