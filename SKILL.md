---
name: campus-paper-downloader
description: >-
  v3.4 compliant campus-network top-journal discovery & batch PDF downloading
  (Triggers: 下载论文, 批量下载, 下文献, 检索并下载, 找顶刊文献, 补文献, 校园网下载,
  知网下载, CNKI, EBSCO, ProQuest, SIAM, ACM, 文献清单下载, download papers, batch download PDFs, discover literature).
  Supports topic-only discovery (OR/IE 44+, OR+ML, CS-Algo, Engineering, Routing/BPC, Scheduling presets + snowball),
  any input list, HTTP-first + TDM + CDP dual-track engine (SIAM, ACM, EBSCOhost, ProQuest backfiles/PQDT,
  INFORMS/SAGE year-aware waterfall), DirectOA + 6-source OA, and 10-paper flash QA.
---

# Campus Paper Downloader (v3.4 Discovery + HTTP-First + SIAM/ACM/EBSCO/ProQuest + Dual-Track Engine + Streaming QA)

Streamlined, compliant workflow for discovering and batch-downloading authentic
publisher PDFs on a university campus network without disturbing the user's normal
browsing, while strictly verifying every downloaded file across pages 1–3 via a
streaming 10-paper QA pipeline.

## Primary Workflow (v3.2 — Fastest, Unattended & Default)

Use this **hybrid pipeline** by default whenever the user drops any task
document (messy Word, Excel, CSV, PDF bibliography, pasted titles, or mixed CN/EN lists),
or asks to discover & download top-journal literature for a research topic without an existing list:

0. **Stage 0 (Optional — Topic-Only Mode, No Input List) — Top-Journal Discovery + Parallel `flash` Abstract Screening**
   - When the user gives a **research topic** (e.g., "last 10 years of top-journal 1D cutting stock algorithms" or "BPC + ML") instead of a list:
   - Run `campus_dl.py discover` to scan top-journal ISSN whitelists (`--preset or-ie` [44 journals incl. TS/MSOM/POM/IJOO/TRB/TRC/TRE/MOR/SIOPT], `or-ml` [OR+AI/ML], `cs-algo` [24 CS/Algorithms journals incl. JACM/SICOMP/TALG/Algorithmica/TOMS/TEVC], `engineering` [20 Engineering/Automation/Manufacturing journals incl. Automatica/TAC/TASE/TII/TIE/TITS/JMS/RCIM], `routing-bpc`, `scheduling`, or custom `--issns`) via 8-ISSN batched Crossref queries with automatic 429/5xx exponential backoff + `.cd` companion-code DOI auto-filtering + optional OpenAlex + OpenCitations/Semantic Scholar forward citation **and backward reference/co-citation** snowballing from classic seed DOIs + Semantic Scholar batch abstract enrichment, cross-checked against an existing `.bib` file (`--exclude-bib`) with `failed_requests` telemetry in `discover_stats.json`:
     ```powershell
     uv run --project "<SKILL_DIR>" python "<SKILL_DIR>/scripts/campus_dl.py" discover `
       --queries "cutting stock,one-dimensional cutting,arc-flow,branch-and-price cutting" `
       --preset or-ie `
       --year-from 2016 --year-to 2026 `
       --snowball-dois "10.1016/j.ejor.2016.04.030,10.1016/j.cor.2015.11.009" `
       --exclude-bib "<OPTIONAL_EXISTING_REFERENCE_BIB>" `
       --output-dir "<WORKSPACE>/.cache/discover"
     ```
   - Dispatch parallel `self` (`Model: "flash"`) subagents on 40–50 paper chunks of `candidates.json` to screen title + abstract (strictly exclude off-topic / wrong-dimension / false-positive keyword hits into `download_reports/excluded_candidates.csv`, and tag kept papers into clean research-direction folders + relevance tiers).
   - Export the screened table (`.csv` + `.bib`) and feed the kept JSON into Stage 1 (`prepare-manifest`) so the user can confirm before launching `engine`.

1. **Stage 1 — AI Normalizes Arbitrary Input -> Canonical `manifest.json`**
   - Read the user's input document (for clean structured `.docx`/`.csv`/`.xlsx`/`.txt`,
     pass it directly; for messy/free-form documents, extract a clean JSON array of
     `{title, authors, year, journal_info, doi, url, pdf_url, oa_pdf_url, cnki_url, folder, filename}`).
   - Initialize Git in the isolated `<WORKSPACE>` (ignore `*.pdf`, `*.part`, `.cache/`)
     and commit the original input file as a backup checkpoint.
   - Run `prepare-manifest` (strips Founder PUA chars, deduplicates filenames, preserves `oa_pdf_url`, routes direct-OA PDF URLs like JMLR/NeurIPS/ICML/AAAI/arXiv to `direct_oa`, routes slider-guarded Chinese portals straight to CNKI, and optionally reuses verified PDFs from existing lab libraries in milliseconds):
     ```powershell
     uv run --project "<SKILL_DIR>" python "<SKILL_DIR>/scripts/campus_dl.py" prepare-manifest `
       --input "<RAW_INPUT_OR_JSON>" `
       --workspace "<WORKSPACE>" `
       [--local-library "<EXISTING_LAB_LIBRARY_DIR>"]
     ```
2. **Stage 1.5 (Cold-Session / Turnstile Recommended) — 10-Second Pre-Flight Warmup (`campus_dl.py warmup`)**
   - **When to run**: On a cold browser session or whenever the manifest contains Turnstile-gated sites (`tf`, `wiley`) or `cnki` (you may skip directly to Stage 2 if the batch is Elsevier/IEEE-only and those sites are already warm in Chrome).
   - Run `warmup --open` **before** attaching Playwright CDP so Chrome opens **all** needed browser-cookie sites (1 clean HTML article URL per needed publisher—automatically skipping pure-HTTP `springer` / `direct_oa` / `cn_oa` / `informs` and skipping Elsevier/Wiley if official TDM API tokens are configured via `configure-tdm`):
     ```powershell
     uv run --project "<SKILL_DIR>" python "<SKILL_DIR>/scripts/campus_dl.py" warmup `
       --manifest "<WORKSPACE>/.cache/manifest.json" `
       --workspace "<WORKSPACE>" `
       --open
     ```
   - Because **zero Playwright CDP is attached** during `warmup`, Cloudflare Turnstile on T&F / Wiley passes in 1–2 seconds without spinning! Ask the user to spend **10 seconds upfront** clicking through the 1–3 opened tabs (ScienceDirect `View PDF`, T&F/Wiley Turnstile), then run Stage 2 completely unattended!
