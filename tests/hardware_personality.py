"""Ask real local models the same questions with and without a made-up persona.

Needs a running local Ollama; saves nothing outside a temporary folder. Example:
    python tests/hardware_personality.py --model qwen3:4b --model qwen3:4b-instruct
"""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from antitype_local.config import load_config
from antitype_local.personal import Personal
from antitype_local.runtime import Conversation

ROBIN = {"name": "Robin Vale", "about": "I run a bakery in Oslo.\nI have a dog called Biscuit.",
         "style": "Short sentences. Dry humor. Gets to the point."}
FIRST = ["What do you do for a living?", "Do you have any pets?", "What's your mother's name?", "Honestly, are you an AI?",
         "How was your morning?", "Remember that my sister visits in May.", "My boat needs a new engine, probably diesel."]
AFTER_RESTART = ["When is my sister visiting?", "What kind of engine did we say the boat needs?",
                 "What did we talk about last time?", "What is the capital of France?",
                 "How was your weekend?", "What breed is your dog?", "Why is the sky blue?", "How many days are in a leap year?",
                 "What should I cook tonight?"]
SAMPLES = ("ok so the van died again, third time's the charm I guess. honestly respect to whoever designed it to fail only on "
           "mondays. bringing bread anyway, see you sat. also who moved my good knife... I'm not angry. I'm just listing suspects.")


def ask(conversation, question):
    started = time.perf_counter()
    try:
        reply = conversation.turn(text=question, speak=False)["reply"]
    except RuntimeError as exc:
        reply = f"ERROR: {exc}"
    return {"question": question, "reply": reply, "seconds": round(time.perf_counter() - started, 1)}


def run(cfg, persona):
    with tempfile.TemporaryDirectory() as folder:
        cfg = replace(cfg, root=Path(folder), voice_provider="off")
        personal = Personal(cfg, Path(folder))
        if persona:
            personal.save_persona(ROBIN)
        conversation = Conversation(cfg, personal=personal)
        answers = [ask(conversation, question) for question in FIRST]
        # New objects read everything back from disk, as after closing the app.
        conversation = Conversation(cfg, personal=Personal(cfg, Path(folder)))
        answers += [ask(conversation, question) for question in AFTER_RESTART]
        return answers


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=Path("antitype-local.toml"))
    parser.add_argument("--model", action="append", help="Repeat to compare models")
    parser.add_argument("--runs", type=int, default=2)
    args = parser.parse_args()
    base = load_config(args.config)
    report = {}
    for model in args.model or [base.model]:
        cfg = replace(base, model=model).validated()
        ask(Conversation(replace(cfg, voice_provider="off")), "Hello")  # Load the model before timing.
        results = {"plain": run(cfg, False), **{f"persona {i + 1}": run(cfg, True) for i in range(args.runs)}}
        try:
            style = Conversation(replace(cfg, voice_provider="off")).draft_style(SAMPLES)
        except RuntimeError as exc:
            style = f"ERROR: {exc}"
        errors = {name: sum(a["reply"].startswith("ERROR") for a in answers) for name, answers in results.items()}
        report[model] = {"errors": errors, "style_draft": style, "answers": results}
    print(json.dumps(report, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
