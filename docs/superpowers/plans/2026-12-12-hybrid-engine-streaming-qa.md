# Campus Paper Downloader v2.0 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a deterministic dual-track Python download engine (`campus_dl.py engine`) with Playwright CDP direct-to-Chrome chunked transfer, local library reuse, smart cooldown rotation, and streaming 10-paper QA batch packets (`qa-next` / `qa-verdict`) inside `D:\Dev\Workspace\campus-paper-downloader`.

**Architecture:** Modularize the new automation engine under `scripts/runner/` while keeping `scripts/campus_dl.py` 100% backward-compatible with v1.6. Use strict TDD (`pytest` via `uv run`) with real PyMuPDF-generated PDF fixtures, a local Python test HTTP server, and an injectable CDP browser client interface so every state transition and edge case is deterministically verified.

**Tech Stack:** Python 3.12+ (3.14 verified), `uv`, `pypdf`, `pymupdf`, `certifi`, `playwright` (CDP client only, no Chromium download), `openpyxl`, `pytest`.

---

## Task Overview

- [ ] **Task 1: Project `pyproject.toml`, `scripts/runner/config.py`, and shared PDF test fixtures (`tests/conftest.py`)**
- [ ] **Task 2: Canonical Manifest Normalizer, Publisher Router & Local Library Reuse (`scripts/runner/manifest.py`)**
- [ ] **Task 3: Thread-Safe Persistent RunState & Disk Reconciliation (`scripts/runner/state.py`)**
- [ ] **Task 4: Streaming 10-Paper QA Batch Emitter, PyMuPDF Thumbnailer, Quarantine & Early-Stop (`scripts/runner/qa_batch.py`)**
- [ ] **Task 5: Pure HTTP Download Channels (`scripts/runner/http_channels.py`: Springer, Chinese OA Portals w/ Slider Guard & `curl.exe` Fallback, OpenAlex OA)**
- [ ] **Task 6: Chrome CDP Discovery & 3 MiB Chunked WebSocket Transfer (`scripts/runner/browser.py`)**
- [ ] **Task 7: Browser Publisher Channels (`scripts/runner/browser_channels.py`: Elsevier 25-PII ZIP, T&F, Wiley, IEEE 2-step, SAGE China Mirror, INFORMS Probe, CNKI Staggered Multi-Tab)**
- [ ] **Task 8: Dual-Track Parallel Scheduler & Cooldown Rotation (`scripts/runner/scheduler.py`)**
- [ ] **Task 9: CLI Integration (`scripts/campus_dl.py`: `prepare-manifest`, `engine`, `qa-next`, `qa-verdict`) & End-to-End Integration Tests**
- [ ] **Task 10: Update `SKILL.md` & `README.md` to v2.0 Hybrid Streaming Workflow & Final Verification**

---

### Task 1: Project Config & Test Fixtures
**Files:**
- Create: `pyproject.toml`
- Create: `scripts/runner/__init__.py`
- Create: `scripts/runner/config.py`
- Create: `tests/conftest.py`

Deliverables:
- `pyproject.toml` listing runtime deps (`pypdf`, `pymupdf`, `certifi`, `playwright`, `openpyxl`) and dev deps (`pytest`), plus `pytest` `pythonpath = ["scripts"]`.
- `config.py`: exit codes (`EXIT_OK = 0`, `EXIT_BLOCKED_HUMAN = 42`, `EXIT_COOLING_OR_QUOTA = 43`, `EXIT_QA_EARLY_STOP = 44`), `PublisherQuota` dataclasses for `elsevier`, `tf`, `springer`, `wiley`, `ieee`, `sage`, `informs`, `cn_oa`, `cnki`, and `CHINESE_OA_PORTALS` registry (Magtech, AllJournals, SciEngine, iJournals slider-flagged).
- `tests/conftest.py`: deterministic PyMuPDF synthetic PDF builder (`make_pdf_bytes`) supporting multi-page English, multi-page Chinese (using built-in CJK or font fallback / image-only scanned PDF), wrong-title PDF, and ScienceDirect multi-PDF ZIP generator.

### Task 2: Manifest Normalizer & Local Library Reuse (TDD)
**Files:**
- Test: `tests/test_manifest_and_reuse.py`
- Create: `scripts/runner/manifest.py`

