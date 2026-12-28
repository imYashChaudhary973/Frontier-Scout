"""Warns when a check keeps failing, so a quiet channel means "nothing new" and not "broken".

One failed read is normal: it is retried on the next scan. A check that fails WARN_AFTER scans in a row
is reported once, and once more when it works again. Whole-scan crashes are reported by track.yml.

Frontier Scout by imYash973.
"""

from __future__ import annotations

from typing import Any

from common import AlertEvent, PRODUCT_NAME, utc_now_iso
from official import SOURCES

WARN_AFTER = 3
MAX_LISTED = 10

FEED_LABELS = {
    "anthropic/claude_code_latest": "Claude Code latest version",
    "anthropic/claude_code_stable": "Claude Code stable version",
    "anthropic/claude_code_npm_tags": "Claude Code npm tags",
    "anthropic/claude_code_staged": "Claude Code staged builds",
    "anthropic/sitemap_urls": "Anthropic news pages",
    "google/deepmind_rss": "Google DeepMind blog",
    "google/gemini_rss": "Gemini blog",
    "meta/repos": "Meta Llama GitHub repos",
}
GROUP_LABELS = {
    "anthropic": "Anthropic feeds", "google": "Google blogs", "meta": "Meta Llama GitHub repos",
    "huggingface": "Hugging Face", "openrouter": "OpenRouter catalog", "litellm": "LiteLLM catalog",
    "vertex_quotas": "Vertex AI quotas (ModelPulse)",
}


def _feed_label(group: str, key: str) -> str:
    if group == "huggingface":
        return f"Hugging Face: {key}"
    return FEED_LABELS.get(f"{group}/{key}") or GROUP_LABELS[group]


def failing_checks(snapshot: dict[str, Any], ledger: dict[str, Any], crashed: dict[str, str]) -> dict[str, tuple[str, str]]:
    """Every check that failed in this scan, as {key: (label, error)}. `crashed` holds feed groups that raised."""
    out: dict[str, tuple[str, str]] = {}
    for src in SOURCES:
        health = ledger.get("sources", {}).get(src.id, {}).get("health", {})
        if not health.get("ok", True):
            out[src.id] = (src.label, health["error"])
    for url, error in ledger.get("announcement_errors", {}).items():
        out[f"announcements/{url}"] = (f"Announcement check: {url}", error)
    for group, label in GROUP_LABELS.items():
        if group in crashed:
            out[group] = (label, crashed[group])
            continue
        for key, error in snapshot.get(group, {}).get("feed_errors", {}).items():
            out[f"{group}/{key}"] = (_feed_label(group, key), error)
    return out


def _notice(title: str, subtitle: str, lines: list[str]) -> AlertEvent:
    if len(lines) > MAX_LISTED:
        lines = lines[:MAX_LISTED] + [f"and {len(lines) - MAX_LISTED} more"]
    return AlertEvent(provider="tracker", source="tracker_health", title=title, subtitle=subtitle, bullets=lines)


def track_failures(prev: dict[str, Any], failing: dict[str, tuple[str, str]]) -> tuple[dict[str, Any], list[AlertEvent]]:
    """Count failures in a row. Returns the new state, plus messages for checks that just broke or just recovered."""
    state: dict[str, Any] = {}
    broke = []
    for key, (label, error) in failing.items():
        old = prev.get(key, {})
        entry = {"label": label, "error": error[:200], "count": old.get("count", 0) + 1,
                 "since": old.get("since") or utc_now_iso(), "warned": old.get("warned", False)}
        if entry["count"] >= WARN_AFTER and not entry["warned"]:
            entry["warned"] = True
            broke.append(f"**{label}:** failed {entry['count']} scans in a row. {entry['error']}")
        state[key] = entry
    # A crashed collector provides no evidence about its individual feeds.
    # Preserve their counters until the checks actually run again.
    for key, old in prev.items():
        group, sep, _ = key.partition("/")
        if sep and group in failing and group in GROUP_LABELS:
            state.setdefault(key, old)
        elif key in GROUP_LABELS and old["warned"] and any(k.startswith(key + "/") for k in failing):
            # The collector returned, but it still cannot read every feed.
            state.setdefault(key, old)
    fixed = [f"**{old['label']}**" for key, old in prev.items() if old["warned"] and key not in state]

    notices = []
    if broke:
        notices.append(_notice(f"⚠️ {PRODUCT_NAME} has a problem",
                               "New models from these sources could show up late or be missed. It keeps retrying every scan.", broke))
    if fixed:
        notices.append(_notice(f"✅ {PRODUCT_NAME}: working again", "These checks have recovered.", fixed))
    return state, notices
