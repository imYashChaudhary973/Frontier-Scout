"""High-signal multi-lab collectors inspired by LuminaBench, TestingCatalog, and industry leak trackers.

Covers:
  1. Anthropic : Claude Code GCS manifests (latest/stable/staged), npm next, binary diff + zstd docs,
                 @anthropic-ai/sdk model union, anthropic.com sitemap (/news, /research, /engineering)
  2. OpenAI    : openai/codex models.json, npm @openai/codex (latest/alpha), openai SDK types,
                 openai/openai-openapi official OpenAPI spec model enum
  3. Google    : google-gemini/gemini-cli models.ts, npm @google/gemini-cli (latest/preview/nightly),
                 @google/genai SDK, HuggingFace google org, DeepMind blog RSS
  4. Meta      : HuggingFace meta-llama + facebook orgs, GitHub meta-llama org repos
  5. Open Wts  : HuggingFace deepseek-ai, Qwen, mistralai
  6. Cross-Lab : OpenRouter live catalog (+ pricing & stealth/preview detector) + LiteLLM 7,600+ registry

Tracker by imYash973.
"""

from __future__ import annotations

import concurrent.futures
import re
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

try:
    from compression import zstd as _stdlib_zstd  # Python 3.14+
except ImportError:
    _stdlib_zstd = None

from common import AlertEvent, USER_AGENT, http_get_json, http_get_text, is_stealth_or_preview


# ---------------------------------------------------------------------------
# 1. Anthropic: Claude Code GCS Release Manifests + Binary/zstd Scanner + SDK + Sitemap
# ---------------------------------------------------------------------------

CLAUDE_RELEASES_BASE = "https://downloads.claude.ai/claude-code-releases"
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
CLAUDE_BINARY_PATTERNS = {
    "models": re.compile(
        rb"\b(?:(?:us|eu|global|au|jp)\.)?(?:anthropic\.)?claude-(?:opus|sonnet|haiku|fable|mythos)-[0-9](?:[0-9a-z.-]{0,30}[0-9a-z])?\b"
    ),
    "doc_guides": re.compile(
        rb"prompting-claude-(?:opus|sonnet|haiku|fable|mythos)-[0-9][0-9a-z.-]{0,20}\.md"
    ),
    "display_names": re.compile(
        rb"\bClaude (?:Opus|Sonnet|Haiku|Fable|Mythos) [0-9]+(?:\.[0-9]+)?\b"
    ),
    "prompt_bundles": re.compile(
        rb"\b[a-z][a-z0-9_]{2,40}_prompt_bundle\b"
    ),
    "fast_mode_flags": re.compile(
        rb"\b(?:opus|sonnet|haiku|fable|mythos)[0-9]{1,3}[A-Z][A-Za-z0-9_]{3,40}\b"
    ),
}


def _bump_patch(version: str, delta: int = 1) -> str | None:
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)$", version.strip())
    if not m:
        return None
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    return f"{major}.{minor}.{patch + delta}"


def _extract_patterns(buf: bytes, found: dict[str, set[str]]) -> None:
    for key, pat in CLAUDE_BINARY_PATTERNS.items():
        for match in pat.finditer(buf):
            val = match.group(0).decode("ascii", errors="ignore").rstrip(".,;:-")
            if val and not val.endswith(".md") or key == "doc_guides":
                found[key].add(val)


def _scan_zstd_frames(data: bytes, found: dict[str, set[str]]) -> None:
    if _stdlib_zstd is None:
        return
    pos = 0
    while True:
        idx = data.find(ZSTD_MAGIC, pos)
        if idx == -1:
            break
        pos = idx + 4
        try:
            dec = _stdlib_zstd.ZstdDecompressor().decompress(data[idx : idx + 20_000_000])
            if len(dec) >= 256:
                _extract_patterns(dec, found)
        except Exception:
            continue


def _scan_range_chunk(url: str, start: int, end: int, timeout: int) -> dict[str, set[str]]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Range": f"bytes={start}-{end}"},
    )
    found: dict[str, set[str]] = {k: set() for k in CLAUDE_BINARY_PATTERNS}
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
    _extract_patterns(data, found)
    _scan_zstd_frames(data, found)
    return found


