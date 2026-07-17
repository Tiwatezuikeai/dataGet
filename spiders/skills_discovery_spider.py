"""
skills_discovery — Phase 1: API Discovery

从 skills.sh API 分页获取所有公开技能 → 按仓库缓冲 → 推送至 skills_tree:tasks

三阶段架构:
  Phase 1 (本 Spider):  skills.sh API 49 页 → 缓冲技能 → Redis 队列
  Phase 2 (skills_tree):  Redis → Tree API 文件发现 → Redis 队列
  Phase 3 (skills_download): Redis → git sparse checkout

运行:
  scrapy crawl skills_discovery                 # Phase 1: Discovery（需要 Redis）
  scrapy crawl skills_discovery -a max_skills=100  # 限制数量
  scrapy crawl skills_tree                      # Phase 2: Tree API
  scrapy crawl skills_download                  # Phase 3: git clone
"""

import json
import os
import random
import time
from typing import Optional

import scrapy
import redis as redis_module

from utils.github_token import token_count


class SkillsDiscoverySpider(scrapy.Spider):
    """Phase 1: API Discovery — 收集技能信息并推送到 Redis 队列。"""

    name = "skills_discovery"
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
        # CSV 管道负责 metadata.csv 生成
        "ITEM_PIPELINES": {
            "pipelines.skills_pipeline.SkillsCsvPipeline": 800,
        },
    }

    # ============ __init__ ============

    def __init__(self, *args, **kwargs):
        max_skills_arg = kwargs.pop("max_skills", None)
        super().__init__(*args, **kwargs)

        self._start_time = time.time()
        self._project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

        # Redis 连接（三阶段队列通信必需）
        redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
        self._redis = redis_module.from_url(redis_url, decode_responses=True)
        self._redis.ping()
        self.logger.info("已连接 Redis: %s", redis_url)

        # ── API 分页 ──
        self._api_finalized = False
        self._api_cancelled = False
        self._seen_skills: set[str] = set()
        self._yield_count = 0
        self._max_skills = self._resolve_max_skills(max_skills_arg)
        # ── 仓库缓冲 ──
        self._repo_skills_buffer: dict[str, dict] = {}
        self._repos_pushed: set[str] = set()
        self._api_page_count = 0

        # ── 非 GitHub 来源记录 ──
        self._non_github_skills: list[dict] = []

    # ============ 限制解析 ============

    def _resolve_max_skills(self, arg: Optional[str]) -> Optional[int]:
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
        # 未指定 max_skills 时默认为无限制（全量）
        return None

    # ==================================================================
    # Phase 1: API 分页 → 缓冲技能 → 推送至 Redis 队列
    # ==================================================================

    def start_requests(self):
        """发送第一页 API 请求，后续由 parse_api_page callback 驱动。"""
        limit_str = str(self._max_skills) if self._max_skills else "全部"
        self.logger.info("GITHUB_TOKEN 数量: %d, 限制: %s", token_count(), limit_str)
        self.logger.info("skills_discovery Discovery — Token 数量: %d, 下载限制: %s", token_count(), limit_str)

        yield scrapy.Request(
            "https://www.skills.sh/api/skills/all-time/0",
            callback=self.parse_api_page,
            errback=self._api_page_errback,
            priority=300,
            meta={"page_num": 0},
        )

    def parse_api_page(self, response):
        """解析 API 分页: 缓冲技能 + 产出元数据 + 增量推送到 Redis。"""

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
                req = scrapy.Request(
                    response.url, callback=self.parse_api_page,
                    errback=self._api_page_errback,
                    meta=new_meta, priority=200 - retry_count, dont_filter=True,
                )
                self.logger.info("API 429 第 %d 次重试 (%.0fs)", retry_count + 1, delay)
                yield req
                return
            else:
                self.logger.warning("API 429 重试耗尽，跳过 %s", response.url)

        limit_hit = False
        try:
            data = json.loads(response.text)
            skills = data.get("skills", [])
        except Exception as e:
            self.logger.error("API JSON 解析失败: %s", e)
            skills = []

        for skill in skills:
            source = skill.get("source", "")
            skill_id = skill.get("skillId", "")
            if not source or not skill_id:
                continue

            key = f"{source}/{skill_id}"

            # 下载数量限制
            if self._max_skills is not None and self._yield_count >= self._max_skills:
                limit_hit = True
                break

            # 去重
            if key in self._seen_skills:
                continue
            self._seen_skills.add(key)
            self._yield_count += 1

            # 计算安装量指标
            weekly = skill.get("weeklyInstalls", [])
            last_week = weekly[-1] if weekly else 0
            prev_week = weekly[-2] if len(weekly) >= 2 else 0
            trending = round((last_week - prev_week) / prev_week * 100, 1) if prev_week > 0 else 0

            # 产出元数据 (CSV pipeline)
            item = self._build_metadata_item(
                skill, source, skill_id,
                installs_24h=round(last_week / 7) if last_week else 0,
                trending_pct=trending,
            )
            yield item

            # 按仓库缓冲
            parts = source.split("/")
            if len(parts) >= 2:
                owner, repo_name = parts[0], parts[1]
                # 非 GitHub → 记录
                if "." in owner and not owner.endswith(".github.io"):
                    self._non_github_skills.append({
                        "skill_name": skill_id,
                        "source": source,
                        "display_name": skill.get("name", skill_id),
                        "installs": skill.get("installs", 0),
                    })
                else:
                    self._buffer_skill(source, skill_id)
            else:
                self._non_github_skills.append({
                    "skill_name": skill_id,
                    "source": source,
                    "display_name": skill.get("name", skill_id),
                    "installs": skill.get("installs", 0),
                })

        self._api_page_count += 1

        # 每 5 页输出一次进度
        if skills and self._yield_count % 100 < len(skills):
            self.logger.info("API 进度: %d 技能, 已处理 %d 页", self._yield_count, self._api_page_count)

        # Sequential chaining: 发起下一页请求（延时避免 429 突发）
        if limit_hit:
            self._api_cancelled = True
            self._finalize_api()
            return

        page_num = response.meta.get("page_num", 0)
        if page_num < 48:
            time.sleep(2)
            yield scrapy.Request(
                url=f"https://www.skills.sh/api/skills/all-time/{page_num + 1}",
                callback=self.parse_api_page,
                errback=self._api_page_errback,
                meta={"page_num": page_num + 1},
                priority=200,
            )
        else:
            # 最后一页完成
            self._finalize_api()

    def _api_page_errback(self, failure):
        self.logger.error("API 请求失败: %s", failure.value)
        if self._api_cancelled:
            return
        request = failure.request
        page_num = request.meta.get("page_num", 0) if request else 0
        if page_num < 48:
            time.sleep(5)
            yield scrapy.Request(
                url=f"https://www.skills.sh/api/skills/all-time/{page_num + 1}",
                callback=self.parse_api_page,
                errback=self._api_page_errback,
                meta={"page_num": page_num + 1},
                priority=200,
            )
        else:
            self._finalize_api()

    def _cancel_pending_api_calls(self):
        self._api_cancelled = True

    def _finalize_api(self):
        if self._api_finalized:
            return
        self._api_finalized = True
        self._push_remaining_repos()
        self.logger.info(
            "API 全部分页完成，共 %d 技能, %d 非 GitHub",
            self._yield_count, len(self._non_github_skills),
        )
        self.logger.info(
            "已将 %d 个仓库推送至 skills_tree:tasks 队列", len(self._repos_pushed)
        )
        self._cancel_pending_api_calls()

    def _build_metadata_item(self, skill: dict, source: str, skill_id: str,
                              installs_24h: int = 0, trending_pct: float = 0.0) -> dict:
        parts = source.split("/")
        owner = parts[0] if len(parts) >= 1 else ""
        repo_name = parts[1] if len(parts) >= 2 else ""
        return {
            "_type": "metadata",
            "skill_name": skill_id,
            "display_name": skill.get("name", skill_id) or skill_id,
            "source_repository": source,
            "owner": owner,
            "repo": repo_name,
            "target_github_path": f"https://github.com/{source}/tree/main/skills/{skill_id}" if repo_name else "",
            "installs_all_time": skill.get("installs", 0),
            "installs_24h": installs_24h,
            "installs_trending_pct": trending_pct,
            "is_official": skill.get("isOfficial", False),
        }

    # ============ 按仓库缓冲 ============

    def _buffer_skill(self, source: str, skill_id: str):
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

    # ============ Redis 队列推送（末尾一次性推送） ============

    def _push_remaining_repos(self):
        """API 完成时推送所有仓库（包含完整技能列表）到 skills_tree:tasks。"""
        if not self._repo_skills_buffer:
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
        self.logger.info("推送 %d 个仓库到 skills_tree:tasks", count)

    # ============ closed — 摘要 ============

    def closed(self, reason):
        """爬虫关闭时输出摘要。"""
        elapsed = time.time() - self._start_time

        self.logger.info("")
        self.logger.info("=" * 60)
        self.logger.info("  skills_discovery Discovery 完成")
        self.logger.info("=" * 60)
        self.logger.info("  耗时:              %.1f min (%.0f s)", elapsed / 60, elapsed)
        self.logger.info("  API 产出技能数:    %d", self._yield_count)
        self.logger.info("  缓冲仓库数:        %d", len(self._repo_skills_buffer))
        self.logger.info("  已推送仓库数:      %d (skills_tree:tasks)", len(self._repos_pushed))
        self.logger.info("  非 GitHub 来源:    %d", len(self._non_github_skills))
        self.logger.info("")

        self.logger.info(
            "Done — 技能: %d, 仓库: %d, 推送: %d, 非 GitHub: %d  |  下一阶段: skills_tree -> skills_download",
            self._yield_count, len(self._repo_skills_buffer),
            len(self._repos_pushed), len(self._non_github_skills),
        )
