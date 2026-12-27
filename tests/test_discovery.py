"""Regression coverage for partial feeds, archive reads and release detection."""

import io
import sys
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import collectors as c
import health
import notifiers
import official as o


class Discovery(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError("network disabled")))

    def test_missing_build_survives_newer_release_and_incomplete_registry(self):
        for error in (o.VersionGone("404"), o.AccessDenied("403")):
            attempts = []

            def scan(v):
                attempts.append(v.name)
                if v.name == "2" and attempts.count("2") == 1:
                    raise error
                return o.ScanResult({"gpt-5": {"file": "sdk", "snippet": "gpt-5"}})

            state = {"scanned": ["1"], "floor": "2026-12-01"}
            for listing in ("123", "13", "123", "123"):
                versions = [o.Version(i, "2026-12-0" + i) for i in listing]
                src = o.Source("sdk", "openai", "SDK", lambda: versions, scan)
                done, state["health"] = o._process_source(src, state, {"gpt-5"})
                o._merge({"sources": {"sdk": state}}, done)
            self.assertEqual(attempts, ["2", "3", "2"])
            self.assertEqual(state["health"]["version"], "3")
            self.assertTrue(state["health"]["ok"])

    def test_persistent_missing_latest_warns_and_recovers(self):
        src = o.Source("openai_npm", "openai", "SDK", lambda: [o.Version("2")],
                       lambda v: o.fetch("https://example.test/sdk"))
        state, counts = {"scanned": ["1"]}, {}
        with patch.object(o, "http_get", return_value=(404, b"")):
            for i in range(3):
                _, state["health"] = o._process_source(src, state, set())
                ledger = {"sources": {src.id: state}}
                counts, alerts = health.track_failures(counts, health.failing_checks({}, ledger, {}))
                self.assertEqual(bool(alerts), i == 2)
        src.scan = lambda v: o.ScanResult({"gpt-5": {}})
        _, state["health"] = o._process_source(src, state, set())
        _, alerts = health.track_failures(counts, health.failing_checks({}, ledger, {}))
        self.assertIn("working again", alerts[0].title)

    def test_grok_failed_probe_keeps_public_and_other_staged_builds(self):
        data = {"versions": ["1.0.0", "1.0.1"], "time": {}}

        def head(url, **kwargs):
            if "1.0.2-" in url:
                raise TimeoutError("probe")
            return {"content-length": "100"} if "1.0.3-" in url else None

        with patch.object(o, "_npm", return_value=data), patch.object(o, "_head", head):
            src = o.Source("grok_cli", "xai", "CLI", o.grok_versions, lambda v: o.ScanResult({"grok-4": {}}))
            done, status = o._process_source(src, {"scanned": ["1.0.0"]}, {"grok-4"})
        self.assertEqual([s.version.name for s in done], ["1.0.1", "1.0.3"])
        self.assertIn("1.0.2", status["error"])

    def test_claude_tag_beyond_probe_range_is_scanned_and_shared(self):
        tags = {"next": "1.0.9"}
        registry = {"versions": ["1.0.0"], "time": {}, "dist-tags": tags}
        releases = o.ClaudeReleases()
        with patch.object(o, "_npm", return_value=registry), patch.object(o, "claude_manifest",
                side_effect=lambda v: {"commit": "abc"} if v == "1.0.9" else None) as get:
            builds = o.claude_code_versions(releases)
            staged = c._staged_builds("1.0.0", tags, releases)
        self.assertEqual([v.name for v in builds if v.meta.get("staged")], ["1.0.9"])
        self.assertEqual(staged[0]["version"], "1.0.9")
        self.assertEqual(get.call_count, 8)

    def test_documents_cover_aliases_sizes_versions_and_deep_names(self):
        examples = {
            "google": ["gemini-embedding-001", "lyria-realtime-exp", "gemini-1.5-flash-8b",
                       "gemma-3n-e4b-it", "gemini-2.5-flash-exp-native-audio-thinking-dialog",
                       "gemini-1.5-flash-8b-exp-0924", "gemini-2.0-flash-lite-001"],
            "moonshot": ["kimi-latest", "kimi-thinking-preview", "moonshot-v1-128k", "moonshot-v1-8k-vision-preview"],
            "open_weights": ["deepseek-flash"],
        }
        for lab, names in examples.items():
            self.assertEqual(set(o.extract_ids(" ".join(names).encode(), lab, "docs")), set(names))

    def test_third_party_hosting_is_not_mistral_evidence(self):
        src = next(s for s in o.SOURCES if s.id == "mistral_docs")
        docs = (b"/models/mistral-small.md /models/zai-glm-5-4.md\n/models/deepseek-v4-flash-1017.md\n"
                b"/models/external-1.md): A third-party hosted model")
        with patch.object(o, "fetch", return_value=docs):
            self.assertEqual(set(src.scan(src.versions()[0]).ids), {"mistral-small"})

        pages = {"https://docs.mistral.ai/llms.txt": o._plain("deepseek-v4-flash-1017")}
        self.assertEqual(o.check_announced("deepseek-v4-flash-1017", pages, True).status, "none")

    def test_archive_filters_before_loading_members(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for path in ("pkg/tests/test.py", "other/models.py", "pkg/models.py"):
                z.writestr(path, b'"gpt-6"')
        reads = []
        original = zipfile.ZipFile.read

        def read(z, member):
            reads.append(member.filename)
            return original(z, member)

        with patch.object(zipfile.ZipFile, "read", read):
            self.assertEqual(set(o.scan_archive(buf.getvalue(), "openai", only="^pkg/")), {"gpt-6"})
        self.assertEqual(reads, ["pkg/models.py"])

    def test_hf_partial_recovery_preserves_old_and_detects_new(self):
        state = {"openai": ["openai/a", "openai/b"]}
        with patch.object(c, "_hf_models", side_effect=[["openai/a"], ["openai/c", "openai/b", "openai/a"]]):
            state, events = c.collect_huggingface(state, {"openai"})
            self.assertEqual(events, [])
            self.assertIn("b", c.catalog_evidence({}, {"huggingface": state})["openai"])
            _, events = c.collect_huggingface(state, {"openai"})
            self.assertEqual([e.models for e in events], [["openai/c"]])

    def test_independent_requests_overlap_and_results_remain_ordered(self):
        barrier = threading.Barrier(2, timeout=3)

        def fetch(key):
            barrier.wait()
            return [key + "/model"]

        with patch.object(c, "_hf_models", fetch):
            state, _ = c.collect_huggingface({}, {"google", "openai"})
        self.assertEqual(state["feed_errors"], {})
        found, errors = o.probe_builds(["1", "2"], lambda v: {"id": fetch(v)})
        self.assertFalse(errors)
        self.assertEqual(list(found), ["1", "2"])

    def test_existing_google_feed_wins_over_baseline_and_news_reaches_webhooks(self):
        for title in ("Introducing Lyria 4", "Bringing Nano Banana 3 to Google Flow"):
            post = {"title": title, "link": "new"}
            state = {"gemini_rss": [], "blog_links_seen": ["old"]}
            with patch.object(c, "_rss", return_value=[post]):
                state, events = c.collect_google(state)
                self.assertEqual(len(events), 1)
                self.assertTrue(notifiers.is_model_alert(events[0]))
                self.assertEqual(c.collect_google(state)[1], [])

    def test_litellm_operations_deduplicate_per_model_and_keep_sizes(self):
        first = ["fal_ai/google/gemini-omni-flash/v1.1/edit", "ollama/gpt-oss:20b-cloud"]
        new = ["fal_ai/google/gemini-omni-flash/v1.2/edit", "fal_ai/meta/muse-image-2/edit",
               "ollama/gpt-oss:120b-cloud"]
        aliases = ["fal_ai/google/gemini-omni-flash/v1.1/text-to-video", "openai/gpt-oss-20b"]
        with patch.object(c, "_litellm_models", return_value=first + new + aliases):
            _, events = c.collect_litellm({"listings": first}, {"gpt-oss-120b"})
        self.assertEqual({m: e.provider for e in events for m in e.models}, dict(zip(new, ["google", "meta", "openai"])))
        self.assertEqual(c.base_model("fal_ai/low/1024-x-1024/openai/gpt-image-2"), "gpt-image-2")
