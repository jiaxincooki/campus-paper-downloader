"""Canonical manifest.json normalization, publisher routing, and local library reuse."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

import campus_dl
from .config import CHINESE_OA_PORTALS, ChinesePortalSpec

PUA_RE = re.compile(r"[\ue000-\uf8ff]+")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def strip_pua(text: str | None) -> str:
    """Remove Founder/private-use-area glyphs (U+E000..U+F8FF) cleanly."""
    if not text:
        return ""
    return PUA_RE.sub("", str(text)).strip()


def _has_cjk(text: str, min_chars: int = 3) -> bool:
    return len(CJK_RE.findall(text or "")) >= min_chars


def find_chinese_portal(
    url: str = "",
    journal_info: str = "",
    pdf_url: str = "",
) -> ChinesePortalSpec | None:
    """Match a paper against known Chinese official journal OA portals."""
    for candidate_url in (pdf_url, url):
        if candidate_url:
            host = (urlparse(candidate_url).hostname or "").lower()
            for spec in CHINESE_OA_PORTALS:
                if host == spec.domain or host.endswith("." + spec.domain):
                    return spec

    j_low = (journal_info or "").lower()
    if j_low:
        for spec in CHINESE_OA_PORTALS:
            if spec.exclude_keywords and any(ex.lower() in j_low for ex in spec.exclude_keywords):
                continue
            if any(kw.lower() in j_low for kw in spec.journal_keywords):
                return spec
    return None


def classify_publisher(
    doi: str = "",
    url: str = "",
    title: str = "",
    journal_info: str = "",
    pdf_url: str = "",
    cnki_url: str = "",
) -> str:
    """Route a paper entry to its primary download channel."""
    d = (doi or "").strip().lower()
    u = (url or "").strip().lower()
    p_url = (pdf_url or "").strip().lower()
    j = (journal_info or "").strip().lower()

    # Explicit CNKI URL takes priority over journal-name OA portal matching (prevents misrouting kns.cnki.net links)
    if ("cnki.net" in u or "cnki" in d or cnki_url) and not (p_url and "cnki.net" not in p_url):
        return "cnki"

    # Check Chinese OA portals before generic DOI fallback (handles Chinese DOIs & iJournals slider guard)
    portal = find_chinese_portal(url=u, journal_info=journal_info, pdf_url=p_url)
    if portal is not None:
        return "cnki" if portal.slider_guarded else "cn_oa"

    if d.startswith("10.1016/") or "sciencedirect.com" in u:
        return "elsevier"
    if (
        d.startswith("10.1080/")
        or d.startswith("10.1057/s41274")
        or d.startswith("10.1057/jors")
        or "tandfonline.com" in u
    ):
        return "tf"
    if d.startswith("10.1007/") or "link.springer.com" in u:
        return "springer"
    if (
        d.startswith("10.1111/j.1937-5956")
        or ("pom" in j and d.startswith("10.1111/"))
        or d.startswith("10.1177/")
        or "cnpereading.com" in u
        or "sagepub.com" in u
    ):
        return "sage"
    if d.startswith("10.1002/") or d.startswith("10.1111/") or "onlinelibrary.wiley.com" in u:
        return "wiley"
    if d.startswith("10.1109/") or "ieeexplore.ieee.org" in u:
        return "ieee"
    if d.startswith("10.1137/") or "epubs.siam.org" in u:
        return "siam"
    if d.startswith("10.1145/") or "dl.acm.org" in u:
        return "acm"
    if d.startswith("10.1287/") or "pubsonline.informs.org" in u:
        return "informs"
    if "research.ebsco.com" in u or "ebscohost.com" in u:
        return "ebsco"
    if "proquest.com" in u:
        return "proquest"

    if _has_cjk(title) or _has_cjk(journal_info, min_chars=2):
        return "cnki"

    # Non-standard OA publishers (JMLR, NeurIPS, ICML, AAAI, arXiv, HAL, etc.) with a direct PDF URL
    if p_url.startswith(("http://", "https://")):
        return "direct_oa"

    return "other"


def _dedupe_filename(folder: str, filename: str, index: int, seen: set[tuple[str, str]]) -> str:
    key = (folder.lower(), filename.lower())
    if key not in seen:
        seen.add(key)
        return filename
    stem = filename[:-4] if filename.lower().endswith(".pdf") else filename
    candidate = campus_dl.sanitize_filename(f"{stem}_{index}.pdf", f"paper_{index}")
    n = 2
    while (folder.lower(), candidate.lower()) in seen:
        candidate = campus_dl.sanitize_filename(f"{stem}_{index}_{n}.pdf", f"paper_{index}_{n}")
        n += 1
    seen.add((folder.lower(), candidate.lower()))
    return candidate


def normalize_manifest(
    raw_items: Iterable[dict[str, Any]],
    workspace: Path,
    create_dirs: bool = True,
) -> list[dict[str, Any]]:
    """Normalize arbitrary AI-exported or parsed paper dicts into canonical manifest entries."""
    papers: list[dict[str, Any]] = []
    seen_names: set[tuple[str, str]] = set()
    used_indices: set[int] = set()
    next_auto_idx = 1

    for item in raw_items:
        raw_idx = item.get("index")
        if isinstance(raw_idx, int) and raw_idx > 0 and raw_idx not in used_indices:
            idx = raw_idx
        elif isinstance(raw_idx, str) and raw_idx.strip().isdigit() and int(raw_idx.strip()) not in used_indices:
            idx = int(raw_idx.strip())
        else:
            while next_auto_idx in used_indices:
                next_auto_idx += 1
            idx = next_auto_idx
        used_indices.add(idx)

        title = strip_pua(item.get("title") or item.get("标题") or item.get("篇名") or item.get("题名") or "")
        authors = strip_pua(item.get("authors") or item.get("author") or item.get("作者") or "")
        year = strip_pua(str(item.get("year") or item.get("年份") or item.get("出版年") or ""))
        journal_info = strip_pua(item.get("journal_info") or item.get("journal") or item.get("期刊") or item.get("来源") or "")
        raw_url = strip_pua(item.get("url") or item.get("link") or item.get("DOI或链接") or "")
        pdf_url = strip_pua(item.get("pdf_url") or "")
        oa_pdf_url = strip_pua(item.get("oa_pdf_url") or "")
        cnki_url = strip_pua(item.get("cnki_url") or "")
        doi = campus_dl.extract_doi(strip_pua(item.get("doi") or "") or raw_url or pdf_url or journal_info)
        url = raw_url or (f"https://doi.org/{doi}" if doi else "")

        raw_folder = strip_pua(item.get("folder") or item.get("保存到文件夹") or item.get("journal") or "downloaded_papers")
        folder = re.sub(r'[<>:"|?*\x00-\x1f]', "_", raw_folder).strip(" .\\/") or "downloaded_papers"

        raw_fname = strip_pua(item.get("filename") or item.get("保存文件名") or "")
        if not raw_fname:
            base = title or (doi.replace("/", "_") if doi else f"paper_{idx}")
            raw_fname = f"{year}_{base}" if year and year not in base else base
        filename = _dedupe_filename(folder, campus_dl.sanitize_filename(raw_fname, f"paper_{idx}"), idx, seen_names)

        explicit_pub = strip_pua(item.get("publisher") or "").lower()
        computed_pub = classify_publisher(
            doi=doi,
            url=url,
            title=title,
            journal_info=journal_info,
            pdf_url=pdf_url or oa_pdf_url,
            cnki_url=cnki_url,
        )
        # Prefer explicit known publisher unless it's empty/unknown/other
        if explicit_pub in {"elsevier", "tf", "springer", "wiley", "ieee", "siam", "acm", "sage", "informs", "ebsco", "proquest", "cn_oa", "direct_oa", "cnki"}:
            # Still enforce slider_guarded override to cnki
            if explicit_pub == "cn_oa" and computed_pub == "cnki":
                publisher = "cnki"
            else:
                publisher = explicit_pub
        else:
            publisher = computed_pub

        explicit_lang = strip_pua(item.get("lang") or "").lower()
        if explicit_lang in {"zh", "en"}:
            lang = explicit_lang
        else:
            lang = "zh" if (_has_cjk(title) or publisher in {"cn_oa", "cnki"}) else "en"

        ebsco_record_id = strip_pua(item.get("ebsco_record_id") or "")
        proquest_doc_id = strip_pua(item.get("proquest_doc_id") or "")
        entry = {
            "index": idx,
            "title": title,
            "authors": authors,
            "year": year,
            "journal_info": journal_info,
            "doi": doi,
            "url": url,
            "pdf_url": pdf_url,
            "oa_pdf_url": oa_pdf_url,
            "cnki_url": cnki_url,
            "folder": folder,
            "filename": filename,
            "lang": lang,
            "publisher": publisher,
        }
        if ebsco_record_id:
            entry["ebsco_record_id"] = ebsco_record_id
        if proquest_doc_id:
            entry["proquest_doc_id"] = proquest_doc_id
        papers.append(entry)

    if create_dirs:
        for folder in sorted({p["folder"] for p in papers}):
            (workspace / folder).mkdir(parents=True, exist_ok=True)
        (workspace / "download_reports").mkdir(parents=True, exist_ok=True)
        (workspace / ".cache").mkdir(parents=True, exist_ok=True)

    return papers


def _tokens_en(text: str) -> set[str]:
    return {
        w
        for w in re.findall(r"[a-z0-9]{3,}", campus_dl.fold_ascii(text or ""))
        if w not in campus_dl.STOPWORDS
    }


def _bigrams_zh(text: str) -> set[str]:
    cjk = "".join(CJK_RE.findall(text or ""))
    if len(cjk) < 2:
        return set(cjk)
    return {cjk[i : i + 2] for i in range(len(cjk) - 1)}


def _candidate_score(paper: dict[str, Any], pdf_path: Path) -> float:
    stem = pdf_path.stem
    doi = (paper.get("doi") or "").lower()
    if doi:
        doi_tail = doi.split("/", 1)[-1]
        if len(doi_tail) >= 6 and doi_tail in stem.lower().replace("_", "."):
            return 1.0

    title = paper.get("title") or ""
    if not title:
        return 0.0

    if _has_cjk(title):
        t_bg = _bigrams_zh(title)
        f_bg = _bigrams_zh(stem)
        if not t_bg or not f_bg:
            return 0.0
        return len(t_bg & f_bg) / len(t_bg)

    t_tok = _tokens_en(title)
    f_tok = _tokens_en(stem)
    if not t_tok or not f_tok:
        return 0.0
    return len(t_tok & f_tok) / len(t_tok)


def reuse_from_local_libraries(
    papers: list[dict[str, Any]],
    workspace: Path,
    library_dirs: Iterable[Path],
    min_filename_score: float = 0.45,
) -> dict[int, dict[str, Any]]:
    """Copy verified matching PDFs from existing local libraries before hitting the network."""
    pdf_pool: list[Path] = []
    ws_resolved = workspace.resolve()
    for lib in library_dirs:
        p = Path(lib)
        if not p.exists():
            continue
        for cand in p.rglob("*.pdf"):
            try:
                if cand.resolve().is_relative_to(ws_resolved):
                    continue
            except ValueError:
                pass
            if cand.is_file() and cand.stat().st_size >= 15_000:
                pdf_pool.append(cand)

    if not pdf_pool:
        return {}

    reused: dict[int, dict[str, Any]] = {}
    for paper in papers:
        dest = workspace / paper["folder"] / paper["filename"]
        if dest.exists() and dest.stat().st_size >= 15_000:
            continue

        scored: list[tuple[float, Path]] = []
        for cand in pdf_pool:
            sc = _candidate_score(paper, cand)
            if sc >= min_filename_score:
                scored.append((sc, cand))
        if not scored:
            continue

        scored.sort(key=lambda x: x[0], reverse=True)
        for _, cand in scored[:5]:
            data = cand.read_bytes()
            ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(data, paper)
            if ok:
                saved_path = campus_dl.save_atomic(workspace, paper, data)
                reused[paper["index"]] = {
                    "path": saved_path,
                    "rel_path": f"{paper['folder']}/{paper['filename']}",
                    "pages": pages,
                    "verify_msg": f"local_reuse:{msg}",
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "source": str(cand),
                    "bytes": data,
                }
                break
    return reused
