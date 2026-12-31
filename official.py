"""First-party model tracking: only files the labs publish themselves.

How a model ID gets reported:
  1. Every new version of every official source is scanned, not only the newest one, so a build
     that ships and is replaced between two runs is still read.
  2. The download is checked against the publisher's own checksum when one is published.
  3. IDs must match the lab's naming grammar and be cleanly delimited. Test files, fixtures and
     docs samples are skipped, because labs put fake models such as `gpt-99-sol` in them.
  4. Release feeds can discover IDs directly. Green alerts require explicit availability evidence.
  5. A scan that fails, or finds no model that is already known, counts as a failure. It is retried
     on the next run and never saved as "no models".

Frontier Scout by imYash973.
"""

from __future__ import annotations

import base64
import concurrent.futures
import functools
import hashlib
import html
import io
import re
import tarfile
import threading
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Iterable, Optional

try:
    from compression import zstd  # Python 3.14+
except ImportError:
    zstd = None

from internal_signals import record_build
from common import AlertEvent, USER_AGENT, http_get, http_get_json, http_get_text, utc_now_iso

Finding = dict[str, str]          # {"file": ..., "snippet": ...}
Findings = dict[str, Finding]     # canonical model ID -> where it was found


class SourceError(RuntimeError):
    """An official source could not be read or verified."""


class VersionGone(SourceError):
    """An artifact is missing at its published URL, possibly temporarily."""


class AccessDenied(SourceError):
    """A published build may become accessible on a later scan."""


# ---------------------------------------------------------------------------
# Model ID grammar
# ---------------------------------------------------------------------------

_WORDS = rb"(?:-[a-z][a-z0-9]{1,14})"
_DATE = rb"(?:-(?:20\d{6}|20\d\d-\d\d-\d\d|\d\d-20\d\d|\d\d-\d\d))?"

# IDs that carry a version number. Safe to read from any official file.
VERSIONED: dict[str, bytes] = {
    "anthropic": (
        rb"claude-(?:[a-z]{3,12}-\d{1,2}(?:[-.]\d{1,2}(?!\d))?|\d(?:-\d)?-[a-z]{3,12})"
        rb"(?:-20\d{6})?" + _WORDS + rb"{0,2}(?:-v\d)?"
    ),
    "openai": (
        rb"(?:gpt-\d(?:\.\d{1,2})?o?" + _WORDS + rb"{0,3}" + _DATE
        + rb"|gpt-(?:image|realtime|audio|live|oss|transcribe)-\d{1,3}(?:\.\d)?b?" + _WORDS + rb"{0,2}" + _DATE
        + rb"|sora-\d(?:\.\d)?" + _WORDS + rb"{0,2}" + _DATE + rb")"
    ),
    "google": (
        rb"(?:gemini-\d(?:\.\d{1,2})?" + _WORDS + rb"{1,6}(?:-\d+b)?(?:-exp)?(?:-\d{3,4})?" + _DATE
        + rb"|gemini-embedding-(?:\d{3}|exp)" + _DATE + rb"|gemini-exp-\d{4}|lyria-realtime-exp|gemma-\dn(?:-[a-z0-9]{1,14}){1,4}"
        + rb"|gemini-[a-z]{2,12}" + _WORDS + rb"{0,2}-\d(?:\.\d)?" + _WORDS + rb"{0,3}" + _DATE
        + rb"|(?:veo|imagen|lyria|gemma)-\d(?:\.\d)?(?:-[a-z0-9]{1,14}){0,4}" + _DATE + rb")"
    ),
    "meta": rb"(?:muse-[a-z]{3,12}(?:-[a-z]{3,12})?-\d\.\d" + _WORDS + rb"{0,2}|llama-\d(?:\.\d)?(?:-[a-z0-9]{2,14}){1,4})",
    "open_weights": (
        rb"(?:deepseek-(?:flash|chat|reasoner|coder)|deepseek-[vr]\d(?:\.\d)?(?!\d)(?:-[a-z0-9]{2,14}){0,3}"
        rb"|qwen\d(?:\.\d)?(?:-[a-z0-9]{2,14}){1,4}|qwen-[a-z]{2,12}-\d(?:\.\d)?(?:-[a-z0-9]{2,14}){0,3})"
    ),
    "xai": (
        rb"(?:grok-[1-9](?:[.-]\d{1,2}(?!\d))?(?:-(?:[a-z][a-z0-9]{1,14}|\d{4}(?!\d))){0,5}"
        rb"|grok(?:-[a-z]{3,12}){1,3}-\d(?:\.\d)?(?!\d)" + _WORDS + rb"{0,2})"
    ),
    "moonshot": (rb"(?:kimi-k\d{1,2}(?:[.-]\d(?!\d))?(?:-(?:[a-z][a-z0-9]{1,14}|\d{4}(?!\d))){0,4}"
                 rb"|kimi-(?:latest|thinking-preview)|moonshot-v\d+-(?:auto|\d+k(?:-vision-preview)?))"),
}

# Codename-style IDs without a version, such as `gemini-helium` or `gpt-daybreak-red-latest`. Too close
# to ordinary strings to trust everywhere, so only files that define the lab's model list may add them.
CODENAMES: dict[str, bytes] = {
    "openai": (
        rb"(?:(?:gpt|chatgpt|codex)(?:-[a-z][a-z0-9]{1,14}){1,3}|o\d(?:-[a-z]{2,10}){0,3}"
        rb"|(?:babbage|davinci)-\d{3}|chatgpt-\d(?:\.\d+)?o?-latest|computer-use-preview"
        rb"|(?:omni|text)-moderation(?:-latest|-stable)?|text-embedding-(?:\d+-(?:small|large)|ada-\d+)"
        rb"|tts-\d+(?:-hd)?|whisper-\d+)" + _DATE
    ),
    "google": rb"(?:gemini|nano-banana)(?:-[a-z][a-z0-9]{2,14}){1,3}",
}

# Real products, beta headers and placeholders that fit the grammar but are not models.
NOT_MODELS = re.compile(
    r"^(?:claude-(?:code|desktop|agent|api|sdk|cli|web|app|tag|plugin|skill|user|test)-"
    r"|gemini-(?:cli|ide|api|test|sandbox|extension|code|runtime|enterprise|project|app)\b"
    r"|(?:gpt|codex|chatgpt|gemini)-(?:test|synthetic|foo|bar|dev|local|custom|example|model|models|default|account|cli|api)\b"
    r"|grok-(?:pager|shell|cli|update|install|desktop|web|bot|agent|config|sdk|api|test)-"
    r"|.*-(?:quickstart|update|filled|outline|icon|base|md|json|html|js|ts|png|svg|test|tests|example|models|model|guide|prompting)$)"
)

TEST_PATH = re.compile(
    r"(?:^|/)(?:tests?|__tests__|testing|test[-_]?utils|testdata|fixtures?|mocks?|__mocks__|evals?|examples?|samples?"
    r"|docs?|benchmarks?|snapshots?|integration-tests|\.github)(?:/|$)"
    r"|(?:[._-]tests?|\.spec|_test|\.integration)\.[a-z]+$|(?:^|/)(?:test_[^/]*|tests?\.rs|conftest\.py)$"
    r"|(?:CHANGELOG|README|HISTORY|CONTRIBUTING)[^/]*$|\.(?:map|snap|lock|png|jpg|svg|wasm|woff2?)$",
    re.IGNORECASE,
)

_QUOTE = rb"[\"'`]"
_VENDOR = rb"(?:(?:[a-z]{2,6}\.)?(?:anthropic|openai|google|meta|x-ai|xai|moonshotai|moonshot)[./])?"
_LEFT_BINARY = rb"(?<![A-Za-z0-9_.\-])"
_RIGHT_BINARY = rb"(?=[\"'`\x00\s,;:)\]}|@<]|\.md[\"'`\x00\s)])"
_LEFT_DOC = rb"(?<![A-Za-z0-9_.\-#])"
_RIGHT_DOC = rb"(?![A-Za-z0-9_\-]|\.[0-9])"


@functools.lru_cache(maxsize=None)
def _pattern(provider: str, mode: str) -> re.Pattern[bytes]:
    body = VERSIONED[provider]
    if mode == "typed" and provider in CODENAMES:
        body = rb"(?:" + body + rb"|" + CODENAMES[provider] + rb")"
    if mode in ("typed", "code"):
        return re.compile(rb"(?<=[\"'`])" + _VENDOR + rb"(" + body + rb")(?=" + _QUOTE + rb"|@20)")
    if mode == "enum":  # YAML enum entries are not quoted
        return re.compile(rb"^\s*-\s+[\"']?(" + VERSIONED[provider] + rb"|" + CODENAMES[provider] + rb")[\"']?\s*$", re.M)
    if mode == "binary":
        return re.compile(_LEFT_BINARY + _VENDOR + rb"(" + body + rb")" + _RIGHT_BINARY)
    if mode == "rust":  # strings have no end marker here, so only IDs inside quoted or written text are certain
        return re.compile(rb"(?<=[\"'`\s])" + _VENDOR + rb"(" + body + rb")(?=[\"'`\s,;)\]\[}])")
    if mode == "docs":
        if provider in CODENAMES:  # in prose a codename must be written as code or as a models/ path
            body = body + rb"|(?:(?<=`)|(?<=/models/)|(?<=models/))" + CODENAMES[provider] + rb"(?=[`)\s\"])"
        return re.compile(_LEFT_DOC + rb"(" + body + rb")" + _RIGHT_DOC)
    raise ValueError(mode)


