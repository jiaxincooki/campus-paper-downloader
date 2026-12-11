# Campus Paper Downloader v2.0: Hybrid Python Engine + Streaming 10-Paper QA Design

- **Date**: 2026-12-12
- **Repository**: `D:\Dev\Workspace\campus-paper-downloader`
- **Status**: Approved for Implementation

---

## 1. Goal & Core Philosophy

Upgrade `campus-paper-downloader` from v1.6 (where an AI agent manually drove Chrome DevTools MCP turn-by-turn or users pasted JS into F12 Console) to **v2.0**, combining the strengths of AI agents and deterministic Python automation into the fastest, most reliable workflow:

1. **AI handles arbitrary messy inputs**: Any document format (`.docx`, `.xlsx`, `.csv`, `.pdf` references, pasted text, mixed Chinese/English tables) is understood by the main AI agent and exported into one canonical `manifest.json` (while preserving `campus_dl.py parse` for clean structured files).
2. **Deterministic Python engine handles high-speed downloading**: `campus_dl.py engine` runs dual-track concurrency (pure HTTP workers in parallel with a single-owner Playwright `connect_over_cdp` connection to the user's real desktop Chrome), using 3 MiB chunked transfer over CDP WebSocket to eliminate Chrome 142+ Local Network Access (LNA) prompts, MCP 8 MB frame crashes, and Node.js/`serve` overhead.
3. **Streaming 10-paper QA subagent closes the zero-defect loop**: Every 10 landed PDFs (and final tail), the engine emits an atomic QA batch packet (`.cache/qa_batches/batch_NNN.json`) containing metadata, Page-1 text excerpts, verifier scores, SHA-256 duplicate checks, and pre-rendered Page-1 PNG thumbnails for scanned/borderline PDFs. A persistent `Model: "flash"` QA subagent consumes batches concurrently via `qa-next` / `qa-verdict`, quarantining any wrong PDF immediately and raising an early-stop alert if a batch has >= 2 wrong files.
4. **100% backward compatible**: All v1.6 subcommands (`diagnose`, `parse`, `resolve-pii`, `resolve-ieee`, `serve`, `audit`, `report`, `annotate-docx`) remain intact.

---

## 2. File Structure & Component Boundaries

```text
D:\Dev\Workspace\campus-paper-downloader\
├── pyproject.toml                         # uv project deps (pypdf, pymupdf, certifi, playwright, openpyxl; dev: pytest)
├── scripts/
│   ├── campus_dl.py                       # Existing 8 subcommands + 4 new subcommands:
│   │                                      #   prepare-manifest, engine, qa-next, qa-verdict
│   └── runner/
│       ├── __init__.py
│       ├── config.py                      # Publisher quotas, cooldown windows, Chinese OA portal patterns, exit codes
│       ├── manifest.py                    # Canonical manifest.json normalizer, CJK/publisher router, local library reuse
│       ├── state.py                       # Thread-safe persistent RunState (.cache/run_state.json) + disk reconciliation
│       ├── qa_batch.py                    # Streaming 10-paper BatchEmitter, SHA-256 dedup, PyMuPDF thumbnailer,
│       │                                  # quarantine & early-stop signal handling
│       ├── browser.py                     # Chrome CDP auto-discovery (9222 + DevToolsActivePort), Playwright wrapper,
│       │                                  # 3 MiB chunked WebSocket transfer, bring_to_front human escalation
│       ├── http_channels.py               # Pure HTTP track: Springer direct, Chinese OA portals (TLS 1.2 + curl.exe
│       │                                  # Schannel fallback + wall-clock deadline + slider guard), OpenAlex OA fallback
│       ├── browser_channels.py            # Single-owner Chrome CDP track: Elsevier 25-PII ZIP, T&F, Wiley, IEEE 2-step,
│       │                                  # SAGE China mirror, INFORMS probe, CNKI staggered multi-tab download collector
│       └── scheduler.py                   # Dual-track coordinator (HTTP threads || Chrome CDP loop), cooldown rotation,
│                                          # blocked-human fast exit (42) / cooldown exit (43) / early-stop exit (44)
├── tests/
│   ├── conftest.py                        # Synthetic PDF fixtures (valid EN, valid CJK, scanned 0-text, wrong paper)
│   ├── test_manifest_and_reuse.py         # Manifest normalization, PUA sanitization, publisher routing, local library reuse
│   ├── test_state_and_scheduler.py        # Persistence, disk reconciliation, cooldown rotation, early-stop handling
│   ├── test_qa_batch.py                   # 10-paper emission, tail flush, SHA-256 duplicate flag, thumbnail & quarantine
│   ├── test_http_channels.py              # Springer direct, Chinese OA slider guard & Magtech/AllJournals parsing, OpenAlex
│   ├── test_browser_and_channels.py       # CDP discovery, chunked transfer reassembly, Elsevier/TF/IEEE/CNKI state transitions
│   └── test_cli_integration.py            # End-to-end CLI subcommands (prepare-manifest, engine dry/mock, qa-next, qa-verdict)
├── SKILL.md                               # Updated v2.0 hybrid workflow (AI -> engine -> 10-paper flash QA -> deliver)
└── README.md                              # Updated v2.0 documentation
```

---

## 3. Canonical Data Contracts

### 3.1 `manifest.json` (produced by AI or `prepare-manifest`)
Each entry is normalized into:
```json
{
  "index": 1,
  "title": "Flexible job-shop scheduling with ...",
  "authors": "Zhang, San; Li, Si",
  "year": "2024",
  "journal_info": "European Journal of Operational Research, 312(1), 1-15",
  "doi": "10.1016/j.ejor.2023.08.001",
  "url": "https://doi.org/10.1016/j.ejor.2023.08.001",
  "pdf_url": "",
  "cnki_url": "",
  "folder": "EJOR",
  "filename": "2024_Zhang_Flexible_job_shop_scheduling.pdf",
  "lang": "en",
  "publisher": "elsevier"
}
```
Normalization guarantees:
- Strips Founder PUA characters (`\ue000-\uf8ff`) from `title`, `authors`, `url`, `filename`.
- Deduplicates `filename` collisions within the same `folder` by appending `_<index>`.
- Auto-classifies `publisher`: `elsevier`, `tf`, `springer`, `wiley`, `ieee`, `sage`, `informs`, `cn_oa`, `cnki`, `other`.
  - Chinese papers (CJK title or Chinese journal/domain) with a known clean OA portal URL/journal route to `cn_oa` first (falling back automatically to `cnki` on miss or slider guard); otherwise route to `cnki`.

### 3.2 `run_state.json` (`.cache/run_state.json`)
```json
{
  "version": 2,
  "engine_status": "running",
  "papers": {
    "1": {
      "status": "downloaded",
      "channel": "elsevier",
      "path": "EJOR/2024_Zhang_Flexible_job_shop_scheduling.pdf",
      "sha256": "...",
      "pages": 15,
      "verify_msg": "ok(kw=6/6,auth=2/2)",
      "qa_status": "pending",
      "attempts": 1,
      "last_error": ""
    }
  },
  "channels": {
    "ieee": {
      "status": "cooling",
      "cooling_until_epoch": 1765470000.0,
      "window_count": 10,
      "last_reason": "ieee_window_10_reached"
    },
    "elsevier": {
      "status": "paused_until_utc_midnight",
      "resume_after_utc": "2026-12-13T00:00:00Z",
      "last_reason": "http_204_daily_quota"
    }
  }
}
```
On every startup, `RunState.reconcile_disk(workspace)` checks existing PDFs on disk so interrupted runs never re-download verified files and removed/quarantined files are re-queued automatically.

### 3.3 Streaming QA Batches (`.cache/qa_batches/batch_NNN.json`)
Emitted atomically every `batch_size` (default `10`) newly landed PDFs and flushed on engine pause/exit:
```json
{
  "batch_id": 1,
  "created_at_utc": "2026-12-12T00:45:00Z",
  "items": [
    {
      "index": 1,
      "title": "...",
      "authors": "...",
      "journal_info": "...",
      "lang": "zh",
      "relative_path": "CIMS/...",
      "size_bytes": 1824000,
      "pages": 12,
      "sha256": "...",
      "duplicate_of_index": null,
      "verify_ok": true,
      "verify_msg": "ok_pymupdf(p1_bg=11/12,lcs=0.88,auth=3/3)",
      "page1_excerpt": "...",
      "needs_visual": false,
      "thumbnail_path": ""
    }
  ]
}
```
When `needs_visual` is `true` (low CJK/EN text extraction, `auth=0`, page count `<4` or `>65`, or `duplicate_of_index` not null), `BatchEmitter` automatically renders Page 1 via PyMuPDF (`dpi=150`) to `.cache/qa_batches/thumbnails/p1_<index>.png`.

---

## 4. Dual-Track Execution, Chunked Transfer & Error Handling

### 4.1 Chrome CDP Auto-Discovery & Zero-LNA Transfer (`browser.py`)
1. Discovery order:
   - Explicit `--cdp-url`
   - `http://127.0.0.1:9222/json/version` (classic `--remote-debugging-port=9222`)
   - Chrome 136+ / Edge `DevToolsActivePort` under `%LOCALAPPDATA%\Google\Chrome\User Data\DevToolsActivePort` and `%LOCALAPPDATA%\Microsoft\Edge\User Data\DevToolsActivePort` (constructs `ws://127.0.0.1:<port><ws_path>`)
2. Chunked fetch transfer (eliminates Chrome 142+ LNA prompts & 8 MB MCP frame cap):
   - Same-origin `fetch()` runs inside the publisher's real Chrome background tab with `AbortController` timeout (`25s` single PDF, `45s` Elsevier ZIP).
   - Response bytes are stored transiently in `window.__cpdBuf[token]` as a `Uint8Array`, returned to Python in `3 MiB` base64 slices (~4 MiB per CDP frame), and deleted immediately in `finally`.
   - Python decodes bytes in memory and runs `PDFVerifier.verify_bytes` / `PDFVerifier.match_zip_entry` directly before `save_atomic`.

### 4.2 Dual-Track Concurrency & Smart Cooldown Rotation (`scheduler.py`)
- **HTTP Track** (runs concurrently in background worker threads):
  - `springer`: 2 workers, `0.5s` gap, `/content/pdf/{doi}.pdf`.
  - `cn_oa`: 1 polite worker pool per independent journal domain (max 3 workers/domain, wall-clock 120s stream deadline, `ProxyHandler({})`, TLSv1.2 + `OP_LEGACY_SERVER_CONNECT`, Windows `curl.exe --noproxy *` fallback on OpenSSL 3 EOF). Immediately trips circuit breaker on `/_guard/html.js` slider HTML and re-routes remaining items of that domain to `cnki`.
  - `openalex_oa`: polite API lookup (`10 req/s` cap) for unsubscribed publishers (e.g., INFORMS after 1-article 403 probe).
- **Single-Owner Chrome CDP Track** (never shares CDP across concurrent subagents):
  - Rotates across ready publishers in priority order: `tf` -> `wiley` -> `sage` -> `elsevier` -> `ieee` -> `informs` (1-article probe) -> `cnki`.
  - Enforces all verified v1.6 quotas:
    - `elsevier`: 25 PIIs/ZIP, `6.5s` pause, <= 175/window; `403 CPE00001` -> 18 min cooldown; stale-session `403` -> human foreground click; `204`/0-byte -> `paused_until_utc_midnight` stop.
    - `ieee`: 2-step `stamp.jsp` -> `<iframe src>` -> PDF, `3.5s` gap, max 10/window, `/?denied=` -> 18 min cooldown.
    - `tf`: 2 workers (async inside tab), `0.8s` gap.
    - `wiley`: serial `1.0s` gap.
    - `sage`: open article page on `sage.cnpereading.com`, intercept `/website/journal/download?articleId=...`.
    - `cnki`: staggered 3–4 background tabs opening `abstract` -> same-tab `window.location.href = #pdfDown.href` (`1.8s` gap, groups of 4), monitoring Chrome's real `download.default_directory`, strict Page-1 author + PyMuPDF check + cleanup of raw Downloads file.
  - **Cooldown Rotation**: When `ieee` or `elsevier` enters 18-min cooldown, the Chrome loop immediately switches to other `ready` Chrome channels instead of idling. Only when all remaining Chrome channels are cooling does it wait (countdown) or exit cleanly with code `43` if `--no-wait` is set.

### 4.3 Standard Exit Codes (Clean Agent & Terminal Contract)
- `0`: All runnable items finished (check `download_reports/summary.json` for any unsubscribed/unavailable items).
- `42`: **Human action required** (Cloudflare/Turnstile, CNKI puzzle CAPTCHA, stale ScienceDirect session, or Chrome CDP unreachable). Tab is brought to front and `.cache/blocked.json` records exact reason & resume instructions. When `--interactive` is passed, waits for Enter in terminal and resumes in-process instead of exiting.
- `43`: **All remaining channels cooling / UTC quota paused** (with `--no-wait` or ScienceDirect `HTTP 204` daily cap).
- `44`: **QA Early-Stop Alert** (`.cache/qa_stop_signal.json` raised by the streaming QA subagent after >= 2 wrong files in a batch).
- `1`: Fatal configuration or unexpected runtime error.

---

## 5. Streaming QA Loop & Compliance Guardrails

- **Local Library Reuse (`--local-library`)**: Before any network request, scans specified directories for existing PDFs, verifies candidate matches with `PDFVerifier`, and atomically copies verified matches into the task workspace (emitting them into QA batches too for 100% unified sign-off).
- **Compliance Red Lines (Enforced in Code)**:
  - Zero shadow libraries or piracy endpoints.
  - Zero CAPTCHA/Turnstile/PoW/slider bypasses — every guard immediately stops its channel and escalates cleanly.
  - Never modifies original `.docx`/`.csv`/`.xlsx` input files.
  - Never passes Chinese PDFs with `auth=0` when authors are known; routes uncertain/scanned PDFs to `needs_visual: true` with Page-1 PNG thumbnail.

---

## 6. Verification & Testing Strategy

All new modules are built test-first (TDD) using `pytest` via `uv run`:
1. **Unit tests**: Manifest normalization & PUA cleanup, local library reuse, publisher routing, `RunState` persistence & disk reconciliation, `BatchEmitter` 10-paper flushing / SHA-256 duplicate detection / Page-1 thumbnail rendering / quarantine / early-stop signal, Chinese OA portal HTML parsing & slider circuit breaker, Chrome `DevToolsActivePort` discovery, and 3 MiB chunk reassembly.
2. **Mock-CDP & Local HTTP Server Integration Tests**: Spin up a local test HTTP server (simulating Springer, Magtech OA, iJournals slider guard, OpenAlex) and a fake CDP browser adapter (simulating Elsevier 25-PII ZIP, `403 CPE00001`, `204` UTC cap, IEEE 10-paper window + `/?denied=`, Cloudflare challenge -> exit `42`, cooldown rotation to T&F) to verify the entire `scheduler` + `qa-next` + `qa-verdict` pipeline end-to-end.
3. **Real CLI Smoke Test**: Verify existing v1.6 subcommands (`diagnose`, `parse`, `audit`, `report`) + new v2.0 subcommands (`prepare-manifest`, `engine --help`, `qa-next`, `qa-verdict`) run cleanly under `uv`.
