"""
skills_tree — Phase 2: Tree API 文件发现

从 Redis skills_tree:tasks 队列消费仓库任务，对每个仓库发起 GitHub Tree API
请求，使用 TreeMatcher（9 类模糊匹配）发现 SKILL.md，将匹配结果推送至
skills_download:tasks 队列供 Phase 3 消费。

工作流:
  1. 从 Redis skills_tree:tasks BLPOP 逐条消费仓库任务（支持多 Worker）
  2. 对每个仓库发起 Tree API (递归) 请求
  3. 遍历文件树，通过 9 类模式匹配识别 SKILL.md
  4. 孤儿 SKILL.md 反向匹配 + 嵌套目录探索
  5. 推送匹配结果到 skills_download:tasks

运行:
  scrapy crawl skills_tree                        # 单 Worker
  SCRAPY_DISTRIBUTED=1 scrapy crawl skills_tree   # 多 Worker (BLPOP + SADD 去重)
"""

import json
import os
import time
from typing import Optional

import scrapy
import redis as redis_module

from utils.tree_matcher import TreeMatcher, skill_dir_name
from utils.github_token import get_next_token, token_count


class SkillsTreeSpider(scrapy.Spider):
    """Phase 2: Tree API 文件发现 + 9 类模糊匹配。"""

    name = "skills_tree"
    allowed_domains = [
        "api.github.com", "github.com",
    ]

    custom_settings = {
        "LOG_LEVEL": "INFO",
        "COOKIES_ENABLED": False,
        "ROBOTSTXT_OBEY": False,
        "CONCURRENT_REQUESTS": 8,
        "CONCURRENT_REQUESTS_PER_DOMAIN": 4,
        "AUTOTHROTTLE_ENABLED": False,
        "DOWNLOAD_DELAY": 0,
        "HTTPERROR_ALLOWED_CODES": [401, 403, 404, 429],
        "DOWNLOADER_MIDDLEWARES": {
            "middlewares.metrics_middleware.PrometheusMetricsMiddleware": 100,
            "middlewares.distributed.GitHubQuotaAwareMiddleware": 350,
        },
        "ITEM_PIPELINES": {},
        "RETRY_ENABLED": True,
        "RETRY_TIMES": 1,
        "RETRY_HTTP_CODES": [500, 502, 503, 504],
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._start_time = time.time()
        self._project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

        # Redis 连接
        redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
        self._redis = redis_module.from_url(redis_url, decode_responses=True)
        self._redis.ping()
        self.logger.info("已连接 Redis: %s", redis_url)

        # TreeMatcher 实例
        self._matcher = TreeMatcher(logger=self.logger)

        # 统计
        self._repos_total = 0
        self._repos_skipped = 0
        self._skills_matched = 0
        self._skills_unmatched = 0
        self._skills_from_failed_api = 0
        self._repos_with_unmatched = 0
        self._repos_truncated = 0

    # ==================================================================
    # 分布式任务消费（BLPOP 逐条 + SADD 去重，支持多 Worker 水平扩展）
    # ==================================================================

    def start_requests(self):
        """从 Redis 逐条消费任务，为每个未处理的仓库发起 Tree API 请求。

        使用 BLPOP 替代原 LPOP 批量加载，多个 Worker 可同时从同一队列消费，
        SADD 原子操作保证每个仓库只被一个 Worker 处理。
        """
        self.logger.info("Tree Spider 启动 — Token 数量: %d", token_count())

        # 队列诊断
        queue_size = self._redis.llen("skills_tree:tasks")
        processing_size = self._redis.scard("skills_tree:processing")
        self.logger.info(
            "队列诊断: skills_tree:tasks=%d (待消费), skills_tree:processing=%d (已有标记)",
            queue_size, processing_size,
        )

        # BLPOP 逐条消费（支持多 Worker 竞争）
        tasks = []
        skipped = 0
        processing_key = "skills_tree:processing"
        while True:
            try:
                result = self._redis.blpop("skills_tree:tasks", timeout=2)
            except redis_module.RedisError as e:
                self.logger.warning("Redis BLPOP 异常: %s", e)
                break
            if result is None:
                break  # 队列空，超时退出
            _, task_json = result
            try:
                task = json.loads(task_json)
            except json.JSONDecodeError as e:
                self.logger.error("任务 JSON 解析失败: %s", e)
                continue

            repo_key = task.get("repo_key", "unknown")
            num_skills = len(task.get("skills", []))
            # 分布式安全: SADD 返回 0 表示已被其他 Worker 处理
            if self._redis.sadd(processing_key, repo_key):
                # TTL 兜底：防止异常退出导致 processing 残留，3600s 后自动过期
                self._redis.expire(processing_key, 3600)
                tasks.append(task)
            else:
                skipped += 1
                if skipped <= 10:
                    self.logger.warning("仓库在 processing 集合中已存在, 跳过: %s (%d 技能)", repo_key, num_skills)

        self._repos_total = len(tasks)
        self._repos_skipped = skipped
        self.logger.info(
            "消费 skills_tree:tasks: 共 %d 个仓库任务 (跳过 %d 个已处理)",
            self._repos_total, skipped,
        )

        if not tasks:
            self.logger.info("队列为空，无待处理仓库")
            return

        self.logger.info("加载 %d 个仓库任务，开始 Tree API 发现...", len(tasks))
        for task in tasks:
            yield self._make_tree_request(task)

    def _make_tree_request(self, task: dict) -> scrapy.Request:
        """创建 Tree API 请求。"""
        owner = task["owner"]
        repo = task["repo"]
        repo_key = task["repo_key"]
        branch = "main"
        url = f"https://api.github.com/repos/{owner}/{repo}/git/trees/{branch}?recursive=1"
        headers = {
            "User-Agent": "dataGet/1.0",
            "Accept": "application/vnd.github+json",
        }
        token = get_next_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return scrapy.Request(
            url,
            callback=self.parse_tree_response,
            errback=self._tree_api_errback,
            meta={
                "task": task,
                "repo_key": repo_key,
                "branch": branch,
                "owner": owner,
                "repo": repo,
                "_num_skills": len(task.get("skills", [])),
            },
            headers=headers,
            priority=100,
        )

    # ==================================================================
    # Tree API 响应处理
    # ==================================================================

    def parse_tree_response(self, response):
        """解析 Tree API 响应, 匹配技能并推送下载任务到 Redis。"""
        meta = response.meta
        task = meta["task"]
        repo_key = meta["repo_key"]
        owner = meta["owner"]
        repo = meta["repo"]
        branch = meta["branch"]
        skills_list = task["skills"]  # [{skill_name, source}]
        skill_names = [s["skill_name"] for s in skills_list]

        # ---- 404 → 重试 master ----
        if response.status == 404 and branch == "main":
            self.logger.debug("Tree 404 (main): %s → 重试 master", repo_key)
            master_url = (f"https://api.github.com/repos/{owner}/{repo}"
                          f"/git/trees/master?recursive=1")
            headers = {
                "User-Agent": "dataGet/1.0",
                "Accept": "application/vnd.github+json",
            }
            master_token = get_next_token()
            if master_token:
                headers["Authorization"] = f"Bearer {master_token}"
            yield scrapy.Request(
                master_url,
                callback=self.parse_tree_response,
                errback=self._tree_api_errback,
                meta={**meta, "branch": "master"},
                headers=headers,
                priority=100,
            )
            return

        # ---- 非 200 → 全部标记未匹配 ----
        if response.status not in (200,):
            self.logger.warning("Tree API %d: %s, %d 个技能标记未匹配",
                                response.status, repo_key, len(skills_list))
            self._skills_unmatched += len(skills_list)
            self._skills_from_failed_api += len(skills_list)
            self._repos_with_unmatched += 1
            self.logger.warning("Tree %s: HTTP %d, %d 技能标记为未匹配",
                                repo_key, response.status, len(skills_list))
            self._report_repo_result(repo_key, matched=0, total=len(skills_list))
            return

        # ---- 解析 Tree ----
        try:
            data = response.json()
        except Exception as e:
            self.logger.error("Tree API JSON 解析失败 %s: %s", repo_key, e)
            self._skills_unmatched += len(skills_list)
            self._repos_with_unmatched += 1
            self._report_repo_result(repo_key, matched=0, total=len(skills_list))
            return

        tree = data.get("tree", [])

        # 第一次遍历: 为每个 SKILL.md 推断技能名
        matched = []       # [(skill_name, raw_base)]
        orphan_skillmd = []  # [(path, raw_base)] — 无法推断的 SKILL.md
        seen_skill_names: set[str] = set()

        for entry in tree:
            if entry.get("type") != "blob":
                continue
            path: str = entry["path"]
            if not path.endswith("/SKILL.md"):
                continue

            skill_name = self._matcher.infer_skill_name(
                path, skill_names, owner, repo,
            )
            if skill_name:
                if skill_name not in seen_skill_names:
                    seen_skill_names.add(skill_name)
                    raw_base = "" if path == "SKILL.md" else path[: -len("/SKILL.md")]
                    matched.append((skill_name, raw_base))
            else:
                raw_base = "" if path == "SKILL.md" else path[: -len("/SKILL.md")]
                orphan_skillmd.append((path, raw_base))

        matched_set = {name for name, _ in matched}
        unmatched = [s for s in skills_list if s["skill_name"] not in matched_set]
        pending_names = [s["skill_name"] for s in unmatched]

        # ---- 截断处理 ----
        if data.get("truncated"):
            self._repos_truncated += 1
            self.logger.warning("Tree 截断: %s (%d 条目, %d/%d 技能已匹配)",
                                repo_key, len(tree), len(matched_set), len(skills_list))
            # 尝试从已有 tree 数据恢复
            truncated_matches = self._matcher.find_matches_in_truncated_tree(
                tree, unmatched, owner, repo,
            )
            for skill_name, raw_base in truncated_matches:
                matched.append((skill_name, raw_base))
                matched_set.add(skill_name)
            pending_names = [n for n in pending_names if n not in matched_set]

            # 截断状态: 深度探索 skills/ 目录
            if pending_names or orphan_skillmd:
                self._schedule_truncated_exploration(
                    data, meta, pending_names, orphan_skillmd, matched_set,
                )
                # 注意: matched/unmatched 计数由回调处理
                return  # 延迟推送，等深层探索完毕

        # ---- 孤儿 SKILL.md 反向匹配 ----
        if pending_names and orphan_skillmd:
            orphan_matches = self._matcher.find_orphan_matches(
                orphan_skillmd, pending_names, owner, repo,
            )
            for skill_name, raw_base in orphan_matches:
                matched.append((skill_name, raw_base))
                matched_set.add(skill_name)
            pending_names = [n for n in pending_names if n not in matched_set]

        # ---- 嵌套 skills 目录探索 ----
        if pending_names:
            nested_matches = self._matcher.find_nested_matches(
                tree, set(pending_names), owner, repo,
            )
            for skill_name, raw_base in nested_matches:
                matched.append((skill_name, raw_base))
                matched_set.add(skill_name)
            pending_names = [n for n in pending_names if n not in matched_set]

        # ---- 推送匹配结果到 skills_download:tasks ----
        if matched:
            self._push_download_task(repo_key, owner, repo, branch, matched)

        # ---- 统计 ----
        self._skills_matched += len(matched_set)
        remaining = [s for s in skills_list if s["skill_name"] not in matched_set]
        if remaining:
            self._skills_unmatched += len(remaining)
            self._repos_with_unmatched += 1
            self.logger.info("Tree %s: %d 匹配, %d 未匹配",
                             repo_key, len(matched_set), len(remaining))
        else:
            self.logger.info("Tree %s: %d 全部匹配", repo_key, len(matched_set))

        self._report_repo_result(repo_key, len(matched_set), len(skills_list))

    def _tree_api_errback(self, failure):
        """Tree API 连接错误处理。"""
        meta = failure.request.meta
        repo_key = meta.get("repo_key", "?")
        task = meta.get("task", {})
        skills_list = task.get("skills", [])
        self.logger.warning("Tree API 连接失败 %s: %s", repo_key, str(failure.value)[:200])
        self._skills_unmatched += len(skills_list)
        self._skills_from_failed_api += len(skills_list)
        self._repos_with_unmatched += 1
        self._report_repo_result(repo_key, matched=0, total=len(skills_list))

    # ==================================================================
    # 截断深度探索
    # ==================================================================

    def _schedule_truncated_exploration(self, data: dict, meta: dict,
                                         pending_names: list[str],
                                         orphan_skillmd: list[tuple[str, str]],
                                         matched_set: set[str]):
        """截断 Tree 的深度探索: 非递归根目录 Tree + skills/ 子目录。"""
        tree = data.get("tree", [])
        owner = meta["owner"]
        repo = meta["repo"]
        branch = meta.get("branch", "main")

        # 收集根目录下的子目录
        root_subdirs: dict[str, str] = {}  # name → sha
        skills_sha = None
        for entry in tree:
            if entry.get("type") != "tree":
                continue
            p = entry["path"]
            if "/" in p:
                continue  # 只取根级目录
            if p == "skills":
                skills_sha = entry["sha"]
            elif not p.startswith("."):
                root_subdirs[p] = entry["sha"]

        headers = {
            "User-Agent": "dataGet/1.0",
            "Accept": "application/vnd.github+json",
        }
        explore_token = get_next_token()
        if explore_token:
            headers["Authorization"] = f"Bearer {explore_token}"

        repo_key = meta["repo_key"]
        remaining = [s for s in meta["task"]["skills"]
                     if s["skill_name"] not in matched_set]

        # 如果有 skills/ 目录，深入探索
        if skills_sha:
            skills_tree_url = (f"https://api.github.com/repos/{owner}/{repo}"
                               f"/git/trees/{skills_sha}")
            req = scrapy.Request(
                skills_tree_url,
                callback=self._parse_skills_subtree,
                meta={
                    "repo_key": repo_key, "owner": owner, "repo": repo,
                    "branch": branch, "matched_set": matched_set,
                    "_pending": remaining, "_root_subdirs": root_subdirs,
                },
                headers=headers, priority=75,
            )
            self.crawler.engine.crawl(req)
        else:
            # 无 skills/ → 尝试根级目录名匹配
            newly = []
            for s in remaining[:]:
                skill_name = s["skill_name"]
                if skill_name in root_subdirs:
                    newly.append((skill_name, skill_name))
                else:
                    matched = self._matcher.fuzzy_match(
                        skill_name, list(root_subdirs.keys()), owner, repo,
                    )
                    if matched:
                        newly.append((skill_name, matched))
            if newly:
                for sn, rb in newly:
                    matched_set.add(sn)
                self._push_download_task(repo_key, owner, repo, branch, newly)
                self._skills_matched += len(newly)
            still = [s for s in remaining if s["skill_name"] not in matched_set]
            if still:
                self._skills_unmatched += len(still)
                self._repos_with_unmatched += 1
            self._report_repo_result(repo_key, len(matched_set),
                                     len(meta["task"]["skills"]))

    def _parse_skills_subtree(self, response):
        """解析 skills/ 子目录，与 pending 技能尝试匹配。"""
        if response.status != 200:
            return
        meta = response.meta
        repo_key = meta["repo_key"]
        owner = meta["owner"]
        repo = meta["repo"]
        branch = meta["branch"]
        matched_set = meta["matched_set"]
        pending: list[dict] = meta["_pending"]

        try:
            data = response.json()
        except Exception:
            return

        # 收集 skills/ 下的子目录名
        subdir_names: dict[str, str] = {}
        for entry in data.get("tree", []):
            if entry.get("type") == "tree":
                subdir_names[entry["path"].split("/")[-1]] = entry["sha"]

        newly = []
        for s in pending[:]:
            skill_name = s["skill_name"]
            if skill_name in subdir_names:
                newly.append((skill_name, f"skills/{skill_name}"))
                pending.remove(s)
            else:
                matched = self._matcher.fuzzy_match(
                    skill_name, list(subdir_names.keys()), owner, repo,
                )
                if matched:
                    newly.append((skill_name, f"skills/{matched}"))
                    pending.remove(s)

        if newly:
            for sn, rb in newly:
                matched_set.add(sn)
            self._push_download_task(repo_key, owner, repo, branch, newly)
            self._skills_matched += len(newly)

        if pending:
            self._skills_unmatched += len(pending)
            self._repos_with_unmatched += 1

        self._report_repo_result(repo_key, len(matched_set),
                                 len(meta["_pending"]) + len(newly))

    # ==================================================================
    # Redis 推送 + 进度报告
    # ==================================================================

    def _push_download_task(self, repo_key: str, owner: str, repo: str,
                             branch: str, matched: list[tuple[str, str]]):
        """将匹配结果推送至 skills_download:tasks。"""
        task = {
            "repo_key": repo_key,
            "owner": owner,
            "repo": repo,
            "branch": branch,
            "skills": matched,
            "checkout_dirs": sorted(set(rb for _, rb in matched if rb)),
        }
        self._redis.lpush("skills_download:tasks", json.dumps(task))

    def _report_repo_result(self, repo_key: str, matched: int, total: int):
        """输出单仓库进度 + 清理 processing 标记。"""
        if total == 0:
            return
        pct = matched / total * 100
        self.logger.debug("Tree done %s: %d/%d matched (%.0f%%)",
                          repo_key, matched, total, pct)
        # 清理 processing 标记，允许增量检测下次正确识别此仓库
        try:
            self._redis.srem("skills_tree:processing", repo_key)
        except Exception:
            pass

    # ==================================================================
    # 关闭摘要
    # ==================================================================

    def closed(self, reason):
        """输出 Tree API 阶段摘要。"""
        elapsed = time.time() - self._start_time
        total = self._skills_matched + self._skills_unmatched

        self.logger.info("")
        self.logger.info("=" * 60)
        self.logger.info("  skills_tree (Phase 2) 完成")
        self.logger.info("=" * 60)
        self.logger.info("  耗时:              %.1f min (%.0f s)", elapsed / 60, elapsed)
        self.logger.info("  处理仓库数:        %d (%d 跳过, %d 截断)",
                         self._repos_total, self._repos_skipped, self._repos_truncated)
        self.logger.info("  匹配技能数:        %d", self._skills_matched)
        self.logger.info("  未匹配技能数:      %d (其中 API 失败: %d)",
                         self._skills_unmatched, self._skills_from_failed_api)
        self.logger.info("  含未匹配的仓库数:  %d", self._repos_with_unmatched)
        self.logger.info("")
        self.logger.info(
            "Done — %d repos, %d matched, %d unmatched, %d API failed  |  下一阶段: scrapy crawl skills_download",
            self._repos_total, self._skills_matched, self._skills_unmatched, self._skills_from_failed_api,
        )
