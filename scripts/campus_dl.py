#!/usr/bin/env python3
"""Campus Paper Downloader CLI (decoupled, portable, zero hardcoded paths).

Subcommands:
  diagnose       Check campus IP, proxy settings, DNS, IPv6, and TCP 443 reachability.
  parse          Parse .docx / .csv / .xlsx / .txt task lists into papers.json.
  resolve-pii    Resolve Elsevier DOIs (10.1016/*) to PIIs via Crossref batch polite API.
  resolve-ieee   Resolve IEEE DOIs (10.1109/*) to IEEE Xplore arnumbers via doi.org.
  serve          Run localhost-only (127.0.0.1) strict PDF/ZIP receiver & queue server.
  audit          Audit all downloaded PDFs across pages 1-3 (title + author + pages).
  report         Reconcile disk state against papers.json into CSV/JSON reports.
  annotate-docx  Create a non-destructive .docx copy marking undownloaded items.

Run via uv (recommended):
  uv run --with pypdf --with certifi python scripts/campus_dl.py --help
"""

from __future__ import annotations

import argparse
import csv
import difflib
import hashlib
import io
import json
import logging
import os
import re
import shutil
import socket
import ssl
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

logging.getLogger("pypdf").setLevel(logging.ERROR)

STOPWORDS = {
    "a", "an", "the", "of", "for", "in", "on", "with", "and", "to", "by", "from",
    "at", "as", "is", "are", "under", "using", "based", "via", "into", "over",
}

ILLEGAL_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


# ---------------------------------------------------------------------------
# Helpers: Text Normalization & Safe Filenames
# ---------------------------------------------------------------------------

def fold_ascii(text: str) -> str:
    """Fold Latin diacritics & special letters to lowercase ASCII."""
    s = (
        (text or "")
        .replace("ł", "l").replace("Ł", "L")
        .replace("ø", "o").replace("Ø", "O")
        .replace("ß", "ss")
        .replace("đ", "d").replace("Đ", "D")
    )
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch)
    ).lower()


def sanitize_filename(name: str, fallback: str = "paper") -> str:
    clean = ILLEGAL_FILENAME_RE.sub(" ", (name or "").strip())
    clean = re.sub(r"\s+", " ", clean).strip(" .")
    if not clean:
        clean = fallback
    if not clean.lower().endswith(".pdf"):
        clean += ".pdf"
    return clean[:180] if len(clean) <= 180 else clean[:176].rstrip(" .") + ".pdf"


def extract_doi(text: str) -> str:
    m = re.search(r"10\.\d{4,9}/[^\s\"'<>]+", text or "")
    return m.group(0).rstrip(".,;)") if m else ""


def publisher_from_doi(doi: str) -> str:
    d = (doi or "").lower()
    if "cnki" in d:
        return "cnki"
    if d.startswith("10.1016/"):
        return "elsevier"
    if d.startswith("10.1080/"):
        return "tf"
    if d.startswith("10.1287/"):
        return "informs"
    if d.startswith("10.1007/"):
        return "springer"
    if d.startswith("10.1109/"):
        return "ieee"
    if d.startswith("10.1002/"):
        return "wiley"
    return "other"


def build_ssl_context() -> ssl.SSLContext:
    try:
        import certifi  # type: ignore
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def write_json(data: Any, output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = output_path.with_name(f"{output_path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, output_path)


# ---------------------------------------------------------------------------
# Module 1: Decoupled Input Parsers (.docx / .csv / .xlsx / .txt)
# ---------------------------------------------------------------------------

def parse_docx(path: Path) -> list[dict[str, Any]]:
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read("word/document.xml"))
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    body = root.find("w:body", ns)
    if body is None:
        return []

    lines: list[str] = []
    for p in body.findall("w:p", ns):
        txt = "".join(t.text or "" for t in p.findall(".//w:t", ns)).strip()
        if txt:
            lines.append(txt)

    papers: list[dict[str, Any]] = []
    current_section = ""
    i = 0
    while i < len(lines):
        line = lines[i]
        if "—— 保存到文件夹：" in line or "保存到文件夹：" in line and not re.match(r"^\d+\.\s+", line):
            current_section = line
            i += 1
            continue
        m = re.match(r"^(\d+)\.\s+(.+)$", line)
        if m and i + 1 < len(lines) and (
            lines[i + 1].startswith("作者：")
            or lines[i + 1].startswith("Authors:")
            or lines[i + 1].startswith("期刊：")
            or lines[i + 1].startswith("链接：")
        ):
            entry: dict[str, Any] = {
                "index": int(m.group(1)),
                "title": m.group(2).strip(),
                "section": current_section,
                "authors": "",
                "journal_info": "",
                "url": "",
                "doi": "",
                "filename": "",
                "folder": "",
            }
            j = i + 1
            while j < len(lines):
                nxt = lines[j]
                if "—— 保存到文件夹：" in nxt:
                    break
                if re.match(r"^(\d+)\.\s+", nxt) and j + 1 < len(lines) and (
                    lines[j + 1].startswith("作者：") or lines[j + 1].startswith("Authors:")
                ):
                    break
                if nxt.startswith("作者："):
                    entry["authors"] = nxt[3:].strip()
                elif nxt.startswith("Authors:"):
                    entry["authors"] = nxt[8:].strip()
                elif nxt.startswith("期刊："):
                    entry["journal_info"] = nxt[3:].strip()
                elif nxt.startswith("链接："):
                    entry["url"] = nxt[3:].strip()
                elif nxt.startswith("保存文件名："):
                    entry["filename"] = nxt[6:].strip()
                elif nxt.startswith("保存到文件夹："):
                    entry["folder"] = nxt[7:].strip()
                elif not entry["doi"] and extract_doi(nxt):
                    entry["url"] = nxt
                j += 1
            entry["doi"] = extract_doi(entry["url"] or entry["journal_info"])
            entry["filename"] = sanitize_filename(entry["filename"] or entry["title"], f"paper_{entry['index']}")
            entry["folder"] = entry["folder"] or "downloaded_papers"
            entry["publisher"] = publisher_from_doi(entry["doi"])
            papers.append(entry)
            i = j
        else:
            i += 1

    # Fallback: free-form .docx containing DOIs (one per paragraph)
    if not papers:
        idx = 0
        for line in lines:
            doi = extract_doi(line)
            if doi:
                idx += 1
                papers.append({
                    "index": idx,
                    "title": "",
                    "authors": "",
                    "journal_info": "",
                    "url": f"https://doi.org/{doi}",
                    "doi": doi,
                    "filename": sanitize_filename(doi.replace("/", "_"), f"paper_{idx}"),
                    "folder": "downloaded_papers",
                    "publisher": publisher_from_doi(doi),
                })
    return papers


def _row_to_paper(norm: dict[str, str], idx: int) -> dict[str, Any]:
    journal_info = (
        norm.get("journal_info")
        or norm.get("期刊")
        or norm.get("来源")
        or norm.get("来源期刊")
        or norm.get("journal")
        or ""
    )
    raw_url = norm.get("url") or norm.get("link") or norm.get("doi或链接") or norm.get("链接") or ""
    doi = extract_doi(norm.get("doi") or raw_url or journal_info)
    title = (
        norm.get("title")
        or norm.get("标题")
        or norm.get("篇名")
        or norm.get("题名")
        or norm.get("论文标题")
        or ""
    )
    authors = norm.get("authors") or norm.get("author") or norm.get("作者") or ""
    year = norm.get("year") or norm.get("年份") or norm.get("出版年") or ""
    rel_path = norm.get("relative_path") or norm.get("相对路径") or ""
    rel_folder, rel_fname = "", ""
    if rel_path and ("/" in rel_path or "\\" in rel_path):
        rp = Path(rel_path.replace("\\", "/"))
        rel_folder = rp.parent.as_posix().strip("./")
        rel_fname = rp.name
    folder = (
        norm.get("folder")
        or norm.get("保存到文件夹")
        or rel_folder
        or norm.get("journal_folder")
        or norm.get("类别")
        or norm.get("journal")
        or "downloaded_papers"
    )
    fname = norm.get("filename") or norm.get("保存文件名") or rel_fname or title or doi.replace("/", "_")
    raw_idx = norm.get("index") or norm.get("序号") or ""
    return {
        "index": int(raw_idx) if raw_idx.isdigit() else idx,
        "title": title,
        "authors": authors,
        "year": year,
        "journal_info": journal_info,
        "url": raw_url if raw_url.startswith("http") else (f"https://doi.org/{doi}" if doi else ""),
        "doi": doi,
        "filename": sanitize_filename(fname, f"paper_{idx}"),
        "folder": folder,
        "publisher": publisher_from_doi(doi),
    }


def parse_csv(path: Path) -> list[dict[str, Any]]:
    papers: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for idx, row in enumerate(reader, 1):
            norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            p = _row_to_paper(norm, idx)
            if not p["doi"] and not p["title"]:
                continue
            papers.append(p)
    return papers


def parse_txt(path: Path) -> list[dict[str, Any]]:
    papers: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        doi = extract_doi(line)
        if not doi:
            continue
        idx = len(papers) + 1
        papers.append({
            "index": idx,
            "title": "",
            "authors": "",
            "journal_info": "",
            "url": f"https://doi.org/{doi}",
            "doi": doi,
            "filename": sanitize_filename(doi.replace("/", "_"), f"paper_{idx}"),
            "folder": "downloaded_papers",
            "publisher": publisher_from_doi(doi),
        })
    return papers


def parse_xlsx(path: Path) -> list[dict[str, Any]]:
    try:
        import openpyxl  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "Reading .xlsx requires openpyxl. Run with: uv run --with openpyxl ..."
        ) from e
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    headers = [str(h or "").strip().lower() for h in rows[0]]
    papers: list[dict[str, Any]] = []
    for idx, r in enumerate(rows[1:], 1):
        row = {headers[k]: str(r[k] or "").strip() for k in range(min(len(headers), len(r)))}
        p = _row_to_paper(row, idx)
        if not p["doi"] and not p["title"]:
            continue
        papers.append(p)
    return papers


