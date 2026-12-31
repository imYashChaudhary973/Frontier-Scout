"""Feeds that announce releases, plus three third-party lists.

  - Anthropic : Claude Code release channels, staged builds, anthropic.com sitemap
  - Google    : Google DeepMind and Gemini blog feeds
  - Meta      : github.com/meta-llama
  - Weights   : the labs' own Hugging Face organisations
  - Catalogs  : OpenRouter and LiteLLM, always labelled as third-party in alerts
  - Quotas    : Vertex AI quota IDs, read from the public ModelPulse copy because Google's own list needs a login

Model IDs inside SDKs, apps and docs are handled by official.py. Every feed keeps its last good value
when a request fails, so an outage never turns into a false alert or a lost baseline.

Frontier Scout by imYash973.
"""

from __future__ import annotations

import concurrent.futures
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from common import AlertEvent, PROVIDER_LABELS, http_get_json, http_get_paged, http_get_text, is_stealth_or_preview
from official import CLAUDE_RELEASES, ClaudeReleases, canonical_id, claude_candidates, claude_manifest, lab_name, probe_builds

Result = tuple[dict[str, Any], list[AlertEvent]]


class Feeds:
    """Runs feed reads, keeping the previous value of any feed that fails."""

    def __init__(self, prev: dict[str, Any]) -> None:
        self.prev = prev
        self.state: dict[str, Any] = {}
        self.errors: dict[str, str] = {}

    def read(self, key: str, fn: Callable[[], Any]) -> Any:
        """Return the fresh value, or None when the read failed or came back empty."""
        try:
            value = fn()
            if not value:
                raise RuntimeError("empty response")
        except Exception as exc:
            self.errors[key] = f"{type(exc).__name__}: {exc}"[:300]
            if key in self.prev:
                self.state[key] = self.prev[key]
            return None
        self.state[key] = value
        return value

    def new_items(self, key: str, fn: Callable[[], list[str]]) -> list[str]:
        """Items that were not there last time. Empty on the first run."""
        value = self.read(key, fn)
        return sorted(set(value) - set(self.prev[key])) if value and self.prev.get(key) else []

    def finish(self) -> dict[str, Any]:
        return {**self.state, "feed_errors": self.errors}


def _text(url: str) -> str:
    status, text = http_get_text(url)
    if status != 200:
        raise RuntimeError(f"HTTP {status}")
    return text


# ---------------------------------------------------------------------------
# Anthropic
# ---------------------------------------------------------------------------

def _staged_builds(latest: str, npm_tags: dict[str, str], releases: ClaudeReleases | None = None) -> list[dict[str, Any]]:
    manifest = releases.manifest if releases else claude_manifest
    found, errors = probe_builds(claude_candidates(latest, npm_tags), manifest)
    if errors:
        # Keep the last complete dashboard snapshot. The official scanner can
        # still process all public builds and every successful staged probe.
        raise RuntimeError("; ".join(errors))
    return [{"version": ver, "buildDate": man.get("buildDate"), "commit": man.get("commit"),
             "manifest_url": f"{CLAUDE_RELEASES}/{ver}/manifest.json"} for ver, man in found.items()]


def _anthropic_pages() -> list[str]:
    xml = _text("https://www.anthropic.com/sitemap.xml")
    return sorted(set(re.findall(r"<loc>(https://www\.anthropic\.com/(?:news|research|engineering)/[^<]+)</loc>", xml)))


