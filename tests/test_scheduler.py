"""TDD tests for dual-track scheduler, cooldown rotation, human block exit 42, and QA early-stop exit 44."""

from __future__ import annotations

import json
from pathlib import Path

from runner.config import (
    EXIT_BLOCKED_HUMAN,
    EXIT_COOLING_OR_QUOTA,
    EXIT_OK,
    EXIT_QA_EARLY_STOP,
)
from runner.qa_batch import BatchEmitter
from runner.scheduler import DualTrackScheduler
from runner.state import RunState


def test_scheduler_rotates_to_tf_when_ieee_enters_cooldown_and_exits_43_on_no_wait(tmp_path: Path):
    papers = [
        {
            "index": 1,
            "title": "IEEE Paper",
            "authors": "Wei Zhang",
            "doi": "10.1109/TASE.2024.0001",
            "folder": "TASE",
            "filename": "p1.pdf",
            "publisher": "ieee",
            "lang": "en",
        },
        {
            "index": 2,
            "title": "TF Paper",
            "authors": "Ming Li",
            "doi": "10.1080/00207543.2024.0002",
            "folder": "IJPR",
            "filename": "p2.pdf",
            "publisher": "tf",
            "lang": "en",
        },
        {
            "index": 3,
            "title": "Springer Paper",
            "authors": "Fang Wang",
            "doi": "10.1007/s10479-024-0003-x",
            "folder": "ANOR",
            "filename": "p3.pdf",
            "publisher": "springer",
            "lang": "en",
        },
    ]
    for f in ("TASE", "IJPR", "ANOR"):
        (tmp_path / f).mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    call_log: list[str] = []

    def fake_http_runner(channel: str, items: list[dict]):
        call_log.append(f"http:{channel}")
        for p in items:
            state.mark_downloaded(p["index"], channel, f"{p['folder']}/{p['filename']}", f"h{p['index']}", 5, "ok")
        return {"downloaded": len(items), "stop_kind": "done"}

    def fake_browser_runner(channel: str, items: list[dict]):
        call_log.append(f"browser:{channel}")
        if channel == "ieee":
            state.set_channel_cooling("ieee", seconds=1080, reason="ieee_window_10_reached")
            return {"downloaded": 0, "stop_kind": "cooling", "reason": "ieee_window_10_reached"}
        if channel == "tf":
            for p in items:
                state.mark_downloaded(p["index"], channel, f"{p['folder']}/{p['filename']}", f"h{p['index']}", 5, "ok")
            return {"downloaded": len(items), "stop_kind": "done"}
        return {"downloaded": 0, "stop_kind": "done"}

    sched = DualTrackScheduler(
        workspace=tmp_path,
        papers=papers,
        state=state,
        emitter=emitter,
        http_runner=fake_http_runner,
        browser_runner=fake_browser_runner,
        no_wait=True,
        interactive=False,
    )
    code = sched.run()

    assert code == EXIT_COOLING_OR_QUOTA
    assert "http:springer" in call_log
    assert "browser:tf" in call_log
    assert "browser:ieee" in call_log
    assert state.get_paper_state(2)["status"] == "downloaded"
    assert state.get_paper_state(3)["status"] == "downloaded"


def test_scheduler_exits_42_and_writes_blocked_json_on_human_challenge(tmp_path: Path):
    papers = [
        {
            "index": 1,
            "title": "CNKI Paper",
            "authors": "王强",
            "doi": "",
            "folder": "CNKI",
            "filename": "p1.pdf",
            "publisher": "cnki",
            "lang": "zh",
        }
    ]
    (tmp_path / "CNKI").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)

    def fake_browser_runner(channel: str, items: list[dict]):
        state.set_channel_blocked_human("cnki", "cnki_puzzle_captcha", "https://bar.cnki.net/verify")
        return {
            "downloaded": 0,
            "stop_kind": "blocked_human",
            "reason": "cnki_puzzle_captcha",
            "tab_url": "https://bar.cnki.net/verify",
        }

    sched = DualTrackScheduler(
        workspace=tmp_path,
        papers=papers,
        state=state,
        emitter=emitter,
        http_runner=lambda ch, items: {"downloaded": 0, "stop_kind": "done"},
        browser_runner=fake_browser_runner,
        no_wait=True,
        interactive=False,
    )
    code = sched.run()

    assert code == EXIT_BLOCKED_HUMAN
    blocked_file = tmp_path / ".cache" / "blocked.json"
    assert blocked_file.exists()
    blocked = json.loads(blocked_file.read_text(encoding="utf-8"))
    assert blocked["channel"] == "cnki"
    assert blocked["reason"] == "cnki_puzzle_captcha"


