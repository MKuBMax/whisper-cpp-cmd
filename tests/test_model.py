"""MLX Audio model engine behavior without loading real model weights."""

import wave

import numpy as np

from core.model import ModelEngine, MLXAudioBackend, filter_hallucination


def test_model_engine_serializes_backend_result():
    class FakeBackend:
        is_loaded = True

        def transcribe(self, audio, **kwargs):
            assert audio.dtype == np.float32
            return "你好。"

    engine = ModelEngine(FakeBackend())
    engine._model_name = "whisper-large-v3-turbo-asr-fp16"
    result = engine.transcribe(np.ones(16_000, dtype=np.float32))
    assert result.success
    assert result.text == "你好。"
    assert result.model_name == "whisper-large-v3-turbo-asr-fp16"
    assert result.duration == 1.0


def test_model_engine_empty_vad_audio_is_successful_no_speech():
    class FakeBackend:
        is_loaded = True

        def transcribe(self, *_args, **_kwargs):
            raise AssertionError("empty VAD output must not start inference")

    engine = ModelEngine(FakeBackend())
    engine._model_name = "model"
    result = engine.transcribe(np.empty(0, dtype=np.float32))
    assert result.success
    assert not result.text


def test_worker_argv_uses_project_venv_for_dev(monkeypatch, tmp_path):
    python = tmp_path / ".venv-arm64" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    monkeypatch.setattr("core.model.project_root", lambda: str(tmp_path))
    monkeypatch.setattr("core.model.is_standalone_bundle", lambda: False)
    backend = MLXAudioBackend(models_dir=str(tmp_path / "models"))
    assert backend._worker_argv() == [
        str(python), "-m", "core.mlx_worker", "--models-dir", str(tmp_path / "models")
    ]


def test_worker_argv_uses_bundle_bootstrap_in_standalone(monkeypatch, tmp_path):
    app = tmp_path / "CmdTalk.app/Contents/MacOS/CmdTalk"
    app.parent.mkdir(parents=True)
    app.write_text("", encoding="utf-8")
    monkeypatch.setattr("core.model.is_standalone_bundle", lambda: True)
    monkeypatch.setattr("core.model.app_executable", lambda: str(app))
    backend = MLXAudioBackend(models_dir=str(tmp_path / "models"))
    assert backend._worker_argv() == [
        str(app), "--cmdtalk-mlx-worker", "--models-dir", str(tmp_path / "models")
    ]


def test_transcribe_passes_actual_input_duration_to_worker(tmp_path):
    audio_path = tmp_path / "speech.wav"
    audio_path.write_bytes(b"wav")
    calls = []

    class RunningProcess:
        def poll(self):
            return None

    backend = MLXAudioBackend()
    backend._model_path = str(tmp_path / "model")
    backend._proc = RunningProcess()
    backend._request = lambda operation, timeout, **payload: calls.append(
        (operation, timeout, payload)
    ) or {
        "text": "你好。",
        "segments": [{"no_speech_prob": 0.0, "avg_logprob": -0.1}],
    }

    assert backend.transcribe(
        np.ones(32_000, dtype=np.float32), audio_path=str(audio_path)
    ) == "你好。"
    assert calls[0][0] == "transcribe"
    assert calls[0][2]["audio_duration_seconds"] == 2.0


def test_temp_wav_is_mono_16_bit_and_private():
    path = MLXAudioBackend._write_temp_wav(np.array([0.0, 0.5, -0.5], dtype=np.float32), 16_000)
    try:
        with wave.open(path, "rb") as wav:
            assert wav.getnchannels() == 1
            assert wav.getsampwidth() == 2
            assert wav.getframerate() == 16_000
            assert wav.getnframes() == 3
        import os
        assert os.stat(path).st_mode & 0o777 == 0o600
    finally:
        import os
        os.unlink(path)


def test_hallucination_filter_drops_only_all_silent_segments():
    silent = filter_hallucination({
        "text": "谢谢观看",
        "segments": [{"no_speech_prob": 0.9, "avg_logprob": -0.7}],
    })
    spoken = filter_hallucination({
        "text": "你好",
        "segments": [
            {"no_speech_prob": 0.9, "avg_logprob": -0.7},
            {"no_speech_prob": 0.1, "avg_logprob": -0.1},
        ],
    })
    assert silent["no_speech"] and silent["text"] == ""
    assert not spoken["no_speech"] and spoken["text"] == "你好"
