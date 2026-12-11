"""TDD tests for Chrome CDP discovery, 3 MiB chunked transfer, and browser publisher channels."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from runner.browser import (
    BrowserFetchResult,
    chunked_fetch_from_evaluator,
    discover_cdp_endpoint,
)
from runner.browser_channels import (
    run_cnki_batch,
    run_elsevier_batch,
    run_ieee_batch,
    run_informs_probe_or_batch,
    run_tf_batch,
)
from runner.qa_batch import BatchEmitter
from runner.state import RunState


class FakeBrowserClient:
    """In-memory deterministic fake implementing the BrowserClient contract."""

    def __init__(self, handler, downloads_dir: Path | None = None):
        self.handler = handler
        self.downloads_dir = downloads_dir
        self.ensured_tabs: list[tuple[str, str]] = []
        self.foregrounded: list[str] = []
        self.challenge_urls: list[tuple[str, str]] = []
        self.reset_tabs: list[str] = []
        self.cnki_events: list[dict[str, Any]] = []

    def ensure_tab(self, key: str, origin_url: str, background: bool = True) -> None:
        self.ensured_tabs.append((key, origin_url))

    def bring_to_front(self, key: str) -> None:
        self.foregrounded.append(key)

    def open_challenge_page(self, key: str, challenge_url: str) -> None:
        self.challenge_urls.append((key, challenge_url))
        self.foregrounded.append(key)

    def reset_tab_to_origin(self, key: str) -> None:
        self.reset_tabs.append(key)

    def fetch_chunked(
        self,
        key: str,
        url: str,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: str | None = None,
        timeout_ms: int = 25_000,
    ) -> BrowserFetchResult:
        return self.handler(key, url, method, headers or {}, body)

    def cnki_trigger_download(self, tab_key: str, paper: dict[str, Any]) -> dict[str, Any]:
        return self.handler(tab_key, "cnki_trigger", "NAV", {}, paper)


def test_discover_cdp_endpoint_reads_chrome_136_devtools_active_port(tmp_path: Path):
    user_data = tmp_path / "ChromeUserData"
    user_data.mkdir()
    (user_data / "DevToolsActivePort").write_text("54321\n/devtools/browser/abc-def-123\n", encoding="utf-8")

    url = discover_cdp_endpoint(explicit_url="", probe_port=0, user_data_dirs=[user_data])
    assert url == "ws://127.0.0.1:54321/devtools/browser/abc-def-123"


def test_discover_cdp_endpoint_prefers_zero_popup_http_port_over_devtools_active_port(tmp_path: Path):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    user_data = tmp_path / "ChromeUserData"
    user_data.mkdir()
    (user_data / "DevToolsActivePort").write_text("54321\n/devtools/browser/prompt-dialog-ws\n", encoding="utf-8")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"webSocketDebuggerUrl": "ws://127.0.0.1:9999/devtools/browser/zero-popup"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = discover_cdp_endpoint(explicit_url="", probe_ports=[port], user_data_dirs=[user_data])
        assert url == f"http://127.0.0.1:{port}"
    finally:
        srv.shutdown()


def test_chunked_fetch_from_evaluator_reassembles_multi_slice_binary():
    payload = b"%PDF-1.7\n" + (b"X" * 50_000) + b"\n%%EOF"
    store: dict[str, bytes] = {}

    def fake_eval(js: str, arg: Any = None):
        if "__cpd_start" in js:
            token = "tok_1"
            store[token] = payload
            return {
                "ok": True,
                "status": 200,
                "url": arg["url"],
                "contentType": "application/pdf",
                "retryAfter": "",
                "totalBytes": len(payload),
                "token": token,
                "textPreview": "",
                "error": "",
            }
        if "__cpd_slice" in js:
            raw = store[arg["token"]]
            chunk = raw[arg["offset"] : arg["offset"] + arg["length"]]
            return base64.b64encode(chunk).decode("ascii")
        if "__cpd_release" in js:
            store.pop(arg["token"], None)
            return True
        raise AssertionError(f"Unexpected JS: {js}")

    res = chunked_fetch_from_evaluator(
        fake_eval,
        url="https://www.sciencedirect.com/sdfe/pdf/download",
        chunk_bytes=16_384,
    )
    assert res.ok is True
    assert res.status == 200
    assert res.body_bytes == payload
    assert store == {}


def test_elsevier_channel_handles_zip_download_and_204_utc_quota(tmp_path: Path, pdf_factory, zip_factory):
    pdf1 = pdf_factory("Exact Branch and Bound for Flow Shop Scheduling\nAuthor: Wei Zhang")
    pdf2 = pdf_factory("Column Generation for Parallel Machine Scheduling\nAuthor: Ming Li")
    zip_bytes = zip_factory([("S0377221724000011.pdf", pdf1), ("S0377221724000022.pdf", pdf2)])

    call_count = {"download": 0}

    def handler(key, url, method, headers, body):
        if "/pdf-token" in url:
            return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=json.dumps({"token": "T1"}).encode())
        if "/sdfe/pdf/download" in url:
            call_count["download"] += 1
            if call_count["download"] == 1:
                return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=zip_bytes)
            # Second batch hits daily UTC quota (HTTP 204 empty)
            return BrowserFetchResult(ok=True, status=204, url=url, body_bytes=b"")
        raise AssertionError(url)

    papers = [
        {
            "index": 1,
            "title": "Exact Branch and Bound for Flow Shop Scheduling",
            "authors": "Wei Zhang",
            "doi": "10.1016/j.ejor.2024.0001",
            "folder": "EJOR",
            "filename": "p1.pdf",
            "publisher": "elsevier",
            "lang": "en",
        },
        {
            "index": 2,
            "title": "Column Generation for Parallel Machine Scheduling",
            "authors": "Ming Li",
            "doi": "10.1016/j.ejor.2024.0002",
            "folder": "EJOR",
            "filename": "p2.pdf",
            "publisher": "elsevier",
            "lang": "en",
        },
        {
            "index": 3,
            "title": "Third Paper Hitting Daily Quota",
            "authors": "Fang Wang",
            "doi": "10.1016/j.ejor.2024.0003",
            "folder": "EJOR",
            "filename": "p3.pdf",
            "publisher": "elsevier",
            "lang": "en",
        },
    ]
    pii_map = {
        "10.1016/j.ejor.2024.0001": "S0377221724000011",
        "10.1016/j.ejor.2024.0002": "S0377221724000022",
        "10.1016/j.ejor.2024.0003": "S0377221724000033",
    }
    (tmp_path / "EJOR").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    browser = FakeBrowserClient(handler)

    res = run_elsevier_batch(
        browser=browser,
        papers=papers,
        pii_map=pii_map,
        workspace=tmp_path,
        state=state,
        emitter=emitter,
        batch_size=2,
        pause_seconds=0.0,
    )
    assert res["downloaded"] == 2
    assert res["stop_kind"] == "utc_paused"
    assert state.get_channel_state("elsevier")["status"] == "paused_until_utc_midnight"
    assert (tmp_path / "EJOR" / "p1.pdf").exists()
    assert (tmp_path / "EJOR" / "p2.pdf").exists()


def test_ieee_two_step_and_denied_triggers_18min_cooldown(tmp_path: Path, pdf_factory):
    pdf1 = pdf_factory("Automated Assembly Scheduling in IEEE TASE\nAuthor: Wei Zhang")

    def handler(key, url, method, headers, body):
        if "arnumber=10001" in url and "stamp.jsp" in url:
            return BrowserFetchResult(
                ok=True,
                status=200,
                url=url,
                body_bytes=b'<html><iframe src="/stampPDF/getPDF.jsp?arnumber=10001&ref=signed123"></iframe></html>',
            )
        if "getPDF.jsp" in url:
            return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=pdf1)
        if "arnumber=10002" in url and "stamp.jsp" in url:
            return BrowserFetchResult(
                ok=True,
                status=200,
                url="https://ieeexplore.ieee.org/document/10002/?denied=",
                body_bytes=b"<html>No iframe denied</html>",
            )
        raise AssertionError(url)

    papers = [
        {
            "index": 1,
            "title": "Automated Assembly Scheduling in IEEE TASE",
            "authors": "Wei Zhang",
            "doi": "10.1109/TASE.2024.10001",
            "folder": "TASE",
            "filename": "tase_1.pdf",
            "publisher": "ieee",
            "lang": "en",
        },
        {
            "index": 2,
            "title": "Second IEEE Paper Triggering Quota",
            "authors": "Ming Li",
            "doi": "10.1109/TASE.2024.10002",
            "folder": "TASE",
            "filename": "tase_2.pdf",
            "publisher": "ieee",
            "lang": "en",
        },
    ]
    (tmp_path / "TASE").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    browser = FakeBrowserClient(handler)

    res = run_ieee_batch(
        browser=browser,
        papers=papers,
        ieee_map={"10.1109/TASE.2024.10001": "10001", "10.1109/TASE.2024.10002": "10002"},
        workspace=tmp_path,
        state=state,
        emitter=emitter,
        pause_seconds=0.0,
    )
    assert res["downloaded"] == 1
    assert res["stop_kind"] == "cooling"
    assert state.get_channel_state("ieee")["status"] == "cooling"


def test_tf_cloudflare_brings_tab_to_front_and_blocks_human(tmp_path: Path):
    def handler(key, url, method, headers, body):
        return BrowserFetchResult(
            ok=False,
            status=403,
            url=url,
            body_bytes=b"<html>Just a moment... Cloudflare Turnstile</html>",
            text_preview="Just a moment... Cloudflare Turnstile",
        )

    papers = [
        {
            "index": 1,
            "title": "Production Research Study",
            "authors": "Wei Zhang",
            "doi": "10.1080/00207543.2024.11111",
            "folder": "IJPR",
            "filename": "ijpr_1.pdf",
            "publisher": "tf",
            "lang": "en",
        }
    ]
    (tmp_path / "IJPR").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    browser = FakeBrowserClient(handler)

    res = run_tf_batch(browser=browser, papers=papers, workspace=tmp_path, state=state, emitter=emitter, pause_seconds=0.0)
    assert res["stop_kind"] == "blocked_human"
    assert res["detach_cdp"] is True
    assert "tf" in browser.foregrounded
    assert browser.challenge_urls == [("tf", "https://www.tandfonline.com/doi/full/10.1080/00207543.2024.11111")]


def test_informs_403_probe_reroutes_all_to_openalex_oa(tmp_path: Path):
    def handler(key, url, method, headers, body):
        return BrowserFetchResult(ok=False, status=403, url=url, body_bytes=b"Access Denied", text_preview="Access Denied")

    papers = [
        {
            "index": i,
            "title": f"INFORMS Paper {i}",
            "authors": "Wei Zhang",
            "doi": f"10.1287/ijoc.2024.000{i}",
            "folder": "IJOC",
            "filename": f"ijoc_{i}.pdf",
            "publisher": "informs",
            "lang": "en",
        }
        for i in (1, 2)
    ]
    (tmp_path / "IJOC").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    browser = FakeBrowserClient(handler)

    res = run_informs_probe_or_batch(
        browser=browser,
        papers=papers,
        workspace=tmp_path,
        state=state,
        emitter=emitter,
        enable_oa_fallback=True,
        pause_seconds=0.0,
    )
    assert res["stop_kind"] == "unsubscribed"
    assert state.get_channel_state("informs")["status"] == "unsubscribed"
    assert state.get_paper_state(1)["channel"] == "openalex_oa"
    assert state.get_paper_state(2)["channel"] == "openalex_oa"


def test_cnki_batch_collects_downloaded_file_and_stops_on_puzzle_captcha(tmp_path: Path, pdf_factory):
    dl_dir = tmp_path / "chrome_downloads"
    dl_dir.mkdir()
    cn_pdf = pdf_factory("柔性作业车间绿色调度研究\n王强，李磊\n摘要：研究柔性作业车间调度。\n1 引言\n正文。")

    def handler(tab_key, action, method, headers, paper):
        if paper["index"] == 1:
            # Simulate Chrome saving the CNKI PDF into its download directory
            (dl_dir / "柔性作业车间绿色调度研究_王强.pdf").write_bytes(cn_pdf)
            return {"status": "triggered", "url": "https://kns.cnki.net/kcms2/article/abstract?v=1"}
        return {"status": "captcha", "url": "https://bar.cnki.net/verify", "reason": "cnki_puzzle_captcha"}

    papers = [
        {
            "index": 1,
            "title": "柔性作业车间绿色调度研究",
            "authors": "王强; 李磊",
            "cnki_url": "https://kns.cnki.net/kcms2/article/abstract?v=1",
            "doi": "",
            "folder": "CNKI",
            "filename": "cnki_1.pdf",
            "publisher": "cnki",
            "lang": "zh",
        },
        {
            "index": 2,
            "title": "第二篇触发拼图验证的知网论文",
            "authors": "张三",
            "cnki_url": "https://kns.cnki.net/kcms2/article/abstract?v=2",
            "doi": "",
            "folder": "CNKI",
            "filename": "cnki_2.pdf",
            "publisher": "cnki",
            "lang": "zh",
        },
    ]
    (tmp_path / "CNKI").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    browser = FakeBrowserClient(handler, downloads_dir=dl_dir)

    res = run_cnki_batch(
        browser=browser,
        papers=papers,
        workspace=tmp_path,
        state=state,
        emitter=emitter,
        downloads_dir=dl_dir,
        pause_seconds=0.0,
        poll_timeout=2.0,
    )
    assert res["downloaded"] == 1
    assert res["stop_kind"] == "blocked_human"
    assert (tmp_path / "CNKI" / "cnki_1.pdf").exists()
    # Raw file cleaned from Chrome downloads dir
    assert not (dl_dir / "柔性作业车间绿色调度研究_王强.pdf").exists()


def test_elsevier_403_cpe00001_enters_cooldown_while_plain_403_blocks_human(tmp_path: Path):
    papers = [
        {
            "index": i,
            "title": f"Elsevier Paper {i}",
            "authors": "Wei Zhang",
            "doi": f"10.1016/j.ejor.2024.000{i}",
            "folder": "EJOR",
            "filename": f"e{i}.pdf",
            "publisher": "elsevier",
            "lang": "en",
        }
        for i in (1, 2)
    ]
    pii_map = {
        "10.1016/j.ejor.2024.0001": "S0377221724000011",
        "10.1016/j.ejor.2024.0002": "S0377221724000022",
    }
    (tmp_path / "EJOR").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)

    def cpe_handler(key, url, method, headers, body):
        if "/pdf-token" in url:
            return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=b'{"token":"T1"}')
        return BrowserFetchResult(
            ok=False,
            status=403,
            url=url,
            text_preview="<html><body>Error CPE00001 rate limit exceeded</body></html>",
        )

    res1 = run_elsevier_batch(
        browser=FakeBrowserClient(cpe_handler),
        papers=papers,
        pii_map=pii_map,
        workspace=tmp_path,
        state=state,
        emitter=emitter,
        pause_seconds=0.0,
    )
    assert res1["stop_kind"] == "cooling"
    assert state.get_channel_state("elsevier")["status"] == "cooling"

    def stale_handler(key, url, method, headers, body):
        if "/pdf-token" in url:
            return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=b'{"token":"T2"}')
        return BrowserFetchResult(
            ok=False,
            status=403,
            url=url,
            text_preview="<html><body>Forbidden stale session</body></html>",
        )

    fb = FakeBrowserClient(stale_handler)
    res2 = run_elsevier_batch(
        browser=fb,
        papers=papers,
        pii_map=pii_map,
        workspace=tmp_path,
        state=state,
        emitter=emitter,
        pause_seconds=0.0,
    )
    assert res2["stop_kind"] == "blocked_human"
    assert "elsevier" in fb.foregrounded


def test_elsevier_and_ieee_accept_index_keyed_maps_from_resolve_cli(tmp_path: Path, pdf_factory, zip_factory):
    pdf1 = pdf_factory("Energy Constrained Single Machine Scheduling\nAuthor: Renjie Yu")
    pdf2 = pdf_factory("Multi Objective Optimization Cross Workshop\nAuthor: Qiang Cheng")
    zip_bytes = zip_factory([("S0360835226007059.pdf", pdf1), ("S0360835224006296.pdf", pdf2)])

    def els_handler(key, url, method, headers, body):
        if "/pdf-token" in url:
            return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=b'{"token":"T_IDX"}')
        if "/sdfe/pdf/download" in url:
            return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=zip_bytes)
        raise AssertionError(url)

    els_papers = [
        {
            "index": 2,
            "title": "Energy Constrained Single Machine Scheduling",
            "authors": "Renjie Yu",
            "doi": "10.1016/j.cie.2026.112504",
            "folder": "CAIE",
            "filename": "p2.pdf",
            "publisher": "elsevier",
            "lang": "en",
        },
        {
            "index": 3,
            "title": "Multi Objective Optimization Cross Workshop",
            "authors": "Qiang Cheng",
            "doi": "10.1016/j.cie.2024.110508",
            "folder": "CAIE",
            "filename": "p3.pdf",
            "publisher": "elsevier",
            "lang": "en",
        },
    ]
    (tmp_path / "CAIE").mkdir()
    state = RunState.load_or_init(tmp_path, els_papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    # resolve-pii writes index-keyed JSON: {"2": "S...", "3": "S..."}
    res_els = run_elsevier_batch(
        browser=FakeBrowserClient(els_handler),
        papers=els_papers,
        pii_map={"2": "S0360835226007059", "3": "S0360835224006296"},
        workspace=tmp_path,
        state=state,
        emitter=emitter,
        pause_seconds=0.0,
    )
    assert res_els["downloaded"] == 2
    assert (tmp_path / "CAIE" / "p2.pdf").exists()
    assert (tmp_path / "CAIE" / "p3.pdf").exists()

    pdf_ieee = pdf_factory("Automated Scheduling in IEEE TASE\nAuthor: Wei Zhang")

    def ieee_handler(key, url, method, headers, body):
        if "arnumber=998877" in url and "stamp.jsp" in url:
            return BrowserFetchResult(
                ok=True,
                status=200,
                url=url,
                body_bytes=b'<html><iframe src="/stampPDF/getPDF.jsp?arnumber=998877&ref=abc"></iframe></html>',
            )
        if "getPDF.jsp" in url:
            return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=pdf_ieee)
        raise AssertionError(url)

    ieee_papers = [
        {
            "index": 7,
            "title": "Automated Scheduling in IEEE TASE",
            "authors": "Wei Zhang",
            "doi": "10.1109/TASE.2025.998877",
            "folder": "TASE",
            "filename": "t7.pdf",
            "publisher": "ieee",
            "lang": "en",
        }
    ]
    (tmp_path / "TASE").mkdir()
    state2 = RunState.load_or_init(tmp_path / "sub", ieee_papers)
    emitter2 = BatchEmitter(tmp_path / "sub", state2, batch_size=10)
    (tmp_path / "sub" / "TASE").mkdir(parents=True)
    # resolve-ieee writes index-keyed JSON: {"7": "998877"}
    res_ieee = run_ieee_batch(
        browser=FakeBrowserClient(ieee_handler),
        papers=ieee_papers,
        ieee_map={"7": "998877"},
        workspace=tmp_path / "sub",
        state=state2,
        emitter=emitter2,
        pause_seconds=0.0,
    )
    assert res_ieee["downloaded"] == 1
    assert (tmp_path / "sub" / "TASE" / "t7.pdf").exists()


def test_chunked_fetch_retries_after_execution_context_destroyed():
    """Bug-1: Playwright 'Execution context was destroyed' during evaluate triggers origin reset + retry."""
    from runner.browser import chunked_fetch_with_recovery

    calls = {"eval": 0, "recover": 0}
    payload = b"%PDF-1.7\nhello world\n%%EOF"
    store: dict[str, bytes] = {}

    def flaky_eval(js: str, arg: Any = None):
        if "__cpd_start" in js:
            calls["eval"] += 1
            if calls["eval"] == 1:
                raise RuntimeError("Page.evaluate: Execution context was destroyed, most likely because of a navigation")
            store["t1"] = payload
            return {
                "ok": True,
                "status": 200,
                "url": arg["url"],
                "contentType": "application/pdf",
                "retryAfter": "",
                "totalBytes": len(payload),
                "token": "t1",
                "textPreview": "",
                "error": "",
            }
        if "__cpd_slice" in js:
            raw = store[arg["token"]]
            return base64.b64encode(raw[arg["offset"] : arg["offset"] + arg["length"]]).decode("ascii")
        if "__cpd_release" in js:
            store.pop(arg["token"], None)
            return True
        raise AssertionError(js)

    def recover_fn():
        calls["recover"] += 1

    res = chunked_fetch_with_recovery(
        eval_fn=flaky_eval,
        recover_fn=recover_fn,
        url="https://www.tandfonline.com/doi/pdf/10.1080/test?download=true",
    )
    assert res.ok is True
    assert res.body_bytes == payload
    assert calls["recover"] == 1


def test_browser_track_order_starts_cooldown_and_probe_publishers_first():
    from runner.config import BROWSER_TRACK_ORDER

    assert BROWSER_TRACK_ORDER.index("ieee") < BROWSER_TRACK_ORDER.index("tf")
    assert BROWSER_TRACK_ORDER.index("informs") < BROWSER_TRACK_ORDER.index("tf")
    assert BROWSER_TRACK_ORDER.index("elsevier") < BROWSER_TRACK_ORDER.index("tf")


def test_pick_best_cnki_search_result_matches_title_and_author():
    from runner.browser import pick_best_cnki_search_result

    candidates = [
        {
            "title": "基于改进粒子群算法的车间调度研究",
            "authors": "张三; 李四",
            "href": "https://kns.cnki.net/kcms2/article/abstract?v=wrong",
        },
        {
            "title": "多目标柔性作业车间调度算法研究",
            "authors": "王强; 陈明",
            "href": "https://kns.cnki.net/kcms2/article/abstract?v=right",
        },
    ]
    hit = pick_best_cnki_search_result(
        {"title": "多目标柔性作业车间调度算法研究", "authors": "王强; 陈明"},
        candidates,
    )
    assert hit == "https://kns.cnki.net/kcms2/article/abstract?v=right"


def test_create_background_page_uses_expect_page_and_cleans_up_orphan_target():
    from contextlib import contextmanager
    from runner.browser import PlaywrightCDPClient

    class DummyPage:
        def __init__(self, url: str = ""):
            self.url = url
            self.wait_called = 0
            self.goto_called = 0

        def wait_for_load_state(self, state: str, timeout: int = 0):
            self.wait_called += 1

        def goto(self, url: str, wait_until: str = "", timeout: int = 0):
            self.goto_called += 1
            self.url = url

    class DummyCDP:
        def __init__(self):
            self.commands = []
            self.detached = False

        def send(self, method: str, params: dict):
            self.commands.append((method, params))
            if method == "Target.createTarget":
                return {"targetId": "T-123"}
            return {}

        def detach(self):
            self.detached = True

    class DummyContext:
        def __init__(self, fail_expect: bool = False):
            self.pages = [DummyPage("https://example.com")]
            self.cdp = DummyCDP()
            self.new_page_calls = 0
            self.fail_expect = fail_expect

        def new_cdp_session(self, page):
            return self.cdp

        @contextmanager
        def expect_page(self, timeout: int = 8000):
            class Box:
                value = DummyPage("https://ieeexplore.ieee.org/")

            box = Box()
            yield box
            if self.fail_expect:
                raise TimeoutError("expect_page timed out")

        def new_page(self):
            self.new_page_calls += 1
            return DummyPage()

    # Case 1: expect_page succeeds -> uses CDP background page and NEVER calls new_page()
    client = PlaywrightCDPClient("ws://127.0.0.1:9222/fake")
    ctx1 = DummyContext(fail_expect=False)
    client._context = ctx1
    p1 = client._create_background_page("https://ieeexplore.ieee.org/")
    assert p1.url == "https://ieeexplore.ieee.org/"
    assert p1.wait_called == 1
    assert ctx1.new_page_calls == 0
    assert ctx1.cdp.detached is True

    # Case 2: expect_page fails -> closes orphan CDP target before falling back to new_page()
    ctx2 = DummyContext(fail_expect=True)
    client._context = ctx2
    p2 = client._create_background_page("https://ieeexplore.ieee.org/")
    assert ctx2.new_page_calls == 1
    assert ("Target.closeTarget", {"targetId": "T-123"}) in ctx2.cdp.commands
    assert ctx2.cdp.detached is True
    assert p2.goto_called == 1




