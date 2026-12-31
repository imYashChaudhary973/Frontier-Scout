"""Shared branding, alert model, SVG marks, and HTTP utilities.

Frontier Scout by imYash973.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

PRODUCT_NAME = "Frontier Scout"
BRAND_NAME = "imYash973"
BRAND_HANDLE = "@imYash973"
BRAND_URL = "https://x.com/imYash973"
BRAND_TAGLINE = f"{PRODUCT_NAME} by {BRAND_HANDLE}"
BRAND_LOGO_PATH = Path(__file__).resolve().parent / "assets" / "logo.png"
USER_AGENT = "frontier-scout/3.0"

PROVIDER_COLORS = {
    "anthropic": 0xD97757,    # Anthropic warm terracotta orange
    "openai": 0x10A37F,       # OpenAI emerald
    "google": 0x4285F4,       # Google blue
    "meta": 0x0668E1,         # Meta blue
    "open_weights": 0xEC4899, # Frontier open weights (DeepSeek/Qwen/Mistral)
    "xai": 0x9CA3AF,          # xAI grey
    "moonshot": 0x2DD4BF,     # Moonshot teal
    "openrouter": 0x8B5CF6,   # Cross-lab purple
    "litellm": 0xF59E0B,      # Registry amber
    "tracker": 0xFACC15,      # Warnings about the tracker itself
}

PROVIDER_HEX = {k: f"#{v:06x}" for k, v in PROVIDER_COLORS.items()}

PROVIDER_LABELS = {
    "anthropic": "Anthropic (Claude)",
    "openai": "OpenAI (GPT / Codex)",
    "google": "Google (Gemini / Gemma)",
    "meta": "Meta (Llama / Muse)",
    "open_weights": "Frontier Open Weights",
    "xai": "xAI (Grok)",
    "moonshot": "Moonshot (Kimi)",
    "openrouter": "OpenRouter Multi-Lab",
    "litellm": "LiteLLM Registry",
    "tracker": "Tracker health",
}

FALLBACK_LOGO_SVG = (
    '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" '
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<circle cx="12" cy="12" r="9"/>'
    '<circle cx="12" cy="12" r="3"/>'
    '<path d="M12 3v6M12 15v6M3 12h6M15 12h6M5.6 5.6l4.2 4.2M14.2 14.2l4.2 4.2M18.4 5.6l-4.2 4.2M9.8 14.2l-4.2 4.2"/>'
    "</svg>"
)

PROVIDER_SVGS = {
    "anthropic": (
        '<svg viewBox="0 0 48 48" width="42" height="42" fill="currentColor" aria-label="Anthropic">'
        '<path d="M29.4 9h-5.6L35.2 39h5.6L29.4 9zm-11.2 0h-5.8L1 39h5.7l2.4-6.6h12.2l2.4 6.6h5.7L18.2 9zm-7.1 18.2 4.1-11.4 4.1 11.4h-8.2z"/>'
        "</svg>"
    ),
    "openai": (
        '<svg viewBox="0 0 24 24" width="38" height="38" fill="none" stroke="currentColor" stroke-width="1.8" aria-label="OpenAI">'
        '<circle cx="12" cy="12" r="9"/><path d="M8.5 9.5a3.5 3.5 0 0 1 7 0c0 2.5-3.5 2.5-3.5 5M12 17.5h.01"/>'
        "</svg>"
    ),
    "google": (
        '<svg viewBox="0 0 24 24" width="38" height="38" fill="currentColor" aria-label="Google Gemini">'
        '<path d="M12 2c.7 5.2 4.8 9.3 10 10-5.2.7-9.3 4.8-10 10-.7-5.2-4.8-9.3-10-10 5.2-.7 9.3-4.8 10-10z"/>'
        "</svg>"
    ),
    "meta": (
        '<svg viewBox="0 0 24 24" width="38" height="38" fill="none" stroke="currentColor" stroke-width="2" aria-label="Meta">'
        '<path d="M3 14c0-4 2.2-7 4.8-7 2.2 0 3.7 2 4.2 3.3.5-1.3 2-3.3 4.2-3.3 2.6 0 4.8 3 4.8 7 0 2.4-1.3 4-3.1 4-1.9 0-3.2-1.4-5.9-5.7C9.3 16.6 8 18 6.1 18 4.3 18 3 16.4 3 14z"/>'
        "</svg>"
    ),
    "open_weights": (
        '<svg viewBox="0 0 24 24" width="38" height="38" fill="none" stroke="currentColor" stroke-width="2" aria-label="Open Weights">'
        '<path d="M12 2L3 7l9 5 9-5-9-5zM3 17l9 5 9-5M3 12l9 5 9-5"/>'
        "</svg>"
    ),
}


def brand_logo_html(size: int = 26, radius: str = "50%", rel_src: Optional[str] = None) -> str:
    """Return an <img> tag pointing to the brand logo (portable relative path when rel_src is given)."""
    if BRAND_LOGO_PATH.exists():
        src = rel_src if rel_src else BRAND_LOGO_PATH.as_posix()
        return (
            f'<img src="{src}" alt="{BRAND_NAME}" '
            f'style="width:{size}px;height:{size}px;border-radius:{radius};'
            f'object-fit:cover;display:block;flex-shrink:0;border:1px solid rgba(255,255,255,0.18);" />'
        )
    return FALLBACK_LOGO_SVG


def brand_handle_html(font_size: str = "13px") -> str:
    """Render the Twitter/X handle in crisp monospace style matching @aitrackerbot."""
    return (
        f'<a href="{BRAND_URL}" target="_blank" '
        f'style="font-family:\'JetBrains Mono\',\'SF Mono\',\'IBM Plex Mono\',ui-monospace,Menlo,monospace;'
        f'font-size:{font_size};font-weight:500;letter-spacing:0.015em;color:#cfd4dc;'
        f'text-decoration:none;">{BRAND_HANDLE}</a>'
    )


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_stealth_or_preview(model_id: str) -> bool:
    low = model_id.lower()
    return low.startswith("~") or bool(
        re.search(r"(?:stealth|mystery|codename|preview|nightly|alpha|beta|experimental|unreleased|exp-\d)", low)
    )


def http_get(url: str, timeout: int = 20, headers: Optional[dict[str, str]] = None) -> tuple[int, bytes]:
    req_headers = {"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, application/xml, */*"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            if attempt == 2 or exc.code not in (429, 500, 502, 503, 504):
                return exc.code, exc.read() if exc.fp else b""
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == 2:
                raise
        time.sleep(2 * (attempt + 1))
    raise AssertionError("unreachable")


def http_get_json(url: str, timeout: int = 20, headers: Optional[dict[str, str]] = None) -> tuple[int, Any]:
    status, data = http_get(url, timeout=timeout, headers=headers)
    if status != 200 or not data:
        return status, None
    return status, json.loads(data.decode("utf-8", errors="replace"))


def http_get_paged(url: str, timeout: int = 40, max_pages: int = 10) -> list[Any]:
    """Follow `Link: rel="next"` headers and return every row, or raise if any page fails."""
    rows: list[Any] = []
    for _ in range(max_pages):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            rows.extend(json.loads(resp.read()))
            nxt = re.search(r'<([^>]+)>;\s*rel="next"', resp.headers.get("Link") or "")
        if not nxt:
            return rows
        url = nxt.group(1)
    raise RuntimeError(f"More than {max_pages} pages at {url}")


def http_get_text(url: str, timeout: int = 20, headers: Optional[dict[str, str]] = None) -> tuple[int, str]:
    status, data = http_get(url, timeout=timeout, headers=headers)
    if status != 200:
        return status, ""
    return status, data.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class Evidence:
    label: str
    color: int

    @property
    def hex(self) -> str:
        return f"#{self.color:06x}"


EVIDENCE = {
    "early": Evidence("🟡 Early signal", 0xFACC15),
    "official": Evidence("🟠 Official discovery", 0xFB923C),
    "released": Evidence("🟢 Confirmed release", 0x4ADE80),
}


@dataclass
class AlertEvent:
    """Normalized alert emitted whenever a new release, staged build, stealth model, or doc appears."""

    provider: str
    source: str
    title: str
    subtitle: str
    bullets: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    url: Optional[str] = None
    severity: str = "info"  # info | high | critical
    detected_at: str = field(default_factory=utc_now_iso)
    stage: str = ""

    @property
    def display_title(self) -> str:
        evidence = EVIDENCE.get(self.stage)
        return f"{evidence.label} · {self.title}" if evidence else self.title

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_discord_embed(self) -> dict[str, Any]:
        lines: list[str] = []
        if self.subtitle:
            lines.append(self.subtitle)
            lines.append("")
        for b in self.bullets[:12]:
            lines.append(f"• {b}")
        if self.models:
            pills = ", ".join(f"`{m}`" for m in self.models[:20])
            if len(self.models) > 20:
                pills += f" (+{len(self.models) - 20} more)"
            lines.append(f"\n**Models:** {pills}")
        if self.flags:
            pills = ", ".join(f"`{f}`" for f in self.flags[:15])
            lines.append(f"**Flags & Bundles:** {pills}")

        embed: dict[str, Any] = {
            "title": self.display_title,
            "description": "\n".join(lines)[:4000],
            "color": EVIDENCE[self.stage].color if self.stage in EVIDENCE else PROVIDER_COLORS.get(self.provider, 0x5865F2),
            "timestamp": self.detected_at,
            "footer": {
                "text": f"{BRAND_TAGLINE} • {PROVIDER_LABELS.get(self.provider, self.provider)}"
            },
        }
        if self.url:
            embed["url"] = self.url
        return embed
