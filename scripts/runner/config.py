"""Centralized publisher quotas, Chinese OA portal registry, and exit codes."""

from __future__ import annotations

from dataclasses import dataclass

# Standard exit codes for both AI agent orchestration and interactive terminal use
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_BLOCKED_HUMAN = 42        # Cloudflare / CNKI puzzle / login expired / Chrome CDP unreachable
EXIT_COOLING_OR_QUOTA = 43     # Remaining channels cooling (--no-wait) or ScienceDirect UTC 204 cap
EXIT_QA_EARLY_STOP = 44        # Streaming QA subagent raised early-stop (>= 2 wrong files in a batch)

DEFAULT_QA_BATCH_SIZE = 10
QA_EARLY_STOP_FAIL_THRESHOLD = 2
DEFAULT_CHUNK_BYTES = 3 * 1024 * 1024  # 3 MiB raw (~4 MiB base64) per CDP WebSocket frame


@dataclass(frozen=True)
class PublisherQuota:
    name: str
    origin_url: str
    max_per_window: int
    batch_size: int
    pause_seconds: float
    cooldown_seconds: int
    workers: int = 1
    timeout_ms: int = 25_000


PUBLISHER_QUOTAS: dict[str, PublisherQuota] = {
    "elsevier": PublisherQuota(
        name="elsevier",
        origin_url="https://www.sciencedirect.com/",
        max_per_window=175,
        batch_size=25,
        pause_seconds=6.5,
        cooldown_seconds=18 * 60,
        workers=1,
        timeout_ms=45_000,
    ),
    "tf": PublisherQuota(
        name="tf",
        origin_url="https://www.tandfonline.com/",
        max_per_window=350,
        batch_size=1,
        pause_seconds=0.85,
        cooldown_seconds=15 * 60,
        workers=2,
        timeout_ms=25_000,
    ),
    "springer": PublisherQuota(
        name="springer",
        origin_url="https://link.springer.com/",
        max_per_window=10_000,
        batch_size=1,
        pause_seconds=0.5,
        cooldown_seconds=5 * 60,
        workers=2,
        timeout_ms=25_000,
    ),
    "wiley": PublisherQuota(
        name="wiley",
        origin_url="https://onlinelibrary.wiley.com/",
        max_per_window=300,
        batch_size=1,
        pause_seconds=1.5,
        cooldown_seconds=15 * 60,
        workers=1,
        timeout_ms=30_000,
    ),
    "ieee": PublisherQuota(
        name="ieee",
        origin_url="https://ieeexplore.ieee.org/",
        max_per_window=10,
        batch_size=1,
        pause_seconds=3.5,
        cooldown_seconds=18 * 60,
        workers=1,
        timeout_ms=25_000,
    ),
    "sage": PublisherQuota(
        name="sage",
        origin_url="https://sage.cnpereading.com/",
        max_per_window=200,
        batch_size=1,
        pause_seconds=1.0,
        cooldown_seconds=15 * 60,
        workers=1,
        timeout_ms=25_000,
    ),
    "informs": PublisherQuota(
        name="informs",
        origin_url="https://pubsonline.informs.org/",
        max_per_window=200,
        batch_size=1,
        pause_seconds=1.0,
        cooldown_seconds=15 * 60,
        workers=1,
        timeout_ms=25_000,
    ),
    "ebsco": PublisherQuota(
        name="ebsco",
        origin_url="https://research.ebsco.com/",
        max_per_window=200,
        batch_size=1,
        pause_seconds=1.6,
        cooldown_seconds=15 * 60,
        workers=1,
        timeout_ms=30_000,
    ),
    "proquest": PublisherQuota(
        name="proquest",
        origin_url="https://www.proquest.com/",
        max_per_window=200,
        batch_size=1,
        pause_seconds=1.6,
        cooldown_seconds=15 * 60,
        workers=1,
        timeout_ms=30_000,
    ),
    "siam": PublisherQuota(
        name="siam",
        origin_url="https://epubs.siam.org/",
        max_per_window=250,
        batch_size=1,
        pause_seconds=1.2,
        cooldown_seconds=15 * 60,
        workers=1,
        timeout_ms=30_000,
    ),
    "acm": PublisherQuota(
        name="acm",
        origin_url="https://dl.acm.org/",
        max_per_window=250,
        batch_size=1,
        pause_seconds=1.2,
        cooldown_seconds=15 * 60,
        workers=1,
        timeout_ms=30_000,
    ),
    "cn_oa": PublisherQuota(
        name="cn_oa",
        origin_url="",
        max_per_window=10_000,
        batch_size=1,
        pause_seconds=0.6,
        cooldown_seconds=10 * 60,
        workers=3,
        timeout_ms=120_000,
    ),
    "cnki": PublisherQuota(
        name="cnki",
        origin_url="https://kns.cnki.net/",
        max_per_window=20,
        batch_size=4,
        pause_seconds=1.8,
        cooldown_seconds=10 * 60,
        workers=3,
        timeout_ms=30_000,
    ),
}

