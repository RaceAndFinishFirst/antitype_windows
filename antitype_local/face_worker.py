"""Talking-face renderer process. Runs inside .venv-face, never in the main environment.

This file is started as a plain script, so it must not import antitype_local. It keeps
the talkinghead package, PyTorch and the graphics memory they use out of the assistant
process: if rendering crashes, only this process dies and the robot avatar takes over.

Pipes use frames of a 4-byte big-endian length, one kind byte and a body.
  in:  S job(u32) wav   speak    C last(u32)  cancel up to this job    X   exit
  out: R json  ready    I jpeg   idle frame    A json  idle loop complete
       J json  speech planned    F job(u32) jpeg    D json  job finished    E json  error
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
from io import BytesIO
import json
import math
import os
from pathlib import Path
import queue
import struct
import sys
import threading
import time

FPS = 25
IDLE_SECONDS = 6
MAX_MESSAGE = 32 * 1024 * 1024
JPEG_QUALITY = 88


class Cancelled(Exception):
    pass


def read_message(stream):
    """Return (kind, body), or None at end of input."""
    header = stream.read(4)
    if len(header) != 4:
        return None
    size, = struct.unpack(">I", header)
    if not 1 <= size <= MAX_MESSAGE:
        raise ValueError("Invalid face message size.")
    data = stream.read(size)
    if len(data) != size:
        return None
    return data[:1], data[1:]


def write_message(stream, kind: bytes, body: bytes = b"") -> None:
    stream.write(struct.pack(">I", 1 + len(body)) + kind + body)
    stream.flush()


def portrait_box(points, width: int, height: int) -> tuple[int, int, int, int]:
    """Square head-and-shoulders crop around face landmarks, kept inside the photo."""
    x0, y0 = min(p[0] for p in points), min(p[1] for p in points)
    x1, y1 = max(p[0] for p in points), max(p[1] for p in points)
    face = max(x1 - x0, y1 - y0, 1)
    side = int(min(width, height, max(face * 2.4, 64)))
    left = int(min(max((x0 + x1) / 2 - side / 2, 0), width - side))
    # Leave more room below the face than above it, for the neck and shoulders.
    top = int(min(max((y0 + y1) / 2 - side * 0.45, 0), height - side))
    return left, top, left + side, top + side


class TalkingFace:
    """The parts of ampixa_talkinghead.Avatar needed to stream frames instead of writing MP4 files.

    It uses the package's internal stages, so setup-face-windows.ps1 pins the exact revision.
    """

    def __init__(self, photo: Path, renderer: str, size: int):
        import cv2
        import numpy as np
        from ampixa_talkinghead import avatar as package
        from ampixa_talkinghead import renderers
        from ampixa_talkinghead._ambient import ambient_keypoints
        from ampixa_talkinghead._compositor import PutBack
        from ampixa_talkinghead.detector import FaceLandmarks
        self.cv2, self.np, self.package, self._ambient = cv2, np, package, ambient_keypoints
        # imdecode: cv2.imread cannot open non-ASCII paths on Windows. Both apply EXIF rotation.
        image = cv2.imdecode(np.frombuffer(photo.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("The face photo could not be read. Use a JPEG or PNG file.")
        landmarks = FaceLandmarks()
        try:
            points = landmarks.crop_landmarks(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))
        finally:
            landmarks.close()
        if points is None:
            raise ValueError("No face was found in the photo. Use a sharp, front-facing photo.")
        x0, y0, x1, y1 = portrait_box(points, image.shape[1], image.shape[0])
        portrait = cv2.resize(image[y0:y1, x0:x1], (size, size), interpolation=cv2.INTER_AREA)
        from tempfile import TemporaryDirectory
        with TemporaryDirectory(prefix="antitype-face-") as folder:
            source = Path(folder) / "portrait.png"
            cv2.imwrite(str(source), portrait)
            self.avatar = package.Avatar(source, renderer=renderer)
        self.avatar._render, self.avatar.backend = renderers.create(renderer)
        self.size = size
        self.put_back = PutBack()
        self.compositor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="face-composite")

    @property
    def backend(self) -> str:
        return self.avatar._render.backend

    def _jpeg(self, crop) -> bytes:
        info = self.avatar.info
        frame = self.put_back(info["img_rgb_lst"][0], self.put_back.to_hwc(crop), info["M_c2o_lst"][0])
        ok, data = self.cv2.imencode(".jpg", self.cv2.cvtColor(frame, self.cv2.COLOR_RGB2BGR),
                                     [self.cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
        if not ok:
            raise RuntimeError("A face frame could not be encoded.")
        return data.tobytes()

    def _frames(self, count: int, keypoints, cancelled):
        """Yield JPEGs in order. Pasting back runs beside the next batch's GPU work."""
        np, render = self.np, self.avatar._render
        features = self.avatar.info["f_s_lst"][0]
        pending = []
        for first in range(0, count, render.batch):
            if cancelled():
                raise Cancelled
            points = [keypoints(i) for i in range(first, min(first + render.batch, count))]
            crops = render([features] * len(points),
                           np.concatenate([p[0] for p in points]).astype(np.float32),
                           np.concatenate([p[1] for p in points]).astype(np.float32))
            ready, pending = pending, [self.compositor.submit(self._jpeg, crop) for crop in crops]
            for item in ready:
                yield item.result()
        for item in pending:
            yield item.result()

    def idle(self, cancelled=lambda: False):
        source = self.avatar.info["x_s_info_lst"][0]
        count = IDLE_SECONDS * FPS
        frame = self._ambient(source, self.avatar.kw["delta_eye_arr"], count, FPS, 1, idle=True)
        return self._frames(count, frame, cancelled)

    def speak(self, wav: bytes, cancelled=lambda: False):
        """Return (frame count, JPEG iterator) for one WAV reply."""
        import librosa
        np, avatar, package = self.np, self.avatar, self.package
        samples, _ = librosa.load(BytesIO(wav), sr=package.SR)
        if not len(samples):
            raise ValueError("The reply has no audio.")
        count = math.ceil(len(samples) / package.SR * FPS)
        features = avatar._audio_features(samples, count)
        package._seed(1)
        rng = np.random.default_rng(1)
        avatar._noise = lambda: rng.standard_normal((1, 80, 265), dtype=np.float32)
        if avatar._motion is None:
            if avatar.network_backend == "onnx":
                from ampixa_talkinghead.onnx_runtime import OneStepMotion
                avatar._motion = OneStepMotion(avatar._onnx_networks(), lambda: avatar._noise())
            else:
                avatar._motion = package._TorchOneStepMotion(lambda: avatar._noise())
        motion = avatar._motion_seq(features, package._emotion(None, avatar.kw["emo"]))
        gestures = package.gesture_offsets(package.auto_gestures(BytesIO(wav), 1.0, seed=1), len(motion))
        stitch = avatar._speech_stitch(count, 1.0)
        source = avatar.info["x_s_info_lst"][0]
        return len(motion), self._frames(len(motion), lambda i: stitch(source, motion[i], **gestures[i]), cancelled)


