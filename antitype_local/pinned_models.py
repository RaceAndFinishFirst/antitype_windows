"""Fixed versions and checksums of the default Hugging Face models.

A pinned revision means a later change to the publisher's repository is never
picked up silently. The large weight files are also checked by SHA-256, because
the hub library does not do that itself.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path


@dataclass(frozen=True)
class PinnedModel:
    revision: str
    sha256: dict[str, str]


PINNED_MODELS = {
    "Systran/faster-whisper-small": PinnedModel("536b0662742c02347bc0e980a01041f333bce120", {
        "model.bin": "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"}),
    "Qwen/Qwen3-TTS-12Hz-0.6B-Base": PinnedModel("5d83992436eae1d760afd27aff78a71d676296fc", {
        "model.safetensors": "180b3b10eb1c9f1b4db7806d5475bae3071c0243c299d49926bab1da3b6946f6",
        "speech_tokenizer/model.safetensors": "836b7b357f5ea43e889936a3709af68dfe3751881acefe4ecf0dbd30ba571258"}),
}


def download_model(repo: str, folder: Path) -> None:
    """Download a model into folder; the default models are pinned and verified."""
    from huggingface_hub import snapshot_download

    pinned = PINNED_MODELS.get(repo)
    folder.mkdir(parents=True, exist_ok=True)
    # token=False: never send a saved Hugging Face login for these public files.
    snapshot_download(repo_id=repo, revision=pinned.revision if pinned else None, local_dir=str(folder), token=False)
    if pinned is None:
        print(f"Note: {repo} is not one of the default models, so its files were not verified.", flush=True)
        return
    for name, expected in pinned.sha256.items():
        with (folder / name).open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != expected:
                raise RuntimeError(f"{folder / name} does not match the published model. Delete that file and run setup again.")
    print(f"Verified {repo}.", flush=True)
