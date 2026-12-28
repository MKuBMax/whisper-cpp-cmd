"""Cancellable, atomic MLX Audio model download from Hugging Face Hub."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import shutil
import threading
import time
import uuid

from tqdm.auto import tqdm


logger = logging.getLogger(__name__)
RECOMMENDED_MODEL = "whisper-large-v3-turbo-asr-fp16"
RECOMMENDED_MODEL_REPO = "mlx-community/whisper-large-v3-turbo-asr-fp16"
MODEL_MANIFEST = "cmdtalk_model.json"


def _progress_class(owner: "ModelDownload", updated):
    class DownloadProgress(tqdm):
        def __init__(self, *args, **kwargs):
            self._tracks_bytes = kwargs.get("unit") == "B"
            self._downloaded_bytes = kwargs.get("initial", 0)
            # App progress is rendered in the dashboard. Keep Hugging Face's
            # nested tqdm output out of the user's log while retaining our own
            # byte counter for the UI callback.
            kwargs["disable"] = True
            super().__init__(*args, **kwargs)

        def update(self, n=1):
            if owner._cancel.is_set():
                raise InterruptedError("已取消下载，可随时重试")
            if self._tracks_bytes:
                self._downloaded_bytes += n
                owner._set_progress(self._downloaded_bytes, self.total, updated)
            result = super().update(n)
            return result

        def refresh(self, *args, **kwargs):
            if owner._cancel.is_set():
                raise InterruptedError("已取消下载，可随时重试")
            return super().refresh(*args, **kwargs)

    return DownloadProgress


class ModelDownload:
    def __init__(self):
        self.active = False
        self.message = ""
        self.progress = 0.0
        self._cancel = threading.Event()
        self._last_update_at = 0.0
        self._lock = threading.Lock()

    def cancel(self):
        self._cancel.set()

    def _set_progress(self, downloaded, total, updated):
        if total:
            self.progress = max(0.0, min(1.0, float(downloaded) / float(total)))
            self.message = f"正在下载 MLX 模型 · {self.progress:.0%}"
        else:
            self.message = "正在下载 MLX 模型…"
        now = time.monotonic()
        if updated is not None and now - self._last_update_at >= 0.25:
            self._last_update_at = now
            try:
                updated()
            except Exception:
                logger.debug("模型下载进度回调失败", exc_info=True)

    def start(self, directory, completed, updated=None):
        with self._lock:
            if self.active:
                return False
            self.active = True
            self.message = "正在连接 Hugging Face…"
            self.progress = 0.0
            self._cancel.clear()

        def work():
            temporary = None
            success = False
            target = Path(directory).expanduser().resolve() / RECOMMENDED_MODEL
            try:
                from huggingface_hub import snapshot_download

                target.parent.mkdir(parents=True, exist_ok=True)
                temporary = target.parent / f".{target.name}.download-{uuid.uuid4().hex}"
                self.message = "正在下载 MLX Whisper Turbo…"
                snapshot_download(
                    repo_id=RECOMMENDED_MODEL_REPO,
                    local_dir=str(temporary),
                    cache_dir=str(target.parent / "huggingface"),
                    max_workers=4,
                    tqdm_class=_progress_class(self, updated),
                )
                if self._cancel.is_set():
                    raise InterruptedError("已取消下载，可随时重试")
                config_path = temporary / "config.json"
                weights = tuple(temporary.glob("*.safetensors")) + tuple(
                    temporary.glob("*.npz")
                )
                if not config_path.is_file() or not any(path.stat().st_size > 0 for path in weights):
                    raise OSError("下载结果缺少 config.json 或模型权重")
                (temporary / MODEL_MANIFEST).write_text(
                    json.dumps(
                        {
                            "schema_version": 1,
                            "engine": "mlx-audio",
                            "repo_id": RECOMMENDED_MODEL_REPO,
                        },
                        ensure_ascii=False,
                        indent=2,
                    ) + "\n",
                    encoding="utf-8",
                )
                if target.exists():
                    raise FileExistsError(f"模型目录已存在：{target}")
                os.replace(temporary, target)
                temporary = None
                success = True
                self.progress = 1.0
                self.message = "下载完成，正在加载模型…"
            except InterruptedError as exc:
                self.message = str(exc)
            except Exception as exc:
                self.message = "下载失败，请检查网络后重试。"
                logger.exception("MLX Audio 模型下载失败：%s", exc)
            finally:
                if temporary is not None:
                    shutil.rmtree(temporary, ignore_errors=True)
                with self._lock:
                    self.active = False
                try:
                    completed(success)
                except Exception:
                    logger.debug("模型下载完成回调失败", exc_info=True)

        threading.Thread(target=work, name="ModelDownload", daemon=True).start()
        return True
