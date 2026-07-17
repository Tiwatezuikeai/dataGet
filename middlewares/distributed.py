"""
分布式爬虫中间件。

包含:
  - RedisQueueDepthMiddleware: Redis 队列深度上报 Prometheus
  - GitHubQuotaAwareMiddleware: GitHub API 配额感知的请求调速
  - 一致性哈希分片工具函数: should_process()

注册方式（settings.py 分布式模式自动注册）:
    DOWNLOADER_MIDDLEWARES = {
        ...
        "middlewares.distributed.RedisQueueDepthMiddleware": 200,
        "middlewares.distributed.GitHubQuotaAwareMiddleware": 350,
    }
"""

import os
import time

from prometheus_client import Gauge
from scrapy import signals

from middlewares.metrics_middleware import RATE_LIMIT_REMAINING, _worker_label
from utils.github_token import token_preview


# ══════════════════════════════════════════════════════════════
# Prometheus 指标（distributed 特有）
# ══════════════════════════════════════════════════════════════

QUEUE_DEPTH = Gauge(
    "crawler_queue_depth",
    "Current Redis queue depth",
    ["spider", "queue", "worker"],
)

WORKER_COUNT = Gauge(
    "worker_count",
    "Number of online workers",
    ["spider"],
)


# ══════════════════════════════════════════════════════════════
# 1. Redis 队列深度中间件
# ══════════════════════════════════════════════════════════════

class RedisQueueDepthMiddleware:
    """
    定期间隔上报 Redis 队列深度到 Prometheus。

    独立维护 Redis 连接（不再依赖 spider._redis），
    因此单机模式下也能正常工作。
    """

    QUEUES_TO_MONITOR = [
        "skills_discovery:start_urls",
        "skills_tree:tasks",
        "skills_download:tasks",
    ]

    @classmethod
    def from_crawler(cls, crawler):
        middleware = cls()
        middleware._redis_url = os.environ.get(
            "REDIS_URL",
            crawler.settings.get("REDIS_URL", "redis://localhost:6379/0"),
        )
        middleware._redis = None
        crawler.signals.connect(middleware.spider_opened, signal=signals.spider_opened)
        crawler.signals.connect(middleware.spider_closed, signal=signals.spider_closed)
        return middleware

    def _ensure_redis(self):
        """建立或复用 Redis 连接。"""
        if self._redis is not None:
            try:
                self._redis.ping()
                return self._redis
            except Exception:
                self._redis = None
        try:
            import redis as redis_module
            self._redis = redis_module.from_url(self._redis_url, decode_responses=True)
            self._redis.ping()
        except Exception:
            self._redis = None
        return self._redis

    def spider_opened(self, spider):
        r = self._ensure_redis()
        if not r:
            spider.logger.info("Redis 不可用，队列深度/心跳监控跳过")
            return
        # 注册 Worker 心跳
        self._heartbeat_key = f"worker:heartbeat:{spider.name}"
        r.sadd(f"worker:active:{spider.name}", os.environ.get("WORKER_ID", "standalone"))
        r.expire(f"worker:active:{spider.name}", 300)
        r.setex(self._heartbeat_key, 120, time.time())
        spider.logger.debug("队列深度监控已启动 (Redis: %s)", self._redis_url)

    def spider_closed(self, spider):
        r = self._ensure_redis()
        if not r:
            return
        # 清理心跳
        r.srem(f"worker:active:{spider.name}", os.environ.get("WORKER_ID", "standalone"))

    def process_response(self, request, response, spider):
        self._report_queue_depth(spider)
        return response

    def process_exception(self, request, exception, spider):
        self._report_queue_depth(spider)
        return None

    def _report_queue_depth(self, spider):
        """上报所有关键队列的深度。"""
        r = self._ensure_redis()
        if not r:
            return
        try:
            for queue_name in self.QUEUES_TO_MONITOR:
                depth = r.llen(queue_name)
                QUEUE_DEPTH.labels(
                    spider=spider.name, queue=queue_name, worker=_worker_label(),
                ).set(depth)
            # Worker 数量
            active = r.scard(f"worker:active:{spider.name}")
            WORKER_COUNT.labels(spider=spider.name).set(active)
        except Exception:
            pass  # Redis 连接失败时不中断爬虫


