"""Split a streaming reply into short pieces that can be spoken straight away."""
from __future__ import annotations

from dataclasses import dataclass
import re

# A full stop after one of these does not end a sentence.
_ABBREVIATIONS = frozenset("mr mrs ms dr prof sr jr st vs etc e.g i.e eg ie approx no inc ltd dept fig u.s u.k a.m p.m".split())
_SENTENCE_END = re.compile(r"[.!?]+[\"')\]”’]*(?=\s)|\n+")
_CLAUSE_END = re.compile(r"[,;:](?=\s)|\s[–—-](?=\s)")
# How long a piece takes to prepare and to hear, rounded to the safe side from
# timings on the RTX 3060. A piece that takes longer to prepare than everything
# before it takes to hear would leave a silence.
PIECE_MS = 250
PREPARE_MS_PER_CHAR = 24
HEARD_MS_PER_CHAR = 50


@dataclass(frozen=True)
class Pace:
    """How to cut a reply so that speech starts soon and then keeps going."""
    # Shorter sentences are spoken together with what follows.
    min_chars: int = 25
    # A long opening sentence stops at a comma from first_min on, or before a
    # joining word near first_chars, so that speech starts sooner.
    first_min: int = 35
    first_chars: int = 45
    first_max: int = 60
    # The part of the listening time in which the next piece can be prepared.
    free: float = 1.0


NORMAL = Pace()
# The lifelike face renders each piece on the same GPU as the cloned voice, which
# takes about half the time. A longer first piece gives the voice a head start.
SHARED_GPU = Pace(min_chars=45, first_min=50, first_chars=65, first_max=80, free=0.5)
_JOINING_WORD = re.compile(r"\s(?=(?:because|and|but|or|so|that|which|when|while|where|if|with|for|from|by|in|as|to)\s)", re.IGNORECASE)


_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u20E3]+")


def speakable(text: str) -> str:
    """Remove emojis and Markdown marks that a voice would read aloud or stumble over."""
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = _EMOJI.sub(" ", text)
    text = re.sub(r"(?m)^\s*(?:[#>]+|[-*•]|\d+[.)])\s+", "", text)
    # Lines without punctuation, such as list items, still need a pause between them.
    text = re.sub(r"([^\s.!?,;:])[ \t]*\n\s*(?=\S)", r"\1. ", re.sub(r"[*`#_~|]+", " ", text))
    text = " ".join(text.split())
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    return text if re.search(r"\w", text) else ""


class SpeechSegmenter:
    """Feed text as it arrives; get back complete pieces no longer than the limit."""

    def __init__(self, max_chars: int, pace: Pace = NORMAL):
        self.max_chars = max_chars
        self.pace = pace
        self._min = min(pace.min_chars, max_chars // 2)
        self._buffer = ""
        self._lead_ms: int | None = None  # time to prepare the next piece in

    def feed(self, delta: str) -> list[str]:
        self._buffer += delta
        pieces = []
        while (cut := self._cut()) is not None:
            piece, self._buffer = self._buffer[:cut].strip(), self._buffer[cut:].lstrip()
            if piece:
                pieces.append(piece)
                left = 0 if self._lead_ms is None else max(0, self._lead_ms - PIECE_MS - PREPARE_MS_PER_CHAR * len(piece))
                self._lead_ms = left + int(HEARD_MS_PER_CHAR * self.pace.free * len(piece))
        return pieces

    def flush(self) -> list[str]:
        pieces = self.feed("\n")
        if rest := self._buffer.strip():
            pieces.append(rest)
        self._buffer = ""
        return pieces

    def _cut(self) -> int | None:
        text, first = self._buffer, self._lead_ms is None
        limit = self.max_chars
        if not first:
            limit = min(limit, max(self._min + 15, (self._lead_ms - PIECE_MS) // PREPARE_MS_PER_CHAR))
        sentences = [m.end() for m in _SENTENCE_END.finditer(text) if m.end() <= self.max_chars and self._ends_sentence(m)]
        clauses = [m.end() for m in _CLAUSE_END.finditer(text) if self._min <= m.end() <= self.max_chars]
        joins = [m.start() for m in _JOINING_WORD.finditer(text) if self._min <= m.start() <= self.max_chars]
        if ready := [cut for cut in sentences if self._min <= cut <= limit]:
            return ready[0]
        if first:
            if early := [cut for cut in clauses if cut >= self.pace.first_min]:
                return early[0]
            if len(text) > self.pace.first_max and joins:
                # Longer pieces leave more time to prepare the next one.
                return max((cut for cut in joins if cut <= self.pace.first_chars), default=joins[0])
        if len(text) <= limit:
            return None
        # Too long for one piece: stop where a pause sounds most natural.
        for cuts in (clauses, joins, sentences):
            if within := [cut for cut in cuts if cut <= limit]:
                return within[-1]
        # A short silence is better than a break in the middle of a phrase.
        if later := clauses + joins + sentences:
            return min(later)
        if len(text) <= self.max_chars:
            return None
        space = text.rfind(" ", 0, self.max_chars + 1)
        return space if space > 0 else self.max_chars

    def _ends_sentence(self, match: re.Match) -> bool:
        if not match.group().startswith(".") or match.group().startswith(".."):
            return True
        before = self._buffer[:match.start()].strip()
        word = before.rsplit(None, 1)[-1].lstrip("(\"'“‘").lower() if before else ""
        if word in _ABBREVIATIONS or (len(word) == 1 and word.isalpha() and word != "i"):
            return False
        # "1." opening a list item is not a sentence of its own.
        return not before.isdigit()
