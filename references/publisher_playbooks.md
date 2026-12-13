# Publisher Playbooks & Verified Campus Rate-Limit Quotas

All snippets below are meant to be run **same-origin** inside an already-verified
background Chrome tab (via `chrome-devtools` MCP `evaluate_script`, or manually
in Chrome DevTools Console `F12 -> Console`) while `campus_dl.py serve` is
listening on `http://127.0.0.1:18999`.

> **Compliance reminder**: Never solve, click through, wait out, compute, or bypass any
> CAPTCHA, Cloudflare Turnstile, F5 anti-bot script, or Proof-of-Work gate
> (`craft/challenge/pdf`, Anubis PoW, etc.). If any response indicates a human
> verification challenge, stop immediately and ask the user to handle it directly
> in Chrome.

---

## Preflight: 5-Second LNA Ping, Fail-Fast Timeout & MCP Frame Limit

1. **Always run a 5-second `/ping` check before looping** (detects Chrome 142+
   Local Network Access prompts on background tabs immediately instead of hanging
   for 3 minutes):
   ```javascript
   async () => {
     const ctrl = new AbortController();
     const tid = setTimeout(() => ctrl.abort('lna_or_receiver_timeout_5s'), 5000);
     try {
       const r = await fetch('http://127.0.0.1:18999/ping', {signal: ctrl.signal});
       return {ok: r.ok, data: await r.json()};
     } catch (e) {
       return {ok: false, err: String(e)};
     } finally { clearTimeout(tid); }
   }
   ```
   - If this returns `lna_or_receiver_timeout_5s` while local `curl http://127.0.0.1:18999/ping`
     succeeds, Chrome is waiting on the **"Allow this site to access devices on
     your local network"** prompt! Bring the tab to foreground and ask the user to
     click **Allow** once (or switch to Foreground Console Mode).
2. **Never return >8MB base64 inline via `chrome-devtools` MCP**:
   - Small inline base64 batches (1–5 PDFs, <8MB) work cleanly if `127.0.0.1` is
     unavailable, **but a 15–25 article ScienceDirect ZIP (~20–40MB base64)
     exceeds MCP's JSON-RPC max frame size and terminates the MCP connection!**
   - Always send ScienceDirect ZIPs to the multi-threaded `127.0.0.1:18999/save_zip`
     receiver (either via background tab after LNA Allow or via Foreground Console Mode).
3. **Always wrap per-request `fetch()` in an `AbortController` timeout** (`25s`
   for single PDFs, `45s` for ScienceDirect ZIPs) and report any blocker to the
   user immediately.

---

## Verified Publisher Quota Summary

