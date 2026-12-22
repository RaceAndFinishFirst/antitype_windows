"""Split a streaming reply into short pieces that can be spoken straight away."""
from __future__ import annotations

import re

# A full stop after one of these does not end a sentence.
_ABBREVIATIONS = frozenset("mr mrs ms dr prof sr jr st vs etc e.g i.e eg ie approx no inc ltd dept fig u.s u.k a.m p.m".split())
_SENTENCE_END = re.compile(r"[.!?]+[\"')\]”’]*(?=\s)|\n+")
_CLAUSE_END = re.compile(r"[,;:](?=\s)|\s[–—-](?=\s)")
# Shorter pieces end before the next one is ready: every piece costs the voice
# some fixed time, however little it says. Short sentences are spoken together.
MIN_PIECE_CHARS = 40
# While little is queued, a piece is also at most this much longer than the text
# before it, so that it is ready before that text has been heard.
GROWTH = 2
# A long opening sentence stops at a comma, or before a joining word, where a
# pause sounds natural, so that speech starts sooner.
FIRST_PIECE_CHARS = 60
FIRST_PIECE_MAX_CHARS = 80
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

    def __init__(self, max_chars: int):
        self.max_chars = max_chars
        self._min = min(MIN_PIECE_CHARS, max_chars // 2)
        self._buffer = ""
        self._given = 0  # characters in the pieces so far

    def feed(self, delta: str) -> list[str]:
        self._buffer += delta
        pieces = []
        while (cut := self._cut()) is not None:
            piece, self._buffer = self._buffer[:cut].strip(), self._buffer[cut:].lstrip()
            if piece:
                pieces.append(piece)
                self._given += len(piece)
        return pieces

    def flush(self) -> list[str]:
        pieces = self.feed("\n")
        if rest := self._buffer.strip():
            pieces.append(rest)
        self._buffer = ""
        return pieces

    def _cut(self) -> int | None:
        text, first = self._buffer, not self._given
        limit = self.max_chars if first else min(self.max_chars, max(self._given * GROWTH, 2 * self._min))
        sentences = [m.end() for m in _SENTENCE_END.finditer(text) if m.end() <= limit and self._ends_sentence(m)]
        clauses = [m.end() for m in _CLAUSE_END.finditer(text) if self._min <= m.end() <= limit]
        joins = [m.start() for m in _JOINING_WORD.finditer(text) if self._min <= m.start() <= limit]
        if long_enough := [cut for cut in sentences if cut >= self._min]:
            return long_enough[0]
        if first:
            if clauses:
                return clauses[0]
            if len(text) > FIRST_PIECE_MAX_CHARS and (joins := [cut for cut in joins if cut <= FIRST_PIECE_MAX_CHARS]):
                # Longer pieces leave more time to prepare the next one.
                return max((cut for cut in joins if cut <= FIRST_PIECE_CHARS), default=joins[0])
        if len(text) <= limit:
            return None
        # Too long for one piece: stop where a pause sounds most natural.
        for cuts in (clauses, joins, sentences):
            if cuts:
                return cuts[-1]
        space = text.rfind(" ", 0, limit + 1)
        return space if space > 0 else limit

    def _ends_sentence(self, match: re.Match) -> bool:
        if not match.group().startswith(".") or match.group().startswith(".."):
            return True
        before = self._buffer[:match.start()].strip()
        word = before.rsplit(None, 1)[-1].lstrip("(\"'“‘").lower() if before else ""
        if word in _ABBREVIATIONS or (len(word) == 1 and word.isalpha() and word != "i"):
            return False
        # "1." opening a list item is not a sentence of its own.
        return not before.isdigit()
