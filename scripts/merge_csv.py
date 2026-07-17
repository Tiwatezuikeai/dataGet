#!/usr/bin/env python3
"""
CSV 合并工具 — 将分布式 Worker 产出的多个 CSV 合并为一个。

在分布式模式下，每个 Worker 生成 metadata_{worker_id}.csv。
此脚本将所有分片合并去重后输出最终的 metadata.csv。

使用方式:
    python scripts/merge_csv.py
    python scripts/merge_csv.py --input-dir /path/to/csvs --output merged.csv
"""

import csv
import argparse
import glob
import logging
import os
import sys

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
logger = logging.getLogger("merge_csv")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DIR = os.path.join(PROJECT_ROOT, "Local_Agent_Skills_Dataset")

FIELD_NAMES = [
    "Skill Name",
    "Source Repository",
    "Target GitHub Path",
    "All Time Installs",
    "24h Installs",
    "Trending %",
    "Is Official",
]


def merge_csvs(input_dir: str, output_path: str):
    """合并指定目录下所有 metadata_*.csv 文件。"""
    pattern = os.path.join(input_dir, "metadata_*.csv")
    files = sorted(glob.glob(pattern))
    if not files:
        logger.warning("未找到任何 metadata_*.csv 文件在 %s", input_dir)
        # 尝试查找单机模式的 metadata.csv
        single = os.path.join(input_dir, "metadata.csv")
        if os.path.isfile(single):
            logger.info("找到单机模式 metadata.csv，无需合并")
        return

    logger.info("找到 %d 个 CSV 分片: %s", len(files), [os.path.basename(f) for f in files])

    seen_keys = set()
    all_rows = []

    for filepath in files:
        worker_name = os.path.basename(filepath).replace("metadata_", "").replace(".csv", "")
        count = 0
        with open(filepath, encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                skill_name = row.get("Skill Name", "")
                source = row.get("Source Repository", "")
                key = f"{source}/{skill_name}" if source else skill_name
                if key and key not in seen_keys:
                    seen_keys.add(key)
                    all_rows.append(row)
                    count += 1
        logger.info("  %s: %d 行 (%d 新)", worker_name, count, len(seen_keys))

    # 按安装量降序排序
    def sort_key(row):
        val = row.get("All Time Installs", "")
        if not val:
            return 0
        try:
            return -int(val)
        except (ValueError, TypeError):
            return 0

    all_rows.sort(key=sort_key)

    # 写入合并文件
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=FIELD_NAMES, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(all_rows)

    logger.info("合并完成: %d 个技能 → %s", len(all_rows), output_path)
    print(f"\n[合并] {len(seen_keys)} 个技能写入 {output_path}")


def main():
    parser = argparse.ArgumentParser(description="dataGet CSV 合并工具")
    parser.add_argument(
        "--input-dir", default=DEFAULT_DIR,
        help=f"CSV 目录 (默认: {DEFAULT_DIR})",
    )
    parser.add_argument(
        "--output", default=os.path.join(DEFAULT_DIR, "metadata.csv"),
        help="合并输出路径 (默认: {input_dir}/metadata.csv)",
    )
    args = parser.parse_args()

    merge_csvs(args.input_dir, args.output)


if __name__ == "__main__":
    main()
