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
        # Prefer CDP Target.createTarget(..., background=True) so user's active tab keeps focus
        existing = set(id(p) for p in self._context.pages)
        created_via_cdp = False
        try:
            anchor = self._context.pages[0] if self._context.pages else None
            if anchor is not None:
                cdp = self._context.new_cdp_session(anchor)
                try:
                    res = cdp.send("Target.createTarget", {"url": origin_url, "background": True})
                    created_via_cdp = bool(res and res.get("targetId"))
                finally:
                    cdp.detach()
                if created_via_cdp:
                    for _ in range(50):
                        for p in self._context.pages:
                            if id(p) not in existing:
                                try:
                                    p.wait_for_load_state("domcontentloaded", timeout=20_000)
                                except Exception:
                                    pass
                                return p
                        time.sleep(0.1)
        except Exception:
            created_via_cdp = False

        if created_via_cdp:
            # Target already created in Chrome — reuse newest matching page instead of opening a duplicate tab!
            origin_host = origin_url.split("//", 1)[-1].split("/", 1)[0].lower()
            for p in reversed(self._context.pages):
                try:
                    if not p.is_closed() and origin_host in (p.url or "").lower():
                        return p
                except Exception:
                    continue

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
