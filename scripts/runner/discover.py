"""Generic multi-source top-journal paper discovery (Crossref ISSN scan + citation snowballing + bib dedup)."""

from __future__ import annotations

import csv
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Iterable

import campus_dl
from .manifest import classify_publisher

JATS_TAG_RE = re.compile(r"<[^>]+>")
DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"'<>}{,]+", re.IGNORECASE)

JOURNAL_PRESETS: dict[str, dict[str, str]] = {
    "or-ie": {
        "0377-2217": "EJOR",
        "0030-364X": "OR",
        "0025-1909": "MS",
        "1091-9856": "IJOC",
        "0025-5610": "MP",
        "1867-2949": "MPC",
        "0305-0548": "COR",
        "0305-0483": "Omega",
        "1572-5286": "DiscOpt",
        "0166-218X": "DAM",
        "0028-3045": "Networks",
        "0894-069X": "NRL",
        "0020-7543": "IJPR",
        "0925-5273": "IJPE",
        "0360-8352": "CAIE",
        "0254-5330": "ANOR",
        "2472-5854": "IISE",
        "0740-817X": "IISE",
        "0925-5001": "JGO",
        "0167-6377": "ORL",
        "0969-6016": "ITOR",
        "0160-5682": "JORS",
        "1134-5764": "TOP",
        "0926-6003": "COAP",
        "2192-4406": "EJCO",
        "0171-6468": "ORSpec",
        "0307-904X": "APM",
        "1381-1231": "JOH",
        "1619-4500": "4OR",
        "1545-5955": "TASE",
    },
    "scheduling": {
        "0377-2217": "EJOR",
        "0305-0548": "COR",
        "0360-8352": "CAIE",
        "0925-5273": "IJPE",
        "0305-0483": "Omega",
        "0020-7543": "IJPR",
        "2472-5854": "IISE",
        "0740-817X": "IISE",
        "0254-5330": "ANOR",
        "1094-6136": "JOS",
        "0894-069X": "NRL",
        "1545-5955": "TASE",
        "1059-1478": "POM",
        "0030-364X": "OR",
        "1091-9856": "IJOC",
        "1523-4614": "MSOM",
    },
}


def clean_jats_abstract(raw: str | None) -> str:
    """Strip JATS/XML tags and unescape HTML entities from Crossref abstracts."""
    if not raw:
        return ""
    text = JATS_TAG_RE.sub(" ", str(raw))
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def extract_dois_from_bib(bib_path: Path) -> set[str]:
    """Extract lowercase normalized DOIs from an existing BibTeX file."""
    if not bib_path or not bib_path.exists():
        return set()
    content = bib_path.read_text(encoding="utf-8-sig", errors="ignore")
    dois: set[str] = set()
    for m in DOI_RE.finditer(content):
        d = m.group(0).rstrip(".,;)}").lower()
        if d:
            dois.add(d)
    return dois


