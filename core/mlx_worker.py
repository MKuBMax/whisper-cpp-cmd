#!/usr/bin/env python3
"""Long-lived MLX Audio process used by the CmdTalk app."""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import sys
import traceback
from typing import Any


logger = logging.getLogger("cmdtalk.mlx_worker")
SHORT_AUDIO_NO_TIMESTAMP_SECONDS = 2.0


def _write_response(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _output_segments(output: Any) -> list[dict[str, Any]]:
    segments = getattr(output, "segments", None) or []
    serialized = []
    for item in segments:
        if isinstance(item, dict):
            segment = item
        else:
            segment = {
                key: getattr(item, key)
                for key in (
                    "start", "end", "text", "no_speech_prob", "avg_logprob"
                )
                if hasattr(item, key)
            }
        result = {}
        for key in ("start", "end", "text", "no_speech_prob", "avg_logprob"):
            value = segment.get(key)
            if value is None:
                continue
            try:
                if key in {"start", "end", "no_speech_prob", "avg_logprob"}:
                    value = float(value)
                else:
                    value = str(value)
            except (TypeError, ValueError):
                continue
            result[key] = value
        serialized.append(result)
    return serialized


def _dispatch(request: dict[str, Any], state: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    operation = str(request.get("operation") or "")
    if operation == "load":
        from mlx_audio.stt import load

        model_path = str(request.get("model_path") or "")
        if not model_path or not os.path.isdir(model_path):
            raise FileNotFoundError(f"MLX 模型目录不存在：{model_path}")
        state["stt_model"] = load(model_path)
        state["model_name"] = str(request.get("model_name") or os.path.basename(model_path))
        return {
            "model_type": type(state["stt_model"]).__name__,
            "model_name": state["model_name"],
        }, False

    if operation == "transcribe":
        model = state.get("stt_model")
        if model is None:
            raise RuntimeError("MLX Audio Whisper 模型尚未加载")
        audio_path = str(request.get("audio_path") or "")
        if not os.path.isfile(audio_path):
            raise FileNotFoundError(f"识别音频不存在：{audio_path}")
        language = str(request.get("language") or "auto")
        if language == "auto":
            language = None
        return_timestamps = True
        short_audio = False
        try:
            audio_duration = float(request.get("audio_duration_seconds"))
            if math.isfinite(audio_duration) and audio_duration >= 0:
                short_audio = audio_duration <= SHORT_AUDIO_NO_TIMESTAMP_SECONDS
                return_timestamps = not short_audio
        except (TypeError, ValueError):
            pass
        output = model.generate(
            audio_path,
            language=language,
            task="transcribe",
            initial_prompt=str(request.get("initial_prompt") or "") or None,
            # Keep MLX Audio's built-in retry path available when the first
            # decode is highly repetitive or has very low average logprob.
            # This re-decodes the audio; it does not discard or filter output.
            temperature=(0.0, 0.2, 0.4, 0.6, 0.8, 1.0),
            # A low average logprob alone sent tiny clips into high-temperature
            # decoding over padded silence. Short clips retry only on repetition.
            logprob_threshold=None if short_audio else -1.0,
            return_timestamps=return_timestamps,
            condition_on_previous_text=False,
        )
        return {
            "text": str(getattr(output, "text", "") or "").strip(),
            "segments": _output_segments(output),
        }, False

    if operation == "vad":
        model = state.get("vad_model")
        if model is None:
            from mlx_audio.vad import load

            model = load("mlx-community/silero-vad")
            state["vad_model"] = model
        audio_path = str(request.get("audio_path") or "")
        if not os.path.isfile(audio_path):
            raise FileNotFoundError(f"VAD 音频不存在：{audio_path}")
        sample_rate = int(request.get("sample_rate", 16_000))
        timestamps = model.get_speech_timestamps(
            audio_path,
            sample_rate=sample_rate,
            threshold=0.5,
            min_speech_duration_ms=250,
            min_silence_duration_ms=100,
            speech_pad_ms=30,
            return_seconds=True,
        )
        return {"segments": timestamps}, False

    if operation == "ping":
        return {
            "model_loaded": state.get("stt_model") is not None,
            "vad_loaded": state.get("vad_model") is not None,
            "model_name": state.get("model_name", ""),
        }, False

    if operation == "shutdown":
        state.clear()
        try:
            import mlx.core as mx

            mx.clear_cache()
        except Exception:
            logger.debug("Metal cache cleanup unavailable", exc_info=True)
        return {"shutdown": True}, True

    raise ValueError(f"未知 MLX Audio worker 操作：{operation}")


def run_worker(models_directory: str) -> int:
    os.environ.setdefault("HF_HOME", os.path.join(models_directory, "huggingface"))
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    state: dict[str, Any] = {"stt_model": None, "vad_model": None, "model_name": ""}
    _write_response({"event": "ready", "pid": os.getpid()})
    for line in sys.stdin.buffer:
        try:
            request = json.loads(line.decode("utf-8"))
            result, should_exit = _dispatch(request, state)
            _write_response({"id": request.get("id"), "ok": True, "result": result})
            if should_exit:
                break
        except Exception as exc:
            logger.error("Worker request failed: %s\n%s", exc, traceback.format_exc())
            try:
                request_id = request.get("id")
            except Exception:
                request_id = None
            _write_response({"id": request_id, "ok": False, "error": str(exc)})
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--models-dir", default=os.path.expanduser("~/Library/Application Support/CmdTalk/models"))
    args, _unknown = parser.parse_known_args(argv)
    return run_worker(os.path.abspath(os.path.expanduser(args.models_dir)))


if __name__ == "__main__":
    raise SystemExit(main())
