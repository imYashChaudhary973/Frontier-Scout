#!/usr/bin/env python3
"""Frontier Scout by imYash973: finds new AI models in what the labs publish.

Reads what Anthropic, OpenAI, Google, Meta, xAI, Moonshot, DeepSeek, Qwen and Mistral publish themselves,
plus the OpenRouter and LiteLLM catalogs and Vertex AI quota IDs. Python 3.14 standard library only, no logins.

Commands:
  python3 tracker.py scan [--providers all]
  python3 tracker.py watch --interval 300
  python3 tracker.py status                                    # health of every source
  python3 tracker.py check <model-id>                          # where it was seen, and is it documented?
  python3 tracker.py replay <source> <old_ver> <new_ver>       # compare two published versions
  python3 tracker.py claude-diff <old_ver> <new_ver> [--save]
  python3 tracker.py card [--index -1] [--out cards/latest_alert_card.html]
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import time
from itertools import islice
from pathlib import Path
from typing import Any, BinaryIO, Iterator

from card_generator import render_alert_card_html
from collectors import (
    HF_ORGS,
    base_model,
    catalog_evidence,
    collect_anthropic,
    collect_google,
    collect_huggingface,
    collect_litellm,
    collect_meta,
    collect_openrouter,
    collect_vertex_quotas,
    quota_model,
)
from common import AlertEvent, BRAND_NAME, BRAND_TAGLINE, utc_now_iso
import dashboard
from health import failing_checks, track_failures
from notifiers import dispatch_alerts, format_terminal_card
from official import (SOURCES, ClaudeReleases, SourceError, canonical_id, check_announced, claude_source,
                      load_announcements, replay, run_official)
from storage import event_count, event_record, recover_pending, save_json as save_json

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "state" / "snapshot.json"
LEDGER_FILE = BASE_DIR / "state" / "ledger.json"
HEALTH_FILE = BASE_DIR / "state" / "health.json"
EVENTS_LOG = BASE_DIR / "state" / "events.jsonl"
DASHBOARD_FILE = BASE_DIR / "dashboard.html"
CARDS_DIR = BASE_DIR / "cards"

ALL_PROVIDERS = {"anthropic", "openai", "google", "meta", "xai", "moonshot", "open_weights", "openrouter", "litellm",
                 "vertex_quotas"}
CATALOGS = {"openrouter": collect_openrouter, "litellm": collect_litellm, "vertex_quotas": collect_vertex_quotas}  # third-party
RETIRED = {"openai", "open_weights"}  # snapshot keys from feeds that official.py replaced


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _reverse_lines(fh: BinaryIO) -> Iterator[bytes]:
    """Read from the end of a JSONL log, joining partial lines before decoding UTF-8."""
    pos = fh.seek(0, 2)
    tail = b""
    while pos:
        size = min(pos, 16384)
        pos -= size
        fh.seek(pos)
        lines = (fh.read(size) + tail).split(b"\n")
        tail = lines[0]
        yield from reversed(lines[1:])
    if tail:
        yield tail


def _events(reverse: bool = False) -> Iterator[dict[str, Any]]:
    if not EVENTS_LOG.exists():
        return
    with EVENTS_LOG.open("rb") as fh:
        for line in _reverse_lines(fh) if reverse else fh:
            if line and (event := event_record(line)) is not None:
                yield event


def render_dashboard(snapshot: dict, ledger: dict, recent_events: list[dict], out_path: Path) -> None:
    dashboard.render_dashboard(snapshot, ledger, recent_events, out_path, total_events=event_count(EVENTS_LOG))


def load_recent_events(limit: int = 50) -> list[dict[str, Any]]:
    return list(islice(_events(reverse=True), limit))[::-1]


def add_sighting_history(events: list[AlertEvent]) -> None:
    """Attach earlier evidence from committed alerts, never from another model in the batch."""
    targets = {(ev.provider, base_model(mid)) for ev in events if ev.stage in ("official", "released")
               for mid in ev.models}
    if not targets:
        return
    labels = {src.id: src.label for src in SOURCES}
    labels.update(openrouter="OpenRouter", litellm="LiteLLM", vertex_quotas="Vertex quotas",
                  official_confirmation="Lab documentation")
    history = {key: {} for key in targets}
    for row in _events():
        source = row.get("source", "")
        if row.get("stage") != "official" and source not in labels:
            continue
        normalize = quota_model if source == "vertex_quotas" else base_model
        label = "Hugging Face" if source.startswith("hf_") else labels.get(source, source)
        for mid in row.get("models", []):
            key = (row.get("provider"), normalize(mid))
            if key in targets and row.get("detected_at"):
                history[key].setdefault(label, row["detected_at"])

    for event in events:
        if event.stage not in ("official", "released"):
            continue
        prior = []
        for mid in event.models:
            model = base_model(mid)
            seen = history[(event.provider, model)]
            if seen:
                steps = [f"{label} ({when})" for label, when in list(seen.items())[:4]]
                prior.append(f"**Earlier evidence for** `{model}` — " + " → ".join(steps))
        # Keep the current evidence first on compact share cards.
        event.bullets.extend(prior)


def run_scan(selected: set[str], quiet: bool = False, *, queue_only: bool = False) -> list[AlertEvent]:
    recover_pending(EVENTS_LOG.parent)
    prev = load_json(STATE_FILE)
    ledger = load_json(LEDGER_FILE)
    is_first_run = not ledger
    snapshot = {k: v for k, v in prev.items() if k not in RETIRED}
    all_events: list[AlertEvent] = []
    crashed: dict[str, str] = {}

    jobs: dict[str, Any] = {}
    sources = SOURCES
    if "anthropic" in selected:
        releases = ClaudeReleases()
        sources = [claude_source(releases) if src.id == "claude_code" else src for src in SOURCES]
        jobs["anthropic"] = lambda: collect_anthropic(prev.get("anthropic", {}), releases)
    if selected.intersection(HF_ORGS.values()):
        jobs["huggingface"] = lambda: collect_huggingface(prev.get("huggingface", {}), selected)
    for name, fn in (("google", collect_google), ("meta", collect_meta)):
        if name in selected:
            jobs[name] = lambda fn=fn, name=name: fn(prev.get(name, {}))
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        official = pool.submit(run_official, ledger, selected - CATALOGS.keys(), sources)
        tasks = {name: pool.submit(job) for name, job in jobs.items()}
        for name, fut in tasks.items():
            try:
                snapshot[name], events = fut.result()
                all_events.extend(events)
            except Exception as exc:
                crashed[name] = f"{type(exc).__name__}: {exc}"
        sightings = official.result()

    # Catalogs run after the official scan, so each listing can be checked against it.
    known = catalog_evidence(ledger, snapshot)
    # Prefer OpenRouter's price/context details when catalogs agree in one scan.
    for name in CATALOGS:
        if name not in selected:
            continue
        try:
            snapshot[name], events = CATALOGS[name](prev.get(name, {}), known)
            normalize = quota_model if name == "vertex_quotas" else base_model
            for event in events:
                known.setdefault(event.provider, set()).update(map(normalize, event.models))
            all_events.extend(events)
        except Exception as exc:
            crashed[name] = f"{type(exc).__name__}: {exc}"
    all_events.extend(sightings)  # last, so the newest card shows an official sighting

    add_sighting_history(all_events)

    # A collector that raised never returned its own feed_errors. Keep its last good data.
    for name, error in crashed.items():
        snapshot[name] = {**prev.get(name, {}), "collector_error": error[:300]}
    for name in (jobs.keys() | (CATALOGS.keys() & selected)) - crashed.keys():
        snapshot[name].pop("collector_error", None)

    for line in problems(snapshot, ledger):
        print(f"[warn] {line}", file=sys.stderr)

    snapshot["updated_at"] = utc_now_iso()
    checkpoint = {LEDGER_FILE: ledger, STATE_FILE: snapshot}
    notices: list[AlertEvent] = []
    if selected == ALL_PROVIDERS:  # a partial scan says nothing about the checks it left out
        health, notices = track_failures(load_json(HEALTH_FILE), failing_checks(snapshot, ledger, crashed))
        checkpoint[HEALTH_FILE] = health

    dispatch_alerts(all_events, EVENTS_LOG, quiet=quiet, notices=notices, checkpoint=checkpoint, queue_only=queue_only)
    if all_events:
        latest_card = render_alert_card_html(all_events[-1].to_dict(), CARDS_DIR / "latest_alert_card.html")
        if not quiet:
            print(f"[card] Exported shareable alert card: {latest_card}")
    elif not quiet:
        if is_first_run:
            total = sum(len(m) for m in ledger.get("models", {}).values())
            print(f"[init] Baseline saved: {total} known model IDs from official sources. The next scan reports anything new.")
        else:
            print(f"[{snapshot['updated_at']}] Scan complete, nothing new. ({BRAND_TAGLINE})")

    render_dashboard(snapshot, ledger, load_recent_events(), DASHBOARD_FILE)
    if not quiet:
        print(f"[dashboard] Updated {DASHBOARD_FILE}")
    return all_events


def problems(snapshot: dict[str, Any], ledger: dict[str, Any]) -> list[str]:
    """Everything that could not be read this time, so a gap is visible instead of silent."""
    out = [f"{sid}: {st['health']['error']}" for sid, st in ledger.get("sources", {}).items() if not st.get("health", {}).get("ok", True)]
    for sid, st in ledger.get("sources", {}).items():
        out += [f"{sid}: skipped {s}" for s in st.get("health", {}).get("skipped", [])]
    out += [f"announcement check: {u}: {e}" for u, e in ledger.get("announcement_errors", {}).items()]
    for name in ("anthropic", "google", "meta", "huggingface", *CATALOGS):
        if error := snapshot.get(name, {}).get("collector_error"):
            out.append(f"{name}: {error}")
        out += [f"{name}/{k}: {e}" for k, e in snapshot.get(name, {}).get("feed_errors", {}).items()]
    return out


def print_status() -> int:
    snapshot, ledger = load_json(STATE_FILE), load_json(LEDGER_FILE)
    if not ledger:
        print("No baseline yet. Run: python3 tracker.py scan")
        return 1
    print(f"{BRAND_TAGLINE} — Last updated: {snapshot.get('updated_at')}\n")
    for src in SOURCES:
        st = ledger.get("sources", {}).get(src.id, {})
        h = st.get("health", {})
        mark = "ok  " if h.get("ok") else "FAIL" if h else "----"
        more = f" · {h['pending']} build(s) left for the next run" if h.get("pending") else ""
        print(f"  [{mark}] {src.label:46} {h.get('version', '-')[:32]:32} {h.get('ids', 0):4} IDs{more}")
        for text in list(st.get("unclear", {}))[:5]:
            print(f"         needs a look: {text}")
    issues = problems(snapshot, ledger)
    print("\nProblems:" if issues else "\nNo problems.")
    for line in issues:
        print(f"  - {line}")
    return 1 if issues else 0


MODEL_PREFIXES = {
    "claude": "anthropic", "gpt": "openai", "codex": "openai", "sora": "openai", "gemini": "google", "gemma": "google",
    "veo": "google", "imagen": "google", "lyria": "google", "muse": "meta", "llama": "meta", "deepseek": "open_weights",
    "qwen": "open_weights", "mistral": "open_weights", "grok": "xai", "kimi": "moonshot",
}


def print_check(model: str) -> int:
    org, sep, name = model.partition("/")
    owners = {key.lower(): provider for key, provider in HF_ORGS.items()}
    owner = owners.get(org.lower()) if sep else None
    mid = canonical_id(name if owner else model)
    ledger = load_json(LEDGER_FILE)
    hits = {p: m[mid] for p, m in ledger.get("models", {}).items() if mid in m and (not owner or p == owner)}
    hf = load_json(STATE_FILE).get("huggingface", {})
    repos: dict[str, list[str]] = {}
    for key, provider in HF_ORGS.items():
        if sep and key.lower() != org.lower():
            continue
        for repo in hf.get(key, []):
            if base_model(repo) == mid:
                repos.setdefault(provider, []).append(repo)
    providers = sorted(hits.keys() | repos.keys())
    guess = next((p for prefix, p in MODEL_PREFIXES.items() if mid.startswith(prefix)), None)
    if not providers and not guess:
        print(f"{mid}: not found in any official source")
        return 1
    labels = {src.id: src.label for src in SOURCES}
    for provider in providers or [guess]:
        pages, errors = load_announcements({provider})
        status = check_announced(mid, pages[provider], not errors)
        print(f"{mid} ({provider})")
        print({"documented": f"  Public match: {status.url}",
               "family": f"  Related match: `{status.name}` ({status.url}). No exact match found.",
               "none": "  Public match: none in the docs and news feeds checked",
               "unknown": f"  Public match: unknown, could not read {', '.join(errors)}"}[status.status])
        for repo in repos.get(provider, []):
            print(f"  Seen in:    Hugging Face https://huggingface.co/{repo}")
        entry = hits.get(provider)
        if not entry:
            if provider in repos:
                continue
            print("  Seen in:    no official SDK, app, repo or docs page this tracker reads")
            continue
        since = "already there when tracking began" if entry["baseline"] else entry["first_seen"]
        print(f"  First seen: {since}, in {labels.get(entry['source'], entry['source'])} {entry['version']}")
        print(f"  Evidence:   {entry['file']}: {entry['snippet']}")
        print("  Seen in:    " + ", ".join(f"{labels.get(k, k)} {v}" for k, v in entry["seen_in"].items()))
    return 0 if providers else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=f"{BRAND_TAGLINE}: finds new AI models in what the labs publish")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="Run a single check across all tracked labs")
    p_scan.add_argument("--providers", default="all", help="Comma-separated list or 'all'")
    p_scan.add_argument("--deep-claude", action="store_true", help="No longer needed: every build is always scanned")

    p_watch = sub.add_parser("watch", help="Continuously poll on an interval")
    p_watch.add_argument("--interval", type=int, default=300, help="Poll interval in seconds (default: 300)")
    p_watch.add_argument("--providers", default="all", help="Comma-separated list or 'all'")
    p_watch.add_argument("--deep-claude", action="store_true", help=argparse.SUPPRESS)

    p_diff = sub.add_parser("claude-diff", help="Diff model IDs, docs & flags between two Claude Code binaries")
    p_diff.add_argument("old_version", help="Baseline version (e.g. 2.1.353)")
    p_diff.add_argument("new_version", help="Target/staged version (e.g. 2.1.354)")
    p_diff.add_argument("--save", action="store_true", help="Log alert, export shareable card, and refresh dashboard")

    p_card = sub.add_parser("card", help="Generate a Lumina-style shareable HTML alert card from events.jsonl")
    p_card.add_argument("--index", type=int, default=-1, help="Event index in events.jsonl (default: -1 = latest)")
    p_card.add_argument("--out", default=str(CARDS_DIR / "latest_alert_card.html"), help="Output HTML file path")

    sub.add_parser("status", help="Show the health of every official source")

    p_check = sub.add_parser("check", help="Show where a model ID was seen and whether the lab documents it")
    p_check.add_argument("model")

    p_replay = sub.add_parser("replay", help="Compare the model IDs in two published versions of a source")
    p_replay.add_argument("source", help=", ".join(src.id for src in SOURCES if not src.page))
    p_replay.add_argument("old_version")
    p_replay.add_argument("new_version")

    args = parser.parse_args()
    recover_pending(EVENTS_LOG.parent)

    if args.cmd == "status":
        return print_status()

    if args.cmd == "check":
        return print_check(args.model)

    if args.cmd == "replay":
        try:
            diff = replay(args.source, args.old_version, args.new_version)
        except SourceError as exc:
            print(exc)
            return 1
        print(f"{args.source} {args.old_version} → {args.new_version} · published {diff['published']} · {diff['verified'] or 'no published checksum'}")
        for mid, ev in diff["added"].items():
            print(f"  + {mid}   {ev['file']}\n      {ev['snippet']}")
        for mid in diff["removed"]:
            print(f"  - {mid}")
        if not diff["added"] and not diff["removed"]:
            print("  No model IDs added or removed.")
        return 0

    if args.cmd == "card":
        offset = args.index if args.index >= 0 else -args.index - 1
        ev = next(islice(_events(reverse=args.index < 0), offset, None), None)
        if ev is None:
            print(f"No event at index {args.index} in state/events.jsonl.")
            return 1
        out = render_alert_card_html(ev, Path(args.out))
        print(f"[card] Generated {BRAND_NAME} alert card: {out}")
        return 0

    if args.cmd == "claude-diff":
        print(f"Streaming & diffing Claude Code {args.old_version} → {args.new_version} ...")
        diff = replay("claude_code", args.old_version, args.new_version)
        new_models, extras = list(diff["added"]), diff["extras"]
        bullets: list[str] = []
        if new_models:
            bullets.append("**New Model IDs Added:** " + ", ".join(f"`{m}`" for m in new_models) + f" (absent in `{args.old_version}`)")
        if extras.get("doc_guides"):
            bullets.append("**Prompting Guides Embedded:** " + ", ".join(f"`{g}`" for g in extras["doc_guides"]))
        if extras.get("prompt_bundles"):
            bullets.append("**Prompt Bundles:** " + ", ".join(f"`{p}`" for p in extras["prompt_bundles"]))
        if extras.get("fast_mode_flags"):
            bullets.append("**Feature Flags:** " + ", ".join(f"`{f}`" for f in extras["fast_mode_flags"]))
        bullets.append(f"**Verified:** The download matches Anthropic's {diff['verified']} checksum")
        if len(bullets) == 1:
            bullets.insert(0, "No new model IDs, docs, prompt bundles, or flags found between these versions.")

        ev = AlertEvent(
            provider="anthropic",
            source="claude_code_binary_diff", stage="official" if new_models else "",
            title="New Claude Code Binary Insights",
            subtitle=f"{args.old_version} → {args.new_version} · GCS Manifest",
            bullets=bullets,
            models=new_models,
            flags=[x for vals in extras.values() for x in vals],
            url=f"https://downloads.claude.ai/claude-code-releases/{args.new_version}/manifest.json",
            severity="critical" if new_models else "info",
        )
        print()
        print(format_terminal_card(ev))
        if args.save:
            dispatch_alerts([ev], EVENTS_LOG, quiet=True)
            card_path = render_alert_card_html(ev.to_dict(), CARDS_DIR / f"claude_{args.new_version}_card.html")
            render_alert_card_html(ev.to_dict(), CARDS_DIR / "latest_alert_card.html")
            render_dashboard(load_json(STATE_FILE), load_json(LEDGER_FILE), load_recent_events(), DASHBOARD_FILE)
            print(f"\n[saved] Alert logged, card exported ({card_path}), and dashboard updated ({DASHBOARD_FILE})")
        return 0

    selected = ALL_PROVIDERS if args.providers == "all" else {p.strip().lower() for p in args.providers.split(",")}

    if unknown := selected - ALL_PROVIDERS:
        print(f"Unknown provider: {', '.join(sorted(unknown))}. Choose from: {', '.join(sorted(ALL_PROVIDERS))}")
        return 1

    if args.cmd == "scan":
        run_scan(selected)
        return 0

    if args.cmd == "watch":
        print(f"{BRAND_TAGLINE} — Watching {', '.join(sorted(selected))} every {args.interval}s (Ctrl+C to stop)...")
        try:
            while True:
                run_scan(selected)
                time.sleep(args.interval)
        except KeyboardInterrupt:
            print("\nStopped.")
            return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