Deliverables:
- `strip_pua(text)` removing `\ue000-\uf8ff`.
- `classify_publisher(doi, url, title, journal_info, pdf_url, cnki_url)` routing Western DOIs + Chinese OA portals (`cn_oa`) + CNKI (`cnki`).
- `normalize_manifest(raw_items, workspace)` producing canonical entries with unique safe filenames, `lang` (`"zh"` / `"en"`), and created target folders.
- `reuse_from_local_libraries(papers, workspace, library_dirs)` scanning local PDF folders, matching by DOI or normalized title, verifying bytes via `campus_dl.PDFVerifier.verify_bytes`, and copying atomically via `campus_dl.save_atomic`.

### Task 3: Persistent RunState & Disk Reconciliation (TDD)
**Files:**
- Test: `tests/test_state_and_scheduler.py`
- Create: `scripts/runner/state.py`

Deliverables:
- `RunState` class backed by atomic JSON writes to `<workspace>/.cache/run_state.json`, protected by `threading.RLock`.
- Methods: `load_or_init`, `reconcile_disk`, `mark_downloaded`, `mark_failed`, `mark_unavailable`, `mark_qa_result`, `set_channel_cooling`, `set_channel_utc_paused`, `set_channel_blocked_human`, `set_channel_unsubscribed`, `channel_is_ready`, `next_cooling_wake_epoch`, `pending_by_channel`.

### Task 4: Streaming 10-Paper QA Batch Emitter & Quarantine (TDD)
**Files:**
- Test: `tests/test_qa_batch.py`
- Create: `scripts/runner/qa_batch.py`

Deliverables:
- `BatchEmitter(workspace, state, batch_size=10)`:
  - `record_landed(paper, pdf_path, pdf_bytes, pages, verify_ok, verify_msg)` computing SHA-256, detecting duplicate hashes across all landed files, extracting clean Page-1 excerpt, detecting `needs_visual`, rendering Page-1 PNG via PyMuPDF when needed, and atomically flushing `batch_NNN.json` every `batch_size` items (plus explicit `flush_tail()`).
- `get_next_unreviewed_batch(workspace)` for `qa-next`.
- `apply_qa_verdict(workspace, batch_id, passed_indices, failed_items, state)` moving failed PDFs to `.cache/quarantine/`, resetting their `RunState` to `qa_failed`, updating batch status, and writing `.cache/qa_stop_signal.json` when `len(failed_items) >= 2`.

### Task 5: Pure HTTP Channels (TDD)
**Files:**
- Test: `tests/test_http_channels.py`
- Create: `scripts/runner/http_channels.py`

Deliverables:
- `direct_http_get(url, headers, timeout, wall_clock_deadline, allow_curl_fallback)` using `ProxyHandler({})`, TLSv1.2 + `OP_LEGACY_SERVER_CONNECT`, chunked reading with strict wall-clock deadline, and Windows `curl.exe --noproxy *` Schannel fallback on OpenSSL 3 EOF errors.
- `SpringerDirectChannel`: 2 workers, `0.5s` spacing, `/content/pdf/{doi}.pdf`.
- `ChineseOAPortalChannel`: probes/parses `<meta name="citation_pdf_url">`, Magtech `downloadArticleFile.do`, AllJournals `/article/pdf/`, SciEngine `/cn/article/pdf/preview/`; detects `/_guard/html.js` slider guard immediately, trips per-domain circuit breaker, and re-routes remaining papers of that domain to `cnki`.
- `OpenAlexOAChannel`: polite rate-limited lookup (`https://api.openalex.org/works/https://doi.org/{doi}`) testing `best_oa_location` + `oa_locations` PDF URLs through `PDFVerifier`.

### Task 6: Chrome CDP Auto-Discovery & 3 MiB Chunked Transfer (TDD)
**Files:**
- Test: `tests/test_browser_and_channels.py`
- Create: `scripts/runner/browser.py`

Deliverables:
- `discover_cdp_endpoint(explicit_url, port=9222, user_data_dirs=None)` supporting explicit URL, `http://127.0.0.1:9222/json/version`, and Chrome 136+/Edge `DevToolsActivePort`.
- `BrowserFetchResult` dataclass (`ok`, `status`, `url`, `content_type`, `body_bytes`, `text_preview`, `retry_after`, `error`).
- `PlaywrightCDPClient` implementing `BrowserClient` protocol: `connect()`, `close()`, `ensure_tab(key, origin_url, background=True)`, `bring_to_front(key)`, `fetch_chunked(key, url, method, headers, body, timeout_ms, chunk_bytes=3*1024*1024)`, `navigate_and_extract(key, url, js_expr)`, `intercept_download_url(...)`.
- Pure-Python chunked transfer helper verified independently against an in-memory mock page evaluator.

### Task 7: Single-Owner Browser Publisher Channels (TDD)
**Files:**
- Test: `tests/test_browser_and_channels.py`
- Create: `scripts/runner/browser_channels.py`

