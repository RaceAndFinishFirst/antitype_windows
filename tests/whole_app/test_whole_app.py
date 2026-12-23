"""The whole local app, used the way a person uses it, in a real browser.

The app runs as its own process. Only the large models are replaced: Ollama,
Whisper and the Windows voice (see stand_ins.py). Run from the repository root:

    python -m pip install -r tests/whole_app/requirements.txt
    python -m unittest discover -s tests/whole_app -v

This uses the installed Google Chrome, or the browser in ANTITYPE_CHROMIUM.
"""
from __future__ import annotations

from playwright.sync_api import expect

from harness import MODEL, WholeAppTest, wait_until
from stand_ins import Ollama, microphone, reply_of, say, sentence_pitch, silence

WEATHER, STORY = "What is the weather", "Tell me a story"


class WholeApp(WholeAppTest):
    def sentences_heard(self) -> list[int]:
        """The numbers of the reply sentences that came out of the speakers, in order."""
        found = []
        for sound in self.sounds():
            number = round((sound["hz"] - sentence_pitch(0)) / (sentence_pitch(1) - sentence_pitch(0)))
            if abs(sound["hz"] - sentence_pitch(number)) < 15 and (not found or found[-1] != number):
                found.append(number)
        return found

    def test_typed_question_is_answered_aloud(self):
        self.open_app()
        self.ollama.reply = reply_of(3)
        self.ask("Hello there")
        self.expect_state("Speaking")
        self.expect_messages("assistant", ["".join(reply_of(3))])
        self.expect_state("Ready")
        self.assertEqual(self.sentences_heard(), [1, 2, 3])
        expect(self.page.locator("#timing")).to_contain_text("Voice started after")

        self.ollama.reply = reply_of(1)
        self.ask("And again")
        self.expect_messages("assistant", ["".join(reply_of(3)), reply_of(1)[0]])
        self.assertEqual([(m["role"], m["content"]) for m in self.ollama.prompts[1][1:]], [
            ("user", "Hello there"), ("assistant", "".join(reply_of(3)).strip()), ("user", "And again")])

    def test_words_reveal_during_playback(self):
        self.open_app()
        self.ollama.reply = reply_of(3)
        complete = "".join(self.ollama.reply)
        self.ask("Tell me something")
        self.expect_state("Speaking")
        bubble = self.page.locator(".message.assistant")
        expect(bubble).to_be_visible()
        first = bubble.text_content()
        self.assertTrue(first.strip() and complete.startswith(first))
        self.assertLess(len(first), len(complete))
        wait_until(lambda: len(bubble.text_content()) > len(first), "more words")
        self.expect_state("Ready")
        self.assertEqual(bubble.text_content(), complete)
        self.assertEqual(self.sentences_heard(), [1, 2, 3])

    def test_cloned_voice_speaks_while_the_reply_is_still_being_written(self):
        self.voice = "qwen"
        self.open_app()
        self.ollama.reply, self.ollama.pause = reply_of(6), 0.5
        self.ask("Hello there")
        wait_until(lambda: self.sentences_heard()[:1] == [1], "the first sentence")
        self.assertEqual(self.ollama.finished, 0)
        self.expect_state("Ready")
        self.assertEqual(self.sentences_heard(), [1, 2, 3, 4, 5, 6])

    def test_reply_stays_silent_when_speaking_is_off(self):
        self.open_app()
        self.page.locator("#speak").uncheck()
        self.ask("Hello there")
        self.expect_messages("assistant", ["".join(reply_of(2))])
        self.expect_state("Ready")
        self.page.wait_for_timeout(1000)
        self.assertEqual(self.sounds(), [])

    def test_recorded_question_is_understood_and_answered(self):
        self.open_app(microphone(silence(0.5), say(WEATHER, 5), silence(60)))
        self.page.locator("#mic").click()
        # The live caption shows the words while the person is still talking.
        expect(self.page.locator("#live-caption-text")).to_have_text(WEATHER, timeout=15000)
        self.page.locator("#mic").click()
        self.expect_messages("user", [WEATHER])
        self.expect_messages("assistant", ["".join(reply_of(2))])
        self.expect_state("Ready")
        self.assertEqual(self.ollama.questions, [WEATHER])
        self.assertEqual(self.sentences_heard(), [1, 2])

    def test_interrupt_button_silences_the_reply_and_stops_the_model(self):
        self.open_app()
        self.ollama.reply, self.ollama.pause = reply_of(25), 0.5  # still writing when interrupted
        self.ask("Hello there")
        wait_until(lambda: 2 in self.sentences_heard(), "the second sentence")
        self.page.locator("#stop").click()
        clicked = self.now()
        expect(self.page.locator(".message.assistant.interrupted")).to_be_visible()
        self.expect_state("Ready")
        self.assertTrue(self.ollama.cut_off.wait(5), "The model kept writing after the interruption")
        self.assertEqual(self.ollama.finished, 0)
        stopped_text = self.page.locator(".message.assistant").text_content()
        self.assertLess(len(stopped_text), len("".join(self.ollama.reply)))
        self.page.wait_for_timeout(1500)
        self.assertEqual(self.page.locator(".message.assistant").text_content(), stopped_text)
        self.assertEqual([s for s in self.sounds() if s["at"] > clicked + 300], [])

        # Only the part that was heard is remembered.
        self.ollama.reply = reply_of(1)
        self.ask("Go on")
        wait_until(lambda: len(self.ollama.prompts) == 2, "the next question")
        remembered = self.ollama.prompts[1][2]
        self.assertEqual((remembered["role"], remembered["content"]), ("assistant", "".join(reply_of(2)).strip()))

    def test_hands_free_conversation_with_talking_over_the_reply(self):
        # The first reply lasts over 30 seconds, so the second question is spoken during it.
        self.open_app(microphone(silence(2), say(WEATHER), silence(12), say(STORY), silence(60)))
        self.ollama.reply = reply_of(25)
        self.page.locator("#hands-free").check()
        self.expect_messages("user", [WEATHER])
        self.expect_state("Speaking")
        self.ollama.reply = reply_of(2)
        self.expect_messages("user", [WEATHER, STORY], 30)
        expect(self.page.locator(".message.assistant.interrupted")).to_have_count(1)
        wait_until(lambda: self.sentences_heard()[-2:] == [1, 2], "the second reply")
        self.expect_state("Listening")
        self.assertEqual(self.ollama.questions, [WEATHER, STORY])

        self.page.locator("#hands-free").uncheck()
        self.expect_state("Ready")

    def test_hands_free_joins_a_question_with_a_pause_in_it(self):
        # The pause is long enough for the first half to reach the model, even on
        # a slow machine, and the model is still thinking when the person goes on.
        self.open_app(microphone(silence(2), say(WEATHER), silence(4), say(STORY), silence(60)))
        self.ollama.delay = 10
        self.page.locator("#hands-free").check()
        self.expect_messages("user", [f"{WEATHER} {STORY}"], 30)
        self.expect_messages("assistant", ["".join(reply_of(2))])
        self.assertEqual(self.ollama.questions, [WEATHER, f"{WEATHER} {STORY}"])
        self.assertEqual([m["role"] for m in self.ollama.prompts[1]], ["system", "user"])

    def test_clear_forgets_the_conversation(self):
        self.open_app()
        self.ask("Hello there")
        self.expect_messages("assistant", ["".join(reply_of(2))])
        self.page.locator("#clear").click()
        expect(self.page.locator("#messages")).to_have_text("Talk or type to start.")
        self.ask("Do you remember me?")
        self.expect_messages("assistant", ["".join(reply_of(2))])
        self.assertEqual([m["role"] for m in self.ollama.prompts[1]], ["system", "user"])

    def test_stopped_ollama_is_explained_and_the_question_is_kept(self):
        page = self.open_app()
        port = self.ollama.server_port
        self.ollama.stop()
        self.ask("Hello there")
        expect(page.locator("#warning")).to_contain_text("Local Ollama is not reachable", timeout=20000)
        expect(page.locator("#message")).to_have_value("Hello there")
        self.ollama = Ollama(MODEL, port)
        self.addCleanup(self.ollama.stop)
        page.locator("#send").click()
        self.expect_messages("assistant", ["".join(reply_of(2))])
