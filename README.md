# 校园网正版论文批量下载工具与 Skill 使用教程

这是一套完全通用、不限高校、零个人隐私硬编码的**校园网批量下载正版论文工作流**。
它同时支持 **AI Agent Skill 一键调用** 和 **纯手工 Chrome 控制台 + Python 脚本运行** 两种方式，所有下载均走各出版社对高校校园网开放的官方通道，并对每篇 PDF 自动执行**前三页正文（标题 + 作者 + 页数）严格校验**，杜绝下错文章、混入 PPT 或空壳文件。

---

## 目录结构（完全解耦）

```text
campus-paper-downloader/
├── SKILL.md                          # AI Agent 技能说明书（Antigravity / Claude Code / Codex 自动读取）
├── README_使用教程.md                # 本文件：给同学/同门看的手把手指南
├── scripts/
│   └── campus_dl.py                  # 独立通用 CLI（支持 parse / resolve-pii / serve / audit / report / annotate-docx）
└── references/
    ├── publisher_playbooks.md        # Taylor & Francis / Elsevier ScienceDirect 官方通道与可直接粘贴的 JS 脚本
    └── proxy_routing_guide.md        # 校园网开梯子/TUN 时如何给出版社加 DIRECT 直连分流
```

---

## 方式一：装进 AI 客户端作为 Skill 一键使用（最省心）

把整个 `campus-paper-downloader` 文件夹解压并复制到你的 AI 工具全局技能目录：

| AI 工具 | 全局 Skills 安装路径 |
|---|---|
| **Antigravity 2.0** | `~/.gemini/config/skills/campus-paper-downloader/` |
| **Claude Code** | `~/.claude/skills/campus-paper-downloader/` |
| **Codex** | `~/.agents/skills/campus-paper-downloader/` |

### 前置条件：让 AI 能连上你的 Chrome / Edge 浏览器
AI 自动操作浏览器依赖 **Chrome DevTools MCP**（无论你用的是 Antigravity、Claude Code、Cursor、Codex 还是其他支持 MCP 的客户端，配置方式通用）：

1. **浏览器开启远程调试**（Chrome / Edge 均可，二选一）：
   - **新版 Chrome（136+ 最简单）**：地址栏打开 `chrome://inspect/#remote-debugging` 开启远程调试开关；
   - **通用启动方式（Chrome / Edge）**：关闭浏览器后，给桌面快捷方式目标末尾加上参数 `--remote-debugging-port=9222` 再启动（或命令行运行 `chrome.exe --remote-debugging-port=9222`）。
2. **给你的 AI 客户端配置 `chrome-devtools-mcp`**（需要本机装有 Node.js）：
   - 在 AI 客户端的 MCP 配置文件中加入：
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
   - *(Antigravity 用户可直接在插件市场一键启用 Chrome DevTools 插件，无需手写 JSON。)*
3. **验证连通**：问 AI 一句“列出我当前浏览器打开的标签页”，能看到页面标题即代表连成功！
   > 如果你暂时不想折腾 MCP，或者用的 AI 客户端不支持 MCP，直接跳过本节走下方 **方式二（纯手工 F12 控制台）**，同样 5 分钟跑通！

### 使用方法
1. 电脑连接学校校园网（若开着代理/梯子，请先按 `references/proxy_routing_guide.md` 给出版社域名加 **DIRECT 直连**，不要关掉整个梯子）。
2. 把你的论文任务单（支持 `.docx`、`.csv`、`.xlsx` 或一行一个 DOI 的 `.txt`）放进一个空文件夹并作为工作区打开。
3. 直接对 AI 说：
   > “使用 `campus-paper-downloader` 帮我走校园网批量下载当前目录下的论文清单，并校验前三页归档。”
4. 如果出版社首次弹出人机验证，按 AI 提示在你的 Chrome 标签页里**亲手点一下验证**即可，后续全部在后台标签页静默下载并按规范重命名，不抢窗口焦点。

---

## 方式二：不用 AI，纯手工 5 分钟跑通（只需 Chrome + uv）

### 准备环境
安装 Python 包管理器 `uv`（一条命令装完，自动管理 Python 环境）：
- Windows PowerShell：`powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
- macOS / Linux：`curl -LsSf https://astral.sh/uv/install.sh | sh`

