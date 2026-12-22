# Optional lifelike face

`-Face` replaces the animated robot with a talking face made from one photo. It runs on the NVIDIA GPU of the same PC. Antitype sends no photo, audio or video off the computer. The robot stays the fallback: it is shown while the face loads, if the face is not installed, and if rendering fails.

**Status:** tested with stand-in frames, and the real model has rendered a sample on a CPU, far slower than real time. It has **not** run on an NVIDIA GPU or on Windows yet, so its speed on the RTX 3060 is still unknown.

## Install and run

After the base setup in [LOCAL.md](LOCAL.md), in PowerShell from the repository folder:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-face-windows.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\start-local.ps1 -Voice kokoro -Preload -Face
```

Setup creates a separate `.venv-face`, so nothing changes in `.venv-local`. It downloads PyTorch with CUDA 12.1, TensorRT, and about 230 MB of models. It ends with `face-check`, which renders a sample to `%LOCALAPPDATA%\Antitype\face-check-*.mp4` and prints the speed and video memory. The first run can take several minutes, because TensorRT compiles the models for the GPU. Run the check again at any time, and close other GPU programs first:

```powershell
.\.venv-local\Scripts\python.exe -m antitype_local face-check
```

`real_time` must be `true`, which means at least 25 frames per second.

## Use your own face

Save a photo as `%LOCALAPPDATA%\Antitype\face.jpg` and restart. Paste `%LOCALAPPDATA%\Antitype` into the File Explorer address bar to open the folder, which setup creates. Use a sharp, front-facing photo with the mouth closed and even light.

`data\face.jpg` in the project folder also works, and is used only when the first file does not exist. Git ignores it, but if the project folder is inside OneDrive, the photo is copied to the cloud.

Only animate a face you have permission to use. Until you add a photo, the app uses a CC0 sample portrait that ships with the package.

Settings are in the `[face]` section of `antitype-local.toml`: `enabled`, `photo` (the project-folder fallback), `size` (pixels, 640 by default) and `renderer` (`auto`, or `torch` to skip TensorRT).

## How it works

1. `antitype_local/face_worker.py` runs in its own process and environment. At startup it registers the photo and renders a six-second idle loop with blinks.
2. Each spoken piece of a reply is queued as its own job (`antitype_local/face.py`). The page collects the frames from `/api/face/frames` with the launch token.
3. `antitype_local/web/face.js` draws the frame that matches the audio clock. The first piece waits up to one second for frames. After that, sound never waits for the picture.
4. Interrupting a reply also cancels its remaining frames.

## Why this model

Checked in December 2026. The speeds are the projects' own, not ours.

| Model | Published speed | Head motion from one photo | License |
|---|---|---|---|
| **[talkinghead](https://github.com/Ampixa/talkinghead)**, a smaller Ditto (chosen) | about 25 fps on an RTX 3050 Ti laptop, a slower card than the 3060 | Yes | Apache 2.0, with MIT parts |
| [Ditto](https://github.com/antgroup/ditto-talkinghead) | "Realtime"; tested on an A100 | Yes | Apache 2.0, but uses InsightFace models that are for non-commercial research |
| [MuseTalk 1.5](https://github.com/TMElyralab/MuseTalk) | 42 fps on an RTX 3080 Ti, [per LiveTalking](https://github.com/lipku/LiveTalking), which recommends that card or better | No, moves only the mouth of a video | MIT; its authors say to check the training data's terms before commercial use |
| [Wav2Lip](https://github.com/Rudrabha/Wav2Lip) | 60 fps on an RTX 3060, per LiveTalking (256-pixel version) | No, moves only the mouth of a video | Non-commercial only |
| [SoulX-FlashHead](https://github.com/Soul-AILab/SoulX-FlashHead) Lite | 96 fps on an RTX 4090; no 3060 figure | Yes | Not checked further |

talkinghead is a small, young project, so `requirements-local-face.txt` pins one revision. It finds faces with MediaPipe instead of InsightFace. TensorRT is proprietary NVIDIA software under NVIDIA's own license. `setup-face-windows.ps1 -NoTensorRT` leaves it out and uses PyTorch, which is slower.
