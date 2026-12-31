"""Offline tests for the official-source engine. Run: python3 -m unittest discover tests"""

import io
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import health as h  # noqa: E402
import official as o  # noqa: E402
import collectors as c  # noqa: E402
import notifiers as n  # noqa: E402
import tracker  # noqa: E402
from collectors import Feeds  # noqa: E402
from common import AlertEvent, PROVIDER_COLORS, PROVIDER_LABELS  # noqa: E402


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

    def test_rust_production_code_between_and_after_test_modules(self):
        blob = archive({"src/lib.rs": '''
            #[cfg(test)]
            mod first {
                fn check() { let json = r#"{"field": "}"}"#; /* } /* } */ } */ }
                let fake = "gpt-9";
            }
            const A: &str = "gpt-5";
            #[cfg(test)] mod second { // }
                fn check() { let brace = '{'; let fake = "gpt-8"; }
            }
            const B: &str = "gpt-7";
        '''})
        self.assertEqual(set(o.scan_archive(blob, "openai")), {"gpt-5", "gpt-7"})

    def test_openai_compare_link_is_not_a_model(self):
        src = next(s for s in o.SOURCES if s.id == "openai_docs")
        page = b"[Compare models](/api/docs/models/compare.md) [GPT-5](/api/docs/models/gpt-5.md)"
        with mock.patch.object(o, "fetch", return_value=page):
            self.assertEqual(set(src.scan(src.versions()[0]).ids), {"gpt-5"})

    def test_glued_strings_never_become_models(self):
        blob = b'x gemini-3.5-flash-lite" gemini-3.5-flash-liteinvalid gemini-4-neon-2invalid arg'
        found, _ = o.scan_compiled([("bin", blob)], "google")
        self.assertEqual(set(found) & {"gemini-3.5-flash-liteinvalid"}, set())

    def test_unclear_names_are_listed_but_effort_levels_are_not(self):
        known = {"gemini-4-neon", "gemini-3.1-pro"}
        out = o.unclear_ids(b"\0gemini-4-neoninvalid\0gemini-3.1-pro-lowsystem\0gemini-4-neon-2Error\0gemini-4-xenonerror\0", "google", known)
        self.assertEqual(set(out), {"gemini-4-neon-2", "gemini-4-xenonerror"})


    def test_deepseek_major_version_is_kept(self):
        self.assertEqual(ids('"deepseek-v5" "deepseek-r3"', "open_weights", "code"), {"deepseek-v5", "deepseek-r3"})
        self.assertEqual(c.base_model("deepseek/deepseek-v5"), "deepseek-v5")

    def test_grok_and_kimi_spellings(self):
        self.assertEqual(ids('"grok-4-7" "grok-4.7-latest" "x-ai/grok-5" "grok-code-fast-1" "grok-4-0709"', "xai", "code"),
                         {"grok-4.7", "grok-5", "grok-code-fast-1", "grok-4"})
        self.assertEqual(ids('"kimi-k3-2-flash" "moonshotai/kimi-k4" "kimi-k3-1-pro-quickstart" "kimi-code-cli"', "moonshot", "code"),
                         {"kimi-k3.2-flash", "kimi-k4"})
        self.assertEqual(ids('"grok-0.1.150" "grok-pager-0.1.5" "grok-linux-x64"', "xai", "code"), set())

    def test_rust_binary_needs_real_delimiters(self):
        blob = b'\0grok-4-1-fast-no0\0\0grok-4.7dropping\0{"id": "grok-5"}\0'
        found, unclear = o.scan_rust(blob, "xai", "grok")
        self.assertEqual(set(found), {"grok-5"})
        self.assertIn("grok-4-1-fast-no0", unclear)

    def test_alerts_name_the_lab(self):
        self.assertEqual(o.lab_name("open_weights", ["deepseek/deepseek-v5"]), "DeepSeek")
        self.assertEqual(o.lab_name("open_weights", ["qwen5-max", "deepseek-v5"]), "Open-Weight")
        self.assertEqual(o.lab_name("moonshot", ["kimi-k4"]), "Kimi")

    def test_a_tool_only_counts_for_its_own_lab(self):
        self.assertEqual(set(o._keep({"qwen4-max": {}, "deepseek-v4-pro": {}}, "qwen")), {"qwen4-max"})

    def test_every_lab_is_wired_up(self):
        for lab in {s.provider for s in o.SOURCES}:
            for table in (o.VERSIONED, o.ANNOUNCEMENTS, o.LAB_NAMES, PROVIDER_LABELS, PROVIDER_COLORS):
                self.assertIn(lab, table)
            self.assertIn(lab, tracker.ALL_PROVIDERS)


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

    def test_short_codename_is_only_family_evidence(self):
        pages = {"blog": o._plain("Introducing Gemini Helium")}
        self.assertEqual(o.check_announced("gemini-helium-cyber-permissive", pages, True).status, "family")

    def test_longer_id_does_not_confirm_parent_and_exact_match_wins(self):
        pages = {"blog": o._plain("Use `gpt-7-mini`")}
        self.assertEqual(o.check_announced("gpt-7", pages, True).status, "family")
        pages["docs"] = o._plain("Choose GPT-7 or GPT-7 Mini.")
        result = o.check_announced("gpt-7", pages, True)
        self.assertEqual((result.status, result.url), ("documented", "docs"))

    def test_display_qualifiers_and_announcement_slugs(self):
        pages = {"blog": o._plain("Introducing GPT-7 Mini, Claude Opus 5.6 Fast and Gemini 4 Neon Preview")}
        for mid in ("gpt-7", "claude-opus-5-6", "gemini-4-neon"):
            self.assertEqual(o.check_announced(mid, pages, True).status, "family")
        for mid in ("gpt-7-mini", "claude-opus-5-6-fast", "gemini-4-neon-preview"):
            self.assertEqual(o.check_announced(mid, pages, True).status, "documented")
        pages = {"sitemap": o._plain("https://example.test/news/introducing-claude-opus-5-6")}
        self.assertEqual(o.check_announced("claude-opus-5-6", pages, True).status, "documented")
        for mid in ("codex-mini-latest", "nano-banana-pro-preview"):
            self.assertEqual(o.check_announced(mid, {"docs": o._plain(f"Use {mid}")}, True).status, "documented")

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

    def test_removed_versions_do_not_consume_heavy_download_slots(self):
        names = [str(i) for i in range(1, 11)]
        contents = dict.fromkeys(names, ["claude-opus-5-5"])
        contents.update(dict.fromkeys(names[1:5], o.VersionGone("gone")))
        self.run_with(names, contents, heavy=True)
        self.assertEqual(self.state["scanned"], ["1", "6", "7", "8", "9"])
        self.assertEqual(self.state["health"]["pending"], 1)
        self.run_with(names, contents, heavy=True)
        self.assertEqual(self.state["scanned"][-1], "10")

    def test_public_release_after_staging_is_scanned_once_even_if_name_is_reused(self):
        versions = [o.Version("1", "2026-12-01"), o.Version("2", "2026-12-02", {"staged": True})]
        contents = {"2": ["claude-opus-5-5"]}
        src = source([], contents, heavy=True)
        src.versions = lambda: versions
        src.scan = mock.Mock(wraps=src.scan)
        for _ in range(2):
            self.assertEqual(o.run_official(self.ledger, {"anthropic"}, [src]), [])
        self.assertEqual(src.scan.call_count, 1)
        versions[1] = o.Version("2", "2026-12-03")
        contents["2"].append("claude-opus-5-6")
        events = o.run_official(self.ledger, {"anthropic"}, [src])
        self.assertEqual([e.models for e in events], [["claude-opus-5-6"]])
        self.assertEqual(o.run_official(self.ledger, {"anthropic"}, [src]), [])
        self.assertEqual(src.scan.call_count, 2)

    def test_release_times_keep_precision_and_allow_distinct_names_at_same_instant(self):
        ts = "2026-12-01T00:00:00"
        a, b = o._iso(ts + ".100Z"), o._iso(ts + ".900Z")
        self.assertLess(a, b)
        versions = [o.Version("1", ts + "Z"), o.Version("2", a), o.Version("3", b), o.Version("4", b)]
        src = source([], dict.fromkeys("234", ["claude-opus-5-5"]))
        src.versions = lambda: versions
        for _ in range(2):
            o.run_official(self.ledger, {"anthropic"}, [src])
        self.assertEqual(self.state["scanned"], list("1234"))

    def test_baseline_corroborates_an_existing_source_without_suppressing_it(self):
        ids = ["claude-opus-5-5", "claude-opus-5-6"]
        existing = source(["1", "2"], {"2": ids})
        new = source(["a"], {"a": ids + ["claude-haiku-5"]})
        new.id = "new"
        events = o.run_official(self.ledger, {"anthropic"}, [new, existing])
        self.assertEqual([e.models for e in events], [["claude-opus-5-6"]])
        entry = self.ledger["models"]["anthropic"]["claude-opus-5-6"]
        self.assertEqual(entry["seen_in"], {"new": "a", "fake": "2"})
        self.assertFalse(entry["baseline"])

    def test_simultaneous_releases_larger_than_history_are_not_rescanned(self):
        names = [str(i) for i in range(2, 68)]
        versions = [o.Version(name, "2026-12-02") for name in names]
        src = source([], dict.fromkeys(names, ["claude-opus-5-5"]), heavy=True)
        src.versions = lambda: versions
        src.scan = mock.Mock(wraps=src.scan)
        for _ in range(19):
            o.run_official(self.ledger, {"anthropic"}, [src])
        self.assertEqual(src.scan.call_count, len(names))
        self.assertNotIn("pending", self.state["health"])

    def test_announcements_keep_the_correct_url_per_model(self):
        pages = {"anthropic": {"https://one": o._plain("Claude Opus 5.6"), "https://two": o._plain("Claude Haiku 5")}}
        with mock.patch.object(o, "load_announcements", return_value=(pages, {})):
            events = self.run_with(["1", "2"], {"2": ["claude-opus-5-5", "claude-opus-5-6", "claude-haiku-5"]})
        self.assertEqual({tuple(e.models): e.bullets[-1].split()[-1] for e in events},
                         {("claude-opus-5-6",): "https://one", ("claude-haiku-5",): "https://two"})

    def test_binary_glue_is_checked_against_previous_builds(self):
        versions = [o.Version("1")]
        def scan(v):
            blob = b'"gemini-4-carbon" "gemini-4-neon"' if v.name == "1" else b'"gemini-4-carbon" "gemini-4-neoninvalid"'
            found, unclear = o.scan_compiled([("bin", blob)], "google")
            return o.ScanResult(found, unclear=unclear)
        src = o.Source("bin", "google", "binary", lambda: versions, scan)
        o.run_official(self.ledger, {"google"}, [src])
        versions[0] = o.Version("2")
        self.assertEqual(o.run_official(self.ledger, {"google"}, [src]), [])
        self.assertIn("gemini-4-neoninvalid", self.ledger["sources"]["bin"]["unclear"])
        self.assertNotIn("gemini-4-neoninvalid", self.ledger["models"]["google"])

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
    def test_rss_news_past_the_first_five_items_reaches_webhooks_once(self):
        posts = [{"title": "Office" if i < 5 else "Gemini 5", "link": f"https://example.test/{i}"} for i in range(6)]
        state = {"deepmind_rss": [], "gemini_rss": [], "blog_links_seen": ["old"]}
        with mock.patch.object(c, "_rss", return_value=posts):
            state, events = c.collect_google(state)
            self.assertEqual([e.url for e in events if n.is_model_alert(e)], [posts[-1]["link"]])
            self.assertEqual(c.collect_google(state)[1], [])

    def test_outage_keeps_the_baseline(self):
        def fail():
            raise RuntimeError("HTTP 503")
        feeds = Feeds({"pages": ["a"]})
        self.assertEqual(feeds.new_items("pages", fail), [])
        self.assertEqual(feeds.finish()["pages"], ["a"])
        self.assertIn("pages", feeds.errors)
        self.assertEqual(Feeds({"pages": ["a"]}).new_items("pages", lambda: ["a", "b"]), ["b"])


