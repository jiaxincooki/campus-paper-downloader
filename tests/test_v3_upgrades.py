"""TDD tests for v3 upgrades: Hungarian bipartite ZIP matching & multi-repo legal OA waterfall."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import campus_dl
from runner.browser import BrowserFetchResult
from runner.browser_channels import run_elsevier_batch
from runner.http_channels import OpenAlexOAChannel
from runner.qa_batch import BatchEmitter
from runner.state import RunState


def test_hungarian_zip_matching_prevents_same_author_swap(tmp_path: Path, pdf_factory, zip_factory):
    """Regression for real-world Ali Ekici EJOR 2023 vs CAIE 2022 swap inside one Elsevier ZIP."""
    papers = [
        {
            "index": 134,
            "title": "A large neighborhood search algorithm and lower bounds for the variable-sized bin packing problem with conflicts",
            "authors": "Ali Ekici",
            "doi": "10.1016/j.ejor.2022.12.001",
            "folder": "05_test",
            "filename": "2023_EJOR_ekici.pdf",
            "publisher": "elsevier",
            "lang": "en",
        },
        {
            "index": 135,
            "title": "Variable-sized bin packing problem with conflicts and item fragmentation",
            "authors": "Ali Ekici",
            "doi": "10.1016/j.caie.2021.107844",
            "folder": "05_test",
            "filename": "2022_CAIE_ekici.pdf",
            "publisher": "elsevier",
            "lang": "en",
        },
    ]
    # PDF 134 mentions "item fragmentation" in Related Work on page 2, which previously fooled greedy matching!
    pdf_134 = pdf_factory(
        "European Journal of Operational Research 308 (2023) 1007-1020\n"
        "A large neighborhood search algorithm and lower bounds for the variable-sized bin packing problem with conflicts\n"
        "Ali Ekici\n"
        "DOI: 10.1016/j.ejor.2022.12.001\n"
        "Related work: Variable-sized bin packing problem with conflicts and item fragmentation was studied earlier."
    )
    pdf_135 = pdf_factory(
        "Computers & Industrial Engineering 163 (2022) 107844\n"
        "Variable-sized bin packing problem with conflicts and item fragmentation\n"
        "Ali Ekici\n"
        "DOI: 10.1016/j.caie.2021.107844\n"
        "Abstract: We study variable-sized bin packing problem with conflicts and item fragmentation."
    )
    # Deliberately omit PII from zip entry names so content + Hungarian matching must disambiguate
    zbytes = zip_factory([("article_a.pdf", pdf_134), ("article_b.pdf", pdf_135)])

    matches = campus_dl.PDFVerifier.match_zip_entries_optimal(
        entries=[("article_a.pdf", pdf_134), ("article_b.pdf", pdf_135)],
        candidate_indices=[134, 135],
        papers_by_idx={p["index"]: p for p in papers},
        idx_by_pii={},
    )
    by_idx = {paper["index"]: pdf_bytes for paper, pdf_bytes, _, _ in matches}
    assert set(by_idx.keys()) == {134, 135}
    assert by_idx[134] == pdf_134
    assert by_idx[135] == pdf_135

    # Also verify run_elsevier_batch uses optimal matching end-to-end
    (tmp_path / "05_test").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)

    class FakeBrowser:
        def ensure_tab(self, *a, **kw):
            pass

        def bring_to_front(self, *a, **kw):
            pass

        def open_challenge_page(self, *a, **kw):
            pass

        def fetch_chunked(self, key, url, method="GET", headers=None, body=None, timeout_ms=25000):
            if "/pdf-token" in url:
                return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=b'{"token":"TK"}')
            return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=zbytes)

    res = run_elsevier_batch(
        browser=FakeBrowser(),
        papers=papers,
        pii_map={
            "10.1016/j.ejor.2022.12.001": "S0377221722009991",
            "10.1016/j.caie.2021.107844": "S0360835221009992",
        },
        workspace=tmp_path,
        state=state,
        emitter=emitter,
        pause_seconds=0.0,
    )
    assert res["downloaded"] == 2
    assert (tmp_path / "05_test" / "2023_EJOR_ekici.pdf").read_bytes() == pdf_134
    assert (tmp_path / "05_test" / "2022_CAIE_ekici.pdf").read_bytes() == pdf_135


def test_oa_channel_falls_back_to_optimization_online_and_hal_when_openalex_429(tmp_path: Path, pdf_factory):
    """When OpenAlex returns 429, OA channel recovers verified preprints from Optimization-Online and HAL."""
    pdf_oo = pdf_factory(
        "Column Elimination: An Iterative Approach to Solving Arc-Flow Formulations\n"
        "Anthony Karahalios, Willem-Jan van Hoeve\n"
        "Abstract: We present column elimination for arc-flow formulations."
    )
    pdf_hal = pdf_factory(
        "Bin Packing Problem with Time Lags\n"
        "Orlando Rivera Letelier, Francois Clautiaux, Ruslan Sadykov\n"
        "Abstract: We solve the bin packing problem with time lags via branch-price-and-cut."
    )

    server_base = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            base = server_base["url"]
            if self.path.startswith("/works/"):
                self.send_response(429)
                self.end_headers()
                return
            if self.path.startswith("/opt-online/wp-json/wp/v2/posts"):
                if "elimination" in self.path.lower():
                    payload = json.dumps(
                        [
                            {
                                "title": {"rendered": "Column Elimination: An Iterative Approach to Solving Arc-Flow Formulations"},
                                "content": {"rendered": f'<a href="{base}/files/col_elim.pdf">PDF</a>'},
                            }
                        ]
                    ).encode("utf-8")
                else:
                    payload = b"[]"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload)
                return
            if self.path.startswith("/hal/search/"):
                if "lags" in self.path.lower():
                    payload = json.dumps(
                        {
                            "response": {
                                "docs": [
                                    {
                                        "title_s": ["Bin Packing Problem with Time Lags"],
                                        "fileMain_s": f"{base}/files/time_lags.pdf",
                                    }
                                ]
                            }
                        }
                    ).encode("utf-8")
                else:
                    payload = json.dumps({"response": {"docs": []}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload)
                return
            if self.path == "/files/col_elim.pdf":
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.end_headers()
                self.wfile.write(pdf_oo)
                return
            if self.path == "/files/time_lags.pdf":
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.end_headers()
                self.wfile.write(pdf_hal)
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
                "title": "Column Elimination: An Iterative Approach to Solving Arc-Flow Formulations",
                "authors": "Anthony Karahalios; Willem-Jan Van Hoeve",
                "doi": "10.1287/opre.2024.1404",
                "folder": "OR",
                "filename": "p1.pdf",
                "publisher": "openalex_oa",
            },
            {
                "index": 2,
                "title": "Bin Packing Problem with Time Lags",
                "authors": "Orlando Rivera Letelier; François Clautiaux; Ruslan Sadykov",
                "doi": "10.1287/ijoc.2022.1165",
                "folder": "IJOC",
                "filename": "p2.pdf",
                "publisher": "openalex_oa",
            },
        ]
        (tmp_path / "OR").mkdir()
        (tmp_path / "IJOC").mkdir()
        state = RunState.load_or_init(tmp_path, papers)
        emitter = BatchEmitter(tmp_path, state, batch_size=10)
        ch = OpenAlexOAChannel(
            workspace=tmp_path,
            state=state,
            emitter=emitter,
            api_base=server_base["url"],
            opt_online_base=f"{server_base['url']}/opt-online",
            hal_base=f"{server_base['url']}/hal",
            arxiv_base="",
            enable_extra_repos=True,
            pause_seconds=0.0,
        )
        res = ch.run(papers)
        assert res["downloaded"] == 2
        assert res["unavailable"] == 0
        assert (tmp_path / "OR" / "p1.pdf").read_bytes() == pdf_oo
        assert (tmp_path / "IJOC" / "p2.pdf").read_bytes() == pdf_hal
    finally:
        srv.shutdown()


def test_tf_single_paper_403_reroutes_to_oa_and_continues_queue(tmp_path: Path, pdf_factory):
    """A single non-Cloudflare 403 paywall paper after a live download must NOT abort the rest of the T&F queue."""
    from runner.browser_channels import run_tf_batch

    pdf1 = pdf_factory("Three Dimensional Bin Packing Heuristic\nAuthor: Alice Smith")
    pdf3 = pdf_factory("Container Loading Exact Method\nAuthor: Carol Lee")
    papers = [
        {"index": 1, "title": "Three Dimensional Bin Packing Heuristic", "authors": "Alice Smith", "doi": "10.1080/a.1", "folder": "TF", "filename": "p1.pdf", "publisher": "tf"},
        {"index": 2, "title": "Paywalled Legacy JORS Article", "authors": "Bob Chen", "doi": "10.1057/s41274-017-0186-7", "folder": "TF", "filename": "p2.pdf", "publisher": "tf"},
        {"index": 3, "title": "Container Loading Exact Method", "authors": "Carol Lee", "doi": "10.1080/a.3", "folder": "TF", "filename": "p3.pdf", "publisher": "tf"},
    ]
    (tmp_path / "TF").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)

    class FakeBrowser:
        def ensure_tab(self, *a, **kw):
            pass

        def bring_to_front(self, *a, **kw):
            pass

        def open_challenge_page(self, *a, **kw):
            raise AssertionError("Should not escalate single-article paywall 403 as Cloudflare challenge")

        def fetch_chunked(self, key, url, method="GET", headers=None, body=None, timeout_ms=25000):
            if "a.1" in url:
                return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=pdf1)
            if "s41274" in url:
                return BrowserFetchResult(ok=False, status=403, url=url, text_preview="<html><body>Purchase access to this article</body></html>")
            return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=pdf3)

    res = run_tf_batch(FakeBrowser(), papers, tmp_path, state, emitter, pause_seconds=0.0)
    assert res["stop_kind"] == "done"
    assert res["downloaded"] == 2
    assert res["rerouted_oa"] == 1
    assert state.get_paper_state(2)["channel"] == "openalex_oa"


def test_wiley_status_zero_retries_once_and_preserves_error(tmp_path: Path, pdf_factory):
    from runner.browser_channels import run_wiley_batch

    pdf1 = pdf_factory("Wiley 3D Container Loading Review\nAuthor: Xiaozhou Zhao")
    papers = [
        {"index": 1, "title": "Wiley 3D Container Loading Review", "authors": "Xiaozhou Zhao", "doi": "10.1111/itor.1", "folder": "W", "filename": "w1.pdf", "publisher": "wiley"},
        {"index": 2, "title": "Wiley Persistent Network Failure", "authors": "John Doe", "doi": "10.1111/itor.2", "folder": "W", "filename": "w2.pdf", "publisher": "wiley"},
    ]
    (tmp_path / "W").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    attempts = {"itor.1": 0, "itor.2": 0}

    class FakeBrowser:
        def ensure_tab(self, *a, **kw):
            pass

        def fetch_chunked(self, key, url, method="GET", headers=None, body=None, timeout_ms=25000):
            if "itor.1" in url:
                attempts["itor.1"] += 1
                if attempts["itor.1"] == 1:
                    return BrowserFetchResult(ok=False, status=0, url=url, error="TypeError: Failed to fetch")
                return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=pdf1)
            attempts["itor.2"] += 1
            return BrowserFetchResult(ok=False, status=0, url=url, error="TypeError: CORS redirect blocked")

    res = run_wiley_batch(FakeBrowser(), papers, tmp_path, state, emitter, pause_seconds=0.0)
    assert res["downloaded"] == 1
    assert attempts["itor.1"] == 2
    assert attempts["itor.2"] == 2
    assert "CORS redirect blocked" in state.get_paper_state(2)["last_error"]


def test_scheduler_detaches_on_turnstile_after_finishing_other_ready_browser_channels(tmp_path: Path):
    from runner.config import EXIT_BLOCKED_HUMAN
    from runner.scheduler import DualTrackScheduler

    papers = [
        {"index": 1, "title": "TF Paper", "authors": "A", "doi": "10.1080/1", "folder": "TF", "filename": "t1.pdf", "publisher": "tf"},
        {"index": 2, "title": "Wiley Paper", "authors": "B", "doi": "10.1111/itor.2", "folder": "W", "filename": "w2.pdf", "publisher": "wiley"},
    ]
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    ran = []

    def browser_runner(channel, items):
        ran.append(channel)
        if channel == "tf":
            state.set_channel_blocked_human("tf", "tf_challenge_http_403", "https://www.tandfonline.com/doi/full/10.1080/1")
            return {"downloaded": 0, "stop_kind": "blocked_human", "reason": "tf_challenge_http_403", "tab_url": "https://www.tandfonline.com/doi/full/10.1080/1", "detach_cdp": True}
        state.mark_downloaded(2, "wiley", "W/w2.pdf", "abc", 10, "ok")
        return {"downloaded": 1, "stop_kind": "done"}

    sched = DualTrackScheduler(
        workspace=tmp_path,
        papers=papers,
        state=state,
        emitter=emitter,
        http_runner=lambda ch, items: {"downloaded": 0, "stop_kind": "done"},
        browser_runner=browser_runner,
        keep_alive_on_block=True,
    )
    rc = sched.run()
    assert rc == EXIT_BLOCKED_HUMAN
    assert ran == ["tf", "wiley"]
    assert state.get_paper_state(2)["status"] == "downloaded"