def scan_claude_binary_strings(
    version: str,
    platform: str = "linux-x64-musl",
    timeout: int = 120,
    workers: int = 6,
) -> dict[str, list[str]]:
    """Stream a Claude Code native binary in parallel HTTP byte ranges and extract model/doc/flag tokens."""
    status, manifest = http_get_json(f"{CLAUDE_RELEASES_BASE}/{version}/manifest.json")
    if status != 200 or not isinstance(manifest, dict):
        raise RuntimeError(f"Manifest not found for Claude Code {version} (HTTP {status})")

    platforms = manifest.get("platforms", {})
    if platform not in platforms:
        platform = next(iter(platforms.keys()))
    info = platforms[platform]
    binary_name = info["binary"]
    total_size = int(info.get("size", 0))
    url = f"{CLAUDE_RELEASES_BASE}/{version}/{platform}/{binary_name}"

    found: dict[str, set[str]] = {k: set() for k in CLAUDE_BINARY_PATTERNS}
    if total_size > 0 and workers > 1:
        chunk_size = (total_size + workers - 1) // workers
        ranges = []
        for i in range(workers):
            s = max(0, i * chunk_size - 4096)
            e = min(total_size - 1, (i + 1) * chunk_size - 1)
            if s <= e:
                ranges.append((s, e))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_scan_range_chunk, url, s, e, timeout) for s, e in ranges]
            for fut in concurrent.futures.as_completed(futs):
                part = fut.result()
                for k, vals in part.items():
                    found[k].update(vals)
    else:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
        _extract_patterns(data, found)
        _scan_zstd_frames(data, found)

    return {k: sorted(v) for k, v in found.items()}


def diff_claude_binaries(old_version: str, new_version: str) -> dict[str, Any]:
    """Compare extracted model IDs, doc guides, display names, prompt bundles, and flags between two builds."""
    old_data = scan_claude_binary_strings(old_version)
    new_data = scan_claude_binary_strings(new_version)
    added = {k: sorted(set(new_data[k]) - set(old_data[k])) for k in CLAUDE_BINARY_PATTERNS}
    removed = {k: sorted(set(old_data[k]) - set(new_data[k])) for k in CLAUDE_BINARY_PATTERNS}
    return {
        "old_version": old_version,
        "new_version": new_version,
        "added": added,
        "removed": removed,
        "new_totals": {k: len(v) for k, v in new_data.items()},
    }


def _fetch_anthropic_sitemap_urls() -> list[str]:
    st, xml_text = http_get_text("https://www.anthropic.com/sitemap.xml", timeout=20)
    if st != 200 or not xml_text:
        return []
    urls = re.findall(r"<loc>(https://www\.anthropic\.com/(?:news|research|engineering)/[^<]+)</loc>", xml_text)
    return sorted(set(urls))