def collect_anthropic(prev: dict[str, Any], releases: ClaudeReleases | None = None) -> Result:
    events: list[AlertEvent] = []
    feeds = Feeds(prev)

    latest = feeds.read("claude_code_latest", lambda: _text(f"{CLAUDE_RELEASES}/latest").strip())
    feeds.read("claude_code_stable", lambda: _text(f"{CLAUDE_RELEASES}/stable").strip())
    releases = releases or ClaudeReleases()
    tags = feeds.read("claude_code_npm_tags", lambda: releases.registry()["dist-tags"]) or {}

    # No staged build is a normal answer here, so this is stored directly instead of through read().
    feeds.state["claude_code_staged"] = prev.get("claude_code_staged", [])
    if latest:
        try:
            staged = _staged_builds(latest, tags, releases)
        except Exception as exc:
            feeds.errors["claude_code_staged"] = str(exc)[:300]
        else:
            feeds.state["claude_code_staged"] = staged
            before = {s["version"] for s in prev.get("claude_code_staged", [])}
            for s in staged if prev else []:
                if s["version"] not in before:
                    events.append(AlertEvent(
                        provider="anthropic", source="claude_code_gcs", title="New Claude Code Staged Build",
                        subtitle=f"`{latest}` → `{s['version']} (staged)` · GCS Manifest",
                        bullets=[
                            f"**Staged:** `{s['version']}` is in Anthropic's release bucket ahead of `latest` (`{latest}`)",
                            f"**Build:** `{s['buildDate']}` · commit `{(s['commit'] or '')[:12]}`",
                        ],
                        url=s["manifest_url"], severity="info",
                    ))

    new_pages = feeds.new_items("sitemap_urls", _anthropic_pages)
    feeds.state["sitemap_count"] = len(feeds.state.get("sitemap_urls", []))
    for i in range(0, len(new_pages), 8):
        batch = new_pages[i:i + 8]
        events.append(AlertEvent(
            provider="anthropic", source="anthropic_sitemap", stage="official", title="New Anthropic News / Research Page Published",
            subtitle="`anthropic.com/sitemap.xml`", bullets=[f"**New Page:** {u}" for u in batch],
            url=batch[0], severity="high",
        ))
    return feeds.finish(), events


# ---------------------------------------------------------------------------
# Google
# ---------------------------------------------------------------------------

GOOGLE_FEEDS = (
    "https://blog.google/innovation-and-ai/models-and-research/google-deepmind/rss/",
    "https://blog.google/innovation-and-ai/models-and-research/gemini-models/rss/",
)


def _rss(url: str) -> list[dict[str, str]]:
    items = []
    for item in ET.fromstring(_text(url)).findall(".//item"):
        title, link = (item.findtext("title") or "").strip(), (item.findtext("link") or "").strip()
        if title and link:
            items.append({"title": title, "link": link, "pubDate": (item.findtext("pubDate") or "").strip()})
    return items


def collect_google(prev: dict[str, Any]) -> Result:
    events: list[AlertEvent] = []
    feeds = Feeds(prev)
    posts: dict[str, dict[str, str]] = {}
    seen = dict.fromkeys(prev.get("blog_links_seen", []))
    previous_links = set(seen)
    for i, url in enumerate(GOOGLE_FEEDS):
        key = ("deepmind_rss", "gemini_rss")[i]
        first_time = key not in prev or "blog_links_seen" not in prev
        for post in feeds.read(key, lambda: _rss(url)) or []:
            if post["link"] not in previous_links and not first_time:
                posts[post["link"]] = post
            seen[post["link"]] = None
    feeds.state["blog_links_seen"] = list(seen)[-400:]
    new = list(posts.values())
    for i in range(0, len(new), 5):
        batch = new[i:i + 5]
        events.append(AlertEvent(
            provider="google", source="google_blog_rss", stage="official", title="New Google AI Announcement", subtitle="`blog.google`",
            bullets=[f"**{p['title']}** — {p['link']}" for p in batch], url=batch[0]["link"], severity="high",
        ))
    return feeds.finish(), events


# ---------------------------------------------------------------------------
# Meta
# ---------------------------------------------------------------------------

def _meta_repos() -> list[str]:
    # Without a token, GitHub's hourly limit is shared by everyone on the same runner address.
    token = os.environ.get("GITHUB_TOKEN")
    status, data = http_get_json(
        "https://api.github.com/orgs/meta-llama/repos?per_page=100",
        headers={"Authorization": f"Bearer {token}"} if token else None,
    )
    if status != 200 or not isinstance(data, list):
        raise RuntimeError(f"HTTP {status}")
    return sorted(r["full_name"] for r in data)


def collect_meta(prev: dict[str, Any]) -> Result:
    feeds = Feeds(prev)
    new = feeds.new_items("repos", _meta_repos)
    events = [AlertEvent(
        provider="meta", source="meta_github", stage="official", title="New Meta Llama GitHub Repository", subtitle="`github.com/meta-llama`",
        bullets=[f"**New Repo:** `{n}`" for n in new], url=f"https://github.com/{new[0]}", severity="high",
    )] if new else []
    return feeds.finish(), events


# ---------------------------------------------------------------------------
# Hugging Face organisations run by the labs
# ---------------------------------------------------------------------------

HF_ORGS = {
    "openai": "openai", "google": "google", "meta-llama": "meta", "facebook": "meta",
    "deepseek-ai": "open_weights", "Qwen": "open_weights", "mistralai": "open_weights",
    "xai-org": "xai", "moonshotai": "moonshot",
}
HF_FILTER = {"google": re.compile(r"gemma|gemini", re.I)}  # google also publishes hundreds of small research models