def cmd_parse(args: argparse.Namespace) -> None:
    inp = Path(args.input)
    workspace = Path(args.workspace)
    out = Path(args.output)
    ext = inp.suffix.lower()

    if ext == ".docx":
        papers = parse_docx(inp)
    elif ext == ".csv":
        papers = parse_csv(inp)
    elif ext in (".xlsx", ".xlsm"):
        papers = parse_xlsx(inp)
    elif ext == ".txt":
        papers = parse_txt(inp)
    else:
        raise RuntimeError(f"Unsupported input format: {ext} (supported: .docx, .csv, .xlsx, .txt)")

    if not papers:
        raise RuntimeError(f"No paper entries parsed from {inp}")

    # Create target folders cleanly inside workspace
    folders = sorted({p["folder"] for p in papers})
    for fdr in folders:
        (workspace / fdr).mkdir(parents=True, exist_ok=True)
    (workspace / "download_reports").mkdir(parents=True, exist_ok=True)

    write_json(papers, out)
    by_pub = Counter(p["publisher"] for p in papers)
    missing_doi = sum(1 for p in papers if not p["doi"])
    print(f"Success! Parsed {len(papers)} papers -> {out}")
    print(f"  Folders created ({len(folders)}): {', '.join(folders)}")
    print(f"  By publisher: {dict(by_pub)} | missing_doi={missing_doi}")


# ---------------------------------------------------------------------------
# Module 2: Crossref Polite Rate-Limited PII Resolver (stdlib urllib + lock)
# ---------------------------------------------------------------------------

class RateLimitError(Exception):
    """Raised when an external API returns HTTP 429 after retries."""


class CrossProcessRateLimiter:
    """File-backed monotonic rate limiter safe across concurrent subagents."""

    def __init__(self, key: str, requests_per_second: float):
        self.delay = 1.0 / max(requests_per_second, 0.1)
        self.lock_file = Path(tempfile.gettempdir()) / f"campus_dl_rl_{key}.stamp"
        self._last_local = 0.0

    def wait(self) -> None:
        now_wall = time.time()
        try:
            if self.lock_file.exists():
                prev = float(self.lock_file.read_text(encoding="utf-8").strip() or "0")
                wait_s = self.delay - (now_wall - prev)
                if 0 < wait_s < 60:
                    time.sleep(wait_s)
        except OSError:
            pass
        elapsed = time.monotonic() - self._last_local
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        self._last_local = time.monotonic()
        try:
            self.lock_file.write_text(f"{time.time():.6f}", encoding="utf-8")
        except OSError:
            pass


class CrossrefPIIClient:
    """Resolve Elsevier DOIs (10.1016/*) to PIIs via Crossref + doi.org fallback."""

    BASE_URL = "https://api.crossref.org/works"
    REQUESTS_PER_SECOND = 8.0

    def __init__(self, mailto: str = "campus-paper-downloader@example.org"):
        self.mailto = mailto
        self.ssl_ctx = build_ssl_context()
        self.limiter = CrossProcessRateLimiter("crossref", self.REQUESTS_PER_SECOND)
        self.headers = {
            "User-Agent": f"CampusPaperDownloader/1.3 (mailto:{mailto})",
            "Accept": "application/json",
        }

    def _get_json(self, url: str, retries: int = 3) -> dict[str, Any]:
        for attempt in range(retries):
            self.limiter.wait()
            req = urllib.request.Request(url, headers=self.headers)
            try:
                with urllib.request.urlopen(req, timeout=20, context=self.ssl_ctx) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                body = ""
                try:
                    body = e.read().decode("utf-8", errors="replace")[:500]
                except OSError:
                    body = str(e.reason)
                if e.code == 429:
                    ra = e.headers.get("Retry-After") if e.headers else None
                    wait = int(ra) if ra and ra.isdigit() else 2 ** (attempt + 1)
                    print(f"Rate limited (429) on {url}, waiting {wait}s...", file=sys.stderr)
                    if attempt == retries - 1:
                        raise RateLimitError(
                            f"HTTP 429 from {url} (limit={self.REQUESTS_PER_SECOND} req/s, Retry-After={ra}): {body}"
                        ) from e
                    time.sleep(min(wait, 30))
                    continue
                if e.code >= 500:
                    wait = 2 ** attempt
                    print(f"Server error {e.code} on {url}, retrying in {wait}s...", file=sys.stderr)
                    if attempt == retries - 1:
                        raise RuntimeError(f"HTTP {e.code} from {url} after {retries} retries: {body}") from e
                    time.sleep(wait)
                    continue
                raise RuntimeError(f"HTTP {e.code} from {url}: {body}") from e
            except urllib.error.URLError as e:
                if attempt == retries - 1:
                    raise RuntimeError(f"Network error on {url}: {e}") from e
                time.sleep(2 ** attempt)
        return {}

    @staticmethod
    def _extract_pii(msg: dict[str, Any]) -> str:
        for alt in msg.get("alternative-id") or []:
            if re.match(r"^S[0-9A-Z]{10,}$", str(alt)):
                return str(alt).upper()
        for lk in msg.get("link") or []:
            m = re.search(r"pii/(S[0-9A-Z]{10,})", str(lk.get("URL", "")), re.I)
            if m:
                return m.group(1).upper()
        return ""

    def resolve_pii(self, doi: str) -> str:
        url = f"{self.BASE_URL}/{urllib.parse.quote(doi, safe='')}"
        try:
            msg = self._get_json(url).get("message", {})
            pii = self._extract_pii(msg)
            if pii:
                return pii
        except RateLimitError:
            raise
        except RuntimeError as e:
            print(f"Crossref miss for {doi}: {e}", file=sys.stderr)

        # Fallback: single HEAD/GET redirect check via doi.org
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=self.ssl_ctx))
        req = urllib.request.Request(f"https://doi.org/{doi}", headers=self.headers)
        try:
            opener.open(req, timeout=15)
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location", "") if e.headers else ""
            m = re.search(r"pii/(S[0-9A-Z]{10,})", loc, re.I)
            if m:
                return m.group(1).upper()
        except Exception:
            pass
        return ""

    def resolve_piis_batch(self, dois: list[str], batch_size: int = 40) -> dict[str, str]:
        """Resolve multiple Elsevier DOIs via Crossref filter queries (polite 0.45s gap)."""
        resolved: dict[str, str] = {}
        clean_dois = [d.strip() for d in dois if d and d.strip()]
        for i in range(0, len(clean_dois), batch_size):
            chunk = clean_dois[i : i + batch_size]
            flt = ",".join(f"doi:{d}" for d in chunk)
            qs = urllib.parse.urlencode({
                "filter": flt,
                "rows": str(len(chunk) + 10),
                "select": "DOI,alternative-id,link",
            })
            url = f"{self.BASE_URL}?{qs}"
            try:
                data = self._get_json(url)
                for item in data.get("message", {}).get("items", []) or []:
                    d = str(item.get("DOI") or "").strip().lower()
                    pii = self._extract_pii(item)
                    if d and pii:
                        resolved[d] = pii
            except RateLimitError:
                raise
            except RuntimeError as e:
                print(f"Crossref batch miss ({len(chunk)} DOIs): {e}", file=sys.stderr)
            if i + batch_size < len(clean_dois):
                time.sleep(0.45)
        return resolved