def collect_anthropic(prev: dict[str, Any], deep_scan: bool = False) -> tuple[dict[str, Any], list[AlertEvent]]:
    events: list[AlertEvent] = []

    _, latest_txt = http_get_text(f"{CLAUDE_RELEASES_BASE}/latest")
    _, stable_txt = http_get_text(f"{CLAUDE_RELEASES_BASE}/stable")
    latest = latest_txt.strip()
    stable = stable_txt.strip()

    staged_versions: list[dict[str, Any]] = []
    candidate_versions: set[str] = set()
    if latest:
        for delta in (1, 2):
            cand = _bump_patch(latest, delta)
            if cand:
                candidate_versions.add(cand)

    npm_status, npm_cc = http_get_json("https://registry.npmjs.org/@anthropic-ai/claude-code")
    npm_tags = npm_cc.get("dist-tags", {}) if npm_status == 200 and isinstance(npm_cc, dict) else {}
    for tag_ver in npm_tags.values():
        if isinstance(tag_ver, str) and tag_ver not in (latest, stable):
            candidate_versions.add(tag_ver)

    for cand in sorted(candidate_versions):
        st, man = http_get_json(f"{CLAUDE_RELEASES_BASE}/{cand}/manifest.json")
        if st == 200 and isinstance(man, dict):
            staged_versions.append(
                {
                    "version": man.get("version", cand),
                    "buildDate": man.get("buildDate"),
                    "commit": man.get("commit"),
                    "manifest_url": f"{CLAUDE_RELEASES_BASE}/{cand}/manifest.json",
                }
            )

    sdk_status, sdk_meta = http_get_json("https://registry.npmjs.org/@anthropic-ai/sdk/latest")
    sdk_version = sdk_meta.get("version") if sdk_status == 200 and isinstance(sdk_meta, dict) else None
    sdk_models: list[str] = []
    dts_status, dts_text = http_get_text("https://unpkg.com/@anthropic-ai/sdk/resources/messages/messages.d.ts")
    if dts_status == 200 and dts_text:
        sdk_models = sorted(set(re.findall(r"'(claude-[a-z0-9.-]+)'", dts_text)))

    sitemap_urls = _fetch_anthropic_sitemap_urls()

    state = {
        "claude_code_latest": latest,
        "claude_code_stable": stable,
        "claude_code_npm_tags": npm_tags,
        "claude_code_staged": staged_versions,
        "sdk_version": sdk_version,
        "sdk_models": sdk_models,
        "sitemap_count": len(sitemap_urls),
        "sitemap_urls": sitemap_urls,
        "binary_scans": dict(prev.get("binary_scans", {})),
    }

    prev_staged = {s["version"] for s in prev.get("claude_code_staged", [])}
    prev_latest = prev.get("claude_code_latest")
    for s in staged_versions:
        ver = s["version"]
        if prev and ver not in prev_staged and ver != prev_latest:
            bullets = [
                f"**Staged Release Spotted:** `{ver}` appeared in Anthropic's GCS release bucket ahead of `latest` (`{latest}`).",
                f"**Build Metadata:** `{s.get('buildDate')}` · commit `{(s.get('commit') or '')[:12]}`",
            ]
            added_models: list[str] = []
            added_flags: list[str] = []
            if deep_scan and latest:
                try:
                    diff = diff_claude_binaries(latest, ver)
                    state["binary_scans"][ver] = diff
                    added_models = diff["added"].get("models", [])
                    added_flags = (
                        diff["added"].get("doc_guides", [])
                        + diff["added"].get("prompt_bundles", [])
                        + diff["added"].get("fast_mode_flags", [])
                    )
                    if added_models:
                        bullets.append("**New Model IDs:** " + ", ".join(f"`{m}`" for m in added_models))
                    if diff["added"].get("doc_guides"):
                        bullets.append("**Prompting Docs Added:** " + ", ".join(f"`{g}`" for g in diff["added"]["doc_guides"]))
                    if diff["added"].get("prompt_bundles") or diff["added"].get("fast_mode_flags"):
                        fb = diff["added"].get("prompt_bundles", []) + diff["added"].get("fast_mode_flags", [])
                        bullets.append("**Flags & Prompt Bundles:** " + ", ".join(f"`{f}`" for f in fb))
                except Exception as exc:
                    bullets.append(f"Deep binary scan skipped: {exc}")

            events.append(
                AlertEvent(
                    provider="anthropic",
                    source="claude_code_gcs",
                    title="New Claude Code Staged Binary Insights",
                    subtitle=f"`{latest}` → `{ver} (staged)` · GCS Manifest",
                    bullets=bullets,
                    models=added_models,
                    flags=added_flags,
                    url=s["manifest_url"],
                    severity="critical" if added_models else "high",
                )
            )

    if prev_latest and latest and latest != prev_latest:
        events.append(
            AlertEvent(
                provider="anthropic",
                source="claude_code_latest",
                title="Claude Code Promoted New Latest Build",
                subtitle=f"`{prev_latest}` → `{latest}` · GCS Manifest",
                bullets=[f"**Channel Promotion:** `claude-code-releases/latest` moved from `{prev_latest}` to `{latest}`."],
                url=f"{CLAUDE_RELEASES_BASE}/{latest}/manifest.json",
                severity="info",
            )
        )

    prev_sdk_models = set(prev.get("sdk_models", []))
    if prev_sdk_models:
        new_sdk_models = sorted(set(sdk_models) - prev_sdk_models)
        if new_sdk_models:
            events.append(
                AlertEvent(
                    provider="anthropic",
                    source="anthropic_sdk",
                    title="New Claude Models Added to Official SDK",
                    subtitle=f"`@anthropic-ai/sdk@{sdk_version}`",
                    bullets=[f"**Official SDK Update:** Added {len(new_sdk_models)} model ID(s) to TypeScript definitions."],
                    models=new_sdk_models,
                    url="https://www.npmjs.com/package/@anthropic-ai/sdk",
                    severity="critical",
                )
            )

    prev_sitemap = set(prev.get("sitemap_urls", []))
    if prev_sitemap and sitemap_urls:
        new_pages = sorted(set(sitemap_urls) - prev_sitemap)
        if new_pages:
            events.append(
                AlertEvent(
                    provider="anthropic",
                    source="anthropic_sitemap",
                    title="New Anthropic News / Research Page Published",
                    subtitle="`anthropic.com/sitemap.xml`",
                    bullets=[f"**New Page:** {u}" for u in new_pages[:8]],
                    url=new_pages[0],
                    severity="high",
                )
            )

    return state, events


