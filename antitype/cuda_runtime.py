"""CUDA checks shared by the Windows CLI and Qwen backend."""

from __future__ import annotations

import importlib
from typing import Any

GIB = 1024 ** 3


def check_cuda(device: str = "cuda:0", min_free_vram_gib: float = 5.0) -> tuple[Any, str]:
    """Fail early if CUDA is unavailable or Windows has too little free VRAM."""
    if not device.startswith("cuda:") or not device[5:].isdigit():
        raise ValueError("Windows voice.device must look like cuda:0.")
    if min_free_vram_gib <= 0:
        raise ValueError("min_free_vram_gib must be positive.")
    try:
        torch = importlib.import_module("torch")
    except (ImportError, OSError) as exc:
        raise RuntimeError("CUDA PyTorch not installed. Run setup-windows.ps1.") from exc
    if not torch.cuda.is_available():
        raise RuntimeError("PyTorch cannot access CUDA. Install the CUDA wheel using setup-windows.ps1.")
    index = int(device[5:])
    if index >= torch.cuda.device_count():
        raise RuntimeError(f"CUDA device {device} is not available.")
    free, total = torch.cuda.mem_get_info(index)
    name = torch.cuda.get_device_name(index)
    summary = f"{name}: {free/GIB:.1f} GiB free / {total/GIB:.1f} GiB total"
    if free < min_free_vram_gib * GIB:
        raise RuntimeError(
            f"{summary}; require {min_free_vram_gib:g} GiB free before loading voice. "
            "Close other GPU-heavy apps and try again."
        )
    return torch, summary