def test_scheduler_exits_44_when_qa_early_stop_signal_exists(tmp_path: Path):
    papers = [
        {
            "index": 1,
            "title": "TF Paper",
            "authors": "Wei Zhang",
            "doi": "10.1080/00207543.2024.0001",
            "folder": "IJPR",
            "filename": "p1.pdf",
            "publisher": "tf",
            "lang": "en",
        }
    ]
    (tmp_path / "IJPR").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    (tmp_path / ".cache" / "qa_stop_signal.json").write_text(
        json.dumps({"batch_id": 1, "failed_count": 2}), encoding="utf-8"
    )

    called = []
    sched = DualTrackScheduler(
        workspace=tmp_path,
        papers=papers,
        state=state,
        emitter=emitter,
        http_runner=lambda ch, items: called.append(ch) or {"downloaded": 0, "stop_kind": "done"},
        browser_runner=lambda ch, items: called.append(ch) or {"downloaded": 0, "stop_kind": "done"},
        no_wait=True,
        interactive=False,
    )
    code = sched.run()
    assert code == EXIT_QA_EARLY_STOP
    assert called == []


def test_scheduler_returns_exit_ok_when_all_papers_complete(tmp_path: Path):
    papers = [
        {
            "index": 1,
            "title": "Springer Paper",
            "authors": "Wei Zhang",
            "doi": "10.1007/s10479-024-0001-x",
            "folder": "ANOR",
            "filename": "p1.pdf",
            "publisher": "springer",
            "lang": "en",
        }
    ]
    (tmp_path / "ANOR").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)

    def fake_http_runner(channel: str, items: list[dict]):
        for p in items:
            state.mark_downloaded(p["index"], channel, f"{p['folder']}/{p['filename']}", "h1", 5, "ok")
        return {"downloaded": 1, "stop_kind": "done"}

    sched = DualTrackScheduler(
        workspace=tmp_path,
        papers=papers,
        state=state,
        emitter=emitter,
        http_runner=fake_http_runner,
        browser_runner=lambda ch, items: {"downloaded": 0, "stop_kind": "done"},
        no_wait=True,
        interactive=False,
    )
    assert sched.run() == EXIT_OK
    assert state.get_engine_status() == "done"


def test_scheduler_does_not_infinite_loop_when_channel_finishes_with_failed_item(tmp_path: Path):
    papers = [
        {
            "index": 1,
            "title": "Broken 404 TF Paper",
            "authors": "Wei Zhang",
            "doi": "10.1080/00207543.2024.9999",
            "folder": "IJPR",
            "filename": "p1.pdf",
            "publisher": "tf",
            "lang": "en",
        }
    ]
    (tmp_path / "IJPR").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    calls = {"tf": 0}

    def fake_browser_runner(channel: str, items: list[dict]):
        calls[channel] = calls.get(channel, 0) + 1
        if calls[channel] > 3:
            raise AssertionError("infinite loop detected")
        state.mark_failed(1, "http_404")
        return {"downloaded": 0, "stop_kind": "done"}

    sched = DualTrackScheduler(
        workspace=tmp_path,
        papers=papers,
        state=state,
        emitter=emitter,
        http_runner=lambda ch, items: {"downloaded": 0, "stop_kind": "done"},
        browser_runner=fake_browser_runner,
        no_wait=True,
        interactive=False,
    )
    assert sched.run() == EXIT_OK
    assert calls["tf"] == 1


def test_scheduler_flushes_tail_qa_batch_before_entering_cooling_sleep(tmp_path: Path, pdf_factory):
    papers = [
        {
            "index": i,
            "title": f"Elsevier Cooling Paper {i}",
            "authors": "Wei Zhang",
            "doi": f"10.1016/j.cie.2024.000{i}",
            "folder": "CAIE",
            "filename": f"p{i}.pdf",
            "publisher": "elsevier",
            "lang": "en",
        }
        for i in (1, 2, 3)
    ]
    (tmp_path / "CAIE").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    flushed_before_sleep = {"seen": False}

    def fake_browser_runner(channel: str, items: list[dict]):
        # Download 2 of 3 papers (< batch_size=10), then enter cooling
        if state.get_paper_state(1)["status"] == "pending":
            for p in items[:2]:
                data = pdf_factory(f"{p['title']}\nAuthor: {p['authors']}")
                dest = tmp_path / "CAIE" / p["filename"]
                dest.write_bytes(data)
                state.mark_downloaded(p["index"], "elsevier", f"CAIE/{p['filename']}", f"h{p['index']}", 5, "ok")
                emitter.record_landed(p, dest, data, 5, True, "ok")
            state.set_channel_cooling("elsevier", seconds=3, reason="elsevier_window_limit_reached")
            return {"downloaded": 2, "stop_kind": "cooling", "reason": "elsevier_window_limit_reached"}
        # Second window completes #3
        p = items[0]
        data = pdf_factory(f"{p['title']}\nAuthor: {p['authors']}")
        dest = tmp_path / "CAIE" / p["filename"]
        dest.write_bytes(data)
        state.mark_downloaded(p["index"], "elsevier", f"CAIE/{p['filename']}", "h3", 5, "ok")
        emitter.record_landed(p, dest, data, 5, True, "ok")
        return {"downloaded": 1, "stop_kind": "done"}

    def fake_sleep(_sec: float):
        # Verify the 2-paper tail batch was ALREADY flushed onto disk BEFORE cooling sleep!
        if (tmp_path / ".cache" / "qa_batches" / "batch_001.json").exists():
            flushed_before_sleep["seen"] = True
        # Fast-forward channel cooldown so test finishes instantaneously
        state.set_channel_ready("elsevier")

    sched = DualTrackScheduler(
        workspace=tmp_path,
        papers=papers,
        state=state,
        emitter=emitter,
        http_runner=lambda ch, items: {"downloaded": 0, "stop_kind": "done"},
        browser_runner=fake_browser_runner,
        no_wait=False,
        interactive=False,
        sleep_fn=fake_sleep,
    )
    assert sched.run() == EXIT_OK
    assert flushed_before_sleep["seen"] is True


