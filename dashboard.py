"""Generates a LuminaBench-inspired Mission Control HTML Dashboard — Frontier Scout by imYash973."""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any

from official import SOURCES
from internal_signals import BUILD_LIMIT, signal_groups
from common import EVIDENCE, BRAND_NAME, BRAND_TAGLINE, PRODUCT_NAME, PROVIDER_HEX, PROVIDER_LABELS, PROVIDER_SVGS, brand_handle_html, brand_logo_html



def _esc(val: Any) -> str:
    return html.escape(str(val or ""))


def _inline_md(text: str) -> str:
    s = html.escape(str(text or ""))
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    return s


def _pills(items: list[str], limit: int = 12, highlight_tokens: tuple[str, ...] = ("5-6", "5.6")) -> str:
    shown = items[:limit]
    out = []
    for x in shown:
        low = x.lower()
        is_hi = any(tok in low for tok in highlight_tokens)
        cls = "pill pill-hi" if is_hi else "pill"
        out.append(f'<span class="{cls}">{_esc(x)}</span>')
    if len(items) > limit:
        out.append(f'<span class="pill pill-muted">+{len(items) - limit} more</span>')
    return "".join(out)


def _internal_signals(ledger: dict[str, Any]) -> str:
    groups = signal_groups(ledger)
    rows = []
    for group in groups:
        sources = group["sources"]
        builds = sum(map(len, sources.values()))
        labels, excerpts = [], []
        current = 0
        for sid, versions in sources.items():
            state = ledger["sources"][sid]
            health = state["health"]
            label = _esc(health.get("label", sid))
            latest = health.get("version")
            current += latest in versions
            names = ", ".join(_esc(v) for v in reversed(versions))
            marker = " · latest included" if latest in versions else ""
            labels.append(f"<div>{label} <code>{names}</code>{marker}</div>")
            for version, records in reversed(versions.items()):
                for raw, snippet in records:
                    excerpts.append(f'<div class="kv">{label} {_esc(version)}</div>'
                                    f'<code>{_esc(raw)}</code><pre>{_esc(snippet)}</pre>')
        count = len(sources)
        badge = f'<strong>{count} apps</strong>' if count > 1 else "1 app"
        recency = f"Latest in {current} of {count}" if current else "Earlier builds only"
        rows.append(f"""
          <tr data-provider="{_esc(group['provider'])}" data-unannounced="false">
            <td><code>{_esc(group['part'])}</code><div class="kv">{_esc(group['kind'])}</div>
              <details><summary>Inspect text</summary>{''.join(excerpts)}</details>
            </td>
            <td>{badge} · {builds} build{'s' if builds != 1 else ''}<div class="kv">{recency}</div></td>
            <td>{''.join(labels)}</td>
          </tr>""")
    repeated = sum(len(g["sources"]) > 1 for g in groups)
    body = "".join(rows) or '<tr><td colspan="3">No ambiguous strings recorded.</td></tr>'
    return f"""
    <details id="internal-signals">
      <summary>🔵 Internal signals <span>{len(groups)} fragments · {repeated} across multiple apps</span></summary>
      <p class="kv">These possible splits come from compiled text. Repetition does not confirm a model or a launch.
      Each app retains up to {BUILD_LIMIT} distinct scanned builds. These observations stay off Discord and Slack.</p>
      <div class="table-wrap"><table class="filterable">
        <thead><tr><th>Possible reading</th><th>Seen in</th><th>App and build versions</th></tr></thead>
        <tbody>{body}</tbody>
      </table></div>
    </details>"""


