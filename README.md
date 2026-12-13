# 校园网正版论文检索与批量下载工具与 Skill 使用教程（v3.4）

这是一套完全通用、不限高校、零个人隐私硬编码的**校园网正版论文“无清单顶刊召回 + 并行精筛 + 前置 10 秒集中热身 + 纯 HTTP 优先双轨高速下载 + 每 10 篇流式质检”工作流**。
v3.4 基于多库真机实测与速度对比，全面打通 **运筹/IE + 计算机/算法 + 工科/制造/自动化** 全学科顶刊，并按**“能纯 HTTP 绝不走浏览器、能原生零滞后期绝不绕聚合站”**的原则落地最优路由：
- **新增 `SIAM`（`10.1137/*`）与 `ACM`（`10.1145/*`）官网直连通道**：实测两家纯 HTTP 均在 Cloudflare 边缘返回 `403 challenge`，v3.4 将其纳入 10 秒 `warmup --open` 与 Turnstile 自动脱离机制，过验证后原生 `/doi/pdf/{doi}` 1–2 秒/篇直拉 `SIOPT / SICOMP / SIDMA / JACM / TALG / TOMS / KDD / SODA` 原版现刊 PDF（0 滞后期）；
- **新增 `ProQuest` 历史回溯 + `PQDT` 博硕士论文通道 & 年份感知智能分流**：实测华科 ProQuest 零验证码（3.5s/篇）且 OR/MS 覆盖 `1986–2009`、POM 覆盖 `1999–2012`，与 EBSCO（`1998–present` / POM `2006–present`）完美互补——`year>=1998` INFORMS 自动优先 **EBSCO**（0 滞后期），`1986–1997` 老经典 INFORMS 与 `1999–2005` 老 POM 自动优先 **ProQuest**，单篇漏网再回退 6 源 OA；
- **新增 `cs-algo`（24 刊计算机/算法顶刊）与 `engineering`（20 刊工科/自动化/制造顶刊）预设**：连同扩充至 44 刊的 `or-ie`（补齐 `MSOM`、`POM`）及 `or-ml`/`routing-bpc`/`scheduling`，6 大预设覆盖工科、计算机、算法、运筹与管理科学全领域（计算机/AI 顶会 NeurIPS/ICML/ICLR/AAAI/CVPR/ACL/LIPIcs/JMLR/JAIR 均走 `DirectOAChannel` 纯 HTTP 极速直下）。

v3.3 特性（EBSCOhost 零滞后期 INFORMS 全家桶通道）与 v3.2 核心底座完整保留：
- **英文首页标题有序双词门禁 + 全通道落盘前 SHA-256 防重**：杜绝同作者后续论文因在 Page 2–3 引用前作标题或共享词袋而被误判放行，且所有 HTTP/浏览器通道落盘前实时拦截重复 SHA-256；OA 候选标题匹配升级为严格双向 Jaccard（`>= 0.72`）；
- **顶刊召回引擎大幅加固（`campus_dl.py discover`）**：`or-ie` 扩充至 42 刊（补齐 `TS` / `IJOO` / `TRB/C/E` / `MOR` / `SIOPT` / `ORP` / `EJTL`），新增 **`or-ml`**（OR+AI/ML 顶刊：`AIJ`/`JAIR`/`JMLR`/`TPAMI`/`AAAI`）与 **`routing-bpc`** 预设；8-ISSN 合并批量查询 + Crossref 429/5xx 指数退避重试 + 自动过滤 `.cd` 伴随代码 DOI + 种子论文**后向参考文献与共引挖掘** + `failed_requests` 遥测；
- **纯 HTTP 开放通道升级（`DirectOAChannel` + 6 路合法 OA 瀑布）**：原生支持清单直连 `pdf_url`/`oa_pdf_url`（JMLR、NeurIPS、ICML、AAAI、arXiv 等顶会/OA 期刊直下），未订阅出版商 OA 瀑布升级为 **`manifest oa_pdf_url → Unpaywall API → OpenAlex → Optimization-Online → HAL → arXiv`**；
- **浏览器遇人机验证不打断后台纯 HTTP 轨**：遇 Turnstile 需要人工点一下时，引擎立即断开 Playwright CDP 让 Chrome 顺滑过验证，同时不中断后台 `springer`/`direct_oa`/`openalex_oa`/TDM 线程，让纯 HTTP 队列跑完再优雅退出 `42`；
- **前置 10 秒集中热身（`campus_dl.py warmup --open`）+ 可选官方免费 TDM 通道（`configure-tdm`）**：冷启动或含 T&F/Wiley/CNKI 时先花 10 秒集中热身，后续脱手跑完；另配 `scripts/sync_global_skill.ps1` 一键镜像同步至全局技能实体目录（解决 Windows Junction 无法被 Antigravity 自动发现的问题）。
- **每 10 篇 `flash` 子智能体流式质检**：落盘即验前三页标题/作者/页数 + SHA-256 查重 + PyMuPDF 扫描版首页缩略图视觉复核 + 异常自动隔离早停。

