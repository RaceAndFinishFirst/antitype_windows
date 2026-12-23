"""Exercise capture and save in Chromium with synthetic devices; no actual biometric data."""
import json
from playwright.sync_api import expect
from harness import WholeAppTest
from stand_ins import microphone, say, silence


class CloneSetup(WholeAppTest):
    def test_voice_and_camera_enrollment_stay_out_of_conversation(self):
        page=self.open_app(microphone(say("What is the weather", 9),silence(60)))
        page.context.grant_permissions(["camera","microphone"])
        page.locator("#clone-setup-open").click()
        expect(page.locator("#clone-voice-saved")).to_have_text("Not set up")
        page.locator("#clone-length").select_option("25")
        expect(page.locator("#clone-duration")).to_have_text("0.0 s / 25 s")
        self.assertGreater(len(page.locator("#clone-transcript").input_value()),180)
        page.locator("#clone-record").click()
        expect(page.locator("#clone-voice-status")).to_contain_text("Recording.")
        page.wait_for_timeout(4200)
        page.locator("#clone-stop").click()
        expect(page.locator("#clone-playback")).to_be_visible()
        expect(page.locator("#clone-save-voice")).to_be_disabled()
        page.locator("#clone-transcript").fill("What is the weather")
        page.locator("#clone-voice-consent").check()
        page.locator("#clone-save-voice").click()
        expect(page.locator("#clone-voice-saved")).to_have_text("Saved on PC")
        page.locator("#clone-open-camera").click()
        expect(page.locator("#clone-take-photo")).to_be_enabled()
        page.locator("#clone-take-photo").click()
        expect(page.locator("#clone-photo-preview")).to_be_visible()
        expect(page.locator("#clone-camera")).not_to_be_visible()
        expect(page.locator("#clone-save-photo")).to_be_disabled()
        page.locator("#clone-photo-consent").check()
        page.locator("#clone-save-photo").click()
        expect(page.locator("#clone-photo-saved")).to_have_text("Saved on PC")
        root=self.app.network_log.parent/"local"/"Antitype"
        self.assertEqual(json.loads((root/"voice-reference.json").read_text(encoding="utf-8"))["transcript"],"What is the weather")
        self.assertTrue((root/"face.jpg").read_bytes().startswith(b"\xff\xd8"))
        self.assertEqual(self.ollama.questions,[])
        page.locator("#clone-close").click()
        expect(page.locator("#clone-setup")).not_to_be_visible()
        page.locator("#clone-setup-open").click()
        expect(page.locator("#clone-voice-saved")).to_have_text("Saved on PC")
        expect(page.locator("#clone-photo-saved")).to_have_text("Saved on PC")
        page.locator("#clone-open-camera").click()
        expect(page.locator("#clone-camera")).to_be_visible()
        page.locator("#clone-close").click()
        self.assertTrue(page.locator("#clone-camera").evaluate("(node) => node.srcObject === null"))