# ---------------------------------------------------------------------------
# 2. OpenAI: Codex CLI (models.json + npm) + OpenAI SDK + OpenAI OpenAPI Spec
# ---------------------------------------------------------------------------

CODEX_MODELS_URL = "https://raw.githubusercontent.com/openai/codex/main/codex-rs/models-manager/models.json"
OPENAI_OPENAPI_URL = "https://raw.githubusercontent.com/openai/openai-openapi/master/openapi.yaml"


def collect_openai(prev: dict[str, Any]) -> tuple[dict[str, Any], list[AlertEvent]]:
    events: list[AlertEvent] = []

    st, codex_json = http_get_json(CODEX_MODELS_URL)
    codex_models: list[str] = []
    if st == 200 and isinstance(codex_json, dict):
        codex_models = sorted(
            {m.get("slug") for m in codex_json.get("models", []) if isinstance(m, dict) and m.get("slug")}
        )

    npm_st, codex_npm = http_get_json("https://registry.npmjs.org/@openai/codex")
    codex_tags = {}
    if npm_st == 200 and isinstance(codex_npm, dict):
        raw_tags = codex_npm.get("dist-tags", {})
        codex_tags = {k: raw_tags[k] for k in ("latest", "alpha", "beta") if k in raw_tags}

    sdk_st, sdk_meta = http_get_json("https://registry.npmjs.org/openai/latest")
    sdk_ver = sdk_meta.get("version") if sdk_st == 200 and isinstance(sdk_meta, dict) else None
    dts_st, dts_text = http_get_text("https://unpkg.com/openai/resources/shared.d.ts")
    sdk_models: list[str] = []
    if dts_st == 200 and dts_text:
        sdk_models = sorted(set(re.findall(r"'((?:gpt-|o[1-9]|chatgpt-|codex-)[a-z0-9.-]+)'", dts_text)))

    oapi_st, oapi_text = http_get_text(OPENAI_OPENAPI_URL, timeout=25)
    openapi_models: list[str] = []
    if oapi_st == 200 and oapi_text:
        openapi_models = sorted(
            set(re.findall(r"^\s*-\s+((?:gpt-|o[1-9]|chatgpt-|codex-)[a-z0-9.-]+)\s*$", oapi_text, flags=re.MULTILINE))
        )

    state = {
        "codex_models": codex_models,
        "codex_npm_tags": codex_tags,
        "sdk_version": sdk_ver,
        "sdk_models": sdk_models,
        "openapi_models": openapi_models,
    }

    prev_codex = set(prev.get("codex_models", []))
    if prev_codex:
        added = sorted(set(codex_models) - prev_codex)
        if added:
            events.append(
                AlertEvent(
                    provider="openai",
                    source="openai_codex_models",
                    title="New OpenAI Models Spotted in Codex CLI",
                    subtitle="`openai/codex` · `models-manager/models.json`",
                    bullets=[f"**Codex Catalog Update:** Added {len(added)} new model slug(s)."],
                    models=added,
                    url="https://github.com/openai/codex/blob/main/codex-rs/models-manager/models.json",
                    severity="critical",
                )
            )

    prev_sdk = set(prev.get("sdk_models", []))
    if prev_sdk:
        added_sdk = sorted(set(sdk_models) - prev_sdk)
        if added_sdk:
            events.append(
                AlertEvent(
                    provider="openai",
                    source="openai_sdk",
                    title="New OpenAI Models in Official SDK",
                    subtitle=f"`openai@{sdk_ver}`",
                    bullets=[f"**SDK Definitions:** Added {len(added_sdk)} model ID(s) to `shared.d.ts`."],
                    models=added_sdk,
                    url="https://www.npmjs.com/package/openai",
                    severity="critical",
                )
            )

    prev_oapi = set(prev.get("openapi_models", []))
    if prev_oapi and openapi_models:
        added_oapi = sorted(set(openapi_models) - prev_oapi)
        if added_oapi:
            events.append(
                AlertEvent(
                    provider="openai",
                    source="openai_openapi",
                    title="New OpenAI Models in Official OpenAPI Spec",
                    subtitle="`openai/openai-openapi` · `openapi.yaml`",
                    bullets=[f"**OpenAPI Spec Diff:** Added {len(added_oapi)} new model enum value(s)."],
                    models=added_oapi,
                    url="https://github.com/openai/openai-openapi/blob/master/openapi.yaml",
                    severity="critical",
                )
            )

    prev_alpha = prev.get("codex_npm_tags", {}).get("alpha")
    cur_alpha = codex_tags.get("alpha")
    if prev_alpha and cur_alpha and cur_alpha != prev_alpha:
        events.append(
            AlertEvent(
                provider="openai",
                source="openai_codex_npm",
                title="New OpenAI Codex Alpha Release",
                subtitle=f"`{prev_alpha}` → `{cur_alpha}`",
                bullets=["**Pre-Release CLI Build:** New `@openai/codex` alpha published to npm."],
                url="https://www.npmjs.com/package/@openai/codex",
                severity="info",
            )
        )

    return state, events