def render_dashboard(snapshot: dict[str, Any], ledger: dict[str, Any], recent_events: list[dict[str, Any]],
                     out_path: Path, *, total_events: int | None = None) -> None:
    anth = snapshot.get("anthropic", {})
    goog = snapshot.get("google", {})
    meta = snapshot.get("meta", {})
    hf = snapshot.get("huggingface", {})
    orr = snapshot.get("openrouter", {})
    lml = snapshot.get("litellm", {})
    quotas = snapshot.get("vertex_quotas", {})
    updated_at = snapshot.get("updated_at", "never")

    labels = {src.id: src.label for src in SOURCES}
    states = ledger.get("sources", {})
    models = ledger.get("models", {})
    staged_list = anth.get("claude_code_staged", [])
    healthy = sum(1 for src in SOURCES if states.get(src.id, {}).get("health", {}).get("ok"))
    sightings = sorted(
        ((e["first_seen"], mid, prov, e) for prov, lab in models.items() for mid, e in lab.items() if not e["baseline"]),
        key=lambda row: row[0], reverse=True,
    )

    def version(sid: str) -> str:
        return states.get(sid, {}).get("health", {}).get("version") or "—"

    def in_code_only(prov: str) -> list[str]:
        """Models shipped in the lab's software that its own model pages do not list."""
        docs = {src.id for src in SOURCES if src.page}
        return sorted((mid for mid, e in models.get(prov, {}).items() if not docs & e["seen_in"].keys()), reverse=True)

    brand_lg = brand_logo_html(42, "11px", rel_src="assets/logo.png")
    brand_md = brand_logo_html(24, "50%", rel_src="assets/logo.png")
    brand_sm = brand_logo_html(18, "50%", rel_src="assets/logo.png")
    handle_md = brand_handle_html("13px")
    handle_sm = brand_handle_html("12px")

    # Hero staged-leak spotlight (Lumina style)
    hero_html = ""
    for s in staged_list:
        ver = s.get("version")
        added_models = [mid for mid, e in models.get("anthropic", {}).items() if e["source"] == "claude_code" and e["version"] == ver]

        bullets = [
            f"**Staged Native Binary Live:** `{ver}` uploaded to Anthropic's GCS bucket while `latest` is still `{anth.get('claude_code_latest')}` (`npm next: {anth.get('claude_code_npm_tags', {}).get('next', ver)}`).",
            f"**Build Stamp:** `{s.get('buildDate')}` · commit `{(s.get('commit') or '')[:12]}`.",
        ]
        if added_models:
            bullets.append("**New Model IDs Spotted:** " + ", ".join(f"`{m}`" for m in added_models))

        bullets_li = "".join(f"<li>{_inline_md(b)}</li>" for b in bullets)
        pill_strip = _pills(added_models, 16) if added_models else ""
        hero_html += f"""
        <section class="hero-card" data-provider="anthropic">
          <div class="hero-top">
            <div>
              <div class="eyebrow">LIVE STAGED BINARY SIGNAL</div>
              <h2>New Claude Code Staged Binary Insights</h2>
              <div class="ver-bar">
                <span class="ver-pill">{_esc(anth.get('claude_code_latest'))}</span>
                <span class="arrow">→</span>
                <span class="ver-pill ver-hot">{_esc(ver)} (staged)</span>
                <span class="sep">·</span>
                <a href="{_esc(s.get('manifest_url'))}" target="_blank">GCS Manifest ↗</a>
              </div>
            </div>
            <div class="hero-logo">{PROVIDER_SVGS['anthropic']}</div>
          </div>
          <ul class="hero-bullets">{bullets_li}</ul>
          {f'<div class="hero-pills">{pill_strip}</div>' if pill_strip else ''}
          <div class="hero-foot">
            <span class="brand-inline">{brand_md} <span>{PRODUCT_NAME} by {_esc(BRAND_NAME)}</span> <span style="color:#64748b">·</span> {handle_md}</span>
            <span class="sev-pill sev-{'critical' if added_models else 'info'}">{'NEW MODEL IDS' if added_models else 'NO NEW MODEL IDS'}</span>
          </div>
        </section>
        """

    # Alert cards feed
    event_cards = ""
    for idx, ev in enumerate(reversed(recent_events[-25:])):
        prov = ev.get("provider", "")
        sev = ev.get("severity", "info")
        evidence = EVIDENCE.get(ev.get("stage"))
        accent = evidence.hex if evidence else PROVIDER_HEX.get(prov, "#8b5cf6")
        bullets = "".join(f"<li>{_inline_md(b)}</li>" for b in ev.get("bullets", []))
        models_html = (
            f'<div class="row-label">Models</div><div class="pills">{_pills(ev.get("models", []), 14)}</div>'
            if ev.get("models")
            else ""
        )
        flags_html = (
            f'<div class="row-label">Flags &amp; Docs</div><div class="pills">{_pills(ev.get("flags", []), 10)}</div>'
            if ev.get("flags")
            else ""
        )
        summary_text = (
            f"{ev.get('title')} ({ev.get('subtitle')}) — "
            + " | ".join(ev.get("models", [])[:6])
            + f" [{BRAND_TAGLINE}]"
        )
        if evidence:
            summary_text = f"{evidence.label} · {summary_text}"
        event_cards += f"""
        <article class="alert-card" data-provider="{_esc(prov)}" data-search="{_esc((ev.get('title','') + ' ' + ' '.join(ev.get('models',[]))).lower())}" style="border-left-color:{accent}">
          <div class="alert-head">
            <div>
              {f'<strong style="color:{accent}">{evidence.label}</strong>' if evidence else ''}
              <h3>{_esc(ev.get('title'))}</h3>
              <div class="subtitle">{_inline_md(ev.get('subtitle', ''))} · {_esc(ev.get('detected_at'))}</div>
            </div>
            <div class="head-actions">
              {'' if evidence else f'<span class="sev-pill sev-{_esc(sev)}">{_esc(sev.upper())}</span>'}
              <button class="copy-btn" data-copy="{_esc(summary_text)}" onclick="copyAlert(this)">Copy Summary</button>
            </div>
          </div>
          <ul>{bullets}</ul>
          {models_html}
          {flags_html}
          <div class="card-foot">
            <span class="brand-mini">{brand_sm} <span>{PRODUCT_NAME} by {_esc(BRAND_NAME)}</span> <span style="color:#64748b">·</span> {handle_sm}</span>
            {f'<a href="{_esc(ev.get("url"))}" target="_blank">Inspect Source ↗</a>' if ev.get("url") else ''}
          </div>
        </article>
        """
    if not event_cards:
        event_cards = '<div class="empty">Baseline captured. Run <code>python3 tracker.py scan</code> or <code>watch</code> to catch the next drop!</div>'

    # Model IDs first seen since tracking began, with the evidence for each
    status_text = {"documented": "Documented", "family": "Related ID found", "none": "No match found", "unknown": "Not confirmed"}
    sight_rows = "".join(f"""
        <tr data-provider="{_esc(prov)}" data-unannounced="{str(e.get('status') in ('none', 'family')).lower()}" data-search="{_esc(mid)}">
          <td><code>{_esc(mid)}</code></td>
          <td><span class="prov-dot" style="background:{PROVIDER_HEX.get(prov, '#8b5cf6')}"></span>{_esc(PROVIDER_LABELS.get(prov, prov))}</td>
          <td class="mono">{_esc(first)}</td>
          <td><a href="{_esc(e['url'])}" target="_blank">{_esc(labels.get(e['source'], e['source']))} {_esc(e['version'])}</a></td>
          <td>{'🟢 Confirmed release' if e.get('release_url') else _esc(status_text.get(e.get('status', ''), '—'))}</td>
        </tr>""" for first, mid, prov, e in sightings[:40])
    if not sight_rows:
        sight_rows = '<tr><td colspan="5">Nothing new since the baseline.</td></tr>'

    source_rows = ""
    for src in SOURCES:
        st = states.get(src.id, {})
        h = st.get("health", {})
        note = h.get("error") or (f"{h['pending']} build(s) left for the next run" if h.get("pending") else "")
        if st.get("unclear"):
            note = (note + " · " if note else "") + f"{len(st['unclear'])} ambiguous strings in Internal signals"
        state = "OK" if h.get("ok") else ("Failed" if h else "Not run yet")
        source_rows += f"""
        <tr data-provider="{_esc(src.provider)}" data-unannounced="false" data-search="{_esc(src.label.lower())}">
          <td>{_esc(src.label)}</td>
          <td><span class="prov-dot" style="background:{'#22c55e' if h.get('ok') else '#ef4444'}"></span>{state}</td>
          <td class="mono">{_esc(h.get('version', '—'))}</td>
          <td class="mono">{_esc(h.get('ids', 0))}</td>
          <td>{_esc(note)}</td>
        </tr>"""

    # Cross-lab newest models table (with pricing + stealth badge)
    or_rows = ""
    for item in orr.get("newest_20", [])[:15]:
        prov = item.get("provider", "openrouter")
        is_stealth = bool(item.get("stealth"))
        stealth_tag = '<span class="tag-stealth">STEALTH / PREVIEW</span>' if is_stealth else ""
        ctx = f"{item['context_length']:,}" if isinstance(item.get("context_length"), int) else "—"
        or_rows += f"""
        <tr data-provider="{_esc(prov)}" data-unannounced="false" data-search="{_esc((item.get('id','') + ' ' + str(item.get('name',''))).lower())}">
          <td><code>{_esc(item.get('id'))}</code> {stealth_tag}</td>
          <td>{_esc(item.get('name'))}</td>
          <td><span class="prov-dot" style="background:{PROVIDER_HEX.get(prov, '#8b5cf6')}"></span>{_esc(prov)}</td>
          <td class="mono">{_esc(ctx)}</td>
          <td class="mono">{_esc(item.get('prompt_price', '—'))} / {_esc(item.get('completion_price', '—'))}</td>
        </tr>
        """

    # DeepMind RSS snippets
    dm_links = "".join(
        f'<li><a href="{_esc(x.get("link"))}" target="_blank">{_esc(x.get("title"))}</a></li>'
        for x in {p["link"]: p for p in goog.get("gemini_rss", [])[:3] + goog.get("deepmind_rss", [])[:3]}.values()
    )

    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{_esc(BRAND_TAGLINE)}</title>
