"""Works out what is missing, installs only that, and picks up where it stopped."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import importlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from urllib.parse import urlsplit

from ..config import LocalConfig, load_config
from .components import Component
from .session import ProcessGroup, child_environment, console_python, find_ollama, port_in_use, start_ollama
from .state import LauncherError, install_file

# Exact versions with hashes: pip refuses anything that differs.
BASE_PACKAGES = (("--require-hashes", "-r", "requirements-local.lock.txt"),
                 ("--require-hashes", "-r", "requirements-launcher.lock.txt"))
BASE_MODULES = ("faster_whisper", "huggingface_hub", "numpy", "pystray", "PIL")
OLLAMA_PAGE = "https://ollama.com/download/windows"
# Measured with CUDA PyTorch: 3.5 GB of packages took about 8 GB of disk.
PROGRAM_SPACE = 2.5
# pip continues a broken download itself (from pip 25.1).
PIP_ENVIRONMENT = {"PIP_RETRIES": "10", "PIP_RESUME_RETRIES": "20", "PIP_DEFAULT_TIMEOUT": "60",
                   "PIP_DISABLE_PIP_VERSION_CHECK": "1"}


@dataclass
class Step:
    title: str
    download_mb: int
    done: Callable[[], bool]
    run: Callable[[], None]
    # Room needed per downloaded MB: models are stored as they come, but programs are unpacked.
    space: float = 1.5


def read_config(root: Path) -> LocalConfig:
    try:
        return load_config(root / "antitype-local.toml")
    except (OSError, ValueError) as exc:
        raise LauncherError(f"antitype-local.toml has a problem: {exc}") from exc


def run(command: list[str], root: Path, attempts: int = 1, env: dict[str, str] | None = None) -> None:
    for attempt in range(1, attempts + 1):
        if subprocess.run(command, cwd=root, env=env or child_environment()).returncode == 0:
            return
        if attempt < attempts:
            print(f"That stopped early. Trying again from where it left off ({attempt + 1} of {attempts})...", flush=True)
            time.sleep(3 * attempt)
    raise LauncherError("This step did not finish.")


def packages_key(root: Path, arguments: tuple[str, ...]) -> str:
    """Changes whenever the packages asked for change, following -r files."""
    digest = hashlib.sha256()

    def add(items):
        items = list(items)
        for index, item in enumerate(items):
            if index and items[index - 1] == "-r":
                lines = (root / item).read_text(encoding="utf-8").splitlines()
                for line in lines:
                    line = line.split("#")[0].strip()
                    if line:
                        add(line.split() if line.startswith("-r") else [line])
            elif item != "-r":
                digest.update(item.encode() + b"\n")
    add(arguments)
    return digest.hexdigest()


def packages_step(root: Path, title: str, mb: int, groups, modules, remove=()) -> Step:
    state = install_file(root)
    keys = [packages_key(root, g) for g in groups]

    def done():
        finished = state.read().get("packages", [])
        importlib.invalidate_caches()
        return all(k in finished for k in keys) and all(importlib.util.find_spec(m) is not None for m in modules)

    def install():
        pip = [console_python(), "-m", "pip", "install"]
        old = [name for name in remove if any(importlib.metadata.distributions(name=name))]
        if old:
            run([console_python(), "-m", "pip", "uninstall", "-y", *old], root)
        for key, group in zip(keys, groups):
            run([*pip, *group], root, attempts=3, env=child_environment(**PIP_ENVIRONMENT))
            finished = state.read().get("packages", [])
            state.update(packages=sorted({*finished, key}))
    if all(importlib.util.find_spec(m) is not None for m in modules):
        mb = min(mb, 150)  # Only refreshing versions; the big packages are already here.
    return Step(title, mb, done, install, space=PROGRAM_SPACE)


def whisper_ready(cfg: LocalConfig) -> bool:
    folder = cfg.path(cfg.whisper_path)
    sizes = {"model.bin": 1, "config.json": 1, "tokenizer.json": 1}
    if cfg.whisper_repo == "Systran/faster-whisper-small":
        sizes["model.bin"] = 483_546_902
    # A half-copied model.bin once passed for a finished one, so check its size too.
    return all((folder / name).is_file() and (folder / name).stat().st_size >= size for name, size in sizes.items())


def ollama_store() -> Path:
    return Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama" / "models")


def ollama_model_ready(model: str) -> bool:
    """Look in Ollama's own folder, so nothing needs to be running."""
    name, _, tag = model.rpartition(":") if ":" in model.rsplit("/", 1)[-1] else (model, "", "latest")
    parts = name.split("/")
    parts = ["registry.ollama.ai", "library", *parts] if len(parts) == 1 else ["registry.ollama.ai", *parts] if len(parts) == 2 else parts
    try:
        manifest = json.loads(ollama_store().joinpath("manifests", *parts, tag).read_text(encoding="utf-8"))
        for layer in [manifest["config"], *manifest["layers"]]:
            if (ollama_store() / "blobs" / layer["digest"].replace(":", "-")).stat().st_size != layer["size"]:
                return False
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return True


def install_ollama(root: Path) -> None:
    if shutil.which("winget"):
        subprocess.run(["winget", "install", "--id", "Ollama.Ollama", "--exact", "--source", "winget", "--silent",
                        "--accept-package-agreements", "--accept-source-agreements"], cwd=root)
    if not find_ollama():
        import webbrowser
        webbrowser.open(OLLAMA_PAGE)
        raise LauncherError(f"Install Ollama from {OLLAMA_PAGE}, then double-click Antitype again.")


