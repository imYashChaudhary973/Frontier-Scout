"""Offline tests for the official-source engine. Run: python3 -m unittest discover tests"""

import io
import sys
import tarfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import official as o  # noqa: E402
import collectors as c  # noqa: E402
from collectors import Feeds  # noqa: E402


def ids(text: str, provider: str, mode: str) -> set[str]:
    return set(o.extract_ids(text.encode(), provider, mode))


def archive(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, text in files.items():
            info = tarfile.TarInfo("package/" + name)
            info.size = len(text)
            tf.addfile(info, io.BytesIO(text.encode()))
    return buf.getvalue()


def source(versions: list[str], contents: dict[str, object], **kw) -> o.Source:
    """A fake source whose version N is published on day N."""
    def scan(v):
        out = contents[v.name]
        if isinstance(out, Exception):
            raise out
        return o.ScanResult({m: {"file": "f", "snippet": m} for m in out}, "SHA-256", "https://example.test")
    return o.Source("fake", "anthropic", "Fake", lambda: [o.Version(v, f"2026-12-{i + 1:02}T00:00:00Z") for i, v in enumerate(versions)], scan, **kw)


class Extraction(unittest.TestCase):
    def test_finds_quoted_and_cloud_ids(self):
        self.assertEqual(ids('a="claude-opus-5-6",b="us.anthropic.claude-sonnet-5-6"', "anthropic", "code"), {"claude-opus-5-6", "claude-sonnet-5-6"})

    def test_snapshots_collapse_to_one_model(self):
        for raw in ("claude-opus-4-1-20250805", "claude-opus-4-1-20250805-v1", "claude-opus-4.1", "claude-opus-4-1@20250805"):
            self.assertEqual(o.canonical_id(raw), "claude-opus-4-1")
        self.assertEqual(o.canonical_id("gpt-5.5-2026-04-23"), "gpt-5.5")
        self.assertEqual(o.canonical_id("gemini-3.8-flash-high"), "gemini-3.8-flash")
        self.assertEqual(o.canonical_id("gpt-5.1-codex-max"), "gpt-5.1-codex-max")

    def test_products_and_icons_are_not_models(self):
        self.assertEqual(ids('"claude-code-20250219" "claude-desktop-3p"', "anthropic", "code"), set())
        self.assertEqual(ids('"gpt-4-filled" "gpt-45" "gpt-synthetic" "gpt-test"', "openai", "typed"), set())

    def test_new_family_name_is_found(self):
        self.assertEqual(ids('"claude-zephyr-6"', "anthropic", "code"), {"claude-zephyr-6"})

    def test_codenames_only_from_model_lists(self):
        self.assertEqual(ids('"gemini-helium"', "google", "typed"), {"gemini-helium"})
        self.assertEqual(ids('"gemini-helium"', "google", "code"), set())

    def test_docs_list_codenames_written_as_code(self):
        self.assertEqual(ids("Use `gemini-helium` or gemini-4-neon, see gemini-models", "google", "docs"), {"gemini-helium", "gemini-4-neon"})

    def test_archive_skips_tests_and_docs(self):
        blob = archive({
            "src/models.ts": '"gemini-4-neon"', "src/models.test.ts": '"gemini-9.9-flash"', "docs/a.md": '"gemini-3-preview"',
            "tests/x.ts": '"gemini-7-flash"', "src/test-utils/config.ts": '"gemini-9-super"', "CHANGELOG.md": '"gemini-8-pro"',
        })
        self.assertEqual(set(o.scan_archive(blob, "google")), {"gemini-4-neon"})

    def test_rust_inline_tests_are_skipped(self):
        blob = archive({"src/lib.rs": 'const A: &str = "gpt-6-astra";\n#[cfg(test)]\nmod tests {\n "gpt-6.9-sol"\n}'})
        self.assertEqual(set(o.scan_archive(blob, "openai")), {"gpt-6-astra"})

    def test_glued_strings_never_become_models(self):
        blob = b'x gemini-3.5-flash-lite" gemini-3.5-flash-liteinvalid gemini-4-neon-2invalid arg'
        found, _ = o.scan_compiled([("bin", blob)], "google")
        self.assertEqual(set(found) & {"gemini-3.5-flash-liteinvalid"}, set())

    def test_unclear_names_are_listed_but_effort_levels_are_not(self):
        known = {"gemini-4-neon", "gemini-3.1-pro"}
        out = o.unclear_ids(b"\0gemini-4-neoninvalid\0gemini-3.1-pro-lowsystem\0gemini-4-neon-2Error\0gemini-4-xenonerror\0", "google", known)
        self.assertEqual(set(out), {"gemini-4-neon-2", "gemini-4-xenonerror"})


class Announced(unittest.TestCase):
    PAGES = {
        "https://blog": o._plain("<title>Gemini Titanium: frontier cyber defense</title>"),
        "https://docs": o._plain("Models: `gemini-4-carbon`, `gemini-4-neon`. Introducing Claude Opus 5.6."),
    }

    def status(self, mid, complete=True):
        return o.check_announced(mid, self.PAGES, complete).status

    def test_titanium_is_recognised_as_public(self):
        self.assertEqual(self.status("gemini-4-titanium-cyber-permissive-qcd"), "family")

    def test_variants_of_public_models(self):
        self.assertEqual(self.status("gemini-4-carbon-ultra-b"), "family")
        self.assertEqual(self.status("gemini-4-neon-2"), "family")

    def test_exact_and_display_names(self):
        self.assertEqual(self.status("gemini-4-neon"), "documented")
        self.assertEqual(self.status("claude-opus-5-6"), "documented")

    def test_never_unannounced_when_a_page_failed(self):
        self.assertEqual(self.status("gemini-4-xenon"), "none")
        self.assertEqual(self.status("gemini-4-xenon", complete=False), "unknown")


class Engine(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(o, "load_announcements", lambda providers: ({p: {} for p in providers}, {}))
        patch.start()
        self.addCleanup(patch.stop)
        self.ledger = {}
        self.run_with(["1"], {"1": ["claude-opus-5-5"]})

    def run_with(self, versions, contents, **kw):
        return o.run_official(self.ledger, {"anthropic"}, [source(versions, contents, **kw)])

    @property
    def state(self):
        return self.ledger["sources"]["fake"]

    def test_every_version_between_runs_is_scanned(self):
        old = ["claude-opus-5-5"]
        events = self.run_with(["1", "2", "3", "4"], {"2": old + ["claude-opus-5-6"], "3": old, "4": old})
        self.assertEqual([e.models for e in events], [["claude-opus-5-6"]])
        self.assertEqual(self.ledger["models"]["anthropic"]["claude-opus-5-6"]["version"], "2")
        self.assertEqual(self.run_with(["1", "2", "3", "4"], {}), [])

    def test_failed_scan_is_retried(self):
        self.assertEqual(self.run_with(["1", "2"], {"2": RuntimeError("offline")}), [])
        self.assertFalse(self.state["health"]["ok"])
        self.assertEqual(self.state["scanned"], ["1"])
        self.assertEqual(len(self.run_with(["1", "2"], {"2": ["claude-opus-5-5", "claude-opus-5-6"]})), 1)

    def test_empty_or_unrecognisable_scan_is_a_failure(self):
        for content in ([], ["claude-zephyr-9"]):
            self.assertEqual(self.run_with(["1", "2"], {"2": content}), [])
            self.assertFalse(self.state["health"]["ok"])

    def test_removed_version_does_not_block_later_ones(self):
        events = self.run_with(["1", "2", "3"], {"2": o.VersionGone("gone"), "3": ["claude-opus-5-5", "claude-opus-5-6"]})
        self.assertEqual(len(events), 1)
        self.assertEqual(len(self.state["health"]["skipped"]), 1)

    def test_heavy_backlog_carries_over(self):
        names = [str(i) for i in range(1, 9)]
        self.run_with(names, dict.fromkeys(names, ["claude-opus-5-5"]), heavy=True)
        self.assertEqual(self.state["health"]["pending"], 3)
        self.run_with(names, dict.fromkeys(names, ["claude-opus-5-5"]), heavy=True)
        self.assertEqual(self.state["scanned"], names)

    def test_official_alert_once_when_docs_catch_up(self):
        self.run_with(["1", "2"], {"2": ["claude-opus-5-5", "claude-opus-5-6"]})
        pages = {"anthropic": {"https://docs": o._plain("Claude Opus 5.6")}}
        with mock.patch.object(o, "load_announcements", lambda providers: (pages, {})):
            self.assertEqual([e.source for e in self.run_with(["1", "2"], {})], ["official_confirmation"])
            self.assertEqual(self.run_with(["1", "2"], {}), [])

    def test_checksum_mismatch_is_rejected(self):
        with self.assertRaises(o.SourceError):
            o.check_digest(b"tampered", "sha256", "0" * 64, "https://example.test")


class FeedFailures(unittest.TestCase):
    def test_outage_keeps_the_baseline(self):
        def fail():
            raise RuntimeError("HTTP 503")
        feeds = Feeds({"pages": ["a"]})
        self.assertEqual(feeds.new_items("pages", fail), [])
        self.assertEqual(feeds.finish()["pages"], ["a"])
        self.assertIn("pages", feeds.errors)
        self.assertEqual(Feeds({"pages": ["a"]}).new_items("pages", lambda: ["a", "b"]), ["b"])


class Catalogs(unittest.TestCase):
    def test_resellers_and_spellings_are_one_model(self):
        for listing in ("us.anthropic.claude-opus-5-6-v1:0", "opencode/claude-opus-5.6", "~anthropic/claude-opus-5.6:batch", "claude-opus-5-6"):
            self.assertEqual(c.base_model(listing), "claude-opus-5-6")

    def litellm(self, prev, listings):
        with mock.patch.object(c, "_litellm_models", lambda: listings):
            return c.collect_litellm(prev, {"gpt-7-sol"})

    def test_litellm_alerts_on_models_not_resellers(self):
        state, events = self.litellm({}, ["claude-opus-5-6"])
        self.assertEqual(events, [])
        state, events = self.litellm(state, ["claude-opus-5-6", "coreweave/claude-opus-5-6"])
        self.assertEqual(events, [])
        _, events = self.litellm(state, ["claude-opus-5-6", "azure/gpt-7-sol", "gpt-7-sol", "grok-9"])
        self.assertEqual([(e.provider, e.models) for e in events], [("openai", ["gpt-7-sol"]), ("litellm", ["grok-9"])])
        self.assertIn("Also in the lab's own", events[0].bullets[-1])
        self.assertIn("Not seen", events[1].bullets[-1])

    def test_openrouter_variants_and_outage(self):
        row = {"name": "X", "created": 1, "context_length": 1, "prompt_price": "—", "completion_price": "—", "provider": "openai", "stealth": False}
        with mock.patch.object(c, "_openrouter_models", lambda: {"openai/gpt-7": row, "openai/gpt-7:free": row, "openai/gpt-8": row}):
            state, events = c.collect_openrouter({"model_ids": ["openai/gpt-7"]}, set())
        self.assertEqual([e.models for e in events], [["openai/gpt-8"]])
        with mock.patch.object(c, "_openrouter_models", mock.Mock(side_effect=RuntimeError("HTTP 503"))):
            after, events = c.collect_openrouter(state, set())
        self.assertEqual((after["model_ids"], events), (state["model_ids"], []))
        self.assertTrue(after["feed_errors"])


if __name__ == "__main__":
    unittest.main()
