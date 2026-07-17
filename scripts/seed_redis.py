#!/usr/bin/env python3
"""
Redis 种子脚本 — 向 Scrapy-Redis 队列注入起始 URL / 下载任务。

支持两种模式:
  1. discovery（默认）: 注入 API 分页 URL → skills_discovery 爬虫消费
  2. download: 注入仓库下载任务 → skills_download 爬虫消费
  3. all: 同时注入两种

使用方式:
    # 注入 discovery 队列（API 分页 URL）
    python scripts/seed_redis.py --mode discovery

    # 注入下载任务（需要先有 skills_metadata.json）
    python scripts/seed_redis.py --mode download --tasks tasks.json

    # 全部注入
    python scripts/seed_redis.py --mode all

    # 通过 Docker（使用 config 挂载卷中的任务文件）
    docker compose --profile full up scheduler
"""

import argparse
import json
import logging
import os
import sys

import redis

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
logger = logging.getLogger("seed_redis")

# ── 配置 ────────────────────────────────────────────────────

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")

# 技能发现队列（skills_discovery 爬虫消费）
DISCOVERY_QUEUE_KEY = "skills_discovery:start_urls"

# 技能树发现队列（skills_tree 爬虫消费）
TREE_QUEUE_KEY = "skills_tree:tasks"

# 技能下载队列（skills_download 爬虫消费）
DOWNLOAD_QUEUE_KEY = "skills_download:tasks"

# skills.sh API 分页 URL（共 49 页）
API_PAGE_URLS = [
    f"https://www.skills.sh/api/skills/all-time/{page}"
    for page in range(0, 49)
]

# ── 逻辑 ────────────────────────────────────────────────────


def connect() -> redis.Redis:
    logger.info("Connecting to Redis: %s", REDIS_URL)
    r = redis.from_url(REDIS_URL, decode_responses=True)
    r.ping()
    logger.info("Redis 连接成功")
    return r


def seed_discovery(r: redis.Redis) -> int:
    """
    注入 API 分页 URL 到 discovery 队列。
    这些 URL 将被 skills_discovery 爬虫消费。
    """
    queue_key = DISCOVERY_QUEUE_KEY

    # 检查现有队列
    existing = r.llen(queue_key)
    if existing > 0:
        logger.warning("队列 '%s' 已有 %d 条，清空后重新注入...", queue_key, existing)
        r.delete(queue_key)

    # 注入 API 分页 URL
    for url in API_PAGE_URLS:
        r.lpush(queue_key, url)

    count = r.llen(queue_key)
    logger.info("→ 注入 %d 个 API 分页 URL 到 '%s'", count, queue_key)

    if count > 0:
        sample = r.lrange(queue_key, 0, 3)
        logger.info("  样本: %s", sample)

    return count


def seed_tree(r: redis.Redis, tasks_file: str = "") -> int:
    """
    注入仓库树发现任务到 tree 队列。
    从 metadata.csv 或 JSON 文件构建包含完整技能列表的仓库任务。
    这些任务将被 skills_tree 爬虫消费。
    """
    queue_key = TREE_QUEUE_KEY

    # 检查现有队列
    existing = r.llen(queue_key)
    if existing > 0:
        logger.warning("队列 '%s' 已有 %d 条，清空后重新注入...", queue_key, existing)
        r.delete(queue_key)

    tasks = []
    if tasks_file and os.path.isfile(tasks_file):
        with open(tasks_file, encoding="utf-8") as f:
            tasks = json.load(f)
        logger.info("从文件 '%s' 读取 %d 个 Tree 发现任务", tasks_file, len(tasks))
    else:
        tasks = _build_tree_tasks_from_metadata()
        if not tasks:
            logger.warning("无可用任务，跳过 tree 注入")
            return 0

    for task in tasks:
        r.lpush(queue_key, json.dumps(task))

    count = r.llen(queue_key)
    logger.info("→ 注入 %d 个仓库 Tree 发现任务到 '%s'", count, queue_key)
    return count