def _make_direct_opener(bypass_proxy: bool = True) -> urllib.request.OpenerDirector:
    ctx = campus_dl.build_ssl_context()
    handlers: list[Any] = [urllib.request.HTTPSHandler(context=ctx)]
    if bypass_proxy:
        handlers.insert(0, urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _get_json(opener: urllib.request.OpenerDirector, url: str, headers: dict[str, str], timeout: float = 20.0) -> Any:
    req = urllib.request.Request(url, headers=headers)
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def _crossref_item_to_record(
    item: dict[str, Any],
    issn_map: dict[str, str],
    fallback_journal: str = "",
    source_tag: str = "crossref",
) -> dict[str, Any] | None:
    doi = (item.get("DOI") or "").strip().lower()
    title = " ".join(item.get("title") or []).strip()
    if not doi or not title:
        return None
    issns = [str(x).strip().upper() for x in (item.get("ISSN") or [])]
    norm_map = {k.upper(): v for k, v in issn_map.items()}
    matched_abbr = next((norm_map[x] for x in issns if x in norm_map), "")
    if not matched_abbr:
        if fallback_journal:
            matched_abbr = fallback_journal
        else:
            return None

    year = 0
    for field in ("published-print", "published-online", "published", "issued", "created"):
        parts = ((item.get(field) or {}).get("date-parts") or [[0]])[0]
        if parts and parts[0]:
            year = int(parts[0])
            break

    authors = "; ".join(
        f"{a.get('given', '')} {a.get('family', '')}".strip()
        for a in (item.get("author") or [])[:10]
        if a.get("family") or a.get("given")
    )
    container = " ".join(item.get("container-title") or []).strip()
    vol = str(item.get("volume") or "").strip()
    issue = str(item.get("issue") or "").strip()
    page = str(item.get("page") or "").strip()
    j_parts = [container or matched_abbr]
    if year:
        j_parts.append(str(year))
    if vol:
        j_parts.append(f"Vol. {vol}" + (f"({issue})" if issue else ""))
    if page:
        j_parts.append(f"pp. {page}")

    url = f"https://doi.org/{doi}"
    clean_title = clean_jats_abstract(title)
    return {
        "doi": doi,
        "title": clean_title,
        "authors": authors,
        "year": year,
        "journal": matched_abbr,
        "journal_full": container or matched_abbr,
        "journal_info": ", ".join(j_parts),
        "url": url,
        "cited_by_count": int(item.get("is-referenced-by-count") or 0),
        "abstract": clean_jats_abstract(item.get("abstract")),
        "publisher": classify_publisher(doi=doi, url=url, title=clean_title, journal_info=matched_abbr),
        "discovery_sources": [source_tag],
    }


def _reconstruct_openalex_abstract(inv: dict[str, list[int]] | None) -> str:
    if not inv:
        return ""
    pos_words = [(p, w) for w, positions in inv.items() for p in positions]
    pos_words.sort()
    return " ".join(w for _, w in pos_words)


def _fetch_openalex_candidates(
    opener: urllib.request.OpenerDirector,
    queries: list[str],
    issn_map: dict[str, str],
    year_from: int,
    year_to: int,
    mailto: str,
    api_key: str = "",
    pause_seconds: float = 0.2,
) -> list[dict[str, Any]]:
    norm_map = {k.upper(): v for k, v in issn_map.items()}
    issn_filter = "|".join(norm_map.keys())
    found: dict[str, dict[str, Any]] = {}
    hdrs = {"User-Agent": f"campus-paper-downloader/2.3 (mailto:{mailto})"}

    for q in queries:
        cursor = "*"
        for _ in range(5):
            q_params: dict[str, str] = {
                "filter": f"primary_location.source.issn:{issn_filter},publication_year:{year_from}-{year_to},title_and_abstract.search:{q}",
                "per-page": "200",
                "cursor": cursor,
                "mailto": mailto,
                "select": "id,doi,title,publication_year,cited_by_count,primary_location,authorships,abstract_inverted_index",
            }
            if api_key:
                q_params["api_key"] = api_key
            url = f"https://api.openalex.org/works?{urllib.parse.urlencode(q_params)}"
            try:
                data = _get_json(opener, url, hdrs, timeout=20.0)
            except urllib.error.HTTPError as e:
                if e.code in (403, 429):
                    print(f"  [discover] OpenAlex returned HTTP {e.code}; relying on Crossref + snowball.", flush=True)
                    return list(found.values())
                break
            except Exception:
                return list(found.values())
            results = data.get("results") or []
            for w in results:
                doi = (w.get("doi") or "").replace("https://doi.org/", "").strip().lower()
                title = (w.get("title") or "").strip()
                if not doi or not title or doi in found:
                    continue
                src = (w.get("primary_location") or {}).get("source") or {}
                issns = [str(x).upper() for x in (src.get("issn") or [])]
                abbr = next((norm_map[x] for x in issns if x in norm_map), "")
                if not abbr:
                    continue
                yr = int(w.get("publication_year") or 0)
                if yr < year_from or yr > year_to:
                    continue
                authors = "; ".join(
                    (a.get("author") or {}).get("display_name", "")
                    for a in (w.get("authorships") or [])[:10]
                )
                found[doi] = {
                    "doi": doi,
                    "title": title,
                    "authors": authors,
                    "year": yr,
                    "journal": abbr,
                    "journal_full": src.get("display_name") or abbr,
                    "journal_info": f"{src.get('display_name') or abbr}, {yr}",
                    "url": f"https://doi.org/{doi}",
                    "cited_by_count": int(w.get("cited_by_count") or 0),
                    "abstract": _reconstruct_openalex_abstract(w.get("abstract_inverted_index")),
                    "publisher": classify_publisher(doi=doi, url=f"https://doi.org/{doi}", title=title, journal_info=abbr),
                    "discovery_sources": ["openalex"],
                }
            cursor = (data.get("meta") or {}).get("next_cursor")
            if not cursor or len(results) < 200:
                break
            if pause_seconds > 0:
                time.sleep(pause_seconds)
    return list(found.values())


def _fetch_crossref_for_issn(
    opener: urllib.request.OpenerDirector,
    crossref_base: str,
    issn: str,
    abbr: str,
    queries: list[str],
    year_from: int,
    year_to: int,
    mailto: str,
    broad_query: bool,
    rows_per_query: int,
    pause_seconds: float,
) -> list[dict[str, Any]]:
    hdrs = {"User-Agent": f"campus-paper-downloader/2.3 (mailto:{mailto})"}
    out: dict[str, dict[str, Any]] = {}
    q_field = "query.bibliographic" if broad_query else "query.title"
    issn_map = {issn: abbr}

    for q in queries:
        clean_q = q.strip().strip('"')
        if not clean_q:
            continue
        params = urllib.parse.urlencode(
            {
                q_field: clean_q,
                "filter": f"from-pub-date:{year_from}-01-01,until-pub-date:{year_to}-12-31,type:journal-article",
                "rows": str(rows_per_query),
                "mailto": mailto,
                "select": "DOI,title,author,published,published-print,published-online,issued,ISSN,container-title,volume,issue,page,is-referenced-by-count,abstract",
            }
        )
        url = f"{crossref_base.rstrip('/')}/journals/{issn}/works?{params}"
        try:
            data = _get_json(opener, url, hdrs, timeout=25.0)
        except Exception:
            continue
        for item in (data.get("message") or {}).get("items") or []:
            rec = _crossref_item_to_record(item, issn_map, fallback_journal=abbr, source_tag="crossref")
            if rec is None:
                continue
            if rec["year"] < year_from or rec["year"] > year_to:
                continue
            # Ensure Crossref relevance: at least one multi-word phrase or >=2 query tokens appear in title/abstract
            hay = (rec["title"] + " " + rec["abstract"]).lower()
            tokens = [t for t in re.findall(r"[a-z0-9-]+", clean_q.lower()) if len(t) >= 2]
            if clean_q.lower() not in hay and sum(1 for t in tokens if t in hay) < min(2, len(tokens)):
                continue
            out.setdefault(rec["doi"], rec)
        if pause_seconds > 0:
            time.sleep(pause_seconds)
    return list(out.values())


def _fetch_snowball_candidates(
    opener: urllib.request.OpenerDirector,
    seed_dois: Iterable[str],
    issn_map: dict[str, str],
    year_from: int,
    year_to: int,
    mailto: str,
    crossref_base: str,
    opencitations_base: str,
    existing_dois: set[str],
    pause_seconds: float,
) -> list[dict[str, Any]]:
    hdrs = {"User-Agent": f"campus-paper-downloader/2.3 (mailto:{mailto})"}
    citing_dois: list[str] = []
    seen_citing: set[str] = set()

    for raw_seed in seed_dois:
        seed = raw_seed.replace("https://doi.org/", "").strip().lower()
        if not seed:
            continue
        got_for_seed = 0
        # 1. OpenCitations COCI (free, no key)
        coci_url = f"{opencitations_base.rstrip('/')}/index/coci/api/v1/citations/{urllib.parse.quote(seed, safe='/')}"
        try:
            rows = _get_json(opener, coci_url, hdrs, timeout=25.0)
            if isinstance(rows, list):
                for r in rows:
                    c_doi = str(r.get("citing") or "").strip().lower()
                    if c_doi and c_doi not in seen_citing:
                        seen_citing.add(c_doi)
                        citing_dois.append(c_doi)
                        got_for_seed += 1
        except Exception:
            pass

        # 2. Fallback to Semantic Scholar citations API if OpenCitations returned 0
        if got_for_seed == 0 and opencitations_base.startswith("https://opencitations.net"):
            s2_url = (
                f"https://api.semanticscholar.org/graph/v1/paper/DOI:{urllib.parse.quote(seed, safe='/')}"
                "/citations?fields=externalIds,year&limit=500"
            )
            try:
                s2 = _get_json(_make_direct_opener(bypass_proxy=False), s2_url, hdrs, timeout=20.0)
                for row in s2.get("data") or []:
                    cp = row.get("citingPaper") or {}
                    yr = cp.get("year") or 0
                    if yr and (yr < year_from or yr > year_to):
                        continue
                    c_doi = str((cp.get("externalIds") or {}).get("DOI") or "").strip().lower()
                    if c_doi and c_doi not in seen_citing:
                        seen_citing.add(c_doi)
                        citing_dois.append(c_doi)
            except Exception:
                pass
        if pause_seconds > 0:
            time.sleep(pause_seconds)

    to_resolve = [d for d in citing_dois if d not in existing_dois]
    if not to_resolve:
        return []

    # Batch-resolve via Crossref 40 DOIs/call and filter strictly to ISSN whitelist + year range
    matched: list[dict[str, Any]] = []
    batch_size = 40
    for i in range(0, len(to_resolve), batch_size):
        chunk = to_resolve[i : i + batch_size]
        filt = ",".join(f"doi:{d}" for d in chunk)
        params = urllib.parse.urlencode(
            {
                "filter": filt,
                "rows": str(len(chunk)),
                "mailto": mailto,
                "select": "DOI,title,author,published,published-print,published-online,issued,ISSN,container-title,volume,issue,page,is-referenced-by-count,abstract",
            }
        )
        url = f"{crossref_base.rstrip('/')}/works?{params}"
        try:
            data = _get_json(opener, url, hdrs, timeout=30.0)
        except Exception:
            continue
        for item in (data.get("message") or {}).get("items") or []:
            rec = _crossref_item_to_record(item, issn_map, fallback_journal="", source_tag="snowball")
            if rec is None:
                continue
            if year_from <= rec["year"] <= year_to:
                matched.append(rec)
        if pause_seconds > 0:
            time.sleep(pause_seconds)
    return matched


def _enrich_missing_abstracts_s2(candidates: list[dict[str, Any]], mailto: str) -> int:
    """Fill missing abstracts via Semantic Scholar batch endpoint (best-effort, skips cleanly on 429)."""
    missing = [c for c in candidates if not c.get("abstract") and c.get("doi")]
    if not missing:
        return 0
    opener = _make_direct_opener(bypass_proxy=False)
    enriched = 0
    for i in range(0, len(missing), 100):
        chunk = missing[i : i + 100]
        payload = json.dumps({"ids": [f"DOI:{c['doi']}" for c in chunk]}).encode("utf-8")
        req = urllib.request.Request(
            "https://api.semanticscholar.org/graph/v1/paper/batch?fields=abstract,citationCount",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": f"campus-paper-downloader/2.3 (mailto:{mailto})",
            },
            method="POST",
        )
        try:
            with opener.open(req, timeout=20.0) as resp:
                rows = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if isinstance(rows, list):
                for c, row in zip(chunk, rows):
                    if not isinstance(row, dict):
                        continue
                    ab = (row.get("abstract") or "").strip()
                    if ab:
                        c["abstract"] = re.sub(r"\s+", " ", ab)
                        enriched += 1
                    cc = row.get("citationCount")
                    if isinstance(cc, int) and cc > int(c.get("cited_by_count") or 0):
                        c["cited_by_count"] = cc
        except Exception:
            break
        time.sleep(0.5)
    return enriched


