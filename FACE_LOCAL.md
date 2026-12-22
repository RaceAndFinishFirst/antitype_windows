# Optional lifelike face

`-Face` replaces the animated robot with a talking face made from one photo. It runs on the NVIDIA GPU of the same PC. Face inference runs locally; when using Global Connect, the paired browser receives the animated face and audio over the private connection. The robot stays the fallback: it is shown while the face loads, if the face is not installed, and if rendering fails.

**Status:** works on Windows 11 with an RTX 3060 (12 GB). It renders about 62 frames per second and needs 25. In typed conversations with Kokoro, no frame reached the page late, and the face added about 0.3 seconds before the voice started. It used about 0.9 GB of video memory. [VALIDATION_WINDOWS.md](VALIDATION_WINDOWS.md#lifelike-face-real-model-on-the-rtx-3060) has the measurements.

The cloned voice (`-Voice qwen`) needs the same card. With it, the GPU renders every second frame and the processor fills in the ones between. Replies in our tests then had no silences inside them.

Not tried yet: a real person's photo, and judging the lip sync by eye and ear.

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

Click **Set up my clone → Your face** on the local browser page, open the camera and take a selfie (or choose an existing picture), confirm permission and save. Enable Lifelike face in Extras if needed and restart Antitype to load the portrait. See the [setup walkthrough](docs/EASY_START.md#make-it-your-clone), or use your phone’s camera through [Global Connect training](PHONE.md#train-your-clone-from-another-device).

For manual setup, save a photo as `%LOCALAPPDATA%\Antitype\face.jpg` and restart. Paste `%LOCALAPPDATA%\Antitype` into the File Explorer address bar to open the folder, which setup creates. Use a sharp, front-facing photo with the mouth closed and even light.

`data\face.jpg` in the project folder also works, and is used only when the first file does not exist. Git ignores it, but if the project folder is inside OneDrive, the photo is copied to the cloud.

Only animate a face you have permission to use. Until you add a photo, the app uses a CC0 sample portrait that ships with the package.

Use **Modules & settings → Avatar** on the Windows host to select the engine, compare the original portrait, adjust the output size, choose rendering backend and tune motion quality. Changes apply after restarting. Settings are also in the `[face]` section of `antitype-local.toml`: `enabled`, `photo` (the project-folder fallback), `size` (pixels, 640 by default), `renderer` (`auto`, or `torch` to skip TensorRT), and `motion` (`auto`, `full` or `half`). Full motion can compete with Qwen for GPU time; higher output resolution does not improve the model’s native likeness.

## How it works

1. `antitype_local/face_worker.py` runs in its own process and environment. At startup it registers the photo and renders a six-second idle loop with blinks.
2. Each spoken piece of a reply is queued as its own job (`antitype_local/face.py`). The page collects the frames from `/api/face/frames` with the launch token.
3. `antitype_local/web/face.js` draws the frame that matches the audio clock. The first piece waits up to one second for frames. After that, sound never waits for the picture.
4. With the cloned voice, `face_worker.py` renders every second frame and makes each one between by moving the pixels of its two neighbours halfway. `face-check --half-rate` shows the result. Kokoro runs on the processor, so with it every frame is rendered.
5. Interrupting a reply also cancels its remaining frames.

## Why this model

Checked in December 2026. The published speeds are the projects' own. We measured only talkinghead: 62 fps on an RTX 3060.

| Model | Published speed | Head motion from one photo | License |
|---|---|---|---|
| **[talkinghead](https://github.com/Ampixa/talkinghead)**, a smaller Ditto (chosen) | about 25 fps on an RTX 3050 Ti laptop, a slower card than the 3060 | Yes | Apache 2.0, with MIT parts |
| [Ditto](https://github.com/antgroup/ditto-talkinghead) | "Realtime"; tested on an A100 | Yes | Apache 2.0, but uses InsightFace models that are for non-commercial research |
| [MuseTalk 1.5](https://github.com/TMElyralab/MuseTalk) | 42 fps on an RTX 3080 Ti, [per LiveTalking](https://github.com/lipku/LiveTalking), which recommends that card or better | No, moves only the mouth of a video | MIT; its authors say to check the training data's terms before commercial use |
| [Wav2Lip](https://github.com/Rudrabha/Wav2Lip) | 60 fps on an RTX 3060, per LiveTalking (256-pixel version) | No, moves only the mouth of a video | Non-commercial only |
| [SoulX-FlashHead](https://github.com/Soul-AILab/SoulX-FlashHead) Lite | 96 fps on an RTX 4090; no 3060 figure | Yes | Not checked further |

talkinghead is a small, young project, so setup installs one fixed revision of it, and checks the package and its models by SHA-256. [Pinned downloads](docs/PROJECT_GUIDE.md#pinned-downloads) has the details. It finds faces with MediaPipe instead of InsightFace. TensorRT is proprietary NVIDIA software under NVIDIA's own license. `setup-face-windows.ps1 -NoTensorRT` leaves it out and uses PyTorch, which is slower.
