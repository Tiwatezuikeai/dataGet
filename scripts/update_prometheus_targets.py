#!/usr/bin/env python3
"""
更新 Prometheus file_sd_configs targets JSON。

查询 Docker Compose 运行的容器，获取所有 Worker 容器的 IP 地址，
写入 prometheus/targets/workers.json 供 Prometheus 自动发现。

支持 --watch 模式持续监控容器变化。

使用方式:
    python scripts/update_prometheus_targets.py                    # 单次更新
    python scripts/update_prometheus_targets.py --watch            # 持续监控（默认 5s 间隔）
    python scripts/update_prometheus_targets.py --watch --interval 3  # 每 3 秒刷新
    python scripts/update_prometheus_targets.py --init             # 生成空 targets 文件（预热）
"""
import argparse
import json
import logging
import os
import subprocess
import sys
import time

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger("update_targets")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGETS_DIR = os.path.join(PROJECT_ROOT, "prometheus", "targets")
COMPOSE_PROJECT = os.path.basename(PROJECT_ROOT).lower()  # "dataget"

# Docker Compose container name patterns for each role
# docker compose up -d 使用下划线: dataget_tree_1
# docker compose run --rm 使用连字符: dataget-tree-run-xxxxx
ROLE_PATTERNS = {
    "discovery": [
        f"{COMPOSE_PROJECT}_discovery_1",
        f"{COMPOSE_PROJECT}-discovery-run-",
    ],
    "tree": [
        f"{COMPOSE_PROJECT}_tree_",
        f"{COMPOSE_PROJECT}-tree-run-",
    ],
    "download": [
        f"{COMPOSE_PROJECT}_download_",
        f"{COMPOSE_PROJECT}-download-run-",
    ],
}


def get_container_ip(container_name: str) -> str | None:
    """获取 Docker 容器的 IP 地址（遍历所有网络）。"""
    try:
        result = subprocess.run(
            ["docker", "inspect", container_name,
             "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"],
            capture_output=True, text=True, timeout=10,
        )
        ip = result.stdout.strip().split()[0] if result.stdout.strip() else None
        return ip if ip else None
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None


def list_containers(pattern: str) -> list[str]:
    """列出匹配前缀的 Docker 容器名称。"""
    try:
        result = subprocess.run(
            ["docker", "ps", "--format", "{{.Names}}"],
            capture_output=True, text=True, timeout=10,
        )
        names = result.stdout.strip().split("\n")
        return [n for n in names if n.startswith(pattern)]
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []


def discover_targets() -> list[dict]:
    """发现所有运行中的 Worker 容器，返回 Prometheus targets 列表。"""
    targets = []
    seen = set()

    for role, patterns in ROLE_PATTERNS.items():
        for pattern in patterns:
            for name in list_containers(pattern):
                if name in seen:
                    continue
                seen.add(name)
                ip = get_container_ip(name)
                if ip:
                    targets.append({
                        "targets": [f"{ip}:9100"],
                        "labels": {"role": role, "container": name},
                    })
                    logger.debug("发现 %s: %s → %s", role.capitalize(), name, ip)

    # 按 role 排序输出
    targets.sort(key=lambda t: t["labels"]["role"])
    return targets


def write_targets(targets: list[dict], output_path: str) -> int:
    """写入 targets JSON 文件，返回 targets 数量。"""
    with open(output_path, "w") as f:
        json.dump(targets, f, indent=2)
    return len(targets)


def write_empty_targets(output_path: str):
    """写入空 targets 文件（预热用，确保 Prometheus 启动时不报 missing 错误）。"""
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    write_targets([], output_path)
    logger.info("已生成空 targets 文件: %s", output_path)


def run_once() -> int:
    """单次更新，返回 targets 数量。"""
    os.makedirs(TARGETS_DIR, exist_ok=True)
    output_path = os.path.join(TARGETS_DIR, "workers.json")
    targets = discover_targets()
    count = write_targets(targets, output_path)
    if targets:
        logger.info(
            "已更新 %s: %d 个 targets (%s)",
            output_path, count,
            ", ".join(f"{t['labels']['role']}={t['targets'][0]}" for t in targets),
        )
    else:
        logger.info("已更新 %s: 无运行中的 Worker 容器", output_path)
    return count


def run_watch(interval: int = 5):
    """持续监控模式，每 interval 秒刷新 targets。"""
    logger.info("启动持续监控模式 (间隔 %ds, Ctrl+C 停止)...", interval)
    os.makedirs(TARGETS_DIR, exist_ok=True)
    output_path = os.path.join(TARGETS_DIR, "workers.json")

    last_count = -1
    while True:
        try:
            targets = discover_targets()
            count = write_targets(targets, output_path)

            if count != last_count:
                if targets:
                    logger.info(
                        "Targets 已更新: %d 个 (%s)",
                        count,
                        ", ".join(f"{t['labels']['role']}={t['targets'][0]}" for t in targets),
                    )
                else:
                    logger.info("Targets 已更新: 无运行中的 Worker 容器")
                last_count = count

            time.sleep(interval)
        except KeyboardInterrupt:
            logger.info("监控已停止")
            break
        except Exception as e:
            logger.warning("更新 targets 失败: %s", e)
            time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(description="更新 Prometheus file_sd targets")
    parser.add_argument("--watch", action="store_true", help="持续监控模式")
    parser.add_argument("--interval", type=int, default=5, help="监控刷新间隔（秒，默认 5）")
    parser.add_argument("--init", action="store_true", help="仅生成空 targets 文件（预热用）")
    args = parser.parse_args()

    if args.init:
        write_empty_targets(os.path.join(TARGETS_DIR, "workers.json"))
    elif args.watch:
        run_watch(interval=args.interval)
    else:
        run_once()


if __name__ == "__main__":
    main()