def _hf_models(org: str) -> list[str]:
    """The whole organisation, newest first. A partial window would report edited old models as new."""
    rows = http_get_paged(f"https://huggingface.co/api/models?author={org}&limit=1000&sort=createdAt&direction=-1")
    keep = HF_FILTER.get(org)
    return [r["id"] for r in rows if not keep or keep.search(r["id"])]


def collect_huggingface(prev: dict[str, Any], providers: set[str]) -> Result:
    events: list[AlertEvent] = []
    feeds = Feeds(prev)
    # Pages within one organization depend on the previous cursor. Different
    # organizations can be read concurrently and merged in a stable order.
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {org: pool.submit(_hf_models, org) for org, provider in HF_ORGS.items() if provider in providers}
    for org, provider in HF_ORGS.items():
        if org not in jobs:
            if org in prev:
                feeds.state[org] = prev[org]
            if org in prev.get("feed_errors", {}):
                feeds.errors[org] = prev["feed_errors"][org]
            continue
        new = feeds.new_items(org, jobs[org].result)
        if org in feeds.state:
            # Retain prior evidence through truncated responses, newest first.
            feeds.state[org] = list(dict.fromkeys(feeds.state[org] + prev.get(org, [])))
        if new:
            events.append(AlertEvent(
                provider=provider, source=f"hf_{org.lower()}", stage="official", title=f"New {org} model repositories on Hugging Face",
                subtitle=f"`huggingface.co/{org}`", bullets=[f"**New Models:** {len(new)} new repo(s) published by `{org}`"],
                models=new, url=f"https://huggingface.co/{new[0]}", severity="high",
            ))
    return feeds.finish(), events


# ---------------------------------------------------------------------------
# Third-party lists: OpenRouter, LiteLLM and Vertex AI quotas
# ---------------------------------------------------------------------------

LITELLM_URL = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
LITELLM_FAMILIES = re.compile(r"claude-|gpt-\d|gemini-|gemma-|llama-\d|muse-|grok-|deepseek-|qwen\d|mistral|kimi-")
EXTRA_FAMILIES = {
    "openai": re.compile(r"^(?:gpt|o\d+|chat-latest|chatgpt|codex|sora|babbage-\d+|davinci-\d+|computer-use|"
                         r"omni-moderation|text-embedding-(?:\d|ada)|text-moderation|tts-\d+|whisper)(?:-|$)"),
    "google": re.compile(r"^(?:imagen|veo|lyria|nano-banana)-"),
    "open_weights": re.compile(r"^(?:qwen|codestral|devstral|magistral|ministral|mixtral|pixtral|voxtral)(?:-|$)"),
}


# Fireworks lists each way of serving a model as its own ID, such as `kimi-k3p1-pro-us-spot`.
FIREWORKS_TIERS = {"flex": "Flex", "spot": "Spot", "us": "US-only", "fast": "Fast", "ultrafast": "Ultra-fast"}
_TIER_SUFFIX = re.compile(rf"(?:-(?:{'|'.join(FIREWORKS_TIERS)}))+$")


def split_tier(listing: str) -> tuple[str, str]:
    """`fireworks_ai/.../routers/kimi-k3p1-pro-us-spot` is `fireworks_ai/.../routers/kimi-k3p1-pro` served as `us-spot`."""
    low = listing.lower().lstrip("~").partition(":")[0]
    # Under /models/ the whole name belongs to the model.
    if low.startswith("fireworks_ai/") and "/models/" not in low and (m := _TIER_SUFFIX.search(low)):
        return low[:m.start()], m.group()[1:]
    return listing, ""


