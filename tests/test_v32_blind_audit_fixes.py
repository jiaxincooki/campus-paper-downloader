"""TDD tests for v3.2 blind-audit fixes (P0-1, P0-2, P1-1, P1-2, P1-3)."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import campus_dl
from runner.config import EXIT_BLOCKED_HUMAN
from runner.discover import JOURNAL_PRESETS, discover_papers
from runner.http_channels import DirectOAChannel, OpenAlexOAChannel
from runner.manifest import classify_publisher
from runner.qa_batch import BatchEmitter
from runner.scheduler import DualTrackScheduler
from runner.state import RunState


def test_p0_1_pdf_verifier_rejects_same_author_followup_citing_earlier_title(pdf_factory):
    """Regression for Morabit 2023 (Arc Selection) falsely matching Morabit 2021 (Column Selection) via Related Work."""
    expected_2021 = {
        "index": 5,
        "title": "Machine-Learning-Based Column Selection for Column Generation",
        "authors": "Mouad Morabit; Guy Desaulniers; Andrea Lodi",
        "doi": "10.1287/trsc.2021.1045",
    }
    # Follow-up 2023 paper has DIFFERENT title on Page 1 top, but cites the 2021 title verbatim on Page 2!
    followup_2023_pdf = pdf_factory(
        page1_text=(
            "Machine-Learning-Based Arc Selection for Constrained Shortest Path Problems in Column Generation\n"
            "Mouad Morabit, Guy Desaulniers, Andrea Lodi\n"
            "Abstract: We propose a learned arc selector to prune the pricing network graph."
        ),
        extra_pages=3,
        body_text=(
            "In our previous work, Machine-Learning-Based Column Selection for Column Generation "
            "(Morabit, Desaulniers, and Lodi, 2021), we selected columns in the restricted master problem."
        ),
    )
    ok, pages, msg = campus_dl.PDFVerifier.verify_bytes(followup_2023_pdf, expected_2021)
    assert ok is False, f"Follow-up paper citing 2021 title on page 2 must NOT pass! Got: {msg}"

    # Meanwhile the genuine 2021 paper passes cleanly!
    genuine_2021_pdf = pdf_factory(
        page1_text=(
            "Machine-Learning-Based Column Selection for Column Generation\n"
            "Mouad Morabit, Guy Desaulniers, Andrea Lodi\n"
            "Abstract: We select columns generated during pricing using a learned bipartite GNN."
        ),
        extra_pages=3,
    )
    ok2, _, msg2 = campus_dl.PDFVerifier.verify_bytes(genuine_2021_pdf, expected_2021)
    assert ok2 is True, f"Genuine 2021 paper should pass! Got: {msg2}"


def test_p0_1_bidirectional_title_overlap_and_presave_sha256_dedup(tmp_path: Path, pdf_factory):
    # Bidirectional overlap must reject sibling paper with conflicting key nouns
    ov = OpenAlexOAChannel._title_overlap(
        "Machine-Learning-Based Column Selection for Column Generation",
        "Machine-Learning-Based Arc Selection for Constrained Shortest Path Problems in Column Generation",
    )
    assert ov < 0.72, f"Conflicting sibling paper overlap should be < 0.72, got {ov}"

    # Pre-save SHA-256 dedup: if paper #12 already landed with identical PDF bytes, paper #5 MUST be rejected!
    dup_pdf = pdf_factory(
        "Machine-Learning-Based Column Selection for Column Generation\n"
        "Mouad Morabit, Guy Desaulniers, Andrea Lodi\n"
        "Abstract: Exact same bytes."
    )

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.end_headers()
            self.wfile.write(dup_pdf)

        def log_message(self, fmt, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        papers = [
            {"index": 12, "title": "Machine-Learning-Based Column Selection for Column Generation", "authors": "Mouad Morabit", "folder": "OA", "filename": "p12.pdf", "publisher": "direct_oa", "pdf_url": f"{base}/same.pdf"},
            {"index": 5, "title": "Machine-Learning-Based Column Selection for Column Generation", "authors": "Mouad Morabit", "folder": "OA", "filename": "p5.pdf", "publisher": "direct_oa", "pdf_url": f"{base}/same.pdf"},
        ]
        (tmp_path / "OA").mkdir()
        state = RunState.load_or_init(tmp_path, papers)
        emitter = BatchEmitter(tmp_path, state, batch_size=10)
        ch = DirectOAChannel(workspace=tmp_path, state=state, emitter=emitter, pause_seconds=0.0, workers=1)
        res = ch.run(papers)
        assert res["downloaded"] == 1
        assert (tmp_path / "OA" / "p12.pdf").exists()
        assert not (tmp_path / "OA" / "p5.pdf").exists()
        assert "duplicate_sha256" in state.get_paper_state(5)["last_error"]
    finally:
        srv.shutdown()


def test_p0_2_and_p1_3_discover_retries_429_filters_cd_and_mines_backward_refs(tmp_path: Path):
    assert "or-ml" in JOURNAL_PRESETS
    assert "routing-bpc" in JOURNAL_PRESETS
    assert "0041-1655" in JOURNAL_PRESETS["or-ie"]  # Transportation Science
    assert "2575-1484" in JOURNAL_PRESETS["or-ie"]  # IJOO

    attempts = {"works": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/works?"):
                if "filter=doi%3A" in self.path or "filter=doi:" in self.path:
                    # Batch resolve backward ref + snowball DOIs
                    payload = {
                        "message": {
                            "items": [
                                {
                                    "DOI": "10.1287/trsc.2021.1045",
                                    "title": ["Machine-Learning-Based Column Selection for Column Generation"],
                                    "ISSN": ["0041-1655"],
                                    "issued": {"date-parts": [[2021]]},
                                    "author": [{"given": "Mouad", "family": "Morabit"}],
                                    "container-title": ["Transportation Science"],
                                    "is-referenced-by-count": 88,
                                },
                                {
                                    "DOI": "10.1287/ijoc.2023.0399.cd",
                                    "title": ["Code Companion Dataset"],
                                    "ISSN": ["1091-9856"],
                                    "issued": {"date-parts": [[2026]]},
                                    "author": [{"given": "A", "family": "B"}],
                                },
                            ]
                        }
                    }
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(payload).encode("utf-8"))
                    return
                attempts["works"] += 1
                if attempts["works"] == 1:
                    self.send_response(429)
                    self.send_header("Retry-After", "0")
                    self.end_headers()
                    return
                payload = {
                    "message": {
                        "items": [
                            {
                                "DOI": "10.1016/j.ejor.2022.05.001",
                                "title": ["Learning to Branch in Branch-Price-and-Cut"],
                                "ISSN": ["0377-2217"],
                                "issued": {"date-parts": [[2022]]},
                                "author": [{"given": "Wei", "family": "Zhang"}],
                                "container-title": ["European Journal of Operational Research"],
                                "is-referenced-by-count": 30,
                            }
                        ]
                    }
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode("utf-8"))
                return
            if self.path.startswith("/works/10.1016%2Fj.ejor.2022.05.001") or self.path.startswith("/works/10.1016/j.ejor.2022.05.001"):
                # Seed paper backward references include Morabit 2021 TS!
                payload = {
                    "message": {
                        "reference": [
                            {"DOI": "10.1287/trsc.2021.1045"},
                            {"DOI": "10.1287/ijoc.2023.0399.cd"},
                        ]
                    }
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode("utf-8"))
                return
            if self.path.startswith("/index/coci/"):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"[]")
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, fmt, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        res = discover_papers(
            queries=["branch-price-and-cut"],
            issn_map={"0377-2217": "EJOR", "0041-1655": "TS", "1091-9856": "IJOC"},
            year_from=2016,
            year_to=2026,
            output_dir=tmp_path / "disc",
            snowball_dois=["10.1016/j.ejor.2022.05.001"],
            crossref_base=base,
            opencitations_base=base,
            enable_openalex=False,
            enable_s2_enrich=False,
            pause_seconds=0.0,
        )
        by_doi = {c["doi"]: c for c in res["candidates"]}
        assert attempts["works"] >= 2  # proved 429 retry worked!
        assert "10.1016/j.ejor.2022.05.001" in by_doi
        assert "10.1287/trsc.2021.1045" in by_doi  # caught via backward reference mining!
        assert "10.1287/ijoc.2023.0399.cd" not in by_doi  # .cd auto-filtered!
        assert "failed_requests" in res["stats"]
    finally:
        srv.shutdown()


def test_p1_1_direct_oa_routing_and_unpaywall_plus_oa_pdf_url_passthrough(tmp_path: Path, pdf_factory):
    # Direct pdf_url on non-standard publisher (JMLR / NeurIPS) routes cleanly to direct_oa!
    assert classify_publisher(
        doi="",
        url="https://jmlr.org/papers/v24/21-0449.html",
        pdf_url="https://jmlr.org/papers/volume24/21-0449/21-0449.pdf",
        title="Combinatorial Optimization and Reasoning with Graph Neural Networks",
    ) == "direct_oa"

    pdf_upw = pdf_factory(
        "Unpaywall Recovered INFORMS Article\n"
        "Author: Quentin Cappart\n"
        "Abstract: Hosted on ORBi institutional repository."
    )
    pdf_direct = pdf_factory(
        "Pre-Matched Direct OA PDF Passthrough\n"
        "Author: Andrea Lodi\n"
        "Abstract: Direct oa_pdf_url in manifest."
    )
    server_base = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            base = server_base["url"]
            if self.path.startswith("/works/"):
                self.send_response(429)
                self.end_headers()
                return
            if self.path.startswith("/unpaywall/v2/"):
                payload = {
                    "best_oa_location": {"url_for_pdf": f"{base}/files/orbi.pdf"},
                    "oa_locations": [{"url_for_pdf": f"{base}/files/orbi.pdf"}],
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode("utf-8"))
                return
            if self.path == "/files/orbi.pdf":
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.end_headers()
                self.wfile.write(pdf_upw)
                return
            if self.path == "/files/passthrough.pdf":
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.end_headers()
                self.wfile.write(pdf_direct)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, fmt, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_base["url"] = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        papers = [
            {
                "index": 1,
                "title": "Pre-Matched Direct OA PDF Passthrough",
                "authors": "Andrea Lodi",
                "doi": "10.1287/ijoc.2024.0001",
                "oa_pdf_url": f"{server_base['url']}/files/passthrough.pdf",
                "folder": "IJOC",
                "filename": "p1.pdf",
                "publisher": "openalex_oa",
            },
            {
                "index": 2,
                "title": "Unpaywall Recovered INFORMS Article",
                "authors": "Quentin Cappart",
                "doi": "10.1287/ijoc.2024.0002",
                "folder": "IJOC",
                "filename": "p2.pdf",
                "publisher": "openalex_oa",
            },
        ]
        (tmp_path / "IJOC").mkdir()
        state = RunState.load_or_init(tmp_path, papers)
        emitter = BatchEmitter(tmp_path, state, batch_size=10)
        ch = OpenAlexOAChannel(
            workspace=tmp_path,
            state=state,
            emitter=emitter,
            api_base=server_base["url"],
            unpaywall_base=f"{server_base['url']}/unpaywall",
            opt_online_base="",
            hal_base="",
            arxiv_base="",
            enable_extra_repos=True,
            pause_seconds=0.0,
        )
        res = ch.run(papers)
        assert res["downloaded"] == 2
        assert (tmp_path / "IJOC" / "p1.pdf").read_bytes() == pdf_direct
        assert (tmp_path / "IJOC" / "p2.pdf").read_bytes() == pdf_upw
    finally:
        srv.shutdown()


def test_p1_2_scheduler_lets_http_track_finish_after_browser_blocked_human(tmp_path: Path):
    """When browser hits Cloudflare Turnstile (exit 42), detach Chrome immediately WITHOUT killing pure-HTTP track!"""
    papers = [
        {"index": 1, "title": "TF Paper", "authors": "A", "doi": "10.1080/1", "folder": "TF", "filename": "t1.pdf", "publisher": "tf"},
        {"index": 2, "title": "Slow HTTP OA Paper", "authors": "B", "doi": "10.1007/1", "folder": "SP", "filename": "s2.pdf", "publisher": "springer"},
    ]
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    events = []
    stop_ev = threading.Event()

    def http_runner(channel, items):
        events.append("http_start")
        # Simulate HTTP taking 0.3s while browser blocks at 0.05s
        for _ in range(6):
            if stop_ev.is_set():
                events.append("http_aborted_prematurely")
                return {"downloaded": 0, "stop_kind": "stopped"}
            time.sleep(0.05)
        state.mark_downloaded(2, "springer", "SP/s2.pdf", "hash2", 12, "ok")
        events.append("http_finished")
        return {"downloaded": 1, "stop_kind": "done"}

    def browser_runner(channel, items):
        time.sleep(0.05)
        events.append("browser_blocked")
        state.set_channel_blocked_human("tf", "tf_challenge_http_403", "https://www.tandfonline.com/doi/full/10.1080/1")
        return {"downloaded": 0, "stop_kind": "blocked_human", "reason": "tf_challenge_http_403", "tab_url": "https://www.tandfonline.com/doi/full/10.1080/1", "detach_cdp": True}

    def on_detach():
        events.append("browser_detached")

    sched = DualTrackScheduler(
        workspace=tmp_path,
        papers=papers,
        state=state,
        emitter=emitter,
        http_runner=http_runner,
        browser_runner=browser_runner,
        keep_alive_on_block=True,
        stop_event=stop_ev,
        on_browser_detach=on_detach,
    )
    rc = sched.run()
    assert rc == EXIT_BLOCKED_HUMAN
    assert "http_aborted_prematurely" not in events
    assert "browser_detached" in events
    assert "http_finished" in events
    assert state.get_paper_state(2)["status"] == "downloaded"