class MetaRepos(unittest.TestCase):
    def headers_sent(self, env):
        with mock.patch.dict("os.environ", env, clear=True), \
                mock.patch.object(c, "http_get_json", return_value=(200, [{"full_name": "meta-llama/x"}])) as get:
            self.assertEqual(c._meta_repos(), ["meta-llama/x"])
        return get.call_args.kwargs["headers"]

    def test_uses_the_github_token_only_when_there_is_one(self):
        self.assertEqual(self.headers_sent({"GITHUB_TOKEN": "t"}), {"Authorization": "Bearer t"})
        self.assertIsNone(self.headers_sent({}))


class Delivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "events.jsonl"
        env = mock.patch.dict("os.environ", {"DISCORD_WEBHOOK_URL": "https://discord.test/x", "SLACK_WEBHOOK_URL": ""})
        env.start()
        self.addCleanup(env.stop)

    def dispatch(self, events, notices=(), **kw):
        with mock.patch.object(n, "_post_json", **kw) as post, mock.patch("builtins.print"):
            n.dispatch_alerts(events, self.log, quiet=True, notices=notices)
        return [e["title"] for call in post.call_args_list for e in call.args[1]["embeds"]]

    def test_only_model_finds_reach_discord(self):
        find = AlertEvent("xai", "s", "find", "", models=["grok-5"], severity="critical")
        build = AlertEvent("anthropic", "s", "build", "", bullets=["Claude Code 2.1.400"], severity="info")
        news = AlertEvent("google", "s", "news", "", bullets=["Introducing Gemini 5"], severity="high")
        other = AlertEvent("anthropic", "s", "other", "", bullets=["https://www.anthropic.com/news/new-office"], severity="high")
        self.assertEqual(self.dispatch([find, build, news, other]), ["find", "news"])
        self.assertEqual(len(self.log.read_text().splitlines()), 4)

    def test_tracker_warnings_are_sent_but_not_logged_as_finds(self):
        warning = AlertEvent("tracker", "tracker_health", "warning", "")
        self.assertEqual(self.dispatch([], notices=[warning]), ["warning"])
        self.assertEqual(self.log.read_text(), "")

    def test_large_batches_are_split_to_fit_discord(self):
        big = [AlertEvent("xai", "s", f"find {i}", "", bullets=["x" * 1900], models=["grok-5"]) for i in range(5)]
        with mock.patch.object(n, "_post_json") as post:
            n.send_discord("https://discord.test/x", big)
        sizes = [sum(len(e["description"]) for e in call.args[1]["embeds"]) for call in post.call_args_list]
        self.assertEqual(len(sizes), 3)
        self.assertLess(max(sizes), 6000)

    def test_failed_delivery_is_sent_once_on_the_next_run(self):
        find = AlertEvent("moonshot", "s", "find", "", models=["kimi-k4"])
        self.dispatch([find], side_effect=OSError("down"))
        self.assertEqual(self.dispatch([]), ["find"])
        self.assertEqual(self.dispatch([]), [])