def canonical_id(raw: str) -> str:
    """Collapse dated snapshots and cloud spellings onto one model ID."""
    s = raw.lower().split("@")[0]
    s = re.sub(r"\.md$", "", s)
    if not re.fullmatch(r"deepseek-v\d", s):  # here the v is the model's own version
        s = re.sub(r"-v\d$", "", s)
    if s.startswith(("claude-", "gpt-", "gemini-")):
        s = re.sub(r"-(?:minimal|low|medium|high|xhigh)$", "", s)  # reasoning effort, not a model
    s = re.sub(r"-(?:20\d{6}|20\d\d-\d\d-\d\d|\d\d-20\d\d|\d\d-\d\d)$", "", s)
    if s.startswith("claude-"):
        s = re.sub(r"-latest$", "", s.replace(".", "-"))
    if s.startswith(("grok-", "kimi-")) and s not in {"grok-latest", "kimi-latest"}:
        s = re.sub(r"^(grok-\d|kimi-k\d{1,2})-(\d{1,2})(?=-|$)", r"\1.\2", s)  # grok-4-7 is grok-4.7
        s = re.sub(r"(?:-latest|-\d{4})$", "", s)
    return s


def _snippet(buf: bytes, start: int, end: int, pad: int = 60) -> str:
    text = buf[max(0, start - pad): end + pad].decode("utf-8", "replace")
    return re.sub(r"\s+", " ", re.sub(r"[^\x20-\x7e]+", " ", text)).strip()


def extract_ids(buf: bytes, provider: str, mode: str, where: str = "") -> Findings:
    """Return every well-formed model ID in `buf`, with the text around its first appearance."""
    found: Findings = {}
    for m in _pattern(provider, mode).finditer(buf):
        mid = canonical_id(m.group(1).decode("ascii"))
        if mid in found or NOT_MODELS.match(mid):
            continue
        found[mid] = {"file": where, "snippet": _snippet(buf, m.start(1), m.end(1))}
        if mode in ("binary", "rust"):
            found[mid]["mode"] = mode
    return found


def is_glued(mid: str, known: Iterable[str]) -> bool:
    """True for `gemini-3.5-flash-liteinvalid`: a known ID with the next string in the binary stuck to it."""
    return any(mid != k and mid.startswith(k) and mid[len(k)].isalpha() for k in known)


def unclear_ids(buf: bytes, provider: str, known: set[str]) -> dict[str, str]:
    """Names in a compiled binary that look new but whose end cannot be read with certainty.

    Go and Rust store strings back to back with no separator, so these are listed for a person to
    check and never raise an alert.
    """
    vendor = {"google": rb"gemini", "openai": rb"gpt", "anthropic": rb"claude", "xai": rb"grok"}[provider]
    out: dict[str, str] = {}
    for m in re.finditer(rb"(?<![a-z0-9_.\-])" + vendor + rb"-\d[a-z0-9.\-]{2,48}", buf):
        text = m.group(0).decode("ascii")
        base = max((k for k in known if text.startswith(k)), key=len, default="")
        rest = text[len(base):]
        if base and (not re.match(r"[-.][a-z0-9]", rest) or re.match(r"-(?:minimal|low|medium|high|xhigh)", rest)):
            continue
        if re.match(VERSIONED[provider], m.group(0)) and canonical_id(text) not in known:
            out.setdefault(text, _snippet(buf, m.start(), m.end(), 30))
    return out


# ---------------------------------------------------------------------------
# Download and verification
# ---------------------------------------------------------------------------

def fetch(url: str, timeout: int = 60) -> bytes:
    status, data = http_get(url, timeout=timeout)
    if status in (404, 410):
        raise VersionGone(f"HTTP {status} from {url}")
    if status != 200 or not data:
        raise SourceError(f"HTTP {status} from {url}")
    return data