| Publisher / Prefix | Verified Channel | Safe Concurrency & Pacing | Observed Hard/Soft Quotas & Reset Behavior |
|---|---|---|---|
| **Taylor & Francis** (`10.1080/*`) | `GET /doi/pdf/{doi}?download=true` | 1–2 concurrent workers, `0.8s–0.9s` gap | Very generous (400+ articles smoothly); occasional Cloudflare cookie refresh after ~350–380 hits (`403`/HTML challenge -> ask user to re-verify once) |
| **Elsevier ScienceDirect** (`10.1016/*`) | `GET /journal/issue/pdf-token` + `POST /sdfe/pdf/download` (`>= 2` PIIs) | **25 PIIs/ZIP**, `6.5s–8.0s` gap (175–200 articles/window) | **3-tier limit**: (1) `<= 25` PIIs/ZIP; (2) burst >~225 PDFs in <10 min triggers Cloudflare `403 CPE00001` (~18 min cooldown); (3) **daily IP quota** (official docs: ~250/day on issue pages, ~100/day on search; heavy runs >~500/day return **`HTTP 204 No Content` / 0-byte** from `/sdfe/pdf/download` while `/pdf-token` still returns `200`). Resets on **UTC (`GMT+0`)** / rolling 24h window — STOP immediately on `204/0-byte`! |
| **Springer Nature** (`10.1007/*`) | `GET /content/pdf/{doi}.pdf` (Python direct or Chrome) | 2 concurrent workers, `0.5s` gap | No challenge observed across **228/228** articles; clean direct PDF stream even directly from Python on campus IP |
| **Wiley Online Library** (`10.1002/*`) | `GET /doi/pdfdirect/{doi}?download=true` | Serial, `0.9s–1.0s` gap | Initial Cloudflare check in tab, then 30/30 clean PDF downloads |
| **IEEE Xplore** (`10.1109/*`) | **2-step**: `GET /stamp/stamp.jsp?tp=&arnumber={arn}` -> parse `<iframe src>` -> fetch PDF | Serial, `3.0s–3.5s` gap, **max 10 articles/window** | **Strict window quota (~10 articles per 15–18 min)**. Article #11 redirects to `/document/{arn}/?denied=` (`no_iframe`); skipping `stamp.jsp` (bare `&ref=`) quickly hits `<APM_DO_NOT_TOUCH>` challenge. Cooling ~18 min between batches cleanly completes 56/56 |
| **SAGE China Mirror** (`sage.cnpereading.com`, e.g. *POM*) | Click `PDF` button or capture `GET /website/journal/download?articleId={id}` | Serial, `1.0s` gap | `/doi/pdf/{doi}` returns a ~230KB HTML SPA shell; real PDF comes from `/website/journal/download?articleId=...` |
| **INFORMS** (`10.1287/*`) | `GET /doi/pdf/{doi}?download=true` (on 403 auto-reroutes to **EBSCOhost** first, then 6-source OA) | Test **1** article first | Many institutions do not subscribe directly (`403`), but hold full-text INFORMS journals (zero embargo, incl. Articles in Advance) via campus **EBSCOhost Business Source Complete** |
| **EBSCOhost** (`research.ebsco.com`) | Auto-detect campus `opid` (`/c/{opid}/...`) -> search DOI/title -> `GET /api/researcher-edge-aggregator/v1/records/{id}/fulltext/pdf?sourceRecordId={id}&opid={opid}&intent=download&lang=en-US` -> signed `content.ebscohost.com/cds/retrieve` PDF | Serial, `1.6s` gap | Zero CAPTCHA observed across **30/30** authentic INFORMS PDFs when `ebsco.com` / `ebscohost.com` / `ebsco.zone` / `epnet.com` / `ebsco.net` are routed `DIRECT` on campus IP (avoids CARSI Error 103); single-article AiA misses auto-reroute to 6-source OA |
| **ProQuest** (`www.proquest.com`) | Auto-detect campus `accountid` -> search DOI/title -> `/docview/{id}/fulltextPDF` -> intercept `media.proquest.com/media/...` PDF stream in memory | Serial, `1.6s` gap | Zero CAPTCHA (~3.5s/PDF). Pure HTTP hits `intermediateredirectforezproxy` JS shell so runs on CDP track. Best used for **pre-1998 INFORMS (OR/MS 1986–2009)**, **1999–2005 POM backfiles**, and **PQDT Global dissertations** (2010+ INFORMS journals belong on EBSCO!) |
| **SIAM** (`epubs.siam.org`, `10.1137/*`) | `GET /doi/pdf/{doi}?download=true` (Atypon + Cloudflare; `warmup --open` passes once cleanly) | Serial, `1.2s` gap | Pure HTTP returns Cloudflare `403 cf-mitigated=challenge`; after 1-second warmup in normal Chrome, direct same-origin PDF stream covers `SIOPT / SICOMP / SIDMA / SISC` with 0 embargo |
| **ACM Digital Library** (`dl.acm.org`, `10.1145/*`) | `GET /doi/pdf/{doi}` (Cloudflare; `warmup --open` passes once cleanly) | Serial, `1.2s` gap | Pure HTTP returns Cloudflare `403 cf-mitigated=challenge`; after warmup, direct same-origin PDF stream covers `JACM / TALG / TOMS / CSUR / KDD / SODA` with 0 embargo |
| **CNKI (中国知网)** (`kns.cnki.net`) | Staggered multi-tab navigation: open `abstract` page -> same-tab `window.location.href = #pdfDown.href` (preserves `Referer`) -> collect from Chrome Downloads | 3–4 background tabs, groups of 4, `1.5s–2.2s` gap | Cross-subdomain `bar.cnki.net` blocks `fetch()` CORS; empty `Referer` returns "来源应用不正确"; single-tab hidden `<iframe>` batch triggers Chrome's multi-download silent block! Puzzle CAPTCHA every **~18–25 articles** (bring 1 tab to foreground for user slide); campus IP session (`c_m_expire`) expires after **~20 min** (click "IP自动登录"). Verify early 2010–2018 Founder-font PDFs with **`PyMuPDF`** and pure scanned PDFs visually on page 1 |

---

## 1. Taylor & Francis (`10.1080/*`: IJPR, IISE, etc.)

- **Verified tab origin**: Any article page on `https://www.tandfonline.com/...`
  after passing any first-time Cloudflare check in Chrome.
- **Endpoint**: `GET https://www.tandfonline.com/doi/pdf/{doi}?download=true`
- **Observed behavior**: Returns genuine `application/pdf` (`%PDF-`) directly
  with institutional access; 2 gentle workers at `0.8s` delay reliably fetch
  hundreds of articles. Stop immediately if any Cloudflare/403/429 appears.