class HealthWarnings(unittest.TestCase):
    BAD = {"openai_docs": ("OpenAI model docs", "HTTP 404")}

    def run_scans(self, scans, state=None):
        titles, state = [], state or {}
        for failing in scans:
            state, notices = h.track_failures(state, failing)
            titles.append([ev.title[0] for ev in notices])
        return titles, state

    def test_warns_once_after_three_failures_then_once_when_fixed(self):
        titles, state = self.run_scans([self.BAD] * 5 + [{}, {}])
        self.assertEqual(titles, [[], [], ["⚠"], [], [], ["✅"], []])
        self.assertEqual(state, {})

    def test_failures_that_are_not_in_a_row_stay_quiet(self):
        titles, _ = self.run_scans([self.BAD, self.BAD, {}, self.BAD, self.BAD, {}])
        self.assertEqual(titles, [[]] * 6)

    def test_a_wide_outage_is_one_message(self):
        many = {f"s{i}": (f"Source {i}", "e" * 500) for i in range(38)}
        _, state = self.run_scans([many, many])
        _, notices = h.track_failures(state, many)
        self.assertEqual(len(notices), 1)
        text = notices[0].to_discord_embed()["description"]
        self.assertIn("and 28 more", text)
        self.assertLess(len(text), 4000)

    def test_every_kind_of_failure_is_seen(self):
        ledger = {"sources": {"openai_docs": {"health": {"ok": False, "error": "HTTP 404"}}, "xai_docs": {"health": {"ok": True}},
                              "retired": {"health": {"ok": False, "error": "x"}}},
                  "announcement_errors": {"https://example.test": "HTTP 500"}}
        snapshot = {"meta": {"feed_errors": {"repos": "HTTP 403"}}, "huggingface": {"feed_errors": {"Qwen": "HTTP 500"}},
                    "google": {"feed_errors": {"gemini_rss": "old"}}}
        found = h.failing_checks(snapshot, ledger, {"google": "KeyError: x"})
        self.assertEqual(set(found), {"openai_docs", "announcements/https://example.test", "meta/repos", "huggingface/Qwen", "google"})


