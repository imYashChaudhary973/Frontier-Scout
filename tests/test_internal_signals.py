"""Offline checks for dashboard-only binary evidence."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import dashboard
import official as o
from internal_signals import BUILD_LIMIT, record_build, signal_groups


def source(label, version="2"):
    return {"health": {"label": label, "version": version, "provider": "google"}}


class InternalSignals(unittest.TestCase):
    def test_split_known_ids_and_recover_clipped_tail_from_context(self):
        raw = "gemini-4-carbon-mediumgemini-4-hydrogen-highgemini-3-fla"
        models = dict.fromkeys(["gemini-4-carbon", "gemini-4-hydrogen", "gemini-3-flash-preview"])
        a, b = source("App"), source("CLI")
        for state in (a, b):
            record_build(state, "1", {raw: "URL" + raw + "sh-previewclaude-opus"})
        record_build(a, "2", {raw: raw + "sh-preview"})
        record_build(b, "2", {})
        ledger = {"models": {"google": models}, "sources": {"app": a, "cli": b}}
        groups = signal_groups(ledger)
        self.assertEqual({g["part"] for g in groups},
                         {"gemini-4-carbon-medium", "gemini-4-hydrogen-high", "gemini-3-flash-preview"})
        self.assertEqual(list(groups[0]["sources"]["app"]), ["1", "2"])
        self.assertEqual(list(groups[0]["sources"]["cli"]), ["1"])
        html = dashboard._internal_signals(ledger)
        self.assertIn("3 across multiple apps", html)
        self.assertIn("Latest in 1 of 2", html)
        self.assertIn(raw, html)

    def test_rescan_replaces_build_and_old_versions_expire(self):
        state = source("App")
        record_build(state, "0", {"gemini-4-xerror": "old"})
        record_build(state, "0", {"gemini-4-yerror": "replacement"})
        ledger = {"sources": {"app": state}}
        self.assertEqual([g["part"] for g in signal_groups(ledger)], ["gemini-4-yerror"])
        for i in range(1, BUILD_LIMIT + 1):
            record_build(state, str(i), {})
        self.assertEqual(len(state["signal_builds"]), BUILD_LIMIT)
        self.assertEqual(signal_groups(ledger), [])

    def test_legacy_snippets_are_escaped_and_unknown_suffix_preserved(self):
        state = source("App")
        state["unclear"] = {"gemini-2.5-pro-windsurf-debugerror": "<script>bad()</script>"}
        ledger = {"sources": {"app": state}, "models": {"google": {"gemini-2.5-pro": {}}}}
        html = dashboard._internal_signals(ledger)
        self.assertIn("windsurf-debugerror", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)

    def test_successive_builds_only_update_signal_history(self):
        versions = [o.Version("1")]
        def scan(v):
            return o.ScanResult({"gemini-4-carbon": {"file": "bin", "snippet": "known"}},
                                unclear={"gemini-4-newerror": "unknown"})
        src = o.Source("app", "google", "App", lambda: versions, scan)
        ledger = {}
        with patch.object(o, "load_announcements", side_effect=AssertionError("no new model")):
            self.assertEqual(o.run_official(ledger, {"google"}, [src]), [])
            versions.append(o.Version("2"))
            self.assertEqual(o.run_official(ledger, {"google"}, [src]), [])
            self.assertEqual(o.run_official(ledger, {"google"}, [src]), [])
        self.assertEqual(list(ledger["models"]["google"]), ["gemini-4-carbon"])
        self.assertEqual(list(signal_groups(ledger)[0]["sources"]["app"]), ["1", "2"])