# ---------------------------------------------------------------------------
# 3. Google: Gemini CLI + GenAI SDK + HuggingFace Google + DeepMind RSS
# ---------------------------------------------------------------------------

GEMINI_CLI_MODELS_URL = (
    "https://raw.githubusercontent.com/google-gemini/gemini-cli/main/packages/core/src/config/models.ts"
)
DEEPMIND_RSS_URL = "https://blog.google/technology/google-deepmind/rss/"


def _fetch_rss_items(url: str, limit: int = 8) -> list[dict[str, str]]:
    st, xml_text = http_get_text(url, timeout=20)
    if st != 200 or not xml_text:
        return []
    items: list[dict[str, str]] = []
    try:
        root = ET.fromstring(xml_text)
        for item in root.findall(".//item")[:limit]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub = (item.findtext("pubDate") or "").strip()
            if title and link:
                items.append({"title": title, "link": link, "pubDate": pub})
    except ET.ParseError:
        pass
    return items


def collect_google(prev: dict[str, Any]) -> tuple[dict[str, Any], list[AlertEvent]]:
    events: list[AlertEvent] = []

    st, models_ts = http_get_text(GEMINI_CLI_MODELS_URL)
    cli_models: list[str] = []
    if st == 200 and models_ts:
        cli_models = sorted(set(re.findall(r"'((?:gemini|gemma|auto-gemini)-[a-z0-9.-]+)'", models_ts)))

    npm_st, gcli_npm = http_get_json("https://registry.npmjs.org/@google/gemini-cli")
    gcli_tags = {}
    if npm_st == 200 and isinstance(gcli_npm, dict):
        raw_tags = gcli_npm.get("dist-tags", {})
        gcli_tags = {k: raw_tags[k] for k in ("latest", "preview", "nightly") if k in raw_tags}

    sdk_st, genai_meta = http_get_json("https://registry.npmjs.org/@google/genai/latest")
    sdk_ver = genai_meta.get("version") if sdk_st == 200 and isinstance(genai_meta, dict) else None

    hf_st, hf_google = http_get_json(
        "https://huggingface.co/api/models?author=google&sort=lastModified&direction=-1&limit=25"
    )
    hf_models: list[str] = []
    if hf_st == 200 and isinstance(hf_google, list):
        hf_models = sorted(
            {
                m["id"]
                for m in hf_google
                if isinstance(m, dict)
                and m.get("id")
                and any(k in m["id"].lower() for k in ("gemma", "gemini", "paligemma", "shieldgemma", "medgemma"))
            }
        )

    rss_items = _fetch_rss_items(DEEPMIND_RSS_URL, limit=6)

    state = {
        "gemini_cli_models": cli_models,
        "gemini_cli_npm_tags": gcli_tags,
        "genai_sdk_version": sdk_ver,
        "hf_google_models": hf_models,
        "deepmind_rss": rss_items,
    }

    prev_cli = set(prev.get("gemini_cli_models", []))
    if prev_cli:
        added = sorted(set(cli_models) - prev_cli)
        if added:
            events.append(
                AlertEvent(
                    provider="google",
                    source="google_gemini_cli",
                    title="New Google Gemini / Gemma Models in Gemini CLI",
                    subtitle="`google-gemini/gemini-cli` · `models.ts`",
                    bullets=[f"**Gemini CLI Diff:** Added {len(added)} new model constant(s)."],
                    models=added,
                    url="https://github.com/google-gemini/gemini-cli/blob/main/packages/core/src/config/models.ts",
                    severity="critical",
                )
            )

    prev_hf = set(prev.get("hf_google_models", []))
    if prev_hf:
        added_hf = sorted(set(hf_models) - prev_hf)
        if added_hf:
            events.append(
                AlertEvent(
                    provider="google",
                    source="google_huggingface",
                    title="New Google Open-Weight Models on HuggingFace",
                    subtitle="`huggingface.co/google`",
                    bullets=[f"**Open Weights Drop:** Detected {len(added_hf)} new Gemma/Google repo(s)."],
                    models=added_hf,
                    url="https://huggingface.co/google",
                    severity="high",
                )
            )

    prev_links = {x["link"] for x in prev.get("deepmind_rss", [])}
    if prev_links:
        new_posts = [x for x in rss_items if x["link"] not in prev_links]
        if new_posts:
            events.append(
                AlertEvent(
                    provider="google",
                    source="google_deepmind_rss",
                    title="New Google DeepMind Announcement",
                    subtitle="`blog.google/technology/google-deepmind`",
                    bullets=[f"**{p['title']}** — {p['link']}" for p in new_posts[:5]],
                    url=new_posts[0]["link"],
                    severity="high",
                )
            )

    return state, events