def test_scheduler_keep_alive_on_block_resumes_in_process_via_signal_file(tmp_path: Path):
    from runner.scheduler import write_resume_signal

    papers = [
        {
            "index": 1,
            "title": "CNKI Paper",
            "authors": "王强",
            "doi": "",
            "folder": "CNKI",
            "filename": "p1.pdf",
            "publisher": "cnki",
            "lang": "zh",
        }
    ]
    (tmp_path / "CNKI").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    attempts = {"n": 0}

    def fake_browser_runner(channel: str, items: list[dict]):
        attempts["n"] += 1
        if attempts["n"] == 1:
            state.set_channel_blocked_human("cnki", "cnki_puzzle_captcha", "https://bar.cnki.net/verify")
            return {
                "downloaded": 0,
                "stop_kind": "blocked_human",
                "reason": "cnki_puzzle_captcha",
                "tab_url": "https://bar.cnki.net/verify",
            }
        state.mark_downloaded(1, "cnki", "CNKI/p1.pdf", "h1", 6, "ok")
        return {"downloaded": 1, "stop_kind": "done"}

    def fake_sleep(_sec: float):
        # On first poll while paused, confirm blocked.json exists and send resume signal
        assert (tmp_path / ".cache" / "blocked.json").exists()
        write_resume_signal(tmp_path, note="user_solved_puzzle")

    sched = DualTrackScheduler(
        workspace=tmp_path,
        papers=papers,
        state=state,
        emitter=emitter,
        http_runner=lambda ch, items: {"downloaded": 0, "stop_kind": "done"},
        browser_runner=fake_browser_runner,
        no_wait=True,
        interactive=False,
        keep_alive_on_block=True,
        sleep_fn=fake_sleep,
    )
    assert sched.run() == EXIT_OK
    assert attempts["n"] == 2
    assert not (tmp_path / ".cache" / "blocked.json").exists()
    assert not (tmp_path / ".cache" / "resume_signal.json").exists()


def test_scheduler_isolates_single_channel_exception_and_continues_other_channels(tmp_path: Path):
    """Bug-1: An unexpected exception in one browser channel must NOT abort remaining channels."""
    papers = [
        {
            "index": 1,
            "title": "TF Crashing Paper",
            "authors": "Wei Zhang",
            "doi": "10.1080/00207543.2024.0001",
            "folder": "IJPR",
            "filename": "p1.pdf",
            "publisher": "tf",
            "lang": "en",
        },
        {
            "index": 2,
            "title": "Wiley Healthy Paper",
            "authors": "Ming Li",
            "doi": "10.1002/nav.22100",
            "folder": "NRL",
            "filename": "p2.pdf",
            "publisher": "wiley",
            "lang": "en",
        },
    ]
    (tmp_path / "IJPR").mkdir()
    (tmp_path / "NRL").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)

    def flaky_browser(channel: str, items: list[dict]):
        if channel == "tf":
            raise RuntimeError("Page.evaluate: Execution context was destroyed")
        if channel == "wiley":
            state.mark_downloaded(2, "wiley", "NRL/p2.pdf", "h2", 10, "ok")
            return {"downloaded": 1, "stop_kind": "done"}
        return {"downloaded": 0, "stop_kind": "done"}

    sched = DualTrackScheduler(
        workspace=tmp_path,
        papers=papers,
        state=state,
        emitter=emitter,
        http_runner=lambda ch, items: {"downloaded": 0, "stop_kind": "done"},
        browser_runner=flaky_browser,
        no_wait=True,
        interactive=False,
    )
    code = sched.run()
    assert code == EXIT_OK
    assert state.get_paper_state(2)["status"] == "downloaded"