Deliverables:
- Clean per-publisher handlers sharing `BrowserClient` + `RunState` + `BatchEmitter`:
  - `run_elsevier_batch`: 25 PIIs/ZIP, `6.5s` gap, <= 175/window, helper PII for 1-item tail, `403 CPE00001` -> 18m cooldown, stale-session `403` -> `BLOCKED_HUMAN`, `HTTP 204`/0-byte -> `paused_until_utc_midnight`.
  - `run_tf_batch`: polite fetch `/doi/pdf/{doi}?download=true`, `0.8s` gap, Cloudflare/403/429 -> `BLOCKED_HUMAN`.
  - `run_wiley_batch`: serial `/doi/pdfdirect/{doi}?download=true`, `1.0s` gap, Cloudflare/403 -> `BLOCKED_HUMAN`.
  - `run_ieee_batch`: 2-step `stamp.jsp` -> `<iframe src>` -> PDF, `3.5s` gap, max 10/window, missing iframe / `/?denied=` -> 18m cooldown.
  - `run_sage_batch`: article page -> `/website/journal/download?articleId=...`.
  - `run_informs_probe_or_batch`: 1-article subscription probe -> if `403`, mark `unsubscribed` and re-route remaining to `openalex_oa`; else download serially.
  - `run_cnki_batch`: staggered 3–4 background tabs navigating to `abstract` -> same-tab `window.location.href = #pdfDown.href` (`1.8s` gap, groups of 4), monitoring Chrome's real `download.default_directory`, strict `PyMuPDF` + Page-1 author verification, atomic move + Downloads cleanup; puzzle CAPTCHA / `c_m_expire` -> `bring_to_front` + `BLOCKED_HUMAN`.

### Task 8: Dual-Track Scheduler & Cooldown Rotation (TDD)
**Files:**
- Test: `tests/test_state_and_scheduler.py`
- Create: `scripts/runner/scheduler.py`

Deliverables:
- `DualTrackScheduler`:
  - Runs HTTP Track (`springer`, `cn_oa`, `openalex_oa`) in background thread pool concurrently with Single-Owner Chrome CDP Track (`tf`, `wiley`, `sage`, `elsevier`, `ieee`, `informs`, `cnki`).
  - Checks `.cache/qa_stop_signal.json` between batches/items and exits cleanly with `EXIT_QA_EARLY_STOP (44)` if triggered.
  - On `BLOCKED_HUMAN`: brings tab to front, writes `.cache/blocked.json`, flushes QA tail batch; if `--interactive`, rings bell and waits for Enter to resume; else exits with `EXIT_BLOCKED_HUMAN (42)`.
  - On channel cooldown (e.g. IEEE 18m): immediately rotates to other `ready` Chrome channels; when all remaining channels are cooling, sleeps with countdown (or exits `EXIT_COOLING_OR_QUOTA (43)` if `--no-wait` or only UTC-midnight-paused channels remain).

### Task 9: CLI Integration & E2E Tests (TDD)
**Files:**
- Modify: `scripts/campus_dl.py`
- Test: `tests/test_cli_integration.py`

Deliverables:
- Register 4 new subcommands in `campus_dl.py`:
  - `prepare-manifest` (normalize any raw JSON/DOCX/CSV/XLSX/TXT into canonical `manifest.json` + optional `--local-library` reuse)
  - `engine` (end-to-end automated dual-track run: optional preflight + PII/IEEE resolution + local library reuse + dual-track download + streaming 10-paper QA batch emission + summary report)
  - `qa-next` (pop next unreviewed QA batch JSON for the persistent `flash` QA subagent)
  - `qa-verdict` (apply QA verdict, quarantine wrong PDFs, trigger early-stop signal on >= 2 errors/batch)
- Preserve all 8 existing v1.6 subcommands untouched.

### Task 10: Update `SKILL.md` & `README.md` + Full Verification
**Files:**
- Modify: `SKILL.md`
- Modify: `README.md`

Deliverables:
- Update `SKILL.md` so AI agents follow the v2.0 hybrid workflow: (1) understand arbitrary user document -> export canonical `manifest.json`; (2) launch `campus_dl.py engine` in background + spawn 1 persistent `Model: "flash"` QA subagent consuming `qa-next` / `qa-verdict` every 10 PDFs; (3) handle exit code `42` human prompts seamlessly; (4) run final `audit` + `report` + `annotate-docx` after QA sign-off.
- Update `README.md` documenting both the v2.0 hybrid automated mode and backward-compatible manual/v1.6 modes.
- Run full `pytest` suite + CLI smoke tests and verify clean git status.