def base_model(listing: str) -> str:
    """`us.anthropic.claude-opus-5-6-v1:0` and `opencode/claude-opus-5.6:batch` are both `claude-opus-5-6`."""
    path = split_tier(listing)[0].lower().lstrip("~").split("/")
    # A fal endpoint ends with an operation, sometimes preceded by a
    # version and a variant. Preserve the model, not the operation.
    if path[0] == "fal_ai" and len(path) >= 3 and path[-1] in {
        "edit", "edit-video", "extend", "extend-video", "image-to-video",
        "reference-to-video", "text-to-image", "text-to-video", "upscale",
    }:
        name = "-".join(path[2:-1] or path[1:-1])
        name = re.sub(r"^gemini-omni-flash-v(\d+\.\d+)", r"gemini-omni-\1-flash", name)
        name = re.sub(r"^grok-imagine-video-v(\d+\.\d+)", r"grok-imagine-video-\1", name)
    else:
        name = path[-1]
    name, _, tag = name.partition(":")
    if path[0] in ("ollama", "ollama_chat") and re.fullmatch(r"\d+(?:\.\d+)?b(?:-cloud)?", tag):
        name += "-" + tag.removesuffix("-cloud")
    if path[0] == "fireworks_ai":  # Fireworks writes version dots as "p": kimi-k3p1-pro is kimi-k3.1-pro.
        name = re.sub(r"(?<=\d)p(?=\d)", ".", name)
    if name.startswith(("system.ai.", "databricks-")):  # Databricks replaces version dots with dashes.
        name = name.removeprefix("system.ai.").removeprefix("databricks-")
        name = re.sub(r"^((?:gpt-|gpt-image-|gemini-|deepseek-v)\d)-(\d{1,2})(?=-|$)", r"\1.\2", name)
    name = re.sub(r"^(?:(?:[a-z]{2,6}|us-gov)\.)?(?:anthropic|openai|google|meta|deepseek|mistral|qwen|xai|moonshotai|moonshot)\.", "", name)
    return canonical_id(name)


def infer_provider(model_id: str, default: str) -> str:
    low = model_id.lower().lstrip("~")
    model = base_model(low)
    for provider, pattern in EXTRA_FAMILIES.items():
        if pattern.match(model):
            return provider
    # Prefer the actual model family over any reseller or base architecture in the path.
    if model.startswith(("deepseek", "qwen", "mistral")):
        return "open_weights"
    for provider, words in (
        ("anthropic", ("claude",)), ("openai", ("gpt-", "codex")), ("google", ("gemini", "gemma")),
        ("meta", ("llama", "muse-")), ("open_weights", ("deepseek", "qwen", "mistral")),
        ("xai", ("grok-",)), ("moonshot", ("kimi-",)),
    ):
        if any(w in model for w in words):
            return provider
    return {"openai": "openai", "google": "google", "meta": "meta", "meta-llama": "meta",
            "x-ai": "xai", "moonshotai": "moonshot"}.get(low.partition("/")[0], default)


def _price(raw: Any) -> str:
    try:
        v = float(raw) * 1_000_000
    except (TypeError, ValueError):
        return "—"
    return "Free" if v == 0 else "—" if v < 0 else f"${v:.2f}" if v >= 0.01 else f"${v:.4f}"


def _openrouter_models() -> dict[str, dict[str, Any]]:
    status, payload = http_get_json("https://openrouter.ai/api/v1/models")
    if status != 200 or not payload:
        raise RuntimeError(f"HTTP {status}")
    out = {}
    for m in payload["data"]:
        price = m.get("pricing") or {}
        out[m["id"]] = {
            "name": m.get("name"), "created": m.get("created") or 0, "context_length": m.get("context_length"),
            "prompt_price": _price(price.get("prompt")), "completion_price": _price(price.get("completion")),
            "provider": infer_provider(m["id"], "openrouter"), "stealth": is_stealth_or_preview(m["id"]),
        }
    return out


def is_tracked(listing: str) -> bool:
    """Whether a listing names a model family this tracker follows."""
    if LITELLM_FAMILIES.search(listing.lower()):
        return True
    model = base_model(listing)
    return model == "ocr" or any(pattern.match(model) for pattern in EXTRA_FAMILIES.values())


def _litellm_models() -> list[str]:
    status, data = http_get_json(LITELLM_URL, timeout=40)
    if status != 200 or not data:
        raise RuntimeError(f"HTTP {status}")
    return sorted(k for k in data if is_tracked(k))


QUOTA_URL = "https://raw.githubusercontent.com/statswire/modelpulse/main/data/gcp_quota_freshness.json"
QUOTA_PAGE = "https://github.com/statswire/modelpulse/blob/main/data/gcp_quota_freshness.json"
VERTEX_SERVICE = "aiplatform.googleapis.com"
QUOTA_MAX_AGE = timedelta(hours=24)


def quota_model(quota_id: str) -> str:
    """`gemini-4-neon-qcd` and `anthropic-claude-opus-4-7` are quotas for `gemini-4-neon` and `claude-opus-4-7`."""
    name = re.sub(r"-qcd$", "", quota_id.lower())
    return canonical_id(re.sub(r"^(?:anthropic-(?=claude-)|mistralai-)", "", name))


