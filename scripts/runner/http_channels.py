"""Pure HTTP download track: Springer direct, Chinese official OA portals (domain-concurrent), and OpenAlex OA."""

from __future__ import annotations

import hashlib
import html
import json
import re
import shutil
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import campus_dl
from .config import ChinesePortalSpec
from .manifest import find_chinese_portal, strip_pua
from .qa_batch import BatchEmitter, has_qa_stop_signal
from .state import RunState

SLIDER_GUARD_RE = re.compile(
    r"(?:_guard/html\.js|easy_slider_html|geetest|nc_1_n1z|安全验证|滑动验证|人机验证|cf-turnstile)",
    re.IGNORECASE,
)
META_PDF_RE = re.compile(
    r'<meta[^>]+name=["\']citation_pdf_url["\'][^>]+content=["\']([^"\']+)["\']|'
    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']citation_pdf_url["\']',
    re.IGNORECASE,
)
MAGTECH_PDF_HREF_RE = re.compile(
    r'href=["\']([^"\']*downloadArticleFile\.do[^"\']*)["\']',
    re.IGNORECASE,
)
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
)


def build_legacy_ssl_context() -> ssl.SSLContext:
    """SSL context compatible with both modern HTTPS and legacy Chinese IIS/Tomcat portals."""
    ctx = campus_dl.build_ssl_context()
    if hasattr(ssl, "OP_LEGACY_SERVER_CONNECT"):
        ctx.options |= ssl.OP_LEGACY_SERVER_CONNECT
    if hasattr(ssl, "TLSVersion"):
        ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def is_slider_guard_html(html: str | bytes) -> bool:
    if isinstance(html, bytes):
        text = html[:8000].decode("utf-8", errors="ignore")
    else:
        text = html[:8000]
    return bool(SLIDER_GUARD_RE.search(text))


def extract_portal_pdf_url(article_url: str, html: str) -> str:
    """Extract direct PDF URL from Chinese journal article HTML or URL patterns."""
    m = META_PDF_RE.search(html or "")
    if m:
        raw = strip_pua(m.group(1) or m.group(2) or "")
        if raw:
            return urljoin(article_url, raw)

    m2 = MAGTECH_PDF_HREF_RE.search(html or "")
    if m2:
        raw = strip_pua(m2.group(1))
        if raw:
            return urljoin(article_url, raw)

    parsed = urlparse(article_url)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""

    if "alljournals.cn" in host and "/article/abstract/" in path:
        return article_url.replace("/article/abstract/", "/article/pdf/", 1)

    if any(d in host for d in ("iej.gdut.edu.cn", "aas.net.cn")) and "/article/doi/" in path:
        doi_part = path.split("/article/doi/", 1)[1].strip("/")
        if doi_part:
            return f"{parsed.scheme}://{parsed.netloc}/cn/article/pdf/preview/{doi_part}.pdf"

    return ""


def _curl_fallback_get(url: str, headers: dict[str, str], wall_clock_deadline: float) -> tuple[int, str, bytes]:
    curl_exe = shutil.which("curl.exe") or shutil.which("curl")
    if not curl_exe:
        raise RuntimeError("curl_not_available")
    cmd = [
        curl_exe,
        "-sSL",
        "--noproxy",
        "*",
        "--max-time",
        str(max(5, int(wall_clock_deadline))),
        "-w",
        "\n__CURL_STATUS__:%{http_code}\n__CURL_CTYPE__:%{content_type}",
    ]
    for k, v in headers.items():
        cmd.extend(["-H", f"{k}: {v}"])
    cmd.append(url)
    proc = subprocess.run(cmd, capture_output=True, timeout=max(10, int(wall_clock_deadline) + 5))
    if proc.returncode != 0:
        raise RuntimeError(f"curl_rc_{proc.returncode}")
    raw = proc.stdout
    marker = b"\n__CURL_STATUS__:"
    pos = raw.rfind(marker)
    if pos == -1:
        return 200, "", raw
    body = raw[:pos]
    tail = raw[pos + len(marker) :].decode("utf-8", errors="ignore")
    status_str = tail.split("\n", 1)[0].strip()
    ctype = ""
    if "__CURL_CTYPE__:" in tail:
        ctype = tail.split("__CURL_CTYPE__:", 1)[1].strip()
    return int(status_str) if status_str.isdigit() else 200, ctype, body


def direct_http_get(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
    wall_clock_deadline: float = 120.0,
    bypass_proxy: bool = True,
    legacy_tls: bool = False,
    allow_curl_fallback: bool = True,
    stop_event: threading.Event | None = None,
) -> tuple[int, str, bytes]:
    """Perform a polite HTTP GET with real wall-clock deadline, cancel check, and Windows Schannel fallback."""
    if stop_event is not None and stop_event.is_set():
        raise InterruptedError("stop_event_set")
    clean_url = strip_pua(url)
    hdrs = {"User-Agent": DEFAULT_UA}
    if headers:
        hdrs.update(headers)

    ctx = build_legacy_ssl_context() if legacy_tls else campus_dl.build_ssl_context()
    handlers: list[Any] = [urllib.request.HTTPSHandler(context=ctx)]
    if bypass_proxy:
        handlers.insert(0, urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)

    req = urllib.request.Request(clean_url, headers=hdrs)
    deadline_at = time.monotonic() + max(5.0, wall_clock_deadline)
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200) or 200
            ctype = resp.headers.get("Content-Type", "")
            chunks: list[bytes] = []
            while True:
                if stop_event is not None and stop_event.is_set():
                    raise InterruptedError("stop_event_set")
                if time.monotonic() > deadline_at:
                    raise TimeoutError(f"wall_clock_deadline_{int(wall_clock_deadline)}s")
                chunk = resp.read(65_536)
                if not chunk:
                    break
                chunks.append(chunk)
            return int(status), ctype, b"".join(chunks)
    except urllib.error.HTTPError as e:
        body = e.read(8192) if hasattr(e, "read") else b""
        return int(e.code), e.headers.get("Content-Type", "") if e.headers else "", body
    except (ssl.SSLError, urllib.error.URLError, ConnectionResetError) as e:
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("stop_event_set") from e
        if allow_curl_fallback and clean_url.startswith("https://"):
            return _curl_fallback_get(clean_url, hdrs, wall_clock_deadline)
        raise e


