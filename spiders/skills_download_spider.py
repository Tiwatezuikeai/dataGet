"""
skills_download — Phase 3: git sparse checkout 并行克隆。

从 Redis skills_download:tasks 队列消费下载任务（由 skills_tree 写入），
对每个仓库执行 git sparse checkout 并将技能文件复制到本地目录。

支持两种模式:
  - poll (默认): 持续 BLPOP 轮询 Redis，与 Phase 2 并发运行（生产者-消费者）
  - batch:      旧模式，启动时一次性加载所有任务再依次克隆

三阶段架构:
  Phase 1 (skills_discovery):  API Discovery → skills_tree:tasks
  Phase 2 (skills_tree):     Tree API 文件发现 → skills_download:tasks
  Phase 3 (本 Spider):       git sparse checkout → Skills/ 目录

运行:
  scrapy crawl skills_download                       # poll 模式（默认）
  scrapy crawl skills_download -a mode=batch          # batch 模式（向后兼容）
  python scripts/run_producer_consumer.py             # Phase 2 + 3 并发
"""

import json
import os
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed, Future
from typing import Optional

import scrapy
import redis as redis_module

from utils.tree_matcher import skill_dir_name
from utils.github_token import get_next_token, token_count


class SkillsDownloadSpider(scrapy.Spider):
    """Phase 3: 从 Redis 消费下载任务执行 git sparse checkout。"""

    name = "skills_download"
    allowed_domains = [
        "github.com",
    ]

    custom_settings = {
        "LOG_LEVEL": "INFO",
        "COOKIES_ENABLED": False,
        "ROBOTSTXT_OBEY": False,
        "CONCURRENT_REQUESTS": 8,
        "CONCURRENT_REQUESTS_PER_DOMAIN": 4,
        "AUTOTHROTTLE_ENABLED": False,
        "DOWNLOAD_DELAY": 0.5,
        "HTTPERROR_ALLOWED_CODES": [401, 403, 404, 429],
        "ITEM_PIPELINES": {
            "pipelines.skills_pipeline.SkillsDownloadProgressPipeline": 800,
        },
        "STATS_CLASS": "scrapy.statscollectors.MemoryStatsCollector",
        "DOWNLOADER_MIDDLEWARES": {
            "middlewares.metrics_middleware.PrometheusMetricsMiddleware": 100,
        },
    }

    def __init__(self, *args, **kwargs):
        max_idle = kwargs.pop("max_idle", None)
        mode = kwargs.pop("mode", "poll")
        clone_workers = kwargs.pop("clone_workers", None)
        super().__init__(*args, **kwargs)

        self._start_time = time.time()
        self._mode = mode  # "poll" 或 "batch"
        output_root = os.environ.get(
            "SKILLS_OUTPUT_ROOT",
            "/app/data/Local_Agent_Skills_Dataset",
        )
        self._skills_root = os.path.join(output_root, "Skills")
        os.makedirs(self._skills_root, exist_ok=True)

        # git clone 临时目录
        self._git_clone_temp = "/tmp/git_clone"
        os.makedirs(self._git_clone_temp, exist_ok=True)

        # 启动时清理上次残留的临时目录（应对 kill -9 等异常中断）
        self._clean_stale_temp()

        # Redis 连接
        redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
        self._redis = redis_module.from_url(redis_url, decode_responses=True)
        self._redis.ping()
        self.logger.info("Download spider 已连接 Redis: %s", redis_url)

        # 任务队列键
        self._task_queue_key = "skills_download:tasks"
        self._processing_set_key = "skills_download:processing"
        self._max_idle = int(max_idle) if max_idle else 60

        # GitHub Token（日志用，实际选取在 _clone_one_repo 中 round-robin）
        self.logger.info("GitHub Token 数量: %d", token_count())

        # 统计
        self._git_ok_count = 0
        self._git_fail_count = 0
        self._git_skip_count = 0
        self._clone_workers = int(clone_workers) if clone_workers else 4
        # 诊断计数器
        self._repos_skipped_processing = 0
        self._clone_fail_timeout = 0
        self._clone_fail_other = 0
        self._clone_fail_nogit = 0

    # ============ 临时目录保护 ============

    def _clean_stale_temp(self):
        """启动时清理残留的 git_ 临时目录，避免磁盘堆积。

        异常中断（kill -9、崩溃等）会导致 tempfile.mkdtemp 创建的
        临时目录无法被 finally 块清理。每次启动时清扫上一次的残留。
        """
        if not os.path.isdir(self._git_clone_temp):
            return
        count = 0
        for entry in os.listdir(self._git_clone_temp):
            path = os.path.join(self._git_clone_temp, entry)
            if entry.startswith("git_") and os.path.isdir(path):
                try:
                    shutil.rmtree(path, ignore_errors=True)
                    count += 1
                except Exception:
                    pass
        if count:
            self.logger.info("清理 %d 个残留 git 临时目录: %s", count, self._git_clone_temp)

    def _cleanup_current_temp(self):
        """正常退出时清理本次运行产生的所有临时目录。"""
        if os.path.isdir(self._git_clone_temp):
            try:
                shutil.rmtree(self._git_clone_temp, ignore_errors=True)
                os.makedirs(self._git_clone_temp, exist_ok=True)
            except Exception:
                pass


    # ============ start: 根据模式选择加载方式 ============

    def start_requests(self):
        """
        引擎入口：
          - batch 模式：一次性加载所有 Redis 任务缓冲到 _git_queue
          - poll 模式：直接进入轮询（实际在 closed 中执行）
        """
        if self._mode == "batch":
            self._load_tasks_batch()

        self.logger.info("模式: %s, 空闲超时: %d 秒", self._mode, self._max_idle)
        return iter([])  # 空迭代器，Spider 将立即关闭触发 closed()

    def _load_tasks_batch(self):
        """batch 模式: 一次性加载所有 Redis 任务。"""
        queue_size = self._redis.llen(self._task_queue_key)
        processing_size = self._redis.scard(self._processing_set_key)
        self.logger.info(
            "队列诊断: %s=%d, processing=%d",
            self._task_queue_key, queue_size, processing_size,
        )

        self._git_queue: dict[str, dict] = {}
        count = 0
        skip_count = 0
        while True:
            task_json = self._redis.lpop(self._task_queue_key)
            if task_json is None:
                break
            try:
                task = json.loads(task_json)
            except json.JSONDecodeError as e:
                self.logger.error("任务 JSON 解析失败: %s", e)
                continue

            repo_key = task.get("repo_key", "unknown")
            if self._redis.sismember(self._processing_set_key, repo_key):
                skip_count += 1
                if skip_count <= 10:
                    self.logger.warning("仓库在 processing 集合中已存在, 跳过: %s", repo_key)
                continue
            self._redis.sadd(self._processing_set_key, repo_key)
            self._redis.expire(self._processing_set_key, 3600)

            self._git_queue[repo_key] = {
                "owner": task["owner"],
                "repo": task["repo"],
                "branch": task.get("branch", "main"),
                "skills": [(s[0], s[1]) for s in task.get("skills", [])],
                "checkout_dirs": list(set(task.get("checkout_dirs", []))),
            }
            count += 1

        self._repos_skipped_processing = skip_count
        self.logger.info("batch 加载: %d 个仓库, %d 跳过", count, skip_count)

    # ============ closed: 根据模式执行克隆 ============

    def closed(self, reason):
        """爬虫关闭时，根据模式执行 git clone。"""
        if self._mode == "batch":
            self._closed_batch()
        else:
            self._closed_poll()

    def _closed_batch(self):
        """batch 模式: 从 _git_queue 中批量克隆（原 closed 逻辑）。"""
        if not self._git_queue:
            self.logger.info("无待下载仓库")
            return

        total_skills = sum(len(info["skills"]) for info in self._git_queue.values())
        self.logger.info(
            "batch 克隆: %d 个仓库, %d 个技能 (并行 %d 线程)",
            len(self._git_queue), total_skills, self._clone_workers,
        )

        total_ok = total_fail = total_skip = 0
        completed = 0

        # 通知 Pipeline 正在克隆的仓库数
        if hasattr(self, "_download_progress_pipeline"):
            self._download_progress_pipeline.set_in_progress(len(self._git_queue))

        with ThreadPoolExecutor(max_workers=self._clone_workers) as executor:
            futures = {
                executor.submit(self._clone_one_repo, key, info): key
                for key, info in self._git_queue.items()
            }
            for future in as_completed(futures):
                completed += 1
                repo_key = futures[future]
                # 清理 processing 标记
                try:
                    self._redis.srem(self._processing_set_key, repo_key)
                except Exception:
                    pass
                try:
                    _, ok_count, fail_count, skip_count = future.result()
                    total_ok += ok_count
                    total_fail += fail_count
                    total_skip += skip_count
                    # 实时上报下载结果到 Pipeline → Prometheus
                    if hasattr(self, "_download_progress_pipeline"):
                        self._download_progress_pipeline.record(
                            repo_key, ok=ok_count, fail=fail_count, skip=skip_count,
                        )
                    if completed % 50 == 0 or completed == len(self._git_queue):
                        self.logger.info(
                            "batch 进度: %d/%d 仓库, %d OK, %d 失败, %d 跳过",
                            completed, len(self._git_queue), total_ok, total_fail, total_skip,
                        )
                except Exception as e:
                    self.logger.warning("克隆线程异常: %s: %s", futures[future], e)

        self._git_ok_count = total_ok
        self._git_fail_count = total_fail
        self._git_skip_count = total_skip

        elapsed = time.time() - self._start_time
        self._cleanup_current_temp()
        # 设置 Phase 3 完成标志
        try:
            self._redis.setex("skills_download:completed", 604800, int(time.time()))
        except Exception:
            pass
        self.logger.info(
            "Done (batch) — %d repos, %d OK, %d skip, %d fail "
            "(timeout=%d other=%d nogit=%d) | processing_skip=%d | %.0fs",
            len(self._git_queue), total_ok, total_skip, total_fail,
            self._clone_fail_timeout, self._clone_fail_other, self._clone_fail_nogit,
            self._repos_skipped_processing, elapsed,
        )

    def _closed_poll(self):
        """
        poll 模式: 持续 BLPOP Redis 队列，任务到来即提交克隆。
        空闲超过 _max_idle 秒且无进行中的克隆时退出。
        """
        self.logger.info(
            "轮询模式启动: BLPOP %s (空闲超时=%ds, 克隆线程=%d)",
            self._task_queue_key, self._max_idle, self._clone_workers,
        )

        total_ok = total_fail = total_skip = 0
        completed = 0
        idle_since: Optional[float] = None

        with ThreadPoolExecutor(max_workers=self._clone_workers) as executor:
            pending: dict[Future, str] = {}

            while True:
                # --- 1. 尝试获取新任务（BLPOP 阻塞 2 秒）---
                task = self._try_get_task()

                if task is not None:
                    idle_since = None
                    repo_key = task.get("repo_key", "unknown")
                    info = self._build_repo_info(task)
                    if info:
                        future = executor.submit(self._clone_one_repo, repo_key, info)
                        pending[future] = repo_key
                        # 更新 Pipeline 正在克隆的仓库数
                        if hasattr(self, "_download_progress_pipeline"):
                            self._download_progress_pipeline.set_in_progress(len(pending))
                        self.logger.info("提交克隆: %s (%d 技能)", repo_key, len(info["skills"]))
                    continue

                # --- 2. 无新任务，检查完成的克隆 ---
                done_futures = [f for f in pending if f.done()]
                for f in done_futures:
                    repo_key = pending.pop(f)
                    completed += 1
                    # 清理 processing 标记（允许增量 watcher 正确判断完成）
                    try:
                        self._redis.srem(self._processing_set_key, repo_key)
                    except Exception:
                        pass
                    try:
                        _, ok, fail, skip = f.result(timeout=1)
                        total_ok += ok
                        total_fail += fail
                        total_skip += skip
                        # 实时上报下载结果到 Pipeline → Prometheus
                        if hasattr(self, "_download_progress_pipeline"):
                            self._download_progress_pipeline.record(
                                repo_key, ok=ok, fail=fail, skip=skip,
                            )
                            self._download_progress_pipeline.set_in_progress(len(pending))
                        if ok:
                            self.logger.info("✓ %s: %d OK, %d 跳过, %d 失败", repo_key, ok, skip, fail)
                    except Exception as e:
                        self.logger.warning("✗ %s 克隆异常: %s", repo_key, e)

                # --- 3. 退出判断 ---
                if not pending:
                    if idle_since is None:
                        idle_since = time.time()
                    elif time.time() - idle_since >= self._max_idle:
                        self.logger.info(
                            "空闲超时 (%ds), 结束轮询 (已处理 %d 仓库, %d OK)",
                            self._max_idle, completed, total_ok,
                        )
                        break
                else:
                    idle_since = None  # 还有进行中的克隆

            # --- 4. 等待剩余克隆 ---
            if pending:
                self.logger.info("等待 %d 个进行中的克隆完成...", len(pending))
                for f in as_completed(pending):
                    repo_key = pending[f]
                    # 清理 processing 标记
                    try:
                        self._redis.srem(self._processing_set_key, repo_key)
                    except Exception:
                        pass
                    try:
                        _, ok, fail, skip = f.result()
                        total_ok += ok
                        total_fail += fail
                        total_skip += skip
                        # 最终清扫时也上报 Pipeline
                        if hasattr(self, "_download_progress_pipeline"):
                            self._download_progress_pipeline.record(
                                repo_key, ok=ok, fail=fail, skip=skip,
                            )
                    except Exception as e:
                        self.logger.warning("克隆异常 %s: %s", repo_key, e)

        # 设置 Phase 3 完成标志
        try:
            self._redis.setex("skills_download:completed", 604800, int(time.time()))
        except Exception:
            pass
        elapsed = time.time() - self._start_time
        self._cleanup_current_temp()
        self.logger.info(
            "Done (poll) — %d repos, %d OK, %d skip, %d fail "
            "(timeout=%d other=%d nogit=%d) | %.0fs",
            completed, total_ok, total_skip, total_fail,
            self._clone_fail_timeout, self._clone_fail_other, self._clone_fail_nogit,
            elapsed,
        )



    # ============ poll 模式辅助方法 ============

    def _try_get_task(self) -> Optional[dict]:
        """
        从 Redis 获取一个任务（BLPOP 2s 超时）。
        若任务所属仓库已在 processing 集合中则跳过（去重）。
        """
        try:
            result = self._redis.blpop(self._task_queue_key, timeout=2)
        except redis_module.RedisError as e:
            self.logger.warning("Redis BLPOP 异常: %s", e)
            return None

        if result is None:
            return None  # 超时

        _, task_json = result
        try:
            task = json.loads(task_json)
        except json.JSONDecodeError as e:
            self.logger.error("任务 JSON 解析失败: %s", e)
            return None

        repo_key = task.get("repo_key", "unknown")
        # 去重：检查 processing set
        if self._redis.sismember(self._processing_set_key, repo_key):
            self.logger.debug("processing 集合中已存在, 跳过: %s", repo_key)
            return None
        self._redis.sadd(self._processing_set_key, repo_key)
        self._redis.expire(self._processing_set_key, 3600)
        return task

    def _build_repo_info(self, task: dict) -> Optional[dict]:
        """从 task dict 构建 _clone_one_repo 所需的 info dict。"""
        try:
            return {
                "owner": task["owner"],
                "repo": task["repo"],
                "branch": task.get("branch", "main"),
                "skills": [(s[0], s[1]) for s in task.get("skills", [])],
                "checkout_dirs": list(set(task.get("checkout_dirs", []))),
            }
        except KeyError as e:
            self.logger.error("任务数据缺少必要字段: %s", e)
            return None

    # ============ git clone 逻辑（双模式共享） ============

    def _clone_one_repo(self, repo_key: str, info: dict) -> tuple:
        """克隆单个仓库并复制技能文件。"""
        owner = info["owner"]
        repo_name = info["repo"]
        branch = info["branch"]
        skills = info["skills"]

        remaining_skills = []
        skipped = 0
        for skill_name, raw_base in skills:
            dst = os.path.join(self._skills_root, skill_dir_name(skill_name, repo_key))
            if os.path.isdir(dst) and any(
                os.path.isfile(os.path.join(dst, f)) for f in os.listdir(dst)
            ):
                skipped += 1
            else:
                remaining_skills.append((skill_name, raw_base))

        if not remaining_skills:
            return (repo_key, 0, 0, skipped)

        checkout_dirs = sorted(set(rb for _, rb in remaining_skills if rb))
        clone_succeeded = False
        tmpdir = None
        clone_dir = None

        # 仅使用 HTTPS 协议（容器内无 SSH 客户端）
        clone_token = get_next_token()
        if clone_token:
            clone_urls = [
                f"https://{clone_token}@github.com/{owner}/{repo_name}.git",
                f"https://github.com/{owner}/{repo_name}.git",
            ]
        else:
            clone_urls = [
                f"https://github.com/{owner}/{repo_name}.git",
            ]

        for attempt, clone_url in enumerate(clone_urls):
            if clone_succeeded:
                break

            # 动态超时：首试 120s，重试 60s（跳过 ls-remote 预检，直接尝试）
            clone_timeout = 120 if attempt == 0 else 60

            # 直接尝试指定分支，失败再试默认分支（无需 ls-remote 预检）
            branches_to_try = ([branch] if branch else []) + [None]

            for b in branches_to_try:
                if clone_succeeded:
                    break
                # HEAD 兜底用较短超时（至少 30s）
                timeout_val = clone_timeout if b is not None else max(30, clone_timeout // 2)
                try:
                    tmpdir = tempfile.mkdtemp(prefix="git_", dir=self._git_clone_temp)
                    clone_dir = os.path.join(tmpdir, "repo")
                    cmd = ["git", "clone", "--depth", "1", "--sparse"]
                    if b:
                        cmd.extend(["-b", b])
                    cmd.extend([clone_url, clone_dir])
                    subprocess.run(
                        cmd,
                        check=True, capture_output=True, timeout=timeout_val, text=True,
                    )
                    if checkout_dirs:
                        subprocess.run(
                            ["git", "-C", clone_dir, "sparse-checkout", "set"] + checkout_dirs,
                            check=True, capture_output=True, timeout=30, text=True,
                        )
                        missing_targets = set()
                        for cd in checkout_dirs:
                            cd_path = os.path.join(clone_dir, cd)
                            if not os.path.isdir(cd_path):
                                continue
                            for item in os.listdir(cd_path):
                                fp = os.path.join(cd_path, item)
                                if os.path.islink(fp) and not os.path.exists(fp):
                                    target = os.readlink(fp)
                                    target_abs = os.path.normpath(os.path.join(cd_path, target))
                                    target_rel = os.path.relpath(target_abs, clone_dir)
                                    if not target_rel.startswith(".."):
                                        missing_targets.add(os.path.dirname(target_rel))
                        if missing_targets:
                            subprocess.run(
                                ["git", "-C", clone_dir, "sparse-checkout", "add"] + sorted(missing_targets),
                                check=False, capture_output=True, timeout=15, text=True,
                            )
                    clone_succeeded = True
                except subprocess.TimeoutExpired:
                    if b is not None:
                        self.logger.debug("  %s: 分支 %s 超时, 尝试默认分支...", repo_key, branch)
                    else:
                        self.logger.warning("  [Timeout] %s git clone 超时", repo_key)
                        self._clone_fail_timeout += 1
                except subprocess.CalledProcessError as e:
                    stderr_short = (e.stderr or "")[-200:]
                    if attempt < len(clone_urls) - 1:
                        self.logger.debug("  %s clone 失败 (attempt %d): %s",
                                          repo_key, attempt + 1, stderr_short)
                    else:
                        self.logger.warning("  [Warn] %s git clone 全部失败: %s",
                                            repo_key, stderr_short)
                        self._clone_fail_other += 1
                    break  # CalledProcessError 不再试分支
                except FileNotFoundError:
                    self.logger.warning("  [Warn] git 命令未找到，跳过所有 git clone")
                    self._clone_fail_nogit += 1
                    break
                finally:
                    if not clone_succeeded and tmpdir and os.path.isdir(tmpdir):
                        shutil.rmtree(tmpdir, ignore_errors=True)
                        tmpdir = None
                        clone_dir = None

        ok_count = fail_count = 0
        if clone_succeeded and clone_dir:
            try:
                for skill_name, raw_base in remaining_skills:
                    src = os.path.join(clone_dir, raw_base) if raw_base else clone_dir
                    dst = os.path.join(self._skills_root, skill_dir_name(skill_name, repo_key))
                    try:
                        if os.path.isdir(src):
                            if os.path.isdir(dst):
                                shutil.rmtree(dst, ignore_errors=True)
                            shutil.copytree(src, dst, dirs_exist_ok=True)
                            ok_count += 1
                        elif raw_base == "" and os.path.isfile(os.path.join(clone_dir, "SKILL.md")):
                            os.makedirs(dst, exist_ok=True)
                            copied = 0
                            for item in os.listdir(clone_dir):
                                sp = os.path.join(clone_dir, item)
                                if os.path.isfile(sp):
                                    shutil.copy2(sp, os.path.join(dst, item))
                                    copied += 1
                            if copied > 0:
                                ok_count += 1
                    except (shutil.Error, OSError) as copy_err:
                        self.logger.debug("  [Copy] %s/%s: %s", repo_key, skill_name, copy_err)
            finally:
                if tmpdir and os.path.isdir(tmpdir):
                    shutil.rmtree(tmpdir, ignore_errors=True)

        if not clone_succeeded:
            fail_count = len(remaining_skills)

        return (repo_key, ok_count, fail_count, skipped)
