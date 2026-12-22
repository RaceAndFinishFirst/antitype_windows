# Optional extras

Each `.toml` file here is one optional extra. The installer, tray menu and updater pick it up from the file, so adding one needs no change to the launcher.

```toml
title = "Short name for the menu"          # required
description = "What it gives you."
download_mb = 370                          # shown before installing
packages_mb = 20                           # how much of download_mb is `packages`; the rest is models
recommended = true                         # install and switch on without asking

# Setup, run in this order
remove_packages = []                       # uninstalled first, when a replacement shares their folder
packages = [["--require-hashes", "-r", "requirements-local-optional.lock.txt"]]   # each list is one `pip install`
commands = [["prefetch-optional", "--kokoro"]]         # each list is one `python -m antitype_local ...`
scripts = [["setup-face-windows.ps1", "-SkipCheck"]]   # a PowerShell setup script, if it needs its own environment
ollama_models = []                                     # pulled with Ollama

# It counts as installed when all of these exist. {names} are settings from antitype_local/config.py.
ready_files = ["{kokoro_path}/model.onnx"]
ready_modules = ["sherpa_onnx"]

# How it is used. Choose one.
voice = "kokoro"                           # adds a choice to the Voice menu (`serve --voice kokoro`)
serve_args = ["--preview", "sherpa"]       # adds an on/off choice; passed to `serve` while on
announce = "Connect:"                        # show the lines `serve` prints from here on, such as a pairing code

needs_nvidia = false
user_files = []                            # files only the person can supply, such as a photo
voice_recording = false                    # needs voice_ref.wav and voice_ref.txt, from the private folder or data/
```

The file name is the extra's name: `kokoro.toml` installs with `Antitype.cmd setup --with kokoro`.

Rules:

- **Anything that opens Antitype to other devices, or lets it act on the PC, needs `sensitive = true` and a `warning`.** It is then never installed or switched on by itself, and the person sees the warning first. Computer control and Global Connect belong here.
- Commands must be safe to run again, and must continue a partial download. Setup reruns them after a failure.
- Pin package versions with hashes (`--require-hashes` and a `.lock.txt` file).
- Never replace a finished model.
- List every large file in `ready_files`. Otherwise an interrupted download can pass for a finished one.

`tests/test_launcher.py` checks every file here.