def _vertex_quotas() -> list[str]:
    """Vertex AI quota IDs of known model families. Placeholder and random names in the list are left out."""
    status, data = http_get_json(QUOTA_URL, timeout=40)
    if status != 200 or not data:
        raise RuntimeError(f"HTTP {status}")
    # The file stays online when its owner's Google Cloud reader breaks, so an old copy counts as a failure.
    checked = data["service_last_confirmed_at"][VERTEX_SERVICE]
    if datetime.now(timezone.utc) - datetime.fromisoformat(checked) > QUOTA_MAX_AGE:
        raise RuntimeError(f"stale: ModelPulse last read Vertex AI quotas at {checked}")
    return sorted(k for k, row in data["models"].items() if VERTEX_SERVICE in row["services"]
                  and re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,99}", k) and is_tracked(k))


KnownModels = dict[str, set[str]] | set[str]


def catalog_evidence(ledger: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, set[str]]:
    """Seed discovery with official evidence and all prior catalog observations."""
    known = {p: set(models) for p, models in ledger.get("models", {}).items()}
    for org, provider in HF_ORGS.items():
        repos = snapshot.get("huggingface", {}).get(org, [])
        known.setdefault(provider, set()).update(base_model(repo) for repo in repos)
    for source, key, normalize in (
        ("openrouter", "model_ids", base_model),
        ("litellm", "listings", base_model),
        ("vertex_quotas", "quota_ids", quota_model),
    ):
        state = snapshot.get(source, {})
        for listing in (*state.get(key, []), *state.get("absent_models", [])):
            provider = infer_provider(listing, source)
            if provider != source:
                known.setdefault(provider, set()).add(normalize(listing))
    return known


def _catalog_history(prev: dict[str, Any], state: dict[str, Any], key: str, normalize: Callable[[str], str]) -> set[str]:
    """Track absent IDs separately so incomplete listings never reset discovery history."""
    before = set(prev.get("absent_models", []))
    before.update(map(normalize, prev.get(key, [])))
    missing = before.difference(map(normalize, state[key]))
    if missing:
        state["absent_models"] = sorted(missing)
    return before


def _catalog_events(catalog: str, url: str, new: list[str], history: KnownModels, describe: Callable[[str], str],
                    *, source: str = "", subtitle: str = "", normalize: Callable[[str], str] = base_model) -> list[AlertEvent]:
    source = source or catalog.lower()
    groups: dict[str, list[str]] = {}
    seen = set()
    for mid in new:
        provider = infer_provider(mid, source)
        known = history.get(provider, set()) if isinstance(history, dict) else history
        model = normalize(mid)
        # Unrecognized publishers can use the same short name on OpenRouter.
        key = (provider, model if provider != source else mid.partition(":")[0])
        if key in seen or (provider != source and model in known):
            continue
        seen.add(key)
        groups.setdefault(provider, []).append(mid)
    events = []
    for provider, group in groups.items():
        for start in range(0, len(group), 6):
            mids = group[start:start + 6]
            bullets = [describe(m) for m in mids]
            if provider == source:
                bullets.append("**Official check:** No matching lab tracked for this listing.")
            else:
                bullets.append("**Official check:** Not seen in the lab's own sources by this tracker: " +
                               ", ".join(f"`{m}`" for m in mids))
            lab = lab_name(provider, mids) if provider == "open_weights" else PROVIDER_LABELS[provider].split(" (")[0] if provider != source else "Other-Lab"
            events.append(AlertEvent(
                provider=provider, source=source, stage="early", title=f"{lab} ID spotted on {catalog} · Launch unconfirmed",
                subtitle=subtitle or f"{catalog} (third-party catalog)", bullets=bullets, models=mids, url=url, severity="high",
                flags=["STEALTH/PREVIEW"] if any(is_stealth_or_preview(m) for m in mids) else [],
            ))
    return events


def collect_openrouter(prev: dict[str, Any], history: KnownModels) -> Result:
    feeds = Feeds(prev)
    models = feeds.read("models", _openrouter_models)
    if not models:
        return {**prev, **feeds.finish()}, []
    state = {
        "total_count": len(models), "stealth_count": sum(m["stealth"] for m in models.values()), "model_ids": sorted(models),
        "newest_20": [{"id": k, **m} for k, m in sorted(models.items(), key=lambda kv: -kv[1]["created"])[:20]], "feed_errors": {},
    }

    before = _catalog_history(prev, state, "model_ids", lambda name: name.partition(":")[0])
    new = sorted(m for m in models if before and m.partition(":")[0] not in before)

    def describe(mid: str) -> str:
        m = models[mid]
        return f"**{m['name'] or mid}** (`{mid}`) · ctx `{m['context_length'] or '?'}` · {m['prompt_price']}/{m['completion_price']} per 1M"

    return state, _catalog_events("OpenRouter", "https://openrouter.ai/models", new, history, describe)


