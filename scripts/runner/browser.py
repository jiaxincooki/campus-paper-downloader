"""Chrome CDP auto-discovery, Playwright connect_over_cdp client, and 3 MiB chunked transfer."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence

from .config import DEFAULT_CHUNK_BYTES

DEFAULT_DEDICATED_CDP_PORT = 9223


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
    probe_port: int = 9222,
    probe_ports: Sequence[int] | None = None,
    user_data_dirs: list[Path] | None = None,
) -> str:
    """Auto-discover Chrome/Edge CDP endpoint.

    Prefers classic zero-popup HTTP debugging ports (9223 dedicated profile, then 9222)
    before falling back to Chrome 136+ DevToolsActivePort (which prompts per connection).
    """
    if explicit_url:
        return explicit_url.strip()

    if probe_ports is not None:
        ports_to_try = [int(p) for p in probe_ports if int(p) > 0]
    elif probe_port and probe_port > 0:
        ports_to_try = [DEFAULT_DEDICATED_CDP_PORT, int(probe_port)] if int(probe_port) != DEFAULT_DEDICATED_CDP_PORT else [int(probe_port)]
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
    """Locate desktop Chrome or Edge executable for zero-popup dedicated debugging launch."""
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
    port: int = DEFAULT_DEDICATED_CDP_PORT,
    profile_dir: Path | None = None,
    start_url: str = "https://www.sciencedirect.com/",
    wait_seconds: float = 8.0,
) -> dict[str, Any]:
    """Launch an isolated Chrome window with --remote-debugging-port & non-default --user-data-dir.

    Per Chrome 136+ official behavior, non-default --user-data-dir runs cleanly alongside the
    user's main Chrome and connects with ZERO per-connection 'Allow remote debugging?' popups.
    """
    existing = _probe_http_cdp_port(port)
    if existing:
        return {"cdp_url": existing, "port": port, "already_running": True, "profile_dir": str(profile_dir or "")}

    exe = find_chrome_executable()
    if not exe:
        raise RuntimeError("Could not locate Chrome or Edge executable on this machine.")

    if profile_dir is None:
        base = Path(os.environ.get("LOCALAPPDATA", "")) if sys.platform == "win32" else (Path.home() / ".cache")
        profile_dir = base / "CampusPaperChrome"
    profile_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        exe,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        start_url,
    ]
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
                "profile_dir": str(profile_dir),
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


class PlaywrightCDPClient:
    """Connects to the user's real desktop Chrome via Playwright CDP (never downloads Chromium)."""

    def __init__(self, cdp_url: str, chunk_bytes: int = DEFAULT_CHUNK_BYTES) -> None:
        self.cdp_url = cdp_url
        self.chunk_bytes = chunk_bytes
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._tabs: dict[str, Any] = {}
        self._owned_tabs: set[str] = set()

    def connect(self) -> None:
        from playwright.sync_api import sync_playwright  # type: ignore

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.connect_over_cdp(self.cdp_url)
        if not self._browser.contexts:
            raise RuntimeError("No active browser context found on Chrome CDP endpoint.")
        self._context = self._browser.contexts[0]

    def close(self) -> None:
        for key in list(self._owned_tabs):
            page = self._tabs.pop(key, None)
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass
        self._owned_tabs.clear()
        self._tabs.clear()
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
        existing = list(self._context.pages)
        try:
            anchor = existing[0] if existing else None
            if anchor is not None:
                cdp = self._context.new_cdp_session(anchor)
                try:
                    cdp.send("Target.createTarget", {"url": origin_url, "background": True})
                finally:
                    cdp.detach()
                for _ in range(30):
                    for p in self._context.pages:
                        if p not in existing:
                            try:
                                p.wait_for_load_state("domcontentloaded", timeout=20_000)
                            except Exception:
                                pass
                            return p
                    import time

                    time.sleep(0.1)
        except Exception:
            pass

        page = self._context.new_page()
        page.goto(origin_url, wait_until="domcontentloaded", timeout=25_000)
        return page

    def ensure_tab(self, key: str, origin_url: str, background: bool = True) -> None:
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
        page = self._tabs[key]
        return chunked_fetch_from_evaluator(
            page.evaluate,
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
            # Try clicking the PDF button or finding articleId in page state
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

    def cnki_trigger_download(self, tab_key: str, paper: dict[str, Any]) -> dict[str, Any]:
        """Navigate a CNKI tab to article abstract -> trigger same-tab #pdfDown (preserves Referer)."""
        page = self._tabs[tab_key]
        cnki_url = (paper.get("cnki_url") or paper.get("url") or "").strip()
        if not cnki_url or "cnki.net" not in cnki_url.lower():
            return {"status": "missing_url", "url": "", "reason": "missing_cnki_abstract_url"}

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
        if not pdf_href:
            return {"status": "no_pdf_btn", "url": cur_url, "reason": "cnki_pdfDown_not_found"}

        # Same-tab navigation preserves kns.cnki.net Referer and resets Chrome's per-tab download counter
        page.evaluate("(u) => { window.location.href = u; }", pdf_href)
        return {"status": "triggered", "url": cur_url, "pdf_href": pdf_href}
