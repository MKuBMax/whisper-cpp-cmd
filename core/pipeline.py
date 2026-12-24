#!/usr/bin/env python3
"""
流水线模块 - 协调各组件的管道
"""

import time
import logging
from typing import Optional, Callable
from dataclasses import dataclass, field
from datetime import datetime

from .audio_source import AudioSource, AudioConfig
from .recorder import Recorder, RecordingSession
from .processor import Processor, ProcessorConfig
from .model import ModelEngine, TranscriptionResult
from .output import OutputHandler, OutputConfig, TextOutput
from .clipboard import Clipboard, ClipboardConfig
from .dictation_trace import DictationTrace
from .audio_quality import analyze_audio
from .audio_archive import AudioArchive, AudioArchiveEntry


logger = logging.getLogger(__name__)


@dataclass
class PipelineConfig:
    """流水线配置"""
    audio: AudioConfig = None
    processor: ProcessorConfig = None
    output: OutputConfig = None
    clipboard: ClipboardConfig = None
    model_backend: str = 'whisper-cli'
    model_path: str = ''
    model_name: str = ''
    language: str = 'zh'
    n_threads: int = 8
    cli_path: str = '/opt/homebrew/bin/whisper-cli'
    transcription_timeout: float = 120.0
    use_vad: bool = False
    vad_model: str = ''
    transcription_prompt: str = ''
    ref_cancel: bool = False
    ref_audio: Optional[object] = None
    
    def __post_init__(self):
        if self.audio is None:
            self.audio = AudioConfig()
        if self.processor is None:
            self.processor = ProcessorConfig()
        if self.output is None:
            self.output = OutputConfig()
        if self.clipboard is None:
            self.clipboard = ClipboardConfig()


@dataclass
class PipelineResult:
    """流水线执行结果"""
    success: bool
    text: str = ""
    error: Optional[str] = None
    recording_duration: float = 0.0
    processing_time: float = 0.0
    rtf: float = 0.0
    no_speech: bool = False
    # 可观测性扩展字段：全部带默认值，旧调用方不受影响。
    # failure_reason 取值见 core.perf_log.FAILURE_REASONS。
    first_char_ms: Optional[float] = None       # 松键 → 交付完成（粘贴/复制）
    recording_id: Optional[str] = None          # 音频归档互链
    failure_reason: Optional[str] = None        # 失败原因枚举
    delivery: Optional[str] = None              # sent / copied / failed / none
    stages: dict = field(default_factory=dict)  # 分段耗时（秒）


