"""TDD tests for campus_dl.py discover (Crossref ISSN scan, citation snowballing, bib dedup)."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from runner.discover import (
    JOURNAL_PRESETS,
    clean_jats_abstract,
    discover_papers,
    extract_dois_from_bib,
)

SCRIPT = str(Path(__file__).resolve().parents[1] / "scripts" / "campus_dl.py")


def _start_mock_api(routes: dict[str, tuple[int, str, bytes]]):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # Match by exact path or path prefix without query string
            base_path = self.path.split("?", 1)[0]
            item = routes.get(self.path) or routes.get(base_path)
            if item is None:
                self.send_response(404)
                self.end_headers()
                return
            st, ct, body = item
            self.send_response(st)
            self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}"


def test_clean_jats_abstract_and_extract_dois_from_bib(tmp_path: Path):
    raw = "<jats:title>Abstract</jats:title><jats:p>We study the <jats:italic>1D-CSP</jats:italic> with leftovers.</jats:p>"
    assert clean_jats_abstract(raw) == "Abstract We study the 1D-CSP with leftovers."

    bib = tmp_path / "ref.bib"
    bib.write_text(
        "@article{a,\n  doi = {10.1016/j.ejor.2016.04.030}\n}\n"
        "@article{b,\n  doi = {https://doi.org/10.1287/ijoc.2018.0880}\n}\n",
        encoding="utf-8",
    )
    dois = extract_dois_from_bib(bib)
    assert dois == {"10.1016/j.ejor.2016.04.030", "10.1287/ijoc.2018.0880"}
    assert "0377-2217" in JOURNAL_PRESETS["or-ie"]


def test_discover_papers_combines_crossref_and_snowball_and_marks_existing_bib(tmp_path: Path):
    bib = tmp_path / "existing.bib"
    bib.write_text("@article{old, doi = {10.1016/j.ejor.2020.01.001}}\n", encoding="utf-8")

    crossref_journal_resp = json.dumps(
        {
            "message": {
                "items": [
                    {
                        "DOI": "10.1016/j.ejor.2020.01.001",
                        "title": ["Exact branch-and-price for one-dimensional cutting stock with leftovers"],
                        "author": [{"given": "Wei", "family": "Zhang"}],
                        "published": {"date-parts": [[2020, 5, 1]]},
                        "ISSN": ["0377-2217"],
                        "is-referenced-by-count": 42,
                        "abstract": "<jats:p>Exact B&amp;P for 1D-CSP.</jats:p>",
                    },
                    {
                        "DOI": "10.1016/j.ejor.2012.01.099",
                        "title": ["Old out-of-range cutting stock paper"],
                        "published": {"date-parts": [[2012, 1, 1]]},
                        "ISSN": ["0377-2217"],
                        "is-referenced-by-count": 100,
                    },
                ]
            }
        }
    ).encode("utf-8")

    # OpenCitations returns a citing DOI whose title does NOT say "cutting stock" (hidden BPC gem!)
    coci_resp = json.dumps(
        [
            {"citing": "10.1287/ijoc.2023.0399", "cited": "10.1016/j.ejor.2016.04.030"},
            {"citing": "10.9999/unlisted.2024.0001", "cited": "10.1016/j.ejor.2016.04.030"},
        ]
    ).encode("utf-8")

    # Crossref batch resolve for snowball DOIs
    crossref_batch_resp = json.dumps(
        {
            "message": {
                "items": [
                    {
                        "DOI": "10.1287/ijoc.2023.0399",
                        "title": ["Solving packing via extended Ryan-Foster branching and fast column generation"],
                        "author": [{"given": "Renan", "family": "da Silva"}],
                        "published": {"date-parts": [[2025, 1, 1]]},
                        "ISSN": ["1091-9856"],
                        "is-referenced-by-count": 15,
                        "abstract": "Fast column generation and branching.",
                    },
                    {
                        "DOI": "10.9999/unlisted.2024.0001",
                        "title": ["Unlisted journal paper should be filtered out by ISSN whitelist"],
                        "published": {"date-parts": [[2024, 1, 1]]},
                        "ISSN": ["9999-9999"],
                        "is-referenced-by-count": 3,
                    },
                ]
            }
        }
    ).encode("utf-8")

    srv, base = _start_mock_api(
        {
            "/journals/0377-2217/works": (200, "application/json", crossref_journal_resp),
            "/journals/1091-9856/works": (200, "application/json", json.dumps({"message": {"items": []}}).encode()),
            "/index/coci/api/v1/citations/10.1016/j.ejor.2016.04.030": (200, "application/json", coci_resp),
            "/works": (200, "application/json", crossref_batch_resp),
        }
    )
    try:
        out_dir = tmp_path / "disc_out"
        res = discover_papers(
            queries=["cutting stock"],
            issn_map={"0377-2217": "EJOR", "1091-9856": "IJOC"},
            year_from=2016,
            year_to=2026,
            output_dir=out_dir,
            snowball_dois=["10.1016/j.ejor.2016.04.030"],
            existing_bib=bib,
            crossref_base=base,
            opencitations_base=base,
            enable_openalex=False,
            enable_s2_enrich=False,
            pause_seconds=0.0,
        )
        assert res["total_candidates"] == 2
        by_doi = {c["doi"]: c for c in res["candidates"]}
        assert "10.1016/j.ejor.2020.01.001" in by_doi
        assert by_doi["10.1016/j.ejor.2020.01.001"]["in_existing_bib"] is True
        assert "10.1287/ijoc.2023.0399" in by_doi
        assert by_doi["10.1287/ijoc.2023.0399"]["in_existing_bib"] is False
        assert "snowball" in by_doi["10.1287/ijoc.2023.0399"]["discovery_sources"]
        # Out-of-range year and non-whitelist ISSN MUST be excluded
        assert "10.1016/j.ejor.2012.01.099" not in by_doi
        assert "10.9999/unlisted.2024.0001" not in by_doi
        assert (out_dir / "candidates.json").exists()
        assert (out_dir / "candidates.csv").exists()
        assert (out_dir / "discover_stats.json").exists()
    finally:
        srv.shutdown()


def test_discover_subcommand_is_registered_in_cli():
    r = subprocess.run([sys.executable, SCRIPT, "discover", "--help"], capture_output=True, text=True, timeout=15)
    assert r.returncode == 0
    assert "--queries" in r.stdout
    assert "--snowball-dois" in r.stdout
    assert "--preset" in r.stdout


def test_crossref_item_strips_mathml_tags_from_title():
    from runner.discover import _crossref_item_to_record

    rec = _crossref_item_to_record(
        {
            "DOI": "10.1016/j.dam.2017.05.015",
            "title": [
                'An upper bound of <mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML"><mml:mi>Δ</mml:mi></mml:math> for skiving stock'
            ],
            "ISSN": ["0166-218X"],
            "issued": {"date-parts": [[2017]]},
            "author": [{"given": "John", "family": "Martinovic"}],
            "container-title": ["Discrete Applied Mathematics"],
        },
        {"0166-218X": "DAM"},
    )
    assert rec is not None
    assert "<mml:" not in rec["title"]
    assert rec["title"] == "An upper bound of Δ for skiving stock"

