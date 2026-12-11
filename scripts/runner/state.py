"""Thread-safe & cross-process-safe persistent RunState (.cache/run_state.json)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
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


class _StateFileLock:
    """Lightweight cross-process advisory file lock using atomic O_CREAT|O_EXCL."""

    def __init__(self, lock_path: Path, timeout: float = 5.0, stale_after: float = 15.0) -> None:
        self.lock_path = lock_path
        self.timeout = timeout
        self.stale_after = stale_after
        self._acquired = False

    def __enter__(self) -> "_StateFileLock":
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
                os.write(fd, f"{os.getpid()}:{time.time():.6f}".encode("ascii"))
                os.close(fd)
                self._acquired = True
                return self
            except FileExistsError:
                try:
                    age = time.time() - self.lock_path.stat().st_mtime
                    if age > self.stale_after:
                        self.lock_path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    return self
                time.sleep(0.02)

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._acquired:
            try:
                self.lock_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._acquired = False


def _merge_paper_record(disk_rec: dict[str, Any], mem_rec: dict[str, Any]) -> dict[str, Any]:
    """Losslessly merge engine download fields and qa-verdict fields by independent timestamps."""
    disk_dl = float(disk_rec.get("dl_updated_epoch", 0.0) or 0.0)
    mem_dl = float(mem_rec.get("dl_updated_epoch", 0.0) or 0.0)
    disk_qa = float(disk_rec.get("qa_updated_epoch", 0.0) or 0.0)
    mem_qa = float(mem_rec.get("qa_updated_epoch", 0.0) or 0.0)

    # Start from whichever side has the newer download state
    base = dict(disk_rec if disk_dl > mem_dl else mem_rec)
    win_dl = max(disk_dl, mem_dl)

    # Overlay whichever side has the newer QA verdict
    if disk_qa > mem_qa:
        win_qa = disk_qa
        qa_src = disk_rec
    else:
        win_qa = mem_qa
        qa_src = mem_rec

    if win_qa > 0.0 and win_qa >= win_dl:
        qa_status = qa_src.get("qa_status", "pending")
        base["qa_status"] = qa_status
        base["qa_updated_epoch"] = win_qa
        if qa_status == "failed":
            base["status"] = "qa_failed"
            base["path"] = ""
            base["sha256"] = ""
            if qa_src.get("last_error"):
                base["last_error"] = qa_src["last_error"]
    elif win_dl > win_qa and base.get("status") in {"downloaded", "reused_local"}:
        # Fresh re-download after an earlier QA verdict resets qa_status to pending
        base["qa_status"] = "pending"
        base["qa_updated_epoch"] = win_qa

    base["dl_updated_epoch"] = win_dl
    return base


class RunState:
    """Persistent, thread-safe & cross-process-safe state machine for per-paper and per-channel progress."""

    def __init__(self, workspace: Path, data: dict[str, Any]) -> None:
        self.workspace = workspace
        self.state_path = workspace / ".cache" / "run_state.json"
        self.lock_path = workspace / ".cache" / "run_state.lock"
        self._lock = threading.RLock()
        self._last_ts = 0.0
        self._data = data

    def _tick(self) -> float:
        now = time.time()
        if now <= self._last_ts:
            now = self._last_ts + 0.0001
        self._last_ts = now
        return now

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
                    "dl_updated_epoch": 0.0,
                    "qa_updated_epoch": 0.0,
                }
        inst = cls(workspace, data)
        inst.save()
        return inst

    def save(self) -> None:
        with self._lock:
            with _StateFileLock(self.lock_path):
                if self.state_path.exists():
                    try:
                        disk = json.loads(self.state_path.read_text(encoding="utf-8"))
                    except Exception:
                        disk = {}
                    disk_papers = disk.get("papers") or {}
                    mem_papers = self._data.setdefault("papers", {})
                    for k in set(disk_papers.keys()) | set(mem_papers.keys()):
                        if k in disk_papers and k in mem_papers:
                            mem_papers[k] = _merge_paper_record(disk_papers[k], mem_papers[k])
                        elif k in disk_papers:
                            mem_papers[k] = disk_papers[k]

                    disk_chs = disk.get("channels") or {}
                    mem_chs = self._data.setdefault("channels", {})
                    for cname in set(disk_chs.keys()) | set(mem_chs.keys()):
                        if cname in disk_chs and cname in mem_chs:
                            d_ts = float(disk_chs[cname].get("updated_epoch", 0.0) or 0.0)
                            m_ts = float(mem_chs[cname].get("updated_epoch", 0.0) or 0.0)
                            if d_ts > m_ts:
                                mem_chs[cname] = disk_chs[cname]
                        elif cname in disk_chs:
                            mem_chs[cname] = disk_chs[cname]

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

    def find_duplicate_sha256(self, sha256: str, exclude_index: int) -> int | None:
        """Return another paper's index if identical PDF bytes are already saved (pre-save dedup gate)."""
        if not sha256:
            return None
        with self._lock:
            for k, v in self._data["papers"].items():
                if int(k) == int(exclude_index):
                    continue
                if v.get("sha256") == sha256 and v.get("status") in {"downloaded", "reused_local"}:
                    return int(k)
        return None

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
            rec["dl_updated_epoch"] = self._tick()
            self.save()

    def mark_failed(self, index: int, error: str) -> None:
        with self._lock:
            rec = self._data["papers"].setdefault(str(index), {})
            rec["attempts"] = int(rec.get("attempts", 0)) + 1
            rec["last_error"] = error
            if rec.get("status") not in {"downloaded", "reused_local"}:
                rec["status"] = "pending"
            rec["dl_updated_epoch"] = self._tick()
            self.save()

    def mark_unavailable(self, index: int, reason: str) -> None:
        with self._lock:
            rec = self._data["papers"].setdefault(str(index), {})
            rec["status"] = "unavailable"
            rec["last_error"] = reason
            rec["dl_updated_epoch"] = self._tick()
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
            rec["qa_updated_epoch"] = self._tick()
            self.save()

    def reroute_paper(self, index: int, new_channel: str, reason: str = "") -> None:
        with self._lock:
            rec = self._data["papers"].setdefault(str(index), {})
            rec["channel"] = new_channel
            if reason:
                rec["last_error"] = reason
            if rec.get("status") not in {"downloaded", "reused_local"}:
                rec["status"] = "pending"
            rec["dl_updated_epoch"] = self._tick()
            self.save()

    def set_channel_ready(self, channel: str) -> None:
        with self._lock:
            self._data["channels"][channel] = {
                "status": "ready",
                "cooling_until_epoch": 0.0,
                "last_reason": "",
                "updated_epoch": self._tick(),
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
                "updated_epoch": self._tick(),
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
                "updated_epoch": self._tick(),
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
                "updated_epoch": self._tick(),
            }
            self.save()

    def set_channel_unsubscribed(self, channel: str, reason: str) -> None:
        with self._lock:
            self._data["channels"][channel] = {
                "status": "unsubscribed",
                "cooling_until_epoch": 0.0,
                "last_reason": reason,
                "updated_epoch": self._tick(),
            }
            self.save()

    def clear_blocked_human_channels(self) -> list[str]:
        """Reset any stale blocked_human channels back to ready on fresh engine restart."""
        cleared: list[str] = []
        with self._lock:
            for name, info in list(self._data.get("channels", {}).items()):
                if isinstance(info, dict) and info.get("status") == "blocked_human":
                    self._data["channels"][name] = {
                        "status": "ready",
                        "cooling_until_epoch": 0.0,
                        "last_reason": "",
                        "updated_epoch": self._tick(),
                    }
                    cleared.append(name)
            if cleared:
                self.save()
        return cleared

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
                        "dl_updated_epoch": 0.0,
                        "qa_updated_epoch": 0.0,
                    },
                )
                dest = workspace / p["folder"] / p["filename"]
                exists = dest.exists() and dest.stat().st_size >= 15_000

                if exists and rec.get("status") not in {"downloaded", "reused_local"}:
                    data = dest.read_bytes()
                    rec["status"] = "downloaded"
                    rec["path"] = f"{p['folder']}/{p['filename']}"
                    rec["sha256"] = hashlib.sha256(data).hexdigest()
                    rec["dl_updated_epoch"] = self._tick()
                    adopted += 1
                elif not exists and rec.get("status") in {"downloaded", "reused_local"}:
                    rec["status"] = "pending"
                    rec["path"] = ""
                    rec["sha256"] = ""
                    rec["qa_status"] = "pending"
                    rec["dl_updated_epoch"] = self._tick()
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
