"""Pause-triggered, on-device transcript previews while dictation is recording.

Preview text is advisory only.  The normal stop pipeline still processes and
transcribes the complete recording before it is delivered to the focused app.
"""

from __future__ import annotations

import logging
import threading
from typing import Callable, Optional

import numpy as np

from .audio_source import AudioSource
from .model import ModelEngine
from .processor import Processor
from .vad_audio import VADAudioExtractor


logger = logging.getLogger(__name__)

_POLL_SECONDS = 0.35
_MIN_PHRASE_SECONDS = 0.28
_PAUSE_SETTLE_SECONDS = 0.55
_MIN_NEW_AUDIO_SECONDS = 0.25
_MAX_PENDING_SECONDS = 12.0


def _append_text(previous: str, current: str) -> str:
    """Join phrase transcripts without inserting spaces between CJK phrases."""
    previous = (previous or "").rstrip()
    current = (current or "").strip()
    if not previous:
        return current
    if not current:
        return previous
    if previous[-1].isascii() and current[0].isascii() and previous[-1].isalnum() and current[0].isalnum():
        return f"{previous} {current}"
    return previous + current


class LiveTranscriptionPreview:
    """Recognize completed speech phrases from the active audio buffer.

    A Silero VAD pass finds phrases followed by a short pause.  Each phrase is
    decoded by the already-loaded local whisper-server.  The live worker never
    consumes or clears capture audio, and final dictation remains authoritative.
    """

    def __init__(
        self,
        audio_source: AudioSource,
        model_engine: ModelEngine,
        processor: Processor,
        sample_rate: int,
        on_text: Callable[[str], None],
        on_error: Optional[Callable[[str], None]] = None,
        reference_audio_provider: Optional[
            Callable[[int, int], Optional[np.ndarray]]
        ] = None,
    ) -> None:
        self.audio_source = audio_source
        self.model_engine = model_engine
        self.processor = processor
        self.sample_rate = int(sample_rate)
        self.on_text = on_text
        self.on_error = on_error
        self.reference_audio_provider = reference_audio_provider
        self._stop = threading.Event()
        self._publish_pending = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._extractor: Optional[VADAudioExtractor] = None
        self._cursor = 0
        self._last_check_samples = 0
        self._transcript = ""

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._publish_pending.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="LiveTranscriptionPreview",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 1.0, *, publish_pending: bool = False) -> None:
        if publish_pending:
            # A phrase may already be in whisper-server when the user releases
            # the hotkey. Let that one completed decode reach the overlay; do
            # not start another phrase after stop is requested.
            self._publish_pending.set()
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0.0, timeout))
        if thread is not None and not thread.is_alive():
            self._thread = None

    def _run(self) -> None:
        try:
            self._extractor = self._create_extractor()
            while not self._stop.wait(_POLL_SECONDS):
                if not self.model_engine.is_loaded:
                    continue
                self._decode_completed_phrase()
        except Exception as exc:
            logger.warning("实时识别预览不可用：%s", exc, exc_info=True)
            if self.on_error is not None and not self._stop.is_set():
                try:
                    self.on_error("实时预览暂不可用")
                except Exception:
                    logger.debug("通知实时预览失败状态时出错", exc_info=True)
        finally:
            extractor, self._extractor = self._extractor, None
            if extractor is not None:
                try:
                    extractor.close()
                except Exception:
                    logger.debug("释放实时预览 VAD 失败", exc_info=True)

    def _create_extractor(self) -> VADAudioExtractor:
        backend = getattr(self.model_engine, "_backend", None)
        resolve_vad = getattr(backend, "_resolve_vad_model", None)
        runtime_binary = getattr(backend, "_server_path", None)
        if not callable(resolve_vad) or not runtime_binary:
            raise RuntimeError("whisper.cpp VAD runtime 不可用")
        model_path = resolve_vad()
        if not model_path:
            raise RuntimeError("Silero VAD 模型不可用")
        return VADAudioExtractor(
            model_path,
            runtime_binary=runtime_binary,
            n_threads=2,
        )

    def _decode_completed_phrase(self) -> None:
        source = self.audio_source.get_buffer_from(self._cursor)
        if source is None or source.size == 0:
            return
        max_pending_samples = max(1, int(_MAX_PENDING_SECONDS * self.sample_rate))
        if source.size > max_pending_samples:
            source = source[:max_pending_samples]
        reference = None
        if self.reference_audio_provider is not None:
            reference = self.reference_audio_provider(
                self._cursor, max_pending_samples,
            )
            if reference is None or reference.size == 0:
                return
            # Only inspect mic samples for which the matching sysref has
            # arrived.  The independent capture streams can differ by a few
            # blocks while recording; leave the unmatched mic tail pending.
            sample_count = min(int(source.size), int(reference.size))
            source = source[:sample_count]
            reference = reference[:sample_count]
            if sample_count < int(_MIN_PHRASE_SECONDS * self.sample_rate):
                return
        sample_count = int(source.size)
        if sample_count - self._last_check_samples < int(_MIN_NEW_AUDIO_SECONDS * self.sample_rate):
            return
        self._last_check_samples = sample_count

        assert self._extractor is not None
        extraction = self._extractor.extract(source, self.sample_rate)
        if not extraction.segments:
            self._slide_stalled_window(sample_count, max_pending_samples)
            return

        total_seconds = sample_count / self.sample_rate
        settle = _PAUSE_SETTLE_SECONDS
        max_pending = _MAX_PENDING_SECONDS
        selected: Optional[tuple[int, int]] = None
        for start_seconds, end_seconds in extraction.segments:
            start = max(0, min(sample_count, round(start_seconds * self.sample_rate)))
            end = max(0, min(sample_count, round(end_seconds * self.sample_rate)))
            duration = (end - start) / self.sample_rate
            if duration < _MIN_PHRASE_SECONDS:
                continue
            paused = total_seconds - end_seconds >= settle
            forced_bound = total_seconds >= max_pending and end_seconds >= total_seconds - 0.3
            if paused or forced_bound:
                selected = (start, end)
                break
        if selected is None:
            self._slide_stalled_window(sample_count, max_pending_samples)
            return

        start, end = selected
        preview_source = source[:end]
        if reference is not None:
            # Match the final pipeline's order: cancellation first, Processor
            # normalization only after the reference has been applied.
            from .ref_cancel import suppress_with_ref

            preview_source, _stats = suppress_with_ref(
                preview_source,
                reference[:end],
                self.sample_rate,
            )
        phrase = np.asarray(preview_source[start:end], dtype=np.float32).copy()
        # Advance only past speech.  Remaining silence stays in the next VAD
        # window, preserving the chance to retain the next phrase's onset pad.
        self._cursor += end
        self._last_check_samples = 0
        if phrase.size == 0 or self._stop.is_set():
            return

        processed = self.processor.process(phrase, self.sample_rate)
        if self._stop.is_set():
            return
        # Keep advisory phrase decodes out of the final take's trace timeline.
        result = self.model_engine.transcribe(processed, trace=None)
        if not result.success or (
            self._stop.is_set() and not self._publish_pending.is_set()
        ):
            return
        text = (result.text or "").strip()
        if not text:
            return
        self._transcript = _append_text(self._transcript, text)
        try:
            self.on_text(self._transcript)
        except Exception:
            logger.debug("发送实时识别预览失败", exc_info=True)

    def _slide_stalled_window(self, sample_count: int, max_pending_samples: int) -> None:
        """Bound repeated VAD work on long silence/noise while retaining 1s overlap."""
        if sample_count >= max_pending_samples:
            advance = max(1, sample_count - self.sample_rate)
            self._cursor += advance
            self._last_check_samples = 0

