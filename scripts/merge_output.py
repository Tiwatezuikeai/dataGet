#!/usr/bin/env python3
"""
数据归并脚本 — 将 MinIO 中的 Worker 分片数据合并去重为完整数据集。

流程:
1. 连接 MinIO
2. 列出所有 metadata_{worker_id}.csv 分片
3. 下载并解析，按 Skill Name 去重
4. 输出合并后的 metadata.csv + Skills/ 目录

使用方式:
    python scripts/merge_output.py                          # 需 MinIO 运行
    python scripts/merge_output.py --local-dir ./data       # 仅合并本地 CSV
"""

import argparse
import csv
import logging
import os
import sys

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
logger = logging.getLogger("merge_output")

# ── 配置 ────────────────────────────────────────────────────

MINIO_ENDPOINT = os.environ.get("MINIO_ENDPOINT", "localhost:9000")
MINIO_ACCESS_KEY = os.environ.get("MINIO_ACCESS_KEY", "minioadmin")
MINIO_SECRET_KEY = os.environ.get("MINIO_SECRET_KEY", "minioadmin")
MINIO_BUCKET = os.environ.get("MINIO_BUCKET", "crawler-output")

LOCAL_OUTPUT_DIR = os.environ.get("OUTPUT_DIR", os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "Local_Agent_Skills_Dataset",
))

FIELD_NAMES = [
    "Skill Name",
    "Source Repository",
    "Target GitHub Path",
    "All Time Installs",
    "24h Installs",
    "Trending %",
    "Is Official",
]


def parse_csv(filepath: str) -> list[dict]:
    """解析 CSV 文件，返回行列表。"""
    rows = []
    try:
        with open(filepath, encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if row.get("Skill Name", "").strip():
                    rows.append(row)
    except Exception as e:
        logger.warning("CSV 解析失败 %s: %s", filepath, e)
    return rows


def dedup_rows(all_rows: list[dict]) -> list[dict]:
    """
    按 Skill Name 去重。同名技能保留安装量最高的那条。
    安装量相同则保留首次出现的。
    """
    seen: dict[str, dict] = {}
    for row in all_rows:
        name = row.get("Skill Name", "").strip()
        if not name:
            continue
        if name not in seen:
            seen[name] = row
        else:
            # 安装量更高的优先
            try:
                existing_installs = int(seen[name].get("All Time Installs", 0) or 0)
                new_installs = int(row.get("All Time Installs", 0) or 0)
                if new_installs > existing_installs:
                    seen[name] = row
            except (ValueError, TypeError):
                pass
    return list(seen.values())


def merge_from_minio(output_dir: str = LOCAL_OUTPUT_DIR) -> int:
    """从 MinIO 拉取分片 CSV，合并去重后写入本地。"""
    try:
        import boto3
        from botocore.config import Config
        from botocore.exceptions import ClientError

        s3 = boto3.client(
            "s3",
            endpoint_url=f"http://{MINIO_ENDPOINT}",
            aws_access_key_id=MINIO_ACCESS_KEY,
            aws_secret_access_key=MINIO_SECRET_KEY,
            config=Config(signature_version="s4v4"),
            region_name="us-east-1",
        )

        # 确保 bucket 存在
        try:
            s3.head_bucket(Bucket=MINIO_BUCKET)
        except ClientError:
            logger.warning("Bucket '%s' 不存在，创建中...", MINIO_BUCKET)
            s3.create_bucket(Bucket=MINIO_BUCKET)
            logger.info("Bucket 为空，无数据可合并")
            return 0

        # 列出所有 CSV 文件
        objects = s3.list_objects_v2(Bucket=MINIO_BUCKET, Prefix="metadata_")
        csv_keys = [
            obj["Key"] for obj in objects.get("Contents", [])
            if obj["Key"].endswith(".csv")
        ]

        if not csv_keys:
            logger.warning("MinIO 中未找到 metadata_*.csv 分片")
            return 0

        logger.info("MinIO 中发现 %d 个 CSV 分片", len(csv_keys))
        work_dir = os.path.join(output_dir, ".merge_tmp")
        os.makedirs(work_dir, exist_ok=True)

        all_rows = []
        for key in csv_keys:
            local_path = os.path.join(work_dir, os.path.basename(key))
            s3.download_file(MINIO_BUCKET, key, local_path)
            rows = parse_csv(local_path)
            logger.info("  下载 %s: %d 行", key, len(rows))
            all_rows.extend(rows)

        return _write_merged(all_rows, output_dir)

    except ImportError:
        logger.warning("boto3 未安装，MinIO 模式跳过")
        return -1
    except Exception as e:
        logger.error("MinIO 合并失败: %s", e)
        return -1


def merge_from_local(local_dir: str, output_dir: str = "") -> int:
    """从本地目录读取所有 metadata_*.csv 合并。"""
    if not os.path.isdir(local_dir):
        logger.error("本地目录不存在: %s", local_dir)
        return -1

    csv_files = sorted([
        f for f in os.listdir(local_dir)
        if f.startswith("metadata_") and f.endswith(".csv")
    ])

    if not csv_files:
        logger.warning("目录 %s 中未找到 metadata_*.csv 分片", local_dir)
        return 0

    logger.info("本地发现 %d 个 CSV 分片", len(csv_files))
    all_rows = []
    for fname in csv_files:
        path = os.path.join(local_dir, fname)
        rows = parse_csv(path)
        logger.info("  %s: %d 行", fname, len(rows))
        all_rows.extend(rows)

    dst_dir = output_dir or local_dir
    return _write_merged(all_rows, dst_dir)


def _write_merged(all_rows: list[dict], output_dir: str) -> int:
    """去重并写入合并后的 CSV。"""
    if not all_rows:
        logger.warning("无数据行，跳过合并")
        return 0

    merged = dedup_rows(all_rows)

    # 按安装量降序排序
    def sort_key(row):
        try:
            return -int(row.get("All Time Installs", 0) or 0)
        except (ValueError, TypeError):
            return 0

    merged.sort(key=sort_key)

    os.makedirs(output_dir, exist_ok=True)
    output_path = os.path.join(output_dir, "metadata.csv")

    with open(output_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=FIELD_NAMES, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(merged)

    logger.info("合并完成: %d 个分片 → %d 个唯一技能 → %s",
                len(all_rows), len(merged), output_path)
    return len(merged)


# ── CLI ────────────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(description="dataGet 数据归并")
    parser.add_argument(
        "--local-dir", type=str, default="",
        help="从本地目录读取分片 CSV 合并（不走 MinIO）",
    )
    parser.add_argument(
        "--output-dir", type=str, default=LOCAL_OUTPUT_DIR,
        help="合并输出目录 (默认: %s)" % LOCAL_OUTPUT_DIR,
    )
    args = parser.parse_args()

    output_dir = args.output_dir or LOCAL_OUTPUT_DIR

    if args.local_dir:
        count = merge_from_local(args.local_dir, output_dir)
    else:
        count = merge_from_minio(output_dir)

    if count > 0:
        print(f"\n✓ 合并完成: {count} 个唯一技能")
        print(f"  输出: {os.path.join(LOCAL_OUTPUT_DIR, 'metadata.csv')}")
    elif count == 0:
        print("\n⚠ 无数据可合并")
    else:
        print("\n✗ 合并失败")


if __name__ == "__main__":
    main()
