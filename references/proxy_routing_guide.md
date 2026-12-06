# Campus Network & Proxy Split-Routing Guide

## Why Publishers Fail Even When You Are Physically on Campus

When a personal proxy/VPN tool (such as **v2rayN + sing-box TUN** or **Clash /
Clash Verge / Mihomo**) is active:

1. Domestic university domains (`*.edu.cn`) match `geosite:cn` -> go **DIRECT**
   to campus network, so the university library thinks you are on campus and
   redirects you directly to `www.sciencedirect.com` / `www.tandfonline.com`.
2. International publisher domains (`sciencedirect.com`, `tandfonline.com`,
   `informs.org`) do NOT match `geosite:cn` -> get routed through your **overseas
   proxy IP** (e.g., US/JP/SG datacenter IP).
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
doi.org
```
*(Optional if your university subscribes to these too: `springer.com`,
`link.springer.com`, `ieeexplore.ieee.org`, `onlinelibrary.wiley.com`,
`proquest.com`, `ebscohost.com`, plus your own university domain `*.edu.cn`.)*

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
     domain:doi.org
     ```
4. Move this rule **above** default proxy rules (do NOT modify `geosite:google`
   or your proxy nodes), click **确定 (OK)**, and reload core (`重启服务`).

### Safe Programmatic Edit Rules (for Agents, ONLY with User Consent)
1. Confirm the active `RoutingItem` ID in `guiConfigs/guiNDB.db` (read-only first).
2. **Always create a timestamped backup** (`guiNDB.db.academic-YYYYMMDD.bak` and
   `binConfigs/config.json.academic-YYYYMMDD.bak`) before editing.
3. Stop `v2rayN` + `sing-box`, insert ONLY the `campus-academic-direct` rule
   into the Whitelist `RoutingItem`, then relaunch `v2rayN` and verify
   `binConfigs/config.json` contains `sciencedirect.com` under `direct`.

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
  - DOMAIN-SUFFIX,doi.org,DIRECT
```

---

## Verification Checklist

1. Open an article page on ScienceDirect in Chrome -> confirm the top header
   shows your **University Name** (institutional access banner) and a **View PDF**
   button, and does NOT show a foreign datacenter IP.
2. Confirm your AI chat / Google services still work normally.
3. If a publisher displays a first-time human verification prompt in Chrome,
   complete it manually once in Chrome; subsequent background requests in that
   same Chrome session will reuse the valid session cookie.
