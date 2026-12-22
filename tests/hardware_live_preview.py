"""Optional hardware gate: real local Whisper on growing synthetic PCM snapshots.

Run from the repository root using the installed local virtual environment:
    .venv-local/Scripts/python.exe tests/hardware_live_preview.py

No microphone, real conversation model, cloud service, or model download is used.
The final turn uses a mock brain solely to verify the API boundary.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
import sys
import threading
import time
from unittest.mock import Mock
from urllib.request import Request, build_opener, ProxyHandler

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from antitype_local.audio import FliteVoice, WhisperSTT, pcm_wav, read_wav
from antitype_local.config import load_config
from antitype_local.runtime import Conversation
from antitype_local.server import LocalServer


def main() -> None:
    cfg = load_config(Path("antitype-local.toml"))
    phrase = "The quick brown fox jumps over the lazy dog. This assistant runs locally."
    original = FliteVoice(cfg).synthesize(phrase)
    pcm, rate = read_wav(original, cfg.max_recording_seconds)
    duration = len(pcm) / (2 * rate)
    brain = Mock()
    brain.reply.return_value = "Synthetic preview test complete."
    conversation = Conversation(cfg, brain=brain, stt=WhisperSTT(cfg), voice=Mock())
    client = build_opener(ProxyHandler({}))
    with LocalServer(conversation, port=0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def post(path: str, wav: bytes, *, final: bool = False):
            payload = {"recording":base64.b64encode(wav).decode("ascii")}
            if final:
                payload["speak"] = False
            req = Request(server.origin + path, data=json.dumps(payload).encode(), headers={
                "Content-Type":"application/json", "X-Local-Token":server.token, "Origin":server.origin,
            })
            start = time.perf_counter()
            with client.open(req, timeout=45) as response:
                result = json.load(response)
            return result, round(time.perf_counter() - start, 3)
        try:
            for seconds in sorted({min(2, duration), min(4, duration), duration}):
                frames = min(len(pcm), int(seconds * rate) * 2)
                result, elapsed = post("/api/partial", pcm_wav(pcm[:frames], rate))
                assert result.get("provisional") is True and isinstance(result.get("transcript"), str), result
                assert not conversation.history and brain.reply.call_count == 0
                print(json.dumps({"phase":"preview", "audio_seconds":round(seconds, 3), "elapsed_seconds":elapsed,
                                  "transcript":result["transcript"]}), flush=True)
            result, elapsed = post("/api/turn", original, final=True)
            normalized = result["transcript"].casefold()
            assert "quick brown fox" in normalized and "assistant runs locally" in normalized, result
            assert brain.reply.call_count == 1 and len(conversation.history) == 2
            print(json.dumps({"phase":"final", "audio_seconds":round(duration, 3), "elapsed_seconds":elapsed,
                              "transcript":result["transcript"], "passed":True}), flush=True)
        finally:
            server.shutdown()
            thread.join(2)


if __name__ == "__main__":
    main()