<style>
  :root {{
    --bg: #0c0e14;
    --surface: #141720;
    --surface-2: #1b1f2b;
    --border: #262c3d;
    --text: #eef1f7;
    --muted: #94a3b8;
    --anthropic: #d97757;
    --openai: #10a37f;
    --google: #4285f4;
    --meta: #0668e1;
    --open_weights: #ec4899;
    --xai: #9ca3af;
    --moonshot: #2dd4bf;
    --accent: #6366f1;
    --warn: #f59e0b;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 26px 22px 48px;
    background:
      radial-gradient(900px 420px at 10% -10%, rgba(217, 119, 87, 0.10), transparent 60%),
      radial-gradient(900px 420px at 90% -10%, rgba(99, 102, 241, 0.12), transparent 60%),
      var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, sans-serif;
    line-height: 1.5;
  }}
  .wrap {{ max-width: 1240px; margin: 0 auto; }}
  a {{ color: #60a5fa; text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  code {{
    background: #232838;
    border: 1px solid #30374c;
    padding: 1px 6px;
    border-radius: 5px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12px;
    color: #f8fafc;
  }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px; }}

  /* Header */
  header {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 14px;
    padding-bottom: 18px;
    margin-bottom: 20px;
    border-bottom: 1px solid var(--border);
  }}
  .brand-head {{
    display: flex;
    align-items: center;
    gap: 12px;
  }}
  .brand-mark {{
    width: 40px; height: 40px;
    border-radius: 11px;
    background: linear-gradient(135deg, var(--anthropic), var(--accent));
    display: flex; align-items: center; justify-content: center;
    color: #fff;
    box-shadow: 0 6px 20px rgba(99, 102, 241, 0.28);
  }}
  .brand-head h1 {{ margin: 0; font-size: 21px; letter-spacing: -0.02em; }}
  .brand-sub {{ font-size: 12.5px; color: var(--muted); }}
  .live-chip {{
    display: inline-flex; align-items: center; gap: 7px;
    background: rgba(16, 163, 127, 0.12);
    border: 1px solid rgba(16, 163, 127, 0.4);
    color: #6ee7b7;
    padding: 5px 11px; border-radius: 999px;
    font-size: 12px; font-weight: 600;
  }}
  .pulse {{
    width: 8px; height: 8px; border-radius: 50%;
    background: #10b981;
    box-shadow: 0 0 0 4px rgba(16, 185, 129, 0.2);
  }}

  /* KPI Strip */
  .kpi-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
    gap: 12px;
    margin-bottom: 20px;
  }}
  .kpi {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 13px 15px;
  }}
  .kpi-label {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); }}
  .kpi-val {{ font-size: 24px; font-weight: 750; letter-spacing: -0.02em; margin-top: 3px; }}
  .kpi-val.hot {{ color: var(--anthropic); }}

  /* Hero Card (Lumina Style) */
  .hero-card {{
    background: linear-gradient(180deg, #1b1f29 0%, #151821 100%);
    border: 1px solid rgba(217, 119, 87, 0.55);
    border-left: 5px solid var(--anthropic);
    border-radius: 12px;
    padding: 20px 22px;
    margin-bottom: 22px;
    box-shadow: 0 12px 34px rgba(0, 0, 0, 0.35);
  }}
  .hero-top {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; }}
  .eyebrow {{ font-size: 11px; font-weight: 800; letter-spacing: 0.08em; color: var(--anthropic); margin-bottom: 4px; }}
  .hero-card h2 {{ margin: 0 0 8px; font-size: 21px; letter-spacing: -0.02em; }}
  .ver-bar {{ display: flex; align-items: center; flex-wrap: wrap; gap: 7px; font-size: 13px; }}
  .ver-pill {{ background: #242938; border: 1px solid #353e55; border-radius: 6px; padding: 2px 8px; font-family: ui-monospace, Menlo, monospace; font-size: 12px; }}
  .ver-hot {{ background: rgba(217, 119, 87, 0.18); border-color: var(--anthropic); color: #ffd9cb; font-weight: 700; }}
  .hero-logo {{ color: #f8fafc; opacity: 0.92; }}
  .hero-bullets {{ margin: 14px 0 12px; padding-left: 18px; }}
  .hero-bullets li {{ margin-bottom: 6px; font-size: 14px; color: #dbe2ef; }}
  .hero-pills {{ display: flex; flex-wrap: wrap; gap: 6px; padding-top: 10px; border-top: 1px solid var(--border); }}
  .hero-foot {{
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;
    margin-top: 14px; padding-top: 10px; border-top: 1px solid rgba(255,255,255,0.07);
    font-size: 12.5px; color: var(--muted);
  }}
  .brand-inline {{ display: inline-flex; align-items: center; gap: 7px; color: #f8fafc; font-weight: 700; }}

  /* Filter Toolbar */
  .toolbar {{
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
    margin-bottom: 18px;
  }}
  .tabs {{ display: flex; flex-wrap: wrap; gap: 6px; }}
  .tab {{
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--muted);
    padding: 6px 12px; border-radius: 999px;
    font-size: 12.5px; font-weight: 600;
    cursor: pointer;
    transition: all 0.15s ease;
  }}
  .tab:hover {{ border-color: #475569; color: var(--text); }}
  .tab.active {{ background: var(--accent); border-color: var(--accent); color: #fff; }}
  .search-input {{
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--text);
    padding: 7px 12px;
    border-radius: 8px;
    font-size: 13px;
    min-width: 240px;
    outline: none;
  }}
  .search-input:focus {{ border-color: var(--accent); }}

  /* Lab Cards Grid */
  .grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
    gap: 14px;
    margin-bottom: 24px;
  }}
  .card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-top: 3px solid var(--border);
    border-radius: 10px;
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }}
  .card.anthropic {{ border-top-color: var(--anthropic); }}
  .card.openai {{ border-top-color: var(--openai); }}
  .card.google {{ border-top-color: var(--google); }}
  .card.meta {{ border-top-color: var(--meta); }}
  .card.open_weights {{ border-top-color: var(--open_weights); }}
  .card.xai {{ border-top-color: var(--xai); }}
  .card.moonshot {{ border-top-color: var(--moonshot); }}
  .card-head {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; }}
  .card h3 {{ margin: 0; font-size: 15.5px; }}
  .kv {{ font-size: 12.5px; color: var(--muted); line-height: 1.65; }}
  .pills {{ display: flex; flex-wrap: wrap; gap: 5px; }}
  .pill {{
    background: #202534;
    border: 1px solid #30374c;
    border-radius: 6px;
    padding: 2px 7px;
    font-family: ui-monospace, Menlo, monospace;
    font-size: 11px;
    color: #dbe4f3;
  }}
  .pill-hi {{
    background: rgba(217, 119, 87, 0.16);
    border-color: var(--anthropic);
    color: #ffd5c6;
    font-weight: 700;
  }}
  .pill-muted {{ color: var(--muted); }}
  .mini-links {{ margin: 0; padding-left: 16px; font-size: 12px; color: var(--muted); }}
  .mini-links li {{ margin-bottom: 3px; }}

  /* Alerts & Tables */
  .section-title {{ font-size: 16.5px; margin: 24px 0 12px; letter-spacing: -0.01em; }}
  .alert-card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-left: 4px solid #8b5cf6;
    border-radius: 10px;
    padding: 16px 18px;
    margin-bottom: 12px;
  }}
  .alert-head {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }}
  .alert-head h3 {{ margin: 0; font-size: 16px; }}
  .subtitle {{ color: var(--muted); font-size: 12.5px; margin-top: 3px; }}
  .head-actions {{ display: flex; align-items: center; gap: 8px; }}
  .sev-pill {{ font-size: 10.5px; font-weight: 800; padding: 2px 8px; border-radius: 999px; letter-spacing: 0.04em; }}
  .sev-critical {{ background: rgba(239, 68, 68, 0.16); color: #fca5a5; border: 1px solid rgba(239, 68, 68, 0.45); }}
  .sev-high {{ background: rgba(245, 158, 11, 0.15); color: #fcd34d; border: 1px solid rgba(245, 158, 11, 0.4); }}
  .sev-info {{ background: rgba(99, 102, 241, 0.15); color: #a5b4fc; border: 1px solid rgba(99, 102, 241, 0.4); }}
  .copy-btn {{
    background: var(--surface-2); border: 1px solid var(--border); color: var(--text);
    border-radius: 6px; padding: 4px 9px; font-size: 11.5px; cursor: pointer;
  }}
  .copy-btn:hover {{ border-color: var(--accent); }}
  .alert-card ul {{ margin: 10px 0 8px; padding-left: 18px; }}
  .alert-card li {{ font-size: 13.5px; margin-bottom: 4px; color: #dbe2ef; }}
  .row-label {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); margin: 9px 0 5px; }}
  .card-foot {{
    display: flex; justify-content: space-between; align-items: center;
    margin-top: 12px; padding-top: 9px; border-top: 1px solid var(--border);
    font-size: 12px; color: var(--muted);
  }}
  .brand-mini {{ display: inline-flex; align-items: center; gap: 6px; font-weight: 600; color: #cbd5e1; }}

  .table-wrap {{ overflow-x: auto; border: 1px solid var(--border); border-radius: 10px; background: var(--surface); }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 10px 13px; border-bottom: 1px solid var(--border); }}
  th {{ background: var(--surface-2); font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); }}
  tr:last-child td {{ border-bottom: none; }}
  .prov-dot {{ display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; }}
  .empty {{ background: var(--surface); border: 1px dashed var(--border); padding: 18px; border-radius: 10px; color: var(--muted); }}

  #internal-signals {{ background: var(--surface); border: 1px solid var(--border); border-left: 3px solid #60a5fa;
    border-radius: 10px; margin-top: 18px; padding: 15px; }}
  #internal-signals summary {{ cursor: pointer; color: #93c5fd; font-size: 12px; padding: 4px 0; }}
  #internal-signals > summary {{ font-size: 16px; font-weight: 650; color: #dbeafe; }}
  #internal-signals summary span {{ font-size: 12px; font-weight: 500; color: #93c5fd; margin-left: 8px; }}
  #internal-signals td {{ vertical-align: top; min-width: 150px; line-height: 1.6; }}
  #internal-signals strong {{ color: #93c5fd; }}
  #internal-signals code, #internal-signals pre {{ overflow-wrap: anywhere; white-space: pre-wrap; }}
  #internal-signals pre {{ font-size: 12px; max-width: 46ch; background: var(--surface-2); padding: 8px; }}

  /* Branded Footer */
  footer {{
    margin-top: 34px;
    padding-top: 18px;
    border-top: 1px solid var(--border);
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 10px;
    color: var(--muted);
    font-size: 13px;
  }}
  .footer-brand {{
    display: inline-flex;
    align-items: center;
    gap: 9px;
    color: #ffffff;
    font-weight: 750;
    letter-spacing: -0.01em;
  }}
  .footer-badge {{
    display: inline-flex; align-items: center; justify-content: center;
    width: 26px; height: 26px; border-radius: 7px;
    background: linear-gradient(135deg, var(--anthropic), var(--accent));
    color: #fff;
  }}
  .tag-stealth {{
    display: inline-block; margin-left: 6px; font-size: 10px; font-weight: 800;
    padding: 1px 6px; border-radius: 999px;
    background: rgba(245, 158, 11, 0.16); color: #fcd34d; border: 1px solid rgba(245, 158, 11, 0.45);
  }}
  .hidden {{ display: none !important; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand-head">
      {brand_lg}
      <div>
        <h1>{PRODUCT_NAME}</h1>
        <div class="brand-sub">New AI models, spotted early · by {handle_sm} · Anthropic, OpenAI, Google, Meta, xAI, Moonshot, DeepSeek, Qwen &amp; Mistral · Official sources + OpenRouter, LiteLLM &amp; Vertex quotas</div>
      </div>
    </div>
    <div class="live-chip">
      <span class="pulse"></span>
      Synced · {_esc(updated_at)}
    </div>
  </header>

  <section class="kpi-grid">
    <div class="kpi">
      <div class="kpi-label">Staged Claude Builds</div>
      <div class="kpi-val hot">{len(staged_list)}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Official Sources OK</div>
      <div class="kpi-val">{healthy}/{len(SOURCES)}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Known Model IDs</div>
      <div class="kpi-val">{sum(len(m) for m in models.values())}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">New Since Baseline</div>
      <div class="kpi-val">{len(sightings)}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">No Exact Docs Match</div>
      <div class="kpi-val">{sum(1 for _, _, _, e in sightings if e.get('status') in ('none', 'family'))}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">OpenRouter / LiteLLM</div>
      <div class="kpi-val">{_esc(orr.get('total_count', 0))} / {len(lml.get('listings', []))}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Vertex Quota IDs</div>
      <div class="kpi-val">{len(quotas.get('quota_ids', []))}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Logged Alerts</div>
      <div class="kpi-val">{total_events if total_events is not None else len(recent_events)}</div>
    </div>
  </section>

  {hero_html}

  <div class="toolbar">
    <div class="tabs" id="providerTabs">
      <button class="tab active" data-filter="all">All Labs</button>
      <button class="tab" data-filter="anthropic">Anthropic</button>
      <button class="tab" data-filter="openai">OpenAI</button>
      <button class="tab" data-filter="google">Google</button>
      <button class="tab" data-filter="meta">Meta</button>
      <button class="tab" data-filter="xai">Grok</button>
      <button class="tab" data-filter="moonshot">Kimi</button>
      <button class="tab" data-filter="open_weights">DeepSeek / Qwen / Mistral</button>
      <button class="tab" data-filter="unannounced">No Exact Docs Match</button>
    </div>
    <input class="search-input" id="searchBox" type="search" placeholder="Filter models, alerts, flags..." />
  </div>

  <div class="grid" id="labGrid">
    <section class="card anthropic" data-provider="anthropic">
      <div class="card-head"><h3>Anthropic (Claude)</h3><code>Builds + App + SDK + Docs</code></div>
      <div class="kv">
        Claude Code: <code>{_esc(anth.get('claude_code_latest'))}</code> · stable <code>{_esc(anth.get('claude_code_stable'))}</code> · scanned <code>{_esc(version('claude_code'))}</code><br/>
        SDK: <code>{_esc(version('anthropic_npm'))}</code> · Desktop app: <code>{_esc(version('claude_desktop'))}</code> · Sitemap pages: <code>{_esc(anth.get('sitemap_count', 0))}</code>
      </div>
      <div class="kv">In shipped software, not on the current model page:</div>
      <div class="pills">{_pills(in_code_only('anthropic'), 10)}</div>
    </section>

    <section class="card openai" data-provider="openai">
      <div class="card-head"><h3>OpenAI (GPT / Codex)</h3><code>Codex + App + SDK + API Spec</code></div>
      <div class="kv">
        SDK: <code>openai@{_esc(version('openai_npm'))}</code> · Codex app: <code>{_esc(version('codex_app'))}</code><br/>
        Codex source: <code>{_esc(version('codex_github'))}</code> · API spec: <code>{_esc(version('openai_openapi'))}</code>
      </div>
      <div class="kv">In shipped software, not on the model page:</div>
      <div class="pills">{_pills(in_code_only('openai'), 12)}</div>
    </section>

    <section class="card google" data-provider="google">
      <div class="card-head"><h3>Google (Gemini / DeepMind)</h3><code>Antigravity + SDK + Docs</code></div>
      <div class="kv">
        Antigravity: <code>{_esc(version('antigravity_app'))}</code> · CLI <code>{_esc(version('antigravity_cli'))}</code><br/>
        SDK: <code>@google/genai@{_esc(version('genai_npm'))}</code>
      </div>
      <div class="kv">In shipped software, not on the model pages:</div>
      <div class="pills">{_pills(in_code_only('google'), 10)}</div>
      {f'<ul class="mini-links">{dm_links}</ul>' if dm_links else ''}
    </section>

    <section class="card meta" data-provider="meta">
      <div class="card-head"><h3>Meta (Muse / Llama)</h3><code>Docs + HF + GitHub</code></div>
      <div class="kv">
        HF repos: <code>{len(hf.get('meta-llama', []))}</code> meta-llama · <code>{len(hf.get('facebook', []))}</code> facebook<br/>
        GitHub <code>meta-llama</code> repos: <code>{len(meta.get('repos', []))}</code>
      </div>
      <div class="pills">{_pills(sorted(models.get('meta', {}), reverse=True), 12)}</div>
    </section>

    <section class="card xai" data-provider="xai">
      <div class="card-head"><h3>xAI (Grok)</h3><code>Builds + SDK + Docs</code></div>
      <div class="kv">
        Grok CLI scanned: <code>{_esc(version('grok_cli'))}</code> (alpha builds included) · SDK: <code>{_esc(version('xai_pypi'))}</code>
      </div>
      <div class="pills">{_pills(sorted(models.get('xai', {}), reverse=True), 12)}</div>
    </section>

    <section class="card moonshot" data-provider="moonshot">
      <div class="card-head"><h3>Moonshot (Kimi)</h3><code>Kimi Code + Docs + HF</code></div>
      <div class="kv">
        Kimi Code: <code>{_esc(version('kimi_code'))}</code> · HF repos: <code>{len(hf.get('moonshotai', []))}</code>
      </div>
      <div class="pills">{_pills(sorted(models.get('moonshot', {}), key=lambda m: (m.startswith('kimi-k'), m), reverse=True), 12)}</div>
    </section>

    <section class="card open_weights" data-provider="open_weights">
      <div class="card-head"><h3>Frontier Open Weights</h3><code>DeepSeek · Qwen · Mistral</code></div>
      <div class="kv">
        Newest on the labs' own Hugging Face pages
      </div>
      <div class="pills">{_pills([m for org in ('deepseek-ai', 'Qwen', 'mistralai') for m in hf.get(org, [])[:4]], 12)}</div>
    </section>
  </div>

  {_internal_signals(ledger).strip()}

  <h2 class="section-title">Detected Alerts &amp; Binary Diffs</h2>
  <p class="kv">🟡 Early signal · Third-party listing &nbsp; 🟠 Official discovery · Lab source &nbsp; 🟢 Confirmed release · Lab states availability</p>
  <div id="alertsList">{event_cards}</div>

  <h2 class="section-title">New Model IDs in Official Sources</h2>
  <div class="table-wrap">
    <table class="filterable">
      <thead><tr><th>Model ID</th><th>Lab</th><th>First Seen</th><th>Where</th><th>Status</th></tr></thead>
      <tbody>{sight_rows}</tbody>
    </table>
  </div>

  <h2 class="section-title">Newest on OpenRouter (Third-Party)</h2>
  <div class="table-wrap">
    <table class="filterable">
      <thead>
        <tr>
          <th>Model ID</th>
          <th>Display Name</th>
          <th>Provider</th>
          <th>Context</th>
          <th>Price (In / Out per 1M)</th>
        </tr>
      </thead>
      <tbody>{or_rows}</tbody>
    </table>
  </div>

  <h2 class="section-title">Official Sources</h2>
  <div class="table-wrap">
    <table class="filterable">
      <thead><tr><th>Source</th><th>State</th><th>Last Scanned</th><th>Model IDs</th><th>Notes</th></tr></thead>
      <tbody>{source_rows}</tbody>
    </table>
  </div>

  <footer>
    <div class="footer-brand">
      {brand_md}
      <span>{PRODUCT_NAME} by {_esc(BRAND_NAME)}</span>
      <span style="color:#64748b">·</span>
      {handle_md}
    </div>
    <div>Read from the labs' own releases, plus OpenRouter, LiteLLM and Vertex AI quota IDs · Run <code>python3 tracker.py card</code> to export X-ready alert cards</div>
  </footer>
</div>

<script>
  let activeFilter = "all";
  const tabs = document.querySelectorAll("#providerTabs .tab");
  const searchBox = document.getElementById("searchBox");

  function applyFilters() {{
    const q = (searchBox.value || "").trim().toLowerCase();
    document.querySelectorAll("#labGrid .card, #alertsList .alert-card, .hero-card").forEach((el) => {{
      const prov = el.dataset.provider || "";
      const txt = (el.dataset.search || el.textContent || "").toLowerCase();
      const matchTab = activeFilter === "all" || activeFilter === "unannounced" || prov === activeFilter;
      const matchQ = !q || txt.includes(q);
      el.classList.toggle("hidden", !(matchTab && matchQ));
    }});
    document.querySelectorAll(".filterable tbody tr").forEach((tr) => {{
      const prov = tr.dataset.provider || "";
      const unannounced = tr.dataset.unannounced === "true";
      const txt = (tr.dataset.search || tr.textContent || "").toLowerCase();
      const matchTab =
        activeFilter === "all" ||
        (activeFilter === "unannounced" && unannounced) ||
        prov === activeFilter;
      const matchQ = !q || txt.includes(q);
      tr.classList.toggle("hidden", !(matchTab && matchQ));
    }});
  }}

  tabs.forEach((btn) => {{
    btn.addEventListener("click", () => {{
      tabs.forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      activeFilter = btn.dataset.filter;
      applyFilters();
    }});
  }});
  searchBox.addEventListener("input", applyFilters);

  function copyAlert(btn) {{
    const text = btn.dataset.copy || "";
    navigator.clipboard.writeText(text).then(() => {{
      const prev = btn.textContent;
      btn.textContent = "Copied!";
      setTimeout(() => (btn.textContent = prev), 1500);
    }});
  }}
</script>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")
