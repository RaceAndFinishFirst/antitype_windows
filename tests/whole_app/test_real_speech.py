"""One spoken conversation with the real Whisper and the real Windows voice.

Only the language model is a stand-in. Needs Windows, the packages in
requirements-local.txt, and the folder with the Whisper weights in
ANTITYPE_WHISPER; otherwise it is skipped.
"""
from __future__ import annotations

import array
import os
from pathlib import Path
import sys
import unittest

from playwright.sync_api import expect

from harness import ROOT, WholeAppTest, wait_until
from stand_ins import MICROPHONE_RATE, microphone, silence

WHISPER = os.environ.get("ANTITYPE_WHISPER")


def spoken(text: str) -> array.array:
    """The text as microphone sound, spoken by the Windows voice."""
    sys.path.insert(0, str(ROOT))
    from antitype_local.audio import SystemVoice, read_wav
    from antitype_local.config import LocalConfig
    pcm, rate = read_wav(SystemVoice(LocalConfig(ROOT)).synthesize(text), 30, force_16k=False)
    samples = array.array("h", pcm)
    return array.array("h", (samples[i * rate // MICROPHONE_RATE] for i in range(len(samples) * MICROPHONE_RATE // rate)))


@unittest.skipUnless(sys.platform == "win32" and WHISPER, "Needs Windows and ANTITYPE_WHISPER")
class RealSpeech(WholeAppTest):
    whisper = Path(WHISPER).resolve() if WHISPER else None

    def test_spoken_conversation(self):
        self.open_app(microphone(silence(2), spoken("What is the capital of France?"), silence(120)))
        self.ollama.reply = ["The capital of France is Paris. ", "It lies on the river Seine."]
        self.page.locator("#hands-free").check()
        # The first question also waits for Whisper to load.
        expect(self.page.locator(".message.user")).to_contain_text("capital of France", ignore_case=True, timeout=90000)
        self.expect_state("Speaking", 60)
        self.expect_messages("assistant", ["".join(self.ollama.reply)], 60)
        self.expect_state("Listening", 60)
        expect(self.page.locator("#warning")).to_be_hidden()
        wait_until(lambda: len(self.sounds()) * 0.025 > 2, "at least two seconds of speech", 5)
        self.assertIn("capital of france", self.ollama.questions[0].lower())
        print("\nHeard:", self.ollama.questions[0], "|", self.page.locator("#timing").text_content())