class Catalogs(unittest.TestCase):
    def test_litellm_non_numeric_gpt_and_other_model_families(self):
        extra = ["openai/gpt-image-2", "azure/o3", "google/veo-3.1-generate-001", "qwen-image-3.0-pro"]
        data = dict.fromkeys(["gpt-5", *extra, "example/unrelated", "other/o3fake"], {})
        with mock.patch.object(c, "http_get_json", return_value=(200, data)):
            state, events = c.collect_litellm({"listings": ["gpt-5"]}, set())
            self.assertEqual(c.collect_litellm(state, set())[1], [])
        self.assertEqual({m: e.provider for e in events for m in e.models},
                         dict(zip(extra, ["openai", "openai", "google", "open_weights"])))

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
        self.assertEqual([(e.provider, e.models) for e in events], [("xai", ["grok-9"])])
        self.assertIn("Not seen", events[0].bullets[-1])
        self.assertNotIn("gpt-7-sol", str(events[0].to_discord_embed()))

    def test_reseller_prefixes_do_not_create_new_models(self):
        before = ["claude-opus-5-6", "gpt-6.3-astra"]
        listings = before + ["databricks/system.ai.claude-opus-5-6", "us-gov.anthropic.claude-opus-5-6",
                             "databricks/system.ai.gpt-6-3-astra"]
        _, events = self.litellm({"listings": before}, listings)
        self.assertEqual(events, [])

    def test_fireworks_spellings_and_tiers_are_one_model(self):
        root = "fireworks_ai/accounts/fireworks/"
        for listing, model in {
            root + "models/kimi-k3p1-pro": "kimi-k3.1-pro", root + "routers/kimi-k3p1-pro-us-spot": "kimi-k3.1-pro",
            root + "routers/kimi-k3p2-flash-flex": "kimi-k3.2-flash", "fireworks_ai/kimi-k3-fast": "kimi-k3",
            root + "models/qwen3-0p6b": "qwen3-0.6b", root + "routers/deepseek-v4p1-flash-1214-ultrafast": "deepseek-v4.1-flash-1214",
            root + "models/example-fast": "example-fast", "morph/morph-kimik3-fast": "morph-kimik3-fast",
        }.items():
            self.assertEqual(c.base_model(listing), model)

    def test_fireworks_tiers_of_known_models_are_not_new_models(self):
        root = "fireworks_ai/accounts/fireworks/routers/"
        before = ["moonshot/kimi-k3.1-pro", "opencode_go/kimi-k3.2-flash"]
        tiers = [root + "kimi-k3p1-pro-flex", root + "kimi-k3p2-flash-flex", root + "kimi-k3p2-flash-spot"]
        listings = before + tiers + ["fireworks_ai/accounts/fireworks/models/kimi-k3p2-flash"]
        with mock.patch.object(c, "_litellm_models", side_effect=[listings, before, listings]):
            state, events = c.collect_litellm({"listings": before}, {"moonshot": {"kimi-k3.1-pro", "kimi-k3.2-flash"}})
            for _ in range(2):  # gone, then back
                state, again = c.collect_litellm(state, {})
                self.assertEqual(again, [])
        event, = events
        self.assertEqual((event.provider, event.source), ("moonshot", "fireworks_tier"))
        self.assertFalse(n.is_model_alert(event))
        self.assertEqual(event.models, [])
        self.assertEqual(len(event.bullets), len(tiers))
        self.assertEqual(event.title, "New Fireworks Tiers for Kimi K3.1 Pro and Kimi K3.2 Flash")
        self.assertEqual(event.bullets[0], f"**Kimi K3.1 Pro, Flex:** `{tiers[0]}`")
        self.assertNotIn("Official check", " ".join(event.bullets))
        self.assertNotIn("Not seen", " ".join(event.bullets))

    def test_new_model_with_fireworks_tiers_alerts_once_as_a_model(self):
        model = "fireworks_ai/accounts/fireworks/models/kimi-k4p1"
        _, events = self.litellm({"listings": ["kimi-k3"]}, ["kimi-k3", "fireworks_ai/kimi-k4p1-fast", model])
        self.assertEqual([(e.stage, e.provider, e.models) for e in events], [("early", "moonshot", [model])])

    def test_reseller_name_does_not_override_model_family(self):
        for key in ("ollama/deepseek-v4-pro", "ollama_chat/deepseek-v4.1-flash:cloud", "llamagate/deepseek-r1-8b"):
            self.assertEqual(c.infer_provider(key, "litellm"), "open_weights")
        self.assertEqual(c.infer_provider("ollama/llama-3.1", "litellm"), "meta")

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
