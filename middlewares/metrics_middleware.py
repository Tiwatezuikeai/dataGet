"""
Prometheus 指标暴露中间件。

每个 Worker 启动一个 HTTP 服务（默认 :9100）暴露 Prometheus 指标，
供 Prometheus Server 拉取。所有指标均携带 worker 标签，支持按 Worker 维度聚合/筛选。

暴露的 HTTP 端点:
  - GET /metrics    — Prometheus 指标
  - GET /health     — 健康检查（返回 worker 信息）

注: Python 3.13/Windows 下 prometheus_client 的 Histogram.observe() 会导致
Scrapy 回调静默中断，因此仅使用 Counter 和 Gauge 指标。

使用方式（settings.py）:
    DOWNLOADER_MIDDLEWARES = {
        "middlewares.metrics_middleware.PrometheusMetricsMiddleware": 100,
    }
"""

import os
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn

from prometheus_client import Counter, Gauge, generate_latest, REGISTRY
from scrapy import signals

from utils.github_token import token_count, get_all_tokens, token_preview


def _worker_label() -> str:
    """从环境变量获取当前 Worker ID。"""
    return os.environ.get("WORKER_ID", "standalone")


# ── 全局指标定义 ─────────────────────────────────────────────
# 所有指标带 worker 标签，支持按 Worker 维度的聚合与筛选

PAGES_SCRAPED = Counter(
    "crawler_pages_total",
    "Total pages scraped",
    ["spider", "status", "worker"],
)

ITEMS_SCRAPED = Counter(
    "crawler_items_total",
    "Total items scraped",
    ["spider", "type", "worker"],
)

RATE_LIMIT_REMAINING = Gauge(
    "ratelimit_remaining",
    "API rate limit remaining per token",
    ["api", "worker", "token"],
)

GITHUB_TOKENS_COUNT = Gauge(
    "github_tokens_count",
    "Number of GitHub tokens configured",
    ["worker"],
)

# ── Worker 自身健康指标 ─────────────────────────────────────

WORKER_UP = Gauge(
    "worker_up",
    "Worker metrics server is up (1=alive). Includes actual_port label for debugging.",
    ["worker", "actual_port"],
)

# ── Phase 3 下载进度指标 ──────────────────────────────────

SKILLS_DOWNLOAD_TOTAL = Counter(
    "skills_download_total",
    "Total skills download results (ok/fail/skip)",
    ["status", "worker"],
)

SKILLS_DOWNLOAD_IN_PROGRESS = Gauge(
    "skills_download_in_progress",
    "Number of repositories currently being cloned",
    ["worker"],
)

SKILLS_DISCOVERY_TOTAL = Gauge(
    "skills_discovery_total",
    "Total skills discovered in Phase 1 (set by SkillsCsvPipeline on close)",
    ["worker"],
)


class _MetricsHandler(BaseHTTPRequestHandler):
    """自定义 HTTP 处理器，同时支持 /metrics 和 /health。"""

    def do_GET(self):
        if self.path == "/health":
            self._handle_health()
        else:
            self._handle_metrics()

    def _handle_health(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        body = (
            f"OK\n"
            f"worker={_worker_label()}\n"
            f"pid={os.getpid()}\n"
            f"github_tokens={token_count()}\n"
        )
        self.wfile.write(body.encode())

    def _handle_metrics(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.end_headers()
        self.wfile.write(generate_latest(REGISTRY))

    def log_message(self, fmt, *args):
        msg = fmt % args
        # 抑制健康检查的日志（会频繁刷日志）
        if "/health" in msg:
            return
        super().log_message(fmt, *args)


class _ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    """线程化 HTTP 服务器，允许 Scrapy 继续处理请求。"""
    allow_reuse_address = True
    daemon_threads = True


class PrometheusMetricsMiddleware:
    """
    下载器中间件：记录请求/响应指标到 Prometheus。
    """

    @classmethod
    def from_crawler(cls, crawler):
        middleware = cls()
        middleware._prometheus_port = crawler.settings.getint("PROMETHEUS_METRICS_PORT", 9100)
        middleware._worker_id = _worker_label()
        middleware._actual_port = None
        crawler.signals.connect(middleware.spider_opened, signal=signals.spider_opened)
        crawler.signals.connect(middleware.spider_closed, signal=signals.spider_closed)
        return middleware

    def spider_opened(self, spider):
        port = self._prometheus_port
        for attempt in range(5):
            try:
                httpd = _ThreadedHTTPServer(("0.0.0.0", port), _MetricsHandler)
                # 在后台线程启动 HTTP 服务器
                t = threading.Thread(target=httpd.serve_forever, daemon=True)
                t.start()
                self._actual_port = port
                self._httpd = httpd
                # 设置 worker_up=1，标签包含实际端口号供调试
                WORKER_UP.labels(worker=self._worker_id, actual_port=str(port)).set(1)
                # 上报 Token 数
                GITHUB_TOKENS_COUNT.labels(worker=self._worker_id).set(token_count())
                spider.logger.info(
                    "✅ Prometheus metrics server started on :%d for spider '%s' (worker=%s, tokens=%d)",
                    port, spider.name, self._worker_id, token_count(),
                )
                return
            except OSError:
                if attempt < 4:
                    port += 1
                else:
                    spider.logger.warning(
                        "无法启动 Prometheus HTTP server (端口 %d-%d 均被占用), 跳过指标暴露",
                        self._prometheus_port, port,
                    )

    def spider_closed(self, spider):
        """爬虫关闭时置 worker_up=0 并关闭 HTTP 服务器。"""
        if self._actual_port is not None:
            WORKER_UP.labels(worker=self._worker_id, actual_port=str(self._actual_port)).set(0)
            spider.logger.info(
                "Prometheus metrics server on :%d marked down (spider closed)",
                self._actual_port,
            )
        if hasattr(self, "_httpd"):
            try:
                self._httpd.shutdown()
            except Exception:
                pass

    def process_request(self, request, spider):
        return None

    def process_response(self, request, response, spider):
        # 记录页面爬取
        PAGES_SCRAPED.labels(
            spider=spider.name,
            status=response.status,
            worker=self._worker_id,
        ).inc()

        # 记录 GitHub API 剩余配额（区分 Token）
        if "api.github.com" in request.url:
            remaining = response.headers.get("X-RateLimit-Remaining")
            if remaining is not None:
                # 从 Authorization 头提取 Token 标识
                tid = "unknown"
                auth = request.headers.get(b"Authorization", b"")
                if auth.startswith(b"Bearer "):
                    raw_token = auth[7:].decode()
                    tid = token_preview(full_token=raw_token)
                RATE_LIMIT_REMAINING.labels(api="github", worker=self._worker_id, token=tid).set(int(remaining))

        return response

    def process_exception(self, request, exception, spider):
        PAGES_SCRAPED.labels(
            spider=spider.name,
            status=0,
            worker=self._worker_id,
        ).inc()
        return None