def cmd_resolve_pii(args: argparse.Namespace) -> None:
    papers = json.loads(Path(args.papers).read_text(encoding="utf-8"))
    out = Path(args.output)
    existing: dict[str, str] = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}

    targets = [
        p for p in papers
        if publisher_from_doi(p.get("doi", "")) == "elsevier" and str(p["index"]) not in existing
    ]
    if args.limit > 0:
        targets = targets[: args.limit]

    client = CrossrefPIIClient(mailto=args.mailto)
    resolved_now = 0
    missing: list[int] = []

    # Fast polite Crossref batch filter pass (up to 40 DOIs per call)
    batch_size = max(1, min(int(args.batch_size), 50))
    for i in range(0, len(targets), batch_size):
        chunk = targets[i : i + batch_size]
        batch_map = client.resolve_piis_batch([p["doi"] for p in chunk], batch_size=batch_size)
        for p in chunk:
            pii = batch_map.get(p["doi"].strip().lower(), "")
            if pii:
                existing[str(p["index"])] = pii
                resolved_now += 1
        write_json(existing, out)

    # Single-DOI + doi.org redirect fallback for any remaining misses
    for p in targets:
        if str(p["index"]) in existing:
            continue
        pii = client.resolve_pii(p["doi"])
        if pii:
            existing[str(p["index"])] = pii
            resolved_now += 1
        else:
            missing.append(p["index"])
        write_json(existing, out)

    write_json(existing, out)
    print(f"Success! Elsevier PIIs saved to {out} (total={len(existing)}, newly_resolved={resolved_now}, missing={len(missing)})")
    if missing:
        print(f"  Missing indices: {missing[:20]}", file=sys.stderr)


