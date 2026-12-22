#!/usr/bin/env python3
"""Frontier AI Model & Staged Release Tracker — Tracker by imYash973.

Tracks Anthropic, OpenAI, Google, Meta, DeepSeek/Qwen/Mistral, OpenRouter, and LiteLLM
using only Python 3 stdlib and public, unauthenticated endpoints.

Commands:
  python3 tracker.py scan [--deep-claude] [--providers all]
  python3 tracker.py watch --interval 300 [--deep-claude]
  python3 tracker.py claude-diff <old_ver> <new_ver> [--save]
  python3 tracker.py card [--index -1] [--out cards/latest_alert_card.html]
  python3 tracker.py status
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import time
from pathlib import Path
from typing import Any

from card_generator import render_alert_card_html
from collectors import (
    collect_anthropic,
    collect_google,
    collect_litellm,
    collect_meta,
    collect_open_weights,
    collect_openai,
    collect_openrouter,
    diff_claude_binaries,
)
from common import AlertEvent, BRAND_NAME, BRAND_TAGLINE, utc_now_iso
from dashboard import render_dashboard
from notifiers import dispatch_alerts, format_terminal_card

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "state" / "snapshot.json"
EVENTS_LOG = BASE_DIR / "state" / "events.jsonl"
DASHBOARD_FILE = BASE_DIR / "dashboard.html"
CARDS_DIR = BASE_DIR / "cards"

ALL_PROVIDERS = {"anthropic", "openai", "google", "meta", "open_weights", "openrouter", "litellm"}


def load_snapshot() -> dict[str, Any]:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {}


def save_snapshot(snapshot: dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(snapshot, indent=2, sort_keys=True), encoding="utf-8")


def load_recent_events(limit: int = 50) -> list[dict[str, Any]]:
    if not EVENTS_LOG.exists():
        return []
    lines = EVENTS_LOG.read_text(encoding="utf-8").splitlines()
    out = []
    for line in lines[-limit:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def run_scan(selected: set[str], deep_claude: bool = False, quiet: bool = False) -> list[AlertEvent]:
    prev = load_snapshot()
    is_first_run = not bool(prev)
    new_snapshot = dict(prev)
    all_events: list[AlertEvent] = []

    tasks: dict[str, Any] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=7) as pool:
        if "anthropic" in selected:
            tasks["anthropic"] = pool.submit(collect_anthropic, prev.get("anthropic", {}), deep_claude)
        if "openai" in selected:
            tasks["openai"] = pool.submit(collect_openai, prev.get("openai", {}))
        if "google" in selected:
            tasks["google"] = pool.submit(collect_google, prev.get("google", {}))
        if "meta" in selected:
            tasks["meta"] = pool.submit(collect_meta, prev.get("meta", {}))
        if "open_weights" in selected:
            tasks["open_weights"] = pool.submit(collect_open_weights, prev.get("open_weights", {}))
        if "openrouter" in selected:
            tasks["openrouter"] = pool.submit(collect_openrouter, prev.get("openrouter", {}))
        if "litellm" in selected:
            tasks["litellm"] = pool.submit(collect_litellm, prev.get("litellm", {}))

        for name, fut in tasks.items():
            try:
                state, events = fut.result()
                new_snapshot[name] = state
                all_events.extend(events)
            except Exception as exc:
                print(f"[warn] Collector '{name}' failed: {exc}", file=sys.stderr)

    new_snapshot["updated_at"] = utc_now_iso()
    save_snapshot(new_snapshot)

    if all_events:
        dispatch_alerts(all_events, EVENTS_LOG, quiet=quiet)
        latest_card = render_alert_card_html(all_events[-1].to_dict(), CARDS_DIR / "latest_alert_card.html")
        if not quiet:
            print(f"[card] Exported shareable alert card: {latest_card}")
    elif not quiet:
        if is_first_run:
            print(f"[init] Baseline snapshot saved to {STATE_FILE} ({BRAND_TAGLINE})")
            anth = new_snapshot.get("anthropic", {})
            for s in anth.get("claude_code_staged", []):
                print(
                    f"  ↳ Active Claude Code staged build right now: "
                    f"{anth.get('claude_code_latest')} → {s['version']} (build {s.get('buildDate')})"
                )
        else:
            print(f"[{new_snapshot['updated_at']}] Scan complete — no new changes detected. ({BRAND_TAGLINE})")

    render_dashboard(new_snapshot, load_recent_events(), DASHBOARD_FILE)
    if not quiet:
        print(f"[dashboard] Updated {DASHBOARD_FILE}")
    return all_events


def print_status() -> None:
    snap = load_snapshot()
    if not snap:
        print("No snapshot found yet. Run: python3 tracker.py scan")
        return
    print(f"{BRAND_TAGLINE} — Last updated: {snap.get('updated_at')}")
    anth = snap.get("anthropic", {})
    oai = snap.get("openai", {})
    goog = snap.get("google", {})
    meta = snap.get("meta", {})
    ow = snap.get("open_weights", {})
    orr = snap.get("openrouter", {})
    lml = snap.get("litellm", {})
    print(
        f"  Anthropic   : Claude Code latest={anth.get('claude_code_latest')} "
        f"stable={anth.get('claude_code_stable')} staged={[s['version'] for s in anth.get('claude_code_staged', [])]} "
        f"sdk={anth.get('sdk_version')} sitemap={anth.get('sitemap_count', 0)}"
    )
    print(
        f"  OpenAI      : Codex latest={oai.get('codex_npm_tags', {}).get('latest')} "
        f"alpha={oai.get('codex_npm_tags', {}).get('alpha')} "
        f"codex_models={len(oai.get('codex_models', []))} openapi={len(oai.get('openapi_models', []))} sdk={oai.get('sdk_version')}"
    )
    print(
        f"  Google      : Gemini CLI latest={goog.get('gemini_cli_npm_tags', {}).get('latest')} "
        f"preview={goog.get('gemini_cli_npm_tags', {}).get('preview')} "
        f"cli_models={len(goog.get('gemini_cli_models', []))} rss={len(goog.get('deepmind_rss', []))}"
    )
    print(
        f"  Meta        : HF meta-llama={len(meta.get('hf_meta_llama', []))} "
        f"facebook={len(meta.get('hf_facebook_recent', []))} github={len(meta.get('github_repos', []))}"
    )
    print(
        f"  Open Weights: "
        + ", ".join(f"{k}={len(v)}" for k, v in ow.get("orgs", {}).items())
    )
    print(
        f"  Cross-Lab   : OpenRouter={orr.get('total_count', 0)} (stealth={orr.get('stealth_count', 0)}) · "
        f"LiteLLM={lml.get('total_registry_keys', 0)} total ({len(lml.get('tracked_models', []))} tracked)"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=f"Frontier AI Model & Staged Release Tracker ({BRAND_TAGLINE})")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="Run a single check across all tracked labs")
    p_scan.add_argument("--providers", default="all", help="Comma-separated list or 'all'")
    p_scan.add_argument("--deep-claude", action="store_true", help="Diff newly staged Claude Code binaries")

    p_watch = sub.add_parser("watch", help="Continuously poll on an interval")
    p_watch.add_argument("--interval", type=int, default=300, help="Poll interval in seconds (default: 300)")
    p_watch.add_argument("--providers", default="all", help="Comma-separated list or 'all'")
    p_watch.add_argument("--deep-claude", action="store_true")

    p_diff = sub.add_parser("claude-diff", help="Diff model IDs, docs & flags between two Claude Code binaries")
    p_diff.add_argument("old_version", help="Baseline version (e.g. 2.1.353)")
    p_diff.add_argument("new_version", help="Target/staged version (e.g. 2.1.354)")
    p_diff.add_argument("--save", action="store_true", help="Log alert, export shareable card, and refresh dashboard")

    p_card = sub.add_parser("card", help="Generate a Lumina-style shareable HTML alert card from events.jsonl")
    p_card.add_argument("--index", type=int, default=-1, help="Event index in events.jsonl (default: -1 = latest)")
    p_card.add_argument("--out", default=str(CARDS_DIR / "latest_alert_card.html"), help="Output HTML file path")

    sub.add_parser("status", help="Show latest tracked state summary")

    args = parser.parse_args()

    if args.cmd == "status":
        print_status()
        return 0

    if args.cmd == "card":
        events = load_recent_events(200)
        if not events:
            print("No events in state/events.jsonl yet. Run a scan or claude-diff --save first.")
            return 1
        ev = events[args.index]
        out = render_alert_card_html(ev, Path(args.out))
        print(f"[card] Generated {BRAND_NAME} alert card: {out}")
        return 0

    if args.cmd == "claude-diff":
        print(f"Streaming & diffing Claude Code {args.old_version} → {args.new_version} ...")
        diff = diff_claude_binaries(args.old_version, args.new_version)
        added = diff["added"]
        bullets: list[str] = []
        if added.get("models"):
            bullets.append("**New Model IDs Added:** Staged native binary introduces " + ", ".join(f"`{m}`" for m in added["models"]) + f" (absent in `{args.old_version}`).")
        if added.get("doc_guides"):
            bullets.append("**Official Prompting Guides Embedded:** Adds " + ", ".join(f"`{g}`" for g in added["doc_guides"]) + " inside compressed zstd documentation frames.")
        if added.get("display_names"):
            bullets.append("**Display Names:** " + ", ".join(f"`{n}`" for n in added["display_names"]))
        if added.get("prompt_bundles"):
            bullets.append("**Dedicated Prompt Bundles:** " + ", ".join(f"`{p}`" for p in added["prompt_bundles"]))
        if added.get("fast_mode_flags"):
            bullets.append("**Feature / Fast Mode Flags:** " + ", ".join(f"`{f}`" for f in added["fast_mode_flags"]))
        if not bullets:
            bullets.append("No new model IDs, docs, prompt bundles, or flags found between these versions.")

        ev = AlertEvent(
            provider="anthropic",
            source="claude_code_binary_diff",
            title="New Claude Code Staged Binary Insights",
            subtitle=f"{args.old_version} → {args.new_version} (staged) · GCS Manifest",
            bullets=bullets,
            models=added.get("models", []),
            flags=added.get("doc_guides", []) + added.get("prompt_bundles", []) + added.get("fast_mode_flags", []),
            url=f"https://downloads.claude.ai/claude-code-releases/{args.new_version}/manifest.json",
            severity="critical" if (added.get("models") or added.get("doc_guides")) else "info",
        )
        print()
        print(format_terminal_card(ev))
        if args.save:
            snap = load_snapshot()
            snap.setdefault("anthropic", {}).setdefault("binary_scans", {})[args.new_version] = diff
            save_snapshot(snap)
            dispatch_alerts([ev], EVENTS_LOG, quiet=True)
            card_path = render_alert_card_html(ev.to_dict(), CARDS_DIR / f"claude_{args.new_version}_card.html")
            render_alert_card_html(ev.to_dict(), CARDS_DIR / "latest_alert_card.html")
            render_dashboard(snap, load_recent_events(), DASHBOARD_FILE)
            print(f"\n[saved] Alert logged, card exported ({card_path}), and dashboard updated ({DASHBOARD_FILE})")
        return 0

    selected = ALL_PROVIDERS if args.providers == "all" else {p.strip().lower() for p in args.providers.split(",")}

    if args.cmd == "scan":
        run_scan(selected, deep_claude=args.deep_claude)
        return 0

    if args.cmd == "watch":
        print(f"{BRAND_TAGLINE} — Watching {', '.join(sorted(selected))} every {args.interval}s (Ctrl+C to stop)...")
        try:
            while True:
                run_scan(selected, deep_claude=args.deep_claude)
                time.sleep(args.interval)
        except KeyboardInterrupt:
            print("\nStopped.")
            return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
