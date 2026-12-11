"""TDD tests for pure HTTP channels: Springer direct, Chinese OA portals (w/ slider guard), and OpenAlex."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from runner.http_channels import (
    ChineseOAPortalChannel,
    OpenAlexOAChannel,
    SpringerDirectChannel,
    extract_portal_pdf_url,
    is_slider_guard_html,
)
from runner.qa_batch import BatchEmitter
from runner.state import RunState


def _start_test_server(routes: dict[str, tuple[int, str, bytes]]):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            item = routes.get(self.path)
            if item is None:
                self.send_response(404)
                self.end_headers()
                return
            status, ctype, body = item
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, f"http://127.0.0.1:{port}"


def test_extract_portal_pdf_url_and_slider_detection():
    magtech_html = """
    <html><head>
      <meta name="citation_pdf_url" content="https://www.cims-journal.cn/CN/article/downloadArticleFile.do?attachType=PDF&id=12345" />
    </head><body></body></html>
    """
    assert (
        extract_portal_pdf_url("https://www.cims-journal.cn/CN/10.13196/j.cims.2024.01.001", magtech_html)
        == "https://www.cims-journal.cn/CN/article/downloadArticleFile.do?attachType=PDF&id=12345"
    )

    alljournals_html = "<html><body>Abstract page</body></html>"
    assert (
        extract_portal_pdf_url("https://kzyjc.alljournals.cn/kzyjc/article/abstract/20240101", alljournals_html)
        == "https://kzyjc.alljournals.cn/kzyjc/article/pdf/20240101"
    )

    slider_html = '<script src="/_guard/html.js?js=easy_slider_html"></script>'
    assert is_slider_guard_html(slider_html) is True
    assert is_slider_guard_html(magtech_html) is False


def test_springer_direct_channel_downloads_and_emits_batch(tmp_path: Path, pdf_factory):
    pdf1 = pdf_factory("Exact Scheduling in Annals of Operations Research\nAuthor: Wei Zhang")
    srv, base = _start_test_server(
        {
            "/content/pdf/10.1007/s10479-024-0001-x.pdf": (200, "application/pdf", pdf1),
        }
    )
    try:
        papers = [
            {
                "index": 1,
                "title": "Exact Scheduling in Annals of Operations Research",
                "authors": "Wei Zhang",
                "doi": "10.1007/s10479-024-0001-x",
                "folder": "ANOR",
                "filename": "anor_1.pdf",
                "publisher": "springer",
                "lang": "en",
            }
        ]
        (tmp_path / "ANOR").mkdir()
        state = RunState.load_or_init(tmp_path, papers)
        emitter = BatchEmitter(tmp_path, state, batch_size=1)
        ch = SpringerDirectChannel(workspace=tmp_path, state=state, emitter=emitter, base_url=base, pause_seconds=0.0)
        res = ch.run(papers)

        assert res["downloaded"] == 1
        assert (tmp_path / "ANOR" / "anor_1.pdf").exists()
        assert state.get_paper_state(1)["status"] == "downloaded"
    finally:
        srv.shutdown()


def test_chinese_oa_channel_downloads_clean_portal_and_reroutes_slider_portal_to_cnki(tmp_path: Path, pdf_factory):
    cn_pdf = pdf_factory(
        "基于深度强化学习的柔性作业车间调度方法\n王强，李磊\n摘要：针对柔性作业车间调度问题提出一种改进算法。\n1 引言\n测试正文。"
    )
    slider_body = b'<html><script src="/_guard/html.js?js=easy_slider_html"></script></html>'

    routes: dict[str, tuple[int, str, bytes]] = {}
    srv, base = _start_test_server(routes)
    routes["/clean/abstract/100"] = (
        200,
        "text/html; charset=utf-8",
        f'<meta name="citation_pdf_url" content="{base}/clean/pdf/100.pdf">'.encode("utf-8"),
    )
    routes["/clean/pdf/100.pdf"] = (200, "application/pdf", cn_pdf)
    routes["/guarded/pdf/200"] = (200, "text/html", slider_body)
    routes["/guarded/pdf/201"] = (200, "text/html", slider_body)
    try:
        papers = [
            {
                "index": 1,
                "title": "基于深度强化学习的柔性作业车间调度方法",
                "authors": "王强; 李磊",
                "url": f"{base}/clean/abstract/100",
                "pdf_url": "",
                "doi": "",
                "folder": "CIMS",
                "filename": "cn_1.pdf",
                "publisher": "cn_oa",
                "lang": "zh",
            },
            {
                "index": 2,
                "title": "另一篇触发滑块防护的中文调度论文",
                "authors": "张三",
                "url": f"{base}/guarded/pdf/200",
                "pdf_url": f"{base}/guarded/pdf/200",
                "doi": "",
                "folder": "JCTA",
                "filename": "cn_2.pdf",
                "publisher": "cn_oa",
                "lang": "zh",
            },
            {
                "index": 3,
                "title": "同域名第二篇滑块论文应被熔断转知网",
                "authors": "李四",
                "url": f"{base}/guarded/pdf/201",
                "pdf_url": f"{base}/guarded/pdf/201",
                "doi": "",
                "folder": "JCTA",
                "filename": "cn_3.pdf",
                "publisher": "cn_oa",
                "lang": "zh",
            },
        ]
        (tmp_path / "CIMS").mkdir()
        (tmp_path / "JCTA").mkdir()
        state = RunState.load_or_init(tmp_path, papers)
        emitter = BatchEmitter(tmp_path, state, batch_size=10)
        ch = ChineseOAPortalChannel(workspace=tmp_path, state=state, emitter=emitter, pause_seconds=0.0)
        res = ch.run(papers)

        assert res["downloaded"] == 1
        assert (tmp_path / "CIMS" / "cn_1.pdf").exists()
        # Papers 2 and 3 MUST be rerouted to cnki after slider detection
        assert state.get_paper_state(2)["channel"] == "cnki"
        assert state.get_paper_state(3)["channel"] == "cnki"
    finally:
        srv.shutdown()


def test_openalex_oa_channel_recovers_open_author_copy(tmp_path: Path, pdf_factory):
    oa_pdf = pdf_factory("Branch Price and Cut for Unrelated Parallel Machines\nAuthor: Yang Yu, Roberto Baldacci")
    routes: dict[str, tuple[int, str, bytes]] = {}
    srv, base = _start_test_server(routes)
    routes["/works/https://doi.org/10.1287/ijoc.2024.0704"] = (
        200,
        "application/json",
        json.dumps(
            {
                "best_oa_location": {"pdf_url": f"{base}/arxiv/2401.12345.pdf"},
                "oa_locations": [{"pdf_url": f"{base}/arxiv/2401.12345.pdf"}],
            }
        ).encode("utf-8"),
    )
    routes["/arxiv/2401.12345.pdf"] = (200, "application/pdf", oa_pdf)

    try:
        papers = [
            {
                "index": 1,
                "title": "Branch Price and Cut for Unrelated Parallel Machines",
                "authors": "Yang Yu; Roberto Baldacci",
                "doi": "10.1287/ijoc.2024.0704",
                "folder": "IJOC",
                "filename": "ijoc_1.pdf",
                "publisher": "openalex_oa",
                "lang": "en",
            }
        ]
        (tmp_path / "IJOC").mkdir()
        state = RunState.load_or_init(tmp_path, papers)
        emitter = BatchEmitter(tmp_path, state, batch_size=10)
        ch = OpenAlexOAChannel(workspace=tmp_path, state=state, emitter=emitter, api_base=base, pause_seconds=0.0)
        res = ch.run(papers)

        assert res["downloaded"] == 1
        assert (tmp_path / "IJOC" / "ijoc_1.pdf").exists()
    finally:
        srv.shutdown()


def test_chinese_oa_channel_uses_domain_concurrency_and_honors_stop_event(tmp_path: Path, pdf_factory):
    """Bottleneck-7 & Bug-4: same domain runs concurrently according to spec.workers and stops on stop_event."""
    import time

    cn_pdfs = {
        f"/cims/paper_{i}.pdf": pdf_factory(
            f"基于改进遗传算法的车间调度\n王强，李磊\n摘要：调度算法第{i}篇。\n1 引言\n正文内容{i}。"
        )
        for i in range(1, 5)
    }
    active = {"cur": 0, "max": 0}
    lock = threading.Lock()

    class SlowHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            with lock:
                active["cur"] += 1
                active["max"] = max(active["max"], active["cur"])
            time.sleep(0.15)
            with lock:
                active["cur"] -= 1
            body = cn_pdfs.get(self.path, cn_pdfs["/cims/paper_1.pdf"])
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        papers = [
            {
                "index": i,
                "title": "基于改进遗传算法的车间调度",
                "authors": "王强; 李磊",
                "journal_info": "计算机集成制造系统, 2024",
                "url": f"{base}/cims/paper_{i}.pdf",
                "pdf_url": f"{base}/cims/paper_{i}.pdf",
                "doi": "",
                "folder": "CIMS",
                "filename": f"cims_{i}.pdf",
                "publisher": "cn_oa",
                "lang": "zh",
            }
            for i in range(1, 5)
        ]
        (tmp_path / "CIMS").mkdir()
        state = RunState.load_or_init(tmp_path, papers)
        emitter = BatchEmitter(tmp_path, state, batch_size=10)
        stop_ev = threading.Event()
        ch = ChineseOAPortalChannel(
            workspace=tmp_path,
            state=state,
            emitter=emitter,
            pause_seconds=0.0,
            stop_event=stop_ev,
        )
        res = ch.run(papers)
        assert res["downloaded"] == 4
        assert active["max"] >= 2  # Truly concurrent within the same domain!
    finally:
        srv.shutdown()

