"""TDD tests for v3.1: Official Elsevier/Wiley TDM pure-HTTP channels, credentials store, and pre-flight warmup."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from runner.credentials import load_tdm_credentials, mask_secret, save_tdm_credentials
from runner.http_channels import ElsevierTDMChannel, WileyTDMChannel
from runner.qa_batch import BatchEmitter
from runner.state import RunState
from runner.warmup import build_warmup_plan

SCRIPT = str(Path(__file__).resolve().parents[1] / "scripts" / "campus_dl.py")


def test_credentials_store_save_load_env_override_and_masking(tmp_path: Path, monkeypatch):
    cred_file = tmp_path / "creds.json"
    monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
    monkeypatch.delenv("ELSEVIER_INSTTOKEN", raising=False)
    monkeypatch.delenv("WILEY_TDM_TOKEN", raising=False)

    save_tdm_credentials(
        elsevier_api_key="els_secret_1234567890",
        wiley_tdm_token="11111111-2222-3333-4444-555555555555",
        cred_path=cred_file,
    )
    loaded = load_tdm_credentials(cred_path=cred_file)
    assert loaded["elsevier_api_key"] == "els_secret_1234567890"
    assert loaded["wiley_tdm_token"] == "11111111-2222-3333-4444-555555555555"

    # Env var overrides stored file cleanly
    monkeypatch.setenv("WILEY_TDM_TOKEN", "env-override-token-9999")
    loaded2 = load_tdm_credentials(cred_path=cred_file)
    assert loaded2["wiley_tdm_token"] == "env-override-token-9999"
    assert mask_secret("els_secret_1234567890").startswith("els_")
    assert "secret" not in mask_secret("els_secret_1234567890")


def test_wiley_tdm_channel_downloads_pure_http_and_falls_back_to_browser_on_403(tmp_path: Path, pdf_factory):
    pdf1 = pdf_factory("A Comparative Review of 3D Container Loading Algorithms\nAuthor: Xiaozhou Zhao")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            tok = self.headers.get("Wiley-TDM-Client-Token", "")
            if tok != "valid-wiley-uuid":
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b"Forbidden token")
                return
            if "10.1111%2Fitor.12094" in self.path or "10.1111/itor.12094" in self.path:
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(len(pdf1)))
                self.end_headers()
                self.wfile.write(pdf1)
                return
            self.send_response(403)
            self.end_headers()

        def log_message(self, fmt, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        papers = [
            {
                "index": 1,
                "title": "A Comparative Review of 3D Container Loading Algorithms",
                "authors": "Xiaozhou Zhao",
                "doi": "10.1111/itor.12094",
                "folder": "ITOR",
                "filename": "w1.pdf",
                "publisher": "wiley_tdm",
            },
            {
                "index": 2,
                "title": "Second Wiley Paper Needing Fallback",
                "authors": "John Doe",
                "doi": "10.1111/itor.99999",
                "folder": "ITOR",
                "filename": "w2.pdf",
                "publisher": "wiley_tdm",
            },
        ]
        (tmp_path / "ITOR").mkdir()
        state = RunState.load_or_init(tmp_path, papers)
        emitter = BatchEmitter(tmp_path, state, batch_size=10)
        ch = WileyTDMChannel(
            workspace=tmp_path,
            state=state,
            emitter=emitter,
            token="valid-wiley-uuid",
            api_base=base,
            pause_seconds=0.0,
        )
        res = ch.run(papers)
        assert res["downloaded"] == 1
        assert res["rerouted_to_browser"] == 1
        assert (tmp_path / "ITOR" / "w1.pdf").read_bytes() == pdf1
        assert state.get_paper_state(2)["channel"] == "wiley"
    finally:
        srv.shutdown()


def test_elsevier_tdm_channel_downloads_full_pdf_and_circuit_breaks_on_1page_preview(tmp_path: Path, pdf_factory):
    full_pdf = pdf_factory("Bin Packing and Cutting Stock Exact Algorithms\nAuthor: Maxence Delorme", extra_pages=4)
    preview_1p = pdf_factory("Preview Only One Page Stub\nAuthor: Alice Smith", extra_pages=0)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            key = self.headers.get("X-ELS-APIKey", "")
            if key != "valid-els-key":
                self.send_response(401)
                self.end_headers()
                return
            if "j.ejor.2016.04.030" in self.path:
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.end_headers()
                self.wfile.write(full_pdf)
                return
            if "j.cor.2024.stub" in self.path:
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.end_headers()
                self.wfile.write(preview_1p)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, fmt, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        papers = [
            {
                "index": 1,
                "title": "Bin Packing and Cutting Stock Exact Algorithms",
                "authors": "Maxence Delorme",
                "doi": "10.1016/j.ejor.2016.04.030",
                "folder": "EJOR",
                "filename": "e1.pdf",
                "publisher": "elsevier_tdm",
            },
            {
                "index": 2,
                "title": "Preview Only One Page Stub",
                "authors": "Alice Smith",
                "doi": "10.1016/j.cor.2024.stub1",
                "folder": "EJOR",
                "filename": "e2.pdf",
                "publisher": "elsevier_tdm",
            },
            {
                "index": 3,
                "title": "Preview Only Second Stub",
                "authors": "Bob Lee",
                "doi": "10.1016/j.cor.2024.stub2",
                "folder": "EJOR",
                "filename": "e3.pdf",
                "publisher": "elsevier_tdm",
            },
            {
                "index": 4,
                "title": "Fourth Paper Rerouted After Circuit Break",
                "authors": "Carol Wu",
                "doi": "10.1016/j.cor.2024.rest",
                "folder": "EJOR",
                "filename": "e4.pdf",
                "publisher": "elsevier_tdm",
            },
        ]
        (tmp_path / "EJOR").mkdir()
        state = RunState.load_or_init(tmp_path, papers)
        emitter = BatchEmitter(tmp_path, state, batch_size=10)
        ch = ElsevierTDMChannel(
            workspace=tmp_path,
            state=state,
            emitter=emitter,
            api_key="valid-els-key",
            api_base=base,
            pause_seconds=0.0,
        )
        res = ch.run(papers)
        assert res["downloaded"] == 1
        assert res["rerouted_to_browser"] == 3
        assert (tmp_path / "EJOR" / "e1.pdf").read_bytes() == full_pdf
        # Must NEVER save 1-page preview stubs; all 3 remaining reroute seamlessly to browser elsevier!
        assert not (tmp_path / "EJOR" / "e2.pdf").exists()
        assert state.get_paper_state(2)["channel"] == "elsevier"
        assert state.get_paper_state(3)["channel"] == "elsevier"
        assert state.get_paper_state(4)["channel"] == "elsevier"
    finally:
        srv.shutdown()


def test_warmup_plan_selects_only_needed_browser_sites_and_skips_tdm_configured(tmp_path: Path):
    papers = [
        {"index": 1, "title": "Springer Paper", "authors": "A", "doi": "10.1007/s10479-024-0001-x", "folder": "F", "filename": "1.pdf", "publisher": "springer"},
        {"index": 2, "title": "Elsevier Paper", "authors": "B", "doi": "10.1016/j.ejor.2024.0001", "folder": "F", "filename": "2.pdf", "publisher": "elsevier"},
        {"index": 3, "title": "TF Paper", "authors": "C", "doi": "10.1080/00207543.2024.11111", "folder": "F", "filename": "3.pdf", "publisher": "tf"},
        {"index": 4, "title": "Wiley Paper", "authors": "D", "doi": "10.1111/itor.12094", "folder": "F", "filename": "4.pdf", "publisher": "wiley"},
        {"index": 5, "title": "INFORMS Paper", "authors": "E", "doi": "10.1287/ijoc.2024.0001", "folder": "F", "filename": "5.pdf", "publisher": "informs"},
    ]
    # Without TDM tokens -> needs elsevier + tf + wiley (skips springer & informs!)
    plan_no_tdm = build_warmup_plan(
        papers,
        pii_map={"10.1016/j.ejor.2024.0001": "S0377221724000011"},
        tdm_creds={},
    )
    channels_1 = [item["channel"] for item in plan_no_tdm["targets"]]
    assert channels_1 == ["elsevier", "tf", "wiley"]
    by_ch = {item["channel"]: item for item in plan_no_tdm["targets"]}
    assert by_ch["elsevier"]["url"] == "https://www.sciencedirect.com/science/article/pii/S0377221724000011"
    assert by_ch["tf"]["url"] == "https://www.tandfonline.com/doi/full/10.1080/00207543.2024.11111"
    assert by_ch["wiley"]["url"] == "https://onlinelibrary.wiley.com/doi/10.1111/itor.12094"

    # With Wiley TDM token configured -> skips wiley! Only elsevier + tf remain!
    plan_wiley_tdm = build_warmup_plan(
        papers,
        pii_map={"10.1016/j.ejor.2024.0001": "S0377221724000011"},
        tdm_creds={"wiley_tdm_token": "uuid-123"},
    )
    assert [item["channel"] for item in plan_wiley_tdm["targets"]] == ["elsevier", "tf"]
    assert "wiley" in plan_wiley_tdm["tdm_http_channels"]


def test_v31_cli_subcommands_warmup_and_configure_tdm_are_registered():
    for cmd in ("warmup", "configure-tdm"):
        r = subprocess.run([sys.executable, SCRIPT, cmd, "--help"], capture_output=True, text=True, timeout=15)
        assert r.returncode == 0, f"{cmd} --help failed: {r.stderr}"
