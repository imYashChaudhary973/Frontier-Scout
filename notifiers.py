"""Alert delivery: terminal cards, Discord webhooks, Slack webhooks, and JSONL logs.

Frontier Scout by imYash973.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from functools import partial
from pathlib import Path
from typing import Any, Callable, Iterable

from common import AlertEvent, BRAND_TAGLINE, PRODUCT_NAME, PROVIDER_LABELS, USER_AGENT
from storage import save_json, stage_log, stage_updates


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
        f"{bar} {b}{event.display_title}{r}  {d}[{PROVIDER_LABELS.get(event.provider, event.provider)}]{r}",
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
            exc.close()
            time.sleep(min(float(wait), 30) if wait and re.fullmatch(r"[\d.]+", wait) else 2 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == 3:
                raise
            time.sleep(2 * (attempt + 1))
    raise AssertionError("unreachable")


MODEL_NAME = re.compile(r"claude|opus|sonnet|haiku|gpt|codex|gemini|gemma|veo|imagen|lyria|nano[ -]banana|llama|muse|deepseek|qwen|grok|kimi|mistral", re.I)


def is_model_alert(ev: AlertEvent) -> bool:
    """Model finds, plus lab news that names a model. Routine build notices stay on the dashboard."""
    if ev.models:
        return True
    return ev.severity != "info" and any(MODEL_NAME.search(b) for b in ev.bullets)


# Isolate payload errors. Authentication, throttling and server failures
# affect the endpoint itself and must leave the outstanding queue intact.
PAYLOAD_ERRORS = {400, 413, 422}


BatchHook = Callable[[int], None]
Claim = Callable[[Path, int, list[dict]], None]


class CheckpointError(RuntimeError):
    """No webhook may run until the hosted runner has persisted this batch."""


def _post_batch(url: str, batch: list, payload: Callable, on_sent: BatchHook | None,
                before_send: BatchHook | None) -> None:
    """One claim per request, splitting rejected payloads to isolate a bad alert."""
    if before_send:
        before_send(len(batch))
    try:
        _post_json(url, payload(batch))
    except urllib.error.HTTPError as exc:
        if exc.code not in PAYLOAD_ERRORS or len(batch) == 1:
            raise
        exc.close()
        middle = len(batch) // 2
        _post_batch(url, batch[:middle], payload, on_sent, before_send)
        _post_batch(url, batch[middle:], payload, on_sent, before_send)
    else:
        if on_sent:
            on_sent(len(batch))


def send_discord(webhook_url: str, events: Iterable[AlertEvent], on_sent: BatchHook | None = None,
                 before_send: BatchHook | None = None) -> None:
    def payload(embeds: list[dict]) -> dict:
        return {"username": PRODUCT_NAME, "embeds": embeds}

    batch: list[dict] = []
    size = 0
    for ev in events:
        embed = ev.to_discord_embed()
        length = len(embed["title"]) + len(embed["description"]) + len(embed["footer"]["text"])
        if batch and (len(batch) == 10 or size + length > 5800):  # Discord allows 10 embeds and 6,000 characters
            _post_batch(webhook_url, batch, payload, on_sent, before_send)
            batch, size = [], 0
        batch.append(embed)
        size += length
    if batch:
        _post_batch(webhook_url, batch, payload, on_sent, before_send)


def send_slack(webhook_url: str, events: Iterable[AlertEvent], on_sent: BatchHook | None = None,
               before_send: BatchHook | None = None, *, batch_size: int = 1) -> None:
    def payload(messages: list[str]) -> dict:
        return {"text": "\n\n".join(messages)}

    batch: list[str] = []
    size = 0
    for ev in events:
        lines = [f"*{ev.display_title}* ({PROVIDER_LABELS.get(ev.provider, ev.provider)})"]
        if ev.subtitle:
            lines.append(ev.subtitle)
        for bullet in ev.bullets:
            lines.append(f"• {bullet.replace('**', '*')}")
        if ev.models:
            lines.append("Models: " + ", ".join(f"`{m}`" for m in ev.models[:15]))
        if ev.url:
            lines.append(f"<{ev.url}|View source>")
        lines.append(f"_{BRAND_TAGLINE}_")
        message = "\n".join(lines)
        if batch and (len(batch) >= batch_size or size + len(message) > 3800):
            _post_batch(webhook_url, batch, payload, on_sent, before_send)
            batch, size = [], 0
        batch.append(message)
        size += len(message) + 2
    if batch:
        _post_batch(webhook_url, batch, payload, on_sent, before_send)


def _waiting(queue: Path) -> list[dict]:
    if not queue.exists():
        return []
    cursor = queue.with_suffix(".offset")
    first = int(cursor.read_text()) if cursor.exists() else 0
    return json.loads(queue.read_text(encoding="utf-8"))[first:]


def _deliver(name: str, url: str, send: Callable, queue: Path, claim: Claim | None = None) -> None:
    """Persist only the acknowledged position after each request, even for large backlogs."""
    if not queue.exists():
        return
    rows = json.loads(queue.read_text(encoding="utf-8"))
    cursor = queue.with_suffix(".offset")
    first = int(cursor.read_text()) if cursor.exists() else 0
    if first == len(rows):
        queue.unlink()
        cursor.unlink(missing_ok=True)
        return
    # On hosted runners each POST needs its own Git push. Group backlogs,
    # keeping one-off alerts and pairs individually addressable.
    if claim and send is send_slack and len(rows) - first > 2:
        send = partial(send_slack, batch_size=10)
    position = first
    rejected = 0

    def before_send(count: int) -> None:
        if claim:
            try:
                claim(queue, position, rows[position:position + count])
            except Exception as exc:
                raise CheckpointError("Could not persist delivery state before sending") from exc

    def acknowledge(count: int) -> None:
        nonlocal position
        position += count
        if position == len(rows):
            queue.unlink()
            cursor.unlink(missing_ok=True)
        else:
            save_json(cursor, position)

    while position < len(rows):
        try:
            send(url, (AlertEvent(**rows[i]) for i in range(position, len(rows))), acknowledge, before_send)
        except CheckpointError:
            raise
        except Exception as exc:
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
            if isinstance(exc, urllib.error.HTTPError) and exc.code in PAYLOAD_ERRORS:
                path = queue.with_name(f"rejected_{name.lower()}.jsonl")
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"status": exc.code, "event": rows[position]}) + "\n")
                print(f"[warn] {name} rejected one alert (HTTP {exc.code}). Saved in {path.name}.")
                rejected += 1
                acknowledge(1)
                continue
            reason = f"HTTP {exc.code}" if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
            print(f"[warn] {name} delivery failed ({reason}). {len(rows) - position} alert(s) waiting for the next run.")
            return
    print(f"[{name.lower()}] Sent {position - first - rejected} alert(s)")


def _channels(events_log: Path) -> list[tuple[str, str, Callable, Path]]:
    channels = []
    for name, send in (("Discord", send_discord), ("Slack", send_slack)):
        url = os.environ.get(f"{name.upper()}_WEBHOOK_URL", "").strip()
        if url:
            channels.append((name, url, send, events_log.with_name(f"undelivered_{name.lower()}.json")))
    return channels


def deliver_pending(events_log: Path, claim: Claim | None = None) -> None:
    for channel in _channels(events_log):
        _deliver(*channel, claim=claim)


def dispatch_alerts(events: list[AlertEvent], events_log: Path, quiet: bool = False,
                    notices: Iterable[AlertEvent] = (), *, checkpoint: dict[Path, Any] | None = None,
                    queue_only: bool = False) -> None:
    """Commit the baseline, event log and both outboxes together before sending anything."""
    outgoing = [ev.to_dict() for ev in events if is_model_alert(ev)] + [ev.to_dict() for ev in notices]
    with stage_updates(events_log.parent) as stage:
        for path, data in (checkpoint or {}).items():
            save_json(stage / path.name, data)
        if events or not events_log.exists():
            stage_log(stage, events_log, (ev.to_dict() for ev in events))
        if outgoing:
            for _, _, _, queue in _channels(events_log):
                save_json(stage / queue.name, _waiting(queue) + outgoing)
                cursor = queue.with_suffix(".offset")
                if cursor.exists():
                    save_json(stage / cursor.name, 0)

    if not quiet:
        for ev in events:
            print()
            print(format_terminal_card(ev))
    if not queue_only:
        deliver_pending(events_log)