def discover_papers(
    queries: list[str],
    issn_map: dict[str, str],
    year_from: int,
    year_to: int,
    output_dir: Path,
    snowball_dois: list[str] | None = None,
    existing_bib: Path | None = None,
    mailto: str = "campus-paper-downloader@example.org",
    openalex_api_key: str = "",
    broad_query: bool = False,
    rows_per_query: int = 100,
    crossref_base: str = "https://api.crossref.org",
    opencitations_base: str = "https://opencitations.net",
    enable_openalex: bool = True,
    enable_s2_enrich: bool = True,
    pause_seconds: float = 0.15,
) -> dict[str, Any]:
    """Run full multi-source discovery and write candidates.json, candidates.csv, and discover_stats.json."""
    output_dir.mkdir(parents=True, exist_ok=True)
    opener = _make_direct_opener(bypass_proxy=True)
    pool: dict[str, dict[str, Any]] = {}

    def _merge(rec: dict[str, Any]) -> None:
        doi = rec["doi"]
        if doi not in pool:
            pool[doi] = rec
            return
        cur = pool[doi]
        for s in rec.get("discovery_sources", []):
            if s not in cur["discovery_sources"]:
                cur["discovery_sources"].append(s)
        if not cur.get("abstract") and rec.get("abstract"):
            cur["abstract"] = rec["abstract"]
        if int(rec.get("cited_by_count") or 0) > int(cur.get("cited_by_count") or 0):
            cur["cited_by_count"] = rec["cited_by_count"]

    # 1. Optional OpenAlex fast pass (gracefully skips on HTTP 429)
    if enable_openalex and queries:
        for rec in _fetch_openalex_candidates(
            opener=opener,
            queries=queries,
            issn_map=issn_map,
            year_from=year_from,
            year_to=year_to,
            mailto=mailto,
            api_key=openalex_api_key,
            pause_seconds=pause_seconds,
        ):
            _merge(rec)

    # 2. Crossref ISSN concurrent scan (free, zero CAPTCHA, direct campus IP)
    if queries and issn_map:
        print(
            f"  [discover] Scanning {len(issn_map)} top journals x {len(queries)} queries via Crossref ({year_from}-{year_to})...",
            flush=True,
        )
        with ThreadPoolExecutor(max_workers=4) as tpool:
            futs = [
                tpool.submit(
                    _fetch_crossref_for_issn,
                    opener,
                    crossref_base,
                    issn,
                    abbr,
                    queries,
                    year_from,
                    year_to,
                    mailto,
                    broad_query,
                    rows_per_query,
                    pause_seconds,
                )
                for issn, abbr in issn_map.items()
            ]
            for fut in as_completed(futs):
                for rec in fut.result():
                    _merge(rec)
        print(f"  [discover] Crossref scan complete: {len(pool)} unique papers so far.", flush=True)

    # 3. Citation snowballing from seed DOIs (catches hidden top-journal papers without exact title keywords)
    if snowball_dois:
        print(f"  [discover] Citation snowballing from {len(snowball_dois)} seed DOIs...", flush=True)
        for rec in _fetch_snowball_candidates(
            opener=opener,
            seed_dois=snowball_dois,
            issn_map=issn_map,
            year_from=year_from,
            year_to=year_to,
            mailto=mailto,
            crossref_base=crossref_base,
            opencitations_base=opencitations_base,
            existing_dois=set(pool.keys()),
            pause_seconds=pause_seconds,
        ):
            _merge(rec)
        print(f"  [discover] After snowballing: {len(pool)} unique papers.", flush=True)

    candidates = sorted(
        pool.values(),
        key=lambda x: (-(x.get("cited_by_count") or 0), -(x.get("year") or 0), x.get("title") or ""),
    )

    # 4. Best-effort abstract enrichment via Semantic Scholar batch API
    s2_enriched = 0
    if enable_s2_enrich and candidates:
        s2_enriched = _enrich_missing_abstracts_s2(candidates, mailto=mailto)

    # 5. Cross-check against existing .bib file if provided
    bib_dois = extract_dois_from_bib(existing_bib) if existing_bib else set()
    for rank, c in enumerate(candidates, 1):
        c["index"] = rank
        c["in_existing_bib"] = c["doi"] in bib_dois
        c["folder"] = f"{c['journal']}_papers"
        base_name = f"{c['year']}_{c['journal']}_{c['title']}" if c.get("year") else c["title"]
        c["filename"] = campus_dl.sanitize_filename(base_name, f"paper_{rank}")

    # Write structured outputs
    campus_dl.write_json(candidates, output_dir / "candidates.json")

    csv_path = output_dir / "candidates.csv"
    fieldnames = [
        "index",
        "year",
        "journal",
        "cited_by_count",
        "in_existing_bib",
        "discovery_sources",
        "publisher",
        "title",
        "authors",
        "doi",
        "journal_info",
        "abstract",
    ]
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for c in candidates:
            row = {k: c.get(k, "") for k in fieldnames}
            row["discovery_sources"] = "+".join(c.get("discovery_sources") or [])
            w.writerow(row)

    stats = {
        "year_from": year_from,
        "year_to": year_to,
        "queries": queries,
        "snowball_dois": snowball_dois or [],
        "total_candidates": len(candidates),
        "in_existing_bib": sum(1 for c in candidates if c["in_existing_bib"]),
        "new_not_in_bib": sum(1 for c in candidates if not c["in_existing_bib"]),
        "with_abstract": sum(1 for c in candidates if c.get("abstract")),
        "s2_enriched_abstracts": s2_enriched,
        "by_journal": dict(Counter(c["journal"] for c in candidates).most_common()),
        "by_year": dict(sorted(Counter(c["year"] for c in candidates).items())),
        "by_publisher": dict(Counter(c["publisher"] for c in candidates).most_common()),
        "by_source": dict(Counter(s for c in candidates for s in (c.get("discovery_sources") or []))),
    }
    campus_dl.write_json(stats, output_dir / "discover_stats.json")
    return {"total_candidates": len(candidates), "candidates": candidates, "stats": stats}