def cmd_resolve_ieee(args: argparse.Namespace) -> None:
    """Resolve IEEE DOIs (10.1109/*) to IEEE Xplore arnumbers via doi.org redirect."""
    papers = json.loads(Path(args.papers).read_text(encoding="utf-8"))
    out = Path(args.output)
    existing: dict[str, str] = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}

    targets = [
        p for p in papers
        if publisher_from_doi(p.get("doi", "")) == "ieee" and str(p["index"]) not in existing
    ]
    if args.limit > 0:
        targets = targets[: args.limit]

    ssl_ctx = build_ssl_context()
    limiter = CrossProcessRateLimiter("doiorg_ieee", 5.0)
    headers = {"User-Agent": "CampusPaperDownloader/1.3"}

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=ssl_ctx))
    resolved_now = 0
    missing: list[int] = []

    for p in targets:
        arn = ""
        for attempt in range(3):
            limiter.wait()
            req = urllib.request.Request(f"https://doi.org/{p['doi']}", headers=headers)
            try:
                opener.open(req, timeout=15)
            except urllib.error.HTTPError as e:
                loc = e.headers.get("Location", "") if e.headers else ""
                m = re.search(r"/document/(\d+)", loc)
                if m:
                    arn = m.group(1)
                    break
            except Exception:
                time.sleep(0.5 * (attempt + 1))
        if arn:
            existing[str(p["index"])] = arn
            resolved_now += 1
        else:
            missing.append(p["index"])
        if resolved_now and resolved_now % 20 == 0:
            write_json(existing, out)

    write_json(existing, out)
    print(f"Success! IEEE arnumbers saved to {out} (total={len(existing)}, newly_resolved={resolved_now}, missing={len(missing)})")
    if missing:
        print(f"  Missing indices: {missing[:20]}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Module 3: Strict First-3-Pages PDF Content Verifier
# ---------------------------------------------------------------------------

class PDFVerifier:
    """Verifies PDF integrity and matches page-1/first-3-pages content to paper metadata."""

    _CJK_BODY_CUT_RE = re.compile(
        r"(?:0前言|1引言|1绪论|1概述|参考文献|1introduction|references)",
        re.IGNORECASE,
    )

    @staticmethod
    def _parse_cjk_authors(raw: str) -> list[str]:
        """Parse Chinese author strings separated by semicolons, commas, dunhao, or spaces."""
        text = (raw or "").strip()
        if not text:
            return []
        has_explicit_sep = bool(re.search(r"[;；,，、/]+", text))
        authors: list[str] = []
        if has_explicit_sep:
            for part in re.split(r"[;；,，、/]+", text):
                # Join inner spaces in names like "吴 锐" while stripping affiliations/digits
                cjk = "".join(re.findall(r"[\u4e00-\u9fff]+", part))
                if len(cjk) >= 2:
                    authors.append(cjk)
        else:
            tokens = [
                "".join(re.findall(r"[\u4e00-\u9fff]+", tok))
                for tok in re.split(r"\s+", text)
            ]
            tokens = [t for t in tokens if t]
            i = 0
            while i < len(tokens):
                # Merge split 2-char Chinese names written as "张 静"
                if len(tokens[i]) == 1 and i + 1 < len(tokens) and len(tokens[i + 1]) == 1:
                    authors.append(tokens[i] + tokens[i + 1])
                    i += 2
                else:
                    if len(tokens[i]) >= 2:
                        authors.append(tokens[i])
                    i += 1
        seen: set[str] = set()
        out: list[str] = []
        for a in authors:
            if a not in seen:
                seen.add(a)
                out.append(a)
        return out

    @classmethod
    def _cjk_meta_zone(cls, page1_compact: str) -> str:
        """Return page-1 header/title/author/abstract zone, excluding body/references citations."""
        m = cls._CJK_BODY_CUT_RE.search(page1_compact)
        if m and m.start() >= 80:
            return page1_compact[: min(m.start(), 1200)]
        return page1_compact[:1000]

    @staticmethod
    def _extract_pages_split(pdf_bytes: bytes, max_pages: int = 3) -> tuple[int, str, str]:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(pdf_bytes))
        npages = len(reader.pages)
        page_texts = [
            re.sub(r"-\s+", "", fold_ascii(reader.pages[i].extract_text() or ""))
            for i in range(min(max_pages, npages))
        ]
        p1 = page_texts[0] if page_texts else ""
        return npages, p1, " ".join(page_texts)

    @staticmethod
    def _extract_pages_split_pymupdf(pdf_bytes: bytes, max_pages: int = 3) -> tuple[int, str, str] | None:
        try:
            import pymupdf  # type: ignore
        except ImportError:
            return None
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        try:
            npages = len(doc)
            page_texts = [
                re.sub(r"-\s+", "", fold_ascii(doc[i].get_text() or ""))
                for i in range(min(max_pages, npages))
            ]
            p1 = page_texts[0] if page_texts else ""
            return npages, p1, " ".join(page_texts)
        finally:
            doc.close()

    @classmethod
    def _extract_first_pages(cls, pdf_bytes: bytes, max_pages: int = 3) -> tuple[int, str]:
        npages, _, all_txt = cls._extract_pages_split(pdf_bytes, max_pages=max_pages)
        return npages, all_txt

    @classmethod
    def _extract_first_pages_pymupdf(cls, pdf_bytes: bytes, max_pages: int = 3) -> tuple[int, str] | None:
        res = cls._extract_pages_split_pymupdf(pdf_bytes, max_pages=max_pages)
        return (res[0], res[2]) if res is not None else None

    @classmethod
    def score_text(
        cls,
        low_text: str,
        paper: dict[str, Any],
        page1_text: str | None = None,
    ) -> tuple[bool, float, str]:
        title = paper.get("title") or ""
        cjk_title = "".join(ch for ch in title if "\u4e00" <= ch <= "\u9fff")
        if len(cjk_title) >= 4:
            p1_src = page1_text if page1_text is not None else low_text
            compact_p1 = re.sub(r"[\W_]+", "", p1_src, flags=re.UNICODE)
            cjk_in_p1 = sum(1 for ch in compact_p1 if "\u4e00" <= ch <= "\u9fff")
            if cjk_in_p1 < 15:
                return False, 0.0, "cjk_no_text_needs_pymupdf_or_visual"

            meta_zone = cls._cjk_meta_zone(compact_p1)
            cjk_runs = re.findall(r"[\u4e00-\u9fff]{2,}", title)
            bigrams = [run[i : i + 2] for run in cjk_runs for i in range(len(run) - 1)]
            if bigrams:
                matched_bg = sum(1 for bg in bigrams if bg in meta_zone)
                bg_ratio = matched_bg / len(bigrams)
                bg_detail = f"p1_bg={matched_bg}/{len(bigrams)}"
            else:
                matched_ch = sum(1 for ch in cjk_title if ch in meta_zone)
                bg_ratio = matched_ch / len(cjk_title)
                bg_detail = f"p1_cjk={matched_ch}/{len(cjk_title)}"

            lcs = difflib.SequenceMatcher(None, cjk_title, meta_zone, autojunk=False).find_longest_match(
                0, len(cjk_title), 0, len(meta_zone)
            )
            lcs_ratio = lcs.size / len(cjk_title)

            cjk_authors = cls._parse_cjk_authors(paper.get("authors") or "")
            matched_auth = sum(1 for a in cjk_authors if a in meta_zone)
            auth_ratio = matched_auth / len(cjk_authors) if cjk_authors else 1.0
            detail = f"{bg_detail},lcs={lcs_ratio:.2f},auth={matched_auth}/{len(cjk_authors)}"

            # Strict CJK gate: NEVER pass auth=0 when authors are known (prevents same-domain swap!)
            if cjk_authors:
                if matched_auth == 0:
                    return False, bg_ratio, f"auth_miss:{detail}"
                ok = bg_ratio >= 0.60 and (lcs_ratio >= 0.35 or bg_ratio >= 0.80)
            else:
                # When author metadata is absent, require strong contiguous title match on page 1
                ok = bg_ratio >= 0.85 and lcs_ratio >= 0.60
            score = auth_ratio * 2.5 + bg_ratio * 2.5 + lcs_ratio * 1.0
            return ok, score, detail

        if not title or len(low_text.strip()) < 80:
            return True, 1.0, "ok(minimal_metadata_or_scanned)"

        kws = [w for w in re.findall(r"[a-z0-9]+", fold_ascii(title)) if len(w) >= 3 and w not in STOPWORDS]
        matched_kw = sum(1 for k in kws if k in low_text)
        kw_ratio = matched_kw / len(kws) if kws else 1.0

        surnames = []
        for a in re.split(r"[;,]", paper.get("authors") or ""):
            parts = [x.strip() for x in re.split(r"\s+", fold_ascii(a).strip()) if len(x.strip()) >= 3]
            if parts:
                surnames.append(parts[-1])
        matched_auth = sum(1 for s in surnames if s in low_text)
        auth_ratio = matched_auth / len(surnames) if surnames else 1.0

        # Check contiguous 4-word title phrase for strict fallback when legacy fonts garble an author surname
        title_words = [w for w in re.findall(r"[a-z0-9]+", fold_ascii(title)) if len(w) >= 2]
        compact_en = re.sub(r"[^a-z0-9]+", " ", low_text)
        phrase_hit = False
        if len(title_words) >= 4:
            for i in range(len(title_words) - 3):
                if " ".join(title_words[i : i + 4]) in compact_en:
                    phrase_hit = True
                    break

        # v3.2 P0-1 Page-1 title-zone gate: prevent a same-author follow-up paper that cites the target
        # title verbatim inside Page 2-3 Related Work (or shares unordered keywords across a different title)
        # from falsely passing!
        p1_raw = fold_ascii(page1_text or "")
        p1_zone = p1_raw[:1200]
        p1_gate_ok = True
        p1_detail = ""
        if len(p1_zone.strip()) >= 80 and len(kws) >= 3:
            p1_matched = sum(1 for k in kws if k in p1_zone)
            p1_ratio = p1_matched / len(kws)
            p1_compact = re.sub(r"[^a-z0-9]+", " ", p1_zone)
            p1_phrase = False
            if len(title_words) >= 4:
                for i in range(len(title_words) - 3):
                    if " ".join(title_words[i : i + 4]) in p1_compact:
                        p1_phrase = True
                        break
            # Isolate the Page-1 header (before Abstract / Introduction) and check ordered adjacent bigrams
            # so a sibling paper (e.g. "... Arc Selection ... in Column Generation" vs "... Column Selection
            # for Column Generation") fails cleanly even when every unigram happens to appear on Page 1.
            p1_head_src = p1_zone
            m_cut = re.search(r"\b(?:abstract|1\.?\s+introduction|keywords)\b", p1_zone[40:])
            if m_cut:
                p1_head_src = p1_zone[: 40 + m_cut.start()]
            p1_head_compact = re.sub(r"[^a-z0-9]+", " ", p1_head_src).strip()
            p1_bg_ok = True
            bg_detail = ""
            if len(title_words) >= 4 and len(p1_head_compact) >= 40:
                bigrams = list(zip(title_words, title_words[1:]))
                p1_padded = f" {p1_head_compact} "
                matched_bg = sum(
                    1
                    for w1, w2 in bigrams
                    if f" {w1} {w2} " in p1_padded or f" {w1}{w2} " in p1_padded
                )
                bg_ratio = matched_bg / len(bigrams)
                p1_bg_ok = bg_ratio >= 0.60
                bg_detail = f",p1_bg={matched_bg}/{len(bigrams)}"
            # Require strong Page-1 top match; reject if the title only appeared in Page 2-3 citations!
            p1_gate_ok = p1_bg_ok and ((p1_ratio >= 0.70) or (p1_ratio >= 0.55 and p1_phrase))
            p1_detail = f",p1_kw={p1_matched}/{len(kws)}{bg_detail}"

        ok = p1_gate_ok and (
            (kw_ratio >= 0.60 and (not surnames or matched_auth > 0))
            or (kw_ratio >= 0.90 and len(kws) >= 5 and phrase_hit)
        )
        score = auth_ratio * 2.0 + kw_ratio * 3.0
        detail = f"kw={matched_kw}/{len(kws)}{p1_detail},auth={matched_auth}/{len(surnames)}"
        return ok, score, detail

    @classmethod
    def verify_bytes(cls, data: bytes, paper: dict[str, Any], min_pages: int = 2) -> tuple[bool, int, str]:
        if not data or len(data) < 15_000:
            return False, 0, f"too_small:{len(data)}"
        if b"%PDF-" not in data[:1024]:
            return False, 0, "not_pdf_magic"
        try:
            npages, p1, low = cls._extract_pages_split(data, max_pages=3)
            if npages < min_pages:
                return False, npages, f"too_few_pages:{npages}"
            if npages <= 2 and any(
                bad in low
                for bad in ("access denied", "not authorized", "purchase pdf", "403 forbidden", "sign in to view")
            ):
                return False, npages, "paywall_stub"
            ok, _, detail = cls.score_text(low, paper, page1_text=p1)
            if not ok and any("\u4e00" <= ch <= "\u9fff" for ch in (paper.get("title") or "")):
                mu = cls._extract_pages_split_pymupdf(data, max_pages=3)
                if mu is not None:
                    npages, p1_mu, low_mu = mu
                    ok2, _, detail2 = cls.score_text(low_mu, paper, page1_text=p1_mu)
                    if ok2:
                        return True, npages, f"ok_pymupdf({detail2})"
                    detail = f"pymupdf:{detail2}"
            return ok, npages, f"{'ok' if ok else 'mismatch'}({detail})"
        except Exception as e:
            mu = cls._extract_pages_split_pymupdf(data, max_pages=3)
            if mu is not None:
                npages, p1_mu, low_mu = mu
                if npages >= min_pages:
                    ok2, _, detail2 = cls.score_text(low_mu, paper, page1_text=p1_mu)
                    return ok2, npages, f"{'ok_pymupdf' if ok2 else 'mismatch_pymupdf'}({detail2})"
            return False, 0, f"pypdf_err:{type(e).__name__}"

    @classmethod
    def match_zip_entry(
        cls,
        pdf_bytes: bytes,
        entry_name: str,
        candidate_indices: list[int],
        papers_by_idx: dict[int, dict[str, Any]],
        idx_by_pii: dict[str, int],
    ) -> tuple[dict[str, Any] | None, int, str]:
        if not pdf_bytes or len(pdf_bytes) < 15_000 or b"%PDF-" not in pdf_bytes[:1024]:
            return None, 0, f"invalid_pdf_bytes:{len(pdf_bytes)}"

        # 1. Exact PII in ZIP entry filename if present
        m = re.search(r"(S[0-9A-Z]{10,})", entry_name.upper())
        if m and m.group(1) in idx_by_pii:
            idx = idx_by_pii[m.group(1)]
            if idx in candidate_indices and idx in papers_by_idx:
                ok, pages, msg = cls.verify_bytes(pdf_bytes, papers_by_idx[idx])
                if ok:
                    return papers_by_idx[idx], pages, f"pii_match:{msg}"
                return None, pages, f"pii_verify_fail(#{idx}):{msg}"

        # 2. Best-score page-1 / first-3-pages content match across candidate_indices
        try:
            npages, p1, low = cls._extract_pages_split(pdf_bytes, max_pages=3)
            if npages < 2:
                return None, npages, f"too_few_pages:{npages}"
        except Exception as e:
            return None, 0, f"pypdf_err:{type(e).__name__}"

        best: tuple[float, dict[str, Any], int, str] | None = None
        ename_words = set(re.findall(r"[a-z0-9]{4,}", fold_ascii(entry_name)))
        for idx in candidate_indices:
            paper = papers_by_idx.get(idx)
            if not paper:
                continue
            ok, score, detail = cls.score_text(low, paper, page1_text=p1)
            if ok:
                t_words = set(re.findall(r"[a-z0-9]{4,}", fold_ascii(paper.get("title") or "")))
                bonus = 0.5 * (len(ename_words & t_words) / max(1, len(ename_words)))
                total = score + bonus
                if best is None or total > best[0]:
                    best = (total, paper, npages, f"content_match:ok({detail})")
        if best:
            return best[1], best[2], best[3]
        return None, npages, f"unmatched_entry:{entry_name}"

    @staticmethod
    def _hungarian_max_weight(weights: list[list[float]]) -> list[tuple[int, int]]:
        """Exact O(N^3) maximum-weight bipartite matching for N<=25 ZIP entries (zero external deps)."""
        m = len(weights)
        n = len(weights[0]) if m else 0
        if m == 0 or n == 0:
            return []
        size = max(m, n)
        max_w = max((weights[i][j] for i in range(m) for j in range(n)), default=0.0)
        if max_w <= 0.0:
            return []
        # Build 1-indexed minimization cost matrix
        cost = [[max_w + 1.0] * (size + 1) for _ in range(size + 1)]
        for i in range(m):
            for j in range(n):
                cost[i + 1][j + 1] = (max_w + 1.0) - max(0.0, weights[i][j])

        u = [0.0] * (size + 1)
        v = [0.0] * (size + 1)
        p = [0] * (size + 1)
        way = [0] * (size + 1)
        for i in range(1, size + 1):
            p[0] = i
            j0 = 0
            minv = [float("inf")] * (size + 1)
            used = [False] * (size + 1)
            while True:
                used[j0] = True
                i0 = p[j0]
                delta = float("inf")
                j1 = 0
                for j in range(1, size + 1):
                    if not used[j]:
                        cur = cost[i0][j] - u[i0] - v[j]
                        if cur < minv[j]:
                            minv[j] = cur
                            way[j] = j0
                        if minv[j] < delta:
                            delta = minv[j]
                            j1 = j
                for j in range(size + 1):
                    if used[j]:
                        u[p[j]] += delta
                        v[j] -= delta
                    else:
                        minv[j] -= delta
                j0 = j1
                if p[j0] == 0:
                    break
            while True:
                j1 = way[j0]
                p[j0] = p[j1]
                j0 = j1
                if j0 == 0:
                    break

        pairs: list[tuple[int, int]] = []
        for j in range(1, size + 1):
            i = p[j]
            if 1 <= i <= m and 1 <= j <= n and weights[i - 1][j - 1] > 0.0:
                pairs.append((i - 1, j - 1))
        return pairs

    @classmethod
    def match_zip_entries_optimal(
        cls,
        entries: list[tuple[str, bytes]],
        candidate_indices: list[int],
        papers_by_idx: dict[int, dict[str, Any]],
        idx_by_pii: dict[str, int],
    ) -> list[tuple[dict[str, Any], bytes, int, str]]:
        """Globally match all PDFs in a multi-article ZIP via maximum-weight bipartite matching (prevents same-author swaps)."""
        cands = [idx for idx in candidate_indices if idx in papers_by_idx]
        if not entries or not cands:
            return []

        parsed: list[tuple[str, bytes, int, str, str, str]] = []
        for ename, pdf_bytes in entries:
            if not pdf_bytes or len(pdf_bytes) < 15_000 or b"%PDF-" not in pdf_bytes[:1024]:
                continue
            try:
                npages, p1, low = cls._extract_pages_split(pdf_bytes, max_pages=3)
            except Exception:
                mu = cls._extract_pages_split_pymupdf(pdf_bytes, max_pages=3)
                if mu is None:
                    continue
                npages, p1, low = mu
            if npages < 2:
                continue
            m_pii = re.search(r"(S[0-9A-Z]{10,})", ename.upper())
            pii_hit = m_pii.group(1) if m_pii else ""
            parsed.append((ename, pdf_bytes, npages, p1, low, pii_hit))

        if not parsed:
            return []

        m, n = len(parsed), len(cands)
        weights = [[0.0] * n for _ in range(m)]
        msgs: dict[tuple[int, int], str] = {}

        for ei, (ename, _, npages, p1, low, pii_hit) in enumerate(parsed):
            ename_words = set(re.findall(r"[a-z0-9]{4,}", fold_ascii(ename)))
            p1_head = re.sub(r"[^a-z0-9]+", " ", fold_ascii(p1[:1500])).strip()
            for cj, idx in enumerate(cands):
                paper = papers_by_idx[idx]
                ok, score, detail = cls.score_text(low, paper, page1_text=p1)
                if not ok:
                    continue
                total = float(score)
                tag = "content_match"
                # 1. Exact PII in ZIP entry filename -> dominant anchor
                if pii_hit and idx_by_pii.get(pii_hit) == idx:
                    total += 100.0
                    tag = "pii_match"
                # 2. Exact DOI printed in pages 1-3 -> decisive disambiguator for same-author pairs
                doi = (paper.get("doi") or "").strip().lower()
                if doi and doi in low:
                    total += 80.0
                    tag = "doi_match" if tag == "content_match" else tag
                # 3. Contiguous Page-1 title similarity (separates title vs Related Work citations)
                t_clean = re.sub(r"[^a-z0-9]+", " ", fold_ascii(paper.get("title") or "")).strip()
                if t_clean and p1_head:
                    lcs = difflib.SequenceMatcher(None, t_clean, p1_head, autojunk=False).find_longest_match(
                        0, len(t_clean), 0, len(p1_head)
                    )
                    total += 4.0 * (lcs.size / max(1, len(t_clean)))
                # 4. Entry filename word overlap
                t_words = set(re.findall(r"[a-z0-9]{4,}", fold_ascii(paper.get("title") or "")))
                total += 0.5 * (len(ename_words & t_words) / max(1, len(ename_words)))

                weights[ei][cj] = total
                msgs[(ei, cj)] = f"{tag}:ok({detail})"

        assignments = cls._hungarian_max_weight(weights)
        matched: list[tuple[dict[str, Any], bytes, int, str]] = []
        for ei, cj in assignments:
            _, pdf_bytes, npages, _, _, _ = parsed[ei]
            paper = papers_by_idx[cands[cj]]
            matched.append((paper, pdf_bytes, npages, msgs[(ei, cj)]))
        return matched


