"""Opt-in actual model warm-up gate on a fresh, dedicated, cloud-disabled Ollama.

Does not launch or stop Ollama itself, never sends any personal speech or text,
and uses only the explicit loopback endpoint supplied by the operator.
"""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from antitype_local.config import load_config
from antitype_local.runtime import Conversation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True, help="Fresh dedicated Ollama loopback URL; cloud must be disabled")
    parser.add_argument("--cold", action="store_true", help="Control: skip preload and run the same first-turn prompt")
    args = parser.parse_args()
    cfg = replace(load_config(Path("antitype-local.toml")), endpoint=args.endpoint,
                  preload_brain=not args.cold, voice_provider="off").validated()
    conv = Conversation(cfg)
    before = conv.brain._request("/api/ps").get("models", [])
    if before:
        raise RuntimeError("Expected a fresh dedicated Ollama instance without resident models; test cancelled.")
    if args.cold:
        cold_result = conv.turn(text="Reply with only the words: LOCAL OK.", speak=False)
        words = " ".join(re.sub(r"[^a-z0-9 ]", " ", cold_result["reply"].casefold()).split())
        passed = words in {"local ok", "local okay"}
        print(json.dumps({"cold_turn": cold_result["timing"], "expected_reply": passed, "passed": passed}), flush=True)
        return int(not passed)
    if not conv.start_preload():
        raise RuntimeError("Warm-up did not start.")
    started = time.monotonic()
    while conv.preload_status()["state"] == "loading":
        if time.monotonic() - started > 150:
            raise RuntimeError("Model warm-up timed out.")
        time.sleep(0.25)
    status = conv.preload_status()
    print(json.dumps({"startup_warmup": status}), flush=True)
    if status["state"] != "ready":
        return 1
    after = conv.brain._request("/api/ps").get("models", [])
    resident = next((item for item in after if item.get("model") == cfg.model or item.get("name") == cfg.model), None)
    print(json.dumps({"model_resident": resident is not None,
                      "size_vram_bytes": resident.get("size_vram") if resident else None}), flush=True)
    result = conv.turn(text="Reply with only the words: LOCAL OK.", speak=False)
    words = " ".join(re.sub(r"[^a-z0-9 ]", " ", result["reply"].casefold()).split())
    passed = resident is not None and words in {"local ok", "local okay"}
    print(json.dumps({"post_warmup_turn": result["timing"], "expected_reply": words in {"local ok", "local okay"},
                      "passed": passed}), flush=True)
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
