"""Independent release feeds and evidence carried between scans."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import official as o
import tracker
from common import AlertEvent


class AnnouncementDiscovery(unittest.TestCase):
    def setUp(self):
        self.src = next(s for s in o.SOURCES if s.id == "openai_changelog")
        self.ledger = {}
        self.fetch = self.enterContext(patch.object(o, "fetch"))
        self.enterContext(patch.dict(o.ANNOUNCEMENTS, {"openai": [self.src.feed_url]}))

    def scan(self, text):
        self.fetch.reset_mock()
        self.fetch.return_value = text.encode()
        result = o.run_official(self.ledger, {"openai"}, [self.src])
        self.fetch.assert_called_once()
        return result

    def test_feed_alone_discovers_then_upgrades_on_wording_change(self):
        self.assertEqual(self.scan("Today we released GPT-8."), [])
        event, = self.scan("Introducing GPT-9 Mini")
        self.assertEqual((event.stage, event.models), ("official", ["gpt-9-mini"]))
        event, = self.scan("Today we released GPT-9 Mini.")
        self.assertEqual((event.stage, event.models), ("released", ["gpt-9-mini"]))
        self.assertEqual(event.url, self.src.feed_url)
        self.assertEqual(self.scan("Today we released GPT-9 Mini."), [])
        self.assertEqual(self.scan("Today we released GPT-8."), [])

    def test_baselined_mention_can_be_released_later(self):
        self.assertEqual(self.scan("GPT-9"), [])
        event, = self.scan("GPT-9 is now available to all ChatGPT users.")
        self.assertEqual(event.stage, "released")
        self.assertEqual(self.scan("GPT-9 has been released."), [])

    def test_markdown_display_name_is_preserved_without_link_slug(self):
        self.scan("GPT-8")
        event, = self.scan("[GPT-9](https://example.test/gpt-9-quickstart) is now available in the API.")
        self.assertEqual((event.stage, event.models), ("released", ["gpt-9"]))

    def test_rss_recovery_ignores_link_slugs(self):
        self.src = next(s for s in o.SOURCES if s.id == "openai_news")
        self.enterContext(patch.dict(o.ANNOUNCEMENTS, {"openai": [self.src.feed_url]}))
        def rss(title):
            return f"<rss><channel><item><title>{title}</title><link>https://example.com/gpt-99</link></item></channel></rss>"
        self.assertEqual(self.scan(rss("Business updates")), [])
        self.assertEqual(self.scan("<rss>"), [])
        self.assertFalse(self.ledger["sources"][self.src.id]["health"]["ok"])
        event, = self.scan(rss("<![CDATA[Today, we launched GPT-9.]]>"))
        self.assertEqual((event.stage, event.models), ("released", ["gpt-9"]))
        self.assertTrue(self.ledger["sources"][self.src.id]["health"]["ok"])

    def test_exact_display_names_and_exclusions(self):
        for lab, title, mid in [
            ("anthropic", "Claude Opus 6.1", "claude-opus-6-1"),
            ("xai", "Grok 9.1 Fast", "grok-9.1-fast"),
            ("moonshot", "### 🚀 Kimi K4.2 Flash launched", "kimi-k4.2-flash"),
        ]:
            self.assertEqual(list(o._feed_ids(lab, "docs", title)), [mid])
        for statement in ("Today we released GPT-9 Mini.", "We released GPT-9 in private preview.",
                          "We will release GPT-9.", "Rumor: GPT-9 launched.", "GPT-9 launched?",
                          "We released GPT-9 to a limited group.", "GPT-9 Preview is now available."):
            pages = o.AnnouncementPages()
            pages.add("docs", statement)
            self.assertIsNone(pages.release("gpt-9"), statement)

    def test_history_survives_restart_and_matches_only_the_same_model(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(tracker, "EVENTS_LOG", Path(tmp) / "events.jsonl"):
            early = AlertEvent("moonshot", "litellm", "Listing", "", stage="early",
                               models=["fireworks_ai/accounts/fireworks/routers/kimi-k4p2-flash-spot"])
            other = AlertEvent("moonshot", "openrouter", "Other", "", stage="early", models=["kimi-k4.2-pro"])
            official = AlertEvent("moonshot", "kimi_code", "Found", "", stage="official", models=["kimi-k4.2-flash"])
            release = AlertEvent("moonshot", "official_release", "Available", "", stage="released", models=official.models)
            with tracker.EVENTS_LOG.open("w") as log:
                for item in (early, other, official, release):
                    tracker.add_sighting_history([item])
                    print(json.dumps(item.to_dict()), file=log, flush=True)
            self.assertIn("LiteLLM", official.bullets[0])
            text = release.to_discord_embed()["description"]
            self.assertLess(text.index("LiteLLM"), text.index("kimi-code"))
            self.assertIn(early.detected_at, text)
            self.assertNotIn("OpenRouter", text)
