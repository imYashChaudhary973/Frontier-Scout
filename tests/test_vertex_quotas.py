"""Vertex AI quota IDs, read from a third-party copy of Google's list."""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import collectors as c
import health
import notifiers
import tracker

VERTEX, GEMINI_API = "aiplatform.googleapis.com", "generativelanguage.googleapis.com"


def listing(*names, hours_old=0, services=(VERTEX,)):
    checked = (datetime.now(timezone.utc) - timedelta(hours=hours_old)).isoformat()
    return {"service_last_confirmed_at": {VERTEX: checked}, "models": {n: {"services": list(services)} for n in names}}


class VertexQuotas(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError("network disabled")))

    def collect(self, prev, data, official=None, status=200):
        with patch.object(c, "http_get_json", return_value=(status, data)):
            return c.collect_vertex_quotas(prev, official or {})

    def test_first_scan_saves_a_baseline_then_new_ids_alert_once(self):
        state, events = self.collect({}, listing("gemini-4-neon-qcd"))
        self.assertEqual(events, [])
        now = listing("gemini-4-neon-qcd", "gemini-4-neon-2-qcd")
        state, events = self.collect(state, now)
        self.assertEqual([(e.models, e.provider, e.source) for e in events], [(["gemini-4-neon-2-qcd"], "google", "vertex_quotas")])
        self.assertIn("third-party", events[0].subtitle)
        self.assertIn("Not seen in the lab's own sources", events[0].bullets[-1])
        self.assertTrue(notifiers.is_model_alert(events[0]))
        self.assertEqual(self.collect(state, now)[1], [])

    def test_second_quota_for_a_known_model_is_not_news(self):
        state, _ = self.collect({}, listing("gemini-4-neon", "claude-opus-4-7"))
        _, events = self.collect(state, listing("gemini-4-neon", "gemini-4-neon-qcd", "claude-opus-4-7", "anthropic-claude-opus-4-7"))
        self.assertEqual(events, [])

    def test_official_check_ignores_the_quota_suffix(self):
        state, _ = self.collect({}, listing("gemini-4-neon"))
        _, events = self.collect(state, listing("gemini-4-neon", "gemini-4-argon-qcd"), {"google": {"gemini-4-argon"}})
        self.assertIn("Also in the lab's own releases", events[0].bullets[-1])

    def test_random_unsafe_and_other_service_names_are_left_out(self):
        data = listing("gemini-4-neon", "kdxlq", "xyz-1000", "unreleased-iolr", "gemini-4` @everyone")
        data["models"]["gemini-live-1"] = {"services": [GEMINI_API]}
        self.assertEqual(self.collect({}, data)[0]["quota_ids"], ["gemini-4-neon"])

    def test_other_labs_on_vertex_keep_their_own_provider(self):
        state, _ = self.collect({}, listing("gemini-4-neon"))
        _, events = self.collect(state, listing("gemini-4-neon", "anthropic-claude-opus-7", "gpt-7-sol", "grok-5", "muse-spark-2"))
        self.assertEqual({m: e.provider for e in events for m in e.models},
                         {"anthropic-claude-opus-7": "anthropic", "gpt-7-sol": "openai", "grok-5": "xai", "muse-spark-2": "meta"})

    def test_id_that_disappears_and_returns_does_not_alert_again(self):
        state, _ = self.collect({}, listing("gemini-4-neon", "gemini-4-neon-2-qcd"))
        state, _ = self.collect(state, listing("gemini-4-neon"))
        _, events = self.collect(state, listing("gemini-4-neon", "gemini-4-neon-2-qcd"))
        self.assertEqual(events, [])

    def test_bad_copies_keep_the_baseline_and_warn_after_three_scans(self):
        good, _ = self.collect({}, listing("gemini-4-neon"))
        new = listing("gemini-4-neon", "gemini-5-qcd")
        for data, status, error in ((listing("gemini-5-qcd", hours_old=25), 200, "stale"), (None, 404, "HTTP 404"),
                                    ({"models": {}}, 200, "KeyError")):
            state, counts = good, {}
            for scan in range(3):
                state, events = self.collect(state, data, status=status)
                self.assertEqual((events, state["quota_ids"]), ([], ["gemini-4-neon"]))
                self.assertIn(error, state["feed_errors"]["quota_ids"])
                counts, notices = health.track_failures(counts, health.failing_checks({"vertex_quotas": state}, {}, {}))
                self.assertEqual(bool(notices), scan == 2)
            self.assertIn("Vertex AI quotas", notices[0].bullets[0])
            self.assertTrue(any("vertex_quotas" in line for line in tracker.problems({"vertex_quotas": state}, {})))
            state, events = self.collect(state, new)
            self.assertEqual([e.models for e in events], [["gemini-5-qcd"]])
            self.assertEqual(state["feed_errors"], {})

    def test_full_scans_include_the_source(self):
        self.assertIn("vertex_quotas", tracker.ALL_PROVIDERS)
        self.assertIn("vertex_quotas", tracker.CATALOGS)


if __name__ == "__main__":
    unittest.main()
