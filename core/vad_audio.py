"""Build speech-only audio from MLX Audio Silero VAD timestamps."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from .model import ModelEngine


@dataclass(frozen=True)
class VADExtraction:
    audio: np.ndarray
    segments: tuple[tuple[float, float], ...]


def _merge_ranges(
    ranges: tuple[tuple[float, float], ...] | list[tuple[float, float]],
    sample_count: int,
    sample_rate: int,
) -> tuple[tuple[int, int], ...]:
    merged: list[tuple[int, int]] = []
    for start_seconds, end_seconds in sorted(ranges):
        start = min(sample_count, max(0, round(float(start_seconds) * sample_rate)))
        end = min(sample_count, max(start, round(float(end_seconds) * sample_rate)))
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def build_vad_extraction(
    audio: np.ndarray,
    segments: tuple[tuple[float, float], ...] | list[tuple[float, float]],
    sample_rate: int,
) -> VADExtraction:
    source = np.asarray(audio, dtype=np.float32).reshape(-1)
    sample_rate = int(sample_rate)
    if sample_rate <= 0:
        raise ValueError("sample_rate 必须大于 0")
    ranges = _merge_ranges(segments, int(source.size), sample_rate)
    if not ranges:
        return VADExtraction(np.empty(0, dtype=np.float32), ())
    speech = np.concatenate([source[start:end] for start, end in ranges]).astype(
        np.float32, copy=False
    )
    timestamps = tuple((start / sample_rate, end / sample_rate) for start, end in ranges)
    return VADExtraction(speech, timestamps)


class VADAudioExtractor:
    """Call the resident MLX worker and materialize its Silero speech ranges."""

    def __init__(self, model_engine: "ModelEngine"):
        self.model_engine = model_engine

    def close(self) -> None:
        # The VAD weights share the resident inference process and are released
        # together with that process when the engine unloads.
        return None

    def extract(self, audio: np.ndarray, sample_rate: int) -> VADExtraction:
        result = self.model_engine.extract_vad_audio(audio, sample_rate)
        if result is None:
            raise RuntimeError("MLX Audio Silero VAD 不可用")
        return result
