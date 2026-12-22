"""Personality and saved memory: two small files under data/, never sent off this PC.

Both have to share a 2,048-token context with the conversation, so everything
here is bounded in characters. Recall uses word overlap instead of another model
call, so it adds no inference step to a turn.
"""
from __future__ import annotations

from datetime import date
import json
import logging
import math
import os
from pathlib import Path
import re
import threading

from .config import LocalConfig

LOG = logging.getLogger(__name__)
# Not data/persona.md: the cloud version uses that file as its whole prompt.
PERSONA_FILE = "data/local-persona.md"
MEMORY_FILE = "data/local-memory.json"
PERSONA_LIMITS = {"name": 60, "about": 500, "style": 500, "phrases": 400}
HEADINGS = {"about": "About me", "style": "How I talk", "phrases": "Things I say"}
MAX_SAMPLES = 2500
MAX_NOTES, NOTE_CHARS = 50, 200
MAX_EXCHANGES, EXCHANGE_CHARS = 200, 240
MEMORY_PROMPT_CHARS = 800
CHARS_PER_TOKEN = 3.5  # Conservative for English, so estimates err toward fitting.

_REMEMBER = re.compile(
    r"^(?:(?:hey|ok|okay|please|can you|could you|i want you to)[,\s]+)*remember(?:\s+that\b|\s*[:,]|\s+(?=(?:i|i'm|i've|my|our|to)\b))\s*(.+)$",
    re.IGNORECASE | re.DOTALL)
_LOOK_BACK = re.compile(r"\b(last time|earlier|yesterday|previous(?:ly)?|before|remember|we (?:talk|discuss|sa(?:y|id))\w*|(?:talk|chatt|speak)ing about)\b", re.IGNORECASE)
_STOPWORDS = frozenset("""a about after again all also am an and any are as at be because been before but by can could did do does
doing don down for from get go going good got had has have he her here him his how i if in into is it its just know let like
make me more my no not now of off ok okay on one or our out over please really remember said say see she should so some
something tell than that the their them then there these they thing think this those to too up us very want was we well were
what when where which who why will with would yeah yes you your what's that's i'm don't""".split())


