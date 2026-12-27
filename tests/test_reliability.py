"""Offline checks for release gaps, catalog recovery and disposable scan runners."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ci_scan
import collectors as c
import health
import notifiers as n
import official as o
import tracker as t
from common import AlertEvent


def scan(*models, url="https://example.test"):
    return o.ScanResult({mid: {"file": "models", "snippet": mid} for mid in models}, url=url)


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError("network disabled")))
        self.enterContext(patch.object(o, "load_announcements", lambda labs: ({lab: {} for lab in labs}, {})))

    def test_sdk_declarations(self):
        names = ["babbage-002", "chatgpt-4o-latest", "computer-use-preview", "davinci-002",
                 "omni-moderation-latest", "text-embedding-3-large", "text-embedding-3-small",
                 "text-embedding-ada-002", "text-moderation-latest", "text-moderation-stable",
                 "tts-1", "tts-1-hd", "whisper-1"]
        decl = "export type Model = " + " | ".join(map(repr, names)) + ";"
        self.assertEqual(set(o.extract_ids(decl.encode(), "openai", "typed")), set(names))
        self.assertEqual(o.extract_ids(b'"tts-test" "whisper-docs" "davinci-example"', "openai", "typed"), {})

    def test_feed_cdata_survives_html_cleanup(self):
        rss = "<title><![CDATA[Introducing\n<b>GPT-7</b>]]></title><description><![CDATA[Use GPT-8]]></description>"
        for mid in ("gpt-7", "gpt-8"):
            self.assertEqual(o.check_announced(mid, {"feed": o._plain(rss)}, True).status, "documented")

    def test_grok_includes_prereleases_and_probes_numeric_versions(self):
        data = {"versions": {"0.1.220": {}, "0.1.220-alpha.4": {}},
                "time": {"0.1.220": "2026-01-02", "0.1.220-alpha.4": "2026-01-01"}}
        with patch.object(o, "_npm", return_value=data), patch.object(o, "_head", return_value=None) as head:
            self.assertEqual([v.name for v in o.grok_versions()], ["0.1.220-alpha.4", "0.1.220"])
            self.assertIn("0.1.221", head.call_args_list[0].args[0])

    def test_403_is_not_a_removed_build(self):
        with patch.object(o, "http_get_json", return_value=(403, None)):
            with self.assertRaises(o.AccessDenied):
                o._claude_scan(o.Version("2.1.359"))
        def denied(*args, **kwargs):
            raise urllib.error.HTTPError("https://example.test", 403, "Denied", {}, io.BytesIO())
        with patch("urllib.request.urlopen", side_effect=denied):
            with self.assertRaises(o.SourceError):
                o._grok_scan(o.Version("1.2.3"))
            self.assertIsNone(o._head("https://example.test", probe=True))

    def test_failed_version_retried_below_watermark_without_blocking_new_release(self):
        versions = [o.Version(str(i), f"2026-01-0{i}") for i in range(1, 4)]
        attempts = []
        def read(v):
            attempts.append(v.name)
            if v.name == "2" and attempts.count("2") == 1:
                raise PermissionError("HTTP 403")
            return scan("kimi-k3", "kimi-k4" if v.name == "2" else "kimi-k5")
        src = o.Source("sdk", "moonshot", "SDK", lambda: versions, read)
        ledger = {"sources": {"sdk": {"scanned": ["1"], "floor": "2026-01-01"}},
                  "models": {"moonshot": {"kimi-k3": {"seen_in": {"sdk": "1"}}}}}
        def run():
            return [ev.models for ev in o.run_official(ledger, {"moonshot"}, [src])]
        self.assertEqual(run(), [["kimi-k5"]])
        self.assertFalse(ledger["sources"]["sdk"]["health"]["ok"])
        self.assertEqual(run(), [["kimi-k4"]])
        self.assertEqual(run(), [])
        self.assertEqual(attempts, ["2", "3", "2"])
        self.assertTrue(ledger["sources"]["sdk"]["health"]["ok"])
        self.assertEqual(ledger["sources"]["sdk"]["health"]["version"], "3")

    def test_untrusted_builds_cannot_monopolize_heavy_slots(self):
        versions = [o.Version(str(i), f"2026-01-0{i}") for i in range(1, 8)]
        def read(v):
            if v.name == "7":
                return scan("kimi-k3", "kimi-k4")
            return scan("kimi-k9")
        src = o.Source("sdk", "moonshot", "SDK", lambda: versions, read, heavy=True)
        ledger = {"sources": {"sdk": {"scanned": ["1"], "floor": "2026-01-01"}},
                  "models": {"moonshot": {"kimi-k3": {"seen_in": {"sdk": "1"}}}}}
        events = [ev.models for _ in range(3) for ev in o.run_official(ledger, {"moonshot"}, [src])]
        self.assertEqual(events, [["kimi-k4"]])
        self.assertNotIn("kimi-k9", ledger["models"]["moonshot"])
        self.assertCountEqual(ledger["sources"]["sdk"]["health"]["retry"], list("23456"))

    def test_doc_confirmation_survives_failed_news_fetch(self):
        url = o.ANNOUNCEMENTS["openai"][0]
        entry = dict(status="none", baseline=False, seen_in={"sdk": "old"}, first_seen="yesterday", source="sdk", version="old")
        ledger = {"models": {"openai": {"gpt-7": entry}}, "sources": {"docs": {"scanned": ["old"]}}}
        src = o.Source("docs", "openai", "Docs", lambda: [o.Version("updated")],
                       lambda v: scan("gpt-7", url=url), page=True)
        with patch.object(o, "load_announcements", return_value=({"openai": {}}, {url: "503"})):
            events = o.run_official(ledger, {"openai"}, [src])
            self.assertEqual([e.source for e in events], ["official_confirmation"])
            self.assertEqual((entry["status"], entry["announced_url"]), ("documented", url))
            self.assertEqual(o.run_official(ledger, {"openai"}, [src]), [])


class FeedChecks(unittest.TestCase):
    def test_catalog_evidence_includes_lab_weights_and_stays_scoped(self):
        name = "openai/gpt-oss-safeguard-20b"
        evidence = c.catalog_evidence({}, {"huggingface": {"openai": [name.upper()]}})
        self.assertIn(c.base_model(name), evidence["openai"])
        self.assertNotIn(c.base_model(name), evidence["google"])
        event, = c._catalog_events("OpenRouter", "https://example.test", [name], evidence, str)
        self.assertIn("Also in the lab", event.bullets[-1])

    def test_catalog_recovery_preserves_history_through_an_outage(self):
        full = ["gpt-5", "gpt-6", "gpt-7"]
        with patch.object(c, "_litellm_models", side_effect=[full, full[:1], [], full + ["gpt-8"]]):
            state = {}
            for _ in range(3):
                state, events = c.collect_litellm(state, set())
                self.assertEqual(events, [])
            state, events = c.collect_litellm(state, set())
            self.assertEqual([e.models for e in events], [["gpt-8"]])
            self.assertNotIn("absent_models", state)
        row = {"created": 1, "stealth": False}
        with patch.object(c, "_openrouter_models", side_effect=[{"a": row}, {"a": row, "b:free": row}]):
            state, _ = c.collect_openrouter({"model_ids": ["a", "b"]}, set())
            self.assertEqual(c.collect_openrouter(state, set())[1], [])

    def test_crash_does_not_report_child_recovery(self):
        snapshot = {"google": {"feed_errors": {"gemini_rss": "503"}}}
        state = {}
        for _ in range(3):
            state, alerts = health.track_failures(state, health.failing_checks(snapshot, {}, {}))
        self.assertTrue(alerts)
        state, alerts = health.track_failures(state, health.failing_checks(snapshot, {}, {"google": "crash"}))
        self.assertEqual(alerts, [])
        self.assertEqual(state["google/gemini_rss"]["count"], 3)
        _, alerts = health.track_failures(state, {})
        self.assertIn("working again", alerts[0].title)

    def test_parent_recovery_waits_for_failed_feed(self):
        state = {}
        for _ in range(3):
            state, _ = health.track_failures(state, {"google": ("Google blogs", "crash")})
        state, alerts = health.track_failures(state, {"google/gemini_rss": ("Gemini", "offline")})
        self.assertEqual(alerts, [])
        _, alerts = health.track_failures(state, {})
        self.assertIn("working again", alerts[0].title)

    def test_slack_reports_evidence_for_all_models_in_large_listing(self):
        ids = [f"gpt-7-preview-{i}" for i in range(17)]
        events = c._catalog_events("LiteLLM", "https://example.test", ids, set(ids[::2]), str)
        with patch.object(n, "_post_json") as post:
            n.send_slack("https://example.test", events)
        messages = [call.args[1]["text"] for call in post.call_args_list]
        self.assertTrue(all("Official check" in m for m in messages))
        for mid in ids:
            self.assertTrue(any("Official check" in line and f"`{mid}`" in line for m in messages for line in m.splitlines()))


class HostedDelivery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"SLACK_WEBHOOK_URL": "https://slack.test", "GITHUB_RUN_ID": "123"}, clear=True))
        self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError("network disabled")))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(t, "ALL_PROVIDERS", {"litellm"}))
        self.enterContext(patch.object(c, "_litellm_models", return_value=["gpt-5", "gpt-7", "gemini-4-flash"]))
        self.remote = {"snapshot.json": b'{"litellm":{"listings":["gpt-5"]}}'}
        self.enterContext(patch.object(ci_scan, "publish", self.publish))

    def publish(self, message):
        self.remote = {f.name: f.read_bytes() for f in self.runner.iterdir() if f.is_file()}

    def run_fresh(self):
        self.runner = Path(tempfile.mkdtemp(dir=self.root))
        for name, data in self.remote.items():
            (self.runner / name).write_bytes(data)
        with contextlib.ExitStack() as ctx:
            for key in ("STATE_FILE", "LEDGER_FILE", "EVENTS_LOG", "HEALTH_FILE", "DASHBOARD_FILE", "CARDS_DIR"):
                ctx.enter_context(patch.object(t, key, self.runner / getattr(t, key).name))
            ci_scan.run()

    def test_interrupted_after_post_fresh_runner_only_sends_unattempted_alert(self):
        with patch.object(n, "_post_json", side_effect=[KeyboardInterrupt, None]) as post:
            with self.assertRaises(KeyboardInterrupt):
                self.run_fresh()
            self.assertIn("unconfirmed_slack.json", self.remote)
            self.run_fresh()
            self.run_fresh()
        self.assertEqual(post.call_count, 2)
        self.assertNotEqual(post.call_args_list[0].args[1], post.call_args_list[1].args[1])
        self.assertIn("review_unconfirmed_slack_123.json", self.remote)
        self.assertEqual(len(self.remote["events.jsonl"].splitlines()), 2)

    def test_failed_checkpoint_never_posts(self):
        with patch.object(ci_scan, "publish", side_effect=OSError("push rejected")), patch.object(n, "_post_json") as post:
            with self.assertRaises(n.CheckpointError):
                self.run_fresh()
        post.assert_not_called()

    def test_known_failure_stays_queued(self):
        with patch.object(n, "_post_json", side_effect=[OSError("offline"), None, None]) as post:
            self.run_fresh()
            self.assertNotIn("unconfirmed_slack.json", self.remote)
            self.run_fresh()
        self.assertEqual(post.call_count, 3)
        self.assertEqual(post.call_args_list[0].args[1], post.call_args_list[1].args[1])
        self.assertNotIn("undelivered_slack.json", self.remote)

    def test_interrupted_slack_backlog_preserves_exactly_one_uncertain_request(self):
        events = [AlertEvent("openai", "sdk", str(i), "", models=["gpt-5"]).to_dict() for i in range(22)]
        self.remote["undelivered_slack.json"] = json.dumps(events).encode()
        with patch.object(c, "_litellm_models", return_value=["gpt-5"]), \
                patch.object(n, "_post_json", side_effect=[None, KeyboardInterrupt, None, None]) as post:
            with self.assertRaises(KeyboardInterrupt):
                self.run_fresh()
            self.run_fresh()
            self.run_fresh()
        self.assertEqual(post.call_count, 4)
        self.assertEqual(json.loads(self.remote["review_unconfirmed_slack_123.json"]), events[10:20])
        self.assertIn("*20*", post.call_args_list[-2].args[1]["text"])
        self.assertIn("*21*", post.call_args_list[-1].args[1]["text"])
