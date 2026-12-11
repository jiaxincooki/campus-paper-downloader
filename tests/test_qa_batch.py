"""TDD tests for streaming 10-paper QA batch emitter, thumbnails, quarantine, and early-stop."""

from __future__ import annotations

from pathlib import Path

from runner.qa_batch import (
    BatchEmitter,
    apply_qa_verdict,
    get_next_unreviewed_batch,
    has_qa_stop_signal,
)
from runner.state import RunState


def _make_papers(n: int) -> list[dict]:
    return [
        {
            "index": i,
            "title": f"Flexible Job Shop Scheduling Benchmark Study {i}",
            "authors": f"Wei Zhang{i}; Ming Li",
            "journal_info": "EJOR, 2024",
            "doi": f"10.1016/j.ejor.2024.{i:04d}",
            "folder": "EJOR",
            "filename": f"p{i:02d}.pdf",
            "publisher": "elsevier",
            "lang": "en",
        }
        for i in range(1, n + 1)
    ]


def test_batch_emitter_flushes_every_10_papers_and_flushes_tail(tmp_path: Path, pdf_factory):
    papers = _make_papers(12)
    (tmp_path / "EJOR").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(workspace=tmp_path, state=state, batch_size=10)

    emitted_ids: list[int] = []
    for p in papers:
        idx = p["index"]
        data = pdf_factory(f"{p['title']}\nAuthors: {p['authors']}\nAbstract: Study {idx}.")
        dest = tmp_path / "EJOR" / p["filename"]
        dest.write_bytes(data)
        bid = emitter.record_landed(
            paper=p,
            pdf_path=dest,
            pdf_bytes=data,
            pages=5,
            verify_ok=True,
            verify_msg="ok(kw=6/6,auth=2/2)",
        )
        if bid is not None:
            emitted_ids.append(bid)

    assert emitted_ids == [1]  # Exactly emitted once at #10
    tail_id = emitter.flush_tail()
    assert tail_id == 2  # Remaining 2 papers flushed as batch #2

    nxt = get_next_unreviewed_batch(tmp_path)
    assert nxt["status"] == "ready"
    assert nxt["batch"]["batch_id"] == 1
    assert len(nxt["batch"]["items"]) == 10


def test_batch_emitter_flags_sha256_duplicate_and_renders_scanned_thumbnail(tmp_path: Path, pdf_factory):
    papers = [
        {
            "index": 1,
            "title": "Flexible Job Shop Scheduling Alpha",
            "authors": "Wei Zhang",
            "journal_info": "EJOR, 2024",
            "doi": "10.1016/j.ejor.2024.0001",
            "folder": "EJOR",
            "filename": "p1.pdf",
            "publisher": "elsevier",
            "lang": "en",
        },
        {
            "index": 2,
            "title": "Flexible Job Shop Scheduling Beta",
            "authors": "Ming Li",
            "journal_info": "EJOR, 2024",
            "doi": "10.1016/j.ejor.2024.0002",
            "folder": "EJOR",
            "filename": "p2.pdf",
            "publisher": "elsevier",
            "lang": "en",
        },
        {
            "index": 3,
            "title": "基于调度长路径的复杂产品综合调度算法",
            "authors": "谢志强; 张磊",
            "journal_info": "计算机科学, 2010",
            "doi": "",
            "folder": "CNKI",
            "filename": "p3.pdf",
            "publisher": "cnki",
            "lang": "zh",
        },
    ]
    (tmp_path / "EJOR").mkdir()
    (tmp_path / "CNKI").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(workspace=tmp_path, state=state, batch_size=3)

    same_bytes = pdf_factory("Flexible Job Shop Scheduling Alpha\nAuthor: Wei Zhang")
    (tmp_path / "EJOR" / "p1.pdf").write_bytes(same_bytes)
    (tmp_path / "EJOR" / "p2.pdf").write_bytes(same_bytes)  # Duplicate SHA-256!

    scanned_bytes = pdf_factory("", extra_pages=4, scanned_empty=True)
    (tmp_path / "CNKI" / "p3.pdf").write_bytes(scanned_bytes)

    emitter.record_landed(papers[0], tmp_path / "EJOR" / "p1.pdf", same_bytes, 5, True, "ok")
    emitter.record_landed(papers[1], tmp_path / "EJOR" / "p2.pdf", same_bytes, 5, True, "ok")
    bid = emitter.record_landed(
        papers[2],
        tmp_path / "CNKI" / "p3.pdf",
        scanned_bytes,
        5,
        False,
        "mismatch(cjk_no_text_needs_pymupdf_or_visual)",
    )
    assert bid == 1

    batch = get_next_unreviewed_batch(tmp_path)["batch"]
    by_idx = {it["index"]: it for it in batch["items"]}
    assert by_idx[1]["duplicate_of_index"] is None
    assert by_idx[2]["duplicate_of_index"] == 1
    assert by_idx[2]["needs_visual"] is True
    assert by_idx[3]["needs_visual"] is True
    thumb = Path(by_idx[3]["thumbnail_path"])
    assert thumb.exists() and thumb.suffix == ".png" and thumb.stat().st_size > 100