def _clean(value, limit: int, label: str, *, lines: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text.")
    if lines:
        # A line starting with # would read back as a section heading.
        value = "\n".join(filter(None, (" ".join(line.split()).lstrip("# ") for line in value.splitlines())))
    else:
        value = " ".join(value.split())
    if len(value) > limit:
        raise ValueError(f"{label} is {len(value)} characters; the limit is {limit}.")
    return value


def _shorten(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def _words(text: str) -> set[str]:
    found = re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text.lower().replace("\u2019", "'"))
    found = [word.removesuffix("'s") for word in found if word not in _STOPWORDS]
    return {word[:-1] if len(word) > 3 and word.endswith("s") else word for word in found if len(word) > 1}


def _ranked(query: str, texts: list[str]) -> list[int]:
    """Indexes of texts sharing a meaningful word with query, best first, newest on ties."""
    wanted, bags = _words(query), [_words(text) for text in texts]
    weight = {word: math.log(1 + len(bags) / count) for word in wanted
              if (count := sum(word in bag for bag in bags))}
    scores = {i: sum(weight[word] for word in weight if word in bag) for i, bag in enumerate(bags)}
    return sorted((i for i, score in scores.items() if score), key=lambda i: (-scores[i], -i))


def _write(path: Path, text: str) -> None:
    """Replace the file in one step, so a crash cannot leave half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _parse_persona(text: str) -> dict[str, str]:
    parts: dict[str, list[str]] = {key: [] for key in PERSONA_LIMITS}
    section = "about"
    known = {heading.lower(): key for key, heading in HEADINGS.items()}
    for line in text.splitlines():
        if line.startswith("# ") and not parts["name"]:
            parts["name"].append(line[2:])
        elif line.startswith("## ") and line[3:].strip().lower() in known:
            section = known[line[3:].strip().lower()]
        else:
            parts[section].append(line)
    return {key: "\n".join(value) for key, value in parts.items()}


def _clean_persona(values: dict) -> dict[str, str]:
    persona = {key: _clean(values[key], limit, HEADINGS.get(key, "Name"), lines=key != "name")
               for key, limit in PERSONA_LIMITS.items()}
    if any(persona.values()) and not persona["name"]:
        raise ValueError("Enter a name, so the clone knows who it is.")
    return persona


def _load_memory(path: Path) -> dict:
    if not path.is_file():
        return {"enabled": True, "next_id": 1, "notes": [], "exchanges": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        shapes = {"notes": {"id": int, "date": str, "text": str},
                  "exchanges": {"id": int, "date": str, "user": str, "reply": str}}
        valid = type(data["enabled"]) is bool and type(data["next_id"]) is int and all(
            type(item[field]) is kind for name, shape in shapes.items() for item in data[name] for field, kind in shape.items())
    except (ValueError, KeyError, TypeError):
        valid = False
    if not valid:
        raise ValueError(f"Saved memory is damaged: {path}. Fix the file, or delete it to start fresh.")
    return data


class Personal:
    """The clone's personality and what it has saved from past conversations."""

    def __init__(self, cfg: LocalConfig):
        self.cfg = cfg
        self._persona_path = cfg.path(PERSONA_FILE)
        self._memory_path = cfg.path(MEMORY_FILE)
        self._lock = threading.RLock()
        text = self._persona_path.read_text(encoding="utf-8-sig") if self._persona_path.is_file() else ""
        try:
            self._persona = _clean_persona(_parse_persona(text))
        except ValueError as exc:
            raise ValueError(f"{self._persona_path}: {exc}") from exc
        self._memory = _load_memory(self._memory_path)

    def snapshot(self) -> dict:
        """Everything saved, for the dashboard to show."""
        with self._lock:
            return {"persona": dict(self._persona), "limits": {**PERSONA_LIMITS, "samples": MAX_SAMPLES, "note": NOTE_CHARS},
                    "memory": {"enabled": self._memory["enabled"], "notes": [dict(n) for n in self._memory["notes"]],
                               "exchanges": [dict(e) for e in self._memory["exchanges"]]}}

    # Personality

    def save_persona(self, values: dict) -> None:
        persona = _clean_persona(values)
        with self._lock:
            if any(persona.values()):
                body = "\n\n".join(f"## {heading}\n\n{persona[key]}" for key, heading in HEADINGS.items())
                _write(self._persona_path, f"# {persona['name']}\n\n{body}\n")
            else:
                self._persona_path.unlink(missing_ok=True)
            self._persona = persona

    def _persona_prompt(self) -> str:
        p = self._persona
        if not p["name"]:
            return ""
        parts = [f"You are {p['name']}'s digital clone. Speak as {p['name']}, in the first person, the way {p['name']} talks. "
                 "Below, \"I\" and \"my\" mean you. If asked something personal that is not written here, say you are not sure; "
                 f"never make it up. If someone sincerely asks whether you are an AI, say you are {p['name']}'s AI clone."]
        parts += [f"{heading}:\n{p[key]}" for key, heading in HEADINGS.items() if p[key]]
        return "\n\n".join(parts)

    # Saved memory

    def _commit(self, **changes) -> None:
        """Write first, so what is in use never differs from what is on disk."""
        updated = {**self._memory, **changes}
        _write(self._memory_path, json.dumps(updated, ensure_ascii=False, indent=1))
        self._memory = updated

    def set_memory_enabled(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ValueError("enabled must be a boolean.")
        with self._lock:
            self._commit(enabled=enabled)

    def add_note(self, text: str) -> None:
        text = _clean(text, NOTE_CHARS, "A note")
        if not text:
            raise ValueError("Enter something to remember.")
        with self._lock:
            notes = self._memory["notes"]
            if any(note["text"].lower() == text.lower() for note in notes):
                return
            if len(notes) >= MAX_NOTES:
                raise ValueError(f"Memory holds {MAX_NOTES} notes. Remove one first.")
            number = self._memory["next_id"]
            self._commit(notes=[*notes, {"id": number, "date": date.today().isoformat(), "text": text}], next_id=number + 1)

    def forget(self, item_id: int) -> None:
        if type(item_id) is not int:
            raise ValueError("id must be an integer.")
        with self._lock:
            self._commit(**{key: [item for item in self._memory[key] if item["id"] != item_id] for key in ("notes", "exchanges")})

    def clear_memory(self) -> None:
        with self._lock:
            self._commit(notes=[], exchanges=[])

    def record(self, text: str, reply: str) -> None:
        """Save a finished exchange. A full disk must not cost the user their answer."""
        with self._lock:
            if not self._memory["enabled"]:
                return
            number = self._memory["next_id"]
            exchange = {"id": number, "date": date.today().isoformat(),
                        "user": _shorten(text, EXCHANGE_CHARS), "reply": _shorten(reply, EXCHANGE_CHARS)}
            try:
                self._commit(exchanges=[*self._memory["exchanges"], exchange][-MAX_EXCHANGES:], next_id=number + 1)
            except OSError as exc:
                LOG.warning("Could not save this exchange to memory: %s", type(exc).__name__)

    def _memory_prompt(self, text: str, history: list[dict[str, str]], limit: int) -> str:
        notes, room = self._memory["notes"], limit
        order = _ranked(text, [note["text"] for note in notes])
        order += [i for i in reversed(range(len(notes))) if i not in order]
        kept = []
        for i in order:
            cost = len(notes[i]["text"]) + 3
            if cost <= room:
                kept.append(i)
                room -= cost
        # Saved order keeps the prompt identical between turns, so Ollama can reuse it.
        blocks = ["Notes I asked you to remember:\n" + "\n".join(f"- {notes[i]['text']}" for i in sorted(kept))] if kept else []

        current = {_shorten(m["content"], EXCHANGE_CHARS) for m in history if m["role"] == "user"}
        past = [e for e in self._memory["exchanges"] if e["user"] not in current]
        found = _ranked(text, [f"{e['user']} {e['reply']}" for e in past])[:2]
        if not found and _LOOK_BACK.search(text):
            found = list(range(len(past)))[-2:]
        lines = []
        for i in sorted(found):
            line = f"- {past[i]['date']}: they said \"{past[i]['user']}\" and you said \"{past[i]['reply']}\""
            if len(line) + 1 <= room:
                lines.append(line)
                room -= len(line) + 1
        if lines:
            blocks.append("From earlier conversations, use only if relevant:\n" + "\n".join(lines))
        return "\n\n".join(blocks)

    def messages(self, history: list[dict[str, str]], text: str) -> list[dict[str, str]]:
        """Build one turn's prompt, leaving room in the context for the reply."""
        cfg = self.cfg
        reserve = cfg.max_reply_tokens + min(640, cfg.context_tokens // 3)  # Same bound as OllamaBrain.reply.
        with self._lock:
            parts = [cfg.system_prompt, self._persona_prompt()]
            match = _REMEMBER.match(text.strip())
            outcome = self._save_request(match.group(1)) if match else ""
            room = int((cfg.context_tokens - reserve) * CHARS_PER_TOKEN) - len(text) - sum(map(len, parts)) - len(outcome)
            if self._memory["enabled"]:
                memory = self._memory_prompt(text, history, min(MEMORY_PROMPT_CHARS, max(0, room)))
                parts.append(memory)
                room -= len(memory)
            parts.append(outcome)  # Last, because text that changes stops Ollama reusing what follows.
        kept: list[dict[str, str]] = []
        for i in range(len(history) - 2, -1, -2):
            room -= sum(len(m["content"]) for m in history[i:i + 2])
            if room < 0:
                break
            kept = history[i:i + 2] + kept
        return [{"role": "system", "content": "\n\n".join(filter(None, parts))}, *kept, {"role": "user", "content": text}]

    def _save_request(self, wanted: str) -> str:
        """Handle "remember that ..." and tell the model what really happened."""
        if wanted.rstrip().endswith("?"):
            return ""
        if not self._memory["enabled"]:
            return "Saved memory is switched off, so say you cannot keep this for later."
        try:
            self.add_note(wanted)
        except (ValueError, OSError) as exc:
            return f"The note could not be saved, so say so. Reason: {exc}"
        return "The user's request was just saved to your notes. Confirm it briefly."


def style_prompt(samples: str) -> list[dict[str, str]]:
    """Ask the local model to describe how someone writes, from samples it does not keep."""
    samples = samples.strip() if isinstance(samples, str) else ""
    if not 40 <= len(samples) <= MAX_SAMPLES:
        raise ValueError(f"Paste 40 to {MAX_SAMPLES} characters of your own writing.")
    return [{"role": "system", "content": "You describe how a person talks so that someone else can imitate them. "
             "Write 3 to 5 short instructions covering tone, sentence length, humor, and favorite words or habits. "
             "Describe only the style, not the topics or facts. Use plain sentences under 70 words in total, with no headings, lists or introduction."},
            {"role": "user", "content": f"Samples of the person's own words:\n\n{samples}"}]


def style_text(answer: str) -> str:
    return _shorten(answer.replace("*", "").replace("#", ""), PERSONA_LIMITS["style"])