```javascript
async () => {
  const queue = await (await fetch('http://127.0.0.1:18999/queue?publisher=tf')).json();
  const saved = [], failed = [];
  let blocked = false, cursor = 0;

  async function worker() {
    while (!blocked) {
      const idx = cursor++;
      if (idx >= queue.length) break;
      const item = queue[idx];
      try {
        const r = await fetch('https://www.tandfonline.com/doi/pdf/' + item.doi + '?download=true', {credentials: 'include'});
        if (!r.ok) {
          const txt = await r.text();
          if (r.status === 429 || r.status === 403 || /cloudflare|just a moment|安全验证|turnstile|captcha/i.test(txt)) {
            failed.push({index: item.index, doi: item.doi, reason: 'challenge_or_limit_' + r.status});
            blocked = true;
            break;
          }
          failed.push({index: item.index, doi: item.doi, reason: 'http_' + r.status});
        } else {
          const buf = await r.arrayBuffer();
          const head = new TextDecoder('latin1').decode(new Uint8Array(buf.slice(0, 16)));
          if (!head.startsWith('%PDF-')) {
            const sample = new TextDecoder('utf-8').decode(new Uint8Array(buf.slice(0, 2000)));
            if (/cloudflare|just a moment|安全验证|turnstile|captcha|not been recognised/i.test(sample)) {
              failed.push({index: item.index, doi: item.doi, reason: 'challenge_or_ip_stop'});
              blocked = true;
              break;
            }
            failed.push({index: item.index, doi: item.doi, reason: 'non_pdf_no_access'});
          } else {
            const p = await fetch('http://127.0.0.1:18999/save?index=' + item.index, {method: 'POST', body: buf});
            const j = await p.json();
            if (j.ok) saved.push({index: item.index, pages: j.pages, size_kb: j.size_kb});
            else failed.push({index: item.index, doi: item.doi, reason: j.msg});
          }
        }
      } catch (e) {
        failed.push({index: item.index, doi: item.doi, reason: 'err:' + String(e)});
      }
      await new Promise(res => setTimeout(res, 800));
    }
  }

  await Promise.all([worker(), worker()]);
  return {total: queue.length, savedCount: saved.length, failedCount: failed.length, blocked, failed};
}
```

---

## 2. Elsevier ScienceDirect (`10.1016/*`: EJOR, IJPE, COR, C&IE, OMEGA, etc.)