# ---------------------------------------------------------------------------
# 4. Meta: HuggingFace (meta-llama + facebook) + GitHub meta-llama org
# ---------------------------------------------------------------------------

def collect_meta(prev: dict[str, Any]) -> tuple[dict[str, Any], list[AlertEvent]]:
    events: list[AlertEvent] = []
    llama_models: list[str] = []
    fb_recent: list[str] = []
    gh_repos: list[dict[str, str]] = []

    st1, ml_data = http_get_json(
        "https://huggingface.co/api/models?author=meta-llama&sort=lastModified&direction=-1&limit=30"
    )
    if st1 == 200 and isinstance(ml_data, list):
        llama_models = sorted({m["id"] for m in ml_data if isinstance(m, dict) and m.get("id")})

    st2, fb_data = http_get_json(
        "https://huggingface.co/api/models?author=facebook&sort=lastModified&direction=-1&limit=20"
    )
    if st2 == 200 and isinstance(fb_data, list):
        fb_recent = sorted({m["id"] for m in fb_data if isinstance(m, dict) and m.get("id")})

    st3, repos_data = http_get_json("https://api.github.com/orgs/meta-llama/repos?sort=pushed&per_page=10")
    if st3 == 200 and isinstance(repos_data, list):
        gh_repos = [
            {"name": r["full_name"], "pushed_at": r.get("pushed_at", "")}
            for r in repos_data
            if isinstance(r, dict) and r.get("full_name")
        ]

    state = {
        "hf_meta_llama": llama_models,
        "hf_facebook_recent": fb_recent,
        "github_repos": gh_repos,
    }

    prev_llama = set(prev.get("hf_meta_llama", []))
    if prev_llama:
        added = sorted(set(llama_models) - prev_llama)
        if added:
            events.append(
                AlertEvent(
                    provider="meta",
                    source="meta_huggingface_llama",
                    title="New Meta Llama Weights Dropped on HuggingFace",
                    subtitle="`huggingface.co/meta-llama`",
                    bullets=[f"**New Llama Checkpoints:** Detected {len(added)} new repo(s) under `meta-llama`."],
                    models=added,
                    url="https://huggingface.co/meta-llama",
                    severity="critical",
                )
            )

    prev_fb = set(prev.get("hf_facebook_recent", []))
    if prev_fb:
        added_fb = sorted(set(fb_recent) - prev_fb)
        if added_fb:
            events.append(
                AlertEvent(
                    provider="meta",
                    source="meta_huggingface_facebook",
                    title="New Meta FAIR / Research Checkpoints",
                    subtitle="`huggingface.co/facebook`",
                    bullets=[f"**FAIR Release:** Detected {len(added_fb)} newly uploaded model(s)."],
                    models=added_fb,
                    url="https://huggingface.co/facebook",
                    severity="high",
                )
            )

    prev_gh = {r["name"] for r in prev.get("github_repos", [])}
    if prev_gh:
        new_repos = [r["name"] for r in gh_repos if r["name"] not in prev_gh]
        if new_repos:
            events.append(
                AlertEvent(
                    provider="meta",
                    source="meta_github",
                    title="New Meta Llama GitHub Repository",
                    subtitle="`github.com/meta-llama`",
                    bullets=[f"**New Repo:** `{n}`" for n in new_repos],
                    url=f"https://github.com/{new_repos[0]}",
                    severity="high",
                )
            )

    return state, events


