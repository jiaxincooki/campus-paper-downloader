"""End-to-end CLI integration tests for v2.0 subcommands and v1.6 backward compatibility."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT = str(Path(__file__).resolve().parents[1] / "scripts" / "campus_dl.py")


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, SCRIPT, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )


def _start_http_fixture(routes: dict[str, tuple[int, str, bytes]]):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            item = routes.get(self.path)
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


def test_prepare_manifest_engine_qa_next_and_qa_verdict_e2e(tmp_path: Path, pdf_factory):
    ws = tmp_path / "task_ws"
    ws.mkdir()
    lib = tmp_path / "local_lib"
    lib.mkdir()

    # Paper 1 exists in local library; Papers 2 & 3 served via local Springer mock HTTP
    pdf1 = pdf_factory("Local Reused Job Shop Paper\nAuthor: Wei Zhang")
    pdf2 = pdf_factory("Springer Scheduling Exact Paper Two\nAuthor: Ming Li")
    pdf3 = pdf_factory("Springer Scheduling Exact Paper Three\nAuthor: Fang Wang")
    (lib / "Local_Reused_Job_Shop_Paper.pdf").write_bytes(pdf1)

    routes = {
        "/content/pdf/10.1007/s10479-024-0002-x.pdf": (200, "application/pdf", pdf2),
        "/content/pdf/10.1007/s10479-024-0003-x.pdf": (200, "application/pdf", pdf3),
    }
    srv, base = _start_http_fixture(routes)
    try:
        raw_manifest = ws / "ai_raw_manifest.json"
        raw_manifest.write_text(
            json.dumps(
                [
                    {
                        "title": "Local Reused Job Shop Paper",
                        "authors": "Wei Zhang",
                        "doi": "10.1016/j.ejor.2024.0001",
                        "folder": "EJOR",
                        "filename": "p1.pdf",
                    },
                    {
                        "title": "Springer Scheduling Exact Paper Two",
                        "authors": "Ming Li",
                        "doi": "10.1007/s10479-024-0002-x",
                        "folder": "ANOR",
                        "filename": "p2.pdf",
                    },
                    {
                        "title": "Springer Scheduling Exact Paper Three",
                        "authors": "Fang Wang",
                        "doi": "10.1007/s10479-024-0003-x",
                        "folder": "ANOR",
                        "filename": "p3.pdf",
                    },
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        # 1. prepare-manifest with local library reuse
        r_prep = _run_cli(
            "prepare-manifest",
            "--input",
            str(raw_manifest),
            "--workspace",
            str(ws),
            "--local-library",
            str(lib),
        )
        assert r_prep.returncode == 0, r_prep.stderr
        assert (ws / "EJOR" / "p1.pdf").exists()

        # 2. engine downloads Springer items purely over HTTP (no Chrome required!) & emits QA batch (size=2)
        r_eng = _run_cli(
            "engine",
            "--manifest",
            str(ws / ".cache" / "manifest.json"),
            "--workspace",
            str(ws),
            "--batch-size",
            "2",
            "--springer-base-url",
            base,
            "--no-wait",
        )
        assert r_eng.returncode == 0, r_eng.stderr + r_eng.stdout
        assert (ws / "ANOR" / "p2.pdf").exists()
        assert (ws / "ANOR" / "p3.pdf").exists()
        assert (ws / "download_reports" / "summary.json").exists()

        # 3. qa-next pops batch 1
        r_next = _run_cli("qa-next", "--workspace", str(ws))
        assert r_next.returncode == 0, r_next.stderr
        nxt = json.loads(r_next.stdout)
        assert nxt["status"] == "ready"
        assert nxt["batch"]["batch_id"] == 1
        assert len(nxt["batch"]["items"]) == 2

        # 4. qa-verdict fails 2 papers -> quarantines & triggers early-stop
        idxs = [it["index"] for it in nxt["batch"]["items"]]
        r_verd = _run_cli(
            "qa-verdict",
            "--workspace",
            str(ws),
            "--batch",
            "1",
            "--fail",
            f"{idxs[0]}:wrong_title,{idxs[1]}:duplicate",
        )
        assert r_verd.returncode == 0, r_verd.stderr
        verd = json.loads(r_verd.stdout)
        assert verd["early_stop_triggered"] is True

        # 5. Re-running engine while early-stop signal is active MUST exit 44 immediately
        r_stop = _run_cli(
            "engine",
            "--manifest",
            str(ws / ".cache" / "manifest.json"),
            "--workspace",
            str(ws),
            "--no-wait",
        )
        assert r_stop.returncode == 44
    finally:
        srv.shutdown()


def test_engine_exits_42_when_chrome_cdp_required_but_unreachable(tmp_path: Path):
    ws = tmp_path / "chrome_needed_ws"
    ws.mkdir()
    mf = ws / "manifest.json"
    mf.write_text(
        json.dumps(
            [
                {
                    "index": 1,
                    "title": "TF Paper Requiring Chrome",
                    "authors": "Wei Zhang",
                    "doi": "10.1080/00207543.2024.12345",
                    "folder": "IJPR",
                    "filename": "tf_1.pdf",
                }
            ]
        ),
        encoding="utf-8",
    )
    r = _run_cli(
        "engine",
        "--manifest",
        str(mf),
        "--workspace",
        str(ws),
        "--cdp-url",
        "http://127.0.0.1:1",
        "--skip-resolve",
        "--no-wait",
    )
    assert r.returncode == 42
    assert (ws / ".cache" / "blocked.json").exists()


def test_v16_subcommands_remain_registered():
    r = _run_cli("--help")
    assert r.returncode == 0
    for cmd in ("diagnose", "parse", "resolve-pii", "resolve-ieee", "serve", "audit", "report", "annotate-docx"):
        assert cmd in r.stdout
    for cmd in ("prepare-manifest", "engine", "qa-next", "qa-verdict", "resume", "launch-chrome"):
        assert cmd in r.stdout


def test_qa_next_surfaces_blocked_human_and_resume_subcommand_writes_signal(tmp_path: Path):
    cache = tmp_path / ".cache"
    cache.mkdir(parents=True)
    (cache / "blocked.json").write_text(
        json.dumps({"channel": "cnki", "reason": "cnki_puzzle_captcha"}),
        encoding="utf-8",
    )
    r_next = _run_cli("qa-next", "--workspace", str(tmp_path))
    assert r_next.returncode == 0, r_next.stderr
    data = json.loads(r_next.stdout)
    assert data["blocked"]["channel"] == "cnki"

    r_res = _run_cli("resume", "--workspace", str(tmp_path), "--note", "captcha_done")
    assert r_res.returncode == 0, r_res.stderr
    sig = json.loads((cache / "resume_signal.json").read_text(encoding="utf-8"))
    assert sig["note"] == "captcha_done"


def test_audit_splits_visually_verified_flagged_from_unverified_flagged(tmp_path: Path, pdf_factory):
    """UX-9: audit reads run_state.json so visually-passed short/scanned PDFs are separated from unverified flags."""
    ws = tmp_path / "audit_ws"
    (ws / "CAIE").mkdir(parents=True)
    (ws / ".cache").mkdir(parents=True)

    # Create a legitimate 3-page Technical Note (flagged by default min_pages=4)
    pdf3 = pdf_factory("Note on single machine scheduling\nAuthor: Jin Qian", extra_pages=2)
    (ws / "CAIE" / "note3.pdf").write_bytes(pdf3)

    papers = [
        {
            "index": 1,
            "title": "Note on single machine scheduling",
            "authors": "Jin Qian",
            "doi": "10.1016/j.cie.2023.109750",
            "folder": "CAIE",
            "filename": "note3.pdf",
            "publisher": "elsevier",
        }
    ]
    papers_path = ws / ".cache" / "manifest.json"
    papers_path.write_text(json.dumps(papers), encoding="utf-8")
    (ws / ".cache" / "run_state.json").write_text(
        json.dumps({"papers": {"1": {"status": "downloaded", "qa_status": "passed"}}}),
        encoding="utf-8",
    )
    out_audit = ws / "audit.json"
    r = _run_cli("audit", "--papers", str(papers_path), "--workspace", str(ws), "--output", str(out_audit))
    assert r.returncode == 0, r.stderr
    rep = json.loads(out_audit.read_text(encoding="utf-8"))
    assert rep["visually_verified_flagged"] == 1
    assert rep["unverified_flagged"] == 0


