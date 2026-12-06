---
name: campus-paper-downloader
description: >-
  Batch-download authentic academic PDFs on a campus network from task lists
  (.docx, .csv, .xlsx, or DOI lists) using the user's real Chrome session via
  Chrome DevTools MCP, publisher bulk/direct endpoints (Elsevier ScienceDirect
  official pdf-token + sdfe/pdf/download ZIP, Taylor & Francis /doi/pdf/),
  strict local first-3-page content verification (pypdf title + ASCII-folded
  author check), and polite Retry-After rate-limit scheduling. Includes
  preflight campus IP and proxy split-routing checks (v2rayN/Clash DIRECT
  rules). Use whenever the user asks to bulk-download papers from a checklist,
  DOI list, or Word/Excel task file under campus network or university library
  access.
---

# Campus Paper Downloader

Streamlined, compliant workflow for batch-downloading authentic publisher PDFs
on a university campus network without disturbing the user's normal browsing,
while strictly verifying every downloaded file's first 3 pages before saving.

## Overview

This skill replaces slow, error-prone manual clicking or noisy open-web scraping
with a clean campus-network pipeline:

1. **Git backup + clean workspace layout** — never touch the original task file;
   place PDFs strictly in their target journal folders and put reports in
   `download_reports/`.
2. **Preflight campus IP & proxy split-routing check** — detect whether outbound
   traffic to publishers is hijacked by a personal proxy/TUN (e.g., v2rayN or
   Clash) and guide adding publisher-only `DIRECT` rules (after user consent and
   config backup) without interrupting Google/AI proxy traffic.
3. **Publisher native channels in background Chrome tabs** — use `chrome-devtools`
   MCP inside the user's authenticated Chrome session (`background: true` tabs so
   the user's active tab is never interrupted):
   - **Taylor & Francis (`10.1080/*`)**: polite serial `fetch('/doi/pdf/{doi}?download=true')`.
   - **Elsevier ScienceDirect (`10.1016/*`)**: Crossref PII resolution + official
     multi-article ZIP endpoints (`GET /journal/issue/pdf-token` +
     `POST /sdfe/pdf/download`) with strict hourly quota & `Retry-After` timer
     scheduling.
   - **Unsubscribed publishers (e.g., INFORMS when not held by the library)**:
     verify institutional subscription once, optionally check open author copies
     via `openalex`, otherwise annotate cleanly as unavailable.
4. **Local strict 3-page PDF verification receiver (`127.0.0.1`)** — every single
   PDF or ZIP is verified with `pypdf` across pages 1–3 (PDF magic header, page
   count, title keyword match, ASCII-folded author surname match, best-score
   matching inside multi-PDF ZIPs) before atomic rename into the target folder.

## Prerequisites & Dependencies

### Mandatory Prerequisite (for Automated Browser Mode)
To let the AI agent operate the user's real browser session without stealing
focus, the host AI client (Antigravity, Claude Code, Cursor, Codex, Cline, etc.)
**must have `chrome-devtools-mcp` connected to Chrome / Edge**:
- **MCP Server config** (universal across MCP-compatible clients):
  ```json
  {
    "mcpServers": {
      "chrome-devtools": {
        "command": "npx",
        "args": ["-y", "chrome-devtools-mcp@latest", "--browserUrl=http://127.0.0.1:9222"]
      }
    }
  }
  ```
- **Attach to an existing Chrome / Edge window**: Launch Chrome (or Edge) with
  `--remote-debugging-port=9222` (or enable Chrome's built-in
  `chrome://inspect/#remote-debugging` toggle in Chrome 136+), so `list_pages`
  sees the user's real desktop tabs.
- **No-MCP fallback**: If the user's AI client does NOT have
  `chrome-devtools-mcp` configured, do NOT fail — instruct the user to follow
  the zero-MCP **Manual Console Mode** in `README.md` (run `campus_dl.py serve`
  locally and paste the snippet from `references/publisher_playbooks.md` into
  Chrome/Edge `F12 -> Console`).

### Referenced Skills
Reference and use these existing installed skills when available rather than
reimplementing:

