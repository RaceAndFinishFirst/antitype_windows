"""Shared single-thread executor serializing speech inference on Metal or CUDA."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Lock

_MLX_EXECUTOR: ThreadPoolExecutor | None = None
_EXECUTOR_LOCK = Lock()


def get_mlx_executor() -> ThreadPoolExecutor:
    """Return the process-wide single-thread MLX GPU executor."""
    global _MLX_EXECUTOR
    with _EXECUTOR_LOCK:
        if _MLX_EXECUTOR is None:
            _MLX_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="speech-inference")
        return _MLX_EXECUTOR
