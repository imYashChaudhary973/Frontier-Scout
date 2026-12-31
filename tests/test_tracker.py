"""Offline scan and webhook recovery tests, with all state isolated in a temporary directory."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import collectors
import notifiers
import official
import storage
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

    def test_reseller_routes_and_known_ids_stay_out_of_discord(self):
        tracker.save_json(tracker.STATE_FILE, {
            "litellm": {"listings": ["gpt-5"]},
            "openrouter": {"model_ids": ["moonshotai/kimi-k3.2-flash"],
                           "absent_models": ["moonshotai/kimi-k3.1-pro"]},
            "vertex_quotas": {"quota_ids": ["anthropic-claude-opus-5-6-qcd"]},
        })
        baseline = {"baseline": True, "seen_in": {}}
        tracker.save_json(tracker.LEDGER_FILE, {"models": {
            "open_weights": {"qwen-image-3.5": baseline, "deepseek-v4.1-flash-1017": baseline},
            "openai": {"gpt-5-codex": baseline},
        }})
        fw = "fireworks_ai/accounts/fireworks/"
        old = [fw + "models/kimi-k3p2-flash", "opencode/claude-opus-5.6", "azure/gpt-5-codex",
               "fal_ai/alibaba/qwen-image-3.5/edit"]
        old += [fw + "routers/" + name for name in (
            "kimi-k3p2-flash-us", "kimi-k3p1-pro-flex", "kimi-k3p2-flash-flex",
            "kimi-k3p2-flash-spot", "deepseek-v4p1-flash-1017-us-spot")]
        new = [fw + "models/kimi-k3p2-pro", fw + "routers/kimi-k3p3-flash-flex",
               "xai/grok-9", "openai/gpt-9-codex", "qwen-audio-5-tts"]
        os.environ["DISCORD_WEBHOOK_URL"] = "https://discord.test"
        with patch.object(collectors, "_litellm_models", return_value=old + new), patch.object(notifiers, "_post_json") as post:
            events = self.scan()
            self.assertCountEqual([m for e in events for m in e.models], new)
            self.assertEqual(self.scan(), [])
        post.assert_called_once()
        embeds = post.call_args.args[1]["embeds"]
        self.assertTrue(all("Launch unconfirmed" in e["title"] for e in embeds))
        for mid in old:
            self.assertNotIn(mid, str(embeds))
        self.assertEqual(tracker.load_json(tracker.STATE_FILE)["litellm"]["listings"], old + new)

    def test_simultaneous_catalog_listings_alert_once_then_allow_official_sighting(self):
        tracker.save_json(tracker.STATE_FILE, {"litellm": {"listings": ["gpt-5"]},
                                              "openrouter": {"model_ids": ["openai/gpt-5"]},
                                              "vertex_quotas": {"quota_ids": ["gpt-5"]}})
        row = dict(stealth=False, name="Claude", created=1, context_length=1, prompt_price="", completion_price="")
        mid = "anthropic/claude-opus-9.1"
        with patch.object(collectors, "_openrouter_models", return_value={mid: row, mid + ":batch": row}), \
             patch.object(collectors, "_litellm_models", return_value=["opencode/claude-opus-9-1"]), \
             patch.object(collectors, "_vertex_quotas", return_value=["anthropic-claude-opus-9-1-qcd"]):
            events = tracker.run_scan(set(tracker.CATALOGS), quiet=True)
            self.assertEqual([(e.source, e.models) for e in events], [("openrouter", [mid])])
            self.assertEqual(tracker.run_scan(set(tracker.CATALOGS), quiet=True), [])
        ledger = tracker.load_json(tracker.LEDGER_FILE)
        self.assertNotIn("anthropic", ledger["models"])
        ledger["sources"]["sdk"] = {"scanned": ["1"]}
        result = official.ScanResult({"claude-opus-9-1": {"file": "models.py", "snippet": "claude-opus-9-1"}})
        src = official.Source("sdk", "anthropic", "SDK", lambda: [official.Version("2")], lambda v: result)
        with patch.object(official, "load_announcements", return_value=({"anthropic": {}}, {})):
            event, = official.run_official(ledger, {"anthropic"}, [src])
        self.assertEqual(event.models, ["claude-opus-9-1"])
        self.assertIn("No public match found", event.title)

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

    def test_manifest_and_registry_cache_is_shared_for_one_scan_only(self):
        latest = "2.1.358"
        registry = {"versions": [latest], "time": {latest: "2026-01-01"}, "dist-tags": {"latest": latest}}
        tracker.save_json(tracker.LEDGER_FILE, {"sources": {"claude_code": {"scanned": [latest]}}})
        with patch.object(tracker, "SOURCES", [official.claude_source()]), \
                patch.object(official, "_npm", return_value=registry) as npm, \
                patch.object(official, "claude_manifest", return_value=None) as manifest, \
                patch.object(collectors, "_text", return_value=latest), \
                patch.object(collectors, "_anthropic_pages", return_value=["old"]):
            for _ in range(2):
                tracker.run_scan({"anthropic"}, quiet=True)
                self.assertEqual(npm.call_count, 1)
                self.assertCountEqual([c.args[0] for c in manifest.call_args_list], official._staged_candidates(latest))
                manifest.reset_mock()
                npm.reset_mock()

    def test_card_and_tail_read_valid_records_on_both_sides_of_chunk_boundary(self):
        records = [{"title": str(i)} for i in range(250)]
        records[-2]["name"] = "🌕" * 10000
        tracker.EVENTS_LOG.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in records) + "\nbroken\n")
        self.assertEqual(tracker.load_recent_events(3), records[-3:])
        for index in (0, 200, -1, -250, -2, 250, -251):
            with patch.object(sys, "argv", ["tracker.py", "card", "--index", str(index)]), \
                    patch.object(tracker, "render_alert_card_html") as render:
                if -250 <= index < 250:
                    self.assertEqual(tracker.main(), 0)
                    self.assertEqual(render.call_args.args[0], records[index])
                else:
                    self.assertEqual(tracker.main(), 1)
                    render.assert_not_called()

    def test_recover_partial_and_completed_log_append_exactly_once(self):
        log = tracker.EVENTS_LOG
        log.write_bytes(b'{"title":"old"}\n')
        pending = self.root / ".pending"
        pending.mkdir()
        storage.stage_log(pending, log, [{"title": "new"}])
        journal = (pending / "events.jsonl.append").read_bytes()
        with log.open("ab") as fh:
            fh.write(b'{"tit')
        storage.recover_pending(self.root)
        pending.mkdir()
        (pending / "events.jsonl.append").write_bytes(journal)
        storage.recover_pending(self.root)
        self.assertEqual([r["title"] for r in tracker.load_recent_events()], ["old", "new"])

    def test_rejected_discord_embed_does_not_block_valid_neighbours(self):
        os.environ["DISCORD_WEBHOOK_URL"] = "https://discord.test"
        sent = []

        def post(url, payload):
            titles = [e["title"] for e in payload["embeds"]]
            if "2" in titles:
                raise urllib.error.HTTPError(url, 400, "invalid payload", {}, io.BytesIO())
            sent.extend(titles)

        with patch.object(notifiers, "_post_json", post):
            self.dispatch(11)
            self.dispatch(0)
        self.assertEqual(sent, [str(i) for i in range(11) if i != 2])
        rejected = json.loads((self.root / "rejected_discord.jsonl").read_text())
        self.assertEqual(rejected["event"]["title"], "2")
        self.assertNotIn("https://discord.test", str(rejected))

    def test_slack_rejection_then_transient_failure_then_new_alert(self):
        os.environ["SLACK_WEBHOOK_URL"] = "https://slack.test"
        bad = urllib.error.HTTPError("https://slack.test", 422, "invalid", {}, io.BytesIO())
        with patch.object(notifiers, "_post_json", side_effect=[None, bad, OSError("offline")]):
            self.dispatch(4)
        with patch.object(notifiers, "_post_json") as post:
            self.dispatch(1)
        self.assertEqual([call.args[1]["text"].split()[0] for call in post.call_args_list], ["*2*", "*3*", "*0*"])
        self.assertEqual(json.loads((self.root / "rejected_slack.jsonl").read_text())["event"]["title"], "1")
        self.assertFalse(list(self.root.glob("undelivered*")))

    def test_slack_acknowledgements_write_only_small_offsets(self):
        os.environ["SLACK_WEBHOOK_URL"] = "https://slack.test"
        with patch.object(notifiers, "_post_json"), patch.object(notifiers, "save_json", wraps=storage.save_json) as writes:
            self.dispatch(100)
        self.assertEqual(sum(isinstance(c.args[1], list) for c in writes.call_args_list), 1)
        self.assertEqual([c.args[1] for c in writes.call_args_list if c.args[0].suffix == ".offset"], list(range(1, 100)))

    def test_check_includes_huggingface_evidence(self):
        repo = "openai/gpt-oss-safeguard-20b"
        tracker.save_json(tracker.STATE_FILE, {"huggingface": {"openai": [repo]}})
        with patch.object(tracker, "load_announcements", return_value=({"openai": {}}, {})):
            for name in [repo, repo.split("/")[1]]:
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(tracker.print_check(name), 0)
                self.assertIn("https://huggingface.co/" + repo, output.getvalue())
                self.assertNotIn("no official SDK", output.getvalue())

    def test_full_dashboard_count_and_index_recovery(self):
        log = tracker.EVENTS_LOG
        log.write_bytes(b'broken\n[]\n{"title":"older"}')
        self.dispatch(72)
        self.assertEqual(storage.event_count(log), 73)
        self.assertEqual(len(tracker.load_recent_events()), 50)
        with patch.object(storage, "event_record", side_effect=AssertionError("recounted")):
            tracker.render_dashboard({}, {}, tracker.load_recent_events(), tracker.DASHBOARD_FILE)
        self.assertIn(">73<", tracker.DASHBOARD_FILE.read_text().split("Logged Alerts</div>")[1][:70])
        log.write_bytes(log.read_bytes() + b'{"title":"another"}\n')
        self.assertEqual(storage.event_count(log), 74)
        self.dispatch(1)
        self.assertEqual(storage.event_count(log), 75)

    def test_hosted_slack_backlog_is_batched_and_rejections_are_isolated(self):
        os.environ["SLACK_WEBHOOK_URL"] = "https://slack.test"
        events = [AlertEvent("openai", "test", str(i), "", models=["gpt-7"]) for i in range(30)]
        notifiers.dispatch_alerts(events, tracker.EVENTS_LOG, quiet=True, queue_only=True)
        claims, delivered = [], []

        def claim(queue, start, rows):
            claims.append((start, [row["title"] for row in rows]))

        def post(url, payload):
            titles = [part.split("*")[1] for part in payload["text"].split("\n\n")]
            self.assertEqual(claims[-1], (int(titles[0]), titles))
            if "14" in titles:
                raise urllib.error.HTTPError(url, 400, "invalid", {}, io.BytesIO())
            delivered.extend(titles)

        with patch.object(notifiers, "_post_json", post):
            notifiers.deliver_pending(tracker.EVENTS_LOG, claim)
        self.assertEqual(delivered, [str(i) for i in range(30) if i != 14])
        self.assertEqual(len(claims[0][1]), 10)
        self.assertEqual(json.loads((self.root / "rejected_slack.jsonl").read_text())["event"]["title"], "14")

    def test_hosted_slack_retries_only_the_failed_batch(self):
        os.environ["SLACK_WEBHOOK_URL"] = "https://slack.test"
        events = [AlertEvent("google", "test", str(i), "", models=["gemini-4"]) for i in range(30)]
        notifiers.dispatch_alerts(events, tracker.EVENTS_LOG, quiet=True, queue_only=True)
        claim = Mock()
        with patch.object(notifiers, "_post_json", side_effect=[None, OSError("offline"), None, None]):
            notifiers.deliver_pending(tracker.EVENTS_LOG, claim)
            notifiers.deliver_pending(tracker.EVENTS_LOG, claim)
        self.assertEqual([c.args[1] for c in claim.call_args_list], [0, 10, 10, 20])
