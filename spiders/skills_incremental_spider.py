"""
skills_incremental — Phase 4a: 增量更新检测

检测 skills.sh API 中新增的技能（不在 skills:known Redis Set 中的），
将新技能按仓库缓冲后推送至 skills_tree:tasks 队列，由 Phase 2+3 处理。

启动时机：Phase 3 (skills_download) 完全结束后。

工作流：
  1. 首次运行：从 metadata.csv 种子化 skills:known Redis Set
  2. 获取 API 全部 49 页
  3. 对每个技能检查 skills:known（SADD 原子操作）
  4. 新技能 → 缓冲到仓库
  5. 全部 API 完成后，推送新仓库到 skills_tree:tasks
  6. 不产出 metadata item（全量快照由 Phase 1 维护）

运行：
  scrapy crawl skills_incremental                        # 增量检测并推送
  scrapy crawl skills_incremental -a max_skills=50       # 限制新技能数
  python scripts/run_incremental_watcher.py              # 编排脚本（推荐）
"""

import csv
import json
import os
import random
import time
from typing import Optional

import scrapy
import redis as redis_module


class SkillsIncrementalSpider(scrapy.Spider):
    """Phase 4a: 增量检测 — 对比 API 与 skills:known，推送新任务。"""

    name = "skills_incremental"
    allowed_domains = [
        "www.skills.sh", "skills.sh",
    ]

    custom_settings = {
        "LOG_LEVEL": "INFO",
        "COOKIES_ENABLED": False,
        "ROBOTSTXT_OBEY": False,
        "CONCURRENT_REQUESTS": 4,
        "AUTOTHROTTLE_ENABLED": False,
        "DOWNLOAD_DELAY": 1.0,
        "HTTPERROR_ALLOWED_CODES": [401, 403, 404, 429],
        "ITEM_PIPELINES": {},  # 增量检测不产 metadata item
    }

    # ============ Redis Key ============
    _KNOWN_SET_KEY = "skills:known"

    # ============ __init__ ============

    def __init__(self, *args, **kwargs):
        max_skills_arg = kwargs.pop("max_skills", None)
        super().__init__(*args, **kwargs)

        self._start_time = time.time()
        self._project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

        # Redis 连接
        redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
        self._redis = redis_module.from_url(redis_url, decode_responses=True)
        self._redis.ping()
        self.logger.info("已连接 Redis: %s", redis_url)

        # API 分页控制
        self._api_pages_pending = 49
        self._api_finalized = False
        self._api_cancelled = False

        # 统计
        self._api_total = 0         # API 返回总技能数
        self._known_count = 0       # 本次新增到 skills:known 的技能数
        self._new_skill_count = 0   # 确认为"新"的技能数
        self._max_skills = self._resolve_max_skills(max_skills_arg)

        # 仓库缓冲（只缓冲新技能）
        self._repo_skills_buffer: dict[str, dict] = {}
        self._repos_pushed: set[str] = set()

        # 首次运行标记
        self._initial_seed_done = False

    def _resolve_max_skills(self, arg: Optional[str]) -> Optional[int]:
        """解析 max_skills 参数 — 限制本次增量处理的新技能数量。"""
        if arg is not None:
            arg = arg.strip().lower()
            if arg in ("", "all", "0"):
                return None
            try:
                v = int(arg)
                if v > 0:
                    return v
            except ValueError:
                pass
        return None

    # ==================================================================
    # 引导：种子化 skills:known
    # ==================================================================

    def _seed_known_from_metadata(self) -> int:
        """从 metadata.csv 读取已知技能，种子化 skills:known。

        返回：从 CSV 加载的技能数（0 表示无可用的 CSV 种子数据）。
        """
        csv_path = self._find_metadata_csv()
        if not csv_path:
            self.logger.info("metadata.csv 未找到，将从 API 结果首次填充 skills:known")
            return 0

        count = 0
        try:
            with open(csv_path, encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                has_skill_id = "Skill ID" in (reader.fieldnames or [])
                for row in reader:
                    source = (row.get("Source Repository") or "").strip()
                    if has_skill_id:
                        skill_id = (row.get("Skill ID") or "").strip()
                    else:
                        # 兼容旧格式：用 Skill Name 代替（可能不精确）
                        skill_id = (row.get("Skill Name") or "").strip()
                        # 将 display_name 转为可能的 skillId 格式（小写、空格转连字符）
                        skill_id = skill_id.lower().replace(" ", "-")

                    if not source or not skill_id:
                        continue

                    key = f"{source}/{skill_id}"
                    self._redis.sadd(self._KNOWN_SET_KEY, key)
                    count += 1
        except Exception as e:
            self.logger.warning("读取 metadata.csv 失败: %s", e)
            return 0

        if not has_skill_id:
            self.logger.warning(
                "metadata.csv 缺少 Skill ID 列，已用 Skill Name 近似匹配 "
                "（可能存在偏差，建议重新运行 Phase 1 更新 CSV 格式）"
            )

        self.logger.info("从 metadata.csv 种子化 skills:known: %d 条", count)
        return count

    def _find_metadata_csv(self) -> Optional[str]:
        """查找 metadata.csv，优先使用环境变量指定路径。"""
        env_root = os.environ.get("SKILLS_OUTPUT_ROOT")
        if env_root:
            path = os.path.join(env_root, "metadata.csv")
            if os.path.isfile(path):
                return path

        # 默认路径
        path = os.path.join(self._project_root, "Local_Agent_Skills_Dataset", "metadata.csv")
        if os.path.isfile(path):
            return path

        # 当前目录
        path = os.path.join(self._project_root, "metadata.csv")
        if os.path.isfile(path):
            return path

        return None

    # ==================================================================
    # API 请求
    # ==================================================================

    def start_requests(self):
        """入口：种子化 skills:known + 发送第一页 API 请求。"""
        known_size = self._redis.scard(self._KNOWN_SET_KEY)

        if known_size == 0:
            # 首次运行：从 metadata.csv 种子化
            csv_seeded = self._seed_known_from_metadata()

            # 如果 CSV 没有可用数据，从 API 全量填充（首次作为基线）
            if csv_seeded == 0:
                self._initial_seed_done = True
                self.logger.info("skills:known 为空，将在 API 首次获取时作为基线填充")
        else:
            self.logger.info("skills:known 已有 %d 条已知技能", known_size)

        limit_str = str(self._max_skills) if self._max_skills else "不限"
        self.logger.info("增量检测启动 — 新技能上限: %s", limit_str)

        yield scrapy.Request(
            "https://www.skills.sh/api/skills/all-time/0",
            callback=self.parse_api_page,
            errback=self._api_page_errback,
            priority=300,
            meta={"page_num": 0},
        )

    def parse_api_page(self, response):
        """解析 API 分页: 对比 skills:known，缓冲新技能。"""
        if self._api_cancelled:
            return

        # ---- 429 退避 ----
        if response.status == 429:
            retry_count = response.meta.get("api_retry", 0)
            if retry_count < 8:
                delay = 30 * (1.5 ** retry_count) + random.uniform(0, 10)
                new_meta = dict(response.meta)
                new_meta["api_retry"] = retry_count + 1
                new_meta["download_delay"] = delay
                yield scrapy.Request(
                    response.url, callback=self.parse_api_page,
                    errback=self._api_page_errback,
                    meta=new_meta, priority=200 - retry_count, dont_filter=True,
                )
                return
            else:
                self.logger.warning("API 429 重试耗尽，跳过 %s", response.url)
                self._api_cancelled = True
                self._finalize()
                return

        try:
            data = json.loads(response.text)
            skills = data.get("skills", [])
        except Exception as e:
            self.logger.error("API JSON 解析失败: %s", e)
            skills = []

        # ---- 首次全量填充模式 ----
        if self._initial_seed_done:
            for skill in skills:
                source = skill.get("source", "")
                skill_id = skill.get("skillId", "")
                if source and skill_id:
                    key = f"{source}/{skill_id}"
                    self._redis.sadd(self._KNOWN_SET_KEY, key)
                    self._known_count += 1

            self._api_pages_pending -= 1
            self.logger.info(
                "首次基线填充: page=%d, skills=%d (已填充 %d)",
                response.meta["page_num"], len(skills), self._known_count,
            )

            # page 0 时调度后续分页，后续页面只计数
            if response.meta["page_num"] == 0:
                self._schedule_next_pages(0)
            self._check_finalize()
            return

        # ---- 正常增量检测模式 ----
        limit_hit = False
        page_new = 0

        for skill in skills:
            source = skill.get("source", "")
            skill_id = skill.get("skillId", "")
            if not source or not skill_id:
                continue

            key = f"{source}/{skill_id}"
            self._api_total += 1

            # max_skills 限制
            if self._max_skills is not None and self._new_skill_count >= self._max_skills:
                limit_hit = True
                break

            # SADD: 0=已存在 1=新增
            added = self._redis.sadd(self._KNOWN_SET_KEY, key)
            if added:
                self._new_skill_count += 1
                page_new += 1
                self._buffer_skill(source, skill_id)

        self._known_count += page_new
        self._api_pages_pending -= 1

        # 进度日志
        if skills:
            self.logger.info(
                "API page=%d: %d skills, %d 新 (累计新: %d, 已知: %d)",
                response.meta["page_num"], len(skills),
                page_new, self._new_skill_count, self._api_total - self._new_skill_count,
            )

        # 分页请求
        page_num = response.meta["page_num"]
        if page_num == 0:
            remaining = 0 if limit_hit else 48
            self._api_pages_pending = remaining
            for p in range(1, remaining + 1):
                yield scrapy.Request(
                    f"https://www.skills.sh/api/skills/all-time/{p}",
                    callback=self.parse_api_page,
                    errback=self._api_page_errback,
                    meta={"page_num": p},
                    priority=200,
                )
        elif limit_hit:
            self._cancel_pending_api_calls()

        self._check_finalize()

    def _schedule_next_pages(self, current_page: int):
        """首次基线填充模式下，发送后续分页请求。"""
        if current_page != 0:
            return
        remaining = 48
        self._api_pages_pending = remaining
        for p in range(1, remaining + 1):
            self.crawler.engine.crawl(
                scrapy.Request(
                    f"https://www.skills.sh/api/skills/all-time/{p}",
                    callback=self.parse_api_page,
                    errback=self._api_page_errback,
                    meta={"page_num": p},
                    priority=200,
                )
            )

    def _api_page_errback(self, failure):
        self._api_pages_pending -= 1
        self._check_finalize()

    def _cancel_pending_api_calls(self):
        self._api_cancelled = True
        self._api_pages_pending = 0

    # ============ 缓冲与推送 ============

    def _buffer_skill(self, source: str, skill_id: str):
        """按仓库缓冲新技能。"""
        parts = source.split("/")
        if len(parts) < 2:
            return
        owner, repo_name = parts[0], parts[1]
        if not owner or not repo_name:
            return
        repo_key = f"{owner}/{repo_name}"
        if repo_key not in self._repo_skills_buffer:
            self._repo_skills_buffer[repo_key] = {
                "owner": owner, "repo": repo_name, "skills": [],
            }
        self._repo_skills_buffer[repo_key]["skills"].append({
            "skill_name": skill_id,
            "source": source,
        })

    def _push_new_repos(self):
        """将新技能按仓库推送到 skills_tree:tasks。"""
        if not self._repo_skills_buffer:
            self.logger.info("无新技能需推送")
            return

        count = 0
        for repo_key, info in self._repo_skills_buffer.items():
            task = {
                "repo_key": repo_key,
                "owner": info["owner"],
                "repo": info["repo"],
                "skills": info["skills"],
            }
            self._redis.lpush("skills_tree:tasks", json.dumps(task))
            self._repos_pushed.add(repo_key)
            count += 1

        new_skills = sum(len(info["skills"]) for info in self._repo_skills_buffer.values())
        self.logger.info(
            "推送 %d 个新仓库 (%d 个新技能) 到 skills_tree:tasks",
            count, new_skills,
        )

    # ============ 完成判断 ============

    def _check_finalize(self):
        """API 全部完成后，推送新仓库并输出摘要。"""
        if self._api_pages_pending > 0 or self._api_finalized:
            return
        self._api_finalized = True
        self._finalize()

    def _finalize(self):
        """最终处理：推送 + 摘要。"""
        if self._initial_seed_done:
            self.logger.info(
                "首次基线填充完成: skills:known 已填充 %d 条",
                self._known_count,
            )
            return

        self._push_new_repos()

    # ============ closed — 摘要 ============

    def closed(self, reason):
        elapsed = time.time() - self._start_time

        if self._initial_seed_done:
            self.logger.info("")
            self.logger.info("=" * 60)
            self.logger.info("  skills_incremental (Phase 4a) — 首次基线填充")
            self.logger.info("=" * 60)
            self.logger.info("  耗时:        %.1f min (%.0f s)", elapsed / 60, elapsed)
            self.logger.info("  填充已知集:  %d 条", self._known_count)
            self.logger.info("  skills:known 已就绪，下次运行将检测新增技能")
            self.logger.info("")
            return

        self.logger.info("")
        self.logger.info("=" * 60)
        self.logger.info("  skills_incremental (Phase 4a) 完成")
        self.logger.info("=" * 60)
        self.logger.info("  耗时:        %.1f min (%.0f s)", elapsed / 60, elapsed)
        self.logger.info("  API 总技能:  %d", self._api_total)
        self.logger.info("  已知技能:    %d", self._api_total - self._new_skill_count)
        self.logger.info("  新发现技能:  %d", self._new_skill_count)
        self.logger.info("  新仓库推送:  %d (skills_tree:tasks)", len(self._repos_pushed))
        self.logger.info("")

        if self._new_skill_count:
            self.logger.info(
                "发现 %d 个新技能，已推送至 skills_tree:tasks → "
                "请运行: scrapy crawl skills_tree && scrapy crawl skills_download",
                self._new_skill_count,
            )
        else:
            self.logger.info("skills.sh 无新增技能，无需后续处理")