def serve(face, source, sink) -> None:
    """Render queued speech in order. A reader thread lets a cancel interrupt rendering."""
    jobs: queue.Queue = queue.Queue()
    cancelled_through = 0
    closed = False

    def reader():
        nonlocal cancelled_through, closed
        try:
            while (message := read_message(source)) is not None:
                kind, body = message
                if kind == b"S" and len(body) > 4:
                    jobs.put((struct.unpack(">I", body[:4])[0], body[4:]))
                elif kind == b"C" and len(body) == 4:
                    cancelled_through = struct.unpack(">I", body)[0]
                else:
                    break
        except (OSError, ValueError):
            pass
        closed = True
        jobs.put(None)

    def send(kind, value):
        write_message(sink, kind, json.dumps(value).encode())

    threading.Thread(target=reader, name="face-reader", daemon=True).start()
    send(b"R", {"backend": face.backend, "size": face.size, "fps": FPS})
    for jpeg in face.idle():
        write_message(sink, b"I", jpeg)
    send(b"A", {})
    while (item := jobs.get()) is not None:
        job, wav = item

        def cancelled():
            return closed or job <= cancelled_through

        if cancelled():
            continue
        started = time.perf_counter()
        try:
            total, frames = face.speak(wav, cancelled)
            send(b"J", {"job": job, "total": total, "plan_ms": round((time.perf_counter() - started) * 1000)})
            prefix = struct.pack(">I", job)
            for jpeg in frames:
                write_message(sink, b"F", prefix + jpeg)
            send(b"D", {"job": job, "render_ms": round((time.perf_counter() - started) * 1000), "backend": face.backend})
        except Cancelled:
            continue
        except BrokenPipeError:
            return
        except Exception as exc:
            send(b"E", {"job": job, "error": str(exc)[:300] or type(exc).__name__})