同时也 100% 兼容 **纯终端一键独立运行** 和 **v1.6 手工 Chrome F12 控制台模式**。所有下载均严格走高校校园网合法权限与官方开放接口，绝不触碰影子图书馆、绝不绕过验证码。

---

## 目录结构（完全解耦）

```text
campus-paper-downloader/
├── pyproject.toml                    # uv 依赖清单（pypdf / pymupdf / certifi / playwright / openpyxl）
├── SKILL.md                          # AI Agent 技能说明书（v3.2 端到端检索+混合流式流水线，Antigravity / Claude Code / Codex 自动读取）
├── README.md                         # 本文件：使用指南、v3.2 特性与各出版商实测配额参考
├── scripts/
│   ├── campus_dl.py                  # 主入口 CLI（v3.2: discover / warmup / configure-tdm / prepare-manifest / engine / qa-next / qa-verdict / resume；保留全部 v1.6 子命令）
│   ├── sync_global_skill.ps1         # Windows 全局技能目录镜像同步脚本（生成实体目录避免 Junction 被跳过）
│   └── runner/                       # v3.2 双轨引擎（42+刊 discover + DirectOA/Unpaywall 6 路 OA + 匈牙利 ZIP 匹配 + Turnstile 非阻断脱离 + 流式 QA）
├── tests/                            # 自动化单元与端到端集成回归测试套件（pytest）
├── docs/superpowers/                 # v2.0 设计规格书与实施计划
└── references/
    ├── publisher_playbooks.md        # Elsevier / T&F / Springer / Wiley / IEEE / SAGE / 知网通道脚本与配额细则
    └── proxy_routing_guide.md        # 校园网开梯子/TUN 时如何给出版社加 DIRECT 直连分流
```

---

## v2.0 最优最快使用方式：AI 导清单 + Python 引擎高速下 + 每 10 篇子智能体边下边检

### 为什么 v2.0 更快、更稳、更省 Token？
1. **任意格式文档通吃**：Word、Excel、CSV、PDF 参考文献表或随便粘贴的文字，由 AI 看懂后统一导出标准 `manifest.json`（可选 `--local-library` 先秒级复用课题组本地已有 PDF）。
2. **彻底告别 LNA 弹窗、MCP 8MB 断连和 Node.js 依赖**：`campus_dl.py engine` 用轻量 `playwright` 客户端通过 CDP **直接连你桌面的真实 Chrome**（自动兼容 `--remote-debugging-port=9222` 和 Chrome 136+ `chrome://inspect/#remote-debugging`，**不需要下载 Chromium 浏览器内核**），按 3 MiB 分片直接经 WebSocket 把 PDF/ZIP 传回 Python 内存校验落盘。
3. **双轨并行 + 冷却轮转**：Springer 与中文期刊官网 OA 走纯 HTTP 并发直下（连 Chrome 都不需要开），与此同时真实 Chrome 轨并行跑 Elsevier 25 篇打包 ZIP / T&F / Wiley / IEEE / SAGE / 知网；IEEE 或 Elsevier 冷却 18 分钟时自动切去跑其他不冲突的出版社，遇 `HTTP 204` 次日配额立即存档止损。
4. **每落盘 10 篇自动触发 `flash` 子智能体核验**：引擎每落盘 10 篇吐出一份质检小包（含首页正文摘要、SHA-256 查重标记，扫描版/存疑篇自动用 PyMuPDF 渲染好第 1 页 PNG 缩略图），常驻 `flash` 子智能体同步抽检；一旦单批发现 ≥2 篇错篇自动隔离并触发早停（退出码 `44`），杜绝“下完几百篇才发现全下错”。