class Pipeline:
    """
    语音识别流水线
    
    流程:
    1. AudioSource - 音频流管理
    2. Recorder - 录音控制
    3. Processor - 音频预处理
    4. ModelEngine - 语音识别
    5. OutputHandler - 输出处理
    6. Clipboard - 文本粘贴
    
    各组件完全解耦，可独立替换和优化
    """
    
    def __init__(self, config: Optional[PipelineConfig] = None):
        self.config = config or PipelineConfig()
        self.before_transcribe = None
        
        self.audio_source = AudioSource(self.config.audio)
        self.recorder = Recorder(
            sample_rate=self.config.audio.sample_rate,
            min_duration=0.3,
        )
        self.processor = Processor(self.config.processor)
        self.model_engine = ModelEngine()
        self.audio_archive = AudioArchive()
        self.output_handler = OutputHandler(self.config.output)
        self.clipboard = Clipboard(self.config.clipboard)
        
        self._is_initialized = False
        self._on_complete_callback: Optional[Callable] = None
        self.trace: Optional[DictationTrace] = None
        self.fetch_ref_audio = None
    
    @property
    def is_initialized(self) -> bool:
        """是否已初始化"""
        return self._is_initialized
    
    @property
    def is_recording(self) -> bool:
        """是否正在录音"""
        return self.audio_source.is_recording
    
    def initialize(self) -> bool:
        """
        初始化流水线
        
        Returns:
            是否成功
        """
        if self._is_initialized:
            return True
        
        print(f"⏳ 加载模型：{self.config.model_name}...")
        logger.info(
            "流水线初始化：model=%s backend=%s language=%s",
            self.config.model_name,
            self.config.model_backend,
            self.config.language,
        )
        start = time.time()
        
        success = self.model_engine.load(
            model_path=self.config.model_path,
            model_name=self.config.model_name,
            backend=self.config.model_backend,
            language=self.config.language,
            n_threads=self.config.n_threads,
            cli_path=self.config.cli_path,
            transcription_timeout=self.config.transcription_timeout,
            use_vad=self.config.use_vad,
            vad_model=self.config.vad_model,
            initial_prompt=self.config.transcription_prompt,
            transcription_prompt=self.config.transcription_prompt,
            trace=self.trace,
        )
        
        if not success:
            print(f"❌ 模型加载失败")
            logger.error("流水线初始化失败：模型加载失败")
            return False

        load_time = time.time() - start
        print(f"✅ 模型加载完成 ({load_time:.2f}秒)")
        logger.info("流水线初始化完成：load_time=%.2fs", load_time)
        
        self._is_initialized = True
        return True
    
    def shutdown(self):
        """关闭流水线"""
        logger.info("流水线关闭")
        self.audio_source.close()
        self.model_engine.unload()
        self._is_initialized = False

    def ensure_backend_ready(self) -> bool:
        """确保识别后端已就绪"""
        if not self._is_initialized:
            return False
        logger.info("确保后端可用")
        return self.model_engine.ensure_loaded()

    def release_backend_resources(self) -> None:
        """释放识别后端资源"""
        if not self._is_initialized:
            return
        logger.info("释放后端资源")
        self.model_engine.release_resources()
    
    def _audio_callback(self, audio_chunk):
        """音频流数据回调 - 始终收集到音频源缓冲"""
        pass

    def start_recording(self, *, audio_source_prepared: bool = False) -> bool:
        """开始录音；App 层可在完成权限闸门后传入已准备好的音频流。"""
        if not self._is_initialized:
            return False
        
        trace = self.trace
        if isinstance(trace, DictationTrace):
            logger.info("%s pipeline.start_recording begin", trace.prefix("pipeline"))
        if not audio_source_prepared and not self.audio_source.start(self.config.audio.device_name):
            return False
        
        logger.info("开始录音")
        self.clipboard.capture_target()
        if not self.audio_source.start_recording():
            return False
        self.recorder.start()
        if isinstance(trace, DictationTrace):
            logger.info("%s pipeline.start_recording done", trace.prefix("pipeline"))
        return True

    def _fetch_ref_audio(self) -> None:
        """麦克风停后再切系统参考，避免参考比麦先结束。"""
        getter = getattr(self, "fetch_ref_audio", None)
        if not callable(getter):
            return
        try:
            fetched = getter()
        except Exception:
            logger.warning("切取系统参考失败，回退原声", exc_info=True)
            return
        if fetched is not None:
            self.config.ref_audio = fetched

    def stop_recording(self, paste_output: bool = True) -> PipelineResult:
        """
        停止录音并执行完整流程
        
        Returns:
            流水线结果
        """
        if not self.recorder.is_recording:
            return PipelineResult(
                success=False,
                error="未录音",
                failure_reason="not_recording",
            )
        
        start_time = time.time()
        stage_clock = time.perf_counter()
        stages: dict = {}

        def mark_stage(name: str) -> None:
            nonlocal stage_clock
            now = time.perf_counter()
            stages[name] = round(now - stage_clock, 4)
            stage_clock = now

        trace = self.trace
        archive_entry: Optional[AudioArchiveEntry] = None
        if isinstance(trace, DictationTrace):
            logger.info("%s pipeline.stop_recording begin", trace.prefix("pipeline"))
        logger.info("停止录音并开始处理")
        
        try:
            self.recorder.stop()
            audio_data = self.audio_source.stop_recording()
            # Keep a copy before reference cancellation and Processor mutate the
            # recognition path.  This is the actual microphone capture that is
            # useful when comparing a hallucination against later stages.
            original_audio = None
            if audio_data is not None:
                import numpy as np

                original_audio = np.asarray(audio_data, dtype=np.float32).copy()
            mark_stage("capture_stop")
            self._fetch_ref_audio()
            mark_stage("ref_fetch")

            if audio_data is None or len(audio_data) == 0:
                logger.warning("停止录音后没有音频数据")
                return PipelineResult(
                    success=False,
                    error="没有录音数据",
                    failure_reason="no_audio",
                    stages=stages,
                )

            duration = len(audio_data) / self.config.audio.sample_rate
            
            if duration < 0.3:
                logger.warning("录音太短：%.2fs", duration)
                return PipelineResult(
                    success=False,
                    error=f"录音太短 ({duration:.2f}秒)",
                    recording_duration=duration,
                    failure_reason="too_short",
                    stages=stages,
                )

            signal = analyze_audio(audio_data, self.config.audio.sample_rate)
            if not signal.is_finite:
                logger.warning("空录音保护：音频包含非有限采样值")
                return PipelineResult(
                    success=False,
                    error="录音数据无效",
                    recording_duration=duration,
                    processing_time=time.time() - start_time,
                    failure_reason="invalid_audio",
                    stages=stages,
                )
            if signal.is_digital_silence:
                # 这是 VAD 之前的防线，只处理没有任何有效电平的录音；
                # 不用置信度拦截正常的非空识别结果，也不误杀很轻的声音。
                logger.info(
                    "空录音保护：未检测到有效音频 peak=%.6f rms=%.6f duration=%.2fs",
                    signal.peak,
                    signal.rms,
                    duration,
                )
                return PipelineResult(
                    success=True,
                    recording_duration=duration,
                    processing_time=time.time() - start_time,
                    no_speech=True,
                    stages=stages,
                )
            
            logger.info("开始预处理：duration=%.2fs samples=%s", duration, len(audio_data))
            if isinstance(trace, DictationTrace):
                logger.info("%s pre_process begin duration=%.2fs samples=%s", trace.prefix("pre_process"), duration, len(audio_data))
            ref_cancel_applied = False
            if self.config.ref_cancel and self.config.ref_audio is not None:
                try:
                    from .ref_cancel import suppress_with_ref
                    ref = self.config.ref_audio
                    cleaned, stats = suppress_with_ref(audio_data, ref, self.config.audio.sample_rate)
                    logger.info(
                        "参考消除：lag=%s erle=%.1fdB residual_rms=%s nlp=%.2f ref_rms=%s",
                        stats.get("lag"), float(stats.get("erle_db") or 0.0),
                        stats.get("residual_rms"), stats.get("suppressed_ratio"),
                        stats.get("ref_rms"),
                    )
                    audio_data = cleaned
                    ref_cancel_applied = True
                except Exception:
                    logger.warning("参考消除失败，回退原声", exc_info=True)
            mark_stage("ref_cancel")
            process_start = time.time()
            processed_audio = self.processor.process(audio_data, self.config.audio.sample_rate)
            logger.info("预处理完成：elapsed=%.2fs", time.time() - process_start)
            mark_stage("preprocess")
            if isinstance(trace, DictationTrace):
                logger.info("%s pre_process done elapsed=%.2fs", trace.prefix("pre_process"), time.time() - process_start)
            
            if getattr(self, "before_transcribe", None) is not None:
                self.before_transcribe()
                mark_stage("backend_wait")

            # whisper-server applies Silero VAD inside its own process and does
            # not expose the reduced waveform.  Materialize the same speech
            # segments for the archive; a failure here must never block the
            # actual recognition request.
            vad_audio = None
            vad_segments = ()
            vad_applied = False
            if self.config.use_vad:
                try:
                    vad_result = self.model_engine.extract_vad_audio(
                        processed_audio,
                        self.config.audio.sample_rate,
                    )
                    if vad_result is not None:
                        vad_audio = vad_result.audio
                        vad_segments = vad_result.segments
                        vad_applied = True
                        logger.info(
                            "VAD 归档音频生成：segments=%s duration=%.2fs",
                            len(vad_segments),
                            len(vad_audio) / self.config.audio.sample_rate,
                        )
                except Exception:
                    logger.warning("生成 VAD 后归档音频失败，继续识别", exc_info=True)
            mark_stage("vad")

            try:
                archive_entry = self.audio_archive.save_pending(
                    processed_audio,
                    self.config.audio.sample_rate,
                    {
                        "model": self.config.model_name,
                        "language": self.config.language,
                        "backend": "whisper-server",
                        "use_vad": bool(self.config.use_vad),
                        "ref_cancel_enabled": bool(self.config.ref_cancel),
                        "ref_cancel_applied": ref_cancel_applied,
                        "recording_truncated": bool(self.audio_source.overflow),
                        "recording_duration_seconds": round(duration, 3),
                        "processor_normalize": bool(self.processor.config.normalize),
                        "processor_remove_silence": bool(self.processor.config.remove_silence),
                        "model_input_stage": "after_ref_cancel_and_processor_before_server_vad",
                        "vad_applied": vad_applied,
                        "vad_source": "model_input" if vad_applied else None,
                        "trace_id": trace.trace_id if isinstance(trace, DictationTrace) else None,
                    },
                    original_audio=original_audio,
                    vad_audio=vad_audio,
                    vad_segments=vad_segments,
                )
            except Exception:
                logger.warning("保存识别音频归档失败，继续识别", exc_info=True)
            mark_stage("archive")
            transcribe_start = time.time()
            result = self.model_engine.transcribe(
                processed_audio,
                trace=trace,
                audio_path=archive_entry.audio_path if archive_entry is not None else None,
            )
            mark_stage("transcribe")
            if archive_entry is not None:
                has_text = bool((result.text or "").strip())
                try:
                    self.audio_archive.finish(
                        archive_entry,
                        {
                            "status": "success" if result.success and has_text else
                                     "no_speech" if result.success else "failure",
                            "success": bool(result.success),
                            "recognized_text": result.text or "",
                            "error": result.error,
                            "model_processing_seconds": round(result.processing_time, 3),
                            "rtf": round(result.rtf, 3),
                        },
                    )
                except Exception:
                    logger.warning("更新识别音频归档元数据失败：id=%s", archive_entry.recording_id, exc_info=True)
            logger.info("模型转录完成：elapsed=%.2fs success=%s", time.time() - transcribe_start, result.success)
            if isinstance(trace, DictationTrace):
                logger.info("%s transcribe done elapsed=%.2fs success=%s", trace.prefix("transcribe"), time.time() - transcribe_start, result.success)
            
            output_start = time.time()
            raw_no_speech = result.success and not (result.text or "").strip()
            output = self.output_handler.process(
                text=result.text,
                model=result.model_name,
                language=self.config.language,
                success=result.success,
                error=result.error
            )
            logger.info("输出处理完成：elapsed=%.2fs", time.time() - output_start)
            if isinstance(trace, DictationTrace):
                logger.info("%s output done elapsed=%.2fs", trace.prefix("output"), time.time() - output_start)
            mark_stage("output")
            
            first_char_ms = None
            delivery = None
            if result.success and output.text and paste_output and self.config.output.auto_paste:
                paste_start = time.time()
                paste_ok = self.clipboard.insert(output.text)
                mark_stage("paste")
                delivery = str(getattr(self.clipboard, "last_delivery", "none") or "none")
                if isinstance(trace, DictationTrace):
                    since_release = trace.since_release_ms()
                    first_char_ms = round(since_release, 1) if since_release is not None else None
                logger.info(
                    "自动粘贴完成：ok=%s elapsed=%.2fs first_char_ms=%s delivery=%s",
                    paste_ok, time.time() - paste_start, first_char_ms, delivery,
                )
                if isinstance(trace, DictationTrace):
                    logger.info("%s paste done ok=%s elapsed=%.2fs", trace.prefix("paste"), paste_ok, time.time() - paste_start)
            
            total_time = time.time() - start_time
            
            pipeline_result = PipelineResult(
                success=result.success,
                text=output.text if result.success else "",
                error=result.error if not result.success else None,
                recording_duration=duration,
                processing_time=total_time,
                rtf=result.rtf,
                no_speech=raw_no_speech,
                first_char_ms=first_char_ms,
                recording_id=archive_entry.recording_id if archive_entry is not None else None,
                failure_reason=None if result.success else "transcribe_error",
                delivery=delivery,
                stages=stages,
            )
            
            if self._on_complete_callback:
                self._on_complete_callback(pipeline_result)
            if isinstance(trace, DictationTrace):
                logger.info("%s pipeline.stop_recording done total=%.2fs success=%s", trace.prefix("pipeline"), total_time, result.success)
            
            return pipeline_result
        except Exception as e:
            logger.exception("stop_recording 处理异常")
            if isinstance(trace, DictationTrace):
                logger.exception("%s pipeline.stop_recording exception", trace.prefix("pipeline"))
            return PipelineResult(
                success=False,
                error=str(e),
                processing_time=time.time() - start_time,
                failure_reason="exception",
                stages=stages,
            )
        finally:
            # ffmpeg 音频流由 AudioSource 自己管理空闲释放，
            # 这里只确保录音状态被正确停止。
            if self.audio_source.is_recording:
                logger.info("finally: 录音状态未正确停止，强制停止收集")
                self.audio_source.stop_recording()

    def cancel_recording(self) -> bool:
        """Stop capture and discard the take without running transcription or output."""
        if not self.audio_source.is_recording:
            return False
        self.recorder.stop()
        self.audio_source.stop_recording()
        self._fetch_ref_audio()
        self.config.ref_audio = None
        logger.info("录音已取消：丢弃当前音频，不执行识别或输出")
        return True
    
    def set_on_complete(self, callback: Callable):
        """设置完成回调"""
        self._on_complete_callback = callback
    
    def get_status(self) -> dict:
        """获取流水线状态"""
        backend_status = self.model_engine.get_backend_status()
        return {
            'initialized': self._is_initialized,
            'recording': self.audio_source.is_recording,
            'model_loaded': self.model_engine.is_loaded,
            'model_name': self.model_engine.model_name,
            'sample_rate': self.config.audio.sample_rate,
            'language': self.config.language,
            'backend': backend_status.get('backend', ''),
            'backend_healthy': backend_status.get('healthy', False),
            'backend_detail': backend_status.get('detail', '')
        }
