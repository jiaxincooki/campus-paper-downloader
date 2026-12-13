"""Chrome CDP auto-discovery, Playwright connect_over_cdp client, chunked transfer, and CNKI search."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence

from .config import DEFAULT_CHUNK_BYTES

DEFAULT_CDP_PORT = 9222

_CTX_DESTROYED_MARKERS = (
    "execution context was destroyed",
    "cannot find context",
    "execution context is not available",
    "target closed",
    "target page, context or browser has been closed",
    "most likely because of a navigation",
)


@dataclass
class BrowserFetchResult:
    ok: bool
    status: int
    url: str = ""
    content_type: str = ""
    body_bytes: bytes = b""
    text_preview: str = ""
    retry_after: str = ""
    error: str = ""


class BrowserClient(Protocol):
    def ensure_tab(self, key: str, origin_url: str, background: bool = True) -> None: ...
    def bring_to_front(self, key: str) -> None: ...
    def open_challenge_page(self, key: str, challenge_url: str) -> None: ...
    def reset_tab_to_origin(self, key: str) -> None: ...
    def fetch_chunked(
        self,
        key: str,
        url: str,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: str | None = None,
        timeout_ms: int = 25_000,
    ) -> BrowserFetchResult: ...
    def cnki_trigger_download(self, tab_key: str, paper: dict[str, Any]) -> dict[str, Any]: ...


def default_browser_user_data_dirs() -> list[Path]:
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    home = Path.home()
    candidates = [
        local_app / "Google" / "Chrome" / "User Data",
        local_app / "Microsoft" / "Edge" / "User Data",
        home / "Library" / "Application Support" / "Google" / "Chrome",
        home / ".config" / "google-chrome",
    ]
    return [p for p in candidates if str(p) and p.exists()]


def _probe_http_cdp_port(port: int, timeout: float = 1.0) -> str:
    url = f"http://127.0.0.1:{port}/json/version"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", errors="ignore"))
            if data.get("webSocketDebuggerUrl"):
                return f"http://127.0.0.1:{port}"
    except Exception:
        pass
    return ""


def discover_cdp_endpoint(
    explicit_url: str = "",
    probe_port: int = DEFAULT_CDP_PORT,
    probe_ports: Sequence[int] | None = None,
    user_data_dirs: list[Path] | None = None,
) -> str:
    """Auto-discover the user's everyday desktop Chrome/Edge CDP endpoint (9222 HTTP or Chrome 136+ DevToolsActivePort)."""
    if explicit_url:
        return explicit_url.strip()

    if probe_ports is not None:
        ports_to_try = [int(p) for p in probe_ports if int(p) > 0]
    elif probe_port and probe_port > 0:
        ports_to_try = [int(probe_port)]
    else:
        ports_to_try = []

    for port in ports_to_try:
        found = _probe_http_cdp_port(port)
        if found:
            return found

    dirs = user_data_dirs if user_data_dirs is not None else default_browser_user_data_dirs()
    for base in dirs:
        port_file = base / "DevToolsActivePort"
        if not port_file.exists():
            continue
        try:
            lines = [ln.strip() for ln in port_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if len(lines) >= 2 and lines[0].isdigit() and lines[1].startswith("/"):
                return f"ws://127.0.0.1:{lines[0]}{lines[1]}"
        except Exception:
            continue
    return ""


def find_chrome_executable() -> str:
    """Locate desktop Chrome or Edge executable."""
    if sys.platform == "win32":
        candidates = [
            Path(os.environ.get("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("PROGRAMFILES", "")) / "Microsoft/Edge/Application/msedge.exe",
        ]
        for p in candidates:
            if p.exists():
                return str(p)
    elif sys.platform == "darwin":
        for p in (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ):
            if Path(p).exists():
                return p
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge"):
        hit = shutil.which(name)
        if hit:
            return hit
    return ""


def launch_dedicated_chrome(
    port: int = DEFAULT_CDP_PORT,
    profile_dir: Path | None = None,
    start_url: str = "https://www.sciencedirect.com/",
    wait_seconds: float = 8.0,
) -> dict[str, Any]:
    """Optional helper to launch Chrome with --remote-debugging-port on an explicit profile."""
    existing = _probe_http_cdp_port(port)
    if existing:
        return {"cdp_url": existing, "port": port, "already_running": True, "profile_dir": str(profile_dir or "")}

    exe = find_chrome_executable()
    if not exe:
        raise RuntimeError("Could not locate Chrome or Edge executable on this machine.")

    cmd = [exe, f"--remote-debugging-port={port}", "--no-first-run", "--no-default-browser-check"]
    if profile_dir is not None:
        profile_dir.mkdir(parents=True, exist_ok=True)
        cmd.append(f"--user-data-dir={profile_dir}")
    cmd.append(start_url)

    creationflags = 0
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creationflags)

    deadline = time.monotonic() + max(2.0, wait_seconds)
    while time.monotonic() < deadline:
        found = _probe_http_cdp_port(port, timeout=0.6)
        if found:
            return {
                "cdp_url": found,
                "port": port,
                "pid": proc.pid,
                "already_running": False,
                "profile_dir": str(profile_dir or ""),
            }
        time.sleep(0.25)
    raise RuntimeError(f"Chrome launched (pid={proc.pid}) but CDP port {port} did not respond within {wait_seconds}s.")


_JS_START_FETCH = """
async (arg) => {
  // __cpd_start
  const ctrl = new AbortController();
  const tid = setTimeout(() => ctrl.abort('fetch_timeout_' + arg.timeoutMs + 'ms'), arg.timeoutMs);
  try {
    const opts = {
      method: arg.method || 'GET',
      credentials: 'include',
      signal: ctrl.signal,
    };
    if (arg.headers && Object.keys(arg.headers).length > 0) {
      opts.headers = arg.headers;
    }
    if (arg.body !== null && arg.body !== undefined) {
      opts.body = arg.body;
    }
    const r = await fetch(arg.url, opts);
    const buf = await r.arrayBuffer();
    const u8 = new Uint8Array(buf);
    window.__cpdBuf = window.__cpdBuf || {};
    const token = 'cpd_' + Date.now() + '_' + Math.random().toString(36).slice(2, 9);
    window.__cpdBuf[token] = u8;
    let textPreview = '';
    if (u8.byteLength > 0 && u8.byteLength <= 65536) {
      textPreview = new TextDecoder('utf-8', {fatal: false}).decode(u8.slice(0, 4000));
    } else if (u8.byteLength > 0) {
      const head = new TextDecoder('latin1').decode(u8.slice(0, 16));
      if (!head.startsWith('%PDF-') && !head.startsWith('PK')) {
        textPreview = new TextDecoder('utf-8', {fatal: false}).decode(u8.slice(0, 4000));
      }
    }
    return {
      ok: r.ok,
      status: r.status,
      url: r.url || arg.url,
      contentType: r.headers.get('content-type') || '',
      retryAfter: r.headers.get('retry-after') || '',
      totalBytes: u8.byteLength,
      token,
      textPreview,
      error: '',
    };
  } catch (e) {
    return {
      ok: false,
      status: 0,
      url: arg.url,
      contentType: '',
      retryAfter: '',
      totalBytes: 0,
      token: '',
      textPreview: '',
      error: String(e),
    };
  } finally {
    clearTimeout(tid);
  }
}
"""

_JS_SLICE_FETCH = """
(arg) => {
  // __cpd_slice
  const u8 = window.__cpdBuf && window.__cpdBuf[arg.token];
  if (!u8) return '';
  const end = Math.min(u8.byteLength, arg.offset + arg.length);
  const sub = u8.subarray(arg.offset, end);
  let bin = '';
  const step = 0x8000;
  for (let i = 0; i < sub.length; i += step) {
    bin += String.fromCharCode.apply(null, sub.subarray(i, i + step));
  }
  return btoa(bin);
}
"""

_JS_RELEASE_FETCH = """
(arg) => {
  // __cpd_release
  if (window.__cpdBuf && arg.token) {
    delete window.__cpdBuf[arg.token];
  }
  return true;
}
"""


def _is_context_destroyed_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(marker in msg for marker in _CTX_DESTROYED_MARKERS)


def chunked_fetch_from_evaluator(
    eval_fn: Callable[[str, Any], Any],
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: str | None = None,
    timeout_ms: int = 25_000,
    chunk_bytes: int = DEFAULT_CHUNK_BYTES,
) -> BrowserFetchResult:
    """Execute same-origin fetch inside Chrome and pull bytes over CDP in <=3 MiB slices (zero LNA prompt)."""
    meta = eval_fn(
        _JS_START_FETCH,
        {
            "url": url,
            "method": method,
            "headers": headers or {},
            "body": body,
            "timeoutMs": timeout_ms,
        },
    )
    token = meta.get("token") or ""
    total = int(meta.get("totalBytes") or 0)
    parts: list[bytes] = []
    try:
        offset = 0
        while token and offset < total:
            b64 = eval_fn(
                _JS_SLICE_FETCH,
                {"token": token, "offset": offset, "length": chunk_bytes},
            )
            if not b64:
                break
            raw = base64.b64decode(b64)
            if not raw:
                break
            parts.append(raw)
            offset += len(raw)
    finally:
        if token:
            try:
                eval_fn(_JS_RELEASE_FETCH, {"token": token})
            except Exception:
                pass

    return BrowserFetchResult(
        ok=bool(meta.get("ok")),
        status=int(meta.get("status") or 0),
        url=str(meta.get("url") or url),
        content_type=str(meta.get("contentType") or ""),
        body_bytes=b"".join(parts),
        text_preview=str(meta.get("textPreview") or ""),
        retry_after=str(meta.get("retryAfter") or ""),
        error=str(meta.get("error") or ""),
    )


def chunked_fetch_with_recovery(
    eval_fn: Callable[[str, Any], Any],
    recover_fn: Callable[[], None],
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: str | None = None,
    timeout_ms: int = 25_000,
    chunk_bytes: int = DEFAULT_CHUNK_BYTES,
) -> BrowserFetchResult:
    """Run chunked fetch with automatic 1-time recovery on Playwright context-destroyed/navigation errors."""
    try:
        return chunked_fetch_from_evaluator(
            eval_fn,
            url=url,
            method=method,
            headers=headers,
            body=body,
            timeout_ms=timeout_ms,
            chunk_bytes=chunk_bytes,
        )
    except Exception as exc:
        if not _is_context_destroyed_error(exc):
            return BrowserFetchResult(ok=False, status=0, url=url, error=f"eval_err:{exc}")
        recover_fn()
        try:
            return chunked_fetch_from_evaluator(
                eval_fn,
                url=url,
                method=method,
                headers=headers,
                body=body,
                timeout_ms=timeout_ms,
                chunk_bytes=chunk_bytes,
            )
        except Exception as exc2:
            return BrowserFetchResult(ok=False, status=0, url=url, error=f"eval_retry_err:{exc2}")


_EBSCO_STOPWORDS = frozenset({
    "a", "an", "the", "of", "for", "and", "in", "on", "to", "with", "by", "from", "at", "as", "into", "over", "under", "via",
})
_EBSCO_OPID_RE = re.compile(r"^/c/([a-zA-Z0-9_-]{3,32})(?:/|$)")
_EBSCO_RECORD_ID_RE = re.compile(r"/c/[a-zA-Z0-9_-]{3,32}/(?:viewer/pdf|details)/([a-zA-Z0-9_-]{4,48})(?:/|\?|$)")
_EBSCO_AUTH_BLOCK_MARKERS = ("login.ebsco.com", "webauth/login", "shibboleth", "/cas/login", "idp.")
_PROQUEST_DOCVIEW_RE = re.compile(r"/docview/(\d{6,20})(?:/|\?|$)")
_PROQUEST_AUTH_BLOCK_MARKERS = ("/login", "shibboleth", "wayf", "/cas/login", "ezproxy")


def _fold_ascii_simple(text: str) -> str:
    s = unicodedata.normalize("NFKD", text or "")
    s = s.replace("ß", "ss").replace("ø", "o").replace("Ø", "O").replace("ł", "l").replace("Ł", "L")
    return "".join(ch for ch in s if not unicodedata.combining(ch)).lower()


def extract_ebsco_opid(url: str) -> str:
    """Extract institutional opid from an authenticated https://research.ebsco.com/c/{opid}/... URL."""
    if not url:
        return ""
    parsed = urllib.parse.urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if host != "research.ebsco.com":
        return ""
    m = _EBSCO_OPID_RE.match(parsed.path or "")
    return m.group(1) if m else ""


def extract_ebsco_record_id(url: str) -> str:
    """Extract EBSCO recordId from a /c/{opid}/details/{id} or /c/{opid}/viewer/pdf/{id} URL."""
    if not url:
        return ""
    m = _EBSCO_RECORD_ID_RE.search(url.strip())
    return m.group(1) if m else ""


def pick_best_ebsco_search_result(
    paper: dict[str, Any],
    candidates: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Pick the best matching EBSCO search candidate by exact DOI or strict bidirectional title match."""
    if not candidates:
        return None
    target_doi = (paper.get("doi") or "").strip().lower()
    target_title_folded = _fold_ascii_simple(paper.get("title") or "")
    t_all = [w for w in re.findall(r"[a-z0-9]+", target_title_folded) if len(w) >= 2]
    t_toks = [w for w in t_all if w not in _EBSCO_STOPWORDS] or t_all
    t_set = set(t_toks)
    t_bgs = list(zip(t_all, t_all[1:]))

    best_score = 0.0
    best_cand: dict[str, Any] | None = None
    for cand in candidates:
        rec_id = (cand.get("record_id") or "").strip() or extract_ebsco_record_id(cand.get("href") or "")
        if not rec_id:
            continue
        has_pdf = bool(cand.get("has_pdf", False))
        c_doi = (cand.get("doi") or "").strip().lower()
        c_snip = (cand.get("snippet") or "").lower()
        if target_doi and (target_doi == c_doi or target_doi in c_snip):
            score = 1.0 + (0.05 if has_pdf else 0.0)
            if score > best_score:
                best_score = score
                best_cand = {**cand, "record_id": rec_id}
            continue

        c_title_folded = _fold_ascii_simple(cand.get("title") or "")
        c_all = [w for w in re.findall(r"[a-z0-9]+", c_title_folded) if len(w) >= 2]
        c_toks = [w for w in c_all if w not in _EBSCO_STOPWORDS] or c_all
        c_set = set(c_toks)
        if not t_set or not c_set:
            continue

        cov_t = len(t_set & c_set) / len(t_set)
        cov_c = len(t_set & c_set) / len(c_set)
        if cov_t < 0.72:
            continue
        if len(t_set) >= 4 and cov_c < 0.60:
            continue

        c_bg_set = set(zip(c_all, c_all[1:]))
        bg_cov = (sum(1 for bg in t_bgs if bg in c_bg_set) / len(t_bgs)) if t_bgs else cov_t
        score = (0.55 * cov_t) + (0.25 * cov_c) + (0.20 * bg_cov) + (0.04 if has_pdf else 0.0)
        if score > best_score:
            best_score = score
            best_cand = {**cand, "record_id": rec_id}
    return best_cand


def extract_proquest_account_id(url: str) -> str:
    """Extract institutional accountid from an authenticated https://www.proquest.com/...?accountid=11524 URL."""
    if not url:
        return ""
    parsed = urllib.parse.urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if not (host == "www.proquest.com" or host.endswith(".proquest.com")):
        return ""
    qs = urllib.parse.parse_qs(parsed.query or "")
    vals = qs.get("accountid") or []
    aid = (vals[0] if vals else "").strip()
    return aid if aid.isdigit() else ""


def extract_proquest_docview_id(url: str) -> str:
    """Extract ProQuest numeric docview ID from /docview/{id}/... URLs."""
    if not url:
        return ""
    m = _PROQUEST_DOCVIEW_RE.search(url.strip())
    return m.group(1) if m else ""


def pick_best_proquest_search_result(
    paper: dict[str, Any],
    candidates: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Pick the best matching ProQuest candidate by exact DOI or strict bidirectional title match."""
    normalized: list[dict[str, Any]] = []
    for c in candidates or []:
        doc_id = str(c.get("doc_id") or "").strip() or extract_proquest_docview_id(c.get("href") or "")
        if not doc_id:
            continue
        normalized.append({**c, "record_id": doc_id, "doc_id": doc_id})
    hit = pick_best_ebsco_search_result(paper, normalized)
    if hit:
        hit["doc_id"] = hit["record_id"]
    return hit


def pick_best_cnki_search_result(paper: dict[str, Any], candidates: list[dict[str, str]]) -> str:
    """Pick the best matching CNKI abstract href from search result rows by normalized title + author overlap."""
    target_title = "".join(re.findall(r"[\u4e00-\u9fff0-9a-zA-Z]+", (paper.get("title") or "").lower()))
    if not target_title or not candidates:
        return ""
    target_authors = [
        "".join(re.findall(r"[\u4e00-\u9fff]{2,}", part))
        for part in re.split(r"[;；,，、/\s]+", paper.get("authors") or "")
    ]
    target_authors = [a for a in target_authors if len(a) >= 2]

    best_score = 0.0
    best_href = ""
    for row in candidates:
        href = (row.get("href") or "").strip()
        if not href or "cnki.net" not in href.lower():
            continue
        r_title = "".join(re.findall(r"[\u4e00-\u9fff0-9a-zA-Z]+", (row.get("title") or "").lower()))
        if not r_title:
            continue
        if r_title == target_title:
            t_score = 1.0
        else:
            t_bgs = {target_title[i : i + 2] for i in range(max(1, len(target_title) - 1))}
            r_bgs = {r_title[i : i + 2] for i in range(max(1, len(r_title) - 1))}
            t_score = len(t_bgs & r_bgs) / max(1, len(t_bgs))
        if t_score < 0.65:
            continue
        a_bonus = 0.0
        if target_authors:
            r_auth = row.get("authors") or ""
            hits = sum(1 for a in target_authors if a in r_auth)
            a_bonus = 0.35 * (hits / len(target_authors))
        total = t_score + a_bonus
        if total > best_score:
            best_score = total
            best_href = href
    return best_href


class PlaywrightCDPClient:
    """Connects to the user's real everyday desktop Chrome via Playwright CDP (never downloads Chromium)."""

    def __init__(self, cdp_url: str, chunk_bytes: int = DEFAULT_CHUNK_BYTES) -> None:
        self.cdp_url = cdp_url
        self.chunk_bytes = chunk_bytes
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._tabs: dict[str, Any] = {}
        self._origins: dict[str, str] = {}
        self._owned_tabs: set[str] = set()
        self._browser_cdp: Any = None

    def connect(self) -> None:
        from playwright.sync_api import sync_playwright  # type: ignore

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.connect_over_cdp(self.cdp_url)
        if not self._browser.contexts:
            raise RuntimeError("No active browser context found on Chrome CDP endpoint.")
        self._context = self._browser.contexts[0]

    def set_download_directory(self, download_dir: Path) -> bool:
        """Temporarily redirect Chrome downloads into workspace via CDP (zero C-drive writes)."""
        download_dir.mkdir(parents=True, exist_ok=True)
        try:
            if self._browser_cdp is None:
                self._browser_cdp = self._browser.new_browser_cdp_session()
            self._browser_cdp.send(
                "Browser.setDownloadBehavior",
                {
                    "behavior": "allow",
                    "downloadPath": str(download_dir.resolve()),
                    "eventsEnabled": True,
                },
            )
            return True
        except Exception:
            return False

    def restore_default_downloads(self) -> None:
        if self._browser_cdp is not None:
            try:
                self._browser_cdp.send("Browser.setDownloadBehavior", {"behavior": "default"})
            except Exception:
                pass

    def close(self) -> None:
        self.restore_default_downloads()
        if self._browser_cdp is not None:
            try:
                self._browser_cdp.detach()
            except Exception:
                pass
            self._browser_cdp = None
        for key in list(self._owned_tabs):
            page = self._tabs.pop(key, None)
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass
        self._owned_tabs.clear()
        self._tabs.clear()
        self._origins.clear()
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:
                pass
            self._pw = None
            self._browser = None
            self._context = None

    def _create_background_page(self, origin_url: str) -> Any:
        # Prefer CDP Target.createTarget(..., background=True) so user's active tab keeps focus.
        # CRITICAL: Never poll `self._context.pages` with `time.sleep()` in Playwright sync_api —
        # `time.sleep()` blocks Playwright's greenlet dispatcher so new targets are never registered
        # until fallback `new_page()`, which used to spawn duplicate tabs for every publisher!
        target_id = ""
        cdp = None
        try:
            anchor = self._context.pages[0] if self._context.pages else None
            if anchor is not None:
                cdp = self._context.new_cdp_session(anchor)
                with self._context.expect_page(timeout=8_000) as page_info:
                    res = cdp.send("Target.createTarget", {"url": origin_url, "background": True})
                    target_id = str((res or {}).get("targetId") or "")
                page = page_info.value
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=20_000)
                except Exception:
                    pass
                return page
        except Exception:
            # If Chrome created a target that Playwright failed to attach, close it before fallback
            if target_id and cdp is not None:
                try:
                    cdp.send("Target.closeTarget", {"targetId": target_id})
                except Exception:
                    pass
        finally:
            if cdp is not None:
                try:
                    cdp.detach()
                except Exception:
                    pass

        page = self._context.new_page()
        page.goto(origin_url, wait_until="domcontentloaded", timeout=25_000)
        return page

    def ensure_tab(self, key: str, origin_url: str, background: bool = True) -> None:
        self._origins[key] = origin_url
        page = self._tabs.get(key)
        if page is not None:
            try:
                if not page.is_closed():
                    return
            except Exception:
                pass

        # Reuse an existing tab already on that publisher origin if available
        origin_host = origin_url.split("//", 1)[-1].split("/", 1)[0].lower()
        for p in self._context.pages:
            try:
                if not p.is_closed() and origin_host and origin_host in (p.url or "").lower():
                    self._tabs[key] = p
                    return
            except Exception:
                continue

        if background:
            page = self._create_background_page(origin_url)
        else:
            page = self._context.new_page()
            page.goto(origin_url, wait_until="domcontentloaded", timeout=25_000)
        self._tabs[key] = page
        self._owned_tabs.add(key)

    def bring_to_front(self, key: str) -> None:
        # Preserve foregrounded tabs on close() so users can complete human verification/CAPTCHA
        self._owned_tabs.discard(key)
        page = self._tabs.get(key)
        if page is not None:
            try:
                page.bring_to_front()
            except Exception:
                pass

    def open_challenge_page(self, key: str, challenge_url: str) -> None:
        """Navigate the publisher tab directly to the blocked URL so the user actually sees the Cloudflare/login widget."""
        self._owned_tabs.discard(key)
        page = self._tabs.get(key)
        if page is None:
            return
        try:
            if challenge_url and challenge_url.startswith("http"):
                try:
                    page.goto(challenge_url, wait_until="domcontentloaded", timeout=15_000)
                except Exception:
                    # PDF download or Cloudflare redirect may abort goto; tab is still displaying the challenge
                    pass
            page.bring_to_front()
        except Exception:
            pass

    def reset_tab_to_origin(self, key: str) -> None:
        """After human verification or context destruction, cleanly reset tab back to publisher origin."""
        origin = self._origins.get(key, "")
        page = self._tabs.get(key)
        try:
            if page is None or page.is_closed():
                if origin:
                    self._tabs.pop(key, None)
                    self.ensure_tab(key, origin, background=True)
                return
            if origin:
                page.goto(origin, wait_until="domcontentloaded", timeout=20_000)
                page.wait_for_timeout(400)
        except Exception:
            if origin:
                self._tabs.pop(key, None)
                self.ensure_tab(key, origin, background=True)

    def get_tab_url(self, key: str) -> str:
        page = self._tabs.get(key)
        if page is None:
            return ""
        try:
            return str(page.url or "")
        except Exception:
            return ""

    def fetch_chunked(
        self,
        key: str,
        url: str,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: str | None = None,
        timeout_ms: int = 25_000,
    ) -> BrowserFetchResult:
        def _eval(js: str, arg: Any = None) -> Any:
            return self._tabs[key].evaluate(js, arg)

        def _recover() -> None:
            self.reset_tab_to_origin(key)

        return chunked_fetch_with_recovery(
            eval_fn=_eval,
            recover_fn=_recover,
            url=url,
            method=method,
            headers=headers,
            body=body,
            timeout_ms=timeout_ms,
            chunk_bytes=self.chunk_bytes,
        )

    def sage_download_article(self, key: str, article_url: str, timeout_ms: int = 25_000) -> BrowserFetchResult:
        """Open a SAGE China mirror article page and capture its /website/journal/download?articleId= PDF."""
        page = self._tabs[key]
        page.goto(article_url, wait_until="domcontentloaded", timeout=timeout_ms)
        captured_url: dict[str, str] = {}

        def _on_req(req: Any) -> None:
            u = str(req.url or "")
            if "/website/journal/download" in u and "articleId=" in u:
                captured_url["url"] = u

        page.on("request", _on_req)
        try:
            art_id = page.evaluate(
                """() => {
                    const html = document.documentElement.innerHTML;
                    const m = html.match(/articleId["':=\\s]+([0-9a-zA-Z_-]{4,})/);
                    return m ? m[1] : '';
                }"""
            )
            if art_id:
                dl_url = f"https://sage.cnpereading.com/website/journal/download?articleId={art_id}"
                return self.fetch_chunked(key, dl_url, timeout_ms=timeout_ms)
            btn = page.locator("a:has-text('PDF'), button:has-text('PDF')").first
            if btn.count() > 0:
                btn.click(timeout=5_000)
                page.wait_for_timeout(1500)
            if captured_url.get("url"):
                return self.fetch_chunked(key, captured_url["url"], timeout_ms=timeout_ms)
        finally:
            try:
                page.remove_listener("request", _on_req)
            except Exception:
                pass
        return BrowserFetchResult(ok=False, status=404, url=article_url, error="sage_article_id_not_found")

    def _cnki_search_abstract_url(self, page: Any, paper: dict[str, Any]) -> tuple[str, str]:
        """Fallback: search kns.cnki.net by title to resolve a fresh abstract URL when missing or expired."""
        title = (paper.get("title") or "").strip()
        if not title:
            return "", "missing_title_for_cnki_search"
        page.goto("https://kns.cnki.net/kns8s/defaultresult/index", wait_until="domcontentloaded", timeout=25_000)
        cur_url = str(page.url or "")
        body_snip = page.evaluate("() => (document.body ? document.body.innerText.slice(0, 1000) : '')")
        if any(k in cur_url.lower() for k in ("verify", "captcha", "tcaptcha")) or any(
            k in body_snip for k in ("拼图校验", "安全验证", "请完成安全验证", "滑动拼图")
        ):
            return "", "cnki_puzzle_captcha"

        inp = page.locator("input#txt_search, input.search-input").first
        if inp.count() == 0:
            return "", "cnki_search_input_not_found"
        inp.fill(title[:80])
        btn = page.locator("input.search-btn, button.search-btn").first
        if btn.count() > 0:
            btn.click(timeout=5_000)
        else:
            inp.press("Enter")
        try:
            page.wait_for_selector("table.result-table-list tbody tr a.fz14", timeout=12_000)
        except Exception:
            return "", "cnki_search_no_results"

        candidates = page.evaluate(
            """() => {
                const rows = Array.from(document.querySelectorAll('table.result-table-list tbody tr'));
                return rows.slice(0, 10).map(tr => {
                    const a = tr.querySelector('a.fz14');
                    const auth = tr.querySelector('td.author');
                    return {
                        title: a ? (a.innerText || '').trim() : '',
                        href: a ? (a.href || '') : '',
                        authors: auth ? (auth.innerText || '').trim() : '',
                    };
                });
            }"""
        )
        hit = pick_best_cnki_search_result(paper, candidates or [])
        return (hit, "") if hit else ("", "cnki_search_no_title_match")

    def cnki_trigger_download(self, tab_key: str, paper: dict[str, Any]) -> dict[str, Any]:
        """Navigate a CNKI tab to article abstract (with title-search fallback) -> trigger same-tab #pdfDown."""
        page = self._tabs[tab_key]
        cnki_url = (paper.get("cnki_url") or paper.get("url") or "").strip()
        used_search = False

        if not cnki_url or "cnki.net" not in cnki_url.lower():
            cnki_url, err = self._cnki_search_abstract_url(page, paper)
            used_search = True
            if err == "cnki_puzzle_captcha":
                return {"status": "captcha", "url": str(page.url or ""), "reason": "cnki_puzzle_captcha"}
            if not cnki_url:
                return {"status": "missing_url", "url": str(page.url or ""), "reason": err or "missing_cnki_abstract_url"}

        page.goto(cnki_url, wait_until="domcontentloaded", timeout=25_000)
        cur_url = str(page.url or "")
        body_snip = page.evaluate("() => (document.body ? document.body.innerText.slice(0, 1000) : '')")
        if any(k in cur_url.lower() for k in ("verify", "captcha", "tcaptcha")) or any(
            k in body_snip for k in ("拼图校验", "安全验证", "请完成安全验证", "滑动拼图")
        ):
            return {"status": "captcha", "url": cur_url, "reason": "cnki_puzzle_captcha"}
        if "c_m_expire" in cur_url.lower() or "IP自动登录" in body_snip or "请先登录" in body_snip:
            return {"status": "session_expired", "url": cur_url, "reason": "cnki_session_expired"}

        pdf_href = page.evaluate(
            """() => {
                const el = document.querySelector('a#pdfDown, a[name="pdfDown"], a.btn-dlpdf');
                return el ? el.href : '';
            }"""
        )
        # If an old ?v=... CNKI abstract link expired and lacks #pdfDown, retry once via fresh title search!
        if not pdf_href and not used_search:
            fresh_url, err = self._cnki_search_abstract_url(page, paper)
            if err == "cnki_puzzle_captcha":
                return {"status": "captcha", "url": str(page.url or ""), "reason": "cnki_puzzle_captcha"}
            if fresh_url:
                page.goto(fresh_url, wait_until="domcontentloaded", timeout=25_000)
                cur_url = str(page.url or "")
                pdf_href = page.evaluate(
                    """() => {
                        const el = document.querySelector('a#pdfDown, a[name="pdfDown"], a.btn-dlpdf');
                        return el ? el.href : '';
                    }"""
                )

        if not pdf_href:
            return {"status": "no_pdf_btn", "url": cur_url, "reason": "cnki_pdfDown_not_found"}

        # Same-tab navigation preserves kns.cnki.net Referer and resets Chrome's per-tab download counter
        page.evaluate("(u) => { window.location.href = u; }", pdf_href)
        return {"status": "triggered", "url": cur_url, "pdf_href": pdf_href}

    def ebsco_probe_session(self, key: str = "ebsco", timeout_ms: int = 25_000) -> dict[str, Any]:
        """Probe https://research.ebsco.com/ on campus IP to auto-detect institutional opid (no login bypass)."""
        self.ensure_tab(key, "https://research.ebsco.com/", background=True)
        page = self._tabs[key]
        cur_url = str(page.url or "")
        opid = extract_ebsco_opid(cur_url)
        if opid:
            return {"authenticated": True, "opid": opid, "url": cur_url, "reason": "ok"}

        try:
            page.goto("https://research.ebsco.com/", wait_until="domcontentloaded", timeout=timeout_ms)
        except Exception as exc:
            return {"authenticated": False, "opid": "", "url": str(page.url or ""), "reason": f"ebsco_nav_err:{exc}"}

        deadline = time.monotonic() + min(12.0, max(4.0, timeout_ms / 1000.0))
        while time.monotonic() < deadline:
            cur_url = str(page.url or "")
            opid = extract_ebsco_opid(cur_url)
            if opid:
                return {"authenticated": True, "opid": opid, "url": cur_url, "reason": "ok"}
            low = cur_url.lower()
            if any(m in low for m in _EBSCO_AUTH_BLOCK_MARKERS):
                return {"authenticated": False, "opid": "", "url": cur_url, "reason": "ebsco_login_required"}
            page.wait_for_timeout(400)

        cur_url = str(page.url or "")
        opid = extract_ebsco_opid(cur_url)
        if opid:
            return {"authenticated": True, "opid": opid, "url": cur_url, "reason": "ok"}
        return {"authenticated": False, "opid": "", "url": cur_url, "reason": "ebsco_opid_not_detected"}

    def _ebsco_search_record_id(
        self,
        page: Any,
        opid: str,
        paper: dict[str, Any],
        timeout_ms: int = 25_000,
    ) -> tuple[str, str]:
        """Resolve an EBSCO recordId by exact DOI (first) or exact title phrase search."""
        explicit_id = (paper.get("ebsco_record_id") or "").strip() or extract_ebsco_record_id(paper.get("url") or "")
        if explicit_id:
            return explicit_id, ""

        doi = (paper.get("doi") or "").strip()
        raw_title = re.sub(r'["\r\n\t]+', " ", (paper.get("title") or "")).strip()
        clean_title = re.sub(r"\s+", " ", raw_title)[:160].strip()

        queries: list[str] = []
        if doi:
            queries.append(f'"{doi}"')
        if clean_title:
            queries.append(f'"{clean_title}"')
        if not queries:
            return "", "ebsco_missing_query"

        search_url = f"https://research.ebsco.com/c/{opid}/search"
        for query in queries:
            try:
                page.goto(search_url, wait_until="domcontentloaded", timeout=timeout_ms)
            except Exception:
                pass
            cur_url = str(page.url or "")
            if any(m in cur_url.lower() for m in _EBSCO_AUTH_BLOCK_MARKERS):
                return "", "ebsco_session_expired"

            try:
                box = page.locator("input[type='search'], [role='searchbox'], input[role='combobox']").first
                box.wait_for(state="visible", timeout=min(12_000, timeout_ms))
                box.fill(query)
                box.press("Enter")
            except Exception as exc:
                return "", f"ebsco_searchbox_err:{exc}"

            # Wait for either result links or explicit zero-result notice
            deadline = time.monotonic() + min(14.0, max(5.0, timeout_ms / 1000.0))
            while time.monotonic() < deadline:
                cur_url = str(page.url or "")
                if any(m in cur_url.lower() for m in _EBSCO_AUTH_BLOCK_MARKERS):
                    return "", "ebsco_session_expired"
                state_info = page.evaluate(
                    """() => {
                        const links = document.querySelectorAll('a[href*="/details/"], a[href*="/viewer/pdf/"]');
                        const body = (document.body ? document.body.innerText.slice(0, 1500) : '');
                        const noRes = /No results|0 results|结果总数[：:]\\s*0\\b|未找到结果/i.test(body);
                        const chal = /cloudflare|turnstile|captcha|verify you are human/i.test(body);
                        return { count: links.length, noRes, chal };
                    }"""
                )
                if state_info.get("chal"):
                    return "", "ebsco_challenge"
                if int(state_info.get("count") or 0) > 0 or state_info.get("noRes"):
                    break
                page.wait_for_timeout(350)

            candidates = page.evaluate(
                """() => {
                    const cards = Array.from(document.querySelectorAll('article, [data-auto="result-item"], li'));
                    const seen = new Set();
                    const out = [];
                    for (const card of cards) {
                        const links = Array.from(card.querySelectorAll('a[href*="/details/"], a[href*="/viewer/pdf/"]'));
                        if (!links.length) continue;
                        let recId = '';
                        let title = '';
                        let hasPdf = false;
                        let href = '';
                        for (const a of links) {
                            const h = a.getAttribute('href') || '';
                            const m = h.match(/\\/c\\/[a-zA-Z0-9_-]+\\/(?:viewer\\/pdf|details)\\/([a-zA-Z0-9_-]{4,48})/);
                            if (m && !recId) {
                                recId = m[1];
                                href = h;
                            }
                            if (h.includes('/viewer/pdf/')) hasPdf = true;
                            const txt = (a.innerText || '').trim();
                            if (txt.length > title.length && !/^(PDF|立即获取|访问选项|在线全文|Full Text)/i.test(txt)) {
                                title = txt;
                            }
                        }
                        if (!recId || seen.has(recId)) continue;
                        seen.add(recId);
                        const snip = (card.innerText || '').slice(0, 800);
                        if (/\\bPDF\\b|PDF Full Text|PDF 全文/i.test(snip)) hasPdf = true;
                        out.push({ record_id: recId, title, href, has_pdf: hasPdf, snippet: snip });
                        if (out.length >= 12) break;
                    }
                    return out;
                }"""
            )
            hit = pick_best_ebsco_search_result(paper, candidates or [])
            if hit and hit.get("record_id"):
                return str(hit["record_id"]), ""
        return "", "ebsco_not_found"

    def ebsco_fetch_pdf(
        self,
        key: str,
        opid: str,
        paper: dict[str, Any],
        timeout_ms: int = 30_000,
    ) -> BrowserFetchResult:
        """Resolve paper on EBSCOhost and fetch authentic publisher PDF bytes via signed cds/retrieve URL."""
        page = self._tabs[key]
        record_id, err = self._ebsco_search_record_id(page, opid, paper, timeout_ms=timeout_ms)
        if not record_id:
            if err in ("ebsco_session_expired", "ebsco_challenge"):
                return BrowserFetchResult(ok=False, status=401, url=str(page.url or ""), error=err, text_preview=err)
            return BrowserFetchResult(ok=False, status=404, url=str(page.url or ""), error=err or "ebsco_not_found")

        # Fast path: same-origin aggregator API returns signed content.ebscohost.com/cds/retrieve PDF URL
        api_url = (
            f"https://research.ebsco.com/api/researcher-edge-aggregator/v1/records/{record_id}/fulltext/pdf"
            f"?sourceRecordId={record_id}&opid={opid}&intent=download&lang=en-US"
        )
        meta = self.fetch_chunked(key, api_url, timeout_ms=timeout_ms)
        if meta.status == 429:
            return BrowserFetchResult(ok=False, status=429, url=api_url, error="ebsco_http_429")
        if meta.status in (401, 403):
            return BrowserFetchResult(
                ok=False,
                status=meta.status,
                url=api_url,
                text_preview=meta.text_preview,
                error=f"ebsco_api_http_{meta.status}",
            )

        signed_url = ""
        if meta.ok and meta.body_bytes:
            try:
                payload = json.loads(meta.body_bytes.decode("utf-8", errors="ignore"))
                if isinstance(payload, dict):
                    signed_url = str(payload.get("url") or payload.get("pdfUrl") or "").strip()
            except Exception:
                signed_url = ""

        if signed_url.startswith("http"):
            # 1) Playwright APIRequestContext shares browser cookies and bypasses browser CORS cleanly
            try:
                resp = self._context.request.get(
                    signed_url,
                    headers={"Referer": "https://research.ebsco.com/", "Accept": "application/pdf,*/*"},
                    timeout=timeout_ms,
                )
                raw = resp.body()
                if resp.status == 200 and b"%PDF-" in raw[:1024]:
                    return BrowserFetchResult(
                        ok=True,
                        status=200,
                        url=signed_url,
                        content_type="application/pdf",
                        body_bytes=raw,
                    )
            except Exception:
                pass
            # 2) Direct Python fallback over campus network (bypassing system proxy)
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                req = urllib.request.Request(
                    signed_url,
                    headers={"Referer": "https://research.ebsco.com/", "User-Agent": "Mozilla/5.0"},
                )
                with opener.open(req, timeout=max(10.0, timeout_ms / 1000.0)) as r:
                    raw = r.read()
                    if b"%PDF-" in raw[:1024]:
                        return BrowserFetchResult(
                            ok=True,
                            status=200,
                            url=signed_url,
                            content_type="application/pdf",
                            body_bytes=raw,
                        )
            except Exception:
                pass

        # Fallback: open viewer page and intercept the 200 cds/retrieve PDF response directly in memory
        viewer_url = f"https://research.ebsco.com/c/{opid}/viewer/pdf/{record_id}?x-system-initiated=true"
        try:
            with page.expect_response(
                lambda r: "cds/retrieve" in (r.url or "") and r.status == 200,
                timeout=timeout_ms,
            ) as resp_info:
                page.goto(viewer_url, wait_until="domcontentloaded", timeout=timeout_ms)
            raw = resp_info.value.body()
            if b"%PDF-" in raw[:1024]:
                return BrowserFetchResult(
                    ok=True,
                    status=200,
                    url=str(resp_info.value.url or viewer_url),
                    content_type="application/pdf",
                    body_bytes=raw,
                )
        except Exception as exc:
            cur_url = str(page.url or viewer_url)
            if any(m in cur_url.lower() for m in _EBSCO_AUTH_BLOCK_MARKERS):
                return BrowserFetchResult(ok=False, status=401, url=cur_url, error="ebsco_session_expired")
            return BrowserFetchResult(ok=False, status=404, url=viewer_url, error=f"ebsco_no_pdf:{exc}")

        return BrowserFetchResult(ok=False, status=404, url=viewer_url, error="ebsco_no_pdf")

    def proquest_probe_session(self, key: str = "proquest", timeout_ms: int = 25_000) -> dict[str, Any]:
        """Probe https://www.proquest.com/ on campus IP to auto-detect institutional accountid (no login bypass)."""
        self.ensure_tab(key, "https://www.proquest.com/", background=True)
        page = self._tabs[key]
        cur_url = str(page.url or "")
        aid = extract_proquest_account_id(cur_url)
        if aid:
            return {"authenticated": True, "account_id": aid, "url": cur_url, "reason": "ok"}

        try:
            page.goto("https://www.proquest.com/", wait_until="domcontentloaded", timeout=timeout_ms)
        except Exception as exc:
            return {"authenticated": False, "account_id": "", "url": str(page.url or ""), "reason": f"proquest_nav_err:{exc}"}

        deadline = time.monotonic() + min(12.0, max(4.0, timeout_ms / 1000.0))
        while time.monotonic() < deadline:
            cur_url = str(page.url or "")
            aid = extract_proquest_account_id(cur_url)
            if aid:
                return {"authenticated": True, "account_id": aid, "url": cur_url, "reason": "ok"}
            body_snip = ""
            try:
                body_snip = page.evaluate("() => (document.body ? document.body.innerText.slice(0, 800) : '')") or ""
            except Exception:
                body_snip = ""
            if "访问权限提供者" in body_snip or "access provided by" in body_snip.lower():
                return {"authenticated": True, "account_id": aid or "campus", "url": cur_url, "reason": "ok"}
            low = cur_url.lower()
            if any(m in low for m in _PROQUEST_AUTH_BLOCK_MARKERS) and "accountid=" not in low:
                return {"authenticated": False, "account_id": "", "url": cur_url, "reason": "proquest_login_required"}
            page.wait_for_timeout(400)

        return {"authenticated": False, "account_id": "", "url": str(page.url or ""), "reason": "proquest_unauthenticated"}

    def _proquest_search_doc_id(
        self,
        page: Any,
        account_id: str,
        paper: dict[str, Any],
        timeout_ms: int = 25_000,
    ) -> tuple[str, str]:
        """Resolve a ProQuest docview ID by exact DOI or title phrase search."""
        explicit_id = (paper.get("proquest_doc_id") or "").strip() or extract_proquest_docview_id(paper.get("url") or "")
        if explicit_id:
            return explicit_id, ""

        doi = (paper.get("doi") or "").strip()
        raw_title = re.sub(r'["\r\n\t]+', " ", (paper.get("title") or "")).strip()
        clean_title = re.sub(r"\s+", " ", raw_title)[:160].strip()

        queries: list[str] = []
        if doi:
            queries.append(f'"{doi}"')
        if clean_title:
            queries.append(f'ti("{clean_title}")')
        if not queries:
            return "", "proquest_missing_query"

        aid_qs = f"?accountid={account_id}" if account_id and account_id.isdigit() else ""
        base_url = f"https://www.proquest.com/{aid_qs}"

        for query in queries:
            try:
                page.goto(base_url, wait_until="domcontentloaded", timeout=timeout_ms)
            except Exception:
                pass
            cur_url = str(page.url or "")
            if any(m in cur_url.lower() for m in _PROQUEST_AUTH_BLOCK_MARKERS) and "accountid=" not in cur_url.lower():
                return "", "proquest_session_expired"

            try:
                box = page.locator("textarea#searchTerm, input#searchTerm, input[type='search'], [role='searchbox']").first
                box.wait_for(state="visible", timeout=min(12_000, timeout_ms))
                box.fill(query)
                box.press("Enter")
            except Exception as exc:
                return "", f"proquest_searchbox_err:{exc}"

            deadline = time.monotonic() + min(14.0, max(5.0, timeout_ms / 1000.0))
            while time.monotonic() < deadline:
                state_info = page.evaluate(
                    """() => {
                        const links = document.querySelectorAll('a[href*="/docview/"]');
                        const body = (document.body ? document.body.innerText.slice(0, 1500) : '');
                        const noRes = /0 results|found 0|找到\\s*0\\s*条|未找到/i.test(body);
                        const chal = /cloudflare|turnstile|captcha|verify you are human/i.test(body);
                        return { count: links.length, noRes, chal };
                    }"""
                )
                if state_info.get("chal"):
                    return "", "proquest_challenge"
                if int(state_info.get("count") or 0) > 0 or state_info.get("noRes"):
                    break
                page.wait_for_timeout(350)

            candidates = page.evaluate(
                """() => {
                    const items = Array.from(document.querySelectorAll('li.resultItem, div.resultItem, article'));
                    const seen = new Set();
                    const out = [];
                    for (const item of items) {
                        const links = Array.from(item.querySelectorAll('a[href*="/docview/"]'));
                        if (!links.length) continue;
                        let docId = '';
                        let title = '';
                        let href = '';
                        let hasPdf = false;
                        for (const a of links) {
                            const h = a.getAttribute('href') || '';
                            const m = h.match(/\\/docview\\/(\\d{6,20})/);
                            if (m && !docId) {
                                docId = m[1];
                                href = h;
                            }
                            if (/fulltextPDF/i.test(h)) hasPdf = true;
                            const txt = (a.innerText || '').trim();
                            if (txt.length > title.length && !/^(全文|Full text|PDF|摘要|Abstract)/i.test(txt)) {
                                title = txt;
                            }
                        }
                        if (!docId || seen.has(docId)) continue;
                        seen.add(docId);
                        const snip = (item.innerText || '').slice(0, 800);
                        if (/全文\\s*-\\s*PDF|Full text\\s*-\\s*PDF/i.test(snip)) hasPdf = true;
                        out.push({ doc_id: docId, title, href, has_pdf: hasPdf, snippet: snip });
                        if (out.length >= 12) break;
                    }
                    return out;
                }"""
            )
            hit = pick_best_proquest_search_result(paper, candidates or [])
            if hit and hit.get("doc_id"):
                return str(hit["doc_id"]), ""
        return "", "proquest_not_found"

    def proquest_fetch_pdf(
        self,
        key: str,
        account_id: str,
        paper: dict[str, Any],
        timeout_ms: int = 30_000,
    ) -> BrowserFetchResult:
        """Resolve a paper on ProQuest and pull authentic PDF bytes via signed media.proquest.com stream."""
        page = self._tabs[key]
        doc_id, err = self._proquest_search_doc_id(page, account_id, paper, timeout_ms=timeout_ms)
        if not doc_id:
            if err in ("proquest_session_expired", "proquest_challenge"):
                return BrowserFetchResult(ok=False, status=401, url=str(page.url or ""), error=err, text_preview=err)
            return BrowserFetchResult(ok=False, status=404, url=str(page.url or ""), error=err or "proquest_not_found")

        aid_qs = f"?accountid={account_id}" if account_id and account_id.isdigit() else ""
        viewer_url = f"https://www.proquest.com/docview/{doc_id}/fulltextPDF{aid_qs}"

        # Intercept the signed media.proquest.com PDF stream directly in memory (zero Downloads clutter)
        try:
            with page.expect_response(
                lambda r: "media.proquest.com/media/" in (r.url or "") and r.status == 200,
                timeout=timeout_ms,
            ) as resp_info:
                page.goto(viewer_url, wait_until="domcontentloaded", timeout=timeout_ms)
            raw = resp_info.value.body()
            if b"%PDF-" in raw[:1024]:
                return BrowserFetchResult(
                    ok=True,
                    status=200,
                    url=str(resp_info.value.url or viewer_url),
                    content_type="application/pdf",
                    body_bytes=raw,
                )
        except Exception:
            pass

        # Fallback: extract media.proquest.com signed PDF URL from rendered page HTML and fetch via shared cookies
        try:
            media_url = page.evaluate(
                """() => {
                    const html = document.documentElement ? document.documentElement.innerHTML : '';
                    const m = html.match(/https:\\/\\/media\\.proquest\\.com\\/media\\/[^"'\\s<>]+/);
                    return m ? m[0].replace(/&amp;/g, '&') : '';
                }"""
            )
            if media_url:
                resp = self._context.request.get(
                    media_url,
                    headers={"Referer": viewer_url, "Accept": "application/pdf,*/*"},
                    timeout=timeout_ms,
                )
                raw = resp.body()
                if resp.status == 200 and b"%PDF-" in raw[:1024]:
                    return BrowserFetchResult(
                        ok=True,
                        status=200,
                        url=media_url,
                        content_type="application/pdf",
                        body_bytes=raw,
                    )
        except Exception as exc:
            return BrowserFetchResult(ok=False, status=404, url=viewer_url, error=f"proquest_no_pdf:{exc}")

        return BrowserFetchResult(ok=False, status=404, url=viewer_url, error="proquest_no_pdf")
