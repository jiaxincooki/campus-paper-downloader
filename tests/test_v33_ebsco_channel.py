"""Unit and integration tests for v3.3 EBSCOhost full-text channel and INFORMS->EBSCO->OA waterfall."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from runner.browser import (
    BrowserFetchResult,
    extract_ebsco_opid,
    extract_ebsco_record_id,
    pick_best_ebsco_search_result,
)
from runner.browser_channels import run_ebsco_batch, run_informs_probe_or_batch, run_sage_batch
from runner.config import BROWSER_TRACK_ORDER, EXIT_OK, PUBLISHER_QUOTAS
from runner.discover import JOURNAL_PRESETS
from runner.manifest import classify_publisher, normalize_manifest
from runner.qa_batch import BatchEmitter
from runner.scheduler import DualTrackScheduler
from runner.state import RunState


class FakeEbscoBrowserClient:
    """Deterministic in-memory browser stub supporting INFORMS probe and EBSCOhost methods."""

    def __init__(
        self,
        informs_status: int = 403,
        ebsco_probe: dict[str, Any] | None = None,
        ebsco_fetch_fn=None,
    ) -> None:
        self.informs_status = informs_status
        self.ebsco_probe = ebsco_probe or {
            "authenticated": True,
            "opid": "jxfal3",
            "url": "https://research.ebsco.com/c/jxfal3/search",
            "reason": "ok",
        }
        self.ebsco_fetch_fn = ebsco_fetch_fn
        self.ensured_tabs: list[tuple[str, str]] = []
        self.foregrounded: list[str] = []
        self.ebsco_fetched_indices: list[int] = []

    def ensure_tab(self, key: str, origin_url: str, background: bool = True) -> None:
        self.ensured_tabs.append((key, origin_url))

    def bring_to_front(self, key: str) -> None:
        self.foregrounded.append(key)

    def fetch_chunked(
        self,
        key: str,
        url: str,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: str | None = None,
        timeout_ms: int = 25_000,
    ) -> BrowserFetchResult:
        return BrowserFetchResult(
            ok=self.informs_status == 200,
            status=self.informs_status,
            url=url,
            body_bytes=b"Access Denied",
            text_preview="Access Denied",
        )

    def ebsco_probe_session(self, key: str = "ebsco", timeout_ms: int = 25_000) -> dict[str, Any]:
        self.ensure_tab(key, "https://research.ebsco.com/", background=True)
        return dict(self.ebsco_probe)

    def ebsco_fetch_pdf(
        self,
        key: str,
        opid: str,
        paper: dict[str, Any],
        timeout_ms: int = 30_000,
    ) -> BrowserFetchResult:
        self.ebsco_fetched_indices.append(int(paper["index"]))
        assert opid == self.ebsco_probe["opid"]
        if self.ebsco_fetch_fn is not None:
            return self.ebsco_fetch_fn(key, opid, paper)
        return BrowserFetchResult(ok=False, status=404, url="", error="ebsco_not_found")


def test_ebsco_url_helpers_and_config_registration():
    assert "ebsco" in PUBLISHER_QUOTAS
    assert BROWSER_TRACK_ORDER.index("ebsco") == BROWSER_TRACK_ORDER.index("informs") + 1

    assert extract_ebsco_opid("https://research.ebsco.com/c/jxfal3/search") == "jxfal3"
    assert extract_ebsco_opid("https://research.ebsco.com/c/univ_01/viewer/pdf/pqyqmvphsz?x=1") == "univ_01"
    assert extract_ebsco_opid("https://login.ebsco.com/c/jxfal3/search") == ""
    assert extract_ebsco_opid("https://search.ebscohost.com/WebAuth/login.aspx?custid=s3808636") == ""

    assert extract_ebsco_record_id("/c/jxfal3/viewer/pdf/k5oyxjc4kv?x-system-initiated=true") == "k5oyxjc4kv"
    assert extract_ebsco_record_id("https://research.ebsco.com/c/jxfal3/details/pqyqmvphsz") == "pqyqmvphsz"
    assert extract_ebsco_record_id("https://research.ebsco.com/c/jxfal3/search") == ""


def test_pick_best_ebsco_search_result_matches_doi_and_rejects_wrong_titles():
    paper = {
        "title": "Cluster Branching for Vehicle Routing Problems",
        "doi": "10.1287/ijoc.2024.1036",
    }
    candidates = [
        {
            "record_id": "wrong_1",
            "title": "A Survey on Vehicle Routing Problems with Stochastic Demands",
            "has_pdf": True,
            "snippet": "Some unrelated survey",
        },
        {
            "record_id": "right_no_pdf",
            "title": "Cluster Branching for Vehicle Routing Problems.",
            "has_pdf": False,
            "snippet": "INFORMS Journal on Computing",
        },
        {
            "record_id": "right_with_pdf",
            "title": "Cluster Branching for Vehicle Routing Problems.",
            "has_pdf": True,
            "snippet": "DOI: 10.1287/ijoc.2024.1036",
        },
    ]
    hit = pick_best_ebsco_search_result(paper, candidates)
    assert hit is not None
    assert hit["record_id"] == "right_with_pdf"

    # Unrelated candidates only -> returns None (prevents false downloads)
    miss = pick_best_ebsco_search_result(
        paper,
        [{"record_id": "bad1", "title": "Branch-and-Price for Facility Location", "has_pdf": True}],
    )
    assert miss is None


def test_manifest_classifies_ebsco_urls_and_preserves_record_id(tmp_path: Path):
    assert classify_publisher(url="https://research.ebsco.com/c/jxfal3/viewer/pdf/pqyqmvphsz") == "ebsco"
    assert classify_publisher(url="https://search.ebscohost.com/login.aspx") == "ebsco"

    papers = normalize_manifest(
        [
            {
                "title": "Cluster Branching for Vehicle Routing Problems",
                "authors": "Eduardo Uchoa",
                "year": "2026",
                "doi": "10.1287/ijoc.2024.1036",
                "publisher": "ebsco",
                "ebsco_record_id": "pqyqmvphsz",
                "folder": "IJOC",
            }
        ],
        workspace=tmp_path,
    )
    assert papers[0]["publisher"] == "ebsco"
    assert papers[0]["ebsco_record_id"] == "pqyqmvphsz"


def test_informs_403_cascades_to_ebsco_first_when_enabled(tmp_path: Path):
    papers = [
        {
            "index": i,
            "title": f"INFORMS Routing Paper {i}",
            "authors": "Wei Zhang",
            "doi": f"10.1287/ijoc.2025.000{i}",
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
    browser = FakeEbscoBrowserClient(informs_status=403)

    res = run_informs_probe_or_batch(
        browser=browser,
        papers=papers,
        workspace=tmp_path,
        state=state,
        emitter=emitter,
        enable_ebsco_fallback=True,
        enable_oa_fallback=True,
        pause_seconds=0.0,
    )
    assert res["stop_kind"] == "unsubscribed"
    assert res["rerouted_ebsco"] == 2
    assert state.get_paper_state(1)["channel"] == "ebsco"
    assert state.get_paper_state(2)["channel"] == "ebsco"


def test_ebsco_batch_downloads_verifies_dedups_and_reroutes_single_miss_to_oa(tmp_path: Path, pdf_factory):
    pdf1 = pdf_factory(
        "Cluster Branching for Vehicle Routing Problems\n"
        "Joao Marcos Pereira Silva, Eduardo Uchoa, Anand Subramanian\n"
        "INFORMS Journal on Computing 2026\n"
        "DOI: 10.1287/ijoc.2024.1036"
    )
    # Paper 3 simulates accidental duplicate bytes of Paper 1 (must be blocked by pre-save SHA-256 guard)
    def fetch_fn(key, opid, paper):
        if paper["index"] == 1:
            return BrowserFetchResult(ok=True, status=200, url="https://content.ebscohost.com/cds/retrieve?1", body_bytes=pdf1)
        if paper["index"] == 2:
            return BrowserFetchResult(ok=False, status=404, url="", error="ebsco_not_found")
        return BrowserFetchResult(ok=True, status=200, url="https://content.ebscohost.com/cds/retrieve?dup", body_bytes=pdf1)

    papers = [
        {
            "index": 1,
            "title": "Cluster Branching for Vehicle Routing Problems",
            "authors": "Eduardo Uchoa; Anand Subramanian",
            "doi": "10.1287/ijoc.2024.1036",
            "folder": "IJOC",
            "filename": "p1.pdf",
            "publisher": "ebsco",
            "lang": "en",
        },
        {
            "index": 2,
            "title": "Sequence and Speed Optimization",
            "authors": "Stefan Schaudt; Tolga Bektas",
            "doi": "10.1287/ijoc.2024.1047",
            "folder": "IJOC",
            "filename": "p2.pdf",
            "publisher": "ebsco",
            "lang": "en",
        },
        {
            "index": 3,
            "title": "Cluster Branching for Vehicle Routing Problems",
            "authors": "Eduardo Uchoa",
            "doi": "10.1287/ijoc.2024.9999",
            "folder": "IJOC",
            "filename": "p3.pdf",
            "publisher": "ebsco",
            "lang": "en",
        },
    ]
    (tmp_path / "IJOC").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    browser = FakeEbscoBrowserClient(ebsco_fetch_fn=fetch_fn)

    res = run_ebsco_batch(
        browser=browser,
        papers=papers,
        workspace=tmp_path,
        state=state,
        emitter=emitter,
        enable_oa_fallback=True,
        pause_seconds=0.0,
    )
    assert res["stop_kind"] == "done"
    assert res["downloaded"] == 1
    assert res["rerouted_oa"] == 1
    assert state.get_paper_state(1)["status"] == "downloaded"
    assert state.get_paper_state(1)["channel"] == "ebsco"
    assert (tmp_path / "IJOC" / "p1.pdf").exists()
    # Paper 2 (404 on EBSCO AiA) reroutes cleanly to openalex_oa
    assert state.get_paper_state(2)["channel"] == "openalex_oa"
    assert state.get_paper_state(2)["status"] == "pending"
    # Paper 3 blocked by pre-save SHA-256 duplicate guard (not saved to disk, recorded in last_error)
    assert not (tmp_path / "IJOC" / "p3.pdf").exists()
    assert state.get_paper_state(3)["status"] == "pending"
    assert "duplicate_sha256" in state.get_paper_state(3)["last_error"]


def test_ebsco_batch_handles_429_cooling_and_401_session_expired(tmp_path: Path):
    papers = [
        {
            "index": 1,
            "title": "Test Routing Paper",
            "authors": "Alice Smith",
            "doi": "10.1287/ijoc.2025.0001",
            "folder": "IJOC",
            "filename": "p1.pdf",
            "publisher": "ebsco",
            "lang": "en",
        }
    ]
    (tmp_path / "IJOC").mkdir()

    # 1) HTTP 429 -> cooling
    state_429 = RunState.load_or_init(tmp_path / "c429", papers)
    emitter_429 = BatchEmitter(tmp_path / "c429", state_429, batch_size=10)
    b429 = FakeEbscoBrowserClient(
        ebsco_fetch_fn=lambda k, o, p: BrowserFetchResult(ok=False, status=429, url="", error="ebsco_http_429")
    )
    res_429 = run_ebsco_batch(b429, papers, tmp_path / "c429", state_429, emitter_429, pause_seconds=0.0)
    assert res_429["stop_kind"] == "cooling"
    assert state_429.get_channel_state("ebsco")["status"] == "cooling"

    # 2) HTTP 401 / session expired -> blocked_human + bring_to_front
    state_401 = RunState.load_or_init(tmp_path / "c401", papers)
    emitter_401 = BatchEmitter(tmp_path / "c401", state_401, batch_size=10)
    b401 = FakeEbscoBrowserClient(
        ebsco_fetch_fn=lambda k, o, p: BrowserFetchResult(
            ok=False, status=401, url="https://login.ebsco.com/", error="ebsco_session_expired"
        )
    )
    res_401 = run_ebsco_batch(b401, papers, tmp_path / "c401", state_401, emitter_401, pause_seconds=0.0)
    assert res_401["stop_kind"] == "blocked_human"
    assert "ebsco" in b401.foregrounded
    assert state_401.get_channel_state("ebsco")["status"] == "blocked_human"


def test_ebsco_unauthenticated_probe_reroutes_all_to_openalex_oa(tmp_path: Path):
    papers = [
        {
            "index": 1,
            "title": "RouteOpt Solver",
            "authors": "Zhengzhong You",
            "doi": "10.1287/ijoc.2025.1415",
            "folder": "IJOC",
            "filename": "routeopt.pdf",
            "publisher": "ebsco",
            "lang": "en",
        }
    ]
    (tmp_path / "IJOC").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    browser = FakeEbscoBrowserClient(
        ebsco_probe={
            "authenticated": False,
            "opid": "",
            "url": "https://login.ebsco.com/",
            "reason": "ebsco_login_required",
        }
    )

    res = run_ebsco_batch(
        browser=browser,
        papers=papers,
        workspace=tmp_path,
        state=state,
        emitter=emitter,
        enable_oa_fallback=True,
        pause_seconds=0.0,
    )
    assert res["stop_kind"] == "unsubscribed"
    assert res["rerouted_oa"] == 1
    assert state.get_channel_state("ebsco")["status"] == "unsubscribed"
    assert state.get_paper_state(1)["channel"] == "openalex_oa"


def test_scheduler_end_to_end_informs_to_ebsco_to_oa_waterfall(tmp_path: Path, pdf_factory):
    pdf1 = pdf_factory(
        "RouteOpt: An Open-Source Modular Exact Solver for Vehicle Routing Problems\n"
        "Zhengzhong You, Yu Yang\n"
        "INFORMS Journal on Computing 2026"
    )
    pdf2 = pdf_factory(
        "Sequence and Speed Optimization\n"
        "Stefan Schaudt, Tolga Bektas\n"
        "Preprint version"
    )

    papers = [
        {
            "index": 1,
            "title": "RouteOpt: An Open-Source Modular Exact Solver for Vehicle Routing Problems",
            "authors": "Zhengzhong You; Yu Yang",
            "doi": "10.1287/ijoc.2025.1415",
            "folder": "IJOC",
            "filename": "p1.pdf",
            "publisher": "informs",
            "lang": "en",
        },
        {
            "index": 2,
            "title": "Sequence and Speed Optimization",
            "authors": "Stefan Schaudt; Tolga Bektas",
            "doi": "10.1287/ijoc.2024.1047",
            "folder": "IJOC",
            "filename": "p2.pdf",
            "publisher": "informs",
            "lang": "en",
        },
    ]
    (tmp_path / "IJOC").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)

    def ebsco_fetch(key, opid, paper):
        if paper["index"] == 1:
            return BrowserFetchResult(ok=True, status=200, url="https://content.ebscohost.com/cds/retrieve?ok", body_bytes=pdf1)
        return BrowserFetchResult(ok=False, status=404, url="", error="ebsco_not_found")

    browser = FakeEbscoBrowserClient(informs_status=403, ebsco_fetch_fn=ebsco_fetch)
    trace: list[str] = []

    def browser_runner(ch: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        trace.append(f"browser:{ch}:{len(items)}")
        if ch == "informs":
            return run_informs_probe_or_batch(
                browser, items, tmp_path, state, emitter, enable_ebsco_fallback=True, enable_oa_fallback=True, pause_seconds=0.0
            )
        if ch == "ebsco":
            return run_ebsco_batch(
                browser, items, tmp_path, state, emitter, enable_oa_fallback=True, pause_seconds=0.0
            )
        return {"downloaded": 0, "stop_kind": "done"}

    def http_runner(ch: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        trace.append(f"http:{ch}:{len(items)}")
        assert ch == "openalex_oa"
        assert [p["index"] for p in items] == [2]
        p = items[0]
        dest = tmp_path / p["folder"] / p["filename"]
        dest.write_bytes(pdf2)
        state.mark_downloaded(2, "openalex_oa", f"{p['folder']}/{p['filename']}", "sha_oa_2", 12, "ok")
        return {"downloaded": 1, "stop_kind": "done"}

    sched = DualTrackScheduler(
        workspace=tmp_path,
        papers=papers,
        state=state,
        emitter=emitter,
        http_runner=http_runner,
        browser_runner=browser_runner,
        sleep_fn=lambda _: None,
    )
    code = sched.run()
    assert code == EXIT_OK
    assert trace == ["browser:informs:2", "browser:ebsco:2", "http:openalex_oa:1"]
    assert state.get_paper_state(1)["channel"] == "ebsco"
    assert state.get_paper_state(1)["status"] == "downloaded"
    assert state.get_paper_state(2)["channel"] == "openalex_oa"
    assert state.get_paper_state(2)["status"] == "downloaded"


def test_sage_single_miss_reroutes_to_ebsco_and_scheduler_recovers_pom(tmp_path: Path, pdf_factory):
    pdf_pom = pdf_factory(
        "Dynamic Inventory Routing for Perishable Products\n"
        "Wei Chen, Li Wang\n"
        "Production and Operations Management 2022"
    )
    papers = [
        {
            "index": 1,
            "title": "Dynamic Inventory Routing for Perishable Products",
            "authors": "Wei Chen; Li Wang",
            "doi": "10.1111/j.1937-5956.2022.00001",
            "folder": "POM",
            "filename": "pom_1.pdf",
            "publisher": "sage",
            "lang": "en",
        }
    ]
    (tmp_path / "POM").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)

    class FakeSageEbscoBrowser(FakeEbscoBrowserClient):
        def sage_download_article(self, key: str, article_url: str, timeout_ms: int = 25_000) -> BrowserFetchResult:
            return BrowserFetchResult(ok=False, status=404, url=article_url, error="sage_article_id_not_found")

    browser = FakeSageEbscoBrowser(
        ebsco_fetch_fn=lambda k, o, p: BrowserFetchResult(
            ok=True, status=200, url="https://content.ebscohost.com/cds/retrieve?pom", body_bytes=pdf_pom
        )
    )
    trace: list[str] = []

    def browser_runner(ch: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        trace.append(f"browser:{ch}:{len(items)}")
        if ch == "sage":
            return run_sage_batch(
                browser, items, tmp_path, state, emitter, enable_ebsco_fallback=True, enable_oa_fallback=True, pause_seconds=0.0
            )
        if ch == "ebsco":
            return run_ebsco_batch(
                browser, items, tmp_path, state, emitter, enable_oa_fallback=True, pause_seconds=0.0
            )
        return {"downloaded": 0, "stop_kind": "done"}

    sched = DualTrackScheduler(
        workspace=tmp_path,
        papers=papers,
        state=state,
        emitter=emitter,
        http_runner=lambda ch, items: {"downloaded": 0, "stop_kind": "done"},
        browser_runner=browser_runner,
        sleep_fn=lambda _: None,
    )
    code = sched.run()
    assert code == EXIT_OK
    assert trace == ["browser:sage:1", "browser:ebsco:1"]
    assert state.get_paper_state(1)["channel"] == "ebsco"
    assert state.get_paper_state(1)["status"] == "downloaded"
    assert (tmp_path / "POM" / "pom_1.pdf").exists()


def test_or_ie_preset_includes_msom_and_pom():
    assert JOURNAL_PRESETS["or-ie"]["1523-4614"] == "MSOM"
    assert JOURNAL_PRESETS["or-ie"]["1059-1478"] == "POM"
