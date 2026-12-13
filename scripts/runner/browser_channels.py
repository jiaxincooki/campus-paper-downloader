"""Single-owner Chrome CDP publisher channels enforcing verified campus rate-limit quotas."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

import campus_dl
from .browser import BrowserClient
from .config import PUBLISHER_QUOTAS
from .http_channels import _looks_like_scanned_cjk_pdf
from .qa_batch import BatchEmitter, has_qa_stop_signal
from .state import RunState

CHALLENGE_RE = re.compile(
    r"(?:cloudflare|just a moment|安全验证|turnstile|captcha|not been recognised|apm_do_not_touch)",
    re.IGNORECASE,
)
CPE_CODE_RE = re.compile(r"CPE\d+", re.IGNORECASE)
IEEE_IFRAME_RE = re.compile(r'<iframe[^>]+src=["\']([^"\']+)["\']', re.IGNORECASE)


def _strip_html(text: str) -> str:
    cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text or "", flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _is_challenge(status: int, preview: str) -> bool:
    if status in (403, 429):
        return True
    return bool(CHALLENGE_RE.search(preview or ""))


def _escalate_challenge(browser: BrowserClient, channel: str, challenge_url: str) -> None:
    if challenge_url and hasattr(browser, "open_challenge_page"):
        browser.open_challenge_page(channel, challenge_url)
    else:
        browser.bring_to_front(channel)


def _lookup_paper_id(id_map: dict[str, str], paper: dict[str, Any]) -> str:
    """Lookup resolved PII/arnumber supporting both index-keyed (resolve-pii/ieee) and DOI-keyed maps."""
    idx = paper.get("index")
    if idx is not None:
        val = id_map.get(str(idx), "")
        if val:
            return val
    doi = (paper.get("doi") or "").strip()
    if doi:
        val = id_map.get(doi) or id_map.get(doi.lower(), "")
        if val:
            return val
    return ""


def run_elsevier_batch(
    browser: BrowserClient,
    papers: list[dict[str, Any]],
    pii_map: dict[str, str],
    workspace: Path,
    state: RunState,
    emitter: BatchEmitter,
    batch_size: int | None = None,
    max_per_window: int | None = None,
    pause_seconds: float | None = None,
) -> dict[str, Any]:
    """Download Elsevier papers via ScienceDirect official multi-article ZIP endpoint."""
    quota = PUBLISHER_QUOTAS["elsevier"]
    b_size = batch_size if batch_size is not None else quota.batch_size
    max_win = max_per_window if max_per_window is not None else quota.max_per_window
    pause = pause_seconds if pause_seconds is not None else quota.pause_seconds

    ready_items = [p for p in papers if _lookup_paper_id(pii_map, p)]
    if not ready_items:
        return {"downloaded": 0, "stop_kind": "done", "reason": "no_resolved_piis"}

    browser.ensure_tab("elsevier", quota.origin_url, background=True)
    papers_by_idx = {int(p["index"]): p for p in ready_items}
    idx_by_pii = {_lookup_paper_id(pii_map, p).upper(): int(p["index"]) for p in ready_items}
    all_piis = list(pii_map.values())

    target = ready_items[:max_win]
    downloaded = 0

    for i in range(0, len(target), b_size):
        if has_qa_stop_signal(workspace):
            return {"downloaded": downloaded, "stop_kind": "qa_early_stop"}

        chunk = target[i : i + b_size]
        send_piis = [_lookup_paper_id(pii_map, p) for p in chunk]
        # ScienceDirect /sdfe/pdf/download rejects single-PII ZIP requests with 403 -> pair with helper PII
        if len(send_piis) == 1:
            helper = next((x for x in all_piis if x != send_piis[0]), "")
            if not helper:
                state.mark_failed(chunk[0]["index"], "elsevier_need_helper_pii")
                break
            send_piis.append(helper)

        tok_url = (
            "https://www.sciencedirect.com/journal/issue/pdf-token?pii="
            + urllib.parse.quote(json.dumps(send_piis))
        )
        r1 = browser.fetch_chunked("elsevier", tok_url, timeout_ms=25_000)
        if not r1.ok:
            if r1.status in (403, 429):
                browser.bring_to_front("elsevier")
                state.set_channel_blocked_human("elsevier", f"token_http_{r1.status}", r1.url)
                return {
                    "downloaded": downloaded,
                    "stop_kind": "blocked_human",
                    "reason": f"token_http_{r1.status}",
                    "tab_url": r1.url,
                }
            return {"downloaded": downloaded, "stop_kind": "error", "reason": f"token_http_{r1.status}"}

        try:
            token = json.loads(r1.body_bytes.decode("utf-8", errors="ignore")).get("token", "")
        except Exception:
            token = ""
        if not token:
            browser.bring_to_front("elsevier")
            state.set_channel_blocked_human("elsevier", "elsevier_missing_pdf_token", r1.url)
            return {
                "downloaded": downloaded,
                "stop_kind": "blocked_human",
                "reason": "elsevier_missing_pdf_token",
                "tab_url": r1.url,
            }

        params = [("token", token)] + [("pii", pii) for pii in send_piis]
        form_body = urllib.parse.urlencode(params)
        r2 = browser.fetch_chunked(
            "elsevier",
            "https://www.sciencedirect.com/sdfe/pdf/download",
            method="POST",
            headers={
                "Accept": "application/octet-stream",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            body=form_body,
            timeout_ms=quota.timeout_ms,
        )

        # HTTP 204 / 0-byte means institutional IP hit UTC daily ZIP quota -> STOP immediately!
        if r2.status == 204 or (r2.ok and len(r2.body_bytes) == 0):
            state.set_channel_utc_paused("elsevier", "http_204_daily_quota")
            return {
                "downloaded": downloaded,
                "stop_kind": "utc_paused",
                "reason": "http_204_daily_quota",
            }

        if not r2.ok:
            readable = _strip_html(r2.text_preview or r2.body_bytes[:4000].decode("utf-8", errors="ignore"))
            cpe = CPE_CODE_RE.search(readable)
            if r2.status == 403 and cpe and cpe.group(0).upper() == "CPE00001":
                state.set_channel_cooling("elsevier", quota.cooldown_seconds, "elsevier_403_CPE00001")
                return {
                    "downloaded": downloaded,
                    "stop_kind": "cooling",
                    "reason": "elsevier_403_CPE00001",
                }
            _escalate_challenge(
                browser,
                "elsevier",
                f"https://www.sciencedirect.com/science/article/pii/{send_piis[0]}",
            )
            reason = f"elsevier_dl_http_{r2.status}:{cpe.group(0) if cpe else 'session_refresh_needed'}"
            state.set_channel_blocked_human("elsevier", reason, r2.url)
            return {
                "downloaded": downloaded,
                "stop_kind": "blocked_human",
                "reason": reason,
                "tab_url": f"https://www.sciencedirect.com/science/article/pii/{send_piis[0]}",
            }

        wanted_indices = [int(p["index"]) for p in chunk]
        try:
            zf = zipfile.ZipFile(io.BytesIO(r2.body_bytes))
        except zipfile.BadZipFile:
            browser.bring_to_front("elsevier")
            state.set_channel_blocked_human("elsevier", "elsevier_invalid_zip_challenge", r2.url)
            return {
                "downloaded": downloaded,
                "stop_kind": "blocked_human",
                "reason": "elsevier_invalid_zip_challenge",
                "tab_url": r2.url,
            }

        remaining_candidates = list(wanted_indices)
        zip_entries: list[tuple[str, bytes]] = []
        with zf:
            for info in zf.infolist():
                if info.is_dir() or not info.filename.lower().endswith(".pdf"):
                    continue
                zip_entries.append((info.filename, zf.read(info)))

        optimal_matches = campus_dl.PDFVerifier.match_zip_entries_optimal(
            zip_entries, remaining_candidates, papers_by_idx, idx_by_pii
        )
        for paper, pdf_bytes, pages, msg in optimal_matches:
            sha = hashlib.sha256(pdf_bytes).hexdigest()
            dup_of = state.find_duplicate_sha256(sha, exclude_index=int(paper["index"]))
            if dup_of is not None:
                state.mark_failed(paper["index"], f"duplicate_sha256_of_#{dup_of}")
                if int(paper["index"]) in remaining_candidates:
                    remaining_candidates.remove(int(paper["index"]))
                continue
            saved = campus_dl.save_atomic(workspace, paper, pdf_bytes)
            rel = f"{paper['folder']}/{paper['filename']}"
            state.mark_downloaded(paper["index"], "elsevier", rel, sha, pages, msg)
            emitter.record_landed(paper, saved, pdf_bytes, pages, True, msg)
            downloaded += 1
            if int(paper["index"]) in remaining_candidates:
                remaining_candidates.remove(int(paper["index"]))

        for miss_idx in remaining_candidates:
            state.mark_failed(miss_idx, "elsevier_missing_from_zip")

        if pause > 0 and i + b_size < len(target):
            time.sleep(pause)

    if len(ready_items) > max_win:
        state.set_channel_cooling("elsevier", quota.cooldown_seconds, "elsevier_window_limit_reached")
        return {"downloaded": downloaded, "stop_kind": "cooling", "reason": "elsevier_window_limit_reached"}

    return {"downloaded": downloaded, "stop_kind": "done"}


def _run_direct_browser_pdf_channel(
    channel: str,
    url_builder,
    browser: BrowserClient,
    papers: list[dict[str, Any]],
    workspace: Path,
    state: RunState,
    emitter: BatchEmitter,
    pause_seconds: float | None = None,
    challenge_url_builder=None,
) -> dict[str, Any]:
    quota = PUBLISHER_QUOTAS[channel]
    pause = pause_seconds if pause_seconds is not None else quota.pause_seconds
    browser.ensure_tab(channel, quota.origin_url, background=True)
    downloaded = 0
    rerouted_oa = 0
    is_turnstile_channel = channel in {"tf", "wiley", "siam", "acm"}

    for paper in papers:
        if has_qa_stop_signal(workspace):
            return {"downloaded": downloaded, "stop_kind": "qa_early_stop"}
        doi = paper.get("doi") or ""
        if not doi:
            state.mark_failed(paper["index"], "missing_doi")
            continue

        url = url_builder(doi)
        res = browser.fetch_chunked(channel, url, timeout_ms=quota.timeout_ms)
        # Transient HTTP/2 reset or network hiccup (status=0): brief polite backoff & single retry
        if not res.ok and res.status == 0:
            if pause > 0:
                time.sleep(min(2.5, max(1.5, pause)))
            res = browser.fetch_chunked(channel, url, timeout_ms=quota.timeout_ms)

        if not res.ok:
            # Single-paper 403 paywall (no Cloudflare markers) after session already succeeded -> reroute only this item!
            if (
                res.status == 403
                and downloaded > 0
                and not CHALLENGE_RE.search(res.text_preview or "")
            ):
                state.reroute_paper(paper["index"], "openalex_oa", reason=f"{channel}_single_403_no_access")
                rerouted_oa += 1
                if pause > 0:
                    time.sleep(pause)
                continue
            if _is_challenge(res.status, res.text_preview):
                challenge_url = challenge_url_builder(doi) if challenge_url_builder else (res.url or url)
                _escalate_challenge(browser, channel, challenge_url)
                reason = f"{channel}_challenge_http_{res.status}"
                state.set_channel_blocked_human(channel, reason, challenge_url)
                return {
                    "downloaded": downloaded,
                    "stop_kind": "blocked_human",
                    "reason": reason,
                    "tab_url": challenge_url,
                    "detach_cdp": is_turnstile_channel,
                }
            err_tag = f"http_0:{(res.error or 'fetch_err')[:100]}" if res.status == 0 else f"http_{res.status}"
            state.mark_failed(paper["index"], err_tag)
        elif b"%PDF-" not in res.body_bytes[:1024]:
            if _is_challenge(200, res.text_preview):
                challenge_url = challenge_url_builder(doi) if challenge_url_builder else (res.url or url)
                _escalate_challenge(browser, channel, challenge_url)
                reason = f"{channel}_cloudflare_html"
                state.set_channel_blocked_human(channel, reason, challenge_url)
                return {
                    "downloaded": downloaded,
                    "stop_kind": "blocked_human",
                    "reason": reason,
                    "tab_url": challenge_url,
                    "detach_cdp": is_turnstile_channel,
                }
            state.mark_failed(paper["index"], "non_pdf_no_access")
        else:
            ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(res.body_bytes, paper)
            if ok:
                sha = hashlib.sha256(res.body_bytes).hexdigest()
                dup_of = state.find_duplicate_sha256(sha, exclude_index=int(paper["index"]))
                if dup_of is not None:
                    state.mark_failed(paper["index"], f"duplicate_sha256_of_#{dup_of}")
                else:
                    saved = campus_dl.save_atomic(workspace, paper, res.body_bytes)
                    rel = f"{paper['folder']}/{paper['filename']}"
                    state.mark_downloaded(paper["index"], channel, rel, sha, pages, msg)
                    emitter.record_landed(paper, saved, res.body_bytes, pages, True, msg)
                    downloaded += 1
            else:
                state.mark_failed(paper["index"], msg)

        if pause > 0:
            time.sleep(pause)

    return {"downloaded": downloaded, "rerouted_oa": rerouted_oa, "stop_kind": "done"}


def run_proquest_batch(
    browser: Any,
    papers: list[dict[str, Any]],
    workspace: Path,
    state: RunState,
    emitter: BatchEmitter,
    enable_oa_fallback: bool = True,
    pause_seconds: float | None = None,
) -> dict[str, Any]:
    """Download historical INFORMS/POM backfiles & PQDT theses via campus ProQuest (www.proquest.com)."""
    if not papers:
        return {"downloaded": 0, "stop_kind": "done"}

    quota = PUBLISHER_QUOTAS["proquest"]
    pause = pause_seconds if pause_seconds is not None else quota.pause_seconds

    if not hasattr(browser, "proquest_probe_session") or not hasattr(browser, "proquest_fetch_pdf"):
        state.set_channel_unsubscribed("proquest", "proquest_client_unsupported")
        rerouted_oa = 0
        for p in papers:
            if enable_oa_fallback:
                state.reroute_paper(p["index"], "openalex_oa", reason="proquest_unsupported_oa_fallback")
                rerouted_oa += 1
            else:
                state.mark_unavailable(p["index"], "proquest_client_unsupported")
        return {"downloaded": 0, "stop_kind": "unsubscribed", "reason": "proquest_client_unsupported", "rerouted_oa": rerouted_oa}

    probe = browser.proquest_probe_session("proquest", timeout_ms=quota.timeout_ms)
    account_id = str(probe.get("account_id") or "").strip()
    if not probe.get("authenticated"):
        reason = str(probe.get("reason") or "proquest_unauthenticated")
        state.set_channel_unsubscribed("proquest", reason)
        rerouted_oa = 0
        for p in papers:
            if enable_oa_fallback:
                state.reroute_paper(p["index"], "openalex_oa", reason=f"{reason}_oa_fallback")
                rerouted_oa += 1
            else:
                state.mark_unavailable(p["index"], reason)
        return {"downloaded": 0, "stop_kind": "unsubscribed", "reason": reason, "rerouted_oa": rerouted_oa}

    downloaded = 0
    rerouted_oa = 0
    for paper in papers:
        if has_qa_stop_signal(workspace):
            return {"downloaded": downloaded, "rerouted_oa": rerouted_oa, "stop_kind": "qa_early_stop"}

        res = browser.proquest_fetch_pdf("proquest", account_id, paper, timeout_ms=quota.timeout_ms)
        if res.ok and b"%PDF-" in res.body_bytes[:1024]:
            ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(res.body_bytes, paper)
            if ok:
                sha = hashlib.sha256(res.body_bytes).hexdigest()
                dup_of = state.find_duplicate_sha256(sha, exclude_index=int(paper["index"]))
                if dup_of is not None:
                    state.mark_failed(paper["index"], f"duplicate_sha256_of_#{dup_of}")
                else:
                    saved = campus_dl.save_atomic(workspace, paper, res.body_bytes)
                    rel = f"{paper['folder']}/{paper['filename']}"
                    state.mark_downloaded(paper["index"], "proquest", rel, sha, pages, msg)
                    emitter.record_landed(paper, saved, res.body_bytes, pages, True, msg)
                    downloaded += 1
            else:
                state.mark_failed(paper["index"], msg)
        elif res.status == 429:
            state.set_channel_cooling("proquest", quota.cooldown_seconds, "proquest_http_429")
            return {"downloaded": downloaded, "rerouted_oa": rerouted_oa, "stop_kind": "cooling", "reason": "proquest_http_429"}
        elif (
            res.status == 401
            or res.error in ("proquest_session_expired", "proquest_challenge")
            or _is_challenge(res.status, res.text_preview)
        ):
            browser.bring_to_front("proquest")
            reason = res.error or f"proquest_auth_{res.status}"
            state.set_channel_blocked_human("proquest", reason, res.url)
            return {"downloaded": downloaded, "rerouted_oa": rerouted_oa, "stop_kind": "blocked_human", "reason": reason, "tab_url": res.url}
        elif res.status == 404 or (res.error or "").startswith(("proquest_not_found", "proquest_no_pdf")):
            if enable_oa_fallback:
                state.reroute_paper(paper["index"], "openalex_oa", reason="proquest_not_found_oa_fallback")
                rerouted_oa += 1
            else:
                state.mark_failed(paper["index"], res.error or "proquest_not_found")
        else:
            state.mark_failed(paper["index"], res.error or f"proquest_http_{res.status}")

        if pause > 0:
            time.sleep(pause)

    return {"downloaded": downloaded, "rerouted_oa": rerouted_oa, "stop_kind": "done"}


def run_tf_batch(
    browser: BrowserClient,
    papers: list[dict[str, Any]],
    workspace: Path,
    state: RunState,
    emitter: BatchEmitter,
    pause_seconds: float | None = None,
) -> dict[str, Any]:
    return _run_direct_browser_pdf_channel(
        channel="tf",
        url_builder=lambda doi: f"https://www.tandfonline.com/doi/pdf/{doi}?download=true",
        challenge_url_builder=lambda doi: f"https://www.tandfonline.com/doi/full/{doi}",
        browser=browser,
        papers=papers,
        workspace=workspace,
        state=state,
        emitter=emitter,
        pause_seconds=pause_seconds,
    )


def run_wiley_batch(
    browser: BrowserClient,
    papers: list[dict[str, Any]],
    workspace: Path,
    state: RunState,
    emitter: BatchEmitter,
    pause_seconds: float | None = None,
) -> dict[str, Any]:
    return _run_direct_browser_pdf_channel(
        channel="wiley",
        url_builder=lambda doi: f"https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}?download=true",
        challenge_url_builder=lambda doi: f"https://onlinelibrary.wiley.com/doi/{doi}",
        browser=browser,
        papers=papers,
        workspace=workspace,
        state=state,
        emitter=emitter,
        pause_seconds=pause_seconds,
    )


def run_siam_batch(
    browser: BrowserClient,
    papers: list[dict[str, Any]],
    workspace: Path,
    state: RunState,
    emitter: BatchEmitter,
    pause_seconds: float | None = None,
) -> dict[str, Any]:
    """Download SIAM (10.1137/*) journals such as SIOPT/SICOMP/SIDMA via native Atypon PDF endpoint."""
    return _run_direct_browser_pdf_channel(
        channel="siam",
        url_builder=lambda doi: f"https://epubs.siam.org/doi/pdf/{doi}?download=true",
        challenge_url_builder=lambda doi: f"https://epubs.siam.org/doi/{doi}",
        browser=browser,
        papers=papers,
        workspace=workspace,
        state=state,
        emitter=emitter,
        pause_seconds=pause_seconds,
    )


def run_acm_batch(
    browser: BrowserClient,
    papers: list[dict[str, Any]],
    workspace: Path,
    state: RunState,
    emitter: BatchEmitter,
    pause_seconds: float | None = None,
) -> dict[str, Any]:
    """Download ACM Digital Library (10.1145/*) journals/proceedings via native /doi/pdf/ endpoint."""
    return _run_direct_browser_pdf_channel(
        channel="acm",
        url_builder=lambda doi: f"https://dl.acm.org/doi/pdf/{doi}",
        challenge_url_builder=lambda doi: f"https://dl.acm.org/doi/{doi}",
        browser=browser,
        papers=papers,
        workspace=workspace,
        state=state,
        emitter=emitter,
        pause_seconds=pause_seconds,
    )


def run_ieee_batch(
    browser: BrowserClient,
    papers: list[dict[str, Any]],
    ieee_map: dict[str, str],
    workspace: Path,
    state: RunState,
    emitter: BatchEmitter,
    pause_seconds: float | None = None,
) -> dict[str, Any]:
    """Two-step IEEE Xplore downloader enforcing max 10 articles per 18-minute window."""
    quota = PUBLISHER_QUOTAS["ieee"]
    pause = pause_seconds if pause_seconds is not None else quota.pause_seconds
    ready_items = [p for p in papers if _lookup_paper_id(ieee_map, p)]
    if not ready_items:
        return {"downloaded": 0, "stop_kind": "done", "reason": "no_ieee_arnumbers"}

    browser.ensure_tab("ieee", quota.origin_url, background=True)
    downloaded = 0
    window_items = ready_items[: quota.max_per_window]

    for paper in window_items:
        if has_qa_stop_signal(workspace):
            return {"downloaded": downloaded, "stop_kind": "qa_early_stop"}
        arn = _lookup_paper_id(ieee_map, paper)
        r1 = browser.fetch_chunked(
            "ieee",
            f"https://ieeexplore.ieee.org/stamp/stamp.jsp?tp=&arnumber={arn}",
            timeout_ms=quota.timeout_ms,
        )
        html = r1.body_bytes.decode("utf-8", errors="ignore") if r1.body_bytes else r1.text_preview
        m = IEEE_IFRAME_RE.search(html)
        if not m or "?denied=" in (r1.url or "").lower():
            state.set_channel_cooling("ieee", quota.cooldown_seconds, "ieee_denied_window_cooldown")
            return {"downloaded": downloaded, "stop_kind": "cooling", "reason": "ieee_denied_window_cooldown"}

        src = m.group(1)
        pdf_url = src if src.startswith("http") else f"https://ieeexplore.ieee.org{src}"
        r2 = browser.fetch_chunked("ieee", pdf_url, timeout_ms=quota.timeout_ms)
        if not r2.ok or b"%PDF-" not in r2.body_bytes[:1024]:
            if _is_challenge(r2.status, r2.text_preview):
                state.set_channel_cooling("ieee", quota.cooldown_seconds, f"ieee_pdf_blocked_{r2.status}")
                return {"downloaded": downloaded, "stop_kind": "cooling", "reason": f"ieee_pdf_blocked_{r2.status}"}
            state.mark_failed(paper["index"], f"ieee_pdf_http_{r2.status}")
        else:
            ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(r2.body_bytes, paper)
            if ok:
                sha = hashlib.sha256(r2.body_bytes).hexdigest()
                dup_of = state.find_duplicate_sha256(sha, exclude_index=int(paper["index"]))
                if dup_of is not None:
                    state.mark_failed(paper["index"], f"duplicate_sha256_of_#{dup_of}")
                else:
                    saved = campus_dl.save_atomic(workspace, paper, r2.body_bytes)
                    rel = f"{paper['folder']}/{paper['filename']}"
                    state.mark_downloaded(paper["index"], "ieee", rel, sha, pages, msg)
                    emitter.record_landed(paper, saved, r2.body_bytes, pages, True, msg)
                    downloaded += 1
            else:
                state.mark_failed(paper["index"], msg)

        if pause > 0:
            time.sleep(pause)

    if len(ready_items) > quota.max_per_window:
        state.set_channel_cooling("ieee", quota.cooldown_seconds, "ieee_window_10_reached")
        return {"downloaded": downloaded, "stop_kind": "cooling", "reason": "ieee_window_10_reached"}

    return {"downloaded": downloaded, "stop_kind": "done"}


def _parse_paper_year(paper: dict[str, Any]) -> int:
    raw = str(paper.get("year") or "").strip()
    m = re.search(r"(19\d{2}|20\d{2})", raw)
    if m:
        return int(m.group(1))
    m2 = re.search(r"(19\d{2}|20\d{2})", str(paper.get("journal_info") or ""))
    return int(m2.group(1)) if m2 else 0


def run_sage_batch(
    browser: BrowserClient,
    papers: list[dict[str, Any]],
    workspace: Path,
    state: RunState,
    emitter: BatchEmitter,
    enable_ebsco_fallback: bool = False,
    enable_proquest_fallback: bool = False,
    enable_oa_fallback: bool = False,
    pause_seconds: float | None = None,
) -> dict[str, Any]:
    quota = PUBLISHER_QUOTAS["sage"]
    pause = pause_seconds if pause_seconds is not None else quota.pause_seconds
    browser.ensure_tab("sage", quota.origin_url, background=True)
    downloaded = 0
    rerouted_ebsco = 0
    rerouted_proquest = 0
    rerouted_oa = 0

    def _reroute_sage_miss(paper_obj: dict[str, Any], tag: str) -> None:
        nonlocal rerouted_ebsco, rerouted_proquest, rerouted_oa
        yr = _parse_paper_year(paper_obj)
        proquest_usable = (
            enable_proquest_fallback
            and state.get_channel_state("proquest").get("status") != "unsubscribed"
        )
        ebsco_usable = (
            enable_ebsco_fallback
            and state.get_channel_state("ebsco").get("status") != "unsubscribed"
        )
        # Historical POM (1999-2005) predates EBSCO EconLit (2006+) -> ProQuest covers 1999-2012 cleanly
        if 1995 <= yr <= 2005 and proquest_usable:
            state.reroute_paper(paper_obj["index"], "proquest", reason=f"{tag}_proquest_backfile")
            rerouted_proquest += 1
        elif ebsco_usable:
            state.reroute_paper(paper_obj["index"], "ebsco", reason=f"{tag}_ebsco_fallback")
            rerouted_ebsco += 1
        elif proquest_usable and 1995 <= yr <= 2012:
            state.reroute_paper(paper_obj["index"], "proquest", reason=f"{tag}_proquest_fallback")
            rerouted_proquest += 1
        elif enable_oa_fallback:
            state.reroute_paper(paper_obj["index"], "openalex_oa", reason=f"{tag}_oa_fallback")
            rerouted_oa += 1
        else:
            state.mark_failed(paper_obj["index"], tag)

    for paper in papers:
        if has_qa_stop_signal(workspace):
            return {
                "downloaded": downloaded,
                "rerouted_ebsco": rerouted_ebsco,
                "rerouted_proquest": rerouted_proquest,
                "rerouted_oa": rerouted_oa,
                "stop_kind": "qa_early_stop",
            }
        doi = paper.get("doi") or ""
        article_url = paper.get("url") or (f"https://sage.cnpereading.com/doi/{doi}" if doi else "")
        if not article_url:
            _reroute_sage_miss(paper, "sage_missing_url")
            continue
        if hasattr(browser, "sage_download_article"):
            res = browser.sage_download_article("sage", article_url, timeout_ms=quota.timeout_ms)
        else:
            res = browser.fetch_chunked("sage", article_url, timeout_ms=quota.timeout_ms)
        if res.ok and b"%PDF-" in res.body_bytes[:1024]:
            ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(res.body_bytes, paper)
            if ok:
                sha = hashlib.sha256(res.body_bytes).hexdigest()
                dup_of = state.find_duplicate_sha256(sha, exclude_index=int(paper["index"]))
                if dup_of is not None:
                    state.mark_failed(paper["index"], f"duplicate_sha256_of_#{dup_of}")
                else:
                    saved = campus_dl.save_atomic(workspace, paper, res.body_bytes)
                    rel = f"{paper['folder']}/{paper['filename']}"
                    state.mark_downloaded(paper["index"], "sage", rel, sha, pages, msg)
                    emitter.record_landed(paper, saved, res.body_bytes, pages, True, msg)
                    downloaded += 1
            else:
                state.mark_failed(paper["index"], msg)
        elif _is_challenge(res.status, res.text_preview):
            browser.bring_to_front("sage")
            state.set_channel_blocked_human("sage", f"sage_challenge_{res.status}", res.url)
            return {
                "downloaded": downloaded,
                "rerouted_ebsco": rerouted_ebsco,
                "rerouted_proquest": rerouted_proquest,
                "rerouted_oa": rerouted_oa,
                "stop_kind": "blocked_human",
                "reason": f"sage_challenge_{res.status}",
            }
        else:
            _reroute_sage_miss(paper, res.error or f"sage_http_{res.status}")
        if pause > 0:
            time.sleep(pause)
    return {
        "downloaded": downloaded,
        "rerouted_ebsco": rerouted_ebsco,
        "rerouted_proquest": rerouted_proquest,
        "rerouted_oa": rerouted_oa,
        "stop_kind": "done",
    }


def run_informs_probe_or_batch(
    browser: BrowserClient,
    papers: list[dict[str, Any]],
    workspace: Path,
    state: RunState,
    emitter: BatchEmitter,
    enable_ebsco_fallback: bool = False,
    enable_proquest_fallback: bool = False,
    enable_oa_fallback: bool = True,
    pause_seconds: float | None = None,
) -> dict[str, Any]:
    """Probe 1 INFORMS article first; on 403 route year>=1998 to EBSCO (0 embargo) and 1986-1997 backfiles to ProQuest."""
    if not papers:
        return {"downloaded": 0, "stop_kind": "done"}
    quota = PUBLISHER_QUOTAS["informs"]
    browser.ensure_tab("informs", quota.origin_url, background=True)
    first = papers[0]
    doi = first.get("doi") or ""
    if not doi:
        return {"downloaded": 0, "stop_kind": "done"}

    probe_url = f"https://pubsonline.informs.org/doi/pdf/{doi}?download=true"
    res = browser.fetch_chunked("informs", probe_url, timeout_ms=quota.timeout_ms)
    if res.status == 403 or (not res.ok and not _is_challenge(0, res.text_preview)):
        state.set_channel_unsubscribed("informs", f"probe_http_{res.status}")
        ebsco_usable = (
            enable_ebsco_fallback
            and state.get_channel_state("ebsco").get("status") != "unsubscribed"
        )
        proquest_usable = (
            enable_proquest_fallback
            and state.get_channel_state("proquest").get("status") != "unsubscribed"
        )
        rerouted_ebsco = 0
        rerouted_proquest = 0
        rerouted_oa = 0
        for p in papers:
            yr = _parse_paper_year(p)
            # EBSCO INFORMS full text starts in 1998; ProQuest ABI/INFORM covers OR/MS backfiles 1986-2009
            if 1980 <= yr <= 1997 and proquest_usable:
                state.reroute_paper(p["index"], "proquest", reason="informs_pre1998_proquest_backfile")
                rerouted_proquest += 1
            elif ebsco_usable:
                state.reroute_paper(p["index"], "ebsco", reason="informs_unsubscribed_ebsco_fallback")
                rerouted_ebsco += 1
            elif proquest_usable and 1980 <= yr <= 2009:
                state.reroute_paper(p["index"], "proquest", reason="informs_unsubscribed_proquest_fallback")
                rerouted_proquest += 1
            elif enable_oa_fallback:
                state.reroute_paper(p["index"], "openalex_oa", reason="informs_unsubscribed_oa_fallback")
                rerouted_oa += 1
            else:
                state.mark_unavailable(p["index"], "informs_unsubscribed")
        return {
            "downloaded": 0,
            "stop_kind": "unsubscribed",
            "reason": f"probe_http_{res.status}",
            "rerouted_ebsco": rerouted_ebsco,
            "rerouted_proquest": rerouted_proquest,
            "rerouted_oa": rerouted_oa,
        }

    downloaded = 0
    if res.ok and b"%PDF-" in res.body_bytes[:1024]:
        ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(res.body_bytes, first)
        if ok:
            sha = hashlib.sha256(res.body_bytes).hexdigest()
            dup_of = state.find_duplicate_sha256(sha, exclude_index=int(first["index"]))
            if dup_of is not None:
                state.mark_failed(first["index"], f"duplicate_sha256_of_#{dup_of}")
            else:
                saved = campus_dl.save_atomic(workspace, first, res.body_bytes)
                rel = f"{first['folder']}/{first['filename']}"
                state.mark_downloaded(first["index"], "informs", rel, sha, pages, msg)
                emitter.record_landed(first, saved, res.body_bytes, pages, True, msg)
                downloaded += 1

    if len(papers) > 1:
        rest = _run_direct_browser_pdf_channel(
            channel="informs",
            url_builder=lambda d: f"https://pubsonline.informs.org/doi/pdf/{d}?download=true",
            browser=browser,
            papers=papers[1:],
            workspace=workspace,
            state=state,
            emitter=emitter,
            pause_seconds=pause_seconds,
        )
        rest["downloaded"] = downloaded + rest.get("downloaded", 0)
        return rest
    return {"downloaded": downloaded, "stop_kind": "done"}


def run_ebsco_batch(
    browser: Any,
    papers: list[dict[str, Any]],
    workspace: Path,
    state: RunState,
    emitter: BatchEmitter,
    enable_oa_fallback: bool = True,
    pause_seconds: float | None = None,
) -> dict[str, Any]:
    """Download authentic publisher PDFs via campus-authenticated EBSCOhost (research.ebsco.com), rerouting misses to OA."""
    if not papers:
        return {"downloaded": 0, "stop_kind": "done"}

    quota = PUBLISHER_QUOTAS["ebsco"]
    pause = pause_seconds if pause_seconds is not None else quota.pause_seconds

    if not hasattr(browser, "ebsco_probe_session") or not hasattr(browser, "ebsco_fetch_pdf"):
        state.set_channel_unsubscribed("ebsco", "ebsco_client_unsupported")
        rerouted_oa = 0
        for p in papers:
            if enable_oa_fallback:
                state.reroute_paper(p["index"], "openalex_oa", reason="ebsco_unsupported_oa_fallback")
                rerouted_oa += 1
            else:
                state.mark_unavailable(p["index"], "ebsco_client_unsupported")
        return {"downloaded": 0, "stop_kind": "unsubscribed", "reason": "ebsco_client_unsupported", "rerouted_oa": rerouted_oa}

    probe = browser.ebsco_probe_session("ebsco", timeout_ms=quota.timeout_ms)
    opid = str(probe.get("opid") or "").strip()
    if not probe.get("authenticated") or not opid:
        reason = str(probe.get("reason") or "ebsco_unauthenticated")
        state.set_channel_unsubscribed("ebsco", reason)
        rerouted_oa = 0
        for p in papers:
            if enable_oa_fallback:
                state.reroute_paper(p["index"], "openalex_oa", reason=f"{reason}_oa_fallback")
                rerouted_oa += 1
            else:
                state.mark_unavailable(p["index"], reason)
        return {
            "downloaded": 0,
            "stop_kind": "unsubscribed",
            "reason": reason,
            "rerouted_oa": rerouted_oa,
        }

    downloaded = 0
    rerouted_oa = 0
    for paper in papers:
        if has_qa_stop_signal(workspace):
            return {"downloaded": downloaded, "rerouted_oa": rerouted_oa, "stop_kind": "qa_early_stop"}

        res = browser.ebsco_fetch_pdf("ebsco", opid, paper, timeout_ms=quota.timeout_ms)
        if res.ok and b"%PDF-" in res.body_bytes[:1024]:
            ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(res.body_bytes, paper)
            if ok:
                sha = hashlib.sha256(res.body_bytes).hexdigest()
                dup_of = state.find_duplicate_sha256(sha, exclude_index=int(paper["index"]))
                if dup_of is not None:
                    state.mark_failed(paper["index"], f"duplicate_sha256_of_#{dup_of}")
                else:
                    saved = campus_dl.save_atomic(workspace, paper, res.body_bytes)
                    rel = f"{paper['folder']}/{paper['filename']}"
                    state.mark_downloaded(paper["index"], "ebsco", rel, sha, pages, msg)
                    emitter.record_landed(paper, saved, res.body_bytes, pages, True, msg)
                    downloaded += 1
            else:
                state.mark_failed(paper["index"], msg)
        elif res.status == 429:
            state.set_channel_cooling("ebsco", quota.cooldown_seconds, "ebsco_http_429")
            return {
                "downloaded": downloaded,
                "rerouted_oa": rerouted_oa,
                "stop_kind": "cooling",
                "reason": "ebsco_http_429",
            }
        elif (
            res.status == 401
            or res.error in ("ebsco_session_expired", "ebsco_challenge")
            or _is_challenge(res.status, res.text_preview)
        ):
            browser.bring_to_front("ebsco")
            reason = res.error or f"ebsco_auth_{res.status}"
            state.set_channel_blocked_human("ebsco", reason, res.url)
            return {
                "downloaded": downloaded,
                "rerouted_oa": rerouted_oa,
                "stop_kind": "blocked_human",
                "reason": reason,
                "tab_url": res.url,
            }
        elif res.status == 404 or (res.error or "").startswith(("ebsco_not_found", "ebsco_no_pdf")):
            if enable_oa_fallback:
                state.reroute_paper(paper["index"], "openalex_oa", reason="ebsco_not_found_oa_fallback")
                rerouted_oa += 1
            else:
                state.mark_failed(paper["index"], res.error or "ebsco_not_found")
        else:
            state.mark_failed(paper["index"], res.error or f"ebsco_http_{res.status}")

        if pause > 0:
            time.sleep(pause)

    return {"downloaded": downloaded, "rerouted_oa": rerouted_oa, "stop_kind": "done"}


def run_proquest_batch(
    browser: Any,
    papers: list[dict[str, Any]],
    workspace: Path,
    state: RunState,
    emitter: BatchEmitter,
    enable_oa_fallback: bool = True,
    pause_seconds: float | None = None,
) -> dict[str, Any]:
    """Download historical INFORMS/POM backfiles & PQDT theses via campus ProQuest (www.proquest.com)."""
    if not papers:
        return {"downloaded": 0, "stop_kind": "done"}

    quota = PUBLISHER_QUOTAS["proquest"]
    pause = pause_seconds if pause_seconds is not None else quota.pause_seconds

    if not hasattr(browser, "proquest_probe_session") or not hasattr(browser, "proquest_fetch_pdf"):
        state.set_channel_unsubscribed("proquest", "proquest_client_unsupported")
        rerouted_oa = 0
        for p in papers:
            if enable_oa_fallback:
                state.reroute_paper(p["index"], "openalex_oa", reason="proquest_unsupported_oa_fallback")
                rerouted_oa += 1
            else:
                state.mark_unavailable(p["index"], "proquest_client_unsupported")
        return {"downloaded": 0, "stop_kind": "unsubscribed", "reason": "proquest_client_unsupported", "rerouted_oa": rerouted_oa}

    probe = browser.proquest_probe_session("proquest", timeout_ms=quota.timeout_ms)
    account_id = str(probe.get("account_id") or "").strip()
    if not probe.get("authenticated"):
        reason = str(probe.get("reason") or "proquest_unauthenticated")
        state.set_channel_unsubscribed("proquest", reason)
        rerouted_oa = 0
        for p in papers:
            if enable_oa_fallback:
                state.reroute_paper(p["index"], "openalex_oa", reason=f"{reason}_oa_fallback")
                rerouted_oa += 1
            else:
                state.mark_unavailable(p["index"], reason)
        return {"downloaded": 0, "stop_kind": "unsubscribed", "reason": reason, "rerouted_oa": rerouted_oa}

    downloaded = 0
    rerouted_oa = 0
    for paper in papers:
        if has_qa_stop_signal(workspace):
            return {"downloaded": downloaded, "rerouted_oa": rerouted_oa, "stop_kind": "qa_early_stop"}

        res = browser.proquest_fetch_pdf("proquest", account_id, paper, timeout_ms=quota.timeout_ms)
        if res.ok and b"%PDF-" in res.body_bytes[:1024]:
            ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(res.body_bytes, paper)
            if ok:
                sha = hashlib.sha256(res.body_bytes).hexdigest()
                dup_of = state.find_duplicate_sha256(sha, exclude_index=int(paper["index"]))
                if dup_of is not None:
                    state.mark_failed(paper["index"], f"duplicate_sha256_of_#{dup_of}")
                else:
                    saved = campus_dl.save_atomic(workspace, paper, res.body_bytes)
                    rel = f"{paper['folder']}/{paper['filename']}"
                    state.mark_downloaded(paper["index"], "proquest", rel, sha, pages, msg)
                    emitter.record_landed(paper, saved, res.body_bytes, pages, True, msg)
                    downloaded += 1
            else:
                state.mark_failed(paper["index"], msg)
        elif res.status == 429:
            state.set_channel_cooling("proquest", quota.cooldown_seconds, "proquest_http_429")
            return {"downloaded": downloaded, "rerouted_oa": rerouted_oa, "stop_kind": "cooling", "reason": "proquest_http_429"}
        elif (
            res.status == 401
            or res.error in ("proquest_session_expired", "proquest_challenge")
            or _is_challenge(res.status, res.text_preview)
        ):
            browser.bring_to_front("proquest")
            reason = res.error or f"proquest_auth_{res.status}"
            state.set_channel_blocked_human("proquest", reason, res.url)
            return {"downloaded": downloaded, "rerouted_oa": rerouted_oa, "stop_kind": "blocked_human", "reason": reason, "tab_url": res.url}
        elif res.status == 404 or (res.error or "").startswith(("proquest_not_found", "proquest_no_pdf")):
            if enable_oa_fallback:
                state.reroute_paper(paper["index"], "openalex_oa", reason="proquest_not_found_oa_fallback")
                rerouted_oa += 1
            else:
                state.mark_failed(paper["index"], res.error or "proquest_not_found")
        else:
            state.mark_failed(paper["index"], res.error or f"proquest_http_{res.status}")

        if pause > 0:
            time.sleep(pause)

    return {"downloaded": downloaded, "rerouted_oa": rerouted_oa, "stop_kind": "done"}


def _match_downloaded_cnki_pdf(
    downloads_dir: Path,
    before_files: set[Path],
    paper: dict[str, Any],
    poll_timeout: float,
) -> Path | None:
    """Wait for Chrome to finish writing a new PDF into its Downloads dir matching paper."""
    deadline = time.monotonic() + max(1.0, poll_timeout)
    while time.monotonic() <= deadline:
        current = [
            p
            for p in downloads_dir.glob("*.pdf")
            if p not in before_files and p.is_file() and p.stat().st_size >= 15_000
        ]
        # Ignore while a .crdownload sibling is actively writing
        crdownloads = list(downloads_dir.glob("*.crdownload"))
        if current and not crdownloads:
            # Prefer highest CJK filename overlap with title, else newest
            title_cjk = "".join(re.findall(r"[\u4e00-\u9fff]", paper.get("title") or ""))
            def _rank(path: Path) -> tuple[int, float]:
                stem_cjk = "".join(re.findall(r"[\u4e00-\u9fff]", path.stem))
                overlap = sum(1 for ch in title_cjk if ch in stem_cjk) if title_cjk else 0
                return (overlap, path.stat().st_mtime)
            current.sort(key=_rank, reverse=True)
            return current[0]
        time.sleep(0.2)
    return None


def run_cnki_batch(
    browser: BrowserClient,
    papers: list[dict[str, Any]],
    workspace: Path,
    state: RunState,
    emitter: BatchEmitter,
    downloads_dir: Path | None = None,
    pause_seconds: float | None = None,
    poll_timeout: float = 18.0,
) -> dict[str, Any]:
    """Staggered multi-tab CNKI collector preserving Referer & handling puzzle CAPTCHA cleanly."""
    quota = PUBLISHER_QUOTAS["cnki"]
    pause = pause_seconds if pause_seconds is not None else quota.pause_seconds

    cdp_redirected = False
    if downloads_dir is None:
        ws_dl = workspace / ".cache" / "cnki_downloads"
        ws_dl.mkdir(parents=True, exist_ok=True)
        if hasattr(browser, "set_download_directory") and browser.set_download_directory(ws_dl):
            downloads_dir = ws_dl
            cdp_redirected = True
        else:
            detected = campus_dl._detect_browser_downloads()
            dl_str = detected.get("chrome") or detected.get("edge") or str(ws_dl)
            downloads_dir = Path(dl_str)
    downloads_dir.mkdir(parents=True, exist_ok=True)

    tab_keys = [f"cnki_{i}" for i in range(max(1, min(3, len(papers))))]
    for tk in tab_keys:
        browser.ensure_tab(tk, quota.origin_url, background=True)

    downloaded = 0
    try:
        for pos, paper in enumerate(papers):
            if has_qa_stop_signal(workspace):
                return {"downloaded": downloaded, "stop_kind": "qa_early_stop"}
            tk = tab_keys[pos % len(tab_keys)]
            before = set(downloads_dir.glob("*.pdf"))
            ev = browser.cnki_trigger_download(tk, paper)
            ev_status = ev.get("status", "")

            if ev_status in {"captcha", "session_expired"}:
                browser.bring_to_front(tk)
                reason = ev.get("reason") or f"cnki_{ev_status}"
                tab_url = ev.get("url") or ""
                state.set_channel_blocked_human("cnki", reason, tab_url)
                return {
                    "downloaded": downloaded,
                    "stop_kind": "blocked_human",
                    "reason": reason,
                    "tab_url": tab_url,
                }

            if ev_status != "triggered":
                state.mark_failed(paper["index"], ev.get("reason") or f"cnki_{ev_status}")
                continue

            landed = _match_downloaded_cnki_pdf(downloads_dir, before, paper, poll_timeout=poll_timeout)
            if landed is None:
                state.mark_failed(paper["index"], "cnki_download_timeout")
                continue

            data = landed.read_bytes()
            ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(data, paper)
            scanned_ok, scanned_pages = (False, 0)
            if not ok:
                scanned_ok, scanned_pages = _looks_like_scanned_cjk_pdf(data, paper, msg)

            if ok or scanned_ok:
                sha = hashlib.sha256(data).hexdigest()
                dup_of = state.find_duplicate_sha256(sha, exclude_index=int(paper["index"]))
                if dup_of is not None:
                    state.mark_failed(paper["index"], f"duplicate_sha256_of_#{dup_of}")
                else:
                    final_pages = pages if ok else scanned_pages
                    saved = campus_dl.save_atomic(workspace, paper, data)
                    rel = f"{paper['folder']}/{paper['filename']}"
                    state.mark_downloaded(paper["index"], "cnki", rel, sha, final_pages, msg)
                    emitter.record_landed(paper, saved, data, final_pages, ok, msg)
                    downloaded += 1
                try:
                    os.remove(landed)
                except OSError:
                    pass
            else:
                state.mark_failed(paper["index"], f"cnki_verify_fail:{msg}")

            if pause > 0:
                time.sleep(pause)
    finally:
        if cdp_redirected and hasattr(browser, "restore_default_downloads"):
            browser.restore_default_downloads()

    return {"downloaded": downloaded, "stop_kind": "done"}
