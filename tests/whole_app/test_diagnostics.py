"""Hosts and browsers display measured, numeric timings, never the actual conversation."""
from playwright.sync_api import expect
from harness import WholeAppTest


class Diagnostics(WholeAppTest):
    def test_local_diagnostics_measures_and_clears_without_sending_any_text(self):
        page = self.open_app()
        page.locator("#diagnostics-open").click()
        expect(page.locator("#diagnostics")).to_be_visible()
        expect(page.locator("#diagnostics-brain")).not_to_have_text("Unavailable")
        expect(page.locator("#diagnostics-status")).to_contain_text("received")
        expect(page.locator("#diagnostics-copy")).to_be_disabled()
        page.locator("#diagnostics-close").click()
        page.locator("#speak").uncheck()
        page.locator("#message").fill("What is the weather")
        page.locator("#send").click()
        expect(page.locator("#timing")).to_contain_text("Speech recognition")
        page.locator("#diagnostics-open").click()
        row = page.locator("#diagnostics-turns tr")
        expect(row).to_have_count(1)
        expect(row).to_contain_text("text")
        expect(row).not_to_contain_text("What is the weather")
        expect(page.locator("#diagnostics-median")).to_have_text("—")
        expect(page.locator("#diagnostics-copy")).to_be_enabled()
        page.locator("#diagnostics-clear").click()
        expect(row).to_have_count(0)
        expect(page.locator("#diagnostics-copy")).to_be_disabled()
        self.assertEqual(len(self.ollama.questions),1)