def test_apply_qa_verdict_quarantines_failed_and_raises_early_stop_at_two_failures(tmp_path: Path, pdf_factory):
    papers = _make_papers(3)
    (tmp_path / "EJOR").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(workspace=tmp_path, state=state, batch_size=3)

    for p in papers:
        data = pdf_factory(f"{p['title']}\nAuthors: {p['authors']}")
        dest = tmp_path / "EJOR" / p["filename"]
        dest.write_bytes(data)
        state.mark_downloaded(p["index"], "elsevier", f"EJOR/{p['filename']}", f"hash_{p['index']}", 5, "ok")
        emitter.record_landed(p, dest, data, 5, True, "ok")

    res = apply_qa_verdict(
        workspace=tmp_path,
        batch_id=1,
        passed_indices=[1],
        failed_items=[
            {"index": 2, "reason": "wrong_article_title"},
            {"index": 3, "reason": "duplicate_content"},
        ],
        state=state,
    )

    assert res["early_stop_triggered"] is True
    assert has_qa_stop_signal(tmp_path) is True
    assert (tmp_path / "EJOR" / "p01.pdf").exists()
    assert not (tmp_path / "EJOR" / "p02.pdf").exists()
    assert not (tmp_path / "EJOR" / "p03.pdf").exists()
    assert (tmp_path / ".cache" / "quarantine" / "p02.pdf").exists()
    assert (tmp_path / ".cache" / "quarantine" / "p03.pdf").exists()
    assert state.get_paper_state(1)["qa_status"] == "passed"
    assert state.get_paper_state(2)["status"] == "qa_failed"
    assert state.get_paper_state(3)["status"] == "qa_failed"
    # Batch #1 is now reviewed, so qa-next reports no pending batches
    assert get_next_unreviewed_batch(tmp_path)["status"] == "waiting"


def test_backfill_unemitted_pending_recovers_orphan_pdfs_into_qa_batches(tmp_path: Path, pdf_factory):
    """Bug-4: Orphan PDFs on disk with qa_status='pending' not in any batch get backfilled on restart."""
    papers = _make_papers(3)
    (tmp_path / "EJOR").mkdir()
    state = RunState.load_or_init(tmp_path, papers)

    # Paper 1 was already emitted in batch 1; Papers 2 & 3 landed on disk but missed batch emission
    em1 = BatchEmitter(workspace=tmp_path, state=state, batch_size=1)
    for p in papers:
        data = pdf_factory(f"{p['title']}\nAuthors: {p['authors']}")
        dest = tmp_path / "EJOR" / p["filename"]
        dest.write_bytes(data)
        state.mark_downloaded(p["index"], "elsevier", f"EJOR/{p['filename']}", f"h{p['index']}", 5, "ok")
        if p["index"] == 1:
            em1.record_landed(p, dest, data, 5, True, "ok")

    # Restarted engine creates a fresh BatchEmitter and calls backfill_unemitted_pending()
    em2 = BatchEmitter(workspace=tmp_path, state=state, batch_size=10)
    recovered = em2.backfill_unemitted_pending(papers)
    em2.flush_tail()

    assert recovered == 2
    b2 = tmp_path / ".cache" / "qa_batches" / "batch_002.json"
    assert b2.exists()
    import json

    b2_data = json.loads(b2.read_text(encoding="utf-8"))
    assert sorted(it["index"] for it in b2_data["items"]) == [2, 3]