- **Verified tab origin**: Any journal issue page on
  `https://www.sciencedirect.com/journal/.../vol/.../issue/...` (confirm page
  shows your university's institutional banner).
- **Why NOT `/pdfft` or `/search/api`?**
  - Single-article `/pdfft` and `/pdf` are gated by Elsevier's `craft/challenge/pdf`
    client-side PoW (`forge.min.js`) — NEVER automate or bypass it.
  - `/search/api` caps `title=` around ~150 chars and quickly applies a 429 cooldown.
- **Official Bulk ZIP Endpoints**:
  1. `GET https://www.sciencedirect.com/journal/issue/pdf-token?pii=["PII1","PII2",...]`
     -> returns `{"token": "..."}`
  2. `POST https://www.sciencedirect.com/sdfe/pdf/download`
     (`Content-Type: application/x-www-form-urlencoded`, `Accept: application/octet-stream`,
     body: `token=<token>&pii=<PII1>&pii=<PII2>...`)
     -> returns official `.zip` archive of genuine publisher PDFs.
- **Important Rules & 3-Tier Quotas**:
  - Requires **at least 2 PIIs** per request (sending 1 PII returns HTTP 403).
    If only 1 paper remains, pair it with `/helper_pii?exclude=...` and pass
    only the needed `index` in `?indices=...`.
  - **Optimal sustainable pacing**: **25 PIIs per ZIP** with **`6.5s–8.0s` pause**,
    capped at **175–200 papers per window** (~15–20 min cooldown between windows).
  - **HTTP 403 (`CPE00001` vs stale/fresh background tab session)**:
    Immediately stop and inspect the readable text of the 403 HTML body (strip
    `<script>`/`<style>`/tags and look for `CPE\d+`). On a freshly opened
    background ScienceDirect tab, a first-call `403` on `/sdfe/pdf/download`
    (even when `/pdf-token` returns `200` and the institutional banner is visible)
    frequently clears immediately once the user clicks **one** manual PDF download
    in a foreground ScienceDirect tab to refresh the session cookie. If the body
    confirms a `CPE00001` burst limit, cool down for **~18 minutes** without
    retrying.
  - **HTTP 204 No Content (0-byte response from `/sdfe/pdf/download` while `/pdf-token` returns `200`)**:
    Indicates the institutional IP has exhausted ScienceDirect's daily/long-window
    ZIP quota (servers track UTC/GMT+0 day boundaries). **Stop immediately** — do
    not retry repeatedly, or the IP risks a longer Cloudflare block. Resume after
    UTC 00:00 (or 24h) or use the official Elsevier TDM API for corpora >250/day.

```javascript
async () => {
  const MAX_PER_WINDOW = 175;
  const BATCH_SIZE = 25;
  const PAUSE_MS = 6500;
  const allQ = await (await fetch('http://127.0.0.1:18999/queue?publisher=elsevier')).json();
  const target = allQ.slice(0, MAX_PER_WINDOW);
  let totalSaved = 0, totalRej = 0, blocked = false, retryAfter = null, stopReason = null;
  const log = [];

  for (let i = 0; i < target.length; i += BATCH_SIZE) {
    const chunk = target.slice(i, i + BATCH_SIZE);
    let sendChunk = chunk;
    if (chunk.length === 1) {
      const helper = await (await fetch('http://127.0.0.1:18999/helper_pii?exclude=' + chunk[0].pii)).json();
      if (helper.pii) sendChunk = [chunk[0], {index: -1, pii: helper.pii}];
      else { log.push({b: i / BATCH_SIZE + 1, step: 'need_helper_pii'}); break; }
    }
    const piis = sendChunk.map(x => x.pii);
    const r1 = await fetch(
      'https://www.sciencedirect.com/journal/issue/pdf-token?pii=' + encodeURIComponent(JSON.stringify(piis)),
      {credentials: 'include'}
    );
    if (!r1.ok) {
      retryAfter = r1.headers.get('retry-after');
      log.push({b: i / BATCH_SIZE + 1, step: 'tok_err', status: r1.status, retryAfter});
      blocked = true;
      stopReason = 'token_http_' + r1.status;
      break;
    }
    const j1 = await r1.json();
    const params = new URLSearchParams();
    params.append('token', j1.token);
    for (const pii of piis) params.append('pii', pii);
    const r2 = await fetch('https://www.sciencedirect.com/sdfe/pdf/download', {
      method: 'POST',
      credentials: 'include',
      headers: {'Accept': 'application/octet-stream', 'Content-Type': 'application/x-www-form-urlencoded'},
      body: params.toString(),
    });
    if (!r2.ok) {
      retryAfter = r2.headers.get('retry-after');
      log.push({b: i / BATCH_SIZE + 1, step: 'dl_err', status: r2.status, retryAfter, req: sendChunk.length});
      blocked = true;
      stopReason = 'dl_http_' + r2.status;
      break;
    }
    const buf = await r2.arrayBuffer();
    if (r2.status === 204 || buf.byteLength === 0) {
      log.push({b: i / BATCH_SIZE + 1, step: 'dl_empty_204', status: r2.status, zip_kb: 0});
      blocked = true;
      stopReason = 'dl_empty_zip_quota_stop';
      break;
    }
    const wantedIndices = chunk.map(x => x.index).join(',');
    const rec = await (await fetch('http://127.0.0.1:18999/save_zip?indices=' + wantedIndices, {method: 'POST', body: buf})).json();
    totalSaved += (rec.saved_count || 0);
    totalRej += (rec.rejected_count || 0);
    log.push({b: i / BATCH_SIZE + 1, req: chunk.length, saved: rec.saved_count, rej: rec.rejected_count, zip_kb: rec.zip_kb, rejected: rec.rejected || []});
    if (i + BATCH_SIZE < target.length) await new Promise(res => setTimeout(res, PAUSE_MS));
  }
  return {remainingBefore: allQ.length, attempted: target.length, totalSaved, totalRej, blocked, stopReason, retryAfter, log};
}
```

---

## 3. Springer Nature (`10.1007/*`: Annals of Operations Research, Journal of Scheduling, etc.)

- **Verified tab origin**: Any article page on `https://link.springer.com/...`
  *(or **no Chrome needed at all** — on a verified campus IP, Python `urllib` +
  `certifi` with 2 workers and `0.5s` delay directly downloads genuine `%PDF-`
  bytes across **228/228** articles and validates pages 1–3 via `campus_dl.PDFVerifier`;
  simply re-run once to pick up any occasional transient socket timeout)*.
- **Endpoint**: `GET https://link.springer.com/content/pdf/{doi}.pdf`
- **Observed behavior**: Direct PDF stream with institutional IP, zero challenge
  or throttling across **228/228** articles using 2 workers and `0.5s` spacing.

```javascript
async () => {
  const queue = await (await fetch('http://127.0.0.1:18999/queue?publisher=springer')).json();
  const saved = [], failed = [];
  let blocked = false, cursor = 0;

  async function worker() {
    while (!blocked) {
      const i = cursor++;
      if (i >= queue.length) break;
      const item = queue[i];
      try {
        const r = await fetch('https://link.springer.com/content/pdf/' + item.doi + '.pdf', {credentials: 'include'});
        if (!r.ok) {
          failed.push({index: item.index, doi: item.doi, reason: 'http_' + r.status});
          if (r.status === 429 || r.status === 403) { blocked = true; break; }
        } else {
          const buf = await r.arrayBuffer();
          const head = new TextDecoder('latin1').decode(new Uint8Array(buf.slice(0, 16)));
          if (!head.startsWith('%PDF-')) {
            failed.push({index: item.index, doi: item.doi, reason: 'non_pdf_size_' + buf.byteLength});
          } else {
            const p = await fetch('http://127.0.0.1:18999/save?index=' + item.index, {method: 'POST', body: buf});
            const j = await p.json();
            if (j.ok) saved.push({index: item.index, pages: j.pages});
            else failed.push({index: item.index, doi: item.doi, reason: j.msg});
          }
        }
      } catch (e) {
        failed.push({index: item.index, doi: item.doi, reason: 'err:' + String(e)});
      }
      await new Promise(res => setTimeout(res, 500));
    }
  }

  await Promise.all([worker(), worker()]);
  return {total: queue.length, savedCount: saved.length, failedCount: failed.length, blocked, failed};
}
```

---

## 4. Wiley Online Library (`10.1002/*`: Naval Research Logistics, etc.)

- **Verified tab origin**: Any article page on `https://onlinelibrary.wiley.com/...`
  after passing any initial Cloudflare check in Chrome.
- **Endpoint**: `GET https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}?download=true`
- **Observed behavior**: Returns `%PDF-` directly with `0.9s–1.0s` serial pacing
  (verified 30/30 cleanly).

```javascript
async () => {
  const queue = await (await fetch('http://127.0.0.1:18999/queue?publisher=wiley')).json();
  const saved = [], failed = [];
  let blocked = false;
  for (const item of queue) {
    try {
      const r = await fetch('https://onlinelibrary.wiley.com/doi/pdfdirect/' + item.doi + '?download=true', {credentials: 'include'});
      if (!r.ok) {
        const txt = await r.text();
        if (r.status === 403 || r.status === 429 || /cloudflare|just a moment|turnstile|captcha/i.test(txt)) {
          failed.push({index: item.index, doi: item.doi, reason: 'challenge_or_block_' + r.status});
          blocked = true;
          break;
        }
        failed.push({index: item.index, doi: item.doi, reason: 'http_' + r.status});
      } else {
        const buf = await r.arrayBuffer();
        const head = new TextDecoder('latin1').decode(new Uint8Array(buf.slice(0, 16)));
        if (!head.startsWith('%PDF-')) {
          failed.push({index: item.index, doi: item.doi, reason: 'non_pdf_head_' + head.slice(0, 12)});
          blocked = true;
          break;
        }
        const p = await fetch('http://127.0.0.1:18999/save?index=' + item.index, {method: 'POST', body: buf});
        const j = await p.json();
        if (j.ok) saved.push({index: item.index, pages: j.pages});
        else failed.push({index: item.index, doi: item.doi, reason: j.msg});
      }
    } catch (e) {
      failed.push({index: item.index, doi: item.doi, reason: 'err:' + String(e)});
    }
    await new Promise(res => setTimeout(res, 1000));
  }
  return {total: queue.length, savedCount: saved.length, failedCount: failed.length, blocked, failed};
}
```

---

## 5. IEEE Xplore (`10.1109/*`: TASE, etc.)

- **Prerequisite**: Run `campus_dl.py resolve-ieee --papers ... --output ieee_arnumbers.json --limit 0`
  and pass `--ieee-map ieee_arnumbers.json` to `campus_dl.py serve` so each
  `/queue?publisher=ieee` item carries `arnumber`.
- **Verified tab origin**: Any document page on `https://ieeexplore.ieee.org/document/{arn}`
  showing your university's institutional banner.
- **Two-step endpoint (CRITICAL)**:
  1. `GET https://ieeexplore.ieee.org/stamp/stamp.jsp?tp=&arnumber={arn}` -> parse `<iframe src="...">` (which includes a signed `&ref=` token).
  2. `GET` that exact iframe PDF URL.
  *(Do NOT call `/stampPDF/getPDF.jsp?...&ref=` directly with empty `ref=` — IEEE quickly returns `<APM_DO_NOT_TOUCH>` F5 bot challenge HTML.)*
- **Strict Window Quota**: IEEE allows **~10 PDFs per 15–18 minute window**. On item #11,
  `stamp.jsp` redirects to `/document/{arn}/?denied=` (no `<iframe>`). Stop immediately,
  schedule an **18-minute cooldown timer**, and resume cleanly (56/56 verified across 5–6 windows).

```javascript
async () => {
  const MAX_PER_WINDOW = 10;
  const allQ = await (await fetch('http://127.0.0.1:18999/queue?publisher=ieee')).json();
  const queue = allQ.slice(0, MAX_PER_WINDOW);
  const saved = [], failed = [];
  let blocked = false;
  for (const item of queue) {
    const arn = item.arnumber;
    if (!arn) { failed.push({index: item.index, reason: 'missing_arnumber'}); continue; }
    try {
      const r1 = await fetch('https://ieeexplore.ieee.org/stamp/stamp.jsp?tp=&arnumber=' + arn, {credentials: 'include'});
      const html = await r1.text();
      const m = html.match(/iframe[^>]+src="([^"]+)"/i);
      if (!m) {
        failed.push({index: item.index, arn, reason: 'no_iframe_or_denied_' + r1.status, url: r1.url});
        blocked = true;
        break;
      }
      const pdfUrl = m[1].startsWith('http') ? m[1] : ('https://ieeexplore.ieee.org' + m[1]);
      const r2 = await fetch(pdfUrl, {credentials: 'include'});
      if (!r2.ok) {
        failed.push({index: item.index, arn, reason: 'pdf_http_' + r2.status});
        blocked = true;
        break;
      }
      const buf = await r2.arrayBuffer();
      const head = new TextDecoder('latin1').decode(new Uint8Array(buf.slice(0, 16)));
      if (!head.startsWith('%PDF-')) {
        failed.push({index: item.index, arn, reason: 'non_pdf_size_' + buf.byteLength});
        blocked = true;
        break;
      }
      const p = await fetch('http://127.0.0.1:18999/save?index=' + item.index, {method: 'POST', body: buf});
      const j = await p.json();
      if (j.ok) saved.push({index: item.index, pages: j.pages});
      else failed.push({index: item.index, arn, reason: j.msg});
    } catch (e) {
      failed.push({index: item.index, arn, reason: 'err:' + String(e)});
    }
    await new Promise(res => setTimeout(res, 3500));
  }
  return {remainingBefore: allQ.length, attempted: queue.length, savedCount: saved.length, failedCount: failed.length, blocked, failed};
}
```

---

## 6. SAGE China Mirror (`sage.cnpereading.com`, e.g., *Production and Operations Management*)

- Older `10.1111/j.1937-5956.*` POM DOIs redirect in China campus networks to
  `https://sage.cnpereading.com/doi/{doi}`.
- Note that `/doi/pdf/{doi}` returns a ~230KB Next.js HTML wrapper rather than raw PDF bytes.
- **Actual PDF endpoint**: Clicking the `PDF` action button triggers
  `GET https://sage.cnpereading.com/website/journal/download?articleId={articleId}`,
  which returns genuine `application/pdf` (`%PDF-`).

---

## 7. INFORMS (`10.1287/*`: IJOC, Management Science, Operations Research)

- **Endpoint (when subscribed)**: `GET https://pubsonline.informs.org/doi/pdf/{doi}?download=true`
- **Subscription check first**: Many universities do not subscribe to INFORMS
  directly (or only via aggregators like ProQuest/EBSCO). Test **1** article per
  journal first: if `/doi/pdf/` returns HTTP 403, do NOT loop all DOIs. You can
  run a single polite OpenAlex API pass (`https://api.openalex.org/works/https://doi.org/{doi}`)
  from Python to recover legitimate institutional-repository / arXiv author copies
  (verified ~30% recovery, e.g. 6/19, while `PDFVerifier` automatically rejects
  small HTML shells/PoW wrappers from repos like HAL or DUO); mark the rest cleanly
  as unavailable.

---

## 8. China National Knowledge Infrastructure (CNKI / 中国知网)

CNKI (`https://kns.cnki.net`) behaves fundamentally differently from Western publisher portals. Four verified browser/server defenses must be respected:

1. **Cross-subdomain CORS block**: Article detail pages live on `kns.cnki.net`, while PDF streams are served through `bar.cnki.net` -> `docdown.cnki.net`. Frontend `fetch()` from `kns.cnki.net` fails immediately with `TypeError: Failed to fetch`.
2. **Strict `Referer` check**: Opening `https://bar.cnki.net/bar/download/order?id=...` directly in a fresh/blank tab returns `"来源应用不正确"`. The request MUST originate from the article's `kns.cnki.net/kcms2/article/abstract?...` page.
3. **Popup blocker on `target="_blank"`**: Programmatically clicking `#pdfDown` (which has `target="_blank"`) from a background tab is blocked by Chrome's popup blocker.
4. **Chrome Multiple Automatic Downloads Protection (CRITICAL)**: Injecting multiple hidden `<iframe>` elements on ONE `kns.cnki.net` tab causes CNKI to return HTTP 200 `application/pdf` for all of them, **yet Chrome silently drops every file after the first** with zero visible error!

### Verified CNKI Workflow (65/65 Verified Across Reviews + FJSP)

1. **Screen abstracts BEFORE downloading PDFs**: On `kns.cnki.net` search results, first fetch each candidate's detail page (same-origin `fetch()` on `kns.cnki.net` works cleanly for HTML metadata: title, authors, journal, citations, keywords, abstract) to eliminate irrelevant papers and minimize download count.
2. **Staggered multi-tab same-page navigation (resets Chrome's per-page download counter + preserves `Referer`)**:
   - Maintain 3–4 background Chrome tabs (`background: true`), processing in groups of **4 papers** with **`1.5s–2.2s`** spacing.
   - Navigate each tab to the paper's `https://kns.cnki.net/kcms2/article/abstract?...` URL (each fresh navigation resets Chrome's per-tab automatic-download counter).
   - Extract `#pdfDown` (`a#pdfDown` / `a[name="pdfDown"]`) `href` and trigger **same-tab navigation** (`window.location.href = pdfHref`). Chrome preserves the `kns.cnki.net` `Referer` and saves the authentic PDF directly into Chrome's default Downloads directory.
3. **Handle two normal interruptions cleanly**:
   - **Puzzle CAPTCHA (~every 18–25 downloads)**: If a tab redirects to CNKI's puzzle verification page (`verify` / `拼图校验`), **STOP immediately**, close any duplicate challenge tabs, and bring **1** challenge tab to the foreground (`bringToFront: true`) for the user to drag the puzzle piece once. As soon as the user completes it, that article downloads automatically and the remaining queue can resume.
   - **Campus IP session timeout (`c_m_expire`, ~20 minutes)**: If a tab redirects to CNKI's login/session-expired page, click the campus **"IP自动登录"** button (or ask the user to refresh login once) to restore institutional downloads seamlessly.
4. **Local collection, CJK verification (`pypdf` + `PyMuPDF` + visual check), and cleanup**:
   - Check Chrome's actual `download.default_directory` in `Preferences` first (also reported by `campus_dl.py diagnose`) instead of assuming `~/Downloads`.
   - Match newly downloaded PDFs from Chrome's actual download directory against paper metadata by normalized CJK title, copy/rename to `seq_[Journal_Year]_Title_FirstAuthor.pdf` inside the isolated task folder, and clean up the raw files (and duplicate `(1)` files) from Chrome's Downloads folder.
   - **Strict Page-1 metadata-zone verification**: Never pass a Chinese PDF when `auth=0` (even if 3-page title bigram overlap is high), and always check SHA-256 duplicates across saved PDFs in `audit`.
   - **Early 2010–2018 Founder custom-font trap**: Many older CNKI Chinese journal PDFs use custom Founder CMap encodings that extract as garbled characters in `pypdf`. Always run with `--with pymupdf` so `campus_dl.PDFVerifier` automatically falls back to `PyMuPDF` (`fitz`)!
   - **Pure scanned / vector-outline PDFs (e.g., 2010–2011 issues)**: When page count and file size are normal (`>= 4` pages) but both `pypdf` and `PyMuPDF` extract `< 15` CJK characters, **do NOT delete as corrupt** — render page 1 to a PNG (`doc[0].get_pixmap(dpi=150).save("p1.png")`) and visually verify title/author before marking verified.

---

## 9. Chinese Official Journal Open-Access Portals & Cross-Source Parallelism

Before sending a large Chinese journal checklist straight to CNKI (which triggers puzzle CAPTCHAs every ~18–25 papers), **probe 1 sample article per journal's official website first**. Most top Chinese engineering/management journals serve authentic, zero-CAPTCHA full-text PDFs directly via HTTP:

| Platform / Journal Family | Observed Official PDF Endpoint Pattern | Practical Notes & Mitigations |
|---|---|---|
| **Magtech (玛格泰克)** (`cims-journal.cn`, `cmemo.org.cn`, `cjmenet.com.cn`, `jorms.net`, `zgglkx.com`) | Parse `<meta name="citation_pdf_url">` -> `/CN/article/downloadArticleFile.do?attachType=PDF&id={id}` (send `Referer: <article_url>`) | Bypass overseas proxy (`ProxyHandler({})`). Older IIS/Tomcat servers (e.g., `cmemo.org.cn`) throw OpenSSL 3 `UNEXPECTED_EOF_WHILE_READING`: set `OP_LEGACY_SERVER_CONNECT` + `TLSVersion.TLSv1_2`, and fall back to Windows native `curl.exe --noproxy *` (Schannel) on persistent TLS/reset errors. Some portals (e.g., CIMS) cap total IP bandwidth (~80–120 KB/s): use 3–5 workers + a chunked wall-clock timeout (`90–180s`). |
| **AllJournals (仁和)** (`kzyjc.alljournals.cn`) | Replace `/article/abstract/{id}` with `/article/pdf/{id}` (or `<meta name="citation_pdf_url">`) | Fast, clean direct PDF stream; fall back to CNKI for rare early missing PDFs. |
| **SciEngine / University Portals** (`iej.gdut.edu.cn`, `aas.net.cn`) | `/cn/article/pdf/preview/{doi}.pdf` (check `<meta name="citation_pdf_url">` when URL uses `/article/id/` without DOI) | Fast direct PDF; if `/preview/{id}.pdf` returns 0 bytes for early issues, fall back to CNKI. |
| **iJournals (勤云)** (`jcta.ijournals.cn`) | `create_pdf.aspx?file_no=...` often returns `<script src="/_guard/html.js?js=easy_slider_html">` | **Never attempt to solve or bypass the slider.** Stop the portal immediately and download via campus CNKI in parallel. |

### Cross-Source Streaming Pipeline (Official Portals + CNKI + Persistent QA Subagent)

1. **Multi-source parallel producers**: Launch a Python multi-domain thread pool for all clean official journal websites **in parallel** with Chrome MCP CNKI downloads for slider-gated journals or single-article failures. Because each domain has its own independent rate limit, total wall-clock time drops dramatically while minimizing CNKI CAPTCHA prompts.
2. **Slow-site split-loading**: When one clean official portal is slow (e.g., CIMS at ~100 KB/s) and campus CNKI also indexes those papers at ~5 MB/s, assign disjoint ID ranges to the official Python pool and the CNKI tab pipeline simultaneously — both write atomically (`*.part` -> `os.replace`) and skip already-saved files.
3. **Mandatory Independent QA Auditor Subagent (Producer-Consumer Isolation)**:
   - **Immediate local check (~20–50ms/PDF)**: Run `PDFVerifier.verify_bytes` (`pypdf` + `PyMuPDF`) inside the download worker/receiver as each PDF lands.
   - **Always spawn 1 persistent `Model: "flash"` `Independent PDF QA Auditor` at download start (all batch sizes)**: Launch it in parallel with the first download call so its startup is completely hidden behind network I/O (zero speed penalty). Feed newly landed files/reports continuously via `send_message` so it independently audits every verification parameter (`p1_bg`, `lcs`, `auth`, `pages`, `sha256` duplicates), catches any `auth=0` or parser loopholes, and **personally opens/renders Page 1** to visually confirm any disputed, borderline, or scanned/Founder-font PDF before final sign-off and packaging. (Never spawn 100+ cold-start one-per-paper subagents; reuse the same persistent QA subagent via `send_message`.)
   - **Single Chrome MCP Owner Rule**: Never let multiple subagents drive the **same** `chrome-devtools` MCP browser or collide on the same rate-limited host (CNKI, ScienceDirect, IEEE). Keep Chrome MCP single-owner while non-browser HTTP workers and `flash` QA subagents run in parallel beside it.
4. **Founder PUA & vector-font PDFs**: Sanitize Private Use Area characters (`\ue000–\uf8ff`, e.g., `\ue003`) from titles/filenames/URLs before HTTP requests. Many 2010–2021 Chinese official PDFs embed outlined/Founder fonts with zero extractable CJK text: stage files with `>= 3` pages and `>= 80 KB` into `needs_visual_check/`, and immediately hand them via `send_message` to the persistent `flash` QA subagent to render page 1 via PyMuPDF and visually confirm title/authors while downloads continue uninterrupted.

---

## 9.5 EBSCOhost Institutional Full-Text Channel (`research.ebsco.com`, v3.3)

Many universities do not hold a direct `pubsonline.informs.org` subscription (`HTTP 403`), yet their library subscribes to **EBSCOhost (Business Source Complete / Academic Search Complete)** which provides authentic, publisher-typeset PDFs for INFORMS journals (e.g., *INFORMS Journal on Computing* `1998–present` with zero embargo, including *Articles in Advance*).

1. **Campus IP Split-Routing Prerequisite**: Ensure `ebsco.com`, `ebscohost.com`, `ebsco.zone`, `epnet.com`, and `ebsco.net` are in your proxy `DIRECT` rules (otherwise EBSCO sees an overseas datacenter IP and redirects to `login.ebsco.com`, where institutional CARSI callbacks often fail with `Authentication Error Code 103`).
2. **Automatic Institution Discovery (`opid`)**: Navigating to `https://research.ebsco.com/` on campus IP automatically redirects to `https://research.ebsco.com/c/{opid}/search` (no hardcoding required; works for any subscribing university). If it redirects to `login.ebsco.com`, `run_ebsco_batch` immediately marks `ebsco` unsubscribed and falls back cleanly to the 6-source OA waterfall.
3. **In-Memory Zero-Download-Folder Fetch**:
   - Search by exact DOI (`"{doi}"`) first, falling back to exact title phrase (`"{clean_title}"`), and match candidates strictly via `pick_best_ebsco_search_result`.
   - Call same-origin `GET https://research.ebsco.com/api/researcher-edge-aggregator/v1/records/{id}/fulltext/pdf?sourceRecordId={id}&opid={opid}&intent=download&lang=en-US` to get the signed `https://content.ebscohost.com/cds/retrieve?content=...` URL, then pull authentic `%PDF-` bytes via Playwright's cookie-sharing `APIRequestContext` (falling back to intercepting `cds/retrieve` on `/c/{opid}/viewer/pdf/{id}`).
   - Pace politely (`1.6s` between papers). Individual 404 misses (e.g., brand-new Articles in Advance not yet indexed by EBSCO) automatically reroute to `openalex_oa`.
4. **Verified OR/IE/OM Journal Coverage Strategy (Campus EBSCOhost)**:
   - **Zero-embargo primary fallback (`INFORMS -> EBSCO -> OA`)**: All 10 INFORMS flagship journals (*OR, MS, TS, IJOC, M&SOM, IJOO, MOR, ISR, IJAA/Interfaces, Service Science*) are covered to `present` with **0 embargo** in `Business Source Complete`.
   - **Single-article backfile fallback (`SAGE -> EBSCO -> OA`)**: *Production and Operations Management* (`POM`) is covered in `EconLit with Full Text` (`2006–present`, 12-month embargo), so older pre-SAGE Wiley-era POM articles that 404 on `sage.cnpereading.com` automatically fall back to `ebsco`.
   - **Keep native publisher channels as default**: *IISE Transactions*, *Naval Research Logistics*, and *Annals of Operations Research* carry a 12-month embargo on EBSCO (slower than native `tf`/`wiley`/`springer`), while Elsevier (*EJOR*, *COR*), *JOM*, *IJPR*, *JORS*, and *Journal of Scheduling* are abstract-only on EBSCO.

---

## 10. Extending to Other Subscribed Publishers

Before adding another publisher:
1. Open **1** sample DOI in a background Chrome tab under campus direct routing.
2. Confirm the university institutional banner is visible and test what a single
   `fetch()` returns (`%PDF-` vs HTML wrapper/challenge).
3. Never automate any PoW/CAPTCHA gate; pace requests gently (`>= 0.7s–3.5s`) and
   route every downloaded PDF through `http://127.0.0.1:18999/save?index=<idx>`
   for mandatory 3-page content verification.