# ══════════════════════════════════════════════════════════════
# 2. GitHub API 配额感知中间件
# ══════════════════════════════════════════════════════════════

class GitHubQuotaAwareMiddleware:
    """
    感知 GitHub API 剩余配额，动态调整请求速率。

    当配额 < 10% 时大幅降低 DOWNLOAD_DELAY 以保护剩余配额；
    配额恢复后还原速度。
    """

    QUOTA_HEADERS = {
        "limit": "X-RateLimit-Limit",
        "remaining": "X-RateLimit-Remaining",
        "reset": "X-RateLimit-Reset",
    }

    # 不同域名的基数延迟（秒）
    BASE_DELAY = {
        "api.github.com": 0.5,
        "skills.sh": 0.3,
        "www.skills.sh": 0.3,
    }

    # 配额阈值：当剩余百分比低于该值时开始降速
    QUOTA_THRESHOLDS = [
        (0.05, 15.0),   # < 5%  → 15 秒延迟
        (0.10, 8.0),    # < 10% → 8 秒
        (0.25, 3.0),    # < 25% → 3 秒
        (0.50, 1.0),    # < 50% → 1 秒
    ]

    def __init__(self):
        self._last_adjust = 0

    def process_response(self, request, response, spider):
        if "api.github.com" not in request.url:
            return response

        remaining = response.headers.get(b"X-RateLimit-Remaining")
        limit = response.headers.get(b"X-RateLimit-Limit")

        if remaining is not None and limit is not None:
            remaining = int(remaining)
            limit = int(limit)
            ratio = remaining / max(limit, 1)

            # 从 Authorization 头提取 Token 标识
            tid = "unknown"
            auth = request.headers.get(b"Authorization", b"")
            if auth.startswith(b"Bearer "):
                raw_token = auth[7:].decode()
                tid = token_preview(full_token=raw_token)

            # 上报 Prometheus（区分 Token）
            RATE_LIMIT_REMAINING.labels(api="github", worker=_worker_label(), token=tid).set(remaining)

            # 动态调整延迟（每 10 秒最多调整一次）
            now = time.time()
            if now - self._last_adjust > 10:
                self._last_adjust = now
                delay = 0.5  # 默认
                for threshold, throttle_delay in self.QUOTA_THRESHOLDS:
                    if ratio < threshold:
                        delay = throttle_delay
                        break

                # 尝试设置爬虫级别的 DOWNLOAD_DELAY
                # Scrapy 会在 crawl 启动后冻结 settings，静默忽略即可
                try:
                    spider.crawler.settings.set("DOWNLOAD_DELAY", delay, priority="cmdline")
                    spider.logger.debug(
                        "GitHub 配额 %d/%d (%.0f%%), DOWNLOAD_DELAY → %.1fs",
                        remaining, limit, ratio * 100, delay,
                    )
                except TypeError:
                    # settings 已冻结（crawl 启动后），静默忽略
                    pass

        return response


# ══════════════════════════════════════════════════════════════
# 3. 一致性哈希分片工具函数
# ══════════════════════════════════════════════════════════════

import hashlib


def _hash_belongs_to(key: str, worker_id: int, total_workers: int) -> bool:
    """核心分片判定：key 的 MD5 哈希 % total_workers == worker_id。"""
    if total_workers <= 1:
        return True
    hash_val = int(hashlib.md5(key.encode()).hexdigest(), 16)
    return hash_val % total_workers == worker_id


def should_process(key: str) -> bool:
    """
    根据 WORKER_ID / TOTAL_WORKERS 环境变量判定当前 Worker 是否应处理此 key。
    供 Spider 或中间件直接调用。
    """
    wid = int(os.environ.get("WORKER_ID", "0"))
    total = int(os.environ.get("TOTAL_WORKERS", "1"))
    return _hash_belongs_to(key, wid, total)