### 独立终端一键直跑（无需打开 AI 客户端也可直接复用）

```powershell
# 1. 在你日常使用的主 Chrome 开启远程调试（二选一）：
#    - Chrome 136+：地址栏打开 chrome://inspect/#remote-debugging 勾选开启（配合 --keep-alive-on-block 全程最多只点 1 次允许）
#    - 通用方式：桌面快捷方式加 --remote-debugging-port=9222

# 可选（无清单模式）：按领域关键词 + 顶刊 ISSN 预设 + 经典论文施引滚雪球自动生成候选池
uv run --project "D:\Dev\Workspace\campus-paper-downloader" `
  python "D:\Dev\Workspace\campus-paper-downloader\scripts\campus_dl.py" discover `
  --queries "cutting stock,one-dimensional cutting,arc-flow,branch-and-price cutting" `
  --preset or-ie `
  --year-from 2016 --year-to 2026 `
  --snowball-dois "10.1016/j.ejor.2016.04.030,10.1016/j.cor.2015.11.009" `
  --exclude-bib "D:\Dev\Workspace\毕设bpc\thesis\references\reference.bib" `
  --output-dir ".\.cache\discover"

# 1.5 推荐（开头 10 秒集中热身，后面全程脱手）：在连接 Playwright 前一次性打开需要的站点干净正文页
uv run --project "D:\Dev\Workspace\campus-paper-downloader" `
  python "D:\Dev\Workspace\campus-paper-downloader\scripts\campus_dl.py" warmup `
  --manifest ".\论文清单.docx" `
  --workspace "." `
  --open

# 可选：配置官方免费 Wiley / Elsevier TDM API Token 后，这两家可纯 HTTP 免浏览器直下（凭据存在用户目录不入 Git）
# uv run --project "D:\Dev\Workspace\campus-paper-downloader" python ".../campus_dl.py" configure-tdm --wiley-token "<UUID>" --elsevier-key "<KEY>"

# 2. 在任务文件夹执行一条命令从头跑到尾（--interactive 遇验证码会直接跳转验证页并切前台，点完回车自动复位继续）：
uv run --project "D:\Dev\Workspace\campus-paper-downloader" `
  python "D:\Dev\Workspace\campus-paper-downloader\scripts\campus_dl.py" engine `
  --manifest ".\论文清单.docx" `
  --workspace "." `
  --interactive
