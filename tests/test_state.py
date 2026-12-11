"""TDD tests for thread-safe RunState persistence, reconciliation, and cooldown tracking."""

from __future__ import annotations

from pathlib import Path

from runner.state import RunState


def _sample_papers() -> list[dict]:
    return [
        {
            "index": 1,
            "title": "Paper One",
            "authors": "Wei Zhang",
            "doi": "10.1016/j.ejor.2024.0001",
            "folder": "EJOR",
            "filename": "p1.pdf",
            "publisher": "elsevier",
            "lang": "en",
        },
        {
            "index": 2,
            "title": "Paper Two",
            "authors": "Ming Li",
            "doi": "10.1109/TASE.2024.0002",
            "folder": "TASE",
            "filename": "p2.pdf",
            "publisher": "ieee",
            "lang": "en",
        },
        {
            "index": 3,
            "title": "Paper Three",
            "authors": "Fang Wang",
            "doi": "10.1080/00207543.2024.0003",
            "folder": "IJPR",
            "filename": "p3.pdf",
            "publisher": "tf",
            "lang": "en",
        },
    ]


def test_run_state_persists_and_reloads(tmp_path: Path):
    papers = _sample_papers()
    st = RunState.load_or_init(tmp_path, papers)
    st.mark_downloaded(
        index=1,
        channel="elsevier",
        rel_path="EJOR/p1.pdf",
        sha256="abc123",
        pages=14,
        verify_msg="ok(kw=2/2,auth=1/1)",
    )
    st.set_channel_cooling("ieee", seconds=1080, reason="ieee_window_10_reached", now=1000.0)

    reloaded = RunState.load_or_init(tmp_path, papers)
    assert reloaded.get_paper_state(1)["status"] == "downloaded"
    assert reloaded.get_paper_state(1)["sha256"] == "abc123"
    assert not reloaded.channel_is_ready("ieee", now=1500.0)
    assert reloaded.channel_is_ready("ieee", now=2081.0)
    assert reloaded.next_cooling_wake_epoch(now=1500.0) == 2080.0


def test_reconcile_disk_requeues_missing_files_and_recognizes_existing(tmp_path: Path, pdf_factory):
    papers = _sample_papers()
    (tmp_path / "EJOR").mkdir()
    (tmp_path / "TASE").mkdir()
    (tmp_path / "IJPR").mkdir()

    # Paper 1 is on disk even before state tracked it
    (tmp_path / "EJOR" / "p1.pdf").write_bytes(pdf_factory("Paper One\nAuthor: Wei Zhang"))

    st = RunState.load_or_init(tmp_path, papers)
    # Paper 2 was marked downloaded earlier, but file was deleted from disk
    st.mark_downloaded(2, "ieee", "TASE/p2.pdf", "deadbeef", 10, "ok")

    summary = st.reconcile_disk(tmp_path, papers)
    assert summary["adopted_from_disk"] == 1
    assert summary["requeued_missing"] == 1
    assert st.get_paper_state(1)["status"] == "downloaded"
    assert st.get_paper_state(2)["status"] == "pending"
    assert st.pending_by_channel(papers)["ieee"][0]["index"] == 2
    assert st.pending_by_channel(papers)["tf"][0]["index"] == 3


def test_reroute_paper_channel_moves_from_cn_oa_to_cnki(tmp_path: Path):
    papers = [
        {
            "index": 10,
            "title": "基于遗传算法的调度",
            "authors": "张三",
            "doi": "",
            "folder": "CIMS",
            "filename": "p10.pdf",
            "publisher": "cn_oa",
            "lang": "zh",
        }
    ]
    st = RunState.load_or_init(tmp_path, papers)
    assert [p["index"] for p in st.pending_by_channel(papers)["cn_oa"]] == [10]

    st.reroute_paper(10, "cnki", reason="slider_guard_detected")
    assert "cn_oa" not in st.pending_by_channel(papers)
    assert [p["index"] for p in st.pending_by_channel(papers)["cnki"]] == [10]


def test_utc_midnight_pause_blocks_channel_until_next_utc_day(tmp_path: Path):
    papers = _sample_papers()
    st = RunState.load_or_init(tmp_path, papers)
    # 2026-12-12T10:00:00Z = 1797069600
    st.set_channel_utc_paused("elsevier", reason="http_204_daily_quota", now_epoch=1797069600.0)
    assert not st.channel_is_ready("elsevier", now=1797069700.0)
    assert st.get_channel_state("elsevier")["status"] == "paused_until_utc_midnight"
    # Next UTC midnight is 2026-12-13T00:00:00Z = 1797120000
    assert st.channel_is_ready("elsevier", now=1797120001.0)


def test_run_state_concurrent_save_preserves_qa_verdict_and_engine_updates(tmp_path: Path):
    """Simulate engine (Proc A) and qa-verdict (Proc B) writing run_state.json concurrently."""
    papers = _sample_papers()
    proc_engine = RunState.load_or_init(tmp_path, papers)
    proc_engine.mark_downloaded(1, "elsevier", "EJOR/p1.pdf", "sha_1", 10, "ok")
    proc_engine.mark_downloaded(2, "ieee", "TASE/p2.pdf", "sha_2", 12, "ok")

    # Proc B loads state and applies QA verdicts (#1 passed, #2 failed/quarantined)
    proc_qa = RunState.load_or_init(tmp_path, papers)
    proc_qa.mark_qa_result(1, passed=True)
    proc_qa.mark_qa_result(2, passed=False, reason="wrong_article")

    # Proc A (with stale in-memory view of #1 & #2) now downloads #3 and saves
    proc_engine.mark_downloaded(3, "tf", "IJPR/p3.pdf", "sha_3", 15, "ok")

    final = RunState.load_or_init(tmp_path, papers)
    assert final.get_paper_state(1)["qa_status"] == "passed"
    assert final.get_paper_state(2)["status"] == "qa_failed"
    assert final.get_paper_state(2)["qa_status"] == "failed"
    assert final.get_paper_state(3)["status"] == "downloaded"

