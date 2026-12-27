"""Alert delivery: terminal cards, Discord webhooks, Slack webhooks, and JSONL logs.

Frontier Scout by imYash973.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable

from common import AlertEvent, BRAND_TAGLINE, PRODUCT_NAME, PROVIDER_LABELS, USER_AGENT
from storage import save_json, stage_updates


ANSI_RESET = "\033[0m"
ANSI_BOLD = "\033[1m"
ANSI_DIM = "\033[2m"
ANSI_COLORS = {
    "anthropic": "\033[38;5;209m",
    "openai": "\033[38;5;42m",
    "google": "\033[38;5;33m",
    "meta": "\033[38;5;27m",
    "open_weights": "\033[38;5;205m",
    "xai": "\033[38;5;250m",
    "moonshot": "\033[38;5;43m",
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
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            if attempt == 3 or exc.code not in (429, 500, 502, 503, 504):
                raise
            wait = exc.headers.get("Retry-After") if exc.headers else None
            time.sleep(min(float(wait), 30) if wait and re.fullmatch(r"[\d.]+", wait) else 2 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == 3:
                raise
            time.sleep(2 * (attempt + 1))
    raise AssertionError("unreachable")


MODEL_NAME = re.compile(r"claude|opus|sonnet|haiku|gpt|codex|gemini|gemma|veo|imagen|llama|muse|deepseek|qwen|grok|kimi|mistral", re.I)


def is_model_alert(ev: AlertEvent) -> bool:
    """Model finds, plus lab news that names a model. Routine build notices stay on the dashboard."""
    if ev.models:
        return True
    return ev.severity != "info" and any(MODEL_NAME.search(b) for b in ev.bullets)


def send_discord(webhook_url: str, events: Iterable[AlertEvent], on_sent: Callable[[int], None] | None = None) -> None:
    batch: list[dict] = []
    size = 0
    for ev in events:
        embed = ev.to_discord_embed()
        length = len(embed["title"]) + len(embed["description"]) + len(embed["footer"]["text"])
        if batch and (len(batch) == 10 or size + length > 5800):  # Discord allows 10 embeds and 6,000 characters
            _post_json(webhook_url, {"username": PRODUCT_NAME, "embeds": batch})
            if on_sent:
                on_sent(len(batch))
            batch, size = [], 0
        batch.append(embed)
        size += length
    if batch:
        _post_json(webhook_url, {"username": PRODUCT_NAME, "embeds": batch})
        if on_sent:
            on_sent(len(batch))


def send_slack(webhook_url: str, events: Iterable[AlertEvent], on_sent: Callable[[int], None] | None = None) -> None:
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
        if on_sent:
            on_sent(1)


def _deliver(name: str, url: str, send: Callable[[str, Iterable[AlertEvent], Callable[[int], None]], None], queue: Path) -> None:
    """Checkpoint each successful HTTP request so later failures retry only the remainder."""
    if not queue.exists():
        return
    rows = json.loads(queue.read_text(encoding="utf-8"))
    sent = 0

    def acknowledge(count: int) -> None:
        nonlocal sent
        if sent + count < len(rows):
            save_json(queue, rows[sent + count:])
        else:
            queue.unlink()
        sent += count

    try:
        send(url, (AlertEvent(**row) for row in rows), acknowledge)
    except Exception as exc:
        reason = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
        print(f"[warn] {name} delivery failed ({reason}). {len(rows) - sent} alert(s) waiting for the next run.")
    else:
        print(f"[{name.lower()}] Sent {sent} alert(s)")


def dispatch_alerts(events: list[AlertEvent], events_log: Path, quiet: bool = False,
                    notices: Iterable[AlertEvent] = (), *, checkpoint: dict[Path, Any] | None = None) -> None:
    """Commit the baseline, event log and both outboxes together before sending anything."""
    outgoing = [ev.to_dict() for ev in events if is_model_alert(ev)] + [ev.to_dict() for ev in notices]
    channels = []
    for name, send in (("Discord", send_discord), ("Slack", send_slack)):
        url = os.environ.get(f"{name.upper()}_WEBHOOK_URL", "").strip()
        if url:
            channels.append((name, url, send, events_log.with_name(f"undelivered_{name.lower()}.json")))

    with stage_updates(events_log.parent) as stage:
        for path, data in (checkpoint or {}).items():
            save_json(stage / path.name, data)
        if events or not events_log.exists():
            log = stage / events_log.name
            if events_log.exists():
                shutil.copyfile(events_log, log)
            with log.open("a", encoding="utf-8") as fh:
                for ev in events:
                    fh.write(json.dumps(ev.to_dict()) + "\n")
        if outgoing:
            for _, _, _, queue in channels:
                waiting = json.loads(queue.read_text(encoding="utf-8")) if queue.exists() else []
                save_json(stage / queue.name, waiting + outgoing)

    if not quiet:
        for ev in events:
            print()
            print(format_terminal_card(ev))
    for channel in channels:
        _deliver(*channel)