def fetch_ranges(url: str, size: int, workers: int = 6, timeout: int = 120) -> bytes:
    """Download a large file in parallel, then join it so nothing is split at a chunk border."""
    step = max(1, -(-size // workers))

    def part(start: int) -> bytes:
        end = min(size, start + step) - 1
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Range": f"bytes={start}-{end}"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
        if len(data) != end - start + 1:
            raise SourceError(f"Short read from {url}")
        return data

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return b"".join(pool.map(part, range(0, size, step)))


def check_digest(data: bytes, algo: str, expected: str, url: str) -> str:
    """Compare with the publisher's checksum (hex, or base64 as npm and Electron publish it)."""
    digest = hashlib.new(algo, data)
    if expected.lower() != digest.hexdigest() and expected != base64.b64encode(digest.digest()).decode():
        raise SourceError(f"{algo} mismatch for {url}")
    return algo.upper().replace("SHA", "SHA-")


class RemoteFile(io.RawIOBase):
    """Read-only HTTP file, so single members can be pulled out of a very large ZIP."""

    def __init__(self, url: str) -> None:
        self.url, self.pos = url, 0
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as resp:
            self.size = int(resp.headers["Content-Length"])

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        self.pos = offset + (0, self.pos, self.size)[whence]
        return self.pos

    def readinto(self, buf: Any) -> int:
        if self.pos >= self.size:
            return 0
        end = min(self.size, self.pos + len(buf)) - 1
        req = urllib.request.Request(self.url, headers={"User-Agent": USER_AGENT, "Range": f"bytes={self.pos}-{end}"})
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = resp.read()
        buf[: len(data)] = data
        self.pos += len(data)
        return len(data)


# ---------------------------------------------------------------------------
# Scanners: bytes in, model IDs out
# ---------------------------------------------------------------------------

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"

CLAUDE_EXTRAS = {
    "doc_guides": re.compile(rb"prompting-claude-[a-z]{3,12}-[0-9][0-9a-z-]{0,20}\.md"),
    "prompt_bundles": re.compile(rb"\b[a-z][a-z0-9_]{2,40}_prompt_bundle\b"),
    "fast_mode_flags": re.compile(rb"\b(?:opus|sonnet|haiku|fable|mythos)[0-9]{1,3}[A-Z][A-Za-z0-9_]{3,40}\b"),
}


def zstd_frames(data: bytes) -> Iterable[bytes]:
    """Decompress every complete zstd frame embedded in a binary."""
    if zstd is None:
        raise SourceError("Python 3.14+ is needed to read compressed docs inside Claude Code")
    pos = data.find(ZSTD_MAGIC)
    while pos != -1:
        for window in (2_000_000, 40_000_000):
            dec = zstd.ZstdDecompressor()
            try:
                out = dec.decompress(data[pos: pos + window])
            except zstd.ZstdError:
                break
            if dec.eof:
                if len(out) >= 64:
                    yield out
                break
        pos = data.find(ZSTD_MAGIC, pos + 4)


def scan_claude_build(data: bytes) -> tuple[Findings, dict[str, list[str]]]:
    extras: dict[str, set[str]] = {k: set() for k in CLAUDE_EXTRAS}
    found: Findings = {}
    for where, buf in [("claude", data)] + [("claude (embedded docs)", f) for f in zstd_frames(data)]:
        for mid, ev in extract_ids(buf, "anthropic", "binary", where).items():
            found.setdefault(mid, ev)
        for key, pat in CLAUDE_EXTRAS.items():
            extras[key].update(m.decode("ascii") for m in pat.findall(buf))
    for guide in extras["doc_guides"]:
        mid = canonical_id(guide.removeprefix("prompting-"))
        found.setdefault(mid, {"file": "claude (embedded docs)", "snippet": guide})
    return found, {k: sorted(v) for k, v in extras.items()}


_RUST_TEST = rb"#\[\s*cfg\s*\(\s*test\s*\)\s*\]\s*(?:#\[[^\]]*\]\s*)*(?:pub(?:\([^)]*\))?\s+)?mod\s+\w+\s*\{"
_RUST_TOKEN = re.compile(
    rb"(?P<test>" + _RUST_TEST + rb")|//[^\n]*|/\*"
    rb'|b?r(?P<hash>#+)".*?"(?P=hash)|"(?:\\.|[^"\\]++)*"'
    rb"|'(?:\\.|[^'\\\n])'|[{}]", re.S,
)
_RUST_COMMENT = re.compile(rb"/\*|\*/")


def _strip_rust_tests(buf: bytes) -> bytes:
    """Remove only inline test modules. Ignore braces in literals and nested comments."""
    if not re.search(_RUST_TEST, buf):
        return buf
    kept = []
    start = pos = depth = 0
    while token := _RUST_TOKEN.search(buf, pos):
        pos = token.end()
        if token[0] == b"/*":
            comments = 1
            while comments and (mark := _RUST_COMMENT.search(buf, pos)):
                comments += 1 if mark[0] == b"/*" else -1
                pos = mark.end()
            if comments:
                break
        elif token["test"]:
            if not depth:
                kept.append(buf[start:token.start()])
            depth += 1
        elif depth and token[0] == b"{":
            depth += 1
        elif depth and token[0] == b"}":
            depth -= 1
            if not depth:
                start = pos
    if not depth:
        kept.append(buf[start:])
    return b"\n".join(kept)


def scan_archive(data: bytes, provider: str, typed: str = "", only: str = "") -> Findings:
    """Scan an npm/PyPI/GitHub archive. `typed` marks files that define the lab's model list."""
    found: Findings = {}
    typed_re, only_re = re.compile(typed or r"(?!)"), re.compile(only or "")

    def wanted(rel: str) -> bool:
        return not TEST_PATH.search(rel) and bool(only_re.search(rel))

    def add(rel: str, buf: bytes) -> None:
        if rel.endswith(".rs"):
            buf = _strip_rust_tests(buf)
        for mid, ev in extract_ids(buf, provider, "typed" if typed_re.search(rel) else "code", rel).items():
            found.setdefault(mid, ev)

    if data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for info in zf.infolist():
                if not info.is_dir() and wanted(info.filename):
                    add(info.filename, zf.read(info))
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
            for member in tf:
                rel = member.name.split("/", 1)[-1]
                if member.isfile() and wanted(rel) and (fh := tf.extractfile(member)):
                    with fh:
                        add(rel, fh.read())
    return found


def scan_compiled(files: Iterable[tuple[str, bytes]], provider: str) -> tuple[Findings, dict[str, str]]:
    """Scan compiled programs. Returns certain IDs, and unclear ones that need a person to look."""
    found: Findings = {}
    unclear: dict[str, str] = {}
    for name, buf in files:
        for mid, ev in extract_ids(buf, provider, "binary", name).items():
            found.setdefault(mid, ev)
        unclear.update(unclear_ids(buf, provider, set(found)))
    for mid in list(found):
        if is_glued(mid, found):
            unclear[mid] = found.pop(mid)["snippet"]
    return found, unclear


def tar_files(data: bytes, min_size: int = 100_000) -> Iterable[tuple[str, bytes]]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
        for member in tf:
            if member.isfile() and member.size > min_size and (fh := tf.extractfile(member)):
                yield member.name, fh.read()


def scan_app_zip(url: str, provider: str, members: str) -> Findings:
    """Read only the app code out of a desktop app ZIP. Each member's CRC is checked on read."""
    want, found = re.compile(members), {}
    with zipfile.ZipFile(io.BufferedReader(RemoteFile(url), 16 << 20)) as zf:
        names = [i.filename for i in zf.infolist() if want.search(i.filename)]
        if not names:
            raise SourceError(f"App layout changed: no {members} in {url}")
        for name in names:
            for mid, ev in extract_ids(zf.read(name), provider, "code", name).items():
                found.setdefault(mid, ev)
    return found


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------

@dataclass
class Version:
    name: str
    published: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ScanResult:
    ids: Findings
    verified: str = ""
    url: str = ""
    extras: dict[str, list[str]] = field(default_factory=dict)
    unclear: dict[str, str] = field(default_factory=dict)


@dataclass
class Source:
    id: str
    provider: str
    label: str
    versions: Callable[[], list[Version]]            # oldest first
    scan: Callable[[Version], ScanResult]
    heavy: bool = False
    page: bool = False                               # a live page: one rolling version
    feed_url: str = ""


def _iso(ts: str) -> str:
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = parsedate_to_datetime(ts)
        except (TypeError, ValueError):
            return ts
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _npm(package: str) -> dict[str, Any]:
    status, data = http_get_json(f"https://registry.npmjs.org/{package}", timeout=40)
    if status != 200 or not isinstance(data, dict) or not data.get("versions"):
        raise SourceError(f"npm registry HTTP {status} for {package}")
    return data


def _keep(ids: Findings, own: str) -> Findings:
    """A lab's tool can list other labs' models too. `own` limits it to the names that lab decides."""
    return {m: e for m, e in ids.items() if m.startswith(own)}


def npm_source(sid: str, provider: str, package: str, typed: str = "", own: str = "", heavy: bool = False) -> Source:
    def versions() -> list[Version]:
        data = _npm(package)
        out = [
            Version(v, _iso(data["time"].get(v, "")), {"url": d["dist"]["tarball"], "integrity": d["dist"].get("integrity", "")})
            for v, d in data["versions"].items()
        ]
        return sorted(out, key=lambda v: v.published)

    def scan(v: Version) -> ScanResult:
        blob = fetch(v.meta["url"], timeout=120)
        algo, _, want = v.meta["integrity"].partition("-")
        verified = check_digest(blob, algo, want, v.meta["url"]) if want else ""
        return ScanResult(_keep(scan_archive(blob, provider, typed), own), verified, f"https://www.npmjs.com/package/{package}/v/{v.name}")

    return Source(sid, provider, f"{package} (npm)", versions, scan, heavy=heavy)


def pypi_source(sid: str, provider: str, package: str, typed: str = "") -> Source:
    def versions() -> list[Version]:
        status, data = http_get_json(f"https://pypi.org/pypi/{package}/json", timeout=40)
        if status != 200 or not data:
            raise SourceError(f"PyPI HTTP {status} for {package}")
        out = []
        for name, files in data["releases"].items():
            files = [f for f in files if not f.get("yanked")]
            pick = next((f for f in files if f["packagetype"] == "sdist"), files[0] if files else None)
            if pick:
                out.append(Version(name, _iso(pick["upload_time_iso_8601"]), {"url": pick["url"], "sha256": pick["digests"]["sha256"]}))
        return sorted(out, key=lambda v: v.published)

    def scan(v: Version) -> ScanResult:
        blob = fetch(v.meta["url"], timeout=120)
        verified = check_digest(blob, "sha256", v.meta["sha256"], v.meta["url"])
        return ScanResult(scan_archive(blob, provider, typed), verified, f"https://pypi.org/project/{package}/{v.name}/")

    return Source(sid, provider, f"{package} (PyPI)", versions, scan)


def github_source(sid: str, provider: str, repo: str, branch: str = "main", typed: str = "", only: str = "") -> Source:
    """The lab's own repository, which usually shows a change before the package ships."""

    def versions() -> list[Version]:
        feed = fetch(f"https://github.com/{repo}/commits/{branch}.atom", timeout=30).decode("utf-8", "replace")
        m = re.search(r"Commit/([0-9a-f]{40}).*?<updated>([^<]+)</updated>", feed, re.S)
        if not m:
            raise SourceError(f"No commits in the feed for {repo}@{branch}")
        return [Version(m.group(1)[:12], _iso(m.group(2)), {"sha": m.group(1)})]

    def scan(v: Version) -> ScanResult:
        blob = fetch(f"https://codeload.github.com/{repo}/tar.gz/{v.meta['sha']}", timeout=120)
        return ScanResult(scan_archive(blob, provider, typed, only), "", f"https://github.com/{repo}/tree/{v.meta['sha']}")

    label = f"github.com/{repo}" + ("" if branch == "main" else f" ({branch} branch)")
    return Source(sid, provider, label, versions, scan)


def docs_source(sid: str, provider: str, label: str, url: str, pattern: str = "", own: str = "") -> Source:
    """An official model page. The version is a hash of the IDs on it, so layout changes are ignored."""

    def read() -> Findings:
        blob = fetch(url, timeout=60)
        if pattern:
            return {
                canonical_id(m.group(1).decode()): {"file": url, "snippet": _snippet(blob, m.start(1), m.end(1))}
                for m in re.finditer(pattern.encode(), blob) if not NOT_MODELS.match(canonical_id(m.group(1).decode()))
            }
        return _keep(extract_ids(blob, provider, "docs", url), own)

    cache: dict[str, Findings] = {}

    def versions() -> list[Version]:
        cache["ids"] = read()
        digest = hashlib.sha256("\n".join(sorted(cache["ids"])).encode()).hexdigest()[:12]
        return [Version(digest, utc_now_iso())]

    return Source(sid, provider, label, versions, lambda v: ScanResult(cache["ids"], "", url), page=True)


# --- Claude Code: Anthropic's own release bucket, including builds that are not public yet ---

CLAUDE_RELEASES = "https://downloads.claude.ai/claude-code-releases"


def claude_manifest(version: str) -> Optional[dict[str, Any]]:
    status, man = http_get_json(f"{CLAUDE_RELEASES}/{version}/manifest.json")
    if status == 403:
        raise AccessDenied(f"Claude Code manifest {version}: HTTP 403")
    if status in (404, 410):
        return None
    if status != 200 or not isinstance(man, dict):
        raise SourceError(f"Claude Code manifest {version}: HTTP {status}")
    return man


def _staged_candidates(newest: str) -> list[str]:
    major, minor, patch = (int(x) for x in newest.split("."))
    return [f"{major}.{minor}.{patch + d}" for d in range(1, 6)] + [f"{major}.{minor + 1}.0", f"{major + 1}.0.0"]


def claude_candidates(latest: str, tags: dict[str, str]) -> list[str]:
    def key(version: str) -> tuple[int, ...]:
        return tuple(map(int, version.split(".")))

    candidates = set(_staged_candidates(latest))
    candidates.update(v for v in tags.values() if re.fullmatch(r"\d+\.\d+\.\d+", v) and key(v) > key(latest))
    return sorted(candidates, key=key)


def probe_builds(candidates: list[str], probe: Callable[[str], Optional[dict]]) -> tuple[dict[str, dict], list[str]]:
    """Keep successful probes in version order even when a neighbour times out."""
    found, errors = {}, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {v: pool.submit(probe, v) for v in candidates}
        for v, job in jobs.items():
            try:
                if result := job.result():
                    found[v] = result
            except Exception as exc:
                errors.append(f"{v}: {type(exc).__name__}: {exc}"[:200])
    return found, errors


class ClaudeReleases:
    """Share the registry and manifest reads between the two workers of one scan."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._registry = None
        self._manifests: dict[str, concurrent.futures.Future] = {}

    def registry(self) -> dict[str, Any]:
        with self._lock:
            if self._registry is None:
                self._registry = _npm("@anthropic-ai/claude-code")
            return self._registry

    def manifest(self, version: str) -> dict[str, Any] | None:
        # Only the first caller does I/O. Other versions can proceed independently.
        with self._lock:
            pending = self._manifests.get(version)
            if pending is None:
                pending = self._manifests[version] = concurrent.futures.Future()
                owner = True
            else:
                owner = False
        if owner:
            try:
                try:
                    result = claude_manifest(version)
                except AccessDenied:
                    if self._registry is None or version in self._registry["versions"]:
                        raise
                    result = None
            except BaseException as exc:
                pending.set_exception(exc)
                raise
            pending.set_result(result)
        return pending.result()


def claude_code_versions(releases: ClaudeReleases | None = None) -> list[Version]:
    releases = releases or ClaudeReleases()
    data = releases.registry()
    out = [Version(v, _iso(data["time"].get(v, ""))) for v in data["versions"] if re.fullmatch(r"\d+\.\d+\.\d+", v)]
    out.sort(key=lambda v: tuple(int(x) for x in v.name.split(".")))
    if not out:
        return []
    candidates = claude_candidates(out[-1].name, data.get("dist-tags", {}))
    manifests, errors = probe_builds(candidates, releases.manifest)
    if errors:
        out[-1].meta["probe_errors"] = errors
    for cand, man in manifests.items():
        out.append(Version(cand, _iso(man.get("buildDate", "")), {"staged": True, "manifest": man}))
    return out


def _claude_scan(v: Version, releases: ClaudeReleases | None = None) -> ScanResult:
    version = v.name
    man = v.meta.get("manifest") or (releases or ClaudeReleases()).manifest(version)
    if man is None:
        raise VersionGone(f"Claude Code {version} is no longer in the release bucket")
    platform = "linux-x64" if "linux-x64" in man["platforms"] else next(iter(man["platforms"]))
    info = man["platforms"][platform]
    url = f"{CLAUDE_RELEASES}/{version}/{platform}/{info['binary']}"
    blob = fetch_ranges(url, int(info["size"]))
    verified = check_digest(blob, "sha256", info["checksum"], url)
    ids, extras = scan_claude_build(blob)
    return ScanResult(ids, verified, f"{CLAUDE_RELEASES}/{version}/manifest.json", extras)


def claude_source(releases: ClaudeReleases | None = None) -> Source:
    return Source("claude_code", "anthropic", "Claude Code build", lambda: claude_code_versions(releases),
                  lambda v: _claude_scan(v, releases), heavy=True)


# --- Grok CLI: xAI's own release bucket, including alpha builds and builds that are not announced yet ---

GROK_RELEASES = "https://storage.googleapis.com/grok-build-public-artifacts/cli"


def _grok_url(version: str) -> str:
    return f"{GROK_RELEASES}/grok-{version}-linux-x86_64"


def _head(url: str, *, probe: bool = False) -> Optional[dict[str, str]]:
    """Response headers, or None when the file does not exist."""
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            out: dict[str, str] = {}
            for k, v in resp.headers.items():  # x-goog-hash is sent twice
                out[k.lower()] = f"{out[k.lower()]},{v}" if k.lower() in out else v
            return out
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code in (404, 410) or (probe and exc.code == 403):
            return None
        raise SourceError(f"HTTP {exc.code} from {url}") from exc


def grok_versions() -> list[Version]:
    data = _npm("@xai-official/grok")
    out = [Version(v, _iso(data["time"].get(v, ""))) for v in data["versions"]
           if re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", v)]
    if not out:
        return []
    out.sort(key=lambda v: v.published)
    # Probe numeric releases only, even when the most recent publish was an alpha.
    stable = [v.name for v in out if "-" not in v.name]
    newest = max(stable or [out[-1].name.partition("-")[0]], key=lambda n: tuple(map(int, n.split("."))))
    heads, errors = probe_builds(_staged_candidates(newest), lambda v: _head(_grok_url(v), probe=True))
    if errors:
        out[-1].meta["probe_errors"] = errors
    for cand, head in heads.items():
        out.append(Version(cand, _iso(head.get("last-modified", "")), {"staged": True, "head": head}))
    return out


def scan_rust(data: bytes, provider: str, where: str) -> tuple[Findings, dict[str, str]]:
    found = extract_ids(data, provider, "rust", where)
    return found, unclear_ids(data, provider, set(found))


def _grok_scan(v: Version) -> ScanResult:
    url = _grok_url(v.name)
    head = v.meta.get("head") or _head(url)
    if head is None:
        raise VersionGone(f"Grok {v.name} is not in the release bucket")
    blob = fetch_ranges(url, int(head["content-length"]))
    md5 = re.search(r"md5=([A-Za-z0-9+/=]+)", head.get("x-goog-hash", ""))
    verified = check_digest(blob, "md5", md5.group(1), url) if md5 else ""
    ids, unclear = scan_rust(blob, "xai", "grok")
    page = url if v.meta.get("staged") else f"https://www.npmjs.com/package/@xai-official/grok/v/{v.name}"
    return ScanResult(ids, verified, page, unclear=unclear)


# --- Desktop apps and Antigravity ---

def _claude_desktop_versions() -> list[Version]:
    status, data = http_get_json("https://downloads.claude.ai/releases/darwin/universal/RELEASES.json")
    if status != 200 or not data:
        raise SourceError(f"Claude Desktop feed HTTP {status}")
    return [Version(r["version"], _iso(r["updateTo"]["pub_date"]), {"url": r["updateTo"]["url"]}) for r in data["releases"]]


def _codex_app_versions() -> list[Version]:
    feed = fetch("https://persistent.oaistatic.com/codex-app-prod/appcast.xml").decode("utf-8", "replace")
    out = []
    for item in re.findall(r"<item>(.*?)</item>", feed, re.S):
        title = re.search(r"<title>([^<]+)", item)
        url = re.search(r'url="(https://[^"]+\.zip)"', item)
        date = re.search(r"<pubDate>([^<]+)", item)
        if title and url:
            out.append(Version(title.group(1).strip(), _iso(date.group(1)) if date else "", {"url": url.group(1)}))
    if not out:
        raise SourceError("Codex app feed has no releases")
    return sorted(out, key=lambda v: v.published)


def _app_source(sid: str, provider: str, label: str, versions: Callable[[], list[Version]], members: str) -> Source:
    return Source(sid, provider, label, versions, lambda v: ScanResult(scan_app_zip(v.meta["url"], provider, members), "", v.meta["url"]), heavy=True)


def _antigravity_cli_versions() -> list[Version]:
    url = "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json"
    status, man = http_get_json(url)
    if status != 200 or not man:
        raise SourceError(f"Antigravity CLI manifest HTTP {status}")
    return [Version(man["version"], "", {"url": man["url"], "sha512": man["sha512"]})]


def _antigravity_cli_scan(v: Version) -> ScanResult:
    blob = fetch(v.meta["url"], timeout=120)
    verified = check_digest(blob, "sha512", v.meta["sha512"], v.meta["url"])
    ids, unclear = scan_compiled(tar_files(blob), "google")
    return ScanResult(ids, verified, v.meta["url"], unclear=unclear)


def _antigravity_app_versions() -> list[Version]:
    url = "https://antigravity-hub-auto-updater-974169037036.us-central1.run.app/manifest/latest-arm64-mac.yml"
    text = fetch(url).decode("utf-8", "replace")
    fields = dict(re.findall(r"^\s*(?:- )?(version|url|sha512|size): (\S+)", text, re.M))
    if not {"version", "url", "sha512", "size"} <= fields.keys():
        raise SourceError("Antigravity desktop manifest changed format")
    return [Version(fields["version"], "", fields)]


def _antigravity_app_scan(v: Version) -> ScanResult:
    blob = fetch_ranges(v.meta["url"], int(v.meta["size"]))
    verified = check_digest(blob, "sha512", v.meta["sha512"], v.meta["url"])
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        names = [i.filename for i in zf.infolist() if re.search(r"/(?:language_server[^/]*|app\.asar)$", i.filename)]
        ids, unclear = scan_compiled(((n, zf.read(n)) for n in names), "google")
    return ScanResult(ids, verified, v.meta["url"], unclear=unclear)


def _openapi_source() -> Source:
    base = github_source("openai_openapi", "openai", "openai/openai-openapi")

    def scan(v: Version) -> ScanResult:
        blob = fetch(f"https://raw.githubusercontent.com/openai/openai-openapi/{v.meta['sha']}/openapi.yaml")
        return ScanResult(extract_ids(blob, "openai", "enum", "openapi.yaml"), "", f"https://github.com/openai/openai-openapi/blob/{v.meta['sha']}/openapi.yaml")

    base.scan, base.label = scan, "OpenAI API spec (openapi.yaml)"
    return base


OPENAI_TYPES = r"(?:^|/)resources/.*\.d\.ts$|(?:^|/)src/resources/.*\.ts$|(?:^|/)openai/types/.*\.py$|models-manager/models\.json$"
GOOGLE_TYPES = r"(?:^|/)dist/genai\.d\.ts$|(?:^|/)src/gaos/models/.*\.ts$|_gaos/types/.*\.py$|(?:^|/)_interactions/.*\.py$"

# News feeds rotate. A valid issue can have no models in common with the last one.
def _feed_text(url: str, raw: str) -> str:
    if url.endswith(".xml"):
        items = ET.fromstring(raw).findall(".//item")
        if not items:
            raise SourceError("empty news feed")
        raw = "\n".join(item.findtext(key) or "" for item in items for key in ("title", "description"))
    elif not raw.strip() or re.match(r"\s*<(?:!doctype|html)", raw, re.I):
        raise SourceError("expected a nonempty Markdown feed")
    # Link paths and slugs often append words like 'quickstart' to the model ID.
    raw = re.sub(r"\[([^\]\n]+)\]\([^)]+\)", r"\1", raw)
    raw = re.sub(r"https?://\S+|<[^>]+>", " ", raw)
    return html.unescape(raw)


_DISPLAY_MODEL = re.compile(
    r"\b(?:Claude (?:Opus|Sonnet|Haiku|Fable|Mythos) |Kimi K|Grok |GPT[- ])\d{1,2}(?:\.\d{1,2})?"
    r"(?: (?:Pro|Flash|Fast|Mini|Nano|Max|Codex|Thinking|Preview|Turbo|Code|Lite|Ultra|Astra|Terra|Sol|Luna|Cyber)){0,3}(?![\w-]|\.\d)", re.I
)


def _feed_ids(provider: str, url: str, text: str) -> Findings:
    # Normalize display names before extraction so GPT-9 Mini cannot also emit GPT-9.
    def slug(m: re.Match) -> str:
        return m[0].lower().replace(" ", "-")

    body = _DISPLAY_MODEL.sub(slug, text)
    return extract_ids(body.encode(), provider, "docs", url)


def announcement_source(sid: str, provider: str, label: str, url: str,
                        cache: dict[str, str] | None = None) -> Source:
    def versions() -> list[Version]:
        blob = fetch(url, timeout=45)
        if blob[:2] == b"\x1f\x8b":
            blob = zlib.decompress(blob, 31)
        text = _feed_text(url, blob.decode("utf-8", "replace"))
        if cache is not None:
            cache[url] = text
        # Wording can change from a mention to a release without changing IDs.
        digest = hashlib.sha256(text.encode()).hexdigest()[:12]
        return [Version(digest, utc_now_iso(), {"text": text})]

    def scan(v: Version) -> ScanResult:
        return ScanResult(_feed_ids(provider, url, v.meta["text"]), url=url)

    return Source(sid, provider, label, versions, scan, page=True, feed_url=url)


SOURCES: list[Source] = [
    claude_source(),
    _app_source("claude_desktop", "anthropic", "Claude desktop app", _claude_desktop_versions, r"/Resources/(?:app|ion-dist)\.asar$"),
    npm_source("claude_agent_sdk", "anthropic", "@anthropic-ai/claude-agent-sdk"),
    npm_source("anthropic_npm", "anthropic", "@anthropic-ai/sdk"),
    pypi_source("anthropic_pypi", "anthropic", "anthropic"),
    github_source("anthropic_github", "anthropic", "anthropics/anthropic-sdk-typescript"),
    docs_source("claude_docs", "anthropic", "Claude model docs", "https://platform.claude.com/docs/en/models/overview.md"),

    github_source("codex_github", "openai", "openai/codex", typed=OPENAI_TYPES, only=r"^codex-rs/"),
    _app_source("codex_app", "openai", "Codex desktop app", _codex_app_versions, r"/Resources/(?:app|webview)\.asar$"),
    npm_source("openai_npm", "openai", "openai", typed=OPENAI_TYPES),
    pypi_source("openai_pypi", "openai", "openai", typed=OPENAI_TYPES),
    github_source("openai_github", "openai", "openai/openai-node", typed=OPENAI_TYPES),
    _openapi_source(),
    docs_source("openai_docs", "openai", "OpenAI model docs", "https://developers.openai.com/api/docs/models/all.md",
                r"/models/(?!compare(?:\.md)?[)\s])([a-z0-9.-]+?)(?:\.md)?[)\s]"),

    github_source("gemini_cli_github", "google", "google-gemini/gemini-cli", only=r"^packages/"),
    npm_source("genai_npm", "google", "@google/genai", typed=GOOGLE_TYPES),
    pypi_source("genai_pypi", "google", "google-genai", typed=GOOGLE_TYPES),
    github_source("genai_github", "google", "googleapis/js-genai", typed=GOOGLE_TYPES),
    pypi_source("antigravity_pypi", "google", "google-antigravity"),
    Source("antigravity_cli", "google", "Antigravity CLI", _antigravity_cli_versions, _antigravity_cli_scan, heavy=True),
    Source("antigravity_app", "google", "Antigravity desktop app", _antigravity_app_versions, _antigravity_app_scan, heavy=True),
    docs_source("gemini_docs", "google", "Gemini API model docs", "https://aistudio.google.com/docs/models.md"),
    docs_source("gemini_changelog", "google", "Gemini API changelog", "https://aistudio.google.com/docs/changelog.md"),

    docs_source("meta_docs", "meta", "Meta model docs", "https://dev.meta.ai/docs/models"),
    docs_source("deepseek_docs", "open_weights", "DeepSeek API docs", "https://api-docs.deepseek.com/quick_start/pricing"),
    # Skip hosted models, including listings that omit the third-party label.
    docs_source("mistral_docs", "open_weights", "Mistral model docs", "https://docs.mistral.ai/llms.txt",
                r"(?i)/models/((?!(?:zai|glm|deepseek|qwen)-)[a-z0-9.-]+?)\.md(?![^\n]*third[- ]party)"),
    docs_source("qwen_docs", "open_weights", "Qwen model docs", "https://www.alibabacloud.com/help/en/model-studio/models", own="qwen"),
    npm_source("qwen_code", "open_weights", "@qwen-code/qwen-code", own="qwen", heavy=True),
    docs_source("deepseek_updates", "open_weights", "DeepSeek update log", "https://api-docs.deepseek.com/updates",
                r"(?i)(?<![\w/.-])(deepseek-[vr]\d(?:\.\d)?(?:-[a-z0-9]{2,14}){0,3})(?![\w-])"),

    Source("grok_cli", "xai", "Grok CLI build", grok_versions, _grok_scan, heavy=True),
    pypi_source("xai_pypi", "xai", "xai-sdk"),
    github_source("xai_github", "xai", "xai-org/xai-sdk-python"),
    github_source("grok_github", "xai", "xai-org/grok-build", only=r"^crates/"),
    docs_source("xai_docs", "xai", "Grok model docs", "https://docs.grok.com/developers/models"),

    npm_source("kimi_code", "moonshot", "@moonshot-ai/kimi-code"),
    github_source("kimi_github", "moonshot", "MoonshotAI/kimi-code"),
    docs_source("kimi_docs", "moonshot", "Kimi model docs", "https://platform.kimi.ai/docs/models"),
    docs_source("kimi_pricing", "moonshot", "Kimi API pricing", "https://platform.kimi.ai/docs/pricing/chat.md"),
]

# Pages that settle whether a lab has already announced something.
ANNOUNCEMENTS: dict[str, list[str]] = {
    "anthropic": [
        "https://platform.claude.com/docs/en/models/overview.md",
        "https://platform.claude.com/docs/en/about-claude/model-deprecations.md",
        "https://platform.claude.com/docs/en/release-notes/overview.md",
        "https://www.anthropic.com/sitemap.xml",
    ],
    "openai": [
        "https://developers.openai.com/api/docs/models/all.md",
        "https://developers.openai.com/api/docs/changelog.md",
        "https://developers.openai.com/api/docs/deprecations.md",
        "https://learn.chatgpt.com/docs/models.md",
        "https://openai.com/news/rss.xml",
    ],
    "google": [
        "https://aistudio.google.com/docs/models.md",
        "https://aistudio.google.com/docs/changelog.md",
        "https://aistudio.google.com/docs/deprecations.md",
        "https://docs.cloud.google.com/vertex-ai/generative-ai/docs/release-notes",
        "https://cloud.google.com/vertex-ai/generative-ai/pricing",
        "https://blog.google/innovation-and-ai/models-and-research/gemini-models/rss/",
        "https://deepmind.google/blog/rss.xml",
    ],
    "meta": ["https://dev.meta.ai/docs/models", "https://dev.meta.ai/llms.txt"],
    "open_weights": ["https://api-docs.deepseek.com/quick_start/pricing", "https://api-docs.deepseek.com/updates", "https://docs.mistral.ai/llms.txt", "https://www.alibabacloud.com/help/en/model-studio/models",
                     "https://docs.qwencloud.com/developer-guides/getting-started/text-generation-models"],
    "xai": ["https://docs.grok.com/developers/models", "https://docs.grok.com/developers/release-notes.md", "https://docs.grok.com/llms.txt"],
    "moonshot": ["https://platform.kimi.ai/docs/models", "https://platform.kimi.ai/docs/pricing/chat.md", "https://platform.kimi.ai/docs/platform-changelog.md", "https://platform.kimi.ai/docs/llms.txt"],
}

for _sid, _lab, _label, _suffix in (
    ("openai_changelog", "openai", "OpenAI API changelog", "/changelog.md"),
    ("openai_news", "openai", "OpenAI news RSS", "/news/rss.xml"),
    ("claude_notes", "anthropic", "Claude release notes", "/release-notes/overview.md"),
    ("grok_notes", "xai", "Grok release notes", "/release-notes.md"),
    ("kimi_changelog", "moonshot", "Kimi platform changelog", "/platform-changelog.md"),
):
    SOURCES.append(announcement_source(_sid, _lab, _label, next(u for u in ANNOUNCEMENTS[_lab] if u.endswith(_suffix))))


LAB_NAMES = {"anthropic": "Claude", "openai": "OpenAI", "google": "Gemini", "meta": "Meta", "open_weights": "Open-Weight", "xai": "Grok", "moonshot": "Kimi"}


def lab_name(provider: str, mids: list[str]) -> str:
    """`DeepSeek` or `Qwen` instead of the shared open-weights group, when every model is from one lab."""
    if provider == "open_weights":
        for word, name in (("deepseek", "DeepSeek"), ("qwen", "Qwen"), ("mistral", "Mistral")):
            if all(word in m.lower() for m in mids):
                return name
    return LAB_NAMES[provider]


# ---------------------------------------------------------------------------
# Has the lab already announced it?
# ---------------------------------------------------------------------------

_DISPLAY_SUFFIX = re.compile(
    r"(?<=[a-z0-9_])\s+(?=(?:mini|nano|pro|ultra|lite|fast|flash|max|preview|experimental|turbo|thinking|codex)\b(?!-))"
)


def _plain(text: str) -> str:
    """Normalize versions but preserve the difference between a whole name and an ID prefix."""
    text = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", text, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", html.unescape(text)).lower()
    text = re.sub(r"(?<=\d)[.\-](?=\d)", "_", text)
    # Join display qualifiers before stripping punctuation: "GPT-7 Mini" differs from "GPT-7, Mini".
    text = _DISPLAY_SUFFIX.sub("-", text)
    text = re.sub(r"\b(introducing|announcing|meet|launching)-", r"\1 ", text)
    return " " + re.sub(r"[^a-z0-9_-]+", " ", text) + " "


def _name_forms(mid: str) -> tuple[list[str], list[str]]:
    """Keep exact spellings separate from shorter names, even when spellings coincide."""
    words = _plain(mid).replace("-", " ").split()
    vendor, rest = words[0], words[1:]
    version = next((w for w in rest if w[0].isdigit()), "")
    names = [w for w in rest if w != version]
    exact = [words]
    family = []
    if version:
        exact.extend(([vendor, version, *names], [vendor, *names, version]))
    if names:
        family.extend(([vendor, version, names[0]], [vendor, names[0], version]))
        if vendor == "gemini" and names[0] not in {"pro", "flash", "live", "ultra", "nano", "omni"}:
            family.append([vendor, names[0]])  # Google also publishes codenames without the number.
    full = list(dict.fromkeys(" ".join(parts) for parts in exact))
    short = list(dict.fromkeys(" ".join(filter(None, parts)) for parts in family))
    return full, [name for name in short if name not in full]


@dataclass
class Announced:
    status: str        # documented | family | none | unknown
    url: str = ""
    name: str = ""


def check_announced(mid: str, pages: dict[str, str], complete: bool) -> Announced:
    """Look an ID up in the lab's own docs and news. `pages` maps URL -> _plain() text."""
    # The open-weights group shares a fetch pool. A reseller's documentation
    # must not confirm an announcement by another lab.
    if mid.startswith(("deepseek-", "qwen")):
        pages = {url: text for url, text in pages.items() if not url.startswith("https://docs.mistral.ai/")}
    exact, family = _name_forms(mid)
    related = None
    for form in exact:
        pattern = re.compile(r" " + form.replace(" ", "[- ]") + r"(?P<suffix>(?:-[a-z0-9_]+)*)(?= )")
        for url, text in pages.items():
            for match in pattern.finditer(text):
                if not match["suffix"]:
                    return Announced("documented", url, mid)
                related = Announced("family", url, match[0].strip().replace("_", "."))
    if related:
        return related
    for form in family:
        pattern = re.compile(r" " + form.replace(" ", "[- ]") + r"(?=[ -])")
        for url, text in pages.items():
            if pattern.search(text):
                return Announced("family", url, form.replace("_", "."))
    return Announced("none" if complete else "unknown")


# Keep sentence boundaries for availability checks. The normalized search text
# joins unrelated headings, links and paragraphs, so it cannot prove a release.
_RELEASE = re.compile(
    r"^([a-z][a-z0-9.-]*(?: [a-z0-9.-]+){0,8}) "
    r"is (?:now |generally |now generally )available"
    r"(?: (?:to (?:all (?:chatgpt |claude |api )?users|everyone|all developers)|(?:in|on|via|through) "
    r"(?:the )?(?:(?:openai|anthropic|gemini|xai|deepseek|kimi) )?(?:api|chatgpt|claude\.ai)))?[.!]?$",
    re.I,
)


_LAUNCH = re.compile(
    r"^(?:(?:today,? )?we (?:have |just )?(?:released|launched) (?P<active>[a-z0-9 .-]+?)"
    r"|(?P<passive>[a-z0-9 .-]+?) (?:launched|has been released))"
    r"(?: today)?[.!]?$", re.I,
)


class AnnouncementPages(dict[str, str]):
    """Normalized pages plus explicit release sentences from the same downloads."""

    def __init__(self):
        super().__init__()
        self.releases: dict[str, list[tuple[str, str]]] = {}

    def add(self, url: str, raw: str) -> None:
        self[url] = _plain(raw)
        if "deprecation" in url or "pricing" in url or "sitemap" in url:
            return
        raw = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", raw, flags=re.S)
        raw = re.sub(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>", "", raw, flags=re.I | re.S)
        raw = re.sub(r"</?(?:p|li|h[1-6]|title|description|br|div)\b[^>]*>", "\n", raw, flags=re.I)
        text = html.unescape(re.sub(r"<[^>]+>", "", raw)).replace("`", "").replace("**", "")
        for part in re.split(r"[\r\n]+|(?<=[.!])\s+", text):
            sentence = " ".join(part.split())
            clean = re.sub(r"^(?:[-*#]+\s+)?(?:🚀\s*)?", "", sentence)
            if re.search(r"\b(?:private|preview|beta|rumou?r|leak|limited|invite|upcoming)\b", clean, re.I):
                continue
            if match := _RELEASE.fullmatch(clean):
                subject = match[1]
            elif match := _LAUNCH.fullmatch(clean):
                subject = match["active"] or match["passive"]
            else:
                continue
            name = _plain(subject).strip().replace("-", " ")
            self.releases.setdefault(name, []).append((url, sentence))

    def release(self, mid: str) -> tuple[str, str] | None:
        if not self.releases:
            return None
        for form in _name_forms(mid)[0]:
            for url, sentence in self.releases.get(form, []):
                # DeepSeek, Qwen and Mistral share the open_weights fetch pool.
                if mid.startswith("deepseek") and not url.startswith("https://api-docs.deepseek.com/"):
                    continue
                if mid.startswith("qwen") and not url.startswith(("https://docs.qwencloud.com/", "https://www.alibabacloud.com/")):
                    continue
                if mid.startswith(("mistral", "ministral", "codestral", "magistral", "devstral", "pixtral", "voxtral", "mixtral")) and not url.startswith("https://docs.mistral.ai/"):
                    continue
                return url, sentence
        return None


def load_announcements(providers: set[str], cached: dict[str, str] | None = None) -> tuple[dict[str, AnnouncementPages], dict[str, str]]:
    jobs = [(p, u) for p in sorted(providers) for u in ANNOUNCEMENTS[p]]

    def get(job: tuple[str, str]) -> tuple[str, str, str, str]:
        provider, url = job
        try:
            if cached is not None and url in cached:
                return provider, url, cached[url], ""
            blob = fetch(url, timeout=45)
            if blob[:2] == b"\x1f\x8b":
                blob = zlib.decompress(blob, 31)
            return provider, url, blob.decode("utf-8", "replace"), ""
        except Exception as exc:
            return provider, url, "", str(exc)

    pages = {p: AnnouncementPages() for p in providers}
    errors: dict[str, str] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for provider, url, text, err in pool.map(get, jobs):
            if err:
                errors[url] = err
            else:
                pages[provider].add(url, text)
    return pages, errors


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

MAX_HEAVY_PER_RUN = 4
MAX_FAILURES_PER_SOURCE = 4


@dataclass
class Scanned:
    source: Source
    version: Version
    result: ScanResult
    baseline: bool


def _process_source(src: Source, st: dict[str, Any], known: set[str]) -> tuple[list[Scanned], dict[str, Any]]:
    """Keep failed versions eligible independently of the latest successful publication."""
    now = utc_now_iso()
    health: dict[str, Any] = {"label": src.label, "provider": src.provider, "checked_at": now, "ok": True, "error": ""}
    done: list[Scanned] = []
    previous = st.get("health", {})
    retry = dict.fromkeys(previous.get("retry", []))
    deferred = previous.get("deferred", [])
    try:
        versions = src.versions()
        if not versions:
            raise SourceError("The source lists no versions")
        probe_errors = [error for v in versions for error in v.meta.get("probe_errors", [])]
        if probe_errors:
            health.update(ok=False, error="Staged probes: " + "; ".join(probe_errors)[:280])
        scanned = st.get("scanned", [])
        staged = set(st.get("staged", []))
        baseline = not scanned
        if baseline:
            todo = [v for v in versions if not v.meta.get("staged")][-1:]  # staged builds are compared next run
        elif src.page or (len(versions) == 1 and not versions[0].meta.get("staged")):
            todo = [v for v in versions if v.name != scanned[-1]]
        else:
            # Old ledgers store whole seconds ending in Z. Compare the UTC digits
            # without that suffix, and allow distinct versions with identical times.
            seen = set(scanned) | set(st.get("at_floor", []))
            floor = st.get("floor", "").removesuffix("Z")
            todo = []
            for v in versions:
                if v.name in seen:
                    continue
                if v.meta.get("staged"):
                    if v.name not in staged:
                        todo.append(v)
                elif v.name in staged or v.published.removesuffix("Z") >= floor:
                    todo.append(v)
        # Retry one older failure first, then give new builds a chance before
        # spending the remaining slots on retries. Failed attempts rotate to the back.
        by_name = {v.name: v for v in versions}
        # A partial registry can omit an older failed version after the floor has
        # advanced. Park its name without spending retry slots while it is absent.
        if not src.page:
            retry.update(dict.fromkeys(deferred))
        deferred = [name for name in retry if name not in by_name and not src.page and not baseline]
        retry = {name: None for name in retry if name in by_name and not baseline}
        older = [by_name[name] for name in retry]
        todo = older[:1] + [v for v in todo if v.name not in retry] + older[1:]
        failures = 0
        for index, v in enumerate(todo):
            if (src.heavy and len(done) + failures >= MAX_HEAVY_PER_RUN) or failures >= MAX_FAILURES_PER_SOURCE:
                health["pending"] = len(todo) - index
                break
            retry.pop(v.name, None)
            try:
                result = src.scan(v)
                # Only compiled strings can have the next string glued to an ID.
                for mid in list(result.ids):
                    if result.ids[mid].get("mode") in ("binary", "rust") and mid not in known and is_glued(mid, known):
                        result.unclear[mid] = result.ids.pop(mid)["snippet"]
                if not result.ids and not src.feed_url:
                    raise SourceError("no model IDs found, so the file layout probably changed")
                if not src.feed_url and known and not known & result.ids.keys():
                    raise SourceError("none of the known models were found, so the scan is not trusted")
            except VersionGone as exc:
                # Missing artifacts cost no heavy download slot. Keep trying while
                # listed, including after later releases have moved the floor.
                retry[v.name] = None
                health.update(ok=False, error=f"{v.name}: {exc}"[:300])
                health.setdefault("skipped", []).append(f"{v.name}: {exc}"[:200])
                continue
            except Exception as exc:
                failures += 1
                retry[v.name] = None
                health.update(ok=False, error=f"{v.name}: {type(exc).__name__}: {exc}"[:300])
                continue
            done.append(Scanned(src, v, result, baseline))
            known = known.union(result.ids)
        if retry and health["ok"]:
            health.update(ok=False, error=f"{len(retry)} failed build(s) still waiting for retry")
    except Exception as exc:
        health.update(ok=False, error=f"{type(exc).__name__}: {exc}"[:300])
    if deferred:
        health["deferred"] = deferred
    if retry:
        health["retry"] = list(retry)
    latest = max(done, key=lambda s: s.version.published, default=None)
    health["version"] = previous.get("version", (st.get("scanned") or [""])[-1])
    health["ids"] = previous.get("ids", 0)
    if latest and (src.page or latest.version.meta.get("staged") or not latest.version.published
                   or latest.version.published.removesuffix("Z") >= st.get("floor", "").removesuffix("Z")):
        health.update(version=latest.version.name, ids=len(latest.result.ids))
    return done, health


def _merge(ledger: dict[str, Any], scans: list[Scanned]) -> tuple[dict[str, list[tuple[Scanned, str]]], dict[str, dict[str, list[str]]]]:
    """Add scans to the ledger. Returns each new model's sightings, and new Claude Code docs/flags per build."""
    models = ledger.setdefault("models", {})
    fresh: dict[str, list[tuple[Scanned, str]]] = {}
    extras_new: dict[str, dict[str, list[str]]] = {}
    # Existing sources get first claim on discoveries. A newly added source's
    # baseline can corroborate one, but must never suppress the alert.
    for sc in sorted(scans, key=lambda s: (s.baseline, (s.version.published or utc_now_iso()).removesuffix("Z"))):
        lab = models.setdefault(sc.source.provider, {})
        st = ledger.setdefault("sources", {}).setdefault(sc.source.id, {})
        when = sc.version.published or utc_now_iso()
        for mid, ev in sorted(sc.result.ids.items()):
            entry = lab.get(mid)
            if entry is None:
                entry = lab[mid] = {"first_seen": when, "source": sc.source.id, "version": sc.version.name, "url": sc.result.url,
                                    "file": ev["file"], "snippet": ev["snippet"], "baseline": sc.baseline, "seen_in": {}}
                if not sc.baseline:
                    fresh[mid] = []
            if sc.source.id not in entry["seen_in"]:
                entry["seen_in"][sc.source.id] = sc.version.name
                if mid in fresh:
                    fresh[mid].append((sc, mid))
        record_build(st, sc.version.name, sc.result.unclear)
        if sc.result.unclear or st.get("unclear"):
            st["unclear"] = {t: s for t, s in sc.result.unclear.items()
                             if t not in lab and (is_glued(t, lab) or unclear_ids(t.encode(), sc.source.provider, set(lab)))}
        if sc.result.extras:
            old = st.get("extras", {})
            if old:
                extras_new[sc.version.name] = {k: sorted(set(v) - set(old.get(k, []))) for k, v in sc.result.extras.items()}
            st["extras"] = sc.result.extras
        if sc.version.meta.get("staged"):
            st["staged"] = (st.get("staged", []) + [sc.version.name])[-60:]
        else:
            if sc.version.name in st.get("staged", []):
                st["staged"].remove(sc.version.name)
            # A simultaneous release group can outgrow the 60-entry history.
            # Retain all its names until the publication time advances.
            floor = st.get("floor", "")
            published = sc.version.published
            if published.removesuffix("Z") > floor.removesuffix("Z"):
                st.pop("at_floor", None)
                st["floor"] = published
            elif published and published == floor and st.get("scanned"):
                st.setdefault("at_floor", [st["scanned"][-1]]).append(sc.version.name)
            st["scanned"] = (st.get("scanned", []) + [sc.version.name])[-60:]
    return fresh, extras_new


def _event(sc: Scanned, mids: list[str], status: Announced, fresh: dict[str, list[tuple[Scanned, str]]], extras: dict[str, list[str]]) -> AlertEvent:
    lab = lab_name(sc.source.provider, mids)
    v, res = sc.version, sc.result
    title, severity = {
        "documented": (f"{lab} model ID found in public documentation", "high"),
        "family": (f"{lab} model ID spotted · Related model documented", "high"),
        "none": (f"{lab} model ID spotted · No public match found", "critical"),
        "unknown": (f"{lab} model ID spotted · Documentation check incomplete", "high"),
    }[status.status]
    staged = " (staged)" if v.meta.get("staged") else ""
    bullets = []
    for mid in mids[:6]:
        ev = res.ids[mid]
        bullets.append(f"**Found:** `{mid}` in `{ev['file']}`")
    if len(mids) > 6:
        bullets.append(f"**Plus:** {len(mids) - 6} more, listed below")
    when = f"published {v.published}" if v.published and not sc.source.page else f"seen {utc_now_iso()}"
    bullets.append(f"**Source:** {sc.source.label} `{v.name}`{staged}, {when}" if not sc.source.page else f"**Source:** {sc.source.label}, {when}")
    if res.verified:
        bullets.append(f"**Verified:** The download matches the publisher's {res.verified} checksum")
    others = sorted({s.source.label for mid in mids for s, _ in fresh[mid] if s.source.id != sc.source.id})
    if others:
        bullets.append("**Also in:** " + ", ".join(others))
    bullets.append({
        "documented": f"**Official:** Already on the lab's own site: {status.url}",
        "family": f"**Related ID:** Found `{status.name}` ({status.url}). No exact match in the pages checked.",
        "none": "**Public check:** No match in the lab docs and news feeds checked. Release status is unknown.",
        "unknown": "**Unconfirmed:** Some of the lab's docs could not be read, so this may already be announced",
    }[status.status])
    return AlertEvent(
        provider=sc.source.provider, source=sc.source.id, stage="official", title=title,
        subtitle=f"{sc.source.label} `{v.name}`{staged}" if not sc.source.page else sc.source.label,
        bullets=bullets, models=mids, flags=[x for vals in extras.values() for x in vals][:15],
        url=res.url, severity=severity,
    )


def run_official(ledger: dict[str, Any], providers: set[str], sources: Optional[list[Source]] = None) -> list[AlertEvent]:
    """Scan every official source, update `ledger` in place and return alerts for model IDs never seen before."""
    chosen = [s for s in (SOURCES if sources is None else sources) if s.provider in providers]
    cached: dict[str, str] = {}
    chosen = [announcement_source(s.id, s.provider, s.label, s.feed_url, cached) if s.feed_url else s for s in chosen]
    known = {p: set(ledger.get("models", {}).get(p, {})) for p in providers}
    states = ledger.setdefault("sources", {})
    scans: list[Scanned] = []

    # Large builds are held in memory, so only two run at once.
    with concurrent.futures.ThreadPoolExecutor(2) as big, concurrent.futures.ThreadPoolExecutor(8) as small:
        futures = {
            s.id: (big if s.heavy else small).submit(_process_source, s, states.get(s.id, {}), known[s.provider]) for s in chosen
        }
        for sid, fut in futures.items():
            done, health = fut.result()
            scans.extend(done)
            states.setdefault(sid, {})["health"] = health

    fresh, extras_new = _merge(ledger, scans)
    pending = {
        (p, mid) for p in providers for mid, e in ledger.get("models", {}).get(p, {}).items()
        if not e.get("baseline") and e.get("status") and not e.get("release_url")
    }
    # IDs already in the baseline can launch later. Only a new explicit statement
    # in a changed feed may promote one. Remember it across rotating RSS windows.
    feed_releases = {}
    for sc in scans:
        if not sc.source.feed_url:
            continue
        feed = AnnouncementPages()
        feed.add(sc.result.url, cached[sc.result.url])
        for mid in sc.result.ids:
            entry = ledger["models"][sc.source.provider][mid]
            if not entry.get("baseline") or entry.get("release_url"):
                continue
            if match := feed.release(mid):
                if sc.baseline:
                    entry.update(release_url=match[0], release_statement=match[1])
                else:
                    feed_releases[sc.source.provider, mid] = match

    labs = {sc.source.provider for hits in fresh.values() for sc, _ in hits} | {p for p, _ in pending | feed_releases.keys()}
    previous_errors = ledger.setdefault("announcement_errors", {})
    labs.update(p for p in providers if any(url in previous_errors for url in ANNOUNCEMENTS.get(p, ())))
    if not labs:
        return []
    pages, errors = load_announcements(labs, cached) if cached else load_announcements(labs)
    checked = {url for p in labs for url in ANNOUNCEMENTS[p]}
    ledger["announcement_errors"] = {u: e for u, e in previous_errors.items() if u not in checked} | errors
    complete = {p: not any(u in errors for u in ANNOUNCEMENTS[p]) for p in labs}

    events: list[AlertEvent] = []
    # Only an exact availability statement can advance a model to green.
    # A first check of pre-existing documented IDs establishes a quiet baseline.
    released = set()
    candidates = pending | feed_releases.keys() | {(hits[0][0].source.provider, mid) for mid, hits in fresh.items()}
    for provider, mid in sorted(candidates):
        entry = ledger["models"][provider][mid]
        lab_pages = pages[provider]
        match = feed_releases.get((provider, mid))
        if not match and isinstance(lab_pages, AnnouncementPages):
            match = lab_pages.release(mid)
        baseline = entry.get("status") == "documented" and not entry.get("release_checked")
        if complete[provider] or match or not baseline:
            entry["release_checked"] = True
        if not match:
            continue
        url, sentence = match
        entry.update(status="documented", announced_url=url, release_url=url, release_statement=sentence)
        released.add((provider, mid))
        if not baseline:
            events.append(AlertEvent(
                provider=provider, source="official_release", stage="released", severity="high",
                title=f"{lab_name(provider, [mid])} confirms availability of {mid}",
                subtitle="Availability stated by the lab", models=[mid], url=url,
                bullets=[f"**Lab statement:** {sentence}", f"**Source:** {url}"],
            ))

    groups: dict[tuple[str, ...], tuple[Scanned, list[str], Announced]] = {}
    for mid, hits in fresh.items():
        sc = hits[0][0]
        provider = sc.source.provider
        if (provider, mid) in released:
            continue
        on_page = next((s for s, _ in hits if s.source.page), None)
        status = Announced("documented", on_page.result.url, mid) if on_page else check_announced(mid, pages[provider], complete[provider])
        ledger["models"][provider][mid].update(status=status.status, announced_url=status.url)
        key = (sc.source.id, sc.version.name, status.status, status.url, status.name if status.status == "family" else "")
        groups.setdefault(key, (sc, [], status))[1].append(mid)
    for sc, mids, status in groups.values():
        extras = extras_new.get(sc.version.name, {}) if sc.source.id == "claude_code" else {}
        events.append(_event(sc, sorted(mids), status, fresh, extras))

    # A mention in the docs is still an official discovery until availability is explicit.
    labels = {src.id: src.label for src in SOURCES}
    # A validated docs scan is direct evidence even if the separate news fetch failed.
    documented = {(sc.source.provider, mid): sc.result.url for sc in scans if sc.source.page for mid in sc.result.ids}
    confirmed: dict[str, list[str]] = {}
    for provider, mid in sorted(pending - released):
        entry = ledger["models"][provider][mid]
        if entry["status"] == "documented":
            continue
        url = documented.get((provider, mid))
        status = Announced("documented", url, mid) if url else check_announced(mid, pages[provider], complete[provider])
        if status.status == "documented":
            entry.update(status="documented", announced_url=status.url, announced_at=utc_now_iso())
            confirmed.setdefault(provider, []).append(mid)
        elif status.status != "unknown":
            entry.update(status=status.status, announced_url=status.url)
    for provider, mids in confirmed.items():
        entries = [ledger["models"][provider][m] for m in mids]
        events.append(AlertEvent(
            provider=provider, source="official_confirmation", stage="official", title=f"{lab_name(provider, mids)} model ID{'s' if len(mids) > 1 else ''} now documented",
            subtitle="On the lab's own site", models=mids, url=entries[0]["announced_url"], severity="high",
            bullets=[f"**`{m}`:** first spotted {e['first_seen']} in {labels.get(e['source'], e['source'])} `{e['version']}`, now at {e['announced_url']}"
                     for m, e in zip(mids, entries)],
        ))
    return events


def replay(source_id: str, old: str, new: str) -> dict[str, Any]:
    """Compare two published versions of one source, to check the tracker against a known release."""
    src = next((s for s in SOURCES if s.id == source_id), None)
    if src is None:
        raise SourceError(f"Unknown source {source_id}. Choose from: {', '.join(s.id for s in SOURCES)}")
    by_name = {v.name: v for v in src.versions()}
    for name in (old, new):
        if name not in by_name:
            raise SourceError(f"{source_id} has no version {name}")
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        a, b = pool.map(src.scan, (by_name[old], by_name[new]))
    return {
        "added": {m: b.ids[m] for m in sorted(b.ids.keys() - a.ids.keys())},
        "removed": sorted(a.ids.keys() - b.ids.keys()),
        "published": by_name[new].published, "verified": b.verified, "url": b.url,
        "extras": {k: sorted(set(v) - set(a.extras.get(k, []))) for k, v in b.extras.items()},
    }