def pull_model(root: Path, cfg: LocalConfig, model: str) -> None:
    group = ProcessGroup()
    try:
        env = start_ollama(group, cfg, root / "data" / "logs")
        run([find_ollama(), "pull", model], root, attempts=5, env=env)
    finally:
        group.stop()


def model_step(root: Path, cfg: LocalConfig, model: str, title: str, mb: int) -> Step:
    return Step(title, mb, lambda: ollama_model_ready(model), lambda: pull_model(root, cfg, model))


def base_steps(root: Path, cfg: LocalConfig) -> list[Step]:
    return [
        packages_step(root, "Program files", 150, BASE_PACKAGES, BASE_MODULES),
        Step("Ollama, which runs the language model", 2000, lambda: find_ollama() is not None, lambda: install_ollama(root), PROGRAM_SPACE),
        # prefetch does its own retrying.
        Step("Speech recognition (Whisper)", 490, lambda: whisper_ready(cfg),
             lambda: run([console_python(), "-m", "antitype_local", "prefetch"], root)),
        model_step(root, cfg, cfg.model, f"Language model ({cfg.model})", 2500),
    ]


def component_steps(root: Path, cfg: LocalConfig, component: Component) -> list[Step]:
    steps = []
    if component.packages:
        steps.append(packages_step(root, f"{component.title}: program files", component.packages_mb, component.packages, component.ready_modules,
                                   component.remove_packages))
    if component.scripts:
        def run_scripts():
            for script in component.scripts:
                run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(root / script[0]), *script[1:]],
                    root, attempts=2, env=child_environment(**PIP_ENVIRONMENT))
        steps.append(Step(f"{component.title}: own setup", 0, lambda: component.files_present(cfg), run_scripts, PROGRAM_SPACE))
    if component.commands:
        def fetch():
            for command in component.commands:
                run([console_python(), "-m", "antitype_local", *command], root, attempts=3)
        steps.append(Step(component.title, component.download_mb - component.packages_mb, lambda: component.files_present(cfg), fetch))
    elif steps:
        steps[-1].download_mb = component.download_mb
    for model in component.ollama_models:
        steps.append(model_step(root, cfg, model, f"{component.title}: {model}", 0 if component.commands or steps else component.download_mb))
    return steps


def has_nvidia() -> bool:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return False
    try:
        return subprocess.run([exe, "-L"], capture_output=True, timeout=15).stdout.strip() != b""
    except (OSError, subprocess.TimeoutExpired):
        return False


def chosen_components(root: Path, cfg: LocalConfig, components: list[Component], extra: list[str]) -> list[Component]:
    """Recommended extras, what was asked for, and anything installed before (so updates refresh it)."""
    unknown = set(extra) - {c.name for c in components}
    if unknown:
        raise LauncherError(f"There is no extra called {', '.join(sorted(unknown))}. Available: {', '.join(c.name for c in components)}.")
    remembered = install_file(root).read().get("extras", [])
    return [c for c in components if c.name in extra or c.name in remembered or c.recommended or
            (not c.sensitive and c.ready_files and c.installed(cfg))]


def setup(root: Path, components: list[Component], extra: list[str], assume_yes: bool,
          stop_app: Callable[[], None] = lambda: None) -> None:
    cfg = read_config(root)
    chosen = chosen_components(root, cfg, components, extra)
    if any(c.needs_nvidia for c in chosen if c.name in extra) and not has_nvidia():
        raise LauncherError("That extra needs an NVIDIA graphics card, and this PC doesn't seem to have a working one.")
    steps = base_steps(root, cfg) + [s for c in chosen for s in component_steps(root, cfg, c)]
    missing = []
    print("\nAntitype setup\n")
    for step in steps:
        ready = step.done()
        print(f"  {'[ready]  ' if ready else '[missing]'} {step.title}")
        if not ready:
            missing.append(step)
    if missing:
        size = max(sum(s.download_mb for s in missing), 1)
        needed = sum(s.download_mb * s.space for s in missing) / 1000 + 1
        print(f"\nUp to {f'{size / 1000:.1f} GB' if size >= 1000 else f'{size} MB'} to download. Anything already on this PC is reused.")
        if not has_nvidia():
            print("No NVIDIA graphics card was found, so answers will be slow.")
        # Unpacking needs room as well.
        for place in {root, ollama_store()}:
            existing = next(p for p in (place, *place.parents) if p.exists())
            free = shutil.disk_usage(existing).free / 1e9
            if free < needed:
                raise LauncherError(f"Not enough free space on {existing.anchor}: {free:.1f} GB free, about {needed:.0f} GB needed.")
        if not assume_yes:
            input("Press Enter to install, or close this window to cancel. ")
        stop_app()
        for port in (cfg.port, urlsplit(cfg.endpoint).port):
            if port_in_use(port):
                raise LauncherError("Antitype is still running in another window. Close it, then try again.")
        for number, step in enumerate(missing, 1):
            print(f"\n[{number} of {len(missing)}] {step.title}", flush=True)
            try:
                if not step.done():
                    step.run()
                if not step.done():
                    raise LauncherError("This step finished, but something is still missing.")
            except LauncherError as exc:
                raise LauncherError(f"{step.title}: {exc}\nCheck your internet connection and double-click Antitype again. It continues where it stopped.") from exc
    install_file(root).update(extras=sorted(c.name for c in chosen))
    print("\nEverything is installed.")
    for component in chosen:
        for path in component.missing_user_files(cfg):
            print(f"{component.title} still needs {path}")


def ready_to_start(root: Path) -> bool:
    return all(step.done() for step in base_steps(root, read_config(root)))
