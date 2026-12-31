"""Offline checks for evidence labels and release transitions."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import card_generator
import collectors
import dashboard
import notifiers
import official
from common import AlertEvent, EVIDENCE, PROVIDER_COLORS


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.url = "https://developers.openai.com/api/docs/changelog.md"
        self.enterContext(patch.dict(official.ANNOUNCEMENTS, {"openai": [self.url]}))
        self.fetch = self.enterContext(patch.object(official, "fetch", return_value=b"GPT-7"))
        self.ledger = {"sources": {"sdk": {"scanned": ["1"]}}}
        self.src = official.Source("sdk", "openai", "SDK", lambda: [official.Version("2")],
            lambda v: official.ScanResult({"gpt-7": {"file": "models.py", "snippet": "gpt-7"}}))

    def scan(self):
        return official.run_official(self.ledger, {"openai"}, [self.src])

    def test_docs_then_release_once(self):
        discovery, = self.scan()
        self.assertEqual(discovery.stage, "official")
        self.fetch.return_value = b"<p><strong>GPT-7</strong> is now available in the API.</p>"
        released, = self.scan()
        self.assertEqual((released.stage, released.url, released.models), ("released", self.url, ["gpt-7"]))
        self.assertIn("GPT-7 is now available in the API.", released.bullets[0])
        self.assertEqual(self.scan(), [])

    def test_release_at_first_sighting_only_sends_green(self):
        self.fetch.return_value = b"**GPT-7** is generally available."
        self.assertEqual([e.stage for e in self.scan()], ["released"])
        self.assertEqual(self.scan(), [])

    def test_existing_documented_releases_are_baselined_quietly(self):
        self.scan()
        entry = self.ledger["models"]["openai"]["gpt-7"]
        del entry["release_checked"]
        self.fetch.return_value = b"GPT-7 is now available."
        self.assertEqual(self.scan(), [])
        self.assertEqual(entry["release_url"], self.url)
        self.assertEqual(self.scan(), [])

    def test_ambiguous_evidence_never_turns_green(self):
        pages = official.AnnouncementPages()
        for text in ("GPT-7 is not available.", "GPT-7 is now available?", "GPT-7 is now available in private preview.",
                     "GPT-7 Mini is now available.", "GPT-7.1 is now available.", "GPT-7 will be available.",
                     "GPT-7</p><p>is now available.", "If GPT-7 is now available, select it."):
            pages.add(self.url, text)
        for path in ("pricing", "deprecations.md", "sitemap.xml"):
            pages.add("https://example.test/" + path, "GPT-7 is now available.")
        self.assertIsNone(pages.release("gpt-7"))
        pages.add("https://docs.mistral.ai/llms.txt", "DeepSeek-V5 is now available.")
        self.assertIsNone(pages.release("deepseek-v5"))
        pages.add("https://platform.claude.com/docs", "Claude Opus 5.6 is now available.")
        self.assertIsNotNone(pages.release("claude-opus-5-6"))

    def test_labels_survive_queue_and_rendering(self):
        early, = collectors._catalog_events("LiteLLM", "https://example.test", ["gpt-7"], {}, str)
        self.assertEqual(early.stage, "early")
        discovery, = self.scan()
        self.fetch.return_value = b"GPT-7 is now available."
        released, = self.scan()
        self.assertEqual(len({e.color for e in EVIDENCE.values()}), 3)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.html"
            for event in (early, discovery, released):
                event = AlertEvent(**event.to_dict())
                stage = EVIDENCE[event.stage]
                embed = event.to_discord_embed()
                self.assertTrue(embed["title"].startswith(stage.label))
                self.assertEqual(embed["color"], stage.color)
                with patch.object(notifiers, "_post_json") as post:
                    notifiers.send_slack("https://example.test", [event])
                    self.assertIn(stage.label, post.call_args.args[1]["text"])
                card_generator.render_alert_card_html(event.to_dict(), path)
                self.assertIn(stage.label, path.read_text())
                dashboard.render_dashboard({}, {}, [event.to_dict()], path)
                self.assertIn(f'data-copy="{stage.label}', path.read_text())
                self.assertIn(f"border-left-color:{stage.hex}", path.read_text())

    def test_legacy_and_health_events_keep_their_titles(self):
        for provider in ("tracker", "openai"):
            embed = AlertEvent(provider, "old", "Original", "").to_discord_embed()
            self.assertEqual((embed["title"], embed["color"]), ("Original", PROVIDER_COLORS[provider]))