# ---------------------------------------------------------------------------
# Module 4: Localhost-Only (127.0.0.1) Verified PDF/ZIP Receiver Server
# ---------------------------------------------------------------------------

def save_atomic(workspace: Path, paper: dict[str, Any], data: bytes) -> Path:
    dest_dir = workspace / paper["folder"]
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / paper["filename"]
    tmp = dest.with_name(f"{dest.name}.{os.getpid()}.part")
    tmp.write_bytes(data)
    os.replace(tmp, dest)
    return dest


def cmd_serve(args: argparse.Namespace) -> None:
    workspace = Path(args.workspace)
    papers_list = json.loads(Path(args.papers).read_text(encoding="utf-8"))
    papers_by_idx = {int(p["index"]): p for p in papers_list}
    pii_by_idx: dict[int, str] = {}
    idx_by_pii: dict[str, int] = {}
    ieee_by_idx: dict[int, str] = {}

    def load_piis() -> int:
        pii_by_idx.clear()
        idx_by_pii.clear()
        if args.piis and Path(args.piis).exists():
            raw = json.loads(Path(args.piis).read_text(encoding="utf-8"))
            for k, v in raw.items():
                pii_by_idx[int(k)] = str(v).upper()
                idx_by_pii[str(v).upper()] = int(k)
        return len(pii_by_idx)

    def load_ieee() -> int:
        ieee_by_idx.clear()
        if getattr(args, "ieee_map", "") and Path(args.ieee_map).exists():
            raw = json.loads(Path(args.ieee_map).read_text(encoding="utf-8"))
            for k, v in raw.items():
                ieee_by_idx[int(k)] = str(v)
        return len(ieee_by_idx)

    load_piis()
    load_ieee()

    class _CampusThreadingServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    save_lock = threading.Lock()

    class ReceiverHandler(BaseHTTPRequestHandler):
        timeout = 30

        def setup(self) -> None:
            super().setup()
            try:
                self.connection.settimeout(30)
            except OSError:
                pass

        def log_message(self, fmt: str, *a: Any) -> None:
            pass

        def _cors(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Private-Network", "true")

        def _send_json(self, code: int, obj: Any) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self._cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._cors()
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/ping":
                self._send_json(200, {
                    "ok": True,
                    "papers": len(papers_by_idx),
                    "piis": len(pii_by_idx),
                    "ieee_arnumbers": len(ieee_by_idx),
                })
                return
            if parsed.path == "/reload_piis":
                cnt = load_piis()
                ieee_cnt = load_ieee()
                self._send_json(200, {"ok": True, "piis": cnt, "ieee_arnumbers": ieee_cnt})
                return
            if parsed.path == "/shutdown":
                self._send_json(200, {"ok": True, "msg": "shutting_down"})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if parsed.path in ("/queue", "/elsevier_queue"):
                pub_filter = "elsevier" if parsed.path == "/elsevier_queue" else (qs.get("publisher", ["all"])[0]).lower()
                part_filter = qs.get("part", [""])[0].strip()
                queue = []
                for idx in sorted(papers_by_idx):
                    p = papers_by_idx[idx]
                    if part_filter and str(p.get("part", "")) != part_filter:
                        continue
                    pub = publisher_from_doi(p.get("doi", ""))
                    if pub_filter != "all" and pub != pub_filter:
                        continue
                    fp = workspace / p["folder"] / p["filename"]
                    if fp.exists():
                        continue
                    if pub == "elsevier" and idx not in pii_by_idx:
                        continue
                    queue.append({
                        "index": idx,
                        "doi": p.get("doi", ""),
                        "pii": pii_by_idx.get(idx, ""),
                        "arnumber": ieee_by_idx.get(idx, ""),
                        "title": p.get("title", ""),
                        "folder": p["folder"],
                        "publisher": pub,
                    })
                self._send_json(200, queue)
                return
            if parsed.path == "/helper_pii":
                excl = (qs.get("exclude", [""])[0]).upper()
                helper = next((v for v in pii_by_idx.values() if v != excl), "")
                self._send_json(200, {"pii": helper})
                return
            self._send_json(404, {"ok": False, "err": "not_found"})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                length = int(self.headers.get("Content-Length", "0"))
                data = self.rfile.read(length) if length > 0 else b""
            except (TimeoutError, socket.timeout, OSError):
                return

            if parsed.path == "/save_zip":
                cand_indices = [int(x) for x in qs.get("indices", [""])[0].split(",") if x.strip().isdigit()]
                saved, rejected = [], []
                try:
                    if data[:4] == b"%PDF":
                        paper, pages, msg = PDFVerifier.match_zip_entry(
                            data, "single.pdf", cand_indices, papers_by_idx, idx_by_pii
                        )
                        if paper:
                            with save_lock:
                                save_atomic(workspace, paper, data)
                            saved.append({"index": paper["index"], "pages": pages, "size_kb": round(len(data) / 1024, 1), "msg": msg})
                            print(f"[SAVED-1] #{paper['index']:3d} ({pages:2d}p, {len(data)//1024:4d}KB) {msg}", flush=True)
                        else:
                            rejected.append({"entry": "single.pdf", "msg": msg})
                    else:
                        with zipfile.ZipFile(io.BytesIO(data)) as zf:
                            for name in zf.namelist():
                                if not name.lower().endswith(".pdf"):
                                    continue
                                pdf_bytes = zf.read(name)
                                paper, pages, msg = PDFVerifier.match_zip_entry(
                                    pdf_bytes, name, cand_indices, papers_by_idx, idx_by_pii
                                )
                                if paper:
                                    with save_lock:
                                        save_atomic(workspace, paper, pdf_bytes)
                                    saved.append({
                                        "index": paper["index"],
                                        "pages": pages,
                                        "size_kb": round(len(pdf_bytes) / 1024, 1),
                                        "msg": msg,
                                        "entry": name,
                                    })
                                    print(f"[ZIP-SAVED] #{paper['index']:3d} ({pages:2d}p, {len(pdf_bytes)//1024:4d}KB) {msg}", flush=True)
                                else:
                                    rejected.append({"entry": name, "size_kb": round(len(pdf_bytes) / 1024, 1), "msg": msg})
                                    print(f"[ZIP-REJECT] {name} -> {msg}", flush=True)
                    self._send_json(200, {
                        "ok": True,
                        "zip_kb": round(len(data) / 1024, 1),
                        "saved_count": len(saved),
                        "rejected_count": len(rejected),
                        "saved": saved,
                        "rejected": rejected,
                    })
                except Exception as e:
                    err = {"ok": False, "zip_kb": round(len(data) / 1024, 1), "err": f"{type(e).__name__}: {e}"}
                    print(f"[ZIP-ERR] {err}", flush=True)
                    self._send_json(200, err)
                return

            idx = int(qs.get("index", ["0"])[0])
            paper = papers_by_idx.get(idx)
            if not paper:
                self._send_json(200, {"ok": False, "index": idx, "msg": "unknown_index"})
                return
            ok, pages, msg = PDFVerifier.verify_bytes(data, paper)
            if ok:
                with save_lock:
                    save_atomic(workspace, paper, data)
                print(f"[SAVED] #{idx:3d} ({pages:2d}p, {len(data)//1024:4d}KB) {msg}", flush=True)
                self._send_json(200, {"ok": True, "index": idx, "pages": pages, "size_kb": round(len(data) / 1024, 1), "msg": msg})
            else:
                print(f"[REJECT] #{idx:3d} ({len(data)//1024}KB) {msg}", flush=True)
                self._send_json(200, {"ok": False, "index": idx, "pages": pages, "size_kb": round(len(data) / 1024, 1), "msg": msg})

    srv = _CampusThreadingServer((args.host, args.port), ReceiverHandler)
    print(f"Campus PDF+ZIP Receiver listening on http://{args.host}:{args.port} (papers={len(papers_by_idx)}, piis={len(pii_by_idx)})", flush=True)
    srv.serve_forever()


# ---------------------------------------------------------------------------
# Module 5: Full First-3-Pages Audit, Reporting & Non-Destructive DOCX Annotator
# ---------------------------------------------------------------------------

def cmd_audit(args: argparse.Namespace) -> None:
    workspace = Path(args.workspace)
    papers = json.loads(Path(args.papers).read_text(encoding="utf-8"))
    by_key = {(p["folder"], p["filename"]): p for p in papers}
    folders = sorted({p["folder"] for p in papers})

    checked = 0
    flagged: list[dict[str, Any]] = []
    by_folder: dict[str, int] = {}
    hash_groups: dict[str, list[dict[str, Any]]] = {}

    for fdr_name in folders:
        fdr = workspace / fdr_name
        if not fdr.exists():
            by_folder[fdr_name] = 0
            continue
        cnt = 0
        for fp in sorted(fdr.glob("*.pdf")):
            cnt += 1
            checked += 1
            p = by_key.get((fdr_name, fp.name))
            raw_bytes = fp.read_bytes()
            sha = hashlib.sha256(raw_bytes).hexdigest()[:16]
            hash_groups.setdefault(sha, []).append({
                "index": p["index"] if p else None,
                "folder": fdr_name,
                "filename": fp.name,
            })
            if not p:
                flagged.append({"folder": fdr_name, "filename": fp.name, "reason": "unlisted_filename"})
                continue
            ok, pages, msg = PDFVerifier.verify_bytes(raw_bytes, p, min_pages=args.min_pages)
            if not ok or pages > args.max_pages:
                reason = msg if not ok else f"suspect_too_long({pages}p>{args.max_pages}p)"
                flagged.append({
                    "index": p["index"],
                    "folder": fdr_name,
                    "filename": fp.name,
                    "pages": pages,
                    "size_kb": round(fp.stat().st_size / 1024, 1),
                    "sha256_16": sha,
                    "reason": reason,
                })
        by_folder[fdr_name] = cnt

    duplicate_groups = [
        {"sha256_16": sha, "files": files}
        for sha, files in hash_groups.items()
        if len(files) > 1
    ]
    for grp in duplicate_groups:
        peer_names = [f"{x['folder']}/{x['filename']}" for x in grp["files"]]
        for x in grp["files"]:
            flagged.append({
                "index": x["index"],
                "folder": x["folder"],
                "filename": x["filename"],
                "sha256_16": grp["sha256_16"],
                "reason": f"duplicate_content_hash({grp['sha256_16']}; count={len(grp['files'])}; peers={peer_names})",
            })

    qa_passed_indices: set[int] = set()
    state_path = workspace / ".cache" / "run_state.json"
    if state_path.exists():
        try:
            st_data = json.loads(state_path.read_text(encoding="utf-8"))
            for k, v in (st_data.get("papers") or {}).items():
                if str(k).isdigit() and (v or {}).get("qa_status") == "passed":
                    qa_passed_indices.add(int(k))
        except Exception:
            pass

    for item in flagged:
        idx_val = item.get("index")
        is_dup = str(item.get("reason") or "").startswith("duplicate_content_hash")
        item["visually_verified"] = bool(
            (not is_dup) and idx_val is not None and int(idx_val) in qa_passed_indices
        )

    visually_verified_flagged = sum(1 for x in flagged if x.get("visually_verified"))
    unverified_flagged = len(flagged) - visually_verified_flagged

    result = {
        "total_expected": len(papers),
        "total_checked_on_disk": checked,
        "flagged_count": len(flagged),
        "visually_verified_flagged": visually_verified_flagged,
        "unverified_flagged": unverified_flagged,
        "duplicate_hash_groups": len(duplicate_groups),
        "duplicate_groups": duplicate_groups,
        "by_folder": by_folder,
        "flagged": flagged,
    }
    write_json(result, Path(args.output))
    print(
        f"Success! Audit written to {args.output} "
        f"(checked={checked}/{len(papers)}, flagged={len(flagged)} "
        f"[visual_ok={visually_verified_flagged}, unverified={unverified_flagged}], "
        f"dup_hashes={len(duplicate_groups)})"
    )


def cmd_report(args: argparse.Namespace) -> None:
    from pypdf import PdfReader  # type: ignore

    workspace = Path(args.workspace)
    papers = json.loads(Path(args.papers).read_text(encoding="utf-8"))
    report_dir = Path(args.report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    for p in papers:
        fp = workspace / p["folder"] / p["filename"]
        if fp.exists():
            size_kb = round(fp.stat().st_size / 1024, 1)
            try:
                pages = len(PdfReader(str(fp)).pages)
            except Exception:
                pages = 0
            status = "downloaded"
        else:
            size_kb, pages, status = 0.0, 0, "missing"
        rows.append({
            "index": p["index"],
            "folder": p["folder"],
            "publisher": publisher_from_doi(p.get("doi", "")),
            "status": status,
            "pages": pages,
            "size_kb": size_kb,
            "doi": p.get("doi", ""),
            "url": p.get("url", ""),
            "title": p.get("title", ""),
            "authors": p.get("authors", ""),
            "journal_info": p.get("journal_info", ""),
            "filename": p["filename"],
        })

    write_json(rows, report_dir / "summary.json")
    fields = ["index", "folder", "publisher", "status", "pages", "size_kb", "doi", "url", "title", "authors", "journal_info", "filename"]
    with open(report_dir / "summary.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)

    missing_rows = [r for r in rows if r["status"] != "downloaded"]
    with open(report_dir / "remaining.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(missing_rows)

    ok_cnt = len(rows) - len(missing_rows)
    print(f"Success! Reports written to {report_dir} (downloaded={ok_cnt}/{len(rows)}, remaining={len(missing_rows)})")


def cmd_annotate_docx(args: argparse.Namespace) -> None:
    inp = Path(args.input)
    out = Path(args.output)
    if inp.resolve() == out.resolve():
        raise RuntimeError("Refusing to overwrite original .docx! Specify a separate --output path.")
    summary = json.loads(Path(args.summary).read_text(encoding="utf-8"))
    missing_indices = {int(r["index"]) for r in summary if r.get("status") not in ("downloaded", "verified_downloaded")}

    ns_w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    ET.register_namespace("w", ns_w)

    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(inp, "r") as zin:
        xml_bytes = zin.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        body = root.find(f"{{{ns_w}}}body")
        annotated = 0
        if body is not None:
            for p in body.findall(f"{{{ns_w}}}p"):
                txt = "".join(t.text or "" for t in p.findall(f".//{{{ns_w}}}t")).strip()
                m = re.match(r"^(\d+)\.\s+", txt)
                if m and int(m.group(1)) in missing_indices and args.marker not in txt:
                    run = ET.SubElement(p, f"{{{ns_w}}}r")
                    t_el = ET.SubElement(run, f"{{{ns_w}}}t")
                    t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    t_el.text = f" {args.marker}"
                    annotated += 1
        new_xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                if item.filename == "word/document.xml":
                    zout.writestr(item, new_xml)
                else:
                    zout.writestr(item, zin.read(item.filename))

    print(f"Success! Annotated {annotated} undownloaded entries -> {out}")


# ---------------------------------------------------------------------------
# Module 0: Preflight Network & Campus Routing Diagnostics
# ---------------------------------------------------------------------------

def _detect_system_proxy() -> dict[str, Any]:
    env_proxies = {
        k: os.environ.get(k)
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
        if os.environ.get(k)
    }
    win_proxy: dict[str, Any] = {}
    if sys.platform == "win32":
        try:
            import winreg  # type: ignore
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                for name in ("ProxyEnable", "ProxyServer"):
                    try:
                        val, _ = winreg.QueryValueEx(key, name)
                        win_proxy[name] = val
                    except OSError:
                        pass
        except Exception:
            pass
    return {"env": env_proxies, "windows_registry": win_proxy}


def _check_host(host: str, timeout: float = 5.0) -> dict[str, Any]:
    res: dict[str, Any] = {"host": host, "ipv4": [], "ipv6": [], "tcp_443_ok": False, "tcp_ms": None, "error": ""}
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        res["ipv4"] = sorted({i[4][0] for i in infos if i[0] == socket.AF_INET})
        res["ipv6"] = sorted({i[4][0] for i in infos if i[0] == socket.AF_INET6})
    except Exception as e:
        res["error"] = f"dns_error: {e}"
        return res

    target_ip = res["ipv4"][0] if res["ipv4"] else (res["ipv6"][0] if res["ipv6"] else "")
    if not target_ip:
        res["error"] = "no_ip_resolved"
        return res

    t0 = time.monotonic()
    try:
        af = socket.AF_INET6 if ":" in target_ip else socket.AF_INET
        with socket.socket(af, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect((target_ip, 443))
        res["tcp_443_ok"] = True
        res["tcp_ms"] = round((time.monotonic() - t0) * 1000, 1)
    except Exception as e:
        res["error"] = f"tcp_443_error({target_ip}): {e}"
    return res


def _detect_browser_downloads() -> dict[str, str]:
    """Read Chrome/Edge actual download.default_directory from Preferences."""
    found: dict[str, str] = {}
    candidates: list[tuple[str, Path]] = []
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        candidates = [
            ("chrome", local / "Google" / "Chrome" / "User Data" / "Default" / "Preferences"),
            ("edge", local / "Microsoft" / "Edge" / "User Data" / "Default" / "Preferences"),
        ]
    elif sys.platform == "darwin":
        home = Path.home()
        candidates = [
            ("chrome", home / "Library/Application Support/Google/Chrome/Default/Preferences"),
            ("edge", home / "Library/Application Support/Microsoft Edge/Default/Preferences"),
        ]
    else:
        home = Path.home()
        candidates = [
            ("chrome", home / ".config/google-chrome/Default/Preferences"),
            ("chromium", home / ".config/chromium/Default/Preferences"),
        ]
    for name, pref in candidates:
        if pref.exists():
            try:
                data = json.loads(pref.read_text(encoding="utf-8", errors="ignore"))
                dl_dir = (data.get("download") or {}).get("default_directory")
                if dl_dir:
                    found[name] = str(dl_dir)
            except Exception:
                pass
    return found


def cmd_diagnose(args: argparse.Namespace) -> None:
    report: dict[str, Any] = {
        "proxy": _detect_system_proxy(),
        "browser_downloads": _detect_browser_downloads(),
        "public_ip": {},
        "hosts": [],
        "recommendations": [],
    }
    try:
        req = urllib.request.Request(
            "http://ip-api.com/json/?fields=status,country,countryCode,regionName,city,isp,org,as,query",
            headers={"User-Agent": "CampusPaperDownloader/1.1"},
        )
        with urllib.request.urlopen(req, timeout=8) as r:
            report["public_ip"] = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        report["public_ip"] = {"status": "error", "error": str(e)}

    for h in (
        "www.sciencedirect.com",
        "www.tandfonline.com",
        "pubsonline.informs.org",
        "research.ebsco.com",
        "www.proquest.com",
        "epubs.siam.org",
        "dl.acm.org",
        "api.crossref.org",
    ):
        report["hosts"].append(_check_host(h))

    recs: list[str] = []
    ip_info = report["public_ip"]
    cc = (ip_info.get("countryCode") or "").upper()
    isp_str = f"{ip_info.get('isp', '')} {ip_info.get('org', '')} {ip_info.get('as', '')}"
    sd = next((x for x in report["hosts"] if x["host"] == "www.sciencedirect.com"), {})
    sd_fast_direct = bool(sd.get("tcp_443_ok")) and float(sd.get("tcp_ms") or 9999) < 80.0
    if cc and cc != "CN":
        if sd_fast_direct:
            recs.append(
                f"Default public-IP probe ({ip_info.get('query')}, {cc} / {isp_str.strip()}) goes through proxy, "
                f"but www.sciencedirect.com TCP 443 is fast ({sd.get('tcp_ms')} ms). "
                "If publisher domains are already routed DIRECT in v2rayN/Clash and show your university banner, you can proceed directly."
            )
        else:
            recs.append(
                f"Outbound IP ({ip_info.get('query')}, {cc} / {isp_str.strip()}) looks like an overseas proxy/VPN. "
                "Add publisher domains (sciencedirect.com, elsevier.com, els-cdn.com, sciencedirectassets.com, "
                "tandfonline.com, taylorfrancis.com, informs.org, ebsco.com, ebscohost.com, ebsco.zone, epnet.com, ebsco.net, "
                "siam.org, acm.org, proquest.com, proquest.umi.com, doi.org) "
                "to DIRECT rules in v2rayN/Clash without turning off your whole proxy."
            )
    elif ip_info.get("status") != "success":
        recs.append("Could not query public IP; verify campus network portal login or local proxy health.")

    if not sd.get("ipv4") or not sd.get("tcp_443_ok"):
        recs.append(
            "www.sciencedirect.com DNS/TCP443 check failed! On bare campus network: "
            "(1) Set IPv4 DNS to 119.29.29.29 (backup 223.5.5.5); "
            "(2) Disable Chrome QUIC at chrome://flags/#enable-quic -> Disabled; "
            "(3) Temporarily disable IPv6 on your network adapter if campus IPv6 hangs."
        )
    elif sd.get("ipv6"):
        recs.append(
            "www.sciencedirect.com resolved both IPv4 and IPv6. If Chrome hangs on bare campus network, "
            "set IPv4 DNS to 119.29.29.29, disable chrome://flags/#enable-quic, and try disabling IPv6."
        )

    if not recs:
        recs.append("Network looks healthy for campus downloads! If Chrome still hangs on ScienceDirect, disable chrome://flags/#enable-quic.")

    report["recommendations"] = recs
    if args.output:
        write_json(report, Path(args.output))

    print("=== Campus Paper Downloader Network Diagnostics ===")
    print(f"Public IP: {ip_info.get('query', '?')} | {ip_info.get('country', '?')} | ISP/Org: {isp_str.strip() or '?'}")
    print(f"Proxy detected: win_enabled={report['proxy']['windows_registry'].get('ProxyEnable', 0)} env={list(report['proxy']['env'].keys())}")
    if report["browser_downloads"]:
        print(f"Browser download dirs: {report['browser_downloads']}")
    for h in report["hosts"]:
        st = f"OK ({h['tcp_ms']}ms)" if h["tcp_443_ok"] else f"FAIL ({h['error']})"
        print(f"  {h['host']:26s} | IPv4={h['ipv4'][:2]} | IPv6_cnt={len(h['ipv6'])} | TCP443={st}")
    print("Recommendations:")
    for r in recs:
        print(f"  - {r}")
    if args.output:
        print(f"Success! Diagnostic report written to: {args.output}")


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def build_parser() -> tuple[argparse.ArgumentParser, dict[str, Any]]:
    parser = argparse.ArgumentParser(description="Campus Paper Downloader CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_diag = sub.add_parser("diagnose", help="Check campus IP, proxy, DNS, IPv6, and publisher TCP 443 health")
    p_diag.add_argument("--output", default="", help="Optional output JSON report path")

    p_parse = sub.add_parser("parse", help="Parse .docx/.csv/.xlsx/.txt task list into papers.json")
    p_parse.add_argument("--input", required=True, help="Path to input task list")
    p_parse.add_argument("--workspace", required=True, help="Target download root directory")
    p_parse.add_argument("--output", required=True, help="Output papers.json path")

    p_pii = sub.add_parser("resolve-pii", help="Resolve Elsevier DOIs to PIIs via Crossref batch polite API")
    p_pii.add_argument("--papers", required=True, help="Path to papers.json")
    p_pii.add_argument("--output", required=True, help="Output elsevier_piis.json path")
    p_pii.add_argument("--limit", type=int, required=True, help="Max DOIs to resolve (0 = all remaining)")
    p_pii.add_argument("--batch-size", type=int, default=40, help="DOIs per Crossref batch filter call (default: 40)")
    p_pii.add_argument("--mailto", default="campus-paper-downloader@example.org", help="Polite pool contact email")

    p_ieee = sub.add_parser("resolve-ieee", help="Resolve IEEE DOIs (10.1109/*) to IEEE Xplore arnumbers")
    p_ieee.add_argument("--papers", required=True, help="Path to papers.json")
    p_ieee.add_argument("--output", required=True, help="Output ieee_arnumbers.json path")
    p_ieee.add_argument("--limit", type=int, required=True, help="Max DOIs to resolve (0 = all remaining)")

    p_srv = sub.add_parser("serve", help="Start localhost-only strict PDF/ZIP verification receiver")
    p_srv.add_argument("--papers", required=True, help="Path to papers.json")
    p_srv.add_argument("--piis", default="", help="Optional path to elsevier_piis.json")
    p_srv.add_argument("--ieee-map", default="", help="Optional path to ieee_arnumbers.json")
    p_srv.add_argument("--workspace", required=True, help="Target download root directory")
    p_srv.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_srv.add_argument("--port", type=int, default=18999, help="Listen port (default: 18999)")

    p_aud = sub.add_parser("audit", help="Audit all downloaded PDFs across first 3 pages")
    p_aud.add_argument("--papers", required=True, help="Path to papers.json")
    p_aud.add_argument("--workspace", required=True, help="Target download root directory")
    p_aud.add_argument("--output", required=True, help="Output audit_report.json path")
    p_aud.add_argument("--min-pages", type=int, default=4, help="Minimum expected pages (default: 4)")
    p_aud.add_argument("--max-pages", type=int, default=65, help="Maximum expected pages before flagging (default: 65)")

    p_rep = sub.add_parser("report", help="Reconcile disk state and write CSV/JSON reports")
    p_rep.add_argument("--papers", required=True, help="Path to papers.json")
    p_rep.add_argument("--workspace", required=True, help="Target download root directory")
    p_rep.add_argument("--report-dir", required=True, help="Output directory for summary.csv/remaining.csv/summary.json")

    p_ann = sub.add_parser("annotate-docx", help="Create a non-destructive .docx copy annotating undownloaded entries")
    p_ann.add_argument("--input", required=True, help="Original .docx path (read-only)")
    p_ann.add_argument("--summary", required=True, help="Path to summary.json")
    p_ann.add_argument("--output", required=True, help="Output annotated .docx path")
    p_ann.add_argument("--marker", default="（无法下载）", help="Marker appended to undownloaded entries")

    extra_dispatch: dict[str, Any] = {}
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    sys.modules.setdefault("campus_dl", sys.modules[__name__])
    try:
        from runner.pipeline import register_v2_subcommands

        extra_dispatch = register_v2_subcommands(sub)
    except ImportError:
        pass

    return parser, extra_dispatch


def main() -> None:
    parser, extra_dispatch = build_parser()
    args = parser.parse_args()
    dispatch: dict[str, Any] = {
        "diagnose": cmd_diagnose,
        "parse": cmd_parse,
        "resolve-pii": cmd_resolve_pii,
        "resolve-ieee": cmd_resolve_ieee,
        "serve": cmd_serve,
        "audit": cmd_audit,
        "report": cmd_report,
        "annotate-docx": cmd_annotate_docx,
    }
    dispatch.update(extra_dispatch)
    try:
        dispatch[args.command](args)
    except SystemExit:
        raise
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
