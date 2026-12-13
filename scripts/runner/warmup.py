"""Pre-flight 10-second browser warmup: open all needed publisher pages upfront (zero Playwright CDP attached)."""

from __future__ import annotations

import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any

from .browser import find_chrome_executable
from .browser_channels import _lookup_paper_id

WARMUP_CHANNEL_ORDER: tuple[str, ...] = ("elsevier", "tf", "wiley", "siam", "acm", "sage", "cnki")

WARMUP_HINTS: dict[str, tuple[str, str]] = {
    "elsevier": (
        "Elsevier ScienceDirect",
        "点一次页面上的 View PDF / Download PDF 刷新下载会话 Cookie（看到 PDF 打开即可）",
    ),
    "tf": (
        "Taylor & Francis",
        "勾选一次 Cloudflare 人机验证，直到看到论文正文加载完成",
    ),
    "wiley": (
        "Wiley Online Library",
        "勾选一次 Cloudflare 人机验证，直到看到论文正文加载完成",
    ),
    "siam": (
        "SIAM Publications",
        "勾选一次 Cloudflare 人机验证，直到看到论文正文加载完成",
    ),
    "acm": (
        "ACM Digital Library",
        "勾选一次 Cloudflare 人机验证，直到看到论文正文加载完成",
    ),
    "sage": (
        "SAGE 中国镜像",
        "确认页面显示机构权限并正常打开文章页",
    ),
    "cnki": (
        "中国知网 CNKI",
        "确认右上角显示本校机构名（若提示登录，点一次“IP自动登录”）",
    ),
}


def _build_warmup_url(channel: str, paper: dict[str, Any], pii_map: dict[str, str]) -> str:
    doi = (paper.get("doi") or "").strip()
    if channel == "elsevier":
        pii = _lookup_paper_id(pii_map, paper)
        if pii:
            return f"https://www.sciencedirect.com/science/article/pii/{pii}"
        return f"https://doi.org/{doi}" if doi else "https://www.sciencedirect.com/"
    if channel == "tf":
        return f"https://www.tandfonline.com/doi/full/{doi}" if doi else "https://www.tandfonline.com/"
    if channel == "wiley":
        return f"https://onlinelibrary.wiley.com/doi/{doi}" if doi else "https://onlinelibrary.wiley.com/"
    if channel == "siam":
        return f"https://epubs.siam.org/doi/{doi}" if doi else "https://epubs.siam.org/"
    if channel == "acm":
        return f"https://dl.acm.org/doi/{doi}" if doi else "https://dl.acm.org/"
    if channel == "sage":
        return (paper.get("url") or "").strip() or "https://sage.cnpereading.com/"
    if channel == "cnki":
        return (paper.get("cnki_url") or paper.get("url") or "").strip() or "https://kns.cnki.net/"
    return (paper.get("url") or "").strip()


def build_warmup_plan(
    papers: list[dict[str, Any]],
    pii_map: dict[str, str] | None = None,
    tdm_creds: dict[str, str] | None = None,
    pending_only_indices: set[int] | None = None,
) -> dict[str, Any]:
    """Build a minimal pre-flight warmup plan listing ONLY browser channels that need upfront human cookies."""
    pmap = pii_map or {}
    creds = tdm_creds or {}

    tdm_http_channels: list[str] = []
    if creds.get("elsevier_api_key"):
        tdm_http_channels.append("elsevier")
    if creds.get("wiley_tdm_token"):
        tdm_http_channels.append("wiley")

    grouped: dict[str, list[dict[str, Any]]] = {}
    for p in papers:
        idx = int(p.get("index") or 0)
        if pending_only_indices is not None and idx not in pending_only_indices:
            continue
        pub = str(p.get("publisher") or "other").lower()
        grouped.setdefault(pub, []).append(p)

    targets: list[dict[str, Any]] = []
    skipped_http: list[dict[str, Any]] = []

    for ch in WARMUP_CHANNEL_ORDER:
        items = grouped.get(ch, [])
        if not items:
            continue
        if ch in tdm_http_channels:
            skipped_http.append({"channel": ch, "count": len(items), "reason": f"{ch}_tdm_api_configured"})
            continue
        sample = items[0]
        label, action = WARMUP_HINTS[ch]
        targets.append(
            {
                "channel": ch,
                "label": label,
                "count": len(items),
                "sample_index": sample.get("index"),
                "sample_doi": sample.get("doi", ""),
                "url": _build_warmup_url(ch, sample, pmap),
                "action_zh": action,
            }
        )

    for ch, items in sorted(grouped.items()):
        if ch not in WARMUP_CHANNEL_ORDER and items:
            skipped_http.append({"channel": ch, "count": len(items), "reason": "no_browser_warmup_needed"})

    return {
        "targets": targets,
        "tdm_http_channels": tdm_http_channels,
        "skipped_no_warmup": skipped_http,
        "needs_warmup": bool(targets),
    }


def open_warmup_urls_in_chrome(urls: list[str]) -> bool:
    """Open all warmup URLs cleanly in the user's normal Chrome WITHOUT attaching Playwright CDP."""
    clean_urls = [u for u in urls if u and u.startswith(("http://", "https://"))]
    if not clean_urls:
        return True
    exe = find_chrome_executable()
    if exe:
        try:
            creationflags = 0
            if sys.platform == "win32":
                creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
                    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
                )
            subprocess.Popen(
                [exe, *clean_urls],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            return True
        except Exception:
            pass
    ok = False
    for u in clean_urls:
        try:
            webbrowser.open_new_tab(u)
            ok = True
        except Exception:
            pass
    return ok


def format_warmup_checklist(plan: dict[str, Any]) -> str:
    targets = plan.get("targets") or []
    if not targets:
        return "Zero browser warmup needed! All pending channels run purely over HTTP / TDM / auto-login."
    lines = [
        "=== 10-Second Pre-Flight Warmup Checklist (NO Playwright attached — Cloudflare passes cleanly!) ===",
        f"Need upfront click on {len(targets)} site(s), then `campus_dl.py engine` can run unattended:",
    ]
    for i, t in enumerate(targets, 1):
        lines.append(f"  {i}. [{t['label']}] ({t['count']} papers)")
        lines.append(f"     URL:    {t['url']}")
        lines.append(f"     Action: {t['action_zh']}")
    if plan.get("tdm_http_channels"):
        lines.append(f"  (Auto-skipped via official TDM pure HTTP: {', '.join(plan['tdm_http_channels'])})")
    return "\n".join(lines)