# Known Chinese engineering / management official journal OA portals
# slider_guarded=True portals MUST route directly to CNKI (never bypass sliders)
@dataclass(frozen=True)
class ChinesePortalSpec:
    domain: str
    family: str  # "magtech" | "alljournals" | "sciengine" | "ijournals"
    journal_keywords: tuple[str, ...]
    exclude_keywords: tuple[str, ...] = ()
    slider_guarded: bool = False
    workers: int = 3
    stream_deadline_sec: float = 120.0


CHINESE_OA_PORTALS: tuple[ChinesePortalSpec, ...] = (
    ChinesePortalSpec(
        domain="cims-journal.cn",
        family="magtech",
        journal_keywords=("计算机集成制造系统", "cims"),
        workers=4,
        stream_deadline_sec=180.0,
    ),
    ChinesePortalSpec(
        domain="cmemo.org.cn",
        family="magtech",
        journal_keywords=("中国机械工程", "zgjxgc"),
        workers=3,
    ),
    ChinesePortalSpec(
        domain="cjmenet.com.cn",
        family="magtech",
        journal_keywords=("机械工程学报", "jxgcxb"),
        workers=3,
    ),
    ChinesePortalSpec(
        domain="jorms.net",
        family="magtech",
        journal_keywords=("运筹与管理", "ycygl"),
        workers=3,
    ),
    ChinesePortalSpec(
        domain="zgglkx.com",
        family="magtech",
        journal_keywords=("中国管理科学", "zgglkx"),
        workers=3,
    ),
    ChinesePortalSpec(
        domain="kzyjc.alljournals.cn",
        family="alljournals",
        journal_keywords=("控制与决策", "kzyjc"),
        workers=3,
    ),
    ChinesePortalSpec(
        domain="iej.gdut.edu.cn",
        family="sciengine",
        journal_keywords=("工业工程", "gygc"),
        exclude_keywords=("工业工程与管理",),
        workers=3,
    ),
    ChinesePortalSpec(
        domain="aas.net.cn",
        family="sciengine",
        journal_keywords=("自动化学报", "zdhxb"),
        workers=3,
    ),
    ChinesePortalSpec(
        domain="jcta.ijournals.cn",
        family="ijournals",
        journal_keywords=("控制理论与应用", "kzllyyy"),
        slider_guarded=True,
        workers=1,
    ),
)

HTTP_TRACK_PUBLISHERS = frozenset({"springer", "cn_oa", "direct_oa", "openalex_oa", "elsevier_tdm", "wiley_tdm"})
# Start cooldown-constrained (IEEE 18m, Elsevier 18m) & fast-probe (INFORMS -> EBSCO/ProQuest -> OpenAlex) channels FIRST
# so cooldown timers and OpenAlex background threads overlap with T&F / Wiley / SIAM / ACM / SAGE / CNKI for free.
BROWSER_TRACK_ORDER = ("ieee", "informs", "ebsco", "proquest", "elsevier", "tf", "wiley", "siam", "acm", "sage", "cnki")