def vram_used_mib():
    import subprocess
    try:
        result = subprocess.run(["nvidia-smi", "--id=0", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                capture_output=True, text=True, timeout=5, check=True)
        return int(result.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def check(make_face, wav: bytes, output: Path) -> dict:
    """Time one reply the way the assistant plays it, and save it as an MP4 to look at."""
    import subprocess
    from tempfile import TemporaryDirectory
    import imageio_ffmpeg
    before = vram_used_mib()
    started = time.perf_counter()
    face = make_face()
    setup = time.perf_counter() - started
    for _ in face.speak(wav)[1]:  # warm up, so one-time initialization is not timed below
        pass
    started = time.perf_counter()
    total, frames = face.speak(wav)
    planned = time.perf_counter()
    arrivals, jpegs = [], []
    for jpeg in frames:
        arrivals.append(time.perf_counter())
        jpegs.append(jpeg)
    # The earliest start time that never leaves playback waiting for a frame.
    lead = max(at - started - i / FPS for i, at in enumerate(arrivals))
    span = arrivals[-1] - planned
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="antitype-face-") as folder:
        audio = Path(folder) / "speech.wav"
        audio.write_bytes(wav)
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-loglevel", "error", "-n", "-f", "image2pipe", "-c:v", "mjpeg",
                        "-r", str(FPS), "-i", "-", "-i", str(audio), "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", str(output)], input=b"".join(jpegs), check=True)
    return {"backend": face.backend, "frames": total, "speech_seconds": round(total / FPS, 2),
            "setup_seconds": round(setup, 1), "plan_seconds": round(planned - started, 2),
            "frames_per_second": round(total / span, 1), "real_time": total / span >= FPS,
            "wait_before_speaking_seconds": round(max(0, lead), 2),
            "vram_before_mib": before, "vram_after_mib": vram_used_mib(), "video": str(output)}


def download(folder: Path) -> None:
    """Setup only: fetch the pinned model revision. Skips the Apple and offline-only renderers."""
    from ampixa_talkinghead import weights
    from huggingface_hub import snapshot_download
    snapshot_download(weights.HF_REPO, revision=weights.HF_REVISION, local_dir=str(folder),
                      allow_patterns=["MANIFEST.json", "common/*", "onnx/*", "realtime/*", "web/*"])


def starter_photo() -> Path:
    """The CC0 portrait shipped inside the talkinghead package, used until a photo is added."""
    import ampixa_talkinghead
    return Path(ampixa_talkinghead.__file__).parent / "web" / "examples" / "face15.jpg"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--photo", type=Path)
    parser.add_argument("--renderer", default="auto")
    parser.add_argument("--size", type=int, default=640)
    parser.add_argument("--check", type=Path, metavar="MP4")
    parser.add_argument("--wav", type=Path)
    parser.add_argument("--download", type=Path, metavar="FOLDER")
    args = parser.parse_args()
    if args.download:
        download(args.download)
        return 0
    # Libraries print to standard output. Keep the message pipe private.
    sink = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())

    def make_face():
        photo = args.photo or starter_photo()
        return TalkingFace(photo, args.renderer, args.size)

    if args.check:
        example = starter_photo().with_name("english_male_2.wav")
        report = check(make_face, (args.wav or example).read_bytes(), args.check)
        sink.write(json.dumps(report, indent=2).encode() + b"\n")
        sink.flush()
        return 0
    try:
        face = make_face()
    except Exception as exc:
        with contextlib.suppress(OSError):
            write_message(sink, b"E", json.dumps({"error": str(exc)[:300] or type(exc).__name__}).encode())
        return 1
    serve(face, sys.stdin.buffer, sink)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
