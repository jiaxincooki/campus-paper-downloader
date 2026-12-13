"""End-to-end v2.0 CLI subcommands: prepare-manifest, engine, qa-next, qa-verdict."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import threading
from collections import Counter
from pathlib import Path
from typing import Any

import campus_dl
from .browser import (
    DEFAULT_CDP_PORT,
    PlaywrightCDPClient,
    discover_cdp_endpoint,
    launch_dedicated_chrome,
)
from .browser_channels import (
    run_acm_batch,
    run_cnki_batch,
    run_ebsco_batch,
    run_elsevier_batch,
    run_ieee_batch,
    run_informs_probe_or_batch,
    run_proquest_batch,
    run_sage_batch,
    run_siam_batch,
    run_tf_batch,
    run_wiley_batch,
)
from .config import (
    BROWSER_TRACK_ORDER,
    DEFAULT_QA_BATCH_SIZE,
    EXIT_BLOCKED_HUMAN,
    EXIT_OK,
    EXIT_QA_EARLY_STOP,
)
from .credentials import load_tdm_credentials, save_tdm_credentials, tdm_status_summary
from .discover import JOURNAL_PRESETS, discover_papers
from .http_channels import (
    ChineseOAPortalChannel,
    DirectOAChannel,
    ElsevierTDMChannel,
    OpenAlexOAChannel,
    SpringerDirectChannel,
    WileyTDMChannel,
)
from .warmup import build_warmup_plan, format_warmup_checklist, open_warmup_urls_in_chrome
from .manifest import normalize_manifest, reuse_from_local_libraries
from .qa_batch import (
    BatchEmitter,
    apply_qa_verdict,
    clear_qa_stop_signal,
    get_next_unreviewed_batch,
    has_qa_stop_signal,
)
from .scheduler import DualTrackScheduler, write_resume_signal
from .state import RunState


def _load_raw_items(input_path: Path) -> list[dict[str, Any]]:
    ext = input_path.suffix.lower()
    if ext == ".json":
        raw = json.loads(input_path.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            for key in ("papers", "items", "entries", "manifest"):
                if isinstance(raw.get(key), list):
                    return raw[key]
            raise RuntimeError(f"JSON object in {input_path} must contain a list under 'papers'/'items'")
        if not isinstance(raw, list):
            raise RuntimeError(f"JSON manifest in {input_path} must be a list of paper objects")
        return raw
    if ext == ".docx":
        return campus_dl.parse_docx(input_path)
    if ext == ".csv":
        return campus_dl.parse_csv(input_path)
    if ext in (".xlsx", ".xlsm"):
        return campus_dl.parse_xlsx(input_path)
    if ext == ".txt":
        return campus_dl.parse_txt(input_path)
    raise RuntimeError(f"Unsupported input format: {ext} (supported: .json, .docx, .csv, .xlsx, .txt)")


def cmd_prepare_manifest(args: argparse.Namespace) -> None:
    inp = Path(args.input)
    ws = Path(args.workspace)
    ws.mkdir(parents=True, exist_ok=True)
    out = Path(args.output) if args.output else (ws / ".cache" / "manifest.json")

    raw_items = _load_raw_items(inp)
    if not raw_items:
        raise RuntimeError(f"No paper entries found in {inp}")

    papers = normalize_manifest(raw_items, workspace=ws, create_dirs=True)
    campus_dl.write_json(papers, out)

    state = RunState.load_or_init(ws, papers)
    reused_count = 0
    lib_dirs = [Path(p) for p in (args.local_library or []) if p]
    if lib_dirs:
        reused = reuse_from_local_libraries(papers, workspace=ws, library_dirs=lib_dirs)
        for idx, info in reused.items():
            state.mark_downloaded(
                index=idx,
                channel="local_library",
                rel_path=info["rel_path"],
                sha256=info["sha256"],
                pages=info["pages"],
                verify_msg=info["verify_msg"],
                status="reused_local",
            )
        reused_count = len(reused)

    by_pub = Counter(p["publisher"] for p in papers)
    print(f"Success! Prepared canonical manifest ({len(papers)} papers) -> {out}")
    print(f"  By publisher: {dict(by_pub)} | reused_local={reused_count}")


def _ensure_elsevier_piis(
    papers: list[dict[str, Any]],
    manifest_path: Path,
    pii_path: Path,
    skip_resolve: bool,
) -> dict[str, str]:
    existing: dict[str, str] = {}
    if pii_path.exists():
        try:
            existing = json.loads(pii_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    if skip_resolve:
        return existing
    need = [
        p
        for p in papers
        if p.get("publisher") == "elsevier"
        and p.get("doi")
        and str(p.get("index", "")) not in existing
        and p["doi"] not in existing
        and p["doi"].strip().lower() not in existing
    ]
    if not need:
        return existing
    ns = argparse.Namespace(
        papers=str(manifest_path),
        output=str(pii_path),
        limit=0,
        batch_size=40,
        mailto="campus-paper-downloader@example.org",
    )
    campus_dl.cmd_resolve_pii(ns)
    if pii_path.exists():
        return json.loads(pii_path.read_text(encoding="utf-8"))
    return existing


def _ensure_ieee_arnumbers(
    papers: list[dict[str, Any]],
    manifest_path: Path,
    ieee_path: Path,
    skip_resolve: bool,
) -> dict[str, str]:
    existing: dict[str, str] = {}
    if ieee_path.exists():
        try:
            existing = json.loads(ieee_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    if skip_resolve:
        return existing
    need = [
        p
        for p in papers
        if p.get("publisher") == "ieee"
        and p.get("doi")
        and str(p.get("index", "")) not in existing
        and p["doi"] not in existing
        and p["doi"].strip().lower() not in existing
    ]
    if not need:
        return existing
    ns = argparse.Namespace(
        papers=str(manifest_path),
        output=str(ieee_path),
        limit=0,
    )
    campus_dl.cmd_resolve_ieee(ns)
    if ieee_path.exists():
        return json.loads(ieee_path.read_text(encoding="utf-8"))
    return existing


def _write_blocked_cdp(workspace: Path, reason: str) -> None:
    campus_dl.write_json(
        {
            "timestamp_utc": dt.datetime.now(tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "channel": "chrome_cdp",
            "reason": reason,
            "tab_url": "",
            "action_required": (
                "Open Chrome with --remote-debugging-port=9222 or enable chrome://inspect/#remote-debugging "
                "(Chrome 136+), then re-run engine."
            ),
        },
        workspace / ".cache" / "blocked.json",
    )


def cmd_engine(args: argparse.Namespace) -> None:
    ws = Path(args.workspace)
    ws.mkdir(parents=True, exist_ok=True)
    inp = Path(args.manifest)
    manifest_path = ws / ".cache" / "manifest.json"

    if getattr(args, "clear_qa_stop", False):
        clear_qa_stop_signal(ws)

    if has_qa_stop_signal(ws):
        print("STOPPED (code 44): QA early-stop signal active (.cache/qa_stop_signal.json). Pass --clear-qa-stop after resolving.")
        sys.exit(EXIT_QA_EARLY_STOP)

    raw_items = _load_raw_items(inp)
    papers = normalize_manifest(raw_items, workspace=ws, create_dirs=True)
    campus_dl.write_json(papers, manifest_path)

    state = RunState.load_or_init(ws, papers)
    # Reset stale blocked_human channels from a prior exited run so re-running `engine` retries them cleanly
    state.clear_blocked_human_channels()
    blocked_file = ws / ".cache" / "blocked.json"
    if blocked_file.exists():
        try:
            blocked_file.unlink()
        except Exception:
            pass
    state.reconcile_disk(ws, papers)
    emitter = BatchEmitter(workspace=ws, state=state, batch_size=args.batch_size)
    # Recover any orphan PDFs on disk whose qa_status is still 'pending' and not yet in any QA batch
    backfilled = emitter.backfill_unemitted_pending(papers)
    if backfilled:
        print(f"Backfilled {backfilled} un-audited PDF(s) on disk into streaming QA queue.", flush=True)

    # Optional local library reuse
    lib_dirs = [Path(p) for p in (args.local_library or []) if p]
    if lib_dirs:
        reused = reuse_from_local_libraries(papers, workspace=ws, library_dirs=lib_dirs)
        for idx, info in reused.items():
            paper_obj = next((p for p in papers if p["index"] == idx), None)
            state.mark_downloaded(
                index=idx,
                channel="local_library",
                rel_path=info["rel_path"],
                sha256=info["sha256"],
                pages=info["pages"],
                verify_msg=info["verify_msg"],
                status="reused_local",
            )
            if paper_obj is not None:
                emitter.record_landed(paper_obj, info["path"], info["bytes"], info["pages"], True, info["verify_msg"])

    allowed_channels: set[str] | None = None
    if args.publishers:
        allowed_channels = {x.strip().lower() for x in args.publishers.split(",") if x.strip()}
        if "informs" in allowed_channels or "sage" in allowed_channels:
            if not getattr(args, "skip_ebsco", False):
                allowed_channels.add("ebsco")
            if not getattr(args, "skip_proquest", False):
                allowed_channels.add("proquest")

    # Auto-promote Elsevier / Wiley pending items to official pure-HTTP TDM channels if user configured free API tokens
    tdm_creds = {} if getattr(args, "no_tdm", False) else load_tdm_credentials()
    if tdm_creds.get("elsevier_api_key") and (not allowed_channels or "elsevier" in allowed_channels or "elsevier_tdm" in allowed_channels):
        for p in state.pending_by_channel(papers).get("elsevier", []):
            state.reroute_paper(p["index"], "elsevier_tdm", reason="elsevier_tdm_token_active")
        if allowed_channels and "elsevier" in allowed_channels:
            allowed_channels.add("elsevier_tdm")
    if tdm_creds.get("wiley_tdm_token") and (not allowed_channels or "wiley" in allowed_channels or "wiley_tdm" in allowed_channels):
        for p in state.pending_by_channel(papers).get("wiley", []):
            state.reroute_paper(p["index"], "wiley_tdm", reason="wiley_tdm_token_active")
        if allowed_channels and "wiley" in allowed_channels:
            allowed_channels.add("wiley_tdm")

    pending = state.pending_by_channel(papers)
    if allowed_channels:
        pending = {k: v for k, v in pending.items() if k in allowed_channels}

    pii_map: dict[str, str] = {}
    ieee_map: dict[str, str] = {}
    if pending.get("elsevier") or pending.get("elsevier_tdm"):
        pii_map = _ensure_elsevier_piis(
            papers, manifest_path, ws / ".cache" / "elsevier_piis.json", skip_resolve=args.skip_resolve
        )
    if pending.get("ieee"):
        ieee_map = _ensure_ieee_arnumbers(
            papers, manifest_path, ws / ".cache" / "ieee_arnumbers.json", skip_resolve=args.skip_resolve
        )

    # Connect to Chrome CDP lazily ONLY if browser-track channels are needed
    needs_chrome = any(pending.get(ch) for ch in BROWSER_TRACK_ORDER) or bool(pending.get("cn_oa"))
    browser_client: PlaywrightCDPClient | None = None

    def _ensure_browser() -> PlaywrightCDPClient | None:
        nonlocal browser_client
        if browser_client is not None:
            return browser_client
        cdp_url = discover_cdp_endpoint(explicit_url=args.cdp_url or "")
        if not cdp_url:
            return None
        client = PlaywrightCDPClient(cdp_url=cdp_url)
        try:
            client.connect()
        except Exception:
            return None
        browser_client = client
        return browser_client

    # Eagerly verify Chrome if browser channels are already queued up-front
    has_initial_browser = any(pending.get(ch) for ch in BROWSER_TRACK_ORDER)
    if has_initial_browser and _ensure_browser() is None:
        _write_blocked_cdp(ws, f"chrome_cdp_unreachable:{args.cdp_url or 'auto'}")
        state.set_engine_status("blocked_human")
        emitter.flush_tail()
        print(
            "BLOCKED (code 42): Could not connect to desktop Chrome CDP. "
            "Enable chrome://inspect/#remote-debugging (Chrome 136+) or start Chrome with --remote-debugging-port=9222."
        )
        sys.exit(EXIT_BLOCKED_HUMAN)

    stop_event = threading.Event()

    def http_runner(channel: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        if channel == "springer":
            return SpringerDirectChannel(
                workspace=ws,
                state=state,
                emitter=emitter,
                base_url=args.springer_base_url,
                stop_event=stop_event,
            ).run(items)
        if channel == "cn_oa":
            return ChineseOAPortalChannel(
                workspace=ws,
                state=state,
                emitter=emitter,
                stop_event=stop_event,
            ).run(items)
        if channel == "direct_oa":
            return DirectOAChannel(
                workspace=ws,
                state=state,
                emitter=emitter,
                stop_event=stop_event,
            ).run(items)
        if channel == "openalex_oa":
            return OpenAlexOAChannel(
                workspace=ws,
                state=state,
                emitter=emitter,
                api_base=args.openalex_api_base,
                stop_event=stop_event,
            ).run(items)
        if channel == "wiley_tdm":
            return WileyTDMChannel(
                workspace=ws,
                state=state,
                emitter=emitter,
                token=tdm_creds.get("wiley_tdm_token", ""),
                stop_event=stop_event,
            ).run(items)
        if channel == "elsevier_tdm":
            return ElsevierTDMChannel(
                workspace=ws,
                state=state,
                emitter=emitter,
                api_key=tdm_creds.get("elsevier_api_key", ""),
                insttoken=tdm_creds.get("elsevier_insttoken", ""),
                stop_event=stop_event,
            ).run(items)
        return {"downloaded": 0, "stop_kind": "done"}

    def browser_runner(channel: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        client = _ensure_browser()
        if client is None:
            _write_blocked_cdp(ws, f"chrome_cdp_unreachable_for_{channel}")
            state.set_channel_blocked_human(channel, "chrome_cdp_unreachable")
            return {"downloaded": 0, "stop_kind": "blocked_human", "reason": "chrome_cdp_unreachable"}

        if channel == "elsevier":
            return run_elsevier_batch(client, items, pii_map, ws, state, emitter)
        if channel == "tf":
            return run_tf_batch(client, items, ws, state, emitter)
        if channel == "wiley":
            return run_wiley_batch(client, items, ws, state, emitter)
        if channel == "siam":
            return run_siam_batch(client, items, ws, state, emitter)
        if channel == "acm":
            return run_acm_batch(client, items, ws, state, emitter)
        if channel == "ieee":
            return run_ieee_batch(client, items, ieee_map, ws, state, emitter)
        if channel == "sage":
            return run_sage_batch(
                client,
                items,
                ws,
                state,
                emitter,
                enable_ebsco_fallback=not getattr(args, "skip_ebsco", False),
                enable_proquest_fallback=not getattr(args, "skip_proquest", False),
                enable_oa_fallback=not args.skip_oa,
            )
        if channel == "informs":
            return run_informs_probe_or_batch(
                client,
                items,
                ws,
                state,
                emitter,
                enable_ebsco_fallback=not getattr(args, "skip_ebsco", False),
                enable_proquest_fallback=not getattr(args, "skip_proquest", False),
                enable_oa_fallback=not args.skip_oa,
            )
        if channel == "ebsco":
            return run_ebsco_batch(
                client,
                items,
                ws,
                state,
                emitter,
                enable_oa_fallback=not args.skip_oa,
            )
        if channel == "proquest":
            return run_proquest_batch(
                client,
                items,
                ws,
                state,
                emitter,
                enable_oa_fallback=not args.skip_oa,
            )
        if channel == "cnki":
            return run_cnki_batch(client, items, ws, state, emitter)
        return {"downloaded": 0, "stop_kind": "done"}

    def _on_resume(channel: str) -> None:
        if browser_client is not None:
            browser_client.reset_tab_to_origin(channel)

    def _on_browser_detach() -> None:
        nonlocal browser_client
        if browser_client is not None:
            try:
                browser_client.close()
            finally:
                browser_client = None

    exit_code = EXIT_OK
    try:
        scheduler = DualTrackScheduler(
            workspace=ws,
            papers=papers,
            state=state,
            emitter=emitter,
            http_runner=http_runner,
            browser_runner=browser_runner,
            allowed_channels=allowed_channels,
            no_wait=args.no_wait,
            interactive=args.interactive,
            keep_alive_on_block=getattr(args, "keep_alive_on_block", False),
            stop_event=stop_event,
            on_resume_channel=_on_resume,
            on_browser_detach=_on_browser_detach,
        )
        exit_code = scheduler.run()
    finally:
        stop_event.set()
        if browser_client is not None:
            browser_client.close()
        # Always generate up-to-date summary reports on exit
        try:
            rep_ns = argparse.Namespace(
                papers=str(manifest_path),
                workspace=str(ws),
                report_dir=str(ws / "download_reports"),
            )
            campus_dl.cmd_report(rep_ns)
        except Exception as e:
            print(f"WARNING: report generation skipped ({e})", file=sys.stderr)

    print(f"Engine exited with code {exit_code} (status={state.get_engine_status()})")
    if exit_code != EXIT_OK:
        sys.exit(exit_code)


def cmd_qa_next(args: argparse.Namespace) -> None:
    ws = Path(args.workspace)
    res = get_next_unreviewed_batch(ws)
    indent = 2 if args.pretty else None
    print(json.dumps(res, ensure_ascii=False, indent=indent))


def cmd_qa_verdict(args: argparse.Namespace) -> None:
    ws = Path(args.workspace)
    passed: list[int] = []
    failed: list[dict[str, Any]] = []

    if args.verdict_file:
        payload = json.loads(Path(args.verdict_file).read_text(encoding="utf-8"))
        batch_id = int(payload.get("batch_id", args.batch or 0))
        passed = [int(x) for x in payload.get("passed_indices", [])]
        failed = list(payload.get("failed_items", []))
    else:
        if not args.batch:
            raise RuntimeError("--batch is required when --verdict-file is not provided")
        batch_id = int(args.batch)
        if args.fail:
            for tok in args.fail.split(","):
                tok = tok.strip()
                if not tok:
                    continue
                if ":" in tok:
                    idx_s, reason = tok.split(":", 1)
                else:
                    idx_s, reason = tok, "qa_rejected"
                failed.append({"index": int(idx_s.strip()), "reason": reason.strip()})

        failed_set = {int(x["index"]) for x in failed}
        if args.pass_all:
            bpath = ws / ".cache" / "qa_batches" / f"batch_{batch_id:03d}.json"
            bdata = json.loads(bpath.read_text(encoding="utf-8"))
            passed = [int(it["index"]) for it in bdata.get("items", []) if int(it["index"]) not in failed_set]
        elif args.passed:
            passed = [int(x.strip()) for x in args.passed.split(",") if x.strip() and int(x.strip()) not in failed_set]

    res = apply_qa_verdict(workspace=ws, batch_id=batch_id, passed_indices=passed, failed_items=failed)
    print(json.dumps(res, ensure_ascii=False))


def cmd_resume(args: argparse.Namespace) -> None:
    ws = Path(args.workspace)
    sig = write_resume_signal(ws, note=args.note or "")
    print(json.dumps({"ok": True, "signal_path": str(sig), "note": args.note or ""}, ensure_ascii=False))


def cmd_launch_chrome(args: argparse.Namespace) -> None:
    profile = Path(args.profile_dir) if args.profile_dir else None
    info = launch_dedicated_chrome(port=args.port, profile_dir=profile, start_url=args.url)
    print(json.dumps(info, ensure_ascii=False))


def cmd_discover(args: argparse.Namespace) -> None:
    issn_map: dict[str, str] = {}
    if args.preset:
        preset_key = args.preset.strip().lower()
        if preset_key not in JOURNAL_PRESETS:
            raise RuntimeError(f"Unknown preset '{preset_key}'. Available: {', '.join(sorted(JOURNAL_PRESETS))}")
        issn_map.update(JOURNAL_PRESETS[preset_key])
    if args.issns:
        for tok in args.issns.split(","):
            tok = tok.strip()
            if not tok:
                continue
            if ":" in tok:
                issn, abbr = tok.split(":", 1)
                issn_map[issn.strip()] = abbr.strip()
            else:
                issn_map[tok] = tok
    if not issn_map:
        issn_map.update(JOURNAL_PRESETS["or-ie"])

    queries = [q.strip() for q in (args.queries or "").split(",") if q.strip()]
    snowball = [d.strip() for d in (args.snowball_dois or "").split(",") if d.strip()]
    if not queries and not snowball:
        raise RuntimeError("Provide at least one of --queries or --snowball-dois.")

    out_dir = Path(args.output_dir)
    bib_path = Path(args.exclude_bib) if args.exclude_bib else None
    res = discover_papers(
        queries=queries,
        issn_map=issn_map,
        year_from=args.year_from,
        year_to=args.year_to,
        output_dir=out_dir,
        snowball_dois=snowball,
        existing_bib=bib_path,
        mailto=args.mailto,
        openalex_api_key=args.openalex_key,
        broad_query=args.broad,
        rows_per_query=args.rows_per_query,
        enable_openalex=not args.skip_openalex,
        enable_s2_enrich=not args.skip_s2_enrich,
    )
    st = res["stats"]
    print(
        f"Success! Discovered {st['total_candidates']} unique papers ({args.year_from}-{args.year_to}) -> {out_dir}\n"
        f"  New (not in bib): {st['new_not_in_bib']} | In existing bib: {st['in_existing_bib']} | With abstract: {st['with_abstract']}\n"
        f"  By source: {st['by_source']}\n"
        f"  By journal: {st['by_journal']}"
    )


def cmd_warmup(args: argparse.Namespace) -> None:
    ws = Path(args.workspace)
    ws.mkdir(parents=True, exist_ok=True)
    manifest_in = Path(args.manifest)
    manifest_path = ws / ".cache" / "manifest.json"

    if manifest_in.suffix.lower() == ".json":
        raw = json.loads(manifest_in.read_text(encoding="utf-8-sig"))
        if isinstance(raw, list) and raw and all("publisher" in x and "index" in x for x in raw[:3]):
            papers = raw
        else:
            papers = normalize_manifest(raw, workspace=ws)
    else:
        papers = normalize_manifest(campus_dl.parse_any_input(manifest_in), workspace=ws)

    # Filter to still-pending papers if run_state.json exists
    pending_indices: set[int] | None = None
    state_path = ws / ".cache" / "run_state.json"
    if state_path.exists():
        st = RunState.load_or_init(ws, papers)
        st.reconcile_disk(ws, papers)
        pending_indices = {
            int(p["index"])
            for items in st.pending_by_channel(papers).values()
            for p in items
        }

    pii_map: dict[str, str] = {}
    pii_cache = ws / ".cache" / "elsevier_piis.json"
    if pii_cache.exists():
        try:
            pii_map = json.loads(pii_cache.read_text(encoding="utf-8"))
        except Exception:
            pii_map = {}

    tdm_creds = {} if args.ignore_tdm else load_tdm_credentials()
    plan = build_warmup_plan(
        papers,
        pii_map=pii_map,
        tdm_creds=tdm_creds,
        pending_only_indices=pending_indices,
    )
    opened = False
    if args.open and plan["targets"]:
        opened = open_warmup_urls_in_chrome([t["url"] for t in plan["targets"]])
    plan["opened_in_browser"] = opened

    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    else:
        print(format_warmup_checklist(plan))
        if args.open and plan["targets"]:
            print(f"\nOpened {len(plan['targets'])} clean warmup tab(s) in Chrome (NO Playwright attached).")


def cmd_configure_tdm(args: argparse.Namespace) -> None:
    cred_path = Path(args.credentials_file) if args.credentials_file else None
    if args.elsevier_key is not None or args.elsevier_insttoken is not None or args.wiley_token is not None:
        saved = save_tdm_credentials(
            elsevier_api_key=args.elsevier_key,
            elsevier_insttoken=args.elsevier_insttoken,
            wiley_tdm_token=args.wiley_token,
            cred_path=cred_path,
        )
        print(f"Saved TDM credentials outside workspace -> {saved}")
    summary = tdm_status_summary(cred_path=cred_path)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def register_v2_subcommands(sub: argparse._SubParsersAction) -> dict[str, Any]:
    """Attach v2.0 subcommands cleanly to campus_dl.py's argument parser."""
    p_prep = sub.add_parser(
        "prepare-manifest",
        help="Normalize AI-exported JSON or DOCX/CSV/XLSX/TXT into canonical manifest.json (+ local library reuse)",
    )
    p_prep.add_argument("--input", required=True, help="Input .json/.docx/.csv/.xlsx/.txt file")
    p_prep.add_argument("--workspace", required=True, help="Target download root directory")
    p_prep.add_argument("--output", default="", help="Output manifest.json path (default: <workspace>/.cache/manifest.json)")
    p_prep.add_argument(
        "--local-library",
        action="append",
        default=[],
        help="Optional existing PDF library directory to scan & reuse verified PDFs before downloading (repeatable)",
    )

    p_eng = sub.add_parser(
        "engine",
        help="Run v2.0 dual-track Python download engine (HTTP parallel + Playwright CDP Chrome + streaming 10-paper QA)",
    )
    p_eng.add_argument("--manifest", required=True, help="Path to manifest.json (or .docx/.csv/.xlsx/.txt)")
    p_eng.add_argument("--workspace", required=True, help="Target download root directory")
    p_eng.add_argument(
        "--local-library",
        action="append",
        default=[],
        help="Optional local library directory to reuse verified PDFs (repeatable)",
    )
    p_eng.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_QA_BATCH_SIZE,
        help=f"Emit a streaming QA batch packet every N landed PDFs (default: {DEFAULT_QA_BATCH_SIZE})",
    )
    p_eng.add_argument("--cdp-url", default="", help="Explicit Chrome CDP URL (default: auto-discover 9222 / DevToolsActivePort)")
    p_eng.add_argument("--publishers", default="", help="Optional comma-separated publisher filter (e.g. springer,elsevier,cnki)")
    p_eng.add_argument("--no-wait", action="store_true", help="Exit 43 instead of sleeping when all channels are cooling")
    p_eng.add_argument("--interactive", action="store_true", help="Wait for Enter in terminal on CAPTCHA instead of exiting 42")
    p_eng.add_argument(
        "--keep-alive-on-block",
        action="store_true",
        help="Keep Chrome CDP connection alive on human verification (resume via `campus_dl.py resume`, avoiding extra Chrome 136+ popups)",
    )
    p_eng.add_argument("--skip-oa", action="store_true", help="Skip OpenAlex OA fallback for unsubscribed publishers")
    p_eng.add_argument(
        "--skip-ebsco",
        action="store_true",
        help="Skip campus EBSCOhost (research.ebsco.com) fallback when INFORMS/SAGE misses occur",
    )
    p_eng.add_argument(
        "--skip-proquest",
        action="store_true",
        help="Skip campus ProQuest (www.proquest.com) historical backfile fallback (pre-1998 INFORMS / 1999-2005 POM)",
    )
    p_eng.add_argument("--no-tdm", action="store_true", help="Disable official Elsevier/Wiley TDM pure-HTTP channels even if tokens are configured")
    p_eng.add_argument("--skip-resolve", action="store_true", help="Skip Crossref PII / IEEE arnumber pre-resolution")
    p_eng.add_argument("--clear-qa-stop", action="store_true", help="Clear existing .cache/qa_stop_signal.json before running")
    p_eng.add_argument("--springer-base-url", default="https://link.springer.com", help="Springer base URL override")
    p_eng.add_argument("--openalex-api-base", default="https://api.openalex.org", help="OpenAlex API base URL override")

    p_qn = sub.add_parser("qa-next", help="Read the next unreviewed streaming QA batch JSON")
    p_qn.add_argument("--workspace", required=True, help="Target download root directory")
    p_qn.add_argument("--pretty", action="store_true", help="Pretty-print JSON output")

    p_qv = sub.add_parser("qa-verdict", help="Apply QA verdict for a batch, quarantine failed PDFs, and trigger early-stop")
    p_qv.add_argument("--workspace", required=True, help="Target download root directory")
    p_qv.add_argument("--batch", type=int, default=0, help="Batch ID (e.g. 1)")
    p_qv.add_argument("--verdict-file", default="", help="Optional JSON file with batch_id, passed_indices, failed_items")
    p_qv.add_argument("--pass-all", action="store_true", help="Mark all non-failed items in the batch as passed")
    p_qv.add_argument("--passed", default="", help="Comma-separated passed paper indices")
    p_qv.add_argument("--fail", default="", help="Comma-separated failed items as index:reason (e.g. 2:wrong_title,5:duplicate)")

    p_res = sub.add_parser("resume", help="Signal a keep-alive engine process to resume after human verification in Chrome")
    p_res.add_argument("--workspace", required=True, help="Target download root directory")
    p_res.add_argument("--note", default="", help="Optional note recorded in resume_signal.json")

    p_lc = sub.add_parser(
        "launch-chrome",
        help="Optional helper to launch Chrome with --remote-debugging-port on the standard 9222 port",
    )
    p_lc.add_argument(
        "--port",
        type=int,
        default=DEFAULT_CDP_PORT,
        help=f"CDP debugging port (default: {DEFAULT_CDP_PORT})",
    )
    p_lc.add_argument("--profile-dir", default="", help="Optional custom user-data-dir")
    p_lc.add_argument("--url", default="https://www.sciencedirect.com/", help="Initial URL to open")

    p_disc = sub.add_parser(
        "discover",
        help="Discover top-journal papers by ISSN preset + queries + citation snowballing -> candidates.json/csv",
    )
    p_disc.add_argument(
        "--preset",
        default="or-ie",
        help=f"Built-in top-journal ISSN preset ({', '.join(sorted(JOURNAL_PRESETS))}; default: or-ie)",
    )
    p_disc.add_argument("--issns", default="", help="Optional extra/custom ISSNs as 'ISSN:ABBR,ISSN2:ABBR2'")
    p_disc.add_argument("--queries", default="", help="Comma-separated search phrases (e.g. 'cutting stock,skiving stock')")
    p_disc.add_argument("--snowball-dois", default="", help="Comma-separated seed DOIs for citation snowballing")
    p_disc.add_argument("--year-from", type=int, default=2016, help="Start publication year (default: 2016)")
    p_disc.add_argument("--year-to", type=int, default=2026, help="End publication year (default: 2026)")
    p_disc.add_argument("--output-dir", required=True, help="Output directory for candidates.json/csv/stats")
    p_disc.add_argument("--exclude-bib", default="", help="Optional existing .bib file to tag already-cited DOIs")
    p_disc.add_argument("--broad", action="store_true", help="Use Crossref query.bibliographic instead of query.title")
    p_disc.add_argument("--rows-per-query", type=int, default=100, help="Max rows per ISSN/query (default: 100)")
    p_disc.add_argument("--openalex-key", default="", help="Optional OpenAlex API key")
    p_disc.add_argument("--skip-openalex", action="store_true", help="Skip OpenAlex and query Crossref + snowball directly")
    p_disc.add_argument("--skip-s2-enrich", action="store_true", help="Skip Semantic Scholar batch abstract enrichment")
    p_disc.add_argument("--mailto", default="campus-paper-downloader@example.org", help="Polite pool contact email")

    p_warm = sub.add_parser(
        "warmup",
        help="10-second pre-flight browser warmup: open all needed publisher pages upfront (no Playwright attached)",
    )
    p_warm.add_argument("--manifest", required=True, help="Path to manifest.json (or .docx/.csv/.xlsx/.txt)")
    p_warm.add_argument("--workspace", required=True, help="Target download root directory")
    p_warm.add_argument("--open", action="store_true", help="Open all needed warmup URLs in normal Chrome at once")
    p_warm.add_argument("--ignore-tdm", action="store_true", help="Include Elsevier/Wiley even if TDM tokens are configured")
    p_warm.add_argument("--json", action="store_true", help="Output structured JSON warmup plan")

    p_tdm = sub.add_parser(
        "configure-tdm",
        help="Configure or inspect optional free official Elsevier / Wiley TDM API tokens (stored outside Git repos)",
    )
    p_tdm.add_argument("--elsevier-key", default=None, help="Set official Elsevier X-ELS-APIKey (dev.elsevier.com)")
    p_tdm.add_argument("--elsevier-insttoken", default=None, help="Optional Elsevier X-ELS-Insttoken")
    p_tdm.add_argument("--wiley-token", default=None, help="Set official Wiley-TDM-Client-Token UUID (onlinelibrary.wiley.com)")
    p_tdm.add_argument("--credentials-file", default="", help="Optional custom credentials file path")
    p_tdm.add_argument("--show", action="store_true", help="Print masked TDM credential readiness status")

    return {
        "prepare-manifest": cmd_prepare_manifest,
        "engine": cmd_engine,
        "qa-next": cmd_qa_next,
        "qa-verdict": cmd_qa_verdict,
        "resume": cmd_resume,
        "launch-chrome": cmd_launch_chrome,
        "discover": cmd_discover,
        "warmup": cmd_warmup,
        "configure-tdm": cmd_configure_tdm,
    }