# ---------------------------------------------------------------------------
# 5. Frontier Open-Weight Labs: DeepSeek, Qwen, Mistral
# ---------------------------------------------------------------------------

OPEN_WEIGHT_ORGS = ("deepseek-ai", "Qwen", "mistralai")


def collect_open_weights(prev: dict[str, Any]) -> tuple[dict[str, Any], list[AlertEvent]]:
    events: list[AlertEvent] = []
    by_org: dict[str, list[str]] = {}

    for org in OPEN_WEIGHT_ORGS:
        st, data = http_get_json(
            f"https://huggingface.co/api/models?author={org}&sort=lastModified&direction=-1&limit=12"
        )
        if st == 200 and isinstance(data, list):
            by_org[org] = [m["id"] for m in data if isinstance(m, dict) and m.get("id")]
        else:
            by_org[org] = prev.get("orgs", {}).get(org, [])

    state = {"orgs": by_org}
    prev_orgs = prev.get("orgs", {})
    for org, cur_list in by_org.items():
        old_set = set(prev_orgs.get(org, []))
        if old_set:
            added = [m for m in cur_list if m not in old_set]
            if added:
                events.append(
                    AlertEvent(
                        provider="open_weights",
                        source=f"hf_{org.lower()}",
                        title=f"New {org} Open-Weight Drop on HuggingFace",
                        subtitle=f"`huggingface.co/{org}`",
                        bullets=[f"**New Models:** {len(added)} newly published checkpoint(s) by `{org}`."],
                        models=added,
                        url=f"https://huggingface.co/{org}",
                        severity="high",
                    )
                )

    return state, events


# ---------------------------------------------------------------------------
# 6. Cross-Lab Aggregators: OpenRouter (+ Pricing & Stealth Detector) + LiteLLM
# ---------------------------------------------------------------------------

def _infer_provider(model_id: str) -> str:
    low = model_id.lower()
    if "claude" in low or low.startswith("anthropic"):
        return "anthropic"
    if low.startswith("openai") or any(k in low for k in ("gpt-", "o1-", "o3-", "o4-", "codex")):
        return "openai"
    if "gemini" in low or "gemma" in low or low.startswith(("google", "~google")) or "vertex_ai/gemini" in low:
        return "google"
    if "llama" in low or "muse-" in low or low.startswith("meta"):
        return "meta"
    if any(k in low for k in ("deepseek", "qwen", "mistral")):
        return "open_weights"
    return "openrouter"


def _fmt_price_per_m(raw: Any) -> str:
    try:
        v = float(raw) * 1_000_000
        if v <= 0:
            return "Free"
        return f"${v:.2f}" if v >= 0.01 else f"${v:.4f}"
    except Exception:
        return "—"


