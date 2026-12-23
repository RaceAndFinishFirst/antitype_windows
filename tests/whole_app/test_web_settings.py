"""Browser preference controls, staged save and reset using the existing offline harness."""
import json
from playwright.sync_api import expect
from pathlib import Path
import tempfile
from urllib.request import urlopen
from harness import App, MODEL, WholeAppTest
from stand_ins import Ollama


class ModelSettings(WholeAppTest):
    def test_local_controls_save_and_restore_without_a_live_model_restart(self):
        page=self.open_app()
        page.locator("#settings-open").click()
        expect(page.locator("#settings-pending")).to_have_text("Current settings")
        expect(page.get_by_role("radio", name="Free local", exact=False)).to_be_checked()
        for profile in ("free-cloud","premium-cloud","hybrid"):
            expect(page.locator(f'input[value="{profile}"]')).to_be_disabled()
        expect(page.locator("#settings-active-voice")).to_have_text("Windows voice")
        expect(page.locator("#settings-connect-status")).to_have_text("Disabled on the host")
        select=page.locator("#setting-voice_provider")
        select.select_option("off")
        page.locator("#setting-end_silence_ms").fill("900")
        expect(page.locator('output[data-value="end_silence_ms"]')).to_have_text("900 ms")
        page.locator("#settings-save").click()
        expect(page.locator("#settings-status")).to_contain_text("Saved locally")
        expect(page.locator("#settings-pending")).to_have_text("Restart needed")
        settings=self.app.network_log.parent/"data"/"web-settings.json"
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")),{"voice_provider":"off","end_silence_ms":900})
        expect(page.locator("#voice-info")).to_have_text("Windows local voice")
        page.locator("#settings-close").click()
        page.locator("#settings-open").click()
        expect(page.locator("#setting-voice_provider")).to_have_value("off")
        page.locator("#settings-reset").click()
        page.locator("#settings-reset").click()
        expect(page.locator("#settings-status")).to_contain_text("Browser preferences cleared")
        expect(page.locator("#setting-voice_provider")).to_have_value("system")
        self.assertFalse(settings.exists())
        self.assertEqual(self.ollama.questions,[])
        page.locator("#settings-preset").select_option("speed")
        page.locator("#settings-preset-apply").click()
        expect(page.locator("#setting-context_tokens")).to_have_value("1536")
        expect(page.locator("#setting-max_chunk_chars")).to_have_value("84")
        expect(page.locator("#setting-voice_provider")).to_have_value("system")
        expect(page.locator("#settings-pending")).to_have_text("Unsaved changes")
        page.locator("#settings-close").click()
        self.assertFalse(settings.exists())

    def test_preferences_are_applied_when_real_local_process_starts(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/"data").mkdir()
            (root/"data"/"web-settings.json").write_text(json.dumps({
                "voice_provider":"off","end_silence_ms":950,"max_recording_seconds":12
            }),encoding="utf-8")
            ollama=Ollama(MODEL)
            try:
                app=App(root,ollama.server_port,voice="system")
                try:
                    with urlopen(app.origin+"/api/status", timeout=5) as response:
                        status=json.load(response)
                    self.assertEqual((status["voice"],status["end_silence_ms"],status["max_recording_seconds"]),("off",950,12))
                    self.assertEqual(ollama.questions,[])
                finally:
                    app.stop()
                self.assertFalse(app.network_log.exists() and app.network_log.read_text(encoding="utf-8").strip())
            finally:
                ollama.stop()
