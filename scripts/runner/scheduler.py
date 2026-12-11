"""Dual-track parallel scheduler with cooldown rotation, human escalation, and QA early-stop."""

from __future__ import annotations

import datetime as dt
import threading
import time
from pathlib import Path
from typing import Any, Callable

import campus_dl
from .config import (
    BROWSER_TRACK_ORDER,
    EXIT_BLOCKED_HUMAN,
    EXIT_COOLING_OR_QUOTA,
    EXIT_OK,
    EXIT_QA_EARLY_STOP,
    HTTP_TRACK_PUBLISHERS,
)
from .qa_batch import BatchEmitter, has_qa_stop_signal
from .state import RunState


def _utc_now() -> str:
    return dt.datetime.now(tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resume_signal_path(workspace: Path) -> Path:
    return workspace / ".cache" / "resume_signal.json"


def write_resume_signal(workspace: Path, note: str = "") -> Path:
    p = resume_signal_path(workspace)
    campus_dl.write_json({"timestamp_utc": _utc_now(), "note": note}, p)
    return p


def has_resume_signal(workspace: Path) -> bool:
    return resume_signal_path(workspace).exists()


def clear_resume_signal(workspace: Path) -> None:
    p = resume_signal_path(workspace)
    if p.exists():
        try:
            p.unlink()
        except OSError:
            pass


class DualTrackScheduler:
    """Runs pure-HTTP channels concurrently with single-owner Chrome CDP channels + cooldown rotation."""

    def __init__(
        self,
        workspace: Path,
        papers: list[dict[str, Any]],
        state: RunState,
        emitter: BatchEmitter,
        http_runner: Callable[[str, list[dict[str, Any]]], dict[str, Any]],
        browser_runner: Callable[[str, list[dict[str, Any]]], dict[str, Any]],
        allowed_channels: set[str] | None = None,
        no_wait: bool = False,
        interactive: bool = False,
        keep_alive_on_block: bool = False,
        stop_event: threading.Event | None = None,
        on_resume_channel: Callable[[str], None] | None = None,
        on_browser_detach: Callable[[], None] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        prompt_fn: Callable[[str], str] = input,
    ) -> None:
        self.workspace = workspace
        self.papers = papers
        self.state = state
        self.emitter = emitter
        self.http_runner = http_runner
        self.browser_runner = browser_runner
        self.allowed_channels = allowed_channels
        self.no_wait = no_wait
        self.interactive = interactive
        self.keep_alive_on_block = keep_alive_on_block
        self.stop_event = stop_event if stop_event is not None else threading.Event()
        self.on_resume_channel = on_resume_channel
        self.on_browser_detach = on_browser_detach
        self.sleep_fn = sleep_fn
        self.prompt_fn = prompt_fn
        self.blocked_path = workspace / ".cache" / "blocked.json"

    def _filter_pending(self, grouped: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
        if not self.allowed_channels:
            return grouped
        return {k: v for k, v in grouped.items() if k in self.allowed_channels}

    def _write_blocked(self, channel: str, reason: str, tab_url: str) -> None:
        campus_dl.write_json(
            {
                "timestamp_utc": _utc_now(),
                "channel": channel,
                "reason": reason,
                "tab_url": tab_url,
                "action_required": "Complete the verification/login in the foreground Chrome tab, then re-run engine.",
            },
            self.blocked_path,
        )

    def _clear_blocked(self) -> None:
        if self.blocked_path.exists():
            try:
                self.blocked_path.unlink()
            except OSError:
                pass

    def _run_http_track_once(self, exhausted_indices: dict[str, set[int]]) -> None:
        pending = self._filter_pending(self.state.pending_by_channel(self.papers))
        http_tasks: list[tuple[str, list[dict[str, Any]]]] = []
        for ch, items in pending.items():
            if ch in HTTP_TRACK_PUBLISHERS and items and self.state.channel_is_ready(ch):
                fresh = [p for p in items if int(p["index"]) not in exhausted_indices.get(ch, set())]
                if fresh:
                    http_tasks.append((ch, fresh))
        if not http_tasks:
            return

        def _worker(channel: str, items: list[dict[str, Any]]) -> None:
            self.http_runner(channel, items)
            exhausted_indices.setdefault(channel, set()).update(int(p["index"]) for p in items)

        threads: list[threading.Thread] = []
        for ch, items in http_tasks:
            t = threading.Thread(target=_worker, args=(ch, items), daemon=True, name=f"http-{ch}")
            threads.append(t)
            t.start()
        for t in threads:
            t.join()

    def run(self) -> int:
        if has_qa_stop_signal(self.workspace):
            self.state.set_engine_status("qa_early_stop")
            return EXIT_QA_EARLY_STOP

        self._clear_blocked()
        self.state.set_engine_status("running")
        exhausted_indices: dict[str, set[int]] = {}
        deferred_blocks: list[dict[str, str]] = []

        # Launch initial pure-HTTP track in background thread concurrently with Chrome track!
        http_thread = threading.Thread(
            target=self._run_http_track_once, args=(exhausted_indices,), daemon=True, name="http-track-main"
        )
        http_thread.start()

        try:
            while True:
                if has_qa_stop_signal(self.workspace):
                    self.emitter.flush_tail()
                    self.state.set_engine_status("qa_early_stop")
                    return EXIT_QA_EARLY_STOP

                pending = self._filter_pending(self.state.pending_by_channel(self.papers))
                runnable_browser: dict[str, list[dict[str, Any]]] = {}
                for ch in BROWSER_TRACK_ORDER:
                    ch_items = [
                        p
                        for p in pending.get(ch, [])
                        if int(p["index"]) not in exhausted_indices.get(ch, set())
                    ]
                    if ch_items:
                        runnable_browser[ch] = ch_items
                browser_candidates = list(runnable_browser.keys())

                if not browser_candidates:
                    # Wait for background HTTP track (which might reroute cn_oa -> cnki)
                    if http_thread.is_alive():
                        http_thread.join()
                        pending = self._filter_pending(self.state.pending_by_channel(self.papers))
                        has_new_browser = any(
                            any(int(p["index"]) not in exhausted_indices.get(ch, set()) for p in pending.get(ch, []))
                            for ch in BROWSER_TRACK_ORDER
                        )
                        if has_new_browser:
                            continue
                    # Pick up any newly rerouted HTTP items (e.g. informs -> openalex_oa)
                    has_fresh_http = any(
                        any(int(p["index"]) not in exhausted_indices.get(ch, set()) for p in pending.get(ch, []))
                        for ch in HTTP_TRACK_PUBLISHERS
                    )
                    if has_fresh_http:
                        self._run_http_track_once(exhausted_indices)
                        pending = self._filter_pending(self.state.pending_by_channel(self.papers))
                        has_new_browser = any(
                            any(int(p["index"]) not in exhausted_indices.get(ch, set()) for p in pending.get(ch, []))
                            for ch in BROWSER_TRACK_ORDER
                        )
                        if has_new_browser:
                            continue
                    break

                ready_channel = next(
                    (ch for ch in browser_candidates if self.state.channel_is_ready(ch)),
                    None,
                )

                if ready_channel is not None:
                    items = runnable_browser[ready_channel]
                    try:
                        res = self.browser_runner(ready_channel, items)
                    except Exception as exc:
                        print(
                            f"[CHANNEL_ERROR] channel={ready_channel} raised {type(exc).__name__}: {exc}; "
                            "isolating channel and continuing other publishers.",
                            flush=True,
                        )
                        res = {"downloaded": 0, "stop_kind": "error", "reason": f"channel_exc:{type(exc).__name__}"}
                    stop_kind = res.get("stop_kind", "done")

                    if stop_kind in {"done", "error"}:
                        exhausted_indices.setdefault(ready_channel, set()).update(
                            int(p["index"]) for p in items
                        )

                    if stop_kind == "qa_early_stop" or has_qa_stop_signal(self.workspace):
                        self.emitter.flush_tail()
                        self.state.set_engine_status("qa_early_stop")
                        return EXIT_QA_EARLY_STOP

                    if stop_kind == "blocked_human":
                        reason = str(res.get("reason") or "human_verification_required")
                        tab_url = str(res.get("tab_url") or "")
                        detach_cdp = bool(res.get("detach_cdp", False))
                        clear_resume_signal(self.workspace)
                        self._write_blocked(ready_channel, reason, tab_url)
                        self.emitter.flush_tail()
                        if self.interactive and not detach_cdp:
                            print(
                                f"\a\n[HUMAN ACTION REQUIRED] channel={ready_channel} reason={reason}\n"
                                f"Chrome tab brought to front ({tab_url}). Complete verification then press Enter...",
                                flush=True,
                            )
                            self.prompt_fn("Press Enter to resume (or Ctrl+C to pause): ")
                            self._clear_blocked()
                            self.state.set_channel_ready(ready_channel)
                            if self.on_resume_channel is not None:
                                self.on_resume_channel(ready_channel)
                            continue
                        if self.keep_alive_on_block and not detach_cdp:
                            self.state.set_engine_status("blocked_human")
                            print(
                                f"[BLOCKED_HUMAN] channel={ready_channel} reason={reason} tab={tab_url} "
                                f"(keeping CDP connection alive; run `campus_dl.py resume --workspace ...` after verifying)",
                                flush=True,
                            )
                            while not has_resume_signal(self.workspace):
                                if has_qa_stop_signal(self.workspace):
                                    self.emitter.flush_tail()
                                    self.state.set_engine_status("qa_early_stop")
                                    return EXIT_QA_EARLY_STOP
                                self.sleep_fn(2.0)
                            clear_resume_signal(self.workspace)
                            self._clear_blocked()
                            self.state.set_channel_ready(ready_channel)
                            if self.on_resume_channel is not None:
                                self.on_resume_channel(ready_channel)
                            self.state.set_engine_status("running")
                            continue
                        # Cloudflare Turnstile (detach_cdp=True) or non-keep-alive block:
                        # Finish any OTHER ready browser channels first so one blocked site never starves others!
                        other_ready = any(
                            ch != ready_channel and self.state.channel_is_ready(ch)
                            for ch in browser_candidates
                        )
                        if detach_cdp and other_ready:
                            deferred_blocks.append({"channel": ready_channel, "reason": reason, "tab_url": tab_url})
                            continue
                        if detach_cdp:
                            print(
                                f"[BLOCKED_HUMAN] channel={ready_channel} reason={reason} tab={tab_url} "
                                f"(detaching Chrome CDP cleanly so Cloudflare Turnstile passes without spinning; "
                                f"allowing pure-HTTP track to finish before exiting 42)",
                                flush=True,
                            )
                        # Detach Playwright immediately so Chrome's automation banner vanishes right away,
                        # while letting background pure-HTTP downloads (Springer/DirectOA/Unpaywall/OA) finish!
                        if self.on_browser_detach is not None:
                            try:
                                self.on_browser_detach()
                            except Exception:
                                pass
                        if http_thread.is_alive():
                            http_thread.join()
                        self._run_http_track_once(exhausted_indices)
                        self.emitter.flush_tail()
                        self.state.set_engine_status("blocked_human")
                        return EXIT_BLOCKED_HUMAN

                    # For cooling / utc_paused / unsubscribed / done: loop immediately rotates to next ready channel!
                    if stop_kind == "unsubscribed" or int(res.get("rerouted_oa") or 0) > 0:
                        # Kick off OpenAlex OA in background if items were rerouted
                        if not http_thread.is_alive():
                            http_thread = threading.Thread(
                                target=self._run_http_track_once,
                                args=(exhausted_indices,),
                                daemon=True,
                                name="http-track-oa",
                            )
                            http_thread.start()
                    continue

                # Flush any buffered tail papers (<10) immediately BEFORE pausing or entering cooling sleep!
                self.emitter.flush_tail()

                # If deferred Cloudflare blocks exist and no other browser channels are ready, exit 42 cleanly to detach CDP
                if deferred_blocks:
                    last_blk = deferred_blocks[-1]
                    self._write_blocked(last_blk["channel"], last_blk["reason"], last_blk["tab_url"])
                    if self.on_browser_detach is not None:
                        try:
                            self.on_browser_detach()
                        except Exception:
                            pass
                    if http_thread.is_alive():
                        http_thread.join()
                    self._run_http_track_once(exhausted_indices)
                    self.emitter.flush_tail()
                    self.state.set_engine_status("blocked_human")
                    return EXIT_BLOCKED_HUMAN

                # No browser channel is currently ready: check cooling vs UTC-midnight vs blocked
                wake = self.state.next_cooling_wake_epoch(channels=browser_candidates, include_utc_paused=False)
                if wake is None:
                    # Only UTC-midnight paused or unrunnable channels remain
                    if http_thread.is_alive():
                        http_thread.join()
                    self.emitter.flush_tail()
                    self.state.set_engine_status("paused_quota")
                    return EXIT_COOLING_OR_QUOTA

                if self.no_wait:
                    if http_thread.is_alive():
                        http_thread.join()
                    self.emitter.flush_tail()
                    self.state.set_engine_status("cooling")
                    return EXIT_COOLING_OR_QUOTA

                # Auto-countdown in 2-second slices so QA early-stop or manual unpause preempts promptly
                self.state.set_engine_status("cooling")
                while time.time() < wake and not any(self.state.channel_is_ready(ch) for ch in browser_candidates):
                    if has_qa_stop_signal(self.workspace):
                        self.emitter.flush_tail()
                        self.state.set_engine_status("qa_early_stop")
                        return EXIT_QA_EARLY_STOP
                    remaining = max(0.0, wake - time.time())
                    self.sleep_fn(min(2.0, remaining))
                self.state.set_engine_status("running")
        finally:
            self.stop_event.set()
            if http_thread.is_alive():
                http_thread.join(timeout=15.0)
            self.emitter.flush_tail()

        self.state.set_engine_status("done")
        return EXIT_OK