def collect_openrouter(prev: dict[str, Any]) -> tuple[dict[str, Any], list[AlertEvent]]:
    events: list[AlertEvent] = []
    st, payload = http_get_json("https://openrouter.ai/api/v1/models")
    models_map: dict[str, dict[str, Any]] = {}
    if st == 200 and isinstance(payload, dict):
        for m in payload.get("data", []):
            mid = m.get("id")
            if not mid:
                continue
            pricing = m.get("pricing") or {}
            models_map[mid] = {
                "name": m.get("name"),
                "created": m.get("created", 0),
                "context_length": m.get("context_length"),
                "prompt_price": _fmt_price_per_m(pricing.get("prompt")),
                "completion_price": _fmt_price_per_m(pricing.get("completion")),
                "provider": _infer_provider(mid),
                "stealth": is_stealth_or_preview(mid),
            }

    stealth_ids = sorted(mid for mid, meta in models_map.items() if meta["stealth"])
    newest_20 = [
        {"id": mid, **meta}
        for mid, meta in sorted(models_map.items(), key=lambda kv: kv[1].get("created", 0), reverse=True)[:20]
    ]

    state = {
        "total_count": len(models_map),
        "stealth_count": len(stealth_ids),
        "stealth_models": stealth_ids[:40],
        "model_ids": sorted(models_map.keys()),
        "newest_20": newest_20,
    }

    prev_ids = set(prev.get("model_ids", []))
    if prev_ids:
        added = sorted(set(models_map.keys()) - prev_ids)
        if added:
            grouped: dict[str, list[str]] = {}
            for mid in added:
                grouped.setdefault(models_map[mid]["provider"], []).append(mid)
            for prov, mids in grouped.items():
                has_stealth = any(models_map[m]["stealth"] for m in mids)
                bullets = [
                    f"**{models_map[mid].get('name') or mid}** (`{mid}`) · ctx `{models_map[mid].get('context_length') or '?'}` · {models_map[mid]['prompt_price']}/{models_map[mid]['completion_price']} per 1M"
                    for mid in mids[:10]
                ]
                events.append(
                    AlertEvent(
                        provider=prov,
                        source="openrouter",
                        title=(
                            f"Stealth / Preview Model Spotted ({prov.title()})"
                            if has_stealth
                            else f"New {prov.title()} Model(s) Live on OpenRouter"
                        ),
                        subtitle="OpenRouter Public Catalog (`/api/v1/models`)",
                        bullets=bullets,
                        models=mids,
                        flags=["STEALTH/PREVIEW"] if has_stealth else [],
                        url="https://openrouter.ai/models",
                        severity="critical" if (has_stealth or prov in ("anthropic", "openai", "google", "meta")) else "high",
                    )
                )

    return state, events


LITELLM_URL = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"


def collect_litellm(prev: dict[str, Any]) -> tuple[dict[str, Any], list[AlertEvent]]:
    events: list[AlertEvent] = []
    st, data = http_get_json(LITELLM_URL, timeout=30)
    interesting: list[str] = []
    if st == 200 and isinstance(data, dict):
        for k in data.keys():
            if k == "sample_spec":
                continue
            low = k.lower()
            if any(
                tok in low
                for tok in (
                    "claude-",
                    "gpt-5",
                    "gpt-6",
                    "gemini-",
                    "gemma-",
                    "llama-4",
                    "llama-5",
                    "muse-",
                    "grok-",
                    "deepseek-",
                    "qwen4",
                )
            ):
                interesting.append(k)
        interesting.sort()

    state = {
        "total_registry_keys": len(data) if isinstance(data, dict) else 0,
        "tracked_models": interesting,
    }

    prev_models = set(prev.get("tracked_models", []))
    if prev_models:
        added = sorted(set(interesting) - prev_models)
        if added:
            grouped: dict[str, list[str]] = {}
            for mid in added:
                grouped.setdefault(_infer_provider(mid), []).append(mid)
            for prov, mids in grouped.items():
                events.append(
                    AlertEvent(
                        provider=prov if prov != "openrouter" else "litellm",
                        source="litellm",
                        title=f"New Cloud / API Model Entries in LiteLLM ({prov.title()})",
                        subtitle="`BerriAI/litellm` · Direct API / Bedrock / Vertex / Azure",
                        bullets=[
                            f"**Registry Update:** Added {len(mids)} new pricing & context window entry(ies)."
                        ],
                        models=mids,
                        url="https://github.com/BerriAI/litellm/blob/main/model_prices_and_context_window.json",
                        severity="high",
                    )
                )

    return state, events
