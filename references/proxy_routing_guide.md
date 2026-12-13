# Campus Network, Bare-Direct DNS/QUIC & Proxy Split-Routing Guide

Run the built-in 3-second preflight doctor first on any new computer:

```bash
uv run --with certifi python scripts/campus_dl.py diagnose
```

---

## Scenario 1: Bare Campus Network (NO Proxy) Cannot Open ScienceDirect / Cloudflare

Even on a genuine campus network with NO proxy installed, ScienceDirect
(Cloudflare-hosted) frequently hangs or times out while a split-routed proxy
client opens it instantly. Three campus/CERNET quirks explain 95% of cases:

1. **Campus default DNS resolves suboptimal / slow edge nodes** (or returns
   broken IPv6 records):
   - **Fix**: Set your network adapter's **IPv4 DNS** to Tencent DNSPod
     **`119.29.29.29`** (secondary: AliDNS **`223.5.5.5`**). On Windows:
     `控制面板 -> 网络和共享中心 -> 更改适配器设置 -> 右键网卡属性 -> IPv4 -> 使用下面的 DNS 服务器地址`.
2. **Campus/CERNET drops or throttles Chrome QUIC (`UDP 443` / HTTP/3)**:
   - Chrome defaults to QUIC over UDP 443 for Cloudflare sites; when UDP 443 is
     throttled on campus networks, tabs hang indefinitely.
   - **Fix**: Open `chrome://flags/#enable-quic` in Chrome, set
     **Experimental QUIC protocol** to **Disabled**, and relaunch Chrome (forces
     reliable TCP 443 HTTPS).
3. **Unstable IPv6 priority on CERNET**:
   - **Fix**: If pages still time out after fixing DNS & QUIC, temporarily
     uncheck **Internet Protocol Version 6 (TCP/IPv6)** in your Windows network
     adapter properties so traffic stays on IPv4.
4. **Stale Windows System Proxy toggle**:
   - If a proxy client was closed improperly, Windows `设置 -> 网络和 Internet -> 代理`
     may still point to a dead `127.0.0.1` port — switch it OFF if no proxy is
     running.

> **Chrome 142+ Local Network Access (LNA) Prompt (CRITICAL for Background Tabs)**:
> When a public HTTPS webpage (`https://www.sciencedirect.com`,
> `https://www.tandfonline.com`, etc.) sends a PDF to your local
> `http://127.0.0.1:18999` receiver, newer Chrome versions display a one-time
> prompt asking permission to *"look for and connect to any device on your local
> network"*.
> - If that tab is in the **background**, the prompt is invisible and every
>   `fetch('http://127.0.0.1:18999/...')` will **hang silently**!
> - **Always test `/ping` with a 5-second `AbortController` timeout first**. If it
>   times out while `curl http://127.0.0.1:18999/ping` succeeds, bring the tab to
>   the foreground so the user can click **Allow (允许)** once, or switch to
>   Foreground Console Mode (`F12 -> Console`).

---

## Scenario 2: Proxy / TUN Active (v2rayN / Clash) Hijacking Publisher Traffic

When a personal proxy/VPN tool (such as **v2rayN + sing-box TUN** or **Clash /
Clash Verge / Mihomo**) is active:

1. Domestic university domains (`*.edu.cn`) match `geosite:cn` -> go **DIRECT**
   to campus network, so the university library thinks you are on campus and
   redirects you directly to publisher sites.
2. International publisher domains (`sciencedirect.com`, `tandfonline.com`,
   `springer.com`, `ieee.org`, `wiley.com`, etc.) do NOT match `geosite:cn` ->
   get routed through your **overseas proxy IP** (e.g., US/JP/SG datacenter IP).
3. As a result, publishers **cannot recognize your university's campus IP** AND
   immediately trigger strict datacenter CAPTCHAs.

> **Important**: Never turn off the entire proxy if your AI assistant / Google
> services depend on it! Instead, add **DIRECT split-routing rules** ONLY for
> the academic publisher domains.

---

## Domains to Route DIRECT (Campus IP)

```text
sciencedirect.com
elsevier.com
els-cdn.com
sciencedirectassets.com
tandfonline.com
taylorfrancis.com
informs.org
ebsco.com
ebscohost.com
ebsco.zone
epnet.com
ebsco.net
siam.org
acm.org
proquest.com
proquest.umi.com
doi.org
springer.com
springernature.com
ieee.org
wiley.com
sagepub.com
cnpereading.com
cnki.net
```
*(Optional if your university subscribes to these too: `proquest.com`,
plus your own university domain `*.edu.cn`. Note: adding `ebsco.com`, `ebscohost.com`,
`ebsco.zone`, `epnet.com`, and `ebsco.net` to `DIRECT` lets `https://research.ebsco.com/`
auto-recognize campus IP with zero CARSI/Error 103 redirect, unlocking Business Source Complete
authentic publisher PDFs for INFORMS journals such as IJOC/OR/MS/TS even when the university
does not subscribe directly to `pubsonline.informs.org`. `cnki.net` usually matches `geosite:cn`
automatically in Whitelist mode, but adding it explicitly guarantees campus-IP direct routing
even under Global/custom proxy configs.)*

