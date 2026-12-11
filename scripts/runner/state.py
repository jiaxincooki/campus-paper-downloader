"""Thread-safe persistent RunState (.cache/run_state.json) and disk reconciliation."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any

import campus_dl


def _utc_iso(ts: float | None = None) -> str:
    return dt.datetime.fromtimestamp(ts if ts is not None else time.time(), tz=dt.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _next_utc_midnight_epoch(now_epoch: float | None = None) -> float:
    now = dt.datetime.fromtimestamp(now_epoch if now_epoch is not None else time.time(), tz=dt.timezone.utc)
    tomorrow = (now + dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return tomorrow.timestamp()


class RunState:
    """Persistent, thread-safe state machine for per-paper and per-channel progress."""

    def __init__(self, workspace: Path, data: dict[str, Any]) -> None:
        self.workspace = workspace
        self.state_path = workspace / ".cache" / "run_state.json"
        self._lock = threading.RLock()
        self._data = data

    @classmethod
    def load_or_init(cls, workspace: Path, papers: list[dict[str, Any]]) -> "RunState":
        state_path = workspace / ".cache" / "run_state.json"
        if state_path.exists():
            data = json.loads(state_path.read_text(encoding="utf-8"))
        else:
            data = {
                "version": 2,
                "engine_status": "initialized",
                "updated_at_utc": _utc_iso(),
                "papers": {},
                "channels": {},
            }
        data.setdefault("papers", {})
        data.setdefault("channels", {})

        for p in papers:
            key = str(p["index"])
            if key not in data["papers"]:
                data["papers"][key] = {
                    "status": "pending",
                    "channel": p.get("publisher", "other"),
                    "path": "",
                    "sha256": "",
                    "pages": 0,
                    "verify_msg": "",
                    "qa_status": "pending",
                    "attempts": 0,
                    "last_error": "",
                }
        inst = cls(workspace, data)
        inst.save()
        return inst

    def save(self) -> None:
        with self._lock:
            self._data["updated_at_utc"] = _utc_iso()
            campus_dl.write_json(self._data, self.state_path)

    def set_engine_status(self, status: str) -> None:
        with self._lock:
            self._data["engine_status"] = status
            self.save()

    def get_engine_status(self) -> str:
        with self._lock:
            return str(self._data.get("engine_status", "initialized"))

    def get_paper_state(self, index: int) -> dict[str, Any]:
        with self._lock:
            return dict(self._data["papers"].get(str(index), {}))

    def get_channel_state(self, channel: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._data["channels"].get(channel, {"status": "ready"}))

    def known_sha256_map(self) -> dict[str, int]:
        with self._lock:
            out: dict[str, int] = {}
            for k, v in self._data["papers"].items():
                h = v.get("sha256")
                if h and v.get("status") in {"downloaded", "reused_local"}:
                    out.setdefault(h, int(k))
            return out

    def mark_downloaded(
        self,
        index: int,
        channel: str,
        rel_path: str,
        sha256: str,
        pages: int,
        verify_msg: str,
        status: str = "downloaded",
    ) -> None:
        with self._lock:
            rec = self._data["papers"].setdefault(str(index), {})
            rec["status"] = status
            rec["channel"] = channel
            rec["path"] = rel_path
            rec["sha256"] = sha256
            rec["pages"] = pages
            rec["verify_msg"] = verify_msg
            rec["qa_status"] = "pending"
            rec["attempts"] = int(rec.get("attempts", 0)) + 1
            rec["last_error"] = ""
            self.save()

    def mark_failed(self, index: int, error: str) -> None:
        with self._lock:
            rec = self._data["papers"].setdefault(str(index), {})
            rec["attempts"] = int(rec.get("attempts", 0)) + 1
            rec["last_error"] = error
            if rec.get("status") not in {"downloaded", "reused_local"}:
                rec["status"] = "pending"
            self.save()

    def mark_unavailable(self, index: int, reason: str) -> None:
        with self._lock:
            rec = self._data["papers"].setdefault(str(index), {})
            rec["status"] = "unavailable"
            rec["last_error"] = reason
            self.save()

    def mark_qa_result(self, index: int, passed: bool, reason: str = "") -> None:
        with self._lock:
            rec = self._data["papers"].setdefault(str(index), {})
            if passed:
                rec["qa_status"] = "passed"
            else:
                rec["qa_status"] = "failed"
                rec["status"] = "qa_failed"
                rec["path"] = ""
                rec["sha256"] = ""
                rec["last_error"] = reason or "qa_rejected"
            self.save()

    def reroute_paper(self, index: int, new_channel: str, reason: str = "") -> None:
        with self._lock:
            rec = self._data["papers"].setdefault(str(index), {})
            rec["channel"] = new_channel
            if reason:
                rec["last_error"] = reason
            if rec.get("status") not in {"downloaded", "reused_local"}:
                rec["status"] = "pending"
            self.save()

    def set_channel_ready(self, channel: str) -> None:
        with self._lock:
            self._data["channels"][channel] = {
                "status": "ready",
                "cooling_until_epoch": 0.0,
                "last_reason": "",
            }
            self.save()

    def set_channel_cooling(
        self,
        channel: str,
        seconds: int,
        reason: str,
        now: float | None = None,
    ) -> float:
        with self._lock:
            base = now if now is not None else time.time()
            until = base + max(1, int(seconds))
            self._data["channels"][channel] = {
                "status": "cooling",
                "cooling_until_epoch": until,
                "resume_after_utc": _utc_iso(until),
                "last_reason": reason,
            }
            self.save()
            return until

    def set_channel_utc_paused(
        self,
        channel: str,
        reason: str,
        now_epoch: float | None = None,
    ) -> float:
        with self._lock:
            until = _next_utc_midnight_epoch(now_epoch)
            self._data["channels"][channel] = {
                "status": "paused_until_utc_midnight",
                "cooling_until_epoch": until,
                "resume_after_utc": _utc_iso(until),
                "last_reason": reason,
            }
            self.save()
            return until

    def set_channel_blocked_human(self, channel: str, reason: str, tab_url: str = "") -> None:
        with self._lock:
            self._data["channels"][channel] = {
                "status": "blocked_human",
                "cooling_until_epoch": 0.0,
                "last_reason": reason,
                "tab_url": tab_url,
            }
            self.save()

    def set_channel_unsubscribed(self, channel: str, reason: str) -> None:
        with self._lock:
            self._data["channels"][channel] = {
                "status": "unsubscribed",
                "cooling_until_epoch": 0.0,
                "last_reason": reason,
            }
            self.save()

    def channel_is_ready(self, channel: str, now: float | None = None) -> bool:
        with self._lock:
            ch = self._data["channels"].get(channel)
            if not ch:
                return True
            status = ch.get("status", "ready")
            if status == "ready":
                return True
            if status in {"cooling", "paused_until_utc_midnight"}:
                until = float(ch.get("cooling_until_epoch", 0.0))
                cur = now if now is not None else time.time()
                return cur >= until
            return False

    def next_cooling_wake_epoch(
        self,
        channels: list[str] | None = None,
        now: float | None = None,
        include_utc_paused: bool = False,
    ) -> float | None:
        with self._lock:
            cur = now if now is not None else time.time()
            allowed = {"cooling", "paused_until_utc_midnight"} if include_utc_paused else {"cooling"}
            wakes: list[float] = []
            for name, ch in self._data["channels"].items():
                if channels is not None and name not in channels:
                    continue
                if ch.get("status") in allowed:
                    until = float(ch.get("cooling_until_epoch", 0.0))
                    if until > cur:
                        wakes.append(until)
            return min(wakes) if wakes else None

    def reconcile_disk(self, workspace: Path, papers: list[dict[str, Any]]) -> dict[str, int]:
        """Align RunState against actual PDF files present on disk."""
        adopted = 0
        requeued = 0
        with self._lock:
            for p in papers:
                key = str(p["index"])
                rec = self._data["papers"].setdefault(
                    key,
                    {
                        "status": "pending",
                        "channel": p.get("publisher", "other"),
                        "path": "",
                        "sha256": "",
                        "pages": 0,
                        "verify_msg": "",
                        "qa_status": "pending",
                        "attempts": 0,
                        "last_error": "",
                    },
                )
                dest = workspace / p["folder"] / p["filename"]
                exists = dest.exists() and dest.stat().st_size >= 15_000

                if exists and rec.get("status") not in {"downloaded", "reused_local"}:
                    data = dest.read_bytes()
                    rec["status"] = "downloaded"
                    rec["path"] = f"{p['folder']}/{p['filename']}"
                    rec["sha256"] = hashlib.sha256(data).hexdigest()
                    adopted += 1
                elif not exists and rec.get("status") in {"downloaded", "reused_local"}:
                    rec["status"] = "pending"
                    rec["path"] = ""
                    rec["sha256"] = ""
                    rec["qa_status"] = "pending"
                    requeued += 1
            self.save()
        return {"adopted_from_disk": adopted, "requeued_missing": requeued}

    def pending_by_channel(self, papers: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
        """Group pending/qa_failed papers by their current active channel."""
        with self._lock:
            grouped: dict[str, list[dict[str, Any]]] = {}
            for p in papers:
                rec = self._data["papers"].get(str(p["index"]), {})
                if rec.get("status", "pending") in {"pending", "qa_failed"}:
                    ch = rec.get("channel") or p.get("publisher", "other")
                    grouped.setdefault(ch, []).append(p)
            return grouped