def _listing_key(listing: str) -> str:
    """The model, plus its Fireworks tier if it has one: `kimi-k3.1-pro:flex`."""
    tier = split_tier(listing)[1]
    return base_model(listing) + (f":{tier}" if tier else "")


def _display_name(listing: str) -> str:
    """`fireworks_ai/accounts/fireworks/routers/kimi-k3p1-pro-flex` is a `Kimi K3.1 Pro`."""
    special = {"deepseek": "DeepSeek", "gpt": "GPT", "oss": "OSS", "glm": "GLM"}
    return " ".join(special.get(w, w[:1].upper() + w[1:]) for w in base_model(listing).split("-"))


def _tier_title(listings: list[str]) -> str:
    names = list(dict.fromkeys(map(_display_name, listings)))
    joined = " and ".join(filter(None, [", ".join(names[:-1]), names[-1]]))
    return f"New Fireworks Tier{'s' if len(listings) > 1 else ''} for {joined}"


def _describe_tier(listing: str) -> str:
    tier = " ".join(FIREWORKS_TIERS[t] for t in split_tier(listing)[1].split("-"))
    return f"**{_display_name(listing)}, {tier}:** `{listing}`"


def collect_litellm(prev: dict[str, Any], history: KnownModels) -> Result:
    feeds = Feeds(prev)
    listings = feeds.read("listings", _litellm_models)
    if not listings:
        return {**prev, **feeds.finish()}, []
    # Most additions are another reseller of a model that is already listed, so compare models, not listings.
    # Remember serving tiers separately so a partial response cannot make a tier look new again.
    before = _catalog_history(prev, feeds.state, "listings", _listing_key)
    models = {key.partition(":")[0] for key in before}
    fresh: dict[str, str] = {}
    tiers: dict[str, str] = {}
    if not before:
        return feeds.finish(), []
    for key in sorted(listings, key=lambda k: (bool(split_tier(k)[1]), "/routers/" in k, k.count("/"), k)):
        identity = _listing_key(key)
        if identity in before:
            continue
        model, _, tier = identity.partition(":")
        provider = infer_provider(key, "litellm")
        known = history.get(provider, set()) if isinstance(history, dict) else history
        if model not in models and model not in known:
            fresh.setdefault(model, key)
        elif tier:
            tiers.setdefault(identity, key)
    url = "https://github.com/BerriAI/litellm/blob/main/model_prices_and_context_window.json"
    events = []
    # A catalog match doesn't prove the lab offers this serving tier.
    groups: dict[str, list[str]] = {}
    for listing in sorted(tiers.values()):
        groups.setdefault(infer_provider(listing, "litellm"), []).append(listing)
    for provider, group in groups.items():
        for start in range(0, len(group), 6):
            batch = group[start:start + 6]
            events.append(AlertEvent(
                provider=provider, source="fireworks_tier", title=_tier_title(batch),
                subtitle="Serving options for existing models · LiteLLM", severity="info",
                bullets=[_describe_tier(m) for m in batch], url=url,
            ))
    # Keep a model discovery last for the shareable card when both types arrive together.
    events.extend(_catalog_events("LiteLLM", url, sorted(fresh.values()), history, lambda m: f"**Listed as:** `{m}`"))
    return feeds.finish(), events


def collect_vertex_quotas(prev: dict[str, Any], history: KnownModels) -> Result:
    feeds = Feeds(prev)
    quotas = feeds.read("quota_ids", _vertex_quotas)
    if not quotas:
        return {**prev, **feeds.finish()}, []
    # One model can have several quota IDs, such as `gemini-4-neon` and `gemini-4-neon-qcd`.
    before = _catalog_history(prev, feeds.state, "quota_ids", quota_model)
    fresh: dict[str, str] = {}
    for quota_id in quotas:
        if before and quota_model(quota_id) not in before:
            fresh.setdefault(quota_model(quota_id), quota_id)
    events = _catalog_events("Vertex AI Quotas", QUOTA_PAGE, sorted(fresh.values()), history, lambda m: f"**Quota ID:** `{m}`",
                             source="vertex_quotas", subtitle="Google Cloud quota list, via ModelPulse (third-party copy)",
                             normalize=quota_model)
    return feeds.finish(), events
