# Publisher Playbooks (Verified Campus Network Channels)

All snippets below are meant to be run **same-origin** inside an already-verified
background Chrome tab (via `chrome-devtools` MCP `evaluate_script`, or manually
in Chrome DevTools Console `F12 -> Console`) while `campus_dl.py serve` is
listening on `http://127.0.0.1:18999`.

> **Compliance reminder**: Never solve, click through, wait out, or bypass any
> CAPTCHA, Cloudflare Turnstile, or Proof-of-Work gate (`craft/challenge/pdf`,
> Anubis PoW, etc.). If any response indicates a human verification challenge,
> stop immediately and ask the user to handle it directly in Chrome.

---

## 1. Taylor & Francis (`10.1080/*`: IJPR, IISE, etc.)

- **Verified tab origin**: Any article page on `https://www.tandfonline.com/...`
  after the user passes any first-time Cloudflare check in Chrome.
- **Endpoint**: `GET https://www.tandfonline.com/doi/pdf/{doi}?download=true`
- **Observed behavior**: Returns genuine `application/pdf` (`%PDF-`) directly
  with institutional access; 40+ articles succeed cleanly in one pass with 0.7s
  serial spacing.

```javascript
async () => {
  const queue = await (await fetch('http://127.0.0.1:18999/queue?publisher=tf')).json();
  const saved = [], failed = [];
  let blocked = false;
  for (const item of queue) {
    try {
      const r = await fetch('https://www.tandfonline.com/doi/pdf/' + item.doi + '?download=true', {credentials: 'include'});
      if (!r.ok) {
        const txt = await r.text();
        if (/cloudflare|just a moment|安全验证|turnstile|captcha/i.test(txt)) {
          failed.push({index: item.index, doi: item.doi, reason: 'challenge_stop_' + r.status});
          blocked = true;
          break;
        }
        failed.push({index: item.index, doi: item.doi, reason: 'http_' + r.status});
      } else {
        const buf = await r.arrayBuffer();
        const head = new TextDecoder('latin1').decode(new Uint8Array(buf.slice(0, 16)));
        if (!head.startsWith('%PDF-')) {
          const sample = new TextDecoder('utf-8').decode(new Uint8Array(buf.slice(0, 2000)));
          if (/cloudflare|just a moment|安全验证|turnstile|captcha/i.test(sample)) {
            failed.push({index: item.index, doi: item.doi, reason: 'challenge_html_stop'});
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
    await new Promise(res => setTimeout(res, 700));
  }
  return {total: queue.length, savedCount: saved.length, failedCount: failed.length, blocked, failed};
}
```

---

## 2. Elsevier ScienceDirect (`10.1016/*`: EJOR, IJPE, COR, C&IE, etc.)

- **Verified tab origin**: Any journal issue page on
  `https://www.sciencedirect.com/journal/.../vol/.../issue/...` (confirm page
  shows your university's institutional banner) after passing any initial
  Cloudflare check in Chrome.
- **Why NOT `/pdfft` or `/search/api`?**
  - Single-article `/pdfft` and `/pdf` are gated by Elsevier's `craft/challenge/pdf`
    client-side PoW (`forge.min.js`) — NEVER automate or bypass it.
  - `/search/api` caps `title=` around ~150 chars and quickly applies a 429
    cooldown on errors.
- **Official Bulk ZIP Endpoints**:
  1. `GET https://www.sciencedirect.com/journal/issue/pdf-token?pii=["PII1","PII2",...]`
     -> returns `{"token": "..."}`
  2. `POST https://www.sciencedirect.com/sdfe/pdf/download`
     (`Content-Type: application/x-www-form-urlencoded`, `Accept: application/octet-stream`,
     body: `token=<token>&pii=<PII1>&pii=<PII2>...`)
     -> returns official `.zip` archive of genuine publisher PDFs.
- **Important Rules & Quotas**:
  - Requires **at least 2 PIIs** per request (sending 1 PII returns HTTP 403).
    If only 1 paper remains, pair it with 1 already-downloaded valid PII from
    `elsevier_piis.json` and pass only the needed `index` in `?indices=...` so
    `campus_dl.py serve` saves only the missing paper.
  - **Rate limit & optimal pacing**: Firing rapid small batches (e.g., 10 PIIs
    every 1.5s) triggers 429 after ~6 requests; using **25–28 PIIs per ZIP**
    with a **3.5s pause** between ZIPs has been verified to download **157
    articles (8 ZIPs) in ~2 minutes with zero 429s**. If HTTP 429 ever occurs,
    immediately stop, read `r.headers.get('retry-after')`, and resume after
    `retryAfter + 20` seconds.

```javascript
async () => {
  const MAX_PER_WINDOW = 160;
  const BATCH_SIZE = 25;
  const allQ = await (await fetch('http://127.0.0.1:18999/queue?publisher=elsevier')).json();
  const target = allQ.slice(0, MAX_PER_WINDOW);
  let totalSaved = 0, totalRej = 0, blocked = false, retryAfter = null;
  const log = [];

  for (let i = 0; i < target.length; i += BATCH_SIZE) {
    const chunk = target.slice(i, i + BATCH_SIZE);
    let sendChunk = chunk;
    if (chunk.length === 1) {
      // Multi-article endpoint requires >= 2 PIIs; ask local server for 1 helper PII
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
      if (r1.status === 403 || r1.status === 429) { blocked = true; break; }
      continue;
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
      if (r2.status === 403 || r2.status === 429) { blocked = true; break; }
      continue;
    }
    const buf = await r2.arrayBuffer();
    const wantedIndices = chunk.map(x => x.index).join(',');
    const rec = await (await fetch('http://127.0.0.1:18999/save_zip?indices=' + wantedIndices, {method: 'POST', body: buf})).json();
    totalSaved += (rec.saved_count || 0);
    totalRej += (rec.rejected_count || 0);
    log.push({b: i / BATCH_SIZE + 1, req: chunk.length, saved: rec.saved_count, rej: rec.rejected_count, zip_kb: rec.zip_kb, rejected: rec.rejected || []});
    if (i + BATCH_SIZE < target.length) await new Promise(res => setTimeout(res, 3500));
  }
  return {remainingBefore: allQ.length, attempted: target.length, totalSaved, totalRej, blocked, retryAfter, log};
}
```

---

## 3. INFORMS (`10.1287/*`: IJOC, Management Science, Operations Research)

- **Endpoint (when subscribed)**: `GET https://pubsonline.informs.org/doi/pdf/{doi}?download=true`
- **Subscription check first**: Many Chinese universities do not subscribe to
  INFORMS directly (or only via aggregators like ProQuest/EBSCO). Test **1**
  article first: if the article page shows only Abstract + Sign In / Subscribe
  and `/doi/pdf/` returns HTTP 403, do NOT loop all DOIs. Check your university
  library database catalog; if unsubscribed, check `openalex` / author homepages
  for legitimate preprints or mark as unavailable ("无法下载").

---

## 4. Extending to Other Subscribed Publishers

Before adding another publisher (Springer Nature `10.1007/*`, IEEE `10.1109/*`,
Wiley `10.1002/*`, SAGE, etc.), always:
1. Open **1** sample DOI in a background Chrome tab under campus direct routing.
2. Confirm the university institutional banner is visible and check what PDF URL
   a single `fetch()` returns (`%PDF-` vs HTML challenge).
3. Never automate any PoW/CAPTCHA gate; pace requests gently (`>= 0.7s–2s`) and
   route every downloaded PDF through `http://127.0.0.1:18999/save?index=<idx>`
   for mandatory 3-page content verification.