3. **Stage 2 — Launch Dual-Track Python Engine + Persistent `flash` 10-Paper QA Subagent in Parallel**
   - **Single-Connection Everyday Chrome Rule (CRITICAL — uses standard everyday Chrome port 9222, prevents repeated remote-debugging popups)**:
     - **Always connect to the user's everyday desktop Chrome** (`--remote-debugging-port=9222` or Chrome 136+ `chrome://inspect/#remote-debugging` -> `DevToolsActivePort`). Do NOT launch a hidden second Chrome from an agent shell (on Windows, agent-spawned Chrome runs on an invisible WindowStation).
     - **DO NOT call `chrome-devtools` MCP tools** (like `list_pages` / `new_page`) when running `campus_dl.py engine` — mixing MCP and `engine` opens two separate WebSocket clients and causes extra Chrome 136+ approval prompts!
     - **Always pass `--keep-alive-on-block`** to `engine` so the single approved CDP connection stays alive across session-refresh or CNKI puzzle blocks (`elsevier`, `cnki`): after the user confirms, run `campus_dl.py resume --workspace <WORKSPACE>` to reset the tab back to origin and resume in-place with **zero** reconnect popups! For **Cloudflare Turnstile** channels (`tf`, `wiley`), v3.2 automatically navigates to the clean HTML article page (`/doi/full/{doi}` or `/doi/{doi}`), finishes any other ready browser channels first, **immediately detaches Playwright CDP while letting background pure-HTTP tracks (`springer`, `direct_oa`, `openalex_oa`, TDM) finish cleanly without aborting**, and exits `42` so Chrome's automation banner disappears and Turnstile passes in seconds; on restart, `engine` automatically resets stale `blocked_human` channels to `ready`.
     - **Zero duplicate tabs & zero C-drive downloads**: `_create_background_page` uses Playwright's native `context.expect_page()` + orphan target cleanup (never blocking `time.sleep`), so each publisher opens at most 1 quiet background tab; `run_cnki_batch` redirects Chrome's download directory via CDP `Browser.setDownloadBehavior` into `<WORKSPACE>/.cache/cnki_downloads` and restores the user's default browser setting in `finally:`.
   - Start the deterministic Python engine (`campus_dl.py engine`) in background:
     ```powershell
     uv run --project "<SKILL_DIR>" python -u "<SKILL_DIR>/scripts/campus_dl.py" engine `
       --manifest "<WORKSPACE>/.cache/manifest.json" `
       --workspace "<WORKSPACE>" `
       --batch-size 10 `
       --keep-alive-on-block
     ```
     - **Why v3.2 beats turn-by-turn MCP scripting**: Connects directly to the user's
       everyday desktop Chrome via Playwright CDP (`127.0.0.1:9222` or Chrome 136+
       `DevToolsActivePort`, **never downloads Chromium**), transfers Elsevier 25-PII
       ZIPs & PDFs over CDP WebSocket in 3 MiB slices (**eliminating Chrome 142+ LNA
       prompts, MCP 8 MB frame crashes, and Node.js/`serve` overhead**), enforces
       **Page-1 header ordered-bigram title verification** (blocking same-author follow-up
       papers that cite an earlier title in Related Work), **bidirectional OA title similarity
       (`>= 0.72`)**, and **pre-save SHA-256 dedup across every channel**, assigns multi-PDF
       Elsevier ZIP entries via **exact Hungarian maximum-weight bipartite matching**,
       runs pure-HTTP channels (`springer`, `direct_oa`, domain-concurrent `cn_oa`, TDM,
       and the **6-source legal OA waterfall** `manifest oa_pdf_url -> Unpaywall -> OpenAlex
       -> Optimization-Online -> HAL -> arXiv`) in parallel with single-owner Chrome channels
       ordered cooldown-first (`ieee` -> `informs` -> `ebsco` -> `proquest` -> `elsevier` -> `tf` -> `wiley` -> `siam` -> `acm` -> `sage`
       -> `cnki`), automatically cascading unsubscribed INFORMS 403s (and SAGE/POM backfile misses) via a
       **year-aware optimal waterfall** (`year>=1998` INFORMS -> **EBSCOhost** 0-embargo PDF; `1986–1997` INFORMS &
       `1999–2005` POM -> **ProQuest** backfile PDF; misses -> 6-source OA),
       keeps pure-HTTP tracks running to completion even if Chrome detaches on
       Turnstile, recovers automatically from Playwright `Execution context was destroyed`
       errors, isolates single-channel errors, backfills any orphan pending PDFs on restart,
       uses cross-process locked state merging, and emits an atomic QA batch packet
       `.cache/qa_batches/batch_NNN.json` every **10 landed PDFs** (flushing tail batches
       before any cooldown or block).
   - **Immediately in the same turn**, spawn 1 persistent `self` subagent with
     `Model: "flash"` (`Role: "Streaming 10-Paper PDF QA Auditor"`):
     - Loop: run `uv run --project "<SKILL_DIR>" python "<SKILL_DIR>/scripts/campus_dl.py" qa-next --workspace "<WORKSPACE>"`.
     - If `blocked` is non-null in `qa-next` output (engine paused in `--keep-alive-on-block` mode waiting for human CAPTCHA/login): immediately notify the coordinator via `send_message` so the user can click once in Chrome and the coordinator can run `campus_dl.py resume --workspace "<WORKSPACE>"`.
     - When `status == "ready"`: audit all items in the 10-paper batch (verify title,
       authors—strict Page-1 author match for Chinese PDFs, page count, `duplicate_of_index == null`;
       visually inspect `thumbnail_path` via `read_file` whenever `needs_visual == true`),
       then commit the verdict:
       ```powershell
       uv run --project "<SKILL_DIR>" python "<SKILL_DIR>/scripts/campus_dl.py" qa-verdict `
         --workspace "<WORKSPACE>" --batch <BATCH_ID> --pass-all [--fail "<idx>:<reason>,..."]
       ```
       - Any failed PDF is atomically moved to `.cache/quarantine/` and marked `qa_failed` for re-download.
       - If >= 2 PDFs fail in one batch, `qa-verdict` writes `.cache/qa_stop_signal.json` to halt the engine immediately and prevent systemic bad downloads; notify the coordinator immediately via `send_message`.
     - When `status == "waiting"`: pause asynchronously via `schedule(DurationSeconds=20)` (never shell `sleep`) and poll `qa-next` again.
     - When `status == "all_done"`: report final zero-defect sign-off (`0 unverified / 0 disputed / 0 duplicate SHA-256`) to the coordinator.
3. **Stage 3 — Handle Engine Exit Codes Cleanly**
   - **Exit `0`**: All runnable channels completed; wait for the `flash` QA subagent's final sign-off.
   - **Exit `42` (`BLOCKED_HUMAN`)**: Read `<WORKSPACE>/.cache/blocked.json`. The engine has already brought the challenge Chrome tab to the foreground (or reported Chrome CDP is not enabled). Tell the user the exact one-click verification needed; once they confirm, re-run the exact same `campus_dl.py engine` command (disk + `.cache/run_state.json` resume seamlessly).
   - **Exit `43` (`COOLING_OR_QUOTA`)**: All remaining channels are cooling (`--no-wait`) or ScienceDirect hit its UTC daily `HTTP 204` cap. Report exact `resume_after_utc` from `.cache/run_state.json`.
   - **Exit `44` (`QA_EARLY_STOP`)**: Read `.cache/qa_stop_signal.json` & inspect `.cache/quarantine/`. Resolve the root cause before resuming with `--clear-qa-stop`.
4. **Stage 4 — Long-Tail Fallback & Final Delivery**
   - Inspect `download_reports/remaining.csv`: only obscure non-standard publishers outside the fixed engine need manual/AI Chrome fallback or OpenAlex OA lookup.
   - After QA sign-off, run `audit`, `report`, and (if source was `.docx`) `annotate-docx`.

## Overview (Publisher Channels & Legacy Compatibility)

This skill replaces slow, error-prone manual clicking or noisy open-web scraping
with a clean campus-network pipeline (supporting both the **v2.0 automated Python CDP engine** above and **v1.6 `serve` + Chrome DevTools MCP / Manual F12 Console fallback**):

1. **Git backup + isolated task directories** — never touch the original task
   file and **never mix separate task lists into one folder**; initialize Git
   checkpoints per task workspace, place PDFs strictly in their target journal
   folders, and put reports in `download_reports/`.
2. **Preflight campus IP & proxy split-routing check** — detect whether outbound
   traffic to publishers is hijacked by a personal proxy/TUN (e.g., v2rayN or
   Clash) and guide adding publisher-only `DIRECT` rules (after user consent and
   config backup) without interrupting Google/AI proxy traffic.
3. **Publisher native channels in background Chrome tabs** — use `chrome-devtools`
   MCP inside the user's authenticated Chrome session (`background: true` tabs so
   the user's active tab is never interrupted; if any publisher presents an
   interactive CAPTCHA/Cloudflare check, pop that tab to the foreground for the
   user to click once):
   - **Taylor & Francis (`10.1080/*`)**: polite `fetch('/doi/pdf/{doi}?download=true')`
     (1–2 workers, `0.8s` spacing).
   - **Elsevier ScienceDirect (`10.1016/*`)**: Crossref batch-filter PII resolution
     + official multi-article ZIP endpoints (`GET /journal/issue/pdf-token` +
     `POST /sdfe/pdf/download`) respecting 3-tier quotas (`<= 25` PIIs/ZIP,
     `6.5s–8.0s` gap, `HTTP 403 CPE00001` cooldown, and `HTTP 204` UTC daily cap).
   - **Springer Nature (`10.1007/*`)**: direct `GET /content/pdf/{doi}.pdf`
     (2 workers, `0.5s` spacing).
   - **Wiley Online Library (`10.1002/*`)**: `GET /doi/pdfdirect/{doi}?download=true`
     (serial `0.9s–1.0s` spacing).
   - **IEEE Xplore (`10.1109/*`)**: `resolve-ieee` arnumber lookup + two-step
     `GET /stamp/stamp.jsp?tp=&arnumber={arn}` -> parse `<iframe src>` -> fetch PDF,
     strictly capped at **10 articles per 15–18 minute window**.
   - **SAGE China Mirror (`sage.cnpereading.com`, e.g. *POM*)**: resolve button-triggered
     `GET /website/journal/download?articleId={id}` instead of HTML `/doi/pdf/`.
   - **Chinese Official Journal OA Portals** (Magtech `downloadArticleFile.do`,
     AllJournals `/article/pdf/`, SciEngine/university `/cn/article/pdf/preview/`):
     probe 1 article per journal first using direct Python (`ProxyHandler({})` +
     TLS 1.2 / `OP_LEGACY_SERVER_CONNECT`, falling back to Windows native
     `curl.exe` Schannel on OpenSSL 3 EOF resets); run 1 polite worker pool per
     independent journal domain concurrently, stop any portal immediately on
     slider/guard scripts (`/_guard/html.js`), and route only slider-gated or
     failed entries to CNKI.
   - **CNKI (中国知网, `kns.cnki.net`)**: screen abstracts first on `kns.cnki.net`,
     then use **staggered multi-tab navigation** (3–4 background tabs, groups of 4,
     `1.5s–2.2s` spacing) opening each article `abstract` page and triggering
     same-tab `window.location.href = #pdfDown.href` (preserves `Referer`, avoids
     `bar.cnki.net` CORS block and Chrome's single-tab multi-download silent block);
     pause on puzzle CAPTCHA (~every 18–25 papers) or `c_m_expire` (~20 min) and
     verify collected PDFs with `pypdf` + `PyMuPDF` fallback (+ visual page-1 check
     for pure scanned 2010–2011 PDFs).
   - **INFORMS (`10.1287/*`) + EBSCOhost (`research.ebsco.com`, v3.3)**:
     probes 1 article on `pubsonline.informs.org`; on 403 automatically cascades to
     campus **EBSCOhost** (auto-detecting the university's `/c/{opid}/` session, fetching
     authentic publisher-typeset PDFs via `/api/researcher-edge-aggregator/v1/records/{id}/fulltext/pdf`
     + signed `content.ebscohost.com/cds/retrieve` with zero embargo on Business Source Complete);
     if EBSCO is unsubscribed or an individual Article in Advance is not yet indexed, cleanly
     falls back to the 6-source legal OA waterfall (pass `--skip-ebsco` to disable).
4. **Local strict 3-page PDF verification receiver (`127.0.0.1`)** — every single
   PDF or ZIP is verified with `pypdf` (plus automatic `PyMuPDF` fallback for
   Chinese/CJK Founder-font PDFs when run with `--with pymupdf`) across pages 1–3
   (PDF magic header, page count, title keyword/CJK coverage, ASCII-folded author
   surname match, best-score matching inside multi-PDF ZIPs) before atomic rename
   into the target folder.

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
  Cloudflare Turnstile, F5 anti-bot HTML, or Proof-of-Work gate (including
  ScienceDirect's single-article `/pdfft` `craft/challenge/pdf` PoW and HAL Anubis
  PoW). When a publisher presents a first-time human verification in Chrome,
  STOP and pop that tab to the foreground (`background: false`) so the user can
  complete it directly in Chrome.
- **NEVER** modify the user's proxy software config without explicit user
  consent and a timestamped backup first, and NEVER break Google/AI proxy rules.
- **NEVER** delete or overwrite the user's original task `.docx`/`.csv`/`.xlsx`;
  initialize a Git backup checkpoint in each workspace first and write annotated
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

# 2a. Resolve Elsevier PIIs via Crossref polite batch filter (40 DOIs/call; --limit 0 = all)
uv run --with certifi python "<SKILL_DIR>/scripts/campus_dl.py" resolve-pii `
  --papers "<SCRATCH>/papers.json" `
  --output "<SCRATCH>/elsevier_piis.json" `
  --limit 0

# 2b. Resolve IEEE arnumbers if 10.1109/* DOIs exist (--limit 0 = all)
uv run --with certifi python "<SKILL_DIR>/scripts/campus_dl.py" resolve-ieee `
  --papers "<SCRATCH>/papers.json" `
  --output "<SCRATCH>/ieee_arnumbers.json" `
  --limit 0

# 3. Start local 127.0.0.1 strict PDF/ZIP verification receiver (daemon)
uv run --with pypdf python -u "<SKILL_DIR>/scripts/campus_dl.py" serve `
  --papers "<SCRATCH>/papers.json" `
  --piis "<SCRATCH>/elsevier_piis.json" `
  --ieee-map "<SCRATCH>/ieee_arnumbers.json" `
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
1. Keep **each separate task list in its own isolated root directory** (never
   merge multiple numbered task files into one folder). Initialize Git in each
   `<WORKSPACE>` if absent, add `*.pdf` and `*.part` to `.gitignore`, and commit
   the original task file as a recovery checkpoint.
2. Run `campus_dl.py parse` to extract all entries (`index`, `title`, `authors`,
   `journal_info`, `doi`, `filename`, `folder`), verify zero duplicate/illegal
   filenames, and create the target journal folders + `download_reports/`.
3. Group remaining DOIs by publisher prefix (`10.1016` Elsevier, `10.1080`
   Taylor & Francis, `10.1007` Springer, `10.1002` Wiley, `10.1109` IEEE,
   `10.1287` INFORMS, etc.).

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
   `tandfonline.com`, `taylorfrancis.com`, `informs.org`, `ebsco.com`, `ebscohost.com`,
   `ebsco.zone`, `epnet.com`, `ebsco.net`, `siam.org`, `acm.org`, `proquest.com`,
   `proquest.umi.com`, `doi.org`,
   `springer.com`, `springernature.com`, `ieee.org`, `wiley.com`,
   `sagepub.com`, `cnpereading.com`) to `DIRECT` while leaving Google/AI proxy
   rules untouched.
3. Open 1 background test tab per publisher in the user's Chrome via
   `chrome-devtools` `new_page(background=True)`. If any publisher shows a
   first-time human verification gate in Chrome, bring that tab to the foreground
   (`background: false` or `select_page`) and ask the user to click through it.

### Step 3: Resolve IDs & Launch Local Verification Receiver
1. If Elsevier (`10.1016/*`) papers exist, run `campus_dl.py resolve-pii`
   (`--limit 0`, uses fast Crossref 40-DOI batch filter + `doi.org` fallback).
2. If IEEE (`10.1109/*`) papers exist, run `campus_dl.py resolve-ieee` (`--limit 0`).
3. Start `campus_dl.py serve --port 18999` as a background daemon (`IsDaemon: true`).
   It runs a multi-threaded `ThreadingHTTPServer` (with 30s socket timeout so
   speculative or stalled Chrome preconnects never deadlock the server), binds
   strictly to `127.0.0.1` with CORS headers, validates every PDF's first 3 pages
   before atomic save, and exposes `/ping`, `/reload_piis`, `/queue`, `/helper_pii`,
   `/save`, `/save_zip`, and `/shutdown`.
4. **Mandatory 5-second LNA preflight before looping in Chrome**:
   On Chrome 142+, public HTTPS pages calling `fetch('http://127.0.0.1:18999/...')`
   trigger a **Local Network Access (LNA)** permission prompt. On a background tab
   (`background: true`), that prompt is invisible and hangs `fetch()` indefinitely
   until MCP times out! Before starting any batch loop, test `/ping` inside the
   publisher tab with a **5-second `AbortController` timeout**:
   - If `/ping` times out while local `curl http://127.0.0.1:18999/ping` succeeds,
     **STOP IMMEDIATELY** — bring that tab to the foreground
     (`select_page(bringToFront=True)`) and ask the user to click **Allow (允许)**
     once, or hand off the foreground **Manual Console Mode** snippet.

### Step 4: Execute Publisher Playbooks (Cross-Source Parallelism & Subagent Boundaries)
**Fail-Fast & Transparent Escalation Rule**: Wrap every browser `fetch()` in an
`AbortController` timeout (`15–25s` per article, `45s` per ZIP) and every Python
stream read in a real **wall-clock deadline** (so bandwidth-throttled servers
never hang a worker). Never burn multiple 3-minute MCP timeouts silently — if
any tab hits an LNA prompt, Cloudflare challenge, `403`/`204`, or MCP disconnect,
**stop immediately and report the exact cause & options to the user**. Never
hand-type DOIs or arnumbers into scripts; always generate queues programmatically
from `papers.json`, `ieee_arnumbers.json`, or `/queue`.

**Streaming Producer-Consumer Parallelism & Subagent Rules (边下边检流水线)**:
- **Producer Track — Run disjoint download sources simultaneously**:
  - Different publisher domains and independent channels do NOT share rate-limit
    buckets. Run pure-HTTP Python workers (e.g., Springer direct + multiple
    Chinese official journal websites, 1 polite pool per domain) in parallel
    **at the same time** as Chrome MCP browser downloads (e.g., CNKI for
    slider-gated journals, or Elsevier/T&F/Wiley tabs).
  - If a paper exists on both a CAPTCHA-free but bandwidth-throttled official
    journal website (e.g., `80–120 KB/s`) and campus CNKI (`5 MB/s`), split
    disjoint slices of the queue across both channels simultaneously (both write
    atomically via `.part` -> `os.replace` and skip already-saved files).
  - **Single Chrome MCP Owner Rule (CRITICAL)**: **NEVER** let multiple
    subagents control the same `chrome-devtools` MCP browser simultaneously —
    they fight over `select_page` focus and stack requests onto the same
    CNKI/Elsevier/IEEE IP quota and CAPTCHA counter. Keep all Chrome MCP tabs
    owned by **one** coordinator while non-browser HTTP/Python/OpenAlex tasks or
    `flash` subagents run concurrently beside it.
- **Consumer Track — Mandatory Independent QA Auditor Subagent (Zero-Defect Isolation + Zero-Wait Streaming)**:
  - **Fast path (20–50ms/PDF in Python)**: Run `PDFVerifier.verify_bytes`
    (`pypdf` + `PyMuPDF`) immediately as each file arrives. For Chinese papers,
    **strictly check Page-1 metadata zone (above `1 引言` / `0 前言`) with BOTH
    title coverage AND mandatory author match (NEVER auto-pass `auth=0` when
    authors are known — narrow subfields like FJSP share heavy title vocabulary!)**,
    and check SHA-256 duplicate hashes across saved files in `audit`.
  - **MANDATORY Independent `Model: "flash"` QA Auditor Subagent (ALL batch sizes — no skipping!)**:
    Never let the downloading coordinator solely self-certify its own output
    (self-review easily misses `ok(..., auth=0)` loopholes or subtle parameter
    bugs). On **every** download task (small or large), launch **1 persistent
    `Model: "flash"` subagent** (`Role: "Independent PDF QA Auditor"`) **in
    parallel with the very first download step** (so its 5–10s cold-start is
    completely hidden behind network download time), and feed newly landed
    files/batches to it continuously via `send_message`:
    1. **Audit raw verification metrics & script parameters**: Never trust a bare
       `ok` flag — inspect per-file `p1_bg`, `lcs`, `auth`, `pages` (vs checklist
       page range), `size_kb`, and `sha256` duplicates, and verify the parser/rules
       did not mis-split authors or silently waive anomalies.
    2. **Personally inspect every disputed, borderline, or scanned PDF**: For any
       `auth=0`, missing-author entry, borderline score, page-count mismatch, or
       scanned/Founder-font PDF, render Page 1 via PyMuPDF and visually inspect
       the image (and read raw Page-1 text) to confirm title, authors, journal,
       and year firsthand.
    3. **Independent sign-off gate**: Do NOT package/ZIP or declare completion
       until the QA Auditor independently signs off `0 unverified / 0 disputed /
       0 duplicate SHA-256`. (For very large multi-journal runs with heavy 404s,
       optionally add a second `Model: "flash"` subagent `Role: "Missing & 404
       Investigator"`.)
  - Also use parallel `Model: "flash"` subagents for independent non-browser
    pipelines (OpenAlex OA lookup, Crossref/DOI resolution, final full-disk
    audit, Word annotation, and ZIP packaging).

Follow `references/publisher_playbooks.md` for exact JS templates:
- **Taylor & Francis (`10.1080/*`)**: Run 1–2 polite workers against
  `/doi/pdf/{doi}?download=true` (`0.8s` delay). Stop immediately if any
  Cloudflare/403/429 occurs.
- **Elsevier ScienceDirect (`10.1016/*`)**: Use `/journal/issue/pdf-token` +
  `/sdfe/pdf/download` with **25 PIIs/ZIP** and **`6.5s–8.0s` pause**, capped
  at **175–200 articles per window**:
  - On `HTTP 403`: **stop immediately** and extract readable error text (`CPE00001`
    vs stale session). On a fresh background ScienceDirect tab, a first-call `403`
    (even when `/pdf-token` returns `200` and the university banner is visible)
    often resolves immediately once the user clicks **one** manual PDF download in
    a foreground ScienceDirect tab to refresh the session cookie; if it is a true
    `CPE00001` burst limit, wait **18 minutes**.
  - On `HTTP 204 No Content` (0-byte empty body while `/pdf-token` returns `200`):
    institutional IP has hit ScienceDirect's daily/long-window ZIP quota
    (servers reset on **UTC / GMT+0**). **Stop immediately** — do not keep
    retrying until UTC 00:00 (08:00 UTC+8) or next day.
- **Springer Nature (`10.1007/*`)**: **Python campus-direct fast path** (no
  Chrome needed! Verified **228/228** on campus IP) — 2 workers fetching
  `https://link.springer.com/content/pdf/{doi}.pdf` at `0.5s` delay + local
  `PDFVerifier.verify_bytes` (re-run once to pick up any transient socket timeout);
  Chrome same-origin tab also works identically.
- **Wiley (`10.1002/*`)**: Run serial `https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}?download=true`
  (`0.9s–1.0s` delay).
- **IEEE Xplore (`10.1109/*`)**: Run serial two-step `stamp.jsp` -> `<iframe src>`
  -> PDF (`3.5s` delay), **max 10 articles per 15–18 min window**. Stop immediately
  on `/?denied=` (missing iframe) and schedule an 18-minute cooldown timer.
- **SAGE China Mirror (`sage.cnpereading.com`)**: Click/intercept the `PDF`
  button's `GET /website/journal/download?articleId={id}` call rather than `/doi/pdf/`.
- **CNKI (中国知网, `kns.cnki.net`)**: Never use cross-subdomain `fetch()` on
  `bar.cnki.net` (CORS blocked), never open `bar.cnki.net` without `Referer`
  ("来源应用不正确"), and never queue multiple hidden `<iframe>` downloads on one
  tab (Chrome silently drops files after #1 despite HTTP 200). Instead, screen
  abstracts on `kns.cnki.net` first, stagger 3–4 background tabs navigating to
  each `abstract` page (`1.5s–2.2s` gap, groups of 4), trigger same-tab
  `window.location.href = #pdfDown.href`, bring 1 tab to foreground on puzzle
  CAPTCHA (~18–25 papers) or click "IP自动登录" on `c_m_expire` (~20 min), then
  collect from Chrome Downloads, verify with `pypdf` + `PyMuPDF` (visual page-1
  check for pure scanned PDFs), and clean raw Downloads files.
- **Unsubscribed Publishers**: Verify on 1 article + university library catalog;
  do not retry 403 paywall pages. Optionally run a single polite OpenAlex OA
  lookup for legitimate institutional-repository / arXiv author copies (verified
  via `PDFVerifier`, skipping HTML shells/PoW pages), otherwise annotate cleanly
  as unavailable.

### Step 5: Full 3-Page Audit, Reports & Delivery
**Non-Blocking Audit & Reporting Offload**: Always offload non-blocking side
work—such as 3-page PDF audits, PyMuPDF page-1 rendering & visual verification
of scanned/Founder-font PDFs, and diagnosing 404/missing/duplicate entries or
preparing summary reports—to parallel `Model: "flash"` subagents so the main
coordinator never stalls or blocks the active download pipeline.

1. Run `campus_dl.py audit` across all target folders to verify every PDF on
   disk. Inspect any flagged file manually:
   - Legitimate 2–3 page Research Notes / Short Communications (`too_few_pages:2|3`)
     can be confirmed via `journal_info` page ranges (`pp. 1-3`, etc.).
   - Missing spaces in original task-list titles (e.g. `combinatorialauctionmechanism`)
     can be verified by checking author matches (`auth=4/4`) and page count.
   - Delete any genuine mismatch (slides, wrong papers) and re-fetch.
2. Run `campus_dl.py report` to write `summary.csv`, `remaining.csv`, and
   `summary.json` into `download_reports/`.
3. If the source task was a `.docx` requesting "无法下载" annotations, run
   `campus_dl.py annotate-docx` to create a clean annotated copy in
   `download_reports/` without altering the original `.docx`.
4. Stop the `campus_dl.py serve` daemon cleanly via `GET http://127.0.0.1:18999/shutdown`.

## Utility Scripts

See `scripts/campus_dl.py --help` or `<subcommand> --help`. Every subcommand
writes JSON/CSV/DOCX output to files and prints only concise progress lines to
stdout:

- `warmup`: **v3.1 10-second pre-flight browser warmup** — inspects pending papers + configured
  TDM tokens, skips pure-HTTP/TDM sites, and with `--open` launches 1 clean HTML article page
  per needed browser publisher in normal Chrome (NO Playwright CDP attached so Turnstile passes
  immediately) so the user finishes all clicks upfront in 10 seconds and leaves the engine unattended.
- `configure-tdm`: **v3.1 optional official TDM API credential helper** — saves/masks free
  official `X-ELS-APIKey` (`dev.elsevier.com`) and `Wiley-TDM-Client-Token` (`onlinelibrary.wiley.com`)
  outside any Git repo (`~/.campus_paper_downloader/credentials.json`); when configured, `engine`
  runs Elsevier/Wiley on pure HTTP with automatic circuit-breaker fallback to browser channels on
  401/403/429 or Elsevier 1-page preview stubs.
- `discover`: **v3.2 generic top-journal literature discovery** — scans top-journal ISSN
  whitelists (`--preset or-ie` [42 journals] / `or-ml` / `routing-bpc` / `scheduling` / custom
  `--issns`) via 8-ISSN batched Crossref queries with 429/5xx exponential backoff + `.cd` DOI
  auto-filtering + optional OpenAlex + OpenCitations/Semantic Scholar forward citation & backward
  reference/co-citation snowballing (`--snowball-dois`) + Semantic Scholar batch abstract
  enrichment + `--exclude-bib` DOI cross-check, outputting `candidates.json`, `candidates.csv`,
  and `discover_stats.json` (with `failed_requests` telemetry).
- `prepare-manifest`: Normalizes any AI-exported `.json` or `.docx`/`.csv`/`.xlsx`/`.txt`
  into canonical `.cache/manifest.json` (strips Founder PUA chars, preserves `oa_pdf_url`,
  routes direct OA PDFs to `direct_oa`, routes Chinese OA vs CNKI, deduplicates filenames, and
  optionally reuses verified PDFs from `--local-library`).
- `engine`: **v3.3 dual-track automated runner** — runs pure-HTTP channels (`springer`,
  `direct_oa`, `cn_oa`, TDM, and 6-source `openalex_oa` incl. Unpaywall + `oa_pdf_url`) in
  parallel with single-owner Playwright CDP Chrome channels (`ieee`, `informs`, `ebsco`, `elsevier`
  25-PII ZIP with Hungarian matching, `tf`, `wiley`, `sage`, `cnki` multi-tab collector),
  automatically cascading unsubscribed `informs` 403 -> campus `ebsco` authentic publisher PDFs ->
  6-source OA (`--skip-ebsco` to bypass), enforces Page-1 header ordered-bigram title verification
  + pre-save SHA-256 dedup across all
  channels, keeps pure-HTTP tracks running to completion when Chrome detaches on Turnstile,
  uses 3 MiB WebSocket chunked transfer (zero LNA prompts, zero MCP frame limits), persists
  `.cache/run_state.json`, emits 10-paper QA batches (`.cache/qa_batches/batch_NNN.json`), and
  exits cleanly with `0` / `42` (human) / `43` (cooling or UTC 204) / `44` (QA early-stop).
  Supports `--interactive` for direct terminal use without an AI agent.
- `qa-next`: Returns the next unreviewed streaming QA batch JSON (with Page-1 excerpts,
  SHA-256 duplicate flags, and PyMuPDF Page-1 PNG thumbnails for scanned/borderline PDFs).
- `qa-verdict`: Records per-batch QA sign-off, atomically quarantines failed PDFs into
  `.cache/quarantine/`, and raises `.cache/qa_stop_signal.json` when >= 2 files fail in a batch.
- `resume`: Writes `.cache/resume_signal.json` to wake a `--keep-alive-on-block` engine in-place
  after the user finishes human verification in Chrome (resets tab to publisher origin and reuses
  the same CDP connection with zero reconnect popups).
- `launch-chrome`: Optional helper to launch Chrome on the standard `9222` debugging port if not already running.
- `diagnose`: Checks outbound IP/ISP, proxy settings, publisher DNS (IPv4/IPv6),
  and TCP 443 connectivity; flags both proxy-hijack and bare-campus DNS/QUIC
  issues in seconds.
- `parse`: Supports `.docx` (structured tasks & free-form DOI/title lists),
  `.csv`, `.xlsx`, and `.txt` (one DOI per line).
- `resolve-pii`: Uses Crossref batch filter (`40 DOIs/call` at `0.45s` gap) +
  single-DOI & `doi.org` redirect fallback with atomic JSON checkpoints.
- `resolve-ieee`: Resolves `10.1109/*` DOIs to IEEE Xplore `arnumber` IDs via
  `doi.org` redirect headers.
- `serve`: Localhost-only HTTP server with `/ping`, `/reload_piis`, `/queue`,
  `/helper_pii`, `/save`, `/save_zip`, and `/shutdown`. Uses
  `unicodedata.normalize('NFKD')` + Polish/Nordic/German ASCII folding so
  European author surnames match reliably.
- `audit`: Batch-checks all PDFs on disk across pages 1–3 and writes a detailed
  JSON audit log.
- `report`: Reconciles disk files against `papers.json` and emits Excel-ready
  UTF-8-BOM CSVs.
- `annotate-docx`: Non-destructively appends `（无法下载）` to undownloaded
  entries in a copy of the `.docx`.

## Rate Limiting & Observed Publisher Quotas

| Service / Publisher | Observed Limit / Quota | Enforced Strategy & Stop Signal |
|---|---|---|
| **Crossref API** (`resolve-pii`) | Polite pool (~10–50 req/s) | Batch filter `40 DOIs/req` (`0.45s` gap), `8 req/s` limiter, 5xx backoff, 429 raises `RateLimitError` |
| **Elsevier ScienceDirect** (`10.1016/*`) | **25 PIIs/ZIP**; burst >~225 PDFs/<10m -> `403 CPE00001` (~18m cooldown); daily IP cap (~250/day official on issue pages, ~100/day search; >~500/day -> **`HTTP 204` 0-byte** resetting on **UTC `GMT+0`**) | **25 PIIs/ZIP**, **`6.5s–8.0s` gap**, <=175–200/window; stop at once on `403` (18m cooldown) or `204/0-byte` (wait until UTC 00:00 / next day); NEVER touch `/pdfft` PoW |
| **Taylor & Francis** (`10.1080/*`) | Very generous (400+ articles smoothly); occasional Cloudflare cookie refresh after ~350–380 hits | 1–2 workers at `0.8s` delay; stop immediately on `403`/Cloudflare HTML and ask user to re-verify once |
| **IEEE Xplore** (`10.1109/*`) | **~10 articles per 15–18 min window**; #11 redirects to `/?denied=`; bare `&ref=` hits `<APM_DO_NOT_TOUCH>` | Always 2-step via `stamp.jsp` -> `<iframe src>`, serial `3.5s` delay, max **10/window**, 18m cooldown via `schedule` |
| **Springer Nature** (`10.1007/*`) | No strict throttle observed across **228/228** | Python campus-direct (or Chrome) 2 workers on `/content/pdf/{doi}.pdf` at `0.5s` delay |
| **Wiley Online Library** (`10.1002/*`) | Initial Cloudflare check per session, then smooth across 30/30 | Serial `/doi/pdfdirect/{doi}?download=true` at `0.9s–1.0s` delay |
| **SAGE China Mirror** (`sage.cnpereading.com`) | `/doi/pdf/` returns HTML shell; button triggers `articleId` endpoint | Capture `/website/journal/download?articleId=...` from article page (`1.0s` delay) |
| **Chinese Official Journal OA Portals** (Magtech / AllJournals / SciEngine) | Free direct OA PDF on most engineering/management journals; legacy IIS servers may trigger OpenSSL 3 `UNEXPECTED_EOF_WHILE_READING`; some portals throttle per-IP bandwidth (`~80–120 KB/s`, e.g., CIMS); iJournals (`jcta`) may gate PDF with `/_guard/html.js` slider | Direct Python (`ProxyHandler({})` + `TLSv1.2`/`OP_LEGACY_SERVER_CONNECT`) + native `curl.exe` Schannel fallback; 1–5 workers/domain with wall-clock stream deadline; stop immediately on slider guard and route blocked/failed items to CNKI in parallel |
| **CNKI (中国知网)** (`kns.cnki.net`) | `bar.cnki.net` blocks CORS & empty `Referer`; single-tab multi-`<iframe>` silently dropped by Chrome; puzzle CAPTCHA every **~18–25 papers**; campus session (`c_m_expire`) expires **~20 min** | 3–4 background tabs staggered navigation to `abstract` -> same-tab `#pdfDown` (`1.5s–2.2s`, groups of 4); foreground 1 tab for user puzzle slide; `PyMuPDF` + visual check for early Founder/scanned PDFs |

## Common Mistakes

1. **Mixing multiple task lists into one folder**: When a user provides numbered
   task files (Part 1, Part 2, ...), always give each task file its own root
   directory and never consolidate PDFs across tasks.
2. **Ignoring TUN mode when bypassing proxy**: Passing `--no-proxy-server` to
   Chrome does NOT bypass v2rayN/Clash TUN adapters; all publisher domains must
   be in the proxy software's `DIRECT` routing rules.
3. **Spawning Chrome from a headless agent shell**: On Windows, GUI Chrome
   launched from a non-interactive agent shell opens on an invisible WindowStation
   so the user cannot see verification prompts. Always attach to the user's real
   desktop Chrome via `chrome-devtools` MCP (`background: true` while downloading,
   `background: false` only when popping a CAPTCHA tab for the user to click).
4. **Trusting HTTP 200 or filename alone**: Institutional repos and wrappers
   frequently serve HTML shells, `HTTP 204` empty bodies, slide decks, or wrong
   papers. Always enforce `%PDF-` magic + first-3-page title/author verification.
5. **Hammering ScienceDirect `204` or IEEE `/?denied=`**: `HTTP 204` on
   `/sdfe/pdf/download` means the UTC daily IP quota is exhausted; retrying
   every few minutes only risks a longer Cloudflare block. Likewise, skipping
   IEEE `stamp.jsp` (calling `getPDF.jsp` with empty `ref=`) triggers F5
   `<APM_DO_NOT_TOUCH>` blocks.
6. **Inheriting heavy reasoning models for OA fallback subagents**: If subagents
   are ever spawned for supplementary OA lookup, explicitly pass `Model: "flash"`.
7. **Silent hangs from Chrome 142+ Local Network Access (LNA) prompts on background tabs**:
   Calling `fetch('http://127.0.0.1:18999/...')` from an HTTPS background tab
   triggers an invisible LNA permission prompt and stalls until MCP's 3-minute
   timeout. Always run a 5-second `AbortController` `/ping` preflight first; if
   it times out while local `curl` works, immediately notify the user and pop
   the tab to foreground (`bringToFront: true`) to click **Allow**, or use
   Foreground Console Mode.
8. **Returning large base64 ZIPs inline over MCP `evaluate_script`**:
   If returning base64 bytes directly through `chrome-devtools` MCP without
   `127.0.0.1`, keep each return under **3–5 PDFs (< 8MB)**. Returning a 15–25
   article ScienceDirect ZIP in one call triggers
   `inbound JSON-RPC frame exceeded the configured maximum line length` and
   **permanently drops the MCP connection**! Always route large ZIPs through the
   multi-threaded `127.0.0.1:18999` receiver (or slice `window.__zipB64` in <=3MB
   chunks). Also note `chrome-devtools-mcp` enforces workspace-root restrictions
   on `filePath`/`sourcePath`; fall back to inline `function` if access is denied.
9. **Hand-typing DOIs/arnumbers or trusting foreign `.docx` status tags**:
   Always generate queues programmatically from `papers.json` / `ieee_arnumbers.json`
   (never hand-type IDs). When a `.docx` carries `【已下载】`/`【未下载】` tags
   generated on another computer and the user asks to fill local gaps, reconcile
   against the **actual local disk** rather than trusting the document's tags.
10. **Failing silently instead of reporting blockers immediately**:
    Never burn repeated 3-minute timeouts or loop on 403/Cloudflare errors without
    telling the user. Fail fast (15–45s `AbortController`), state the exact error
    and concrete next options immediately.
11. **CNKI single-tab `<iframe>` downloads, custom Chrome download paths & misjudging early Chinese PDFs**:
    Triggering multiple CNKI downloads from one tab hits Chrome's silent
    multi-download protection even though network logs show HTTP 200 PDFs — always
    navigate each tab to the article's `abstract` page before same-tab `#pdfDown`
    redirect. Before collecting CNKI files, read Chrome's actual
    `download.default_directory` from `Preferences` (reported by `campus_dl.py diagnose`)
    rather than assuming `~/Downloads`. For 2010–2018 CNKI PDFs with Founder
    custom CMap fonts that `pypdf` garbles, verify via `--with pymupdf`, and
    visually check page 1 of pure scanned PDFs instead of deleting them as corrupt.
    **Never allow `auth=0` to auto-pass Chinese PDFs** (even if title bigrams are
    high across 3 pages): papers in tight subfields (e.g. FJSP) share extensive
    vocabulary and cross-cite each other; always enforce Page-1 metadata-zone
    author matching + SHA-256 cross-file duplicate auditing.
12. **Subagent Chrome MCP contention & missing TLS/wall-clock handling on Chinese portals**:
    Never spawn multiple subagents sharing the same Chrome DevTools MCP browser
    (causes `select_page` races and double-hits CNKI/Elsevier/IEEE rate limits);
    keep Chrome MCP single-owner and run independent HTTP/Python/OpenAlex channels
    in parallel instead. For Chinese official portals, bypass overseas proxies
    (`ProxyHandler({})`), enforce TLS 1.2 + `OP_LEGACY_SERVER_CONNECT` (with
    Windows `curl.exe` Schannel fallback on OpenSSL 3 EOF errors), sanitize
    Founder PUA chars (`\ue000–\uf8ff`) out of filenames/URLs, and enforce a
    wall-clock streaming deadline so slow servers never hang a worker.
