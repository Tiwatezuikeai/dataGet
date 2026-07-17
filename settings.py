# Scrapy settings for dataGet project

import asyncio
import os
import sys
from pathlib import Path

# Windows 编码修复 — Git Bash 下 Python 检测 stdout 为 gbk (codepage 936)，
# 导致 print() / logger 输出中文乱码。强制 UTF-8 使终端输出正常。
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# Windows 上 asyncio 需要 SelectorEventLoopPolicy（否则 Scrapy async start() 会失败）
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

# 启用 asyncio reactor — 支持 async def start() async generator
TWISTED_REACTOR = "twisted.internet.asyncioreactor.AsyncioSelectorReactor"

# 加载 .env 文件（不提交到 git）
_env_path = Path(__file__).parent / ".env"
if _env_path.exists():
    with open(_env_path, encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _key, _val = _line.split("=", 1)
                _key, _val = _key.strip(), _val.strip().strip("\"'")
                if _key and not os.environ.get(_key):
                    os.environ.setdefault(_key, _val)

BOT_NAME = "dataGet"

SPIDER_MODULES = ["spiders"]
NEWSPIDER_MODULE = "spiders"

# Obey robots.txt rules
ROBOTSTXT_OBEY = False  # skills.sh 为技能索引平台，非目标网站

# Configure delays
DOWNLOAD_DELAY = 0.5
RANDOMIZE_DOWNLOAD_DELAY = True

# Configure maximum concurrent requests
CONCURRENT_REQUESTS = 8
CONCURRENT_REQUESTS_PER_DOMAIN = 4

# Disable cookies (enabled by default)
COOKIES_ENABLED = False

# Enable and configure the AutoThrottle extension
AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 1.0
AUTOTHROTTLE_MAX_DELAY = 30.0
AUTOTHROTTLE_TARGET_CONCURRENCY = 2.0

# Retry configuration
RETRY_ENABLED = True
RETRY_TIMES = 2
RETRY_HTTP_CODES = [500, 502, 503, 504, 429]

# Download timeout
DOWNLOAD_TIMEOUT = 30

# Override the default request headers
DEFAULT_REQUEST_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
}

# Enable downloader middlewares
DOWNLOADER_MIDDLEWARES = {
    "middlewares.metrics_middleware.PrometheusMetricsMiddleware": 100,
    # 队列深度/心跳监控（独立 Redis 连接，单机和分布式均可用）
    "middlewares.distributed.RedisQueueDepthMiddleware": 200,
}

# Prometheus 指标端口（每个 Worker 一个端口）
PROMETHEUS_METRICS_PORT = 9100

# Enable item pipelines
ITEM_PIPELINES = {
    "pipelines.skills_pipeline.SkillsCsvPipeline": 800,
}

# ============================================================
# Redis 连接（三阶段队列通信必需：discovery → tree → download）
# 所有爬虫（skills_discovery, skills_tree, skills_download）均直接
# 通过 Redis 队列交换数据，不再依赖单进程顺序执行。
# ============================================================
REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
REDIS_ENCODING = "utf-8"
# REDIS_PARAMS: 强制 RESP2 协议 — RESP3 在 pipeline 事务中会尝试 UTF-8 解码二进制 pickle 数据
REDIS_PARAMS = {
    "protocol": 2,
    "decode_responses": False,  # Scrapy-Redis 用 pickle 序列化存储二进制，不要解码
}

# ============================================================
# Scrapy-Redis 分布式调度（可选）
# 设置环境变量 SCRAPY_DISTRIBUTED=1 启用
# 启用后爬虫使用 Redis 持久化队列 + 跨 Worker 去重 + 聚合统计
# ============================================================
_DISTRIBUTED = os.environ.get("SCRAPY_DISTRIBUTED", "0") == "1"
if _DISTRIBUTED:
    # ── 调度器（Redis 持久化队列，爬虫重启后不丢失） ──
    SCHEDULER = "scrapy_redis.scheduler.Scheduler"
    SCHEDULER_PERSIST = True
    SCHEDULER_FLUSH_ON_START = False  # 不清空已有队列（断点续爬）
    SCHEDULER_QUEUE_CLASS = "scrapy_redis.queue.SpiderPriorityQueue"
    DUPEFILTER_CLASS = "scrapy_redis.dupefilter.RFPDupeFilter"
    DUPEFILTER_DEBUG = False

    # ── 统计收集（Redis 聚合，所有 Worker 的统计合并） ──
    STATS_CLASS = "scrapy_redis.stats.RedisStatsCollector"
    STATS_EXPORT_INTERVAL = 30  # 每 30 秒同步一次统计到 Redis

    # ── 中间件（队列深度已在全局注册，此处追加配额感知中间件） ──
    DOWNLOADER_MIDDLEWARES.update({
        "middlewares.distributed.GitHubQuotaAwareMiddleware": 350,
    })

    # ── 扩展 ──
    EXTENSIONS = {
        "scrapy.extensions.closespider.CloseSpider": None,  # 禁用自动关闭（分布式）
    }

    # ── Git 共享存储（Docker 挂载卷） ──
    SKILLS_OUTPUT_ROOT = os.environ.get(
        "SKILLS_OUTPUT_ROOT",
        "/app/data/Local_Agent_Skills_Dataset",
    )

else:
    # 单机模式
    EXTENSIONS = {}

# 日志配置
_LOG_DIR = Path(__file__).parent / "logs"
if not _DISTRIBUTED:
    # 确保日志目录存在（Scrapy 不会自动创建）
    _LOG_DIR.mkdir(parents=True, exist_ok=True)
    LOG_FILE = os.environ.get("LOG_FILE", str(_LOG_DIR / "scrapy.log"))
else:
    # 分布式/Docker 模式：日志输出到 stdout，由容器日志驱动收集
    LOG_FILE = None

# Explicitly disable feed exports (we use custom pipelines for output)
FEEDS = {}
FEED_EXPORT_ENABLED = False

# Configure log
LOG_LEVEL = "INFO"
LOG_ENCODING = "utf-8"  # 日志文件显式 UTF-8 编码

