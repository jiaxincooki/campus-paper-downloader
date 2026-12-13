"""Unit and integration tests for v3.4 SIAM/ACM/ProQuest channels, year-aware waterfall, and CS/Engineering presets."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from runner.browser import (
    BrowserFetchResult,
    extract_proquest_account_id,
    extract_proquest_docview_id,
    pick_best_proquest_search_result,
)
from runner.browser_channels import (
    run_acm_batch,
    run_informs_probe_or_batch,
    run_proquest_batch,
    run_sage_batch,
    run_siam_batch,
)
from runner.config import BROWSER_TRACK_ORDER, EXIT_OK, PUBLISHER_QUOTAS
from runner.discover import JOURNAL_PRESETS
from runner.manifest import classify_publisher, normalize_manifest
from runner.qa_batch import BatchEmitter
from runner.scheduler import DualTrackScheduler
from runner.state import RunState
from runner.warmup import build_warmup_plan


class FakeMultiPlatformBrowser:
    """In-memory stub covering SIAM, ACM, INFORMS, SAGE, EBSCO, and ProQuest contracts."""

    def __init__(self, fetch_fn=None, proquest_probe=None, proquest_fetch_fn=None) -> None:
        self.fetch_fn = fetch_fn
        self.proquest_probe = proquest_probe or {
            "authenticated": True,
            "account_id": "11524",
            "url": "https://www.proquest.com/?accountid=11524",
            "reason": "ok",
        }
        self.proquest_fetch_fn = proquest_fetch_fn
        self.ensured_tabs: list[tuple[str, str]] = []
        self.challenge_urls: list[tuple[str, str]] = []
        self.foregrounded: list[str] = []

    def ensure_tab(self, key: str, origin_url: str, background: bool = True) -> None:
        self.ensured_tabs.append((key, origin_url))

    def bring_to_front(self, key: str) -> None:
        self.foregrounded.append(key)

    def open_challenge_page(self, key: str, challenge_url: str) -> None:
        self.challenge_urls.append((key, challenge_url))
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
        if self.fetch_fn is not None:
            return self.fetch_fn(key, url, method, headers or {}, body)
        return BrowserFetchResult(ok=False, status=403, url=url, text_preview="Access Denied")

    def proquest_probe_session(self, key: str = "proquest", timeout_ms: int = 25_000) -> dict[str, Any]:
        self.ensure_tab(key, "https://www.proquest.com/", background=True)
        return dict(self.proquest_probe)

    def proquest_fetch_pdf(
        self,
        key: str,
        account_id: str,
        paper: dict[str, Any],
        timeout_ms: int = 30_000,
    ) -> BrowserFetchResult:
        if self.proquest_fetch_fn is not None:
            return self.proquest_fetch_fn(key, account_id, paper)
        return BrowserFetchResult(ok=False, status=404, url="", error="proquest_not_found")


def test_v34_config_manifest_warmup_and_presets(tmp_path: Path):
    for ch in ("siam", "acm", "proquest"):
        assert ch in PUBLISHER_QUOTAS
        assert ch in BROWSER_TRACK_ORDER

    assert classify_publisher(doi="10.1137/25m174958x") == "siam"
    assert classify_publisher(doi="10.1145/3873125") == "acm"
    assert classify_publisher(url="https://www.proquest.com/docview/200524814/fulltextPDF") == "proquest"

    assert extract_proquest_account_id("https://www.proquest.com/databases/index?accountid=11524") == "11524"
    assert extract_proquest_account_id("https://www.example.com/?accountid=11524") == ""
    assert extract_proquest_docview_id("https://www.proquest.com/docview/200524814/fulltextPDF?accountid=11524") == "200524814"

    papers = normalize_manifest(
        [
            {"title": "SIOPT Paper", "authors": "A", "year": "2025", "doi": "10.1137/25m174958x", "folder": "SIOPT"},
            {"title": "ACM TOMS Paper", "authors": "B", "year": "2025", "doi": "10.1145/3873125", "folder": "ACM"},
            {"title": "PQDT Thesis", "authors": "C", "year": "2020", "url": "https://www.proquest.com/docview/200524814", "proquest_doc_id": "200524814", "folder": "PQ"},
        ],
        workspace=tmp_path,
    )
    assert [p["publisher"] for p in papers] == ["siam", "acm", "proquest"]
    assert papers[2]["proquest_doc_id"] == "200524814"

    # Warmup includes Cloudflare-gated SIAM & ACM, skips ProQuest
    plan = build_warmup_plan(papers)
    assert [t["channel"] for t in plan["targets"]] == ["siam", "acm"]
    assert plan["targets"][0]["url"] == "https://epubs.siam.org/doi/10.1137/25m174958x"
    assert plan["targets"][1]["url"] == "https://dl.acm.org/doi/10.1145/3873125"

    # New CS-Algo & Engineering presets cover core CS/Algorithms/Manufacturing/Control journals
    assert "cs-algo" in JOURNAL_PRESETS and "engineering" in JOURNAL_PRESETS
    assert JOURNAL_PRESETS["cs-algo"]["0004-5411"] == "JACM"
    assert JOURNAL_PRESETS["cs-algo"]["0097-5397"] == "SICOMP"
    assert JOURNAL_PRESETS["cs-algo"]["1089-778X"] == "TEVC"
    assert JOURNAL_PRESETS["engineering"]["0005-1098"] == "Automatica"
    assert JOURNAL_PRESETS["engineering"]["0278-6125"] == "JMS"


def test_siam_and_acm_download_and_detach_on_cloudflare_turnstile(tmp_path: Path, pdf_factory):
    pdf_siam = pdf_factory(
        "A Simple Prediction-Correction Algorithm for Time-Varying Optimization\n"
        "Alice Chen, Bob Wang\n"
        "SIAM Journal on Optimization 2025"
    )
    pdf_acm = pdf_factory(
        "Mixed-Precision Communication-Avoiding SGD for Generalized Linear Models\n"
        "Carol Lin, David Wu\n"
        "ACM Transactions on Mathematical Software 2025"
    )

    def handler(key, url, method, headers, body):
        if key == "siam" and "25m174958x" in url:
            return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=pdf_siam)
        if key == "acm" and "3873125" in url:
            return BrowserFetchResult(ok=True, status=200, url=url, body_bytes=pdf_acm)
        return BrowserFetchResult(ok=False, status=403, url=url, text_preview="Just a moment... Cloudflare")

    p_siam = [
        {
            "index": 1,
            "title": "A Simple Prediction-Correction Algorithm for Time-Varying Optimization",
            "authors": "Alice Chen; Bob Wang",
            "doi": "10.1137/25m174958x",
            "folder": "SIOPT",
            "filename": "s1.pdf",
            "publisher": "siam",
            "lang": "en",
        },
        {
            "index": 2,
            "title": "Another SIOPT Paper",
            "authors": "Eve Li",
            "doi": "10.1137/25m9999999",
            "folder": "SIOPT",
            "filename": "s2.pdf",
            "publisher": "siam",
            "lang": "en",
        },
    ]
    p_acm = [
        {
            "index": 3,
            "title": "Mixed-Precision Communication-Avoiding SGD for Generalized Linear Models",
            "authors": "Carol Lin; David Wu",
            "doi": "10.1145/3873125",
            "folder": "ACM",
            "filename": "a1.pdf",
            "publisher": "acm",
            "lang": "en",
        }
    ]
    (tmp_path / "SIOPT").mkdir()
    (tmp_path / "ACM").mkdir()
    state = RunState.load_or_init(tmp_path, p_siam + p_acm)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    browser = FakeMultiPlatformBrowser(fetch_fn=handler)

    res_siam = run_siam_batch(browser, p_siam, tmp_path, state, emitter, pause_seconds=0.0)
    assert res_siam["downloaded"] == 1
    assert res_siam["stop_kind"] == "blocked_human"
    assert res_siam["detach_cdp"] is True
    assert browser.challenge_urls == [("siam", "https://epubs.siam.org/doi/10.1137/25m9999999")]
    assert (tmp_path / "SIOPT" / "s1.pdf").exists()

    res_acm = run_acm_batch(browser, p_acm, tmp_path, state, emitter, pause_seconds=0.0)
    assert res_acm["downloaded"] == 1
    assert res_acm["stop_kind"] == "done"
    assert (tmp_path / "ACM" / "a1.pdf").exists()


def test_year_aware_routing_splits_pre1998_informs_and_pre2006_pom_to_proquest(tmp_path: Path, pdf_factory):
    pdf_old_or = pdf_factory(
        "Branch-and-Price: Column Generation for Solving Huge Integer Programs\n"
        "Cynthia Barnhart, Ellis L. Johnson, George L. Nemhauser\n"
        "Operations Research 1995"
    )
    pdf_old_pom = pdf_factory(
        "Coordinating Supply Chains with Revenue-Sharing Contracts\n"
        "Gerard P. Cachon, Martin A. Lariviere\n"
        "Production and Operations Management 2003"
    )

    papers = [
        {
            "index": 1,
            "title": "Branch-and-Price: Column Generation for Solving Huge Integer Programs",
            "authors": "Cynthia Barnhart; Ellis L. Johnson; George L. Nemhauser",
            "year": "1995",
            "doi": "10.1287/opre.43.1.12",
            "folder": "OR",
            "filename": "or_1995.pdf",
            "publisher": "informs",
            "lang": "en",
        },
        {
            "index": 2,
            "title": "Cluster Branching for Vehicle Routing Problems",
            "authors": "Eduardo Uchoa",
            "year": "2026",
            "doi": "10.1287/ijoc.2024.1036",
            "folder": "IJOC",
            "filename": "ijoc_2026.pdf",
            "publisher": "informs",
            "lang": "en",
        },
        {
            "index": 3,
            "title": "Coordinating Supply Chains with Revenue-Sharing Contracts",
            "authors": "Gerard P. Cachon; Martin A. Lariviere",
            "year": "2003",
            "doi": "10.1111/j.1937-5956.2003.00001",
            "folder": "POM",
            "filename": "pom_2003.pdf",
            "publisher": "sage",
            "lang": "en",
        },
        {
            "index": 4,
            "title": "Modern Supply Chain Analytics",
            "authors": "Wei Chen",
            "year": "2018",
            "doi": "10.1111/j.1937-5956.2018.00002",
            "folder": "POM",
            "filename": "pom_2018.pdf",
            "publisher": "sage",
            "lang": "en",
        },
    ]
    for folder in ("OR", "IJOC", "POM"):
        (tmp_path / folder).mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)

    def pq_fetch(key, aid, paper):
        if paper["index"] == 1:
            return BrowserFetchResult(ok=True, status=200, url="https://media.proquest.com/media/1", body_bytes=pdf_old_or)
        if paper["index"] == 3:
            return BrowserFetchResult(ok=True, status=200, url="https://media.proquest.com/media/3", body_bytes=pdf_old_pom)
        return BrowserFetchResult(ok=False, status=404, url="", error="proquest_not_found")

    browser = FakeMultiPlatformBrowser(
        fetch_fn=lambda k, u, m, h, b: BrowserFetchResult(ok=False, status=403 if k == "informs" else 404, url=u, text_preview="Not Found"),
        proquest_fetch_fn=pq_fetch,
    )

    res_inf = run_informs_probe_or_batch(
        browser,
        papers[:2],
        tmp_path,
        state,
        emitter,
        enable_ebsco_fallback=True,
        enable_proquest_fallback=True,
        enable_oa_fallback=True,
        pause_seconds=0.0,
    )
    assert res_inf["rerouted_proquest"] == 1
    assert res_inf["rerouted_ebsco"] == 1
    assert state.get_paper_state(1)["channel"] == "proquest"
    assert state.get_paper_state(2)["channel"] == "ebsco"

    res_sage = run_sage_batch(
        browser,
        papers[2:],
        tmp_path,
        state,
        emitter,
        enable_ebsco_fallback=True,
        enable_proquest_fallback=True,
        enable_oa_fallback=True,
        pause_seconds=0.0,
    )
    assert res_sage["rerouted_proquest"] == 1
    assert res_sage["rerouted_ebsco"] == 1
    assert state.get_paper_state(3)["channel"] == "proquest"
    assert state.get_paper_state(4)["channel"] == "ebsco"

    # Run ProQuest batch on the two historical backfiles (#1 and #3)
    res_pq = run_proquest_batch(
        browser,
        [papers[0], papers[2]],
        tmp_path,
        state,
        emitter,
        enable_oa_fallback=True,
        pause_seconds=0.0,
    )
    assert res_pq["downloaded"] == 2
    assert state.get_paper_state(1)["status"] == "downloaded"
    assert state.get_paper_state(1)["channel"] == "proquest"
    assert state.get_paper_state(3)["status"] == "downloaded"
    assert state.get_paper_state(3)["channel"] == "proquest"


def test_proquest_search_matcher_and_unauthenticated_fallback(tmp_path: Path):
    hit = pick_best_proquest_search_result(
        {"title": "Evolutionary Algorithms for Vehicle Routing", "doi": ""},
        [
            {"doc_id": "111111111", "title": "Unrelated Topic in Finance", "has_pdf": True},
            {"doc_id": "200524814", "title": "Evolutionary Algorithms for Vehicle Routing", "has_pdf": True},
        ],
    )
    assert hit is not None and hit["doc_id"] == "200524814"

    papers = [
        {
            "index": 1,
            "title": "Evolutionary Algorithms for Vehicle Routing",
            "authors": "Jean-Yves Potvin",
            "year": "2009",
            "doi": "10.1287/ijoc.1080.0296",
            "folder": "IJOC",
            "filename": "p1.pdf",
            "publisher": "proquest",
            "lang": "en",
        }
    ]
    (tmp_path / "IJOC").mkdir()
    state = RunState.load_or_init(tmp_path, papers)
    emitter = BatchEmitter(tmp_path, state, batch_size=10)
    browser = FakeMultiPlatformBrowser(
        proquest_probe={"authenticated": False, "account_id": "", "url": "https://www.proquest.com/login", "reason": "proquest_login_required"}
    )
    res = run_proquest_batch(browser, papers, tmp_path, state, emitter, enable_oa_fallback=True, pause_seconds=0.0)
    assert res["stop_kind"] == "unsubscribed"
    assert res["rerouted_oa"] == 1
    assert state.get_paper_state(1)["channel"] == "openalex_oa"
