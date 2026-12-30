#!/usr/bin/env python3
"""Persistent local MLX Audio inference worker and model lifecycle."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import threading
import time
import wave
from typing import Optional, Protocol

import numpy as np

from config.paths import (
    app_executable,
    is_standalone_bundle,
    logs_dir,
    models_dir as default_models_dir,
    project_root,
)
from .dictation_trace import DictationTrace
from .vad_audio import VADExtraction, build_vad_extraction


logger = logging.getLogger(__name__)
WORKER_FLAG = "--cmdtalk-mlx-worker"
DEFAULT_BACKEND = "mlx-audio"
NO_SPEECH_PROB_THRESHOLD = 0.7
AVG_LOGPROB_THRESHOLD = -0.5
def filter_hallucination(result: dict) -> dict:
    """Drop text only when every returned Whisper segment is clearly silence."""
    text = str((result or {}).get("text") or "").strip()
    segments = (result or {}).get("segments") or []
    if not text or not segments:
        return {
            "text": text,
            "no_speech": False,
            "worst_no_speech_prob": None,
            "worst_avg_logprob": None,
        }
    worst_no_speech_prob = None
    worst_avg_logprob = None
    all_non_speech = True
    for segment in segments:
        try:
            no_speech_prob = float(segment["no_speech_prob"])
            avg_logprob = float(segment["avg_logprob"])
        except (KeyError, TypeError, ValueError):
            all_non_speech = False
            break
        worst_no_speech_prob = (
            no_speech_prob if worst_no_speech_prob is None
            else max(worst_no_speech_prob, no_speech_prob)
        )
        worst_avg_logprob = (
            avg_logprob if worst_avg_logprob is None
            else min(worst_avg_logprob, avg_logprob)
        )
        if not (
            no_speech_prob >= NO_SPEECH_PROB_THRESHOLD
            and avg_logprob <= AVG_LOGPROB_THRESHOLD
        ):
            all_non_speech = False
    return {
        "text": "" if all_non_speech else text,
        "no_speech": all_non_speech,
        "worst_no_speech_prob": worst_no_speech_prob,
        "worst_avg_logprob": worst_avg_logprob,
    }


@dataclass
class TranscriptionResult:
    text: str
    duration: float
    processing_time: float
    model_name: str
    success: bool
    error: Optional[str] = None

    @property
    def rtf(self) -> float:
        return self.processing_time / self.duration if self.duration > 0 else 0.0


class ModelBackend(Protocol):
    def load(self, model_path: str, **kwargs) -> bool: ...
    def unload(self) -> None: ...
    def transcribe(self, audio: np.ndarray, **kwargs) -> str: ...
    @property
    def is_loaded(self) -> bool: ...
    def get_health_status(self) -> dict: ...
    def release_resources(self) -> None: ...
    def ensure_ready(self) -> bool: ...


class MLXAudioBackend:
    """Keep MLX Audio and its Metal context in one restartable worker process."""

    def __init__(
        self,
        language: str = "zh",
        transcription_timeout: float = 120.0,
        models_dir: str | None = None,
    ):
        self.language = language
        self._transcription_timeout = max(1.0, float(transcription_timeout))
        self._models_dir = os.path.abspath(models_dir or default_models_dir())
        self._model_path: str | None = None
        self._model_name = ""
        self._initial_prompt = ""
        self._proc: subprocess.Popen | None = None
        self._process_lock = threading.RLock()
        self._request_lock = threading.RLock()
        self._response_buffer = bytearray()
        self._health_error = ""
        self._worker_log_path = ""

    @property
    def is_loaded(self) -> bool:
        process = self._proc
        return bool(self._model_path and process is not None and process.poll() is None)

    def get_health_status(self) -> dict:
        alive = self.is_loaded
        return {
            "backend": "MLX Audio",
            "healthy": alive,
            "detail": self._health_error or ("模型常驻" if alive else "未加载"),
            "worker_pid": self._proc.pid if alive and self._proc else None,
        }

    def load(self, model_path: str, **kwargs) -> bool:
        model_path = os.path.abspath(os.path.expanduser(str(model_path)))
        if not os.path.isdir(model_path):
            self._health_error = f"MLX 模型目录不存在：{model_path}"
            logger.error(self._health_error)
            return False

        self._model_path = model_path
        self._models_dir = os.path.abspath(
            os.path.expanduser(str(kwargs.get("models_dir") or os.path.dirname(model_path)))
        )
        self._model_name = str(kwargs.get("model_name") or Path(model_path).name)
        self.language = str(kwargs.get("language", self.language) or "auto")
        self._initial_prompt = str(
            kwargs.get("initial_prompt", kwargs.get("transcription_prompt", "")) or ""
        ).strip()
        try:
            self._start_worker()
            response = self._request(
                "load",
                timeout=max(180.0, self._transcription_timeout),
                model_path=self._model_path,
                model_name=self._model_name,
            )
            self._health_error = ""
            logger.info(
                "MLX Audio 模型已加载：name=%s model=%s worker_pid=%s",
                self._model_name,
                response.get("model_type", "Whisper"),
                self._proc.pid if self._proc else None,
            )
            return True
        except Exception as exc:
            self._health_error = str(exc)
            logger.exception("MLX Audio 模型加载失败：%s", exc)
            self._stop_worker()
            return False

    def transcribe(self, audio: np.ndarray, **kwargs) -> str:
        if not self.is_loaded:
            raise RuntimeError("MLX Audio worker 未运行")
        array = np.asarray(audio, dtype=np.float32).reshape(-1)
        if array.size == 0:
            return ""
        audio_path = kwargs.get("audio_path")
        temporary_path = None
        if not audio_path or not os.path.isfile(audio_path):
            temporary_path = self._write_temp_wav(array, 16_000)
            audio_path = temporary_path
        trace = kwargs.get("trace")
        try:
            response = self._request(
                "transcribe",
                timeout=self._transcription_timeout,
                audio_path=os.path.abspath(audio_path),
                language=self.language,
                initial_prompt=self._initial_prompt,
                audio_duration_seconds=array.size / 16_000,
                trace_id=(trace.trace_id if isinstance(trace, DictationTrace) else None),
            )
            gated = filter_hallucination(response)
            text = str(gated["text"] or "").strip()
            logger.info(
                "MLX Audio 转录完成：text_len=%s no_speech_prob=%s avg_logprob=%s gated=%s",
                len(text),
                gated["worst_no_speech_prob"],
                gated["worst_avg_logprob"],
                gated["no_speech"],
            )
            self._health_error = ""
            return text
        except Exception as exc:
            self._health_error = str(exc)
            logger.exception("MLX Audio 转录失败：%s", exc)
            if self._proc is not None and self._proc.poll() is not None:
                self._stop_worker()
            raise RuntimeError(f"MLX Audio 转录失败：{exc}") from exc
        finally:
            if temporary_path:
                try:
                    os.unlink(temporary_path)
                except OSError:
                    pass

    def extract_vad_audio(self, audio: np.ndarray, sample_rate: int) -> VADExtraction:
        if not self.is_loaded:
            raise RuntimeError("MLX Audio worker 未运行")
        array = np.asarray(audio, dtype=np.float32).reshape(-1)
        if array.size == 0:
            return build_vad_extraction(array, (), sample_rate)
        temporary_path = self._write_temp_wav(array, sample_rate)
        try:
            response = self._request(
                "vad",
                timeout=max(30.0, min(self._transcription_timeout, 180.0)),
                audio_path=temporary_path,
                sample_rate=int(sample_rate),
            )
            segments = tuple(
                (float(item["start"]), float(item["end"]))
                for item in response.get("segments", [])
                if isinstance(item, dict)
            )
            return build_vad_extraction(array, segments, sample_rate)
        finally:
            try:
                os.unlink(temporary_path)
            except OSError:
                pass

    def ensure_ready(self) -> bool:
        return self.is_loaded

    def interrupt(self) -> None:
        """Kill a blocked inference process; ModelEngine can reload it next time."""
        logger.warning("强制中断 MLX Audio worker：pid=%s", self._proc.pid if self._proc else None)
        self._stop_worker()

    def release_resources(self) -> None:
        # MLX Metal allocations belong to the process. Exit the worker to release
        # both model weights and the Metal cache instead of retaining them in app.
        self._stop_worker()

    def unload(self) -> None:
        self._stop_worker()
        self._model_path = None
        self._model_name = ""
        self._initial_prompt = ""

    def _worker_argv(self) -> list[str]:
        if is_standalone_bundle():
            executable = app_executable()
            if not executable:
                raise RuntimeError("standalone App 内找不到 worker 启动器")
            return [executable, WORKER_FLAG, "--models-dir", self._models_dir]
        python = os.path.join(project_root(), ".venv-arm64", "bin", "python")
        if not os.path.isfile(python):
            python = sys.executable
        return [python, "-m", "core.mlx_worker", "--models-dir", self._models_dir]

    def _start_worker(self) -> None:
        with self._process_lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            os.makedirs(logs_dir(), mode=0o700, exist_ok=True)
            self._worker_log_path = os.path.join(
                logs_dir(), f"mlx-audio-worker-{int(time.time())}.log"
            )
            log_file = open(self._worker_log_path, "ab", buffering=0)
            env = os.environ.copy()
            env["HF_HOME"] = os.path.join(self._models_dir, "huggingface")
            env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
            try:
                self._proc = subprocess.Popen(
                    self._worker_argv(),
                    cwd=project_root(),
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=log_file,
                    bufsize=0,
                )
            except Exception:
                log_file.close()
                raise
            finally:
                # Popen duplicates the fd for the child; the parent only keeps
                # its stdin/stdout handles and the worker's file is independent.
                try:
                    log_file.close()
                except OSError:
                    pass
            self._response_buffer.clear()
            response = self._read_response(timeout=30.0)
            if response.get("event") != "ready":
                self._stop_worker()
                raise RuntimeError("MLX Audio worker 没有完成 ready 握手")
            logger.info("MLX Audio worker 已启动：pid=%s log=%s", self._proc.pid, self._worker_log_path)

    def _request(self, operation: str, timeout: float, **payload) -> dict:
        with self._request_lock:
            if self._proc is None or self._proc.poll() is not None:
                self._start_worker()
            process = self._proc
            if process is None or process.stdin is None:
                raise RuntimeError("MLX Audio worker stdin 不可用")
            request_id = f"{time.monotonic_ns()}"
            request = {"id": request_id, "operation": operation, **payload}
            try:
                process.stdin.write(
                    (json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8")
                )
                process.stdin.flush()
                response = self._read_response(timeout=timeout)
            except Exception:
                if process.poll() is not None:
                    self._stop_worker()
                raise
            if response.get("id") != request_id:
                raise RuntimeError("MLX Audio worker 响应序号不匹配")
            if not response.get("ok"):
                raise RuntimeError(str(response.get("error") or "worker 操作失败"))
            result = response.get("result")
            return result if isinstance(result, dict) else {}

    def _read_response(self, timeout: float) -> dict:
        process = self._proc
        if process is None or process.stdout is None:
            raise RuntimeError("MLX Audio worker stdout 不可用")
        deadline = time.monotonic() + max(0.1, float(timeout))
        fd = process.stdout.fileno()
        while True:
            newline = self._response_buffer.find(b"\n")
            if newline >= 0:
                raw = bytes(self._response_buffer[:newline])
                del self._response_buffer[:newline + 1]
                try:
                    return json.loads(raw.decode("utf-8"))
                except (UnicodeError, json.JSONDecodeError) as exc:
                    raise RuntimeError(f"MLX Audio worker 返回无效响应：{exc}") from exc
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._stop_worker()
                raise TimeoutError(f"MLX Audio worker {timeout:.0f} 秒内没有响应")
            readable, _, _ = select.select([fd], [], [], remaining)
            if not readable:
                self._stop_worker()
                raise TimeoutError(f"MLX Audio worker {timeout:.0f} 秒内没有响应")
            chunk = os.read(fd, 65_536)
            if not chunk:
                code = process.poll()
                tail = self._read_worker_log_tail()
                raise RuntimeError(f"MLX Audio worker 已退出（status={code}）{tail}")
            self._response_buffer.extend(chunk)

    def _stop_worker(self) -> None:
        with self._process_lock:
            process, self._proc = self._proc, None
            self._response_buffer.clear()
            if process is None:
                return
            if process.poll() is None:
                try:
                    process.terminate()
                    process.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        pass
                except OSError:
                    pass
            for stream in (process.stdin, process.stdout):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass

    def _read_worker_log_tail(self, max_lines: int = 18) -> str:
        if not self._worker_log_path:
            return ""
        try:
            with open(self._worker_log_path, "r", encoding="utf-8", errors="replace") as stream:
                lines = stream.readlines()[-max_lines:]
        except OSError:
            return ""
        return "\nworker 日志：\n" + "".join(lines).strip() if lines else ""

    @staticmethod
    def _write_temp_wav(audio: np.ndarray, sample_rate: int) -> str:
        fd, path = tempfile.mkstemp(prefix="cmdtalk-audio-", suffix=".wav")
        try:
            with os.fdopen(fd, "wb") as stream:
                samples = np.nan_to_num(
                    np.asarray(audio, dtype=np.float32).reshape(-1),
                    nan=0.0, posinf=0.0, neginf=0.0,
                )
                samples = np.clip(samples, -1.0, 1.0)
                pcm = np.rint(samples * 32767.0).astype("<i2", copy=False)
                with wave.open(stream, "wb") as wav:
                    wav.setnchannels(1)
                    wav.setsampwidth(2)
                    wav.setframerate(int(sample_rate))
                    wav.writeframes(pcm.tobytes())
            os.chmod(path, 0o600)
        except Exception:
            try:
                os.unlink(path)
            except OSError:
                pass
            raise
        return path


class ModelEngine:
    """Manage a resident MLX Audio worker and serialize model operations."""

    def __init__(self, backend: Optional[ModelBackend] = None):
        self._backend: Optional[ModelBackend] = backend
        self._model_name = ""
        self._load_config: dict = {}
        self.trace: Optional[DictationTrace] = None
        self._transcribe_lock = threading.RLock()

    @property
    def is_loaded(self) -> bool:
        return self._backend is not None and self._backend.is_loaded

    @property
    def model_name(self) -> str:
        return self._model_name

    def get_backend_status(self) -> dict:
        if self._backend is None:
            return {"backend": "MLX Audio", "healthy": False, "detail": "未初始化"}
        getter = getattr(self._backend, "get_health_status", None)
        if callable(getter):
            return getter()
        return {
            "backend": "MLX Audio",
            "healthy": self.is_loaded,
            "detail": "模型常驻" if self.is_loaded else "未加载",
        }

    def load(self, model_path: str, model_name: str, backend: str = DEFAULT_BACKEND, **kwargs) -> bool:
        with self._transcribe_lock:
            if backend != DEFAULT_BACKEND:
                logger.error("未知模型后端：%s", backend)
                return False
            logger.info("模型引擎加载：backend=%s model=%s path=%s", backend, model_name, model_path)
            self._load_config = {
                "model_path": model_path,
                "model_name": model_name,
                "backend": backend,
                **kwargs,
            }
            if self._backend is not None:
                self._backend.unload()
            self._backend = MLXAudioBackend(
                language=kwargs.get("language", "zh"),
                transcription_timeout=kwargs.get("transcription_timeout", 120.0),
                models_dir=kwargs.get("models_dir"),
            )
            if self._backend.load(model_path, model_name=model_name, **kwargs):
                self._model_name = model_name
                return True
            self._model_name = ""
            return False

    def unload(self) -> None:
        with self._transcribe_lock:
            if self._backend is not None:
                logger.info("模型引擎卸载")
                self._backend.unload()
            self._model_name = ""

    def release_resources(self) -> None:
        with self._transcribe_lock:
            if self._backend is not None:
                logger.info("释放 MLX Audio worker 资源")
                self._backend.release_resources()

    def interrupt_backend(self) -> None:
        if self._backend is None:
            return
        interrupt = getattr(self._backend, "interrupt", None)
        if callable(interrupt):
            logger.warning("模型引擎：强制停止 MLX Audio worker（watchdog 自愈）")
            interrupt()

    def ensure_loaded(self) -> bool:
        with self._transcribe_lock:
            if self.is_loaded:
                check = getattr(self._backend, "ensure_ready", None)
                if not callable(check) or check():
                    return True
                logger.warning("MLX Audio worker 健康检查失败，准备重载")
                self._backend.release_resources()
            if not self._load_config:
                return False
            config = dict(self._load_config)
            model_path = config.pop("model_path")
            model_name = config.pop("model_name")
            backend = config.pop("backend", DEFAULT_BACKEND)
            return self.load(model_path, model_name, backend=backend, **config)

    def transcribe(self, audio: np.ndarray, **kwargs) -> TranscriptionResult:
        with self._transcribe_lock:
            start = time.monotonic()
            samples = np.asarray(audio, dtype=np.float32).reshape(-1)
            if not self.is_loaded:
                return TranscriptionResult("", 0.0, 0.0, "", False, "模型未加载")
            if samples.size == 0:
                return TranscriptionResult("", 0.0, 0.0, self._model_name, True)
            trace = kwargs.get("trace", self.trace)
            if isinstance(trace, DictationTrace):
                logger.info("%s model.transcribe begin samples=%s", trace.prefix("model"), len(samples))
            try:
                text = self._backend.transcribe(
                    samples,
                    trace=trace,
                    audio_path=kwargs.get("audio_path"),
                )
                elapsed = time.monotonic() - start
                if isinstance(trace, DictationTrace):
                    logger.info("%s model.transcribe done success=True elapsed=%.2fs", trace.prefix("model"), elapsed)
                return TranscriptionResult(
                    str(text or "").strip(),
                    len(samples) / 16_000,
                    elapsed,
                    self._model_name,
                    True,
                )
            except Exception as exc:
                logger.exception("MLX Audio 转录异常")
                return TranscriptionResult(
                    "", len(samples) / 16_000, time.monotonic() - start,
                    self._model_name, False, str(exc),
                )

    def extract_vad_audio(self, audio: np.ndarray, sample_rate: int) -> VADExtraction | None:
        with self._transcribe_lock:
            if self._backend is None or not self.is_loaded:
                return None
            extract = getattr(self._backend, "extract_vad_audio", None)
            if not callable(extract):
                return None
            return extract(audio, sample_rate)
