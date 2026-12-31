"""Generates standalone LuminaBench-style shareable X/Discord alert cards branded 'Frontier Scout by imYash973'."""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any

from common import EVIDENCE, BRAND_NAME, BRAND_TAGLINE, PRODUCT_NAME, PROVIDER_HEX, PROVIDER_SVGS, brand_handle_html, brand_logo_html


def _format_inline_md(text: str) -> str:
    """Safely render **bold** and `code` tokens inside bullet text."""
    escaped = html.escape(text)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    return escaped


def _format_subtitle(sub: str, url: str | None) -> str:
    parts = [p.strip() for p in sub.split("·")]
    rendered: list[str] = []
    for i, part in enumerate(parts):
        if "→" in part:
            left, right = [x.strip().strip("`") for x in part.split("→", 1)]
            rendered.append(
                f'<span class="ver-pill">{html.escape(left)}</span>'
                f'<span class="arrow">→</span>'
                f'<span class="ver-pill ver-new">{html.escape(right)}</span>'
            )
        elif i == len(parts) - 1 and url:
            rendered.append(
                f'<a class="src-link" href="{html.escape(url)}" target="_blank">{html.escape(part.strip("`"))}</a>'
            )
        else:
            rendered.append(f'<span class="ver-pill">{html.escape(part.strip("`"))}</span>')
    return ' <span class="dot">·</span> '.join(rendered)


def render_alert_card_html(event: dict[str, Any], out_path: Path) -> Path:
    provider = event.get("provider", "anthropic")
    evidence = EVIDENCE.get(event.get("stage"))
    accent = evidence.hex if evidence else PROVIDER_HEX.get(provider, "#d97757")
    rel_logo = "../assets/logo.png" if out_path.parent.name == "cards" else "assets/logo.png"
    logo_svg = PROVIDER_SVGS.get(provider, brand_logo_html(38, "10px", rel_src=rel_logo))
    brand_avatar = brand_logo_html(26, "50%", rel_src=rel_logo)
    title = html.escape(event.get("title", "New Frontier Model Detected"))
    subtitle_html = _format_subtitle(event.get("subtitle", ""), event.get("url"))

    bullets_html = "".join(
        f'<li><span class="bul">•</span><span>{_format_inline_md(b)}</span></li>'
        for b in event.get("bullets", [])[:8]
    )

    models = event.get("models", [])
    models_html = ""
    if models:
        pills = "".join(f'<span class="pill pill-model">{html.escape(m)}</span>' for m in models[:12])
        if len(models) > 12:
            pills += f'<span class="pill">+{len(models) - 12} more</span>'
        models_html = f'<div class="meta-row"><span class="meta-label">Models:</span><div class="pills">{pills}</div></div>'

    flags = event.get("flags", [])
    flags_html = ""
    if flags:
        pills = "".join(f'<span class="pill pill-flag">{html.escape(f)}</span>' for f in flags[:10])
        flags_html = f'<div class="meta-row"><span class="meta-label">Flags &amp; Docs:</span><div class="pills">{pills}</div></div>'

    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{title} — {BRAND_TAGLINE}</title>
