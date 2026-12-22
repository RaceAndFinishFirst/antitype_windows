"""Split a streaming reply into short pieces that can be spoken straight away."""
from __future__ import annotations

import re

# A full stop after one of these does not end a sentence.
_ABBREVIATIONS = frozenset("mr mrs ms dr prof sr jr st vs etc e.g i.e eg ie approx no inc ltd dept fig u.s u.k a.m p.m".split())
_SENTENCE_END = re.compile(r"[.!?]+[\"')\]”’]*(?=\s)|\n+")
_CLAUSE_END = re.compile(r"[,;:](?=\s)|\s[–—-](?=\s)")
# The first piece may stop at a comma, so that speech starts sooner.
FIRST_CLAUSE_MIN_CHARS = 24
# A long opening without one stops before a joining word, where a pause sounds
# natural. The voice takes about 2.5 s for a 120-character sentence.
FIRST_PIECE_CHARS = 60
FIRST_PIECE_MAX_CHARS = 80
_JOINING_WORD = re.compile(r"\s(?=(?:because|and|but|or|so|that|which|when|while|where|if|with|for|from|by|in|as|to)\s)", re.IGNORECASE)


_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u20E3]+")


def speakable(text: str) -> str:
    """Remove emojis and Markdown marks that a voice would read aloud or stumble over."""
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = _EMOJI.sub(" ", text)
    text = re.sub(r"(?m)^\s*(?:[#>]+|[-*•]|\d+[.)])\s+", "", text)
    text = " ".join(re.sub(r"[*`#_~|]+", " ", text).split())
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    return text if re.search(r"\w", text) else ""


class SpeechSegmenter:
    """Feed text as it arrives; get back complete pieces no longer than the limit."""

    def __init__(self, max_chars: int):
        self.max_chars = max_chars
        self._buffer = ""
        self._first = True

    def feed(self, delta: str) -> list[str]:
        self._buffer += delta
        pieces = []
        while (cut := self._cut()) is not None:
            piece, self._buffer = self._buffer[:cut].strip(), self._buffer[cut:].lstrip()
            if piece:
                pieces.append(piece)
                self._first = False
        return pieces

    def flush(self) -> list[str]:
        pieces = self.feed("\n")
        self._buffer = ""
        return pieces

    def _cut(self) -> int | None:
        for match in _SENTENCE_END.finditer(self._buffer):
            if match.end() > self.max_chars:
                break
            if self._ends_sentence(match):
                return match.end()
        if self._first:
            for match in _CLAUSE_END.finditer(self._buffer):
                if FIRST_CLAUSE_MIN_CHARS <= match.end() <= self.max_chars:
                    return match.end()
            if len(self._buffer) > FIRST_PIECE_MAX_CHARS:
                joins = [m.start() for m in _JOINING_WORD.finditer(self._buffer)
                         if FIRST_CLAUSE_MIN_CHARS <= m.start() <= min(FIRST_PIECE_MAX_CHARS, self.max_chars)]
                if joins:
                    # Longer pieces leave more time to prepare the next one.
                    return max((cut for cut in joins if cut <= FIRST_PIECE_CHARS), default=joins[0])
        if len(self._buffer) <= self.max_chars:
            return None
        clauses = [m.end() for m in _CLAUSE_END.finditer(self._buffer) if m.end() <= self.max_chars]
        if clauses and clauses[-1] >= self.max_chars // 3:
            return clauses[-1]
        space = self._buffer.rfind(" ", 0, self.max_chars + 1)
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