- **`chrome-devtools`**: Attach to the user's real desktop Chrome/Edge, open
  background tabs (`background: true`), inspect network requests, and execute
  same-origin `fetch()` calls without stealing focus.
- **`docx`**: Inspect or customize Word documents when complex formatting edits
  go beyond the built-in `annotate-docx` helper.
- **`xlsx`**: Inspect or format complex Excel workbooks when needed.
- **`openalex`** *(optional fallback)*: Only when a publisher is confirmed
  unsubscribed on campus and the user wants a lightweight check for legitimate
  open-access author manuscripts (default campus-direct mode skips slow broad
  web scraping; if parallel subagents are ever used for OA fallback, ALWAYS use
  lightweight `Model: "flash"`).

## Compliance & Safety Red Lines

- **NEVER** access shadow libraries or piracy sites (no Sci-Hub, LibGen,
  Anna's Archive, Z-Library, etc.).
- **NEVER** solve, click through, wait out, compute, or bypass any CAPTCHA,
  Cloudflare Turnstile, or Proof-of-Work gate (including ScienceDirect's
  single-article `/pdfft` `craft/challenge/pdf` PoW and HAL Anubis PoW). When
  a publisher presents a first-time human verification in Chrome, STOP and ask
  the user to complete it directly in the visible Chrome tab.
- **NEVER** modify the user's proxy software config without explicit user
  consent and a timestamped backup first, and NEVER break Google/AI proxy rules.
- **NEVER** delete or overwrite the user's original task `.docx`/`.csv`/`.xlsx`;
  initialize a Git backup checkpoint in the workspace first and write annotated
  outputs to `download_reports/`.

## Quick Start

All programmatic steps run through `scripts/campus_dl.py` via `uv run` (never
bare `python` or `python3`). Replace `<SKILL_DIR>` with the installed path of
this skill and `<WORKSPACE>` with the user's target download directory:

```powershell
# 0. Preflight campus network / DNS / proxy doctor (3 seconds on any new machine)
uv run --with certifi python "<SKILL_DIR>/scripts/campus_dl.py" diagnose

# 1. Parse task list (.docx / .csv / .xlsx / .txt DOI list) and create folders
uv run --with pypdf python "<SKILL_DIR>/scripts/campus_dl.py" parse `
  --input "<WORKSPACE>/task_list.docx" `
  --workspace "<WORKSPACE>" `
  --output "<SCRATCH>/papers.json"

# 2. Resolve Elsevier PIIs via Crossref polite pool (required --limit; 0 = all)
uv run --with httpx --with certifi python "<SKILL_DIR>/scripts/campus_dl.py" resolve-pii `
  --papers "<SCRATCH>/papers.json" `
  --output "<SCRATCH>/elsevier_piis.json" `
  --limit 0

# 3. Start local 127.0.0.1 strict PDF/ZIP verification receiver (daemon)
uv run --with pypdf python -u "<SKILL_DIR>/scripts/campus_dl.py" serve `
  --papers "<SCRATCH>/papers.json" `
  --piis "<SCRATCH>/elsevier_piis.json" `
  --workspace "<WORKSPACE>" `
  --port 18999

# 4. Full first-3-page integrity audit after downloads
uv run --with pypdf python "<SKILL_DIR>/scripts/campus_dl.py" audit `
  --papers "<SCRATCH>/papers.json" `
  --workspace "<WORKSPACE>" `
  --output "<WORKSPACE>/download_reports/audit_report.json"

# 5. Generate summary CSV/JSON and non-destructive annotated .docx copy
uv run --with pypdf python "<SKILL_DIR>/scripts/campus_dl.py" report `
  --papers "<SCRATCH>/papers.json" `
  --workspace "<WORKSPACE>" `
  --report-dir "<WORKSPACE>/download_reports"

uv run python "<SKILL_DIR>/scripts/campus_dl.py" annotate-docx `
  --input "<WORKSPACE>/task_list.docx" `
  --summary "<WORKSPACE>/download_reports/summary.json" `
  --output "<WORKSPACE>/download_reports/task_list_annotated.docx"
```

## Workflow

### Step 1: Backup & Parse Task List
1. Initialize Git in `<WORKSPACE>` if absent, add `*.pdf` and `*.part` to
   `.gitignore`, and commit the original task file as a recovery checkpoint.
2. Run `campus_dl.py parse` to extract all entries (`index`, `title`, `authors`,
   `journal_info`, `doi`, `filename`, `folder`), verify zero duplicate/illegal
   filenames, and create the target journal folders + `download_reports/`.
3. Group remaining DOIs by publisher prefix (`10.1016` Elsevier, `10.1080`
   Taylor & Francis, `10.1287` INFORMS, etc.).

### Step 2: Preflight Campus IP, DNS/QUIC & Proxy Split-Routing
Read `references/proxy_routing_guide.md` and run `campus_dl.py diagnose` FIRST
on any new machine:
1. **Bare campus network (no proxy) cannot open ScienceDirect**: Switch IPv4
   DNS to `119.29.29.29` (backup `223.5.5.5`), disable Chrome QUIC at
   `chrome://flags/#enable-quic` -> `Disabled`, and disable IPv6 if CERNET
   IPv6 hangs.
2. **Proxy/TUN active (v2rayN/Clash)**: If `diagnose` or a background test tab
   shows an overseas datacenter IP instead of campus IP, explain clearly and—
   only with user consent + config backup—add publisher domains
   (`sciencedirect.com`, `elsevier.com`, `els-cdn.com`, `sciencedirectassets.com`,
   `tandfonline.com`, `taylorfrancis.com`, `informs.org`, `doi.org`) to `DIRECT`
   while leaving Google/AI proxy rules untouched.
3. Open 1 background test tab per publisher in the user's Chrome via
   `chrome-devtools` `new_page(background=True)`. If any publisher shows a
   first-time human verification gate in Chrome, STOP and ask the user to click
   through those tabs directly in their visible Chrome window.

### Step 3: Resolve PIIs & Launch Local Verification Receiver
1. If Elsevier (`10.1016/*`) papers exist, run `campus_dl.py resolve-pii`
   (`--limit 0` for all remaining Elsevier papers).
2. Start `campus_dl.py serve --port 18999` as a background daemon (`IsDaemon: true`).
   It binds strictly to `127.0.0.1` with CORS headers for Chrome same-origin
   `fetch` handoff, validates every PDF's first 3 pages before atomic save, and
   exposes live remaining queues at `GET /queue?publisher=elsevier|tf|all`.

### Step 4: Execute Publisher Playbooks (Silent Background Tabs)
Follow `references/publisher_playbooks.md` for exact JS templates:
- **Taylor & Francis (`10.1080/*`)**: Run the polite serial `/doi/pdf/{doi}?download=true`
  loop in the verified `tandfonline.com` background tab (0.7s delay). Stop
  immediately if any Cloudflare/CAPTCHA HTML or 429 occurs.
- **Elsevier ScienceDirect (`10.1016/*`)**: Navigate the verified ScienceDirect
  background tab to a journal issue page (e.g., `/journal/.../vol/.../issue/...`),
  then run batches of **20–28 PIIs** (`>= 2` required) with a **3.5s pause**
  between ZIPs via:
  1. `GET /journal/issue/pdf-token?pii=[...]`
  2. `POST /sdfe/pdf/download` (`application/x-www-form-urlencoded`, `token` + `pii`s)
  3. `POST http://127.0.0.1:18999/save_zip?indices=...`
  With 20–28 PIIs/ZIP and 3.5s pacing, 150+ PDFs routinely complete in ~2 minutes
  with zero 429s; if HTTP 429 ever occurs, always read `Retry-After` and use
  the `schedule` tool for polite cooldown resume.
- **Unsubscribed Publishers**: Verify on 1 article + university library catalog;
  do not retry 403 paywall pages. Optionally use `openalex` if the user wants
  open author copies.

### Step 5: Full 3-Page Audit, Reports & Delivery
1. Run `campus_dl.py audit` across all target folders to verify every PDF on
   disk (`flagged_issues == 0`). Inspect any flagged file's first 3 pages
   manually and delete any mismatch (presentation slides, conference short
   versions, wrong repository attachments, wrong papers by same author).
2. Run `campus_dl.py report` to write `summary.csv`, `remaining.csv`, and
   `summary.json` into `download_reports/`.
3. If the source task was a `.docx` requesting "无法下载" annotations, run
   `campus_dl.py annotate-docx` to create a clean annotated copy in
   `download_reports/` without altering the original `.docx`.
4. Stop the `campus_dl.py serve` daemon cleanly once finished.

## Utility Scripts

See `scripts/campus_dl.py --help` or `<subcommand> --help`. Every subcommand
writes JSON/CSV/DOCX output to files and prints only concise progress lines to
stdout:

- `diagnose`: Checks outbound IP/ISP, proxy settings, publisher DNS (IPv4/IPv6),
  and TCP 443 connectivity; flags both proxy-hijack and bare-campus DNS/QUIC
  issues in seconds.
- `parse`: Supports `.docx` (structured tasks & free-form DOI/title lists),
  `.csv`, `.xlsx`, and `.txt` (one DOI per line).
- `resolve-pii`: Uses polite Crossref API (`mailto:` header, monotonic
  file-locked rate limit, 5xx exponential backoff, 429 `RateLimitError` with
  full response body) plus `doi.org` redirect fallback.
- `serve`: Localhost-only HTTP server with `/ping`, `/queue`, `/save`, and
  `/save_zip`. Uses `unicodedata.normalize('NFKD')` + Polish/Nordic/German
  ASCII folding so European author surnames match reliably.
- `audit`: Batch-checks all PDFs on disk across pages 1–3 and writes a detailed
  JSON audit log (with first-3-page excerpts for any flagged files).
- `report`: Reconciles disk files against `papers.json` and emits Excel-ready
  UTF-8-BOM CSVs.
- `annotate-docx`: Non-destructively appends `（无法下载）` to undownloaded
  entries in a copy of the `.docx`.

## Rate Limiting

| Service / Publisher | Observed Limit | Enforced Strategy |
|---|---|---|
| Crossref API (`resolve-pii`) | Polite pool (~10–50 req/s) | Cross-process file-locked limiter at `8 req/s` (`time.monotonic()`), 5xx backoff, 429 raises `RateLimitError` |
| Taylor & Francis (`/doi/pdf/`) | Tolerant to gentle serial downloads | `0.7s` delay between articles; immediate abort on Cloudflare/429 |
| Elsevier ScienceDirect (`/sdfe/pdf/download`) | Burst + hourly quota on fast small batches; **20–28 PIIs/ZIP + 3.5s pacing** smoothly delivers 150+ PDFs per run; single-article `/pdfft` gated by `craft/challenge` PoW | **25–28 PIIs per ZIP**, `3.5s` gap; on HTTP 429 immediately read `Retry-After` and schedule timer; NEVER touch `/pdfft` PoW or rapid `/search/api` |

## Common Mistakes

1. **Ignoring TUN mode when bypassing proxy**: Passing `--no-proxy-server` to
   Chrome does NOT bypass v2rayN/Clash TUN adapters; publisher domains must be
   in the proxy software's `DIRECT` routing rules.
2. **Spawning Chrome from a headless agent shell**: On Windows, GUI Chrome
   launched from a non-interactive agent shell opens on an invisible WindowStation
   so the user cannot see verification prompts. Always attach to the user's real
   desktop Chrome via `chrome-devtools` MCP with `background: true` tabs.
3. **Trusting HTTP 200 or filename alone**: Institutional repos and search hits
   frequently serve cover sheets, Beamer slide decks, 6-page conference versions,
   or wrong papers by the same author. Always enforce first-3-page title +
   ASCII-folded author verification.
4. **Hitting ScienceDirect `/search/api` or `/pdfft`**: Long `title=` queries
   (>~150 chars) return HTTP 400 and rapidly trigger a 429 cooldown; `/pdfft`
   is gated by a PoW challenge. Always use `/journal/issue/pdf-token` +
   `/sdfe/pdf/download` with `>= 2` PIIs.
5. **Inheriting heavy reasoning models for OA fallback subagents**: If subagents
   are ever spawned for supplementary OA lookup, explicitly pass `Model: "flash"`.