def _build_tree_tasks_from_metadata() -> list[dict]:
    """
    从本地 metadata.csv 提取仓库和技能信息，构建 Tree 发现任务。
    与 Phase 1 推送的任务格式一致（含完整的 skills 列表）。
    """
    import csv
    from collections import defaultdict

    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    csv_path = os.path.join(project_root, "Local_Agent_Skills_Dataset", "metadata.csv")

    if not os.path.isfile(csv_path):
        logger.info("未找到 metadata.csv (%s)，跳过任务构建", csv_path)
        return []

    repos: dict[str, dict] = {}
    with open(csv_path, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            source = row.get("Source Repository", "").strip()
            target = row.get("Target GitHub Path", "").strip()
            skill_name = row.get("Skill Name", "").strip()
            if not source or "/" not in source:
                continue
            parts = source.split("/")
            owner, repo_name = parts[0], parts[1]
            repo_key = f"{owner}/{repo_name}"
            if repo_key not in repos:
                repos[repo_key] = {
                    "repo_key": repo_key,
                    "owner": owner,
                    "repo": repo_name,
                    "branch": "main",
                    "skills": [],
                }
            if skill_name:
                repos[repo_key]["skills"].append({
                    "skill_name": skill_name,
                    "source": target or f"skills/{skill_name}",
                })

    tasks = list(repos.values())
    logger.info("从 metadata.csv 构建 %d 个 Tree 发现任务 (%d 技能)",
                len(tasks), sum(len(t["skills"]) for t in tasks))
    return tasks


def seed_download(r: redis.Redis, tasks_file: str = "") -> int:
    """
    注入仓库下载任务到 download 队列。
    可从 JSON 文件读取，或使用内置示例。
    """
    queue_key = DOWNLOAD_QUEUE_KEY

    # 检查现有队列
    existing = r.llen(queue_key)
    if existing > 0:
        logger.warning("队列 '%s' 已有 %d 条，清空后重新注入...", queue_key, existing)
        r.delete(queue_key)

    tasks = []
    if tasks_file and os.path.isfile(tasks_file):
        # 从文件读取任务
        with open(tasks_file, encoding="utf-8") as f:
            tasks = json.load(f)
        logger.info("从文件 '%s' 读取 %d 个下载任务", tasks_file, len(tasks))
    else:
        # 注入示例任务（从本地 metadata 重建）
        tasks = _build_tasks_from_metadata()
        if not tasks:
            logger.warning("无可用任务，跳过 download 注入")
            return 0

    for task in tasks:
        r.lpush(queue_key, json.dumps(task))

    count = r.llen(queue_key)
    logger.info("→ 注入 %d 个仓库下载任务到 '%s'", count, queue_key)
    return count


def _build_tasks_from_metadata() -> list[dict]:
    """
    从本地 metadata.csv 提取仓库信息，构建下载任务。
    这是兜底方案：先从 API 跑完 discovery 获取到 CSV 后，
    再通过此函数构建 download 任务。
    """
    import csv
    from collections import defaultdict

    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    csv_path = os.path.join(project_root, "Local_Agent_Skills_Dataset", "metadata.csv")

    if not os.path.isfile(csv_path):
        logger.info("未找到 metadata.csv (%s)，跳过任务构建", csv_path)
        return []

    repos: dict[str, dict] = {}
    with open(csv_path, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            source = row.get("Source Repository", "").strip()
            target = row.get("Target GitHub Path", "").strip()
            if not source or "/" not in source:
                continue
            parts = source.split("/")
            owner, repo_name = parts[0], parts[1]
            repo_key = f"{owner}/{repo_name}"
            if repo_key not in repos:
                repos[repo_key] = {
                    "repo_key": repo_key,
                    "owner": owner,
                    "repo": repo_name,
                    "branch": "main",
                    "skills": [],
                    "checkout_dirs": [],
                }
            skill_name = row.get("Skill Name", "").strip()
            if skill_name:
                repos[repo_key]["skills"].append([skill_name, f"skills/{skill_name}"])
                repos[repo_key]["checkout_dirs"].append(f"skills/{skill_name}")

    tasks = list(repos.values())
    # 去重 checkout_dirs
    for t in tasks:
        t["checkout_dirs"] = list(set(t["checkout_dirs"]))

    logger.info("从 metadata.csv 构建 %d 个仓库下载任务", len(tasks))
    return tasks


def clear_all(r: redis.Redis):
    """清空所有 dataGet 相关的 Redis 队列（重置环境）。"""
    keys_to_clear = [
        DISCOVERY_QUEUE_KEY,
        DOWNLOAD_QUEUE_KEY,
        "skills:metadata_items",
        "dist:tree_processed_repos",
        "dist:crawl_stats",
        "skills_download:processing",
    ]
    cleared = 0
    for key in keys_to_clear:
        if r.exists(key):
            r.delete(key)
            logger.info("清空: %s", key)
            cleared += 1
    if cleared == 0:
        logger.info("无队列需要清空")
    return cleared


# ── CLI ────────────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(description="dataGet Redis 种子脚本")
    parser.add_argument(
        "--mode", choices=["discovery", "tree", "download", "all", "clear"],
        default="discovery",
        help="注入模式 (默认: discovery)",
    )
    parser.add_argument(
        "--tasks", type=str, default="",
        help="任务 JSON 文件路径（tree/download 模式使用）",
    )
    parser.add_argument(
        "--redis-url", type=str, default=REDIS_URL,
        help="Redis URL (默认: %s)" % REDIS_URL,
    )
    args = parser.parse_args()

    r = connect()

    if args.mode == "clear":
        n = clear_all(r)
        logger.info("清除完成: %d 个 key", n)
        sys.exit(0)

    if args.mode in ("discovery", "all"):
        seed_discovery(r)

    if args.mode in ("tree", "all"):
        seed_tree(r, args.tasks)

    if args.mode in ("download", "all"):
        seed_download(r, args.tasks)

    # 打印队列状态
    print(f"\n=== Redis 队列状态 ===")
    for key in [DISCOVERY_QUEUE_KEY, TREE_QUEUE_KEY, DOWNLOAD_QUEUE_KEY]:
        length = r.llen(key)
        print(f"  {key}: {length} 条")
    print()

    logger.info("Seed 完成")


if __name__ == "__main__":
    main()
