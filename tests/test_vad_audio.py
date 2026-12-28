"""Pure tests for materializing MLX Silero VAD speech ranges."""

import numpy as np

from core.vad_audio import build_vad_extraction


def test_merges_overlapping_ranges_and_concatenates_speech():
    audio = np.arange(100, dtype=np.float32)
    extracted = build_vad_extraction(
        audio,
        [(0.1, 0.2), (0.19, 0.3), (0.45, 0.5), (0.5, 0.6)],
        100,
    )
    assert extracted.segments == ((0.1, 0.3), (0.45, 0.6))
    assert np.array_equal(extracted.audio, np.concatenate((audio[10:30], audio[45:60])))


def test_empty_and_out_of_range_timestamps_return_empty_audio():
    audio = np.ones(100, dtype=np.float32)
    extracted = build_vad_extraction(audio, [(2.0, 3.0), (0.2, 0.1)], 100)
    assert extracted.segments == ()
    assert extracted.audio.size == 0


def test_build_vad_extraction_requires_positive_sample_rate():
    import pytest

    with pytest.raises(ValueError, match="sample_rate"):
        build_vad_extraction(np.ones(2, dtype=np.float32), [], 0)
