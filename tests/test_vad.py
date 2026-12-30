"""MLX Audio worker dispatch for Whisper and Silero VAD."""

import sys
from types import SimpleNamespace

from core.mlx_worker import _dispatch


def test_dispatch_loads_local_whisper_model(monkeypatch, tmp_path):
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    loaded = []
    model = SimpleNamespace(generate=lambda *_args, **_kwargs: None)
    monkeypatch.setitem(sys.modules, "mlx_audio.stt", SimpleNamespace(load=lambda path: loaded.append(path) or model))
    state = {"stt_model": None, "vad_model": None, "model_name": ""}
    result, should_exit = _dispatch(
        {"operation": "load", "model_path": str(model_dir), "model_name": "tiny"}, state
    )
    assert loaded == [str(model_dir)]
    assert state["stt_model"] is model
    assert result["model_name"] == "tiny"
    assert not should_exit


def test_dispatch_transcribes_with_language_and_initial_prompt(monkeypatch, tmp_path):
    audio = tmp_path / "speech.wav"
    audio.write_bytes(b"wav")
    calls = []

    class FakeModel:
        def generate(self, *args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(text="你好。", segments=[])

    state = {"stt_model": FakeModel(), "vad_model": None, "model_name": "turbo"}
    result, _ = _dispatch({
        "operation": "transcribe",
        "audio_path": str(audio),
        "language": "zh",
        "initial_prompt": "CmdTalk",
        "audio_duration_seconds": 2.1,
    }, state)
    assert result["text"] == "你好。"
    assert calls[0][0] == (str(audio),)
    assert calls[0][1]["language"] == "zh"
    assert calls[0][1]["initial_prompt"] == "CmdTalk"
    assert calls[0][1]["return_timestamps"] is True
    assert calls[0][1]["logprob_threshold"] == -1.0
    assert calls[0][1]["temperature"] == (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)


def test_dispatch_disables_timestamps_for_short_audio(tmp_path):
    audio = tmp_path / "short.wav"
    audio.write_bytes(b"wav")
    calls = []

    class FakeModel:
        def generate(self, *args, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(text="你好。", segments=[])

    state = {"stt_model": FakeModel(), "vad_model": None, "model_name": "turbo"}
    _dispatch({
        "operation": "transcribe",
        "audio_path": str(audio),
        "language": "zh",
        "audio_duration_seconds": 0.7,
    }, state)
    assert calls[0]["return_timestamps"] is False
    assert calls[0]["logprob_threshold"] is None


def test_auto_language_is_passed_as_none(tmp_path):
    audio = tmp_path / "speech.wav"
    audio.write_bytes(b"wav")
    calls = []

    class FakeModel:
        def generate(self, *_args, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(text="Hello", segments=[])

    state = {"stt_model": FakeModel(), "vad_model": None, "model_name": "turbo"}
    _dispatch({"operation": "transcribe", "audio_path": str(audio), "language": "auto"}, state)
    assert calls[0]["language"] is None


def test_vad_loads_silero_and_uses_explicit_defaults(monkeypatch, tmp_path):
    audio = tmp_path / "speech.wav"
    audio.write_bytes(b"wav")
    calls = []

    class FakeVAD:
        def get_speech_timestamps(self, *args, **kwargs):
            calls.append((args, kwargs))
            return [{"start": 0.1, "end": 0.8}]

    loaded = []
    monkeypatch.setitem(sys.modules, "mlx_audio.vad", SimpleNamespace(load=lambda repo: loaded.append(repo) or FakeVAD()))
    state = {"stt_model": object(), "vad_model": None, "model_name": "turbo"}
    result, _ = _dispatch({
        "operation": "vad", "audio_path": str(audio), "sample_rate": 16_000
    }, state)
    assert loaded == ["mlx-community/silero-vad"]
    assert result["segments"] == [{"start": 0.1, "end": 0.8}]
    assert calls[0][1] == {
        "sample_rate": 16_000,
        "threshold": 0.5,
        "min_speech_duration_ms": 250,
        "min_silence_duration_ms": 100,
        "speech_pad_ms": 30,
        "return_seconds": True,
    }


def test_vad_reuses_model_after_first_load(tmp_path, monkeypatch):
    audio = tmp_path / "speech.wav"
    audio.write_bytes(b"wav")
    model = SimpleNamespace(get_speech_timestamps=lambda *_args, **_kwargs: [])
    state = {"stt_model": object(), "vad_model": model, "model_name": "turbo"}
    result, _ = _dispatch({"operation": "vad", "audio_path": str(audio)}, state)
    assert result["segments"] == []


def test_unknown_operation_returns_clear_error():
    import pytest

    with pytest.raises(ValueError, match="未知 MLX Audio worker 操作"):
        _dispatch({"operation": "bad"}, {})
