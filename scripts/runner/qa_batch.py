"""Streaming 10-paper QA batch emitter, PyMuPDF Page-1 thumbnailer, quarantine & early-stop."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

import campus_dl
from .config import DEFAULT_QA_BATCH_SIZE, QA_EARLY_STOP_FAIL_THRESHOLD
from .state import RunState


def _utc_now() -> str:
    return dt.datetime.now(tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extract_page1_excerpt(pdf_bytes: bytes, max_chars: int = 600) -> tuple[str, int]:
    """Return raw Page-1 text excerpt (preserving CJK) and CJK/ASCII char count."""
    try:
        import pymupdf  # type: ignore

        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        try:
            text = (doc[0].get_text() if len(doc) > 0 else "") or ""
        finally:
            doc.close()
    except Exception:
        try:
            _, p1, _ = campus_dl.PDFVerifier._extract_pages_split(pdf_bytes, max_pages=1)
            text = p1
        except Exception:
            text = ""
    cleaned = re.sub(r"\s+", " ", text).strip()
    return cleaned[:max_chars], len(re.sub(r"[\W_]+", "", cleaned, flags=re.UNICODE))


def _render_page1_thumbnail(pdf_bytes: bytes, output_png: Path, dpi: int = 150) -> str:
    try:
        import pymupdf  # type: ignore

        output_png.parent.mkdir(parents=True, exist_ok=True)
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        try:
            if len(doc) == 0:
                return ""
            pix = doc[0].get_pixmap(dpi=dpi)
            pix.save(str(output_png))
            return str(output_png)
        finally:
            doc.close()
    except Exception:
        return ""


def _qa_dir(workspace: Path) -> Path:
    return workspace / ".cache" / "qa_batches"


def _stop_signal_path(workspace: Path) -> Path:
    return workspace / ".cache" / "qa_stop_signal.json"


def has_qa_stop_signal(workspace: Path) -> bool:
    return _stop_signal_path(workspace).exists()


def read_qa_stop_signal(workspace: Path) -> dict[str, Any] | None:
    p = _stop_signal_path(workspace)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def clear_qa_stop_signal(workspace: Path) -> None:
    p = _stop_signal_path(workspace)
    if p.exists():
        p.unlink()


class BatchEmitter:
    """Thread-safe streaming emitter producing atomic 10-paper QA batches."""

    def __init__(
        self,
        workspace: Path,
        state: RunState,
        batch_size: int = DEFAULT_QA_BATCH_SIZE,
    ) -> None:
        self.workspace = workspace
        self.state = state
        self.batch_size = max(1, int(batch_size))
        self.qa_dir = _qa_dir(workspace)
        self.thumb_dir = self.qa_dir / "thumbnails"
        self.index_path = self.qa_dir / "index.json"
        self._lock = threading.RLock()
        self._buffer: list[dict[str, Any]] = []
        self._sha_to_index: dict[str, int] = state.known_sha256_map()
        self.qa_dir.mkdir(parents=True, exist_ok=True)
        self._index_data = self._load_or_init_index()

    def _load_or_init_index(self) -> dict[str, Any]:
        if self.index_path.exists():
            return json.loads(self.index_path.read_text(encoding="utf-8"))
        data = {
            "batch_size": self.batch_size,
            "next_batch_id": 1,
            "total_emitted_items": 0,
            "batches": [],
        }
        campus_dl.write_json(data, self.index_path)
        return data

    def _save_index(self) -> None:
        campus_dl.write_json(self._index_data, self.index_path)

    def _needs_visual_check(
        self,
        paper: dict[str, Any],
        pages: int,
        verify_ok: bool,
        verify_msg: str,
        duplicate_of: int | None,
        excerpt: str,
        char_count: int,
    ) -> bool:
        if not verify_ok or duplicate_of is not None:
            return True
        if pages < 4 or pages > 65:
            return True
        msg_low = (verify_msg or "").lower()
        if any(
            flag in msg_low
            for flag in ("auth=0/", "auth_miss", "cjk_no_text", "minimal_metadata", "mismatch")
        ):
            return True
        if paper.get("lang") == "zh":
            cjk_cnt = sum(1 for ch in excerpt if "\u4e00" <= ch <= "\u9fff")
            if cjk_cnt < 15:
                return True
        elif char_count < 60:
            return True
        return False

    def record_landed(
        self,
        paper: dict[str, Any],
        pdf_path: Path,
        pdf_bytes: bytes,
        pages: int,
        verify_ok: bool,
        verify_msg: str,
    ) -> int | None:
        """Record one newly landed PDF; returns batch_id if a full batch was flushed."""
        sha = hashlib.sha256(pdf_bytes).hexdigest()
        excerpt, char_count = _extract_page1_excerpt(pdf_bytes)
        idx = int(paper["index"])

        with self._lock:
            prev_idx = self._sha_to_index.get(sha)
            duplicate_of = prev_idx if (prev_idx is not None and prev_idx != idx) else None
            self._sha_to_index.setdefault(sha, idx)

            needs_visual = self._needs_visual_check(
                paper=paper,
                pages=pages,
                verify_ok=verify_ok,
                verify_msg=verify_msg,
                duplicate_of=duplicate_of,
                excerpt=excerpt,
                char_count=char_count,
            )
            thumb_path = ""
            if needs_visual:
                thumb_path = _render_page1_thumbnail(
                    pdf_bytes,
                    self.thumb_dir / f"p1_{idx:04d}.png",
                )

            try:
                rel_path = pdf_path.relative_to(self.workspace).as_posix()
            except ValueError:
                rel_path = f"{paper['folder']}/{paper['filename']}"

            item = {
                "index": idx,
                "title": paper.get("title", ""),
                "authors": paper.get("authors", ""),
                "year": paper.get("year", ""),
                "journal_info": paper.get("journal_info", ""),
                "doi": paper.get("doi", ""),
                "lang": paper.get("lang", "en"),
                "relative_path": rel_path,
                "size_bytes": len(pdf_bytes),
                "pages": pages,
                "sha256": sha,
                "duplicate_of_index": duplicate_of,
                "verify_ok": bool(verify_ok),
                "verify_msg": verify_msg,
                "page1_excerpt": excerpt,
                "needs_visual": needs_visual,
                "thumbnail_path": thumb_path,
            }
            self._buffer.append(item)
            if len(self._buffer) >= self.batch_size:
                return self._flush_locked()
            return None

    def flush_tail(self) -> int | None:
        with self._lock:
            if not self._buffer:
                return None
            return self._flush_locked()

    def backfill_unemitted_pending(self, papers: list[dict[str, Any]]) -> int:
        """Recover any downloaded/reused PDFs on disk with qa_status='pending' not yet in any QA batch."""
        emitted_indices: set[int] = set()
        if self.index_path.exists():
            try:
                idx_data = json.loads(self.index_path.read_text(encoding="utf-8"))
                for entry in idx_data.get("batches", []):
                    bpath = self.qa_dir / entry["file"]
                    if bpath.exists():
                        bdata = json.loads(bpath.read_text(encoding="utf-8"))
                        for it in bdata.get("items", []):
                            emitted_indices.add(int(it["index"]))
            except Exception:
                pass
        with self._lock:
            for it in self._buffer:
                emitted_indices.add(int(it["index"]))

        recovered = 0
        for paper in papers:
            idx = int(paper["index"])
            if idx in emitted_indices:
                continue
            pstate = self.state.get_paper_state(idx)
            if pstate.get("status") not in {"downloaded", "reused_local"}:
                continue
            if pstate.get("qa_status", "pending") != "pending":
                continue
            dest = self.workspace / paper["folder"] / paper["filename"]
            if not dest.exists() or dest.stat().st_size < 15_000:
                continue
            data = dest.read_bytes()
            ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(data, paper)
            final_pages = pages if pages > 0 else int(pstate.get("pages") or 0)
            self.record_landed(paper, dest, data, final_pages, ok, msg or pstate.get("verify_msg", ""))
            recovered += 1
        return recovered

    def _flush_locked(self) -> int:
        # Refresh index from disk in case qa-verdict updated reviewed flags concurrently
        if self.index_path.exists():
            self._index_data = json.loads(self.index_path.read_text(encoding="utf-8"))
        batch_id = int(self._index_data["next_batch_id"])
        batch_file = self.qa_dir / f"batch_{batch_id:03d}.json"
        items = list(self._buffer)
        self._buffer.clear()

        payload = {
            "batch_id": batch_id,
            "created_at_utc": _utc_now(),
            "item_count": len(items),
            "needs_visual_count": sum(1 for it in items if it["needs_visual"]),
            "duplicate_count": sum(1 for it in items if it["duplicate_of_index"] is not None),
            "items": items,
        }
        campus_dl.write_json(payload, batch_file)

        self._index_data["next_batch_id"] = batch_id + 1
        self._index_data["total_emitted_items"] = int(self._index_data.get("total_emitted_items", 0)) + len(items)
        self._index_data["batches"].append(
            {
                "batch_id": batch_id,
                "file": batch_file.name,
                "item_count": len(items),
                "reviewed": False,
                "passed": 0,
                "failed": 0,
            }
        )
        self._save_index()
        return batch_id


def get_next_unreviewed_batch(workspace: Path) -> dict[str, Any]:
    """Return the next unreviewed QA batch for the persistent flash QA subagent."""
    qa_dir = _qa_dir(workspace)
    index_path = qa_dir / "index.json"
    state_path = workspace / ".cache" / "run_state.json"
    blocked_path = workspace / ".cache" / "blocked.json"
    engine_status = "unknown"
    if state_path.exists():
        engine_status = json.loads(state_path.read_text(encoding="utf-8")).get("engine_status", "unknown")
    blocked_info: dict[str, Any] | None = None
    if blocked_path.exists():
        try:
            blocked_info = json.loads(blocked_path.read_text(encoding="utf-8"))
        except Exception:
            blocked_info = None

    if not index_path.exists():
        return {
            "status": "all_done" if engine_status == "done" else "waiting",
            "engine_status": engine_status,
            "blocked": blocked_info,
            "batch": None,
            "batch_path": "",
        }

    idx_data = json.loads(index_path.read_text(encoding="utf-8"))
    for entry in idx_data.get("batches", []):
        if not entry.get("reviewed"):
            bpath = qa_dir / entry["file"]
            if bpath.exists():
                return {
                    "status": "ready",
                    "engine_status": engine_status,
                    "blocked": blocked_info,
                    "batch_path": str(bpath),
                    "batch": json.loads(bpath.read_text(encoding="utf-8")),
                }

    return {
        "status": "all_done" if engine_status == "done" else "waiting",
        "engine_status": engine_status,
        "blocked": blocked_info,
        "total_batches": len(idx_data.get("batches", [])),
        "total_emitted_items": idx_data.get("total_emitted_items", 0),
        "batch": None,
        "batch_path": "",
    }


def apply_qa_verdict(
    workspace: Path,
    batch_id: int,
    passed_indices: list[int],
    failed_items: list[dict[str, Any]],
    state: RunState | None = None,
    early_stop_threshold: int = QA_EARLY_STOP_FAIL_THRESHOLD,
) -> dict[str, Any]:
    """Apply QA subagent verdict: mark passed, quarantine failed PDFs, trigger early-stop on systemic errors."""
    qa_dir = _qa_dir(workspace)
    index_path = qa_dir / "index.json"
    batch_path = qa_dir / f"batch_{batch_id:03d}.json"
    if not batch_path.exists():
        raise FileNotFoundError(f"QA batch not found: {batch_path}")

    batch_data = json.loads(batch_path.read_text(encoding="utf-8"))
    items_by_idx = {int(it["index"]): it for it in batch_data.get("items", [])}

    if state is None:
        state_path = workspace / ".cache" / "run_state.json"
        raw_state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"papers": {}, "channels": {}}
        state = RunState(workspace, raw_state)

    quarantine_dir = workspace / ".cache" / "quarantine"
    quarantined: list[dict[str, Any]] = []

    for idx in passed_indices:
        state.mark_qa_result(int(idx), passed=True)

    for fail in failed_items:
        idx = int(fail["index"])
        reason = str(fail.get("reason") or "qa_rejected")
        item = items_by_idx.get(idx)
        moved_to = ""
        if item:
            src = workspace / item["relative_path"]
            if src.exists():
                quarantine_dir.mkdir(parents=True, exist_ok=True)
                dest = quarantine_dir / src.name
                if dest.exists():
                    dest = quarantine_dir / f"{src.stem}_b{batch_id}_{idx}{src.suffix}"
                os.replace(src, dest)
                moved_to = str(dest)
        state.mark_qa_result(idx, passed=False, reason=reason)
        quarantined.append({"index": idx, "reason": reason, "quarantined_to": moved_to})

    verdict_payload = {
        "batch_id": batch_id,
        "reviewed_at_utc": _utc_now(),
        "passed_indices": [int(i) for i in passed_indices],
        "failed_items": quarantined,
    }
    campus_dl.write_json(verdict_payload, qa_dir / f"verdict_{batch_id:03d}.json")

    if index_path.exists():
        idx_data = json.loads(index_path.read_text(encoding="utf-8"))
        for entry in idx_data.get("batches", []):
            if int(entry["batch_id"]) == int(batch_id):
                entry["reviewed"] = True
                entry["passed"] = len(passed_indices)
                entry["failed"] = len(quarantined)
        campus_dl.write_json(idx_data, index_path)

    early_stop = len(quarantined) >= early_stop_threshold
    if early_stop:
        campus_dl.write_json(
            {
                "triggered_at_utc": _utc_now(),
                "batch_id": batch_id,
                "failed_count": len(quarantined),
                "failed_items": quarantined,
            },
            _stop_signal_path(workspace),
        )

    return {
        "batch_id": batch_id,
        "passed_count": len(passed_indices),
        "failed_count": len(quarantined),
        "quarantined": quarantined,
        "early_stop_triggered": early_stop,
    }