---

## Option A: v2rayN (Windows, sing-box / Xray / TUN Mode)

### Manual GUI Method (Recommended for Sharing)
1. Open **v2rayN** -> top menu **设置 (Settings)** -> **路由设置 (Routing Settings)**.
2. Select your currently active routing profile (usually `V4-绕过大陆(Whitelist)`).
3. Click **添加规则 (Add Rule)**:
   - **备注 (Remarks)**: `Campus Academic Publishers DIRECT`
   - **outboundTag**: `direct`
   - **Domain** (one per line):
     ```text
     domain:sciencedirect.com
     domain:elsevier.com
     domain:els-cdn.com
     domain:sciencedirectassets.com
     domain:tandfonline.com
     domain:taylorfrancis.com
     domain:informs.org
     domain:ebsco.com
     domain:ebscohost.com
     domain:ebsco.zone
     domain:epnet.com
     domain:ebsco.net
     domain:siam.org
     domain:acm.org
     domain:proquest.com
     domain:proquest.umi.com
     domain:doi.org
     domain:springer.com
     domain:springernature.com
     domain:ieee.org
     domain:wiley.com
     domain:sagepub.com
     domain:cnpereading.com
     domain:cnki.net
     ```
4. Move this rule **above** default proxy rules (do NOT modify `geosite:google`
   or your proxy nodes), click **确定 (OK)**, and reload core (`重启服务`).

### Safe Programmatic Edit Rules (for Agents, ONLY with User Consent)
1. Confirm the active `RoutingItem` ID in `guiConfigs/guiNDB.db` (read-only first).
2. **Always create a timestamped backup** (`guiNDB.db.academic-YYYYMMDD.bak` and
   `binConfigs/config.json.academic-YYYYMMDD.bak`) before editing.
3. Stop `v2rayN` + `sing-box`, insert ONLY the `campus-academic-direct` rule
   into the Whitelist `RoutingItem`, then relaunch `v2rayN` and verify
   `binConfigs/config.json` contains the publisher domains under `direct`.

---

## Option B: Clash / Clash Verge / Mihomo

Add to your **Merge / Override Rules** (prepend before `MATCH`):

```yaml
prepend-rules:
  - DOMAIN-SUFFIX,sciencedirect.com,DIRECT
  - DOMAIN-SUFFIX,elsevier.com,DIRECT
  - DOMAIN-SUFFIX,els-cdn.com,DIRECT
  - DOMAIN-SUFFIX,sciencedirectassets.com,DIRECT
  - DOMAIN-SUFFIX,tandfonline.com,DIRECT
  - DOMAIN-SUFFIX,taylorfrancis.com,DIRECT
  - DOMAIN-SUFFIX,informs.org,DIRECT
  - DOMAIN-SUFFIX,ebsco.com,DIRECT
  - DOMAIN-SUFFIX,ebscohost.com,DIRECT
  - DOMAIN-SUFFIX,ebsco.zone,DIRECT
  - DOMAIN-SUFFIX,epnet.com,DIRECT
  - DOMAIN-SUFFIX,ebsco.net,DIRECT
  - DOMAIN-SUFFIX,siam.org,DIRECT
  - DOMAIN-SUFFIX,acm.org,DIRECT
  - DOMAIN-SUFFIX,proquest.com,DIRECT
  - DOMAIN-SUFFIX,proquest.umi.com,DIRECT
  - DOMAIN-SUFFIX,doi.org,DIRECT
  - DOMAIN-SUFFIX,springer.com,DIRECT
  - DOMAIN-SUFFIX,springernature.com,DIRECT
  - DOMAIN-SUFFIX,ieee.org,DIRECT
  - DOMAIN-SUFFIX,wiley.com,DIRECT
  - DOMAIN-SUFFIX,sagepub.com,DIRECT
  - DOMAIN-SUFFIX,cnpereading.com,DIRECT
  - DOMAIN-SUFFIX,cnki.net,DIRECT
```

---

## Verification Checklist

1. Open an article page on ScienceDirect / IEEE / Springer in Chrome -> confirm
   the top header shows your **University Name** (institutional access banner)
   and a **PDF** button, and does NOT show a foreign datacenter IP.
2. Confirm your AI chat / Google services still work normally.
3. If a publisher displays a first-time human verification prompt in Chrome,
   complete it manually once in Chrome; subsequent background requests in that
   same Chrome session will reuse the valid session cookie.
