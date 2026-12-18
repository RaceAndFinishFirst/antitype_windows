"""Shared single-thread executor serializing all MLX Metal GPU work."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

_MLX_EXECUTOR: ThreadPoolExecutor | None = None


def get_mlx_executor() -> ThreadPoolExecutor:
    """Return the process-wide single-thread MLX GPU executor."""
    global _MLX_EXECUTOR
    if _MLX_EXECUTOR is None:
        _MLX_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mlx-gpu")
    return _MLX_EXECUTOR
