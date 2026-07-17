"""
skills.sh 数据管道

处理爬虫产出的数据条目：
  1. SkillsCsvPipeline            → 收集元数据，爬取完成后生成 metadata.csv
  2. SkillsDownloadProgressPipeline → 实时上报下载进度到 Prometheus

输出目录结构：
  /Local_Agent_Skills_Dataset/     <-- 根目录（配置在 settings.py 中）
  ├── metadata.csv                 <-- 全局技能索引与数据统计
  └── Skills/                      <-- 统一的技能文件夹存放处（由 git clone 写入）
"""

import csv
import os
from typing import Any

from scrapy import Spider, signals

# Prometheus 指标
from middlewares.metrics_middleware import (
    ITEMS_SCRAPED,
    SKILLS_DISCOVERY_TOTAL,
    SKILLS_DOWNLOAD_IN_PROGRESS,
    SKILLS_DOWNLOAD_TOTAL,
    _worker_label,
)

# 共享工具

# 项目根目录（绝对路径，不受 CWD 影响）
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_OUTPUT_DIR = os.environ.get(
    "SKILLS_OUTPUT_ROOT",
    os.path.join(_PROJECT_ROOT, "Local_Agent_Skills_Dataset"),
)


class SkillsCsvPipeline:
    """
    元数据管道：收集所有技能的注册信息，在爬虫结束时生成 metadata.csv。

    单机模式：写入 metadata.csv
    分布式模式：每个 Worker 写入 metadata_{worker_id}.csv + 推送到 Redis

    CSV 字段：
      - Skill Name（技能名称）
      - Source Repository（来源仓库，格式 Owner/Repo）
      - Target GitHub Path（目标拉取路径）
      - All Time Installs（总下载量）
      - 24h Installs（估算的 24 小时下载量）
      - Trending %（周同比变化率）
      - Is Official（是否官方认证）
    """

    # CSV 列定义
    FIELD_NAMES = [
        "Skill Name",
        "Skill ID",
        "Source Repository",
        "Target GitHub Path",
        "All Time Installs",
        "24h Installs",
        "Trending %",
        "Is Official",
    ]

    # 输出根目录
    ROOT_DIR = _OUTPUT_DIR

    def __init__(self):
        self.rows: list[dict[str, Any]] = []
        self._skill_names: set = set()  # 用于去重
        self._distributed = os.environ.get("SCRAPY_DISTRIBUTED", "0") == "1"
        self._worker_id = os.environ.get("WORKER_ID", "local")

    @property
    def CSV_FILENAME(self):
        """CSV 输出路径。分布式模式下每个 Worker 独立文件。"""
        if self._distributed:
            return os.path.join(self.ROOT_DIR, f"metadata_{self._worker_id}.csv")
        return os.path.join(self.ROOT_DIR, "metadata.csv")

    def process_item(self, item: dict, spider: Spider) -> dict:
        """处理元数据条目，收集到列表中（去重后追加）。"""
        if item.get("_type") != "metadata":
            return item

        skill_name = item.get("skill_name", "")
        source_repo = item.get("source_repository", "")
        dedup_key = f"{source_repo}/{skill_name}" if source_repo else skill_name
        if not skill_name or dedup_key in self._skill_names:
            return item  # 跳过重复

        self._skill_names.add(dedup_key)

        # 上报 Prometheus Item 计数
        item_type = item.get("_type", "unknown")
        ITEMS_SCRAPED.labels(
            spider=spider.name,
            type=item_type,
            worker=_worker_label(),
        ).inc()

        self.rows.append({
            "Skill Name": item.get("display_name", skill_name),
            "Skill ID": skill_name,
            "Source Repository": item.get("source_repository", ""),
            "Target GitHub Path": item.get("target_github_path", ""),
            "All Time Installs": item.get("installs_all_time") or "",
            "24h Installs": item.get("installs_24h") or "",
            "Trending %": item.get("installs_trending_pct") or "",
            "Is Official": "Yes" if item.get("is_official") else "",
        })

        return item

    def close_spider(self, spider: Spider):
        """爬虫关闭时，将所有元数据写入 CSV。"""
        if not self.rows:
            spider.logger.warning("没有收集到任何元数据，跳过 CSV 生成")
            return

        # 确保输出目录存在
        os.makedirs(os.path.dirname(self.CSV_FILENAME), exist_ok=True)

        # 按 All Time Installs 降序排列（有数据的在前）
        def sort_key(row):
            val = row["All Time Installs"]
            if val == "" or val is None:
                return 0
            try:
                return -int(val)
            except (ValueError, TypeError):
                return 0

        self.rows.sort(key=sort_key)

        with open(self.CSV_FILENAME, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=self.FIELD_NAMES, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(self.rows)

        # 上报总发现技能数到 Prometheus（供 Phase 3 进度面板使用）
        SKILLS_DISCOVERY_TOTAL.labels(worker=_worker_label()).set(len(self.rows))

        mode = "分布式" if self._distributed else "单机"
        spider.logger.info(
            "✅ [%s] CSV 已生成：%s （共 %d 个技能）",
            mode, os.path.abspath(self.CSV_FILENAME), len(self.rows),
        )


class SkillsDownloadProgressPipeline:
    """
    Phase 3 下载进度跟踪管道。

    实时接收技能下载结果并上报到 Prometheus 指标，使 Grafana 监控面板
    能够及时展示下载进度、成功率、速率等指标。

    工作机制：
      - from_crawler 中将自身引用注册到 spider._download_progress_pipeline
      - Spider 在每次 git clone 完成后调用 pipeline.record() 上报结果
      - Pipeline 更新 Prometheus Counter/Gauge，供 Prometheus Server 拉取
      - 分布式模式下各 Worker 独立上报，Grafana 通过 sum() 聚合

    使用方式（skills_download_spider custom_settings 中启用）:
        ITEM_PIPELINES = {
            "pipelines.skills_pipeline.SkillsDownloadProgressPipeline": 800,
        }
    """

    @classmethod
    def from_crawler(cls, crawler):
        pipeline = cls()
        pipeline._worker = _worker_label()
        crawler.signals.connect(pipeline.spider_opened, signal=signals.spider_opened)
        return pipeline

    def spider_opened(self, spider):
        """将 pipeline 引用注册到 spider，供 clone 方法调用。"""
        spider._download_progress_pipeline = self
        spider.logger.debug(
            "SkillsDownloadProgressPipeline 已注册 (worker=%s)", self._worker,
        )

    def process_item(self, item: dict, spider: Spider) -> dict:
        return item

    def record(self, repo_key: str, ok: int = 0, fail: int = 0, skip: int = 0):
        """
        上报一批下载结果。

        调用方（spider）在每次 git clone 完成后，将此仓库的 ok/fail/skip
        计数传入，Pipeline 更新 Prometheus Counter。

        线程安全：prometheus_client.Counter.inc() 是原子操作。
        """
        if ok:
            SKILLS_DOWNLOAD_TOTAL.labels(status="ok", worker=self._worker).inc(ok)
        if fail:
            SKILLS_DOWNLOAD_TOTAL.labels(status="fail", worker=self._worker).inc(fail)
        if skip:
            SKILLS_DOWNLOAD_TOTAL.labels(status="skip", worker=self._worker).inc(skip)

    def set_in_progress(self, count: int):
        """设置当前正在克隆中的仓库数（Gauge）。"""
        SKILLS_DOWNLOAD_IN_PROGRESS.labels(worker=self._worker).set(count)