# 可选：加 --local-library "E:\Archive\...\总库" 先秒级复用已有论文；加 --no-wait 遇 18 分钟冷却直接存档退出
```

---

## 各大出版商实测通道、限额与冷却规律速查

> 下表总结自千篇级校园网实测与出版社官方文档：仅依托本校合法权限与官方接口，**绝不绕过任何验证码或 PoW 算力门禁**。

| 出版商（DOI 前缀） | 实测可用官方通道 | 推荐并发与间隔 | 实测限流配额、重置时区与应对建议 |
|---|---|---|---|
| **Elsevier ScienceDirect** (`10.1016/*`) | `GET /journal/issue/pdf-token` + `POST /sdfe/pdf/download`（打包 ZIP，`>= 2` 篇） | **25 篇/ZIP**，包间 **`6.5s–8.0s`**，单窗控制在 175–200 篇内 | **三层限额**：① 单包最多 25 篇；② 短时突发超 ~225 篇易触发 Cloudflare **`403 (CPE00001)`**，静置冷却约 **18 分钟**恢复；③ 超出单日批量上限（官方标期刊页约 250 篇/天、检索页约 100 篇/天；高强度 >~500 篇/天）时，`/pdf-token` 仍返 `200`，但 `/sdfe/pdf/download` 会静默返回 **`HTTP 204 No Content`（0 字节）**。服务器按 **UTC（GMT+0）**计时（北京时间次日 **08:00** 为 UTC 0 点），遇 `204` **立即停手**等待跨日或换用官方 TDM API，切忌反复硬撞 |
| **Taylor & Francis** (`10.1080/*`) | `GET /doi/pdf/{doi}?download=true` | 1–2 并发，间隔 **`0.8s`** | 限额非常宽松（实测 407/408 顺利下完）；连续 350–380 篇后可能出现一次 Cloudflare Cookie 刷新（`403` / 安全验证），在浏览器点过一次即可继续 |
| **IEEE Xplore** (`10.1109/*`) | **两步法**：先 `GET /stamp/stamp.jsp?tp=&arnumber={arn}` 解析带完整 `&ref=` 的 `<iframe src>`，再拉 PDF | **单线程串行**，间隔 **`3.5s`**，每窗最多 **10 篇** | **严格滑动窗口限额：每 15–18 分钟稳定 10 篇**。第 11 篇会跳转到 `/?denied=`（无 iframe）；若跳过 `stamp.jsp` 直接裸调空 `ref=` 约 10 篇后易触发 `<APM_DO_NOT_TOUCH>` 反爬页。遇限流停手冷却 **18 分钟**即可分批稳收 |
| **Springer Nature** (`10.1007/*`) | `GET /content/pdf/{doi}.pdf`（**Python 校园网直连即可，无需 Chrome**） | 2 并发，间隔 **`0.5s`** | 校园网直连几乎无拦截（实测 **228/228** 全过），Python 直接拉流校验最快最稳；偶发单篇超时重跑即可补齐 |
| **Wiley Online Library** (`10.1002/*`) | `GET /doi/pdfdirect/{doi}?download=true` | 串行，间隔 **`0.9s–1.0s`** | 首次访问标签页过一次 Cloudflare 验证后即可稳定下载（实测 30/30 全过） |
| **SAGE 中国镜像** (`sage.cnpereading.com`，如早期 *POM*) | 点击页面 `PDF` 按钮捕获 `GET /website/journal/download?articleId={ID}` | 串行，间隔 **`1.0s`** | `/doi/pdf/{doi}` 返回约 230KB 的 Next.js 网页壳，真实 PDF 需从按钮请求获取 `articleId` 下载 |
| **INFORMS** (`10.1287/*`) | `GET /doi/pdf/{doi}?download=true` | 先测 **1 篇** | 较多国内高校未直订 INFORMS（或仅在 ProQuest/EBSCO 聚合库收录），若返回 `403` 请勿循环重试 |
| **中国知网 CNKI** (`kns.cnki.net`) | 3–4 个后台标签页逐篇打开 `abstract` 详情页 → 同页跳转 `#pdfDown`（保留 `Referer`）→ 从浏览器下载目录收割校验 | 每组 **4 篇**，间隔 **`1.5s–2.2s`** | 跨子域 `bar.cnki.net` 受 CORS 拦截，空来源报“来源应用不正确”，单页连下触发 Chrome 多文件保护静默丢文件；连续 **~18–25 篇**弹一次拼图校验（切 1 页到前台人工划一下即自动落盘）；约 **20 分钟**校园网会话过期（`c_m_expire`）点一次“IP自动登录”恢复；早期方正字体用 **`PyMuPDF`** 校验，纯扫描版人工视觉核验首页 |

---

## 方式一：装进 AI 客户端作为 Skill 一键使用（最省心）

把整个 `campus-paper-downloader` 文件夹复制到你的 AI 工具全局技能目录：

| AI 工具 | 全局 Skills 安装路径 |
|---|---|
| **Antigravity 2.0** | `~/.gemini/config/skills/campus-paper-downloader/` |
| **Claude Code** | `~/.claude/skills/campus-paper-downloader/` |
| **Codex** | `~/.agents/skills/campus-paper-downloader/` |

### 前置条件：让 AI 能连上你的 Chrome / Edge 浏览器
AI 自动操作浏览器依赖 **Chrome DevTools MCP**（Antigravity、Claude Code、Cursor、Codex 等通用）：

1. **浏览器开启远程调试**（Chrome / Edge 均可，二选一）：
   - **新版 Chrome（136+ 最简单）**：地址栏打开 `chrome://inspect/#remote-debugging` 开启远程调试开关；
   - **通用启动方式（Chrome / Edge）**：关闭浏览器后，给桌面快捷方式目标末尾加上参数 `--remote-debugging-port=9222` 再启动（或命令行运行 `chrome.exe --remote-debugging-port=9222`）。
2. **给你的 AI 客户端配置 `chrome-devtools-mcp`**（需要本机装有 Node.js）：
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
   *(Antigravity 用户可直接在插件市场启用 Chrome DevTools 插件，无需手写 JSON。)*
3. **验证连通**：问 AI 一句“列出我当前浏览器打开的标签页”，能看到页面标题即代表连成功！
   > 若不用 MCP，直接跳过本节走下方 **方式二（纯手工 F12 控制台）**，同样 5 分钟跑通。

### 使用方法
1. 电脑连接学校校园网（若开着代理/梯子，请先按 `references/proxy_routing_guide.md` 给出版社域名加 **DIRECT 直连**，不要关掉整个梯子）。
2. 把论文任务单（支持 `.docx`、`.csv`、`.xlsx` 或一行一个 DOI 的 `.txt`）放进一个独立文件夹（**多份清单请分别建独立目录，切勿混放**）。
3. 对 AI 说：
   > “使用 `campus-paper-downloader` 帮我走校园网批量下载当前目录下的论文清单，并校验前三页归档。”
4. 若出版社弹出需要人工点击的验证页，按 AI 提示在 Chrome 前台点一下即可，其余全部在后台自动校验归档。

---

## 方式二：不用 AI，纯手工 5 分钟跑通（只需 Chrome + uv）

### 准备环境
安装 Python 包管理器 `uv`（一条命令装完，自动管理 Python 环境）：
- Windows PowerShell：`powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
- macOS / Linux：`curl -LsSf https://astral.sh/uv/install.sh | sh`

### 第 1 步：一键网络体检 & 确认校园网直连
```bash
uv run --with certifi python campus-paper-downloader/scripts/campus_dl.py diagnose
```
- **如果你没开梯子（纯裸连校园网），却打不开 ScienceDirect**：
  1. 把本机网卡的 IPv4 DNS 改成 **`119.29.29.29`**（备用 **`223.5.5.5`**）；
  2. Chrome 地址栏打开 `chrome://flags/#enable-quic`，把 **Experimental QUIC protocol** 设为 **Disabled** 并重启浏览器；
  3. 若仍超时，临时在网卡属性里取消勾选 **IPv6** 即可。
- **如果你开着 v2rayN / Clash 等代理/TUN**：务必把以下域名加入 **DIRECT（直连）** 规则（不要关掉整个梯子，详细步骤见 `references/proxy_routing_guide.md`）：
```text
sciencedirect.com, elsevier.com, els-cdn.com, sciencedirectassets.com,
tandfonline.com, taylorfrancis.com, informs.org, doi.org,
springer.com, springernature.com, ieee.org, wiley.com, sagepub.com, cnpereading.com, cnki.net
```

### 第 2 步：解析清单并解析 Elsevier PII / IEEE 编号
假设你的任务文件在 `./论文清单.docx`，保存目录为当前文件夹 `.`：

```bash
# 1. 解析清单并自动建好各期刊目录
uv run --with pypdf python campus-paper-downloader/scripts/campus_dl.py parse \
  --input "./论文清单.docx" \
  --workspace "." \
  --output "./.cache/papers.json"

# 2. 若包含 Elsevier (10.1016/*) 论文，通过 Crossref 礼貌批量查询快速解析所有 PII
uv run --with certifi python campus-paper-downloader/scripts/campus_dl.py resolve-pii \
  --papers "./.cache/papers.json" \
  --output "./.cache/elsevier_piis.json" \
  --limit 0

# 3. 若包含 IEEE (10.1109/*) 论文，解析所有文章编号 (arnumber)
uv run --with certifi python campus-paper-downloader/scripts/campus_dl.py resolve-ieee \
  --papers "./.cache/papers.json" \
  --output "./.cache/ieee_arnumbers.json" \
  --limit 0
```

### 第 3 步：启动本机校验落盘服务
新开一个终端窗口运行（仅监听本机 `127.0.0.1:18999`，每收到一篇自动校验前三页标题和作者后原子重命名保存）：

```bash
uv run --with pypdf python -u campus-paper-downloader/scripts/campus_dl.py serve \
  --papers "./.cache/papers.json" \
  --piis "./.cache/elsevier_piis.json" \
  --ieee-map "./.cache/ieee_arnumbers.json" \
  --workspace "." \
  --port 18999
```

### 第 4 步：在 Chrome 控制台执行对应出版社脚本
在对应出版社已确认显示本校机构权限的页面，按 `F12` 打开 **Console**，复制 `references/publisher_playbooks.md` 中对应出版商的代码并加上 `(...)()` 回车即可自动拉取：
- **Taylor & Francis (`10.1080/*`)**：第 1 节（2 并发 + 0.8s 间隔）
- **Elsevier ScienceDirect (`10.1016/*`)**：第 2 节（25 篇/包 + 6.5s 间隔；遇 `403` 等 18 分钟，遇 `204` 等 UTC 0 点跨日刷新）
- **Springer Nature (`10.1007/*`)**：第 3 节（2 并发 + 0.5s 间隔）
- **Wiley (`10.1002/*`)**：第 4 节（串行 + 1.0s 间隔）
- **IEEE Xplore (`10.1109/*`)**：第 5 节（两步 `stamp.jsp` + 3.5s 间隔，每 18 分钟窗最多 10 篇）

### 第 5 步：全量前三页体检 + 导出进度表 / 标注版 Word

```bash
# 全量前三页内容体检（确认 0 错放、0 损坏）
uv run --with pypdf python campus-paper-downloader/scripts/campus_dl.py audit \
  --papers "./.cache/papers.json" \
  --workspace "." \
  --output "./download_reports/audit_report.json"

# 生成 Excel 可直接打开的 summary.csv 与 remaining.csv
uv run --with pypdf python campus-paper-downloader/scripts/campus_dl.py report \
  --papers "./.cache/papers.json" \
  --workspace "." \
  --report-dir "./download_reports"

# （可选）若原文件是 Word 清单，生成一份在未下载条目后标注“无法下载”的副本
uv run python campus-paper-downloader/scripts/campus_dl.py annotate-docx \
  --input "./论文清单.docx" \
  --summary "./download_reports/summary.json" \
  --output "./download_reports/论文清单_完成标注版.docx"
```

---

## 常见问题与合规说明

- **绝不使用盗版/影子图书馆**，也**不破解或绕过任何验证码 / 算力验证（PoW）**；仅依托本校合法订阅权限与出版社官方接口。
- **为什么 ScienceDirect 不能直接用脚本单篇抓 `/pdfft`？** 因为单篇页带有 Elsevier `craft/challenge/pdf` 算力验证，而期刊目录页自带的官方多篇打包接口（`pdf-token` + `sdfe/pdf/download`）无需单篇算力验证，一次最多打包 25 篇正式版 PDF。
- **为什么 ScienceDirect 过了北京 0 点还没恢复？** Elsevier 服务器时间使用 **UTC（GMT+0）**，北京时间次日 **08:00** 才是服务器的 0 点；当打包接口返回 `HTTP 204`（0 字节空包）时即表明当日或长窗配额已耗尽，请立即停止避免连累校园网出口 IP。
- **遇到波兰语/法语/德语作者名校验失败怎么办？** `campus_dl.py` 已内置 Unicode NFKD 变音符号归一化（如 `Różycki` → `rozycki`、`Dauzère-Pérès` → `dauzere-peres`），自动兼容欧系姓名。
- **学校未订购的出版社怎么办？** 若实测某出版社页面提示“订阅/登录”且 `/doi/pdf/` 返回 403（如部分高校未直订 INFORMS），请勿循环重试；可先用 OpenAlex API 轻查一次高校机构库 / arXiv 合法作者稿（实测约可补回 30%，如 6/19，且自动过滤 HTML 壳页面），其余请查学校 ProQuest / EBSCO 聚合库或走「馆际互借与文献传递」。
- **新版 Chrome（142+）为什么脚本一直转圈没反应？** 公开 HTTPS 网页向 `http://127.0.0.1:18999` 发送请求时，新版 Chrome 会弹出「允许该网站查找并连接到本地网络上的任何设备」权限提示；若标签页在后台会静默挂起直到超时。v1.4 起 `campus_dl.py serve` 已升级为多线程防阻塞服务器（`ThreadingHTTPServer` + 30 秒超时），且 AI 在批量运行前会先做 5 秒 `/ping` 探测，一旦发现挂起立即把标签页切到前台请你点一次**允许**（或切到前台 `F12 -> Console` 一键运行）。
- **ScienceDirect 显示了本校名称，但首包打包下载仍返回 `HTTP 403` 怎么办？** 切忌循环硬刷！新开的后台标签页偶发缺少有效下载会话 Cookie，在 Chrome 前台打开 ScienceDirect 页面随便手动点一次 PDF 下载刷新会话后，官方批量 ZIP 接口往往会立刻恢复 `200`；若响应正文明确含 `CPE00001` 则属于突发冷却，静置约 18 分钟即可。
- **通过 AI 的 Chrome MCP 下载大包 ZIP 为什么会断连？** `chrome-devtools` MCP 对单次 `evaluate_script` 返回值有 JSON-RPC 帧长度上限，15～25 篇的 ScienceDirect 大 ZIP 直接内联 base64 返回会导致 MCP 断连。大 ZIP 必须走本机 `127.0.0.1:18999` 多线程接收器（若 MCP 断开，直接用上方**方式二的前台 Console 一键脚本**，1 分钟即可无缝接管跑完）。
- **中国知网（CNKI）下载为什么不能用单页批量脚本，且早期中文 PDF 为什么偶发校验不通过？** 知网下载网关 `bar.cnki.net` 受 CORS 与 `Referer` 校验限制，在同一页面连续触发多个下载会被 Chrome 内置“多文件下载保护”静默拦截（即便网络全是 HTTP 200 PDF）。v1.5 起已内置知网最优方案：3–4 个后台标签页错峰逐篇打开详情页并同页跳转 `#pdfDown`（每组 4 篇、间隔 1.5–2.2s），每 18–25 篇弹拼图校验时切前台轻划一次即可；对 2010–2018 年方正自定义字体的早期知网 PDF，`campus_dl.py` 已支持配合 `--with pymupdf` 自动回退 `PyMuPDF` 核验（纯扫描版则渲染首页视觉复核，切勿误删）。