def _looks_like_scanned_cjk_pdf(data: bytes, paper: dict[str, Any], verify_msg: str) -> tuple[bool, int]:
    """Detect legitimate scanned/Founder-outline Chinese PDFs (>=3 pages, >=80KB, 0 CJK text)."""
    if paper.get("lang") != "zh" or len(data) < 80_000 or b"%PDF-" not in data[:1024]:
        return False, 0
    if "cjk_no_text" not in (verify_msg or ""):
        return False, 0
    try:
        import pymupdf  # type: ignore

        doc = pymupdf.open(stream=data, filetype="pdf")
        try:
            npages = len(doc)
        finally:
            doc.close()
        return npages >= 3, npages
    except Exception:
        return False, 0


class SpringerDirectChannel:
    """Direct campus-IP HTTP downloader for Springer Nature (10.1007/*)."""

    def __init__(
        self,
        workspace: Path,
        state: RunState,
        emitter: BatchEmitter,
        base_url: str = "https://link.springer.com",
        workers: int = 2,
        pause_seconds: float = 0.5,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.workspace = workspace
        self.state = state
        self.emitter = emitter
        self.base_url = base_url.rstrip("/")
        self.workers = max(1, workers)
        self.pause_seconds = pause_seconds
        self.stop_event = stop_event

    def _should_stop(self) -> bool:
        return bool((self.stop_event and self.stop_event.is_set()) or has_qa_stop_signal(self.workspace))

    def _download_one(self, paper: dict[str, Any]) -> tuple[bool, str]:
        if self._should_stop():
            return False, "stopped"
        doi = paper.get("doi") or ""
        if not doi:
            self.state.mark_failed(paper["index"], "missing_doi")
            return False, "missing_doi"

        url = f"{self.base_url}/content/pdf/{doi}.pdf"
        try:
            status, _, data = direct_http_get(
                url,
                timeout=25.0,
                wall_clock_deadline=60.0,
                bypass_proxy=True,
                stop_event=self.stop_event,
            )
            if status != 200:
                self.state.mark_failed(paper["index"], f"http_{status}")
                return False, f"http_{status}"
            ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(data, paper)
            if not ok:
                self.state.mark_failed(paper["index"], msg)
                return False, msg
            sha = hashlib.sha256(data).hexdigest()
            dup_of = self.state.find_duplicate_sha256(sha, exclude_index=int(paper["index"]))
            if dup_of is not None:
                self.state.mark_failed(paper["index"], f"duplicate_sha256_of_#{dup_of}")
                return False, f"duplicate_sha256_of_#{dup_of}"
            saved = campus_dl.save_atomic(self.workspace, paper, data)
            rel = f"{paper['folder']}/{paper['filename']}"
            self.state.mark_downloaded(paper["index"], "springer", rel, sha, pages, msg)
            self.emitter.record_landed(paper, saved, data, pages, True, msg)
            return True, msg
        except InterruptedError:
            return False, "stopped"
        except Exception as e:
            self.state.mark_failed(paper["index"], f"err:{type(e).__name__}")
            return False, f"err:{type(e).__name__}"
        finally:
            if self.pause_seconds > 0 and not self._should_stop():
                time.sleep(self.pause_seconds)

    def run(self, papers: list[dict[str, Any]]) -> dict[str, Any]:
        downloaded = 0
        failed = 0
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futs = [pool.submit(self._download_one, p) for p in papers]
            for fut in as_completed(futs):
                ok, _ = fut.result()
                if ok:
                    downloaded += 1
                else:
                    failed += 1
        return {"downloaded": downloaded, "failed": failed, "stop_kind": "done"}


class ChineseOAPortalChannel:
    """Per-domain concurrent downloader for Chinese official journal OA portals with shared slider breaker."""

    def __init__(
        self,
        workspace: Path,
        state: RunState,
        emitter: BatchEmitter,
        pause_seconds: float = 0.6,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.workspace = workspace
        self.state = state
        self.emitter = emitter
        self.pause_seconds = pause_seconds
        self.stop_event = stop_event

    def _should_stop(self) -> bool:
        return bool((self.stop_event and self.stop_event.is_set()) or has_qa_stop_signal(self.workspace))

    def _group_key(self, paper: dict[str, Any]) -> tuple[str, ChinesePortalSpec | None]:
        spec = find_chinese_portal(
            url=paper.get("url", ""),
            journal_info=paper.get("journal_info", ""),
            pdf_url=paper.get("pdf_url", ""),
        )
        if spec is not None:
            return spec.domain, spec
        u = paper.get("pdf_url") or paper.get("url") or ""
        parsed = urlparse(u)
        if parsed.hostname:
            prefix = parsed.path.strip("/").split("/", 1)[0] if parsed.hostname in {"127.0.0.1", "localhost"} else ""
            return f"{parsed.hostname}/{prefix}" if prefix else parsed.hostname, None
        return "unknown_cn_oa", None

    def _run_domain(self, domain_key: str, spec: ChinesePortalSpec | None, items: list[dict[str, Any]]) -> dict[str, int]:
        deadline = spec.stream_deadline_sec if spec else 120.0
        domain_workers = max(1, min(len(items), spec.workers if spec else 2))

        if spec and spec.slider_guarded:
            for p in items:
                self.state.reroute_paper(p["index"], "cnki", reason=f"slider_portal:{spec.domain}")
            return {"downloaded": 0, "rerouted": len(items)}

        circuit_open = threading.Event()
        counts = {"downloaded": 0, "rerouted": 0}
        count_lock = threading.Lock()

        def _process_one(paper: dict[str, Any]) -> None:
            if self._should_stop():
                return
            if circuit_open.is_set():
                self.state.reroute_paper(paper["index"], "cnki", reason=f"domain_slider_circuit_open:{domain_key}")
                with count_lock:
                    counts["rerouted"] += 1
                return

            article_url = strip_pua(paper.get("url") or "")
            pdf_url = strip_pua(paper.get("pdf_url") or "")
            if not pdf_url and not article_url:
                self.state.reroute_paper(paper["index"], "cnki", reason="no_oa_url")
                with count_lock:
                    counts["rerouted"] += 1
                return

            try:
                if not pdf_url:
                    st_a, _, html_bytes = direct_http_get(
                        article_url,
                        timeout=20.0,
                        wall_clock_deadline=45.0,
                        bypass_proxy=True,
                        legacy_tls=True,
                        stop_event=self.stop_event,
                    )
                    if st_a != 200 or is_slider_guard_html(html_bytes):
                        if is_slider_guard_html(html_bytes):
                            circuit_open.set()
                        self.state.reroute_paper(paper["index"], "cnki", reason=f"oa_article_blocked_{st_a}")
                        with count_lock:
                            counts["rerouted"] += 1
                        return
                    pdf_url = extract_portal_pdf_url(article_url, html_bytes.decode("utf-8", errors="ignore"))
                    if not pdf_url:
                        self.state.reroute_paper(paper["index"], "cnki", reason="oa_pdf_url_not_found")
                        with count_lock:
                            counts["rerouted"] += 1
                        return

                hdrs = {"Referer": article_url} if article_url else {}
                st_p, _, data = direct_http_get(
                    pdf_url,
                    headers=hdrs,
                    timeout=25.0,
                    wall_clock_deadline=deadline,
                    bypass_proxy=True,
                    legacy_tls=True,
                    stop_event=self.stop_event,
                )
                if st_p != 200:
                    self.state.reroute_paper(paper["index"], "cnki", reason=f"oa_pdf_http_{st_p}")
                    with count_lock:
                        counts["rerouted"] += 1
                    return

                if b"%PDF-" not in data[:1024]:
                    if is_slider_guard_html(data):
                        circuit_open.set()
                    self.state.reroute_paper(paper["index"], "cnki", reason="oa_slider_or_html")
                    with count_lock:
                        counts["rerouted"] += 1
                    return

                ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(data, paper)
                scanned_ok, scanned_pages = (False, 0)
                if not ok:
                    scanned_ok, scanned_pages = _looks_like_scanned_cjk_pdf(data, paper, msg)
                if not ok and not scanned_ok:
                    self.state.reroute_paper(paper["index"], "cnki", reason=f"oa_verify_fail:{msg}")
                    with count_lock:
                        counts["rerouted"] += 1
                    return

                sha = hashlib.sha256(data).hexdigest()
                dup_of = self.state.find_duplicate_sha256(sha, exclude_index=int(paper["index"]))
                if dup_of is not None:
                    self.state.reroute_paper(paper["index"], "cnki", reason=f"duplicate_sha256_of_#{dup_of}")
                    with count_lock:
                        counts["rerouted"] += 1
                    return

                final_pages = pages if ok else scanned_pages
                saved = campus_dl.save_atomic(self.workspace, paper, data)
                rel = f"{paper['folder']}/{paper['filename']}"
                self.state.mark_downloaded(paper["index"], "cn_oa", rel, sha, final_pages, msg)
                self.emitter.record_landed(paper, saved, data, final_pages, ok, msg)
                with count_lock:
                    counts["downloaded"] += 1
            except InterruptedError:
                return
            except Exception as e:
                self.state.reroute_paper(paper["index"], "cnki", reason=f"oa_err:{type(e).__name__}")
                with count_lock:
                    counts["rerouted"] += 1
            finally:
                if self.pause_seconds > 0 and not self._should_stop():
                    time.sleep(self.pause_seconds)

        # Probe item 0 first when workers > 1 so slider-guarded domains trip immediately without hitting N times
        if items and not self._should_stop():
            _process_one(items[0])
        rest = items[1:]
        if rest and not self._should_stop():
            if circuit_open.is_set():
                for p in rest:
                    self.state.reroute_paper(p["index"], "cnki", reason=f"domain_slider_circuit_open:{domain_key}")
                    counts["rerouted"] += 1
            elif domain_workers == 1:
                for p in rest:
                    if self._should_stop():
                        break
                    _process_one(p)
            else:
                with ThreadPoolExecutor(max_workers=domain_workers) as dpool:
                    futs = [dpool.submit(_process_one, p) for p in rest]
                    for fut in as_completed(futs):
                        fut.result()

        return counts

    def run(self, papers: list[dict[str, Any]]) -> dict[str, Any]:
        by_domain: dict[str, tuple[ChinesePortalSpec | None, list[dict[str, Any]]]] = {}
        for p in papers:
            key, spec = self._group_key(p)
            if key not in by_domain:
                by_domain[key] = (spec, [])
            by_domain[key][1].append(p)

        total_dl = 0
        total_rerouted = 0
        with ThreadPoolExecutor(max_workers=max(1, min(6, len(by_domain)))) as pool:
            futs = [
                pool.submit(self._run_domain, key, spec, items)
                for key, (spec, items) in by_domain.items()
            ]
            for fut in as_completed(futs):
                r = fut.result()
                total_dl += r["downloaded"]
                total_rerouted += r["rerouted"]
        return {"downloaded": total_dl, "rerouted_to_cnki": total_rerouted, "stop_kind": "done"}


class DirectOAChannel:
    """Pure-HTTP concurrent downloader for direct OA PDF URLs (JMLR, NeurIPS, ICML, AAAI, arXiv, etc.)."""

    def __init__(
        self,
        workspace: Path,
        state: RunState,
        emitter: BatchEmitter,
        workers: int = 3,
        pause_seconds: float = 0.4,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.workspace = workspace
        self.state = state
        self.emitter = emitter
        self.workers = max(1, workers)
        self.pause_seconds = pause_seconds
        self.stop_event = stop_event

    def _should_stop(self) -> bool:
        return bool((self.stop_event and self.stop_event.is_set()) or has_qa_stop_signal(self.workspace))

    def _download_one(self, paper: dict[str, Any]) -> tuple[bool, str]:
        if self._should_stop():
            return False, "stopped"
        pdf_url = (paper.get("pdf_url") or paper.get("oa_pdf_url") or "").strip()
        if not pdf_url.startswith(("http://", "https://")):
            self.state.mark_failed(paper["index"], "missing_direct_pdf_url")
            return False, "missing_direct_pdf_url"
        try:
            st, _, data = direct_http_get(
                pdf_url,
                headers={"User-Agent": "campus-paper-downloader/3.2 (academic-direct-oa)"},
                timeout=25.0,
                wall_clock_deadline=60.0,
                bypass_proxy=False,
                allow_curl_fallback=False,
                stop_event=self.stop_event,
            )
            if st != 200 or b"%PDF-" not in data[:1024]:
                self.state.mark_failed(paper["index"], f"direct_oa_http_{st}")
                return False, f"direct_oa_http_{st}"
            ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(data, paper)
            if not ok:
                self.state.mark_failed(paper["index"], f"direct_oa_verify:{msg}")
                return False, msg
            sha = hashlib.sha256(data).hexdigest()
            dup_of = self.state.find_duplicate_sha256(sha, exclude_index=int(paper["index"]))
            if dup_of is not None:
                self.state.mark_failed(paper["index"], f"duplicate_sha256_of_#{dup_of}")
                return False, f"duplicate_sha256_of_#{dup_of}"
            saved = campus_dl.save_atomic(self.workspace, paper, data)
            rel = f"{paper['folder']}/{paper['filename']}"
            self.state.mark_downloaded(paper["index"], "direct_oa", rel, sha, pages, f"direct_oa:{msg}")
            self.emitter.record_landed(paper, saved, data, pages, True, f"direct_oa:{msg}")
            return True, msg
        except InterruptedError:
            return False, "stopped"
        except Exception as e:
            self.state.mark_failed(paper["index"], f"direct_oa_err:{type(e).__name__}")
            return False, f"direct_oa_err:{type(e).__name__}"
        finally:
            if self.pause_seconds > 0 and not self._should_stop():
                time.sleep(self.pause_seconds)

    def run(self, papers: list[dict[str, Any]]) -> dict[str, Any]:
        downloaded = 0
        failed = 0
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futs = [pool.submit(self._download_one, p) for p in papers]
            for fut in as_completed(futs):
                ok, _ = fut.result()
                if ok:
                    downloaded += 1
                else:
                    failed += 1
        return {"downloaded": downloaded, "failed": failed, "stop_kind": "done"}


class OpenAlexOAChannel:
    """6-source legal OA waterfall (manifest oa_pdf_url -> Unpaywall -> OpenAlex -> OptOnline -> HAL -> arXiv)."""

    def __init__(
        self,
        workspace: Path,
        state: RunState,
        emitter: BatchEmitter,
        api_base: str = "https://api.openalex.org",
        mailto: str = "campus-paper-downloader@example.org",
        pause_seconds: float = 0.2,
        stop_event: threading.Event | None = None,
        unpaywall_base: str = "https://api.unpaywall.org",
        opt_online_base: str = "https://optimization-online.org",
        hal_base: str = "https://api.archives-ouvertes.fr",
        arxiv_base: str = "https://export.arxiv.org",
        enable_extra_repos: bool | None = None,
    ) -> None:
        self.workspace = workspace
        self.state = state
        self.emitter = emitter
        self.api_base = api_base.rstrip("/")
        self.mailto = mailto
        self.pause_seconds = pause_seconds
        self.stop_event = stop_event
        self.unpaywall_base = (unpaywall_base or "").rstrip("/")
        self.opt_online_base = (opt_online_base or "").rstrip("/")
        self.hal_base = (hal_base or "").rstrip("/")
        self.arxiv_base = (arxiv_base or "").rstrip("/")
        if enable_extra_repos is None:
            is_local_mock = self.api_base.startswith(("http://127.0.0.1", "http://localhost"))
            self.enable_extra_repos = not is_local_mock
        else:
            self.enable_extra_repos = bool(enable_extra_repos)
        self._openalex_rate_limited = False

    def _should_stop(self) -> bool:
        return bool((self.stop_event and self.stop_event.is_set()) or has_qa_stop_signal(self.workspace))

    @staticmethod
    def _title_overlap(target_title: str, cand_title: str) -> float:
        """Bidirectional content-word similarity (penalizes sibling papers with extra/swapped key nouns)."""
        t_clean = re.sub(r"[^a-z0-9]+", " ", campus_dl.fold_ascii(target_title)).strip()
        c_clean = re.sub(r"[^a-z0-9]+", " ", campus_dl.fold_ascii(cand_title)).strip()
        t_set = {w for w in t_clean.split() if len(w) >= 3 and w not in campus_dl.STOPWORDS}
        c_set = {w for w in c_clean.split() if len(w) >= 3 and w not in campus_dl.STOPWORDS}
        if not t_set or not c_set:
            return 0.0
        inter = len(t_set & c_set)
        return inter / max(len(t_set), len(c_set))

    def _lookup_manifest_oa_urls(self, paper: dict[str, Any]) -> list[str]:
        out: list[str] = []
        for field in ("oa_pdf_url", "pdf_url"):
            u = (paper.get(field) or "").strip()
            if u.startswith(("http://", "https://")) and u not in out:
                out.append(u)
        return out

    def _lookup_unpaywall_urls(self, paper: dict[str, Any]) -> list[str]:
        if not self.enable_extra_repos or not self.unpaywall_base:
            return []
        doi = (paper.get("doi") or "").strip()
        if not doi:
            return []
        url = f"{self.unpaywall_base}/v2/{urllib.parse.quote(doi, safe='/')}?email={urllib.parse.quote(self.mailto)}"
        try:
            st, _, body = direct_http_get(
                url,
                headers={"User-Agent": f"campus-paper-downloader/3.2 (mailto:{self.mailto})"},
                timeout=15.0,
                wall_clock_deadline=25.0,
                bypass_proxy=False,
                allow_curl_fallback=False,
                stop_event=self.stop_event,
            )
            if st != 200:
                return []
            data = json.loads(body.decode("utf-8", errors="ignore"))
            out: list[str] = []
            best = data.get("best_oa_location") or {}
            if best.get("url_for_pdf"):
                out.append(str(best["url_for_pdf"]))
            for loc in data.get("oa_locations") or []:
                u = (loc or {}).get("url_for_pdf")
                if u and str(u) not in out:
                    out.append(str(u))
            return out
        except InterruptedError:
            raise
        except Exception:
            return []

    def _candidate_pdf_urls(self, work: dict[str, Any]) -> list[str]:
        urls: list[str] = []
        best = work.get("best_oa_location") or {}
        if best.get("pdf_url"):
            urls.append(str(best["pdf_url"]))
        for loc in work.get("oa_locations") or []:
            u = (loc or {}).get("pdf_url")
            if u and str(u) not in urls:
                urls.append(str(u))
        return urls

    def _lookup_openalex_urls(self, paper: dict[str, Any]) -> list[str]:
        doi = paper.get("doi") or ""
        if not doi or not self.api_base or self._openalex_rate_limited:
            return []
        api_url = f"{self.api_base}/works/https://doi.org/{urllib.parse.quote(doi, safe='/')}"
        try:
            st, _, body = direct_http_get(
                api_url,
                headers={"User-Agent": f"campus-paper-downloader/3.0 (mailto:{self.mailto})"},
                timeout=15.0,
                wall_clock_deadline=25.0,
                bypass_proxy=False,
                allow_curl_fallback=False,
                stop_event=self.stop_event,
            )
            if st in (403, 429):
                self._openalex_rate_limited = True
                return []
            if st != 200:
                return []
            work = json.loads(body.decode("utf-8", errors="ignore"))
            return self._candidate_pdf_urls(work)
        except InterruptedError:
            raise
        except Exception:
            return []

    def _lookup_opt_online_urls(self, paper: dict[str, Any]) -> list[str]:
        if not self.enable_extra_repos or not self.opt_online_base:
            return []
        title = paper.get("title") or ""
        kws = [w for w in re.findall(r"[a-zA-Z0-9]+", campus_dl.fold_ascii(title)) if len(w) >= 4][:6]
        if len(kws) < 2:
            return []
        url = f"{self.opt_online_base}/wp-json/wp/v2/posts?search={urllib.parse.quote(' '.join(kws))}&per_page=5"
        try:
            st, _, body = direct_http_get(
                url,
                headers={"User-Agent": f"campus-paper-downloader/3.0 (mailto:{self.mailto})"},
                timeout=15.0,
                wall_clock_deadline=25.0,
                bypass_proxy=False,
                allow_curl_fallback=False,
                stop_event=self.stop_event,
            )
            if st != 200:
                return []
            posts = json.loads(body.decode("utf-8", errors="ignore"))
            if not isinstance(posts, list):
                return []
            out: list[str] = []
            for post in posts:
                ptitle = html.unescape(str((post.get("title") or {}).get("rendered") or ""))
                if self._title_overlap(title, ptitle) < 0.72:
                    continue
                content = str((post.get("content") or {}).get("rendered") or "")
                for pdf_u in re.findall(r'https?://[^"\'<>\s]+\.pdf', content, re.IGNORECASE):
                    if pdf_u not in out:
                        out.append(pdf_u)
            return out
        except InterruptedError:
            raise
        except Exception:
            return []

    def _lookup_hal_urls(self, paper: dict[str, Any]) -> list[str]:
        if not self.enable_extra_repos or not self.hal_base:
            return []
        title = paper.get("title") or ""
        kws = [w for w in re.findall(r"[a-zA-Z0-9]+", campus_dl.fold_ascii(title)) if len(w) >= 4][:6]
        if len(kws) < 2:
            return []
        q_expr = " AND ".join(kws)
        url = (
            f"{self.hal_base}/search/?q=title_t:({urllib.parse.quote(q_expr)})"
            "&fl=title_s,fileMain_s&wt=json&rows=5"
        )
        try:
            st, _, body = direct_http_get(
                url,
                headers={"User-Agent": f"campus-paper-downloader/3.0 (mailto:{self.mailto})"},
                timeout=15.0,
                wall_clock_deadline=25.0,
                bypass_proxy=False,
                allow_curl_fallback=False,
                stop_event=self.stop_event,
            )
            if st != 200:
                return []
            docs = ((json.loads(body.decode("utf-8", errors="ignore")) or {}).get("response") or {}).get("docs") or []
            out: list[str] = []
            for doc in docs:
                t_val = doc.get("title_s")
                ctitle = " ".join(t_val) if isinstance(t_val, list) else str(t_val or "")
                if self._title_overlap(title, ctitle) < 0.72:
                    continue
                fmain = str(doc.get("fileMain_s") or "").strip()
                if fmain and fmain not in out:
                    out.append(fmain)
            return out
        except InterruptedError:
            raise
        except Exception:
            return []

    def _lookup_arxiv_urls(self, paper: dict[str, Any]) -> list[str]:
        if not self.enable_extra_repos or not self.arxiv_base:
            return []
        import xml.etree.ElementTree as ET

        title = paper.get("title") or ""
        kws = [w for w in re.findall(r"[a-zA-Z0-9]+", campus_dl.fold_ascii(title)) if len(w) >= 5][:3]
        if not kws:
            return []
        first_auth = (paper.get("authors") or "").split(";")[0].strip().split()
        q_parts = [f"all:{w}" for w in kws]
        if first_auth:
            surname = re.sub(r"[^a-zA-Z]", "", campus_dl.fold_ascii(first_auth[-1]))
            if len(surname) >= 3:
                q_parts.insert(0, f"au:{surname}")
        url = f"{self.arxiv_base}/api/query?search_query={urllib.parse.quote(' AND '.join(q_parts))}&max_results=5"
        try:
            st, _, body = direct_http_get(
                url,
                headers={"User-Agent": f"campus-paper-downloader/3.0 (mailto:{self.mailto})"},
                timeout=15.0,
                wall_clock_deadline=25.0,
                bypass_proxy=False,
                allow_curl_fallback=False,
                stop_event=self.stop_event,
            )
            if st != 200:
                return []
            root = ET.fromstring(body)
            ns = {"a": "http://www.w3.org/2005/Atom"}
            out: list[str] = []
            for entry in root.findall("a:entry", ns):
                et = " ".join((entry.findtext("a:title", "", ns) or "").split())
                aid = (entry.findtext("a:id", "", ns) or "").strip()
                if self._title_overlap(title, et) >= 0.72 and "/abs/" in aid:
                    pdf_u = aid.replace("/abs/", "/pdf/") + ".pdf"
                    if pdf_u not in out:
                        out.append(pdf_u)
            return out
        except InterruptedError:
            raise
        except Exception:
            return []

    def _try_download_candidates(self, paper: dict[str, Any], source_tag: str, urls: list[str]) -> bool:
        for pdf_url in urls:
            if self._should_stop():
                return False
            try:
                pst, _, data = direct_http_get(
                    pdf_url,
                    timeout=20.0,
                    wall_clock_deadline=60.0,
                    bypass_proxy=False,
                    allow_curl_fallback=False,
                    stop_event=self.stop_event,
                )
                if pst != 200 or b"%PDF-" not in data[:1024]:
                    continue
                ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(data, paper)
                if not ok:
                    continue
                sha = hashlib.sha256(data).hexdigest()
                if self.state.find_duplicate_sha256(sha, exclude_index=int(paper["index"])) is not None:
                    continue
                saved = campus_dl.save_atomic(self.workspace, paper, data)
                rel = f"{paper['folder']}/{paper['filename']}"
                self.state.mark_downloaded(paper["index"], "openalex_oa", rel, sha, pages, f"{source_tag}:{msg}")
                self.emitter.record_landed(paper, saved, data, pages, True, f"{source_tag}:{msg}")
                return True
            except InterruptedError:
                raise
            except Exception:
                continue
        return False

    def run(self, papers: list[dict[str, Any]]) -> dict[str, Any]:
        downloaded = 0
        unavailable = 0
        for paper in papers:
            if self._should_stop():
                break
            try:
                got = False
                for source_tag, lookup in (
                    ("manifest_oa", self._lookup_manifest_oa_urls),
                    ("unpaywall", self._lookup_unpaywall_urls),
                    ("oa", self._lookup_openalex_urls),
                    ("opt_online", self._lookup_opt_online_urls),
                    ("hal", self._lookup_hal_urls),
                    ("arxiv", self._lookup_arxiv_urls),
                ):
                    if self._should_stop():
                        break
                    urls = lookup(paper)
                    if urls and self._try_download_candidates(paper, source_tag, urls):
                        downloaded += 1
                        got = True
                        break
                if not got and not self._should_stop():
                    self.state.mark_unavailable(paper["index"], "no_verified_oa_copy")
                    unavailable += 1
            except InterruptedError:
                break
            except Exception as e:
                self.state.mark_unavailable(paper["index"], f"openalex_err:{type(e).__name__}")
                unavailable += 1
            finally:
                if self.pause_seconds > 0 and not self._should_stop():
                    time.sleep(self.pause_seconds)

        return {"downloaded": downloaded, "unavailable": unavailable, "stop_kind": "done"}


class WileyTDMChannel:
    """Official Wiley TDM API v1 pure-HTTP PDF channel (zero Chrome, zero Cloudflare Turnstile)."""

    def __init__(
        self,
        workspace: Path,
        state: RunState,
        emitter: BatchEmitter,
        token: str,
        api_base: str = "https://api.wiley.com",
        pause_seconds: float = 0.5,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.workspace = workspace
        self.state = state
        self.emitter = emitter
        self.token = (token or "").strip()
        self.api_base = api_base.rstrip("/")
        self.pause_seconds = pause_seconds
        self.stop_event = stop_event

    def _should_stop(self) -> bool:
        return bool((self.stop_event and self.stop_event.is_set()) or has_qa_stop_signal(self.workspace))

    def run(self, papers: list[dict[str, Any]]) -> dict[str, Any]:
        downloaded = 0
        rerouted = 0
        if not self.token:
            for p in papers:
                self.state.reroute_paper(p["index"], "wiley", reason="wiley_tdm_no_token")
                rerouted += 1
            return {"downloaded": 0, "rerouted_to_browser": rerouted, "stop_kind": "done"}

        headers = {
            "Wiley-TDM-Client-Token": self.token,
            "Accept": "application/pdf",
            "User-Agent": "campus-paper-downloader/3.1 (academic-tdm)",
        }
        circuit_open = False
        circuit_reason = ""
        consecutive_failures = 0

        for idx_i, paper in enumerate(papers):
            if self._should_stop():
                break
            if circuit_open:
                self.state.reroute_paper(paper["index"], "wiley", reason=circuit_reason)
                rerouted += 1
                continue
            doi = (paper.get("doi") or "").strip()
            if not doi:
                self.state.reroute_paper(paper["index"], "wiley", reason="wiley_tdm_no_doi")
                rerouted += 1
                continue

            url = f"{self.api_base}/onlinelibrary/tdm/v1/articles/{urllib.parse.quote(doi, safe='')}"
            try:
                st, _, data = direct_http_get(
                    url,
                    headers=headers,
                    timeout=25.0,
                    wall_clock_deadline=60.0,
                    bypass_proxy=True,
                    allow_curl_fallback=False,
                    stop_event=self.stop_event,
                )
                if st in (401, 403, 429):
                    self.state.reroute_paper(paper["index"], "wiley", reason=f"wiley_tdm_http_{st}")
                    rerouted += 1
                    consecutive_failures += 1
                    if st in (401, 429) or consecutive_failures >= 2 or idx_i == 0:
                        circuit_open = True
                        circuit_reason = f"wiley_tdm_circuit_http_{st}"
                    continue
                if st != 200 or b"%PDF-" not in data[:1024]:
                    self.state.reroute_paper(paper["index"], "wiley", reason=f"wiley_tdm_non_pdf_{st}")
                    rerouted += 1
                    consecutive_failures += 1
                    if consecutive_failures >= 3:
                        circuit_open = True
                        circuit_reason = f"wiley_tdm_circuit_non_pdf_{st}"
                    continue
                ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(data, paper, min_pages=2)
                if not ok:
                    self.state.reroute_paper(paper["index"], "wiley", reason=f"wiley_tdm_verify:{msg}")
                    rerouted += 1
                    continue
                sha = hashlib.sha256(data).hexdigest()
                dup_of = self.state.find_duplicate_sha256(sha, exclude_index=int(paper["index"]))
                if dup_of is not None:
                    self.state.reroute_paper(paper["index"], "wiley", reason=f"wiley_tdm_duplicate_sha256_of_#{dup_of}")
                    rerouted += 1
                    continue
                saved = campus_dl.save_atomic(self.workspace, paper, data)
                rel = f"{paper['folder']}/{paper['filename']}"
                self.state.mark_downloaded(paper["index"], "wiley_tdm", rel, sha, pages, f"wiley_tdm:{msg}")
                self.emitter.record_landed(paper, saved, data, pages, True, f"wiley_tdm:{msg}")
                downloaded += 1
                consecutive_failures = 0
            except InterruptedError:
                break
            except Exception as e:
                self.state.reroute_paper(paper["index"], "wiley", reason=f"wiley_tdm_err:{type(e).__name__}")
                rerouted += 1
            finally:
                if self.pause_seconds > 0 and not self._should_stop():
                    time.sleep(self.pause_seconds)

        return {"downloaded": downloaded, "rerouted_to_browser": rerouted, "stop_kind": "done"}


class ElsevierTDMChannel:
    """Official Elsevier Full-Text PDF API pure-HTTP channel with automatic 1-page preview circuit breaker."""

    def __init__(
        self,
        workspace: Path,
        state: RunState,
        emitter: BatchEmitter,
        api_key: str,
        insttoken: str = "",
        api_base: str = "https://api.elsevier.com",
        pause_seconds: float = 0.5,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.workspace = workspace
        self.state = state
        self.emitter = emitter
        self.api_key = (api_key or "").strip()
        self.insttoken = (insttoken or "").strip()
        self.api_base = api_base.rstrip("/")
        self.pause_seconds = pause_seconds
        self.stop_event = stop_event

    def _should_stop(self) -> bool:
        return bool((self.stop_event and self.stop_event.is_set()) or has_qa_stop_signal(self.workspace))

    def run(self, papers: list[dict[str, Any]]) -> dict[str, Any]:
        downloaded = 0
        rerouted = 0
        if not self.api_key:
            for p in papers:
                self.state.reroute_paper(p["index"], "elsevier", reason="elsevier_tdm_no_key")
                rerouted += 1
            return {"downloaded": 0, "rerouted_to_browser": rerouted, "stop_kind": "done"}

        headers = {
            "X-ELS-APIKey": self.api_key,
            "Accept": "application/pdf",
            "User-Agent": "campus-paper-downloader/3.1 (academic-tdm)",
        }
        if self.insttoken:
            headers["X-ELS-Insttoken"] = self.insttoken

        circuit_open = False
        circuit_reason = ""
        consecutive_stubs = 0

        for paper in papers:
            if self._should_stop():
                break
            if circuit_open:
                self.state.reroute_paper(paper["index"], "elsevier", reason=circuit_reason)
                rerouted += 1
                continue
            doi = (paper.get("doi") or "").strip()
            if not doi:
                self.state.reroute_paper(paper["index"], "elsevier", reason="elsevier_tdm_no_doi")
                rerouted += 1
                continue

            url = f"{self.api_base}/content/article/doi/{urllib.parse.quote(doi, safe='/')}?httpAccept=application/pdf"
            try:
                st, _, data = direct_http_get(
                    url,
                    headers=headers,
                    timeout=25.0,
                    wall_clock_deadline=60.0,
                    bypass_proxy=True,
                    allow_curl_fallback=False,
                    stop_event=self.stop_event,
                )
                if st in (401, 403, 406, 429):
                    self.state.reroute_paper(paper["index"], "elsevier", reason=f"elsevier_tdm_http_{st}")
                    rerouted += 1
                    circuit_open = True
                    circuit_reason = f"elsevier_tdm_circuit_http_{st}"
                    continue
                if st != 200 or b"%PDF-" not in data[:1024]:
                    self.state.reroute_paper(paper["index"], "elsevier", reason=f"elsevier_tdm_non_pdf_{st}")
                    rerouted += 1
                    continue
                # Strict min_pages=2 gate catches Elsevier's 1-page preview stub when institutional PDF TDM is not enabled
                ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(data, paper, min_pages=2)
                if not ok:
                    self.state.reroute_paper(paper["index"], "elsevier", reason=f"elsevier_tdm_preview:{msg}")
                    rerouted += 1
                    if pages <= 1 or "too_few_pages" in msg:
                        consecutive_stubs += 1
                        if consecutive_stubs >= 2:
                            circuit_open = True
                            circuit_reason = "elsevier_tdm_1page_preview_fallback_to_browser"
                    continue
                sha = hashlib.sha256(data).hexdigest()
                dup_of = self.state.find_duplicate_sha256(sha, exclude_index=int(paper["index"]))
                if dup_of is not None:
                    self.state.reroute_paper(paper["index"], "elsevier", reason=f"elsevier_tdm_duplicate_sha256_of_#{dup_of}")
                    rerouted += 1
                    continue
                saved = campus_dl.save_atomic(self.workspace, paper, data)
                rel = f"{paper['folder']}/{paper['filename']}"
                self.state.mark_downloaded(paper["index"], "elsevier_tdm", rel, sha, pages, f"elsevier_tdm:{msg}")
                self.emitter.record_landed(paper, saved, data, pages, True, f"elsevier_tdm:{msg}")
                downloaded += 1
                consecutive_stubs = 0
            except InterruptedError:
                break
            except Exception as e:
                self.state.reroute_paper(paper["index"], "elsevier", reason=f"elsevier_tdm_err:{type(e).__name__}")
                rerouted += 1
            finally:
                if self.pause_seconds > 0 and not self._should_stop():
                    time.sleep(self.pause_seconds)

        return {"downloaded": downloaded, "rerouted_to_browser": rerouted, "stop_kind": "done"}
