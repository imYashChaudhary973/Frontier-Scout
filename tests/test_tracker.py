"""Offline scan and webhook recovery tests, with all state isolated in a temporary directory."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import collectors
import notifiers
import official
import tracker
from common import AlertEvent


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError("network disabled")))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        for key in ("STATE_FILE", "LEDGER_FILE", "EVENTS_LOG", "HEALTH_FILE", "DASHBOARD_FILE", "CARDS_DIR"):
            self.enterContext(patch.object(tracker, key, self.root / getattr(tracker, key).name))

    def scan(self):
        return tracker.run_scan({"litellm"}, quiet=True)

    def test_interruption_before_logging_retries_the_scan(self):
        with patch.object(collectors, "_litellm_models", return_value=["gpt-5"]) as listings:
            self.scan()
            listings.return_value = ["gpt-5", "gpt-7"]
            with patch.object(tracker, "dispatch_alerts", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                self.scan()
            self.scan()
        self.assertEqual([e["models"] for e in tracker.load_recent_events()], [["gpt-7"]])

    def test_interrupted_commit_recovers_log_baseline_and_both_queues(self):
        os.environ.update(DISCORD_WEBHOOK_URL="https://discord.test", SLACK_WEBHOOK_URL="https://slack.test")
        replace = Path.replace

        def interrupt_after_snapshot(path, target):
            result = replace(path, target)
            if target == tracker.STATE_FILE:
                raise KeyboardInterrupt
            return result

        with patch.object(collectors, "_litellm_models", return_value=["gpt-5"]) as listings:
            self.scan()
            listings.return_value = ["gpt-5", "gpt-7"]
            with patch.object(Path, "replace", interrupt_after_snapshot), self.assertRaises(KeyboardInterrupt):
                self.scan()
            with patch.object(notifiers, "_post_json") as post:
                self.assertEqual(self.scan(), [])
                self.scan()
        self.assertCountEqual([call.args[0] for call in post.call_args_list], ["https://discord.test", "https://slack.test"])
        self.assertEqual([e["models"] for e in tracker.load_recent_events()], [["gpt-7"]])
        self.assertFalse((self.root / ".pending").exists())

    def test_partial_scan_preserves_errors_until_checked(self):
        url = official.ANNOUNCEMENTS["google"][0]
        tracker.save_json(tracker.LEDGER_FILE, {"sources": {}, "announcement_errors": {url: "503"}})
        tracker.save_json(tracker.STATE_FILE, {"huggingface": {"feed_errors": {"Qwen": "503"}}})
        with patch.object(collectors, "_litellm_models", return_value=["gpt-5"]):
            self.scan()
        ledger = tracker.load_json(tracker.LEDGER_FILE)
        feeds = tracker.load_json(tracker.STATE_FILE)["huggingface"]
        self.assertEqual(ledger["announcement_errors"], {url: "503"})
        self.assertEqual(feeds["feed_errors"], {"Qwen": "503"})
        with patch.object(collectors, "_hf_models", return_value=["updated"]):
            feeds, _ = collectors.collect_huggingface(feeds, {"google"})
            self.assertEqual(feeds["feed_errors"], {"Qwen": "503"})
            feeds, _ = collectors.collect_huggingface(feeds, {"open_weights"})
            self.assertEqual(feeds["feed_errors"], {})
        with patch.object(official, "load_announcements", return_value=({"google": {}}, {})):
            official.run_official(ledger, {"google"}, sources=[])
        self.assertEqual(ledger["announcement_errors"], {})

    def test_crashed_catalog_keeps_baseline_and_reports_failure_until_recovery(self):
        with patch.object(collectors, "_litellm_models", return_value=["gpt-5"]) as listings:
            self.scan()
            with patch.dict(tracker.CATALOGS, {"litellm": Mock(side_effect=RuntimeError("offline"))}):
                self.scan()
            self.assertEqual(tracker.print_status(), 1)
            self.assertIn("offline", tracker.load_json(tracker.STATE_FILE)["litellm"]["collector_error"])
            listings.return_value = ["gpt-5", "gpt-7"]
            self.assertEqual([e.models for e in self.scan()], [["gpt-7"]])
            self.assertEqual(tracker.print_status(), 0)

    def dispatch(self, count):
        events = [AlertEvent("openai", "test", str(i), "", models=["gpt-7"]) for i in range(count)]
        notifiers.dispatch_alerts(events, tracker.EVENTS_LOG, quiet=True)

    def test_discord_retries_only_the_failed_batch(self):
        os.environ["DISCORD_WEBHOOK_URL"] = "https://discord.test"
        with patch.object(notifiers, "_post_json", side_effect=[None, OSError("offline"), None]) as post:
            self.dispatch(11)
            self.dispatch(0)
            self.dispatch(0)
        batches = [[e["title"] for e in call.args[1]["embeds"]] for call in post.call_args_list]
        self.assertEqual(batches, [list(map(str, range(10))), ["10"], ["10"]])

    def test_slack_retries_only_the_unsent_messages_after_interruption(self):
        os.environ["SLACK_WEBHOOK_URL"] = "https://slack.test"
        with patch.object(notifiers, "_post_json", side_effect=[None, KeyboardInterrupt]), self.assertRaises(KeyboardInterrupt):
            self.dispatch(3)
        with patch.object(notifiers, "_post_json") as post:
            self.dispatch(0)
        self.assertEqual([call.args[1]["text"].split()[0] for call in post.call_args_list], ["*1*", "*2*"])

    def test_long_outage_keeps_every_alert(self):
        os.environ["SLACK_WEBHOOK_URL"] = "https://slack.test"
        with patch.object(notifiers, "_post_json", side_effect=OSError("offline")):
            self.dispatch(51)
            self.dispatch(2)
        queue = self.root / "undelivered_slack.json"
        self.assertEqual([e["title"] for e in json.loads(queue.read_text())], list(map(str, range(51))) + ["0", "1"])
        with patch.object(notifiers, "_post_json") as post:
            self.dispatch(0)
        self.assertEqual(post.call_count, 53)
        self.assertFalse(queue.exists())
