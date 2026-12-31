"""Dashboard evidence from ambiguous binary text. Never used for model discovery."""

from __future__ import annotations

import re
from typing import Any

BUILD_LIMIT = 30
_PREFIX = re.compile(r"(?=(?:gemini|grok|gpt|claude)-\d)")
_EFFORT = re.compile(r"-(?:minimal|low|medium|high|xhigh)(?=[a-z]|$)")


def record_build(state: dict[str, Any], version: str, fragments: dict[str, str]) -> None:
    """Count distinct scanned versions, including clean builds after a signal disappears."""
    if not fragments and not state.get("signal_builds"):
        return
    builds = [b for b in state.get("signal_builds", []) if b["version"] != version]
    builds.append({"version": version, "fragments": dict(fragments)})
    state["signal_builds"] = builds[-BUILD_LIMIT:]


def _parts(raw: str, snippet: str, known: dict[str, str]):
    # The binary scanner caps the matched string. Recover a clipped final ID
    # only when the full known spelling is visible in the original context.
    start = snippet.find(raw)
    context = snippet[start:] if start >= 0 else raw
    offsets = [0, *(m.start() for m in _PREFIX.finditer(raw) if m.start()), len(raw)]
    for left, right in zip(offsets, offsets[1:]):
        piece = raw[left:right]
        spelling = max((s for s in known if piece.startswith(s) or
                        (right == len(raw) and s.startswith(piece) and context[left:].startswith(s))),
                       key=len, default="")
        if spelling:
            rest = piece[len(spelling):]
            effort = _EFFORT.match(rest)
            if effort:
                yield known[spelling] + effort[0], "Possible effort setting"
                continue
            if not rest or rest[0].isalpha():
                yield known[spelling], "Known ID in surrounding text"
                continue
        # Keep unknown suffixes intact. Inferring their boundary would invent an ID.
        yield piece, "Unresolved fragment"


def signal_groups(ledger: dict[str, Any]):
    """Group by lab and candidate, retaining each source's exact build and context."""
    groups = {}
    for sid, state in ledger.get("sources", {}).items():
        health = state.get("health", {})
        provider = health.get("provider")
        builds = state.get("signal_builds", [])
        if not builds and state.get("unclear"):
            builds = [{"version": health.get("version", "?"), "fragments": state["unclear"]}]
        if not builds or not provider:
            continue
        known = {mid: mid for mid in ledger.get("models", {}).get(provider, {})}
        if provider in ("xai", "anthropic"):
            for mid in list(known):
                known.setdefault(mid.replace(".", "-"), mid)
        for build in builds:
            for raw, snippet in build["fragments"].items():
                for part, kind in _parts(raw, snippet, known):
                    group = groups.setdefault((provider, part), {
                        "provider": provider, "part": part, "kind": kind, "sources": {},
                    })
                    versions = group["sources"].setdefault(sid, {})
                    versions.setdefault(build["version"], []).append((raw, snippet))
    return sorted(groups.values(), key=lambda g: (
        -len(g["sources"]), -sum(map(len, g["sources"].values())), g["part"]))
