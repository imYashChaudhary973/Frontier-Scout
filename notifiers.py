"""Alert delivery: imYash973 terminal cards, Discord webhooks, Slack webhooks, and JSONL logs.

Tracker by imYash973.
"""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path
from typing import Iterable

from common import AlertEvent, BRAND_TAGLINE, PROVIDER_LABELS, USER_AGENT


ANSI_RESET = "\033[0m"
ANSI_BOLD = "\033[1m"
ANSI_DIM = "\033[2m"
ANSI_COLORS = {
    "anthropic": "\033[38;5;209m",
    "openai": "\033[38;5;42m",
    "google": "\033[38;5;33m",
    "meta": "\033[38;5;27m",
    "open_weights": "\033[38;5;205m",
    "openrouter": "\033[38;5;135m",
    "litellm": "\033[38;5;214m",
}


def format_terminal_card(event: AlertEvent, use_color: bool = True) -> str:
    c = ANSI_COLORS.get(event.provider, "\033[37m") if use_color else ""
    b = ANSI_BOLD if use_color else ""
    d = ANSI_DIM if use_color else ""
    r = ANSI_RESET if use_color else ""
    bar = f"{c}▌{r}"

    lines = [
        f"{bar} {b}{event.title}{r}  {d}[{PROVIDER_LABELS.get(event.provider, event.provider)}]{r}",
    ]
    if event.subtitle:
        lines.append(f"{bar} {d}{event.subtitle}{r}")
    lines.append(f"{bar} {'─' * 68}")
    for bullet in event.bullets:
        clean = bullet.replace("**", "")
        lines.append(f"{bar} • {clean}")
    if event.models:
        shown = ", ".join(event.models[:16])
        if len(event.models) > 16:
            shown += f" (+{len(event.models) - 16} more)"
        lines.append(f"{bar} {d}Models:{r} {shown}")
    if event.flags:
        lines.append(f"{bar} {d}Flags & Docs:{r} {', '.join(event.flags[:12])}")
    if event.url:
        lines.append(f"{bar} {d}Source:{r} {event.url}")
    lines.append(f"{bar} {d}{BRAND_TAGLINE} · {event.detected_at} · {event.severity.upper()}{r}")
    return "\n".join(lines)


def _post_json(url: str, payload: dict) -> tuple[int, str]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def send_discord(webhook_url: str, events: Iterable[AlertEvent]) -> None:
    batch: list[dict] = []
    for ev in events:
        batch.append(ev.to_discord_embed())
        if len(batch) == 10:
            _post_json(webhook_url, {"username": "imYash973 AI Tracker", "embeds": batch})
            batch = []
    if batch:
        _post_json(webhook_url, {"username": "imYash973 AI Tracker", "embeds": batch})


def send_slack(webhook_url: str, events: Iterable[AlertEvent]) -> None:
    for ev in events:
        lines = [f"*{ev.title}* ({PROVIDER_LABELS.get(ev.provider, ev.provider)})"]
        if ev.subtitle:
            lines.append(ev.subtitle)
        for bullet in ev.bullets[:8]:
            lines.append(f"• {bullet.replace('**', '*')}")
        if ev.models:
            lines.append("Models: " + ", ".join(f"`{m}`" for m in ev.models[:15]))
        if ev.url:
            lines.append(f"<{ev.url}|View source>")
        lines.append(f"_{BRAND_TAGLINE}_")
        _post_json(webhook_url, {"text": "\n".join(lines)})


def dispatch_alerts(events: list[AlertEvent], events_log: Path, quiet: bool = False) -> None:
    if not events:
        return

    events_log.parent.mkdir(parents=True, exist_ok=True)
    with events_log.open("a", encoding="utf-8") as fh:
        for ev in events:
            fh.write(json.dumps(ev.to_dict()) + "\n")

    if not quiet:
        for ev in events:
            print()
            print(format_terminal_card(ev))

    discord_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if discord_url:
        try:
            send_discord(discord_url, events)
        except Exception as exc:
            print(f"[warn] Discord webhook delivery failed: {exc}")

    slack_url = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
    if slack_url:
        try:
            send_slack(slack_url, events)
        except Exception as exc:
            print(f"[warn] Slack webhook delivery failed: {exc}")