<style>
  * {{ box-sizing: border-box; }}
  html, body {{
    margin: 0;
    padding: 0;
    font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", sans-serif);
    background: transparent;
  }}
  .card {{
    background: #1a1d24;
    color: #eef1f6;
    border: 1px solid #2b3140;
    border-left: 5px solid {accent};
    border-radius: 12px;
    padding: 22px 24px 18px;
    max-width: 760px;
    box-shadow: 0 14px 36px rgba(0, 0, 0, 0.38);
  }}
  .head {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 16px;
  }}
  h1 {{
    margin: 0 0 10px;
    font-size: 22px;
    font-weight: 750;
    letter-spacing: -0.02em;
    color: #ffffff;
  }}
  .sub-row {{
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 7px;
    font-size: 13px;
  }}
  .ver-pill {{
    background: #252a36;
    border: 1px solid #353d50;
    color: #cbd5e1;
    padding: 2px 8px;
    border-radius: 6px;
    font-family: var(--font-mono, ui-monospace, SFMono-Regular, Menlo, monospace);
    font-size: 12px;
  }}
  .ver-new {{
    background: rgba(217, 119, 87, 0.16);
    border-color: {accent};
    color: #ffd5c6;
    font-weight: 600;
  }}
  .arrow {{ color: #94a3b8; font-weight: 700; }}
  .dot {{ color: #64748b; }}
  .src-link {{ color: #60a5fa; text-decoration: none; font-weight: 500; }}
  .logo {{
    color: #f1f5f9;
    opacity: 0.95;
    flex-shrink: 0;
    padding-top: 2px;
  }}
  .divider {{
    height: 1px;
    background: #2b3140;
    margin: 16px 0;
  }}
  ul {{
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 11px;
  }}
  li {{
    display: flex;
    align-items: flex-start;
    gap: 9px;
    font-size: 14.5px;
    line-height: 1.5;
    color: #dce2ec;
  }}
  li strong {{ color: #ffffff; }}
  .bul {{ color: {accent}; font-weight: 900; line-height: 1.4; }}
  code {{
    font-family: var(--font-mono, ui-monospace, SFMono-Regular, Menlo, monospace);
    font-size: 12.5px;
    background: #252b38;
    border: 1px solid #343c4e;
    color: #f8fafc;
    padding: 1px 6px;
    border-radius: 5px;
    white-space: nowrap;
  }}
  .meta-block {{
    margin-top: 16px;
    padding-top: 14px;
    border-top: 1px solid #2b3140;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }}
  .meta-row {{
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 6px;
    font-size: 12.5px;
  }}
  .meta-label {{
    color: #94a3b8;
    font-weight: 600;
    margin-right: 2px;
  }}
  .pills {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }}
  .pill {{
    font-family: var(--font-mono, ui-monospace, Menlo, monospace);
    font-size: 11.5px;
    background: #252b38;
    border: 1px solid #353e52;
    color: #e2e8f0;
    padding: 2px 8px;
    border-radius: 6px;
  }}
  .pill-model {{
    border-color: {accent};
    background: rgba(217, 119, 87, 0.14);
    color: #ffdfd3;
    font-weight: 600;
  }}
  .footer {{
    margin-top: 16px;
    padding-top: 12px;
    border-top: 1px solid #262c3a;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    font-size: 12.5px;
    color: #94a3b8;
  }}
  .brand {{
    display: inline-flex;
    align-items: center;
    gap: 8px;
    font-weight: 700;
    color: #f8fafc;
    letter-spacing: -0.01em;
  }}
  .brand-icon {{
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 24px;
    height: 24px;
    border-radius: 7px;
    background: linear-gradient(135deg, {accent}, #6366f1);
    color: #ffffff;
  }}
  .ts {{
    font-family: var(--font-mono, ui-monospace, Menlo, monospace);
    font-size: 11.5px;
    color: #64748b;
  }}
</style>
</head>
<body>
  <article class="card">
    <div class="head">
      <div>
        {f'<strong style="color:{accent}">{evidence.label}</strong>' if evidence else ''}
        <h1>{title}</h1>
        <div class="sub-row">{subtitle_html}</div>
      </div>
      <div class="logo">{logo_svg}</div>
    </div>

    <div class="divider"></div>
    <ul>{bullets_html}</ul>

    <div class="meta-block">
      {models_html}
      {flags_html}
    </div>

    <div class="footer">
      <span class="brand">
        {brand_avatar}
        <span>{PRODUCT_NAME} by {BRAND_NAME}</span>
        <span class="dot">·</span>
        {brand_handle_html("13px")}
      </span>
      <span class="ts">{html.escape(event.get("detected_at", ""))}</span>
    </div>
  </article>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")
    return out_path
