"""Pipeline 可观测性字段回归：分段耗时、首字延迟、失败原因与归档互链。"""

import time
from types import SimpleNamespace

import numpy as np

from core.audio_source import AudioConfig
from core.dictation_trace import DictationTrace
from core.output import OutputConfig, OutputHandler
from core.pipeline import Pipeline, PipelineConfig
from core.processor import Processor


def _pipeline_for_audio(audio, *, trace=None):
    pipeline = Pipeline.__new__(Pipeline)
    pipeline.config = PipelineConfig(
        audio=AudioConfig(sample_rate=16_000),
        output=OutputConfig(history_file="", verbose=False),
    )
    pipeline.recorder = SimpleNamespace(is_recording=True, stop=lambda: None)
    pipeline.audio_source = SimpleNamespace(
        is_recording=True,
        stop_recording=lambda: audio,
        overflow=False,
        trace=None,
    )
    pipeline.processor = SimpleNamespace(
        config=SimpleNamespace(normalize=False, remove_silence=False),
        process=lambda audio_in, _sample_rate: audio_in,
    )
    pipeline.model_engine = SimpleNamespace(
        transcribe=lambda *_args, **_kwargs: SimpleNamespace(
            text="你好",
            model_name="large-v3",
            success=True,
            error=None,
            rtf=0.1,
            processing_time=0.01,
        ),
        trace=None,
    )
    pipeline.audio_archive = SimpleNamespace(
        save_pending=lambda *_args, **_kwargs: SimpleNamespace(
            recording_id="rec-42",
            audio_path="/tmp/test.wav",
            metadata_path="/tmp/test.json",
        ),
        finish=lambda *_args, **_kwargs: None,
    )
    pipeline.output_handler = OutputHandler(pipeline.config.output)
    pipeline.clipboard = SimpleNamespace(
        insert=lambda _text: True,
        last_delivery="sent",
    )
    pipeline.trace = trace
    pipeline._on_complete_callback = None
    return pipeline


def _speech_audio():
    return np.full(16_000, 0.02, dtype=np.float32)


def test_success_path_records_stages_first_char_and_archive_link():
    trace = DictationTrace.create()
    trace.mark_released()
    pipeline = _pipeline_for_audio(_speech_audio(), trace=trace)

    result = pipeline.stop_recording(paste_output=True)

    assert result.success is True
    assert result.failure_reason is None
    assert result.recording_id == "rec-42"
    assert result.delivery == "sent"
    assert result.first_char_ms is not None and result.first_char_ms >= 0
    for stage in ("capture_stop", "ref_fetch", "ref_cancel", "preprocess", "transcribe", "output", "paste"):
        assert stage in result.stages, f"缺少分段耗时：{stage}"
        assert result.stages[stage] >= 0


def test_archive_metadata_carries_trace_id_for_cross_link():
    trace = DictationTrace.create()
    pipeline = _pipeline_for_audio(_speech_audio(), trace=trace)
    captured = {}

    def fake_save_pending(_audio, _sample_rate, metadata, **_kwargs):
        captured.update(metadata)
        return SimpleNamespace(recording_id="rec-7", audio_path="/tmp/x.wav", metadata_path="/tmp/x.json")

    pipeline.audio_archive = SimpleNamespace(
        save_pending=fake_save_pending,
        finish=lambda *_args, **_kwargs: None,
    )

    result = pipeline.stop_recording(paste_output=True)

    assert captured["trace_id"] == trace.trace_id
    assert result.recording_id == "rec-7"


def test_first_char_ms_none_when_release_never_marked():
    trace = DictationTrace.create()  # 未 mark_released
    pipeline = _pipeline_for_audio(_speech_audio(), trace=trace)

    result = pipeline.stop_recording(paste_output=True)

    assert result.success is True
    assert result.delivery == "sent"
    assert result.first_char_ms is None


def test_first_char_and_delivery_none_without_paste():
    trace = DictationTrace.create()
    trace.mark_released()
    pipeline = _pipeline_for_audio(_speech_audio(), trace=trace)

    result = pipeline.stop_recording(paste_output=False)

    assert result.success is True
    assert result.first_char_ms is None
    assert result.delivery is None
    assert "paste" not in result.stages


def test_delivery_copied_is_captured():
    pipeline = _pipeline_for_audio(_speech_audio())
    pipeline.clipboard = SimpleNamespace(insert=lambda _text: True, last_delivery="copied")

    result = pipeline.stop_recording(paste_output=True)

    assert result.delivery == "copied"


def test_backend_wait_stage_marked_when_warmup_hook_set():
    pipeline = _pipeline_for_audio(_speech_audio())
    pipeline.before_transcribe = lambda: time.sleep(0.001)

    result = pipeline.stop_recording(paste_output=True)

    assert "backend_wait" in result.stages
    assert result.stages["backend_wait"] >= 0


def test_not_recording_failure_reason():
    pipeline = _pipeline_for_audio(_speech_audio())
    pipeline.recorder = SimpleNamespace(is_recording=False, stop=lambda: None)

    result = pipeline.stop_recording()

    assert result.success is False
    assert result.failure_reason == "not_recording"


def test_no_audio_failure_reason_with_partial_stages():
    pipeline = _pipeline_for_audio(None)

    result = pipeline.stop_recording()

    assert result.success is False
    assert result.failure_reason == "no_audio"
    assert "capture_stop" in result.stages


def test_too_short_failure_reason():
    pipeline = _pipeline_for_audio(np.full(1_600, 0.02, dtype=np.float32))

    result = pipeline.stop_recording()

    assert result.success is False
    assert result.failure_reason == "too_short"


def test_transcribe_error_failure_reason():
    pipeline = _pipeline_for_audio(_speech_audio())
    pipeline.model_engine = SimpleNamespace(
        transcribe=lambda *_args, **_kwargs: SimpleNamespace(
            text="",
            model_name="large-v3",
            success=False,
            error="模型未加载",
            rtf=0.0,
            processing_time=0.0,
        ),
        trace=None,
    )

    result = pipeline.stop_recording(paste_output=True)

    assert result.success is False
    assert result.failure_reason == "transcribe_error"
    assert result.error == "模型未加载"
    assert result.first_char_ms is None


def test_exception_failure_reason_carries_partial_stages():
    pipeline = _pipeline_for_audio(_speech_audio())

    def boom(_audio, _sample_rate):
        raise RuntimeError("processor 崩溃")

    pipeline.processor = SimpleNamespace(
        config=SimpleNamespace(normalize=False, remove_silence=False),
        process=boom,
    )

    result = pipeline.stop_recording()

    assert result.success is False
    assert result.failure_reason == "exception"
    assert "processor 崩溃" in result.error
    assert "capture_stop" in result.stages


def test_digital_silence_stays_success_without_failure_reason():
    pipeline = _pipeline_for_audio(np.zeros(16_000, dtype=np.float32))

    result = pipeline.stop_recording()

    assert result.success is True
    assert result.no_speech is True
    assert result.failure_reason is None