### 第 1 步：一键网络体检 & 确认校园网直连
先跑 3 秒钟自带的网络体检命令，自动查出口 IP、DNS 和 443 连通性：
```bash
uv run --with certifi python campus-paper-downloader/scripts/campus_dl.py diagnose
```
- **如果你没开梯子（纯裸连校园网），却打不开 ScienceDirect**：
  1. 把本机网卡的 IPv4 DNS 改成 **`119.29.29.29`**（备用 **`223.5.5.5`**）——多数高校默认 DNS 解析 Cloudflare 节点极易超时，改完通常立刻秒开；
  2. Chrome 地址栏打开 `chrome://flags/#enable-quic`，把 **Experimental QUIC protocol** 设为 **Disabled** 并重启浏览器（校园网经常丢弃 UDP 443 导致转圈卡死）；
  3. 若仍超时，临时在网卡属性里取消勾选 **IPv6** 即可。
- **如果你开着 v2rayN / Clash 等代理/TUN**：务必把以下域名加入 **DIRECT（直连）** 规则（不要关掉整个梯子，详细步骤见 `references/proxy_routing_guide.md`）：
```text
sciencedirect.com, elsevier.com, els-cdn.com, sciencedirectassets.com,
tandfonline.com, taylorfrancis.com, informs.org, doi.org
```

### 第 2 步：解析清单并解析 Elsevier PII
假设你的任务文件在 `./论文清单.docx`，保存目录为当前文件夹 `.`：

```bash
# 1. 解析清单并自动建好各期刊目录
uv run --with pypdf python campus-paper-downloader/scripts/campus_dl.py parse \
  --input "./论文清单.docx" \
  --workspace "." \
  --output "./.cache/papers.json"

# 2. 若包含 Elsevier (10.1016/*) 论文，先批量查出所有 PII
uv run --with certifi python campus-paper-downloader/scripts/campus_dl.py resolve-pii \
  --papers "./.cache/papers.json" \
  --output "./.cache/elsevier_piis.json" \
  --limit 0
```

### 第 3 步：启动本机校验落盘服务
新开一个终端窗口运行（仅监听本机 `127.0.0.1:18999`，每收到一篇自动校验前三页标题和作者后重命名保存）：

```bash
uv run --with pypdf python -u campus-paper-downloader/scripts/campus_dl.py serve \
  --papers "./.cache/papers.json" \
  --piis "./.cache/elsevier_piis.json" \
  --workspace "." \
  --port 18999
```

### 第 4 步：在 Chrome 控制台执行对应出版社脚本
1. **Taylor & Francis（IJPR / IISE 等 `10.1080/*`）**：
   - 在 Chrome 打开任意一篇 `tandfonline.com` 论文页（若有首次安全验证先手动点过，确认有学校权限）。
   - 按 `F12` 打开 **Console**，复制 `references/publisher_playbooks.md` 第 1 节的代码并加上 `(...)()` 回车即可自动全量拉完。
2. **Elsevier ScienceDirect（EJOR / IJPE 等 `10.1016/*`）**：
   - 在 Chrome 打开任意一期 `sciencedirect.com/journal/.../vol/.../issue/...` 期刊目录页（确认页顶出现本校名称）。
   - 按 `F12` 打开 **Console**，复制 `references/publisher_playbooks.md` 第 2 节的代码并加上 `(...)()` 回车。
   - **重要提示**：ScienceDirect 官方打包接口按大包节奏（每包 **25–28 篇**、间隔 **3.5 秒**）实测可连续拉取 150+ 篇而零限流；如超大清单偶尔遇到 `429`，只需按提示等 `Retry-After` 冷却后重新回车即可自动断点续传（已下好的会自动跳过）！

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
- **为什么 ScienceDirect 不能直接用脚本单篇抓 `/pdfft`？** 因为单篇页带有 Elsevier `craft/challenge/pdf` 算力验证，而期刊目录页自带的官方多篇打包接口（`pdf-token` + `sdfe/pdf/download`）不需要单篇算力验证，且一次能打包 20 篇正式版 PDF。
- **遇到波兰语/法语/德语作者名校验失败怎么办？** `campus_dl.py` 已内置 Unicode NFKD 变音符号归一化（如 `Różycki` → `rozycki`、`Dauzère-Pérès` → `dauzere-peres`），自动兼容欧系姓名。
- **学校未订购的出版社怎么办？** 若实测某出版社页面提示“订阅/登录”且 `/doi/pdf/` 返回 403（如部分高校未直订 INFORMS），请先在学校图书馆检索是否通过 ProQuest / EBSCO 聚合库收录，否则可通过学校图书馆「馆际互借与文献传递」获取。
