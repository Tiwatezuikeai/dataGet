"""
Top 20 技能 GitHub 文件下载测试

流程:
  1. 从 metadata.csv 读取前 20 个技能（按下载量降序）
  2. 对每个技能，尝试 GitHub Contents API 发现文件（1 次/技能）
  3. 通过 raw.githubusercontent.com 下载文件（无速率限制）
  4. 记录耗时、成功率、数据量
  5. 输出性能报告

用法:
  python scripts/test_download_top20.py
  python scripts/test_download_top20.py --no-api  # 跳过 Contents API，直接试探常见文件
"""

import csv
import json
import os
import sys
import time
import urllib.request
import urllib.error

# ---------- 路径 ----------
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSV_PATH = os.path.join(BASE_DIR, "Local_Agent_Skills_Dataset", "metadata.csv")
OUTPUT_DIR = os.path.join(BASE_DIR, "Local_Agent_Skills_Dataset", "Skills")
TOP_N = 20

# 常见文件名（按重要性排列）
COMMON_FILES = [
    "SKILL.md", "README.md", "AGENTS.md", "metadata.json",
    "manifest.json", "config.json", "INSTALL.md", "CHANGELOG.md",
    "icon.png", "icon.svg", "preview.png",
]

# 常见子目录
COMMON_SUBDIRS = {
    "rules": ["README.md"],
    "references": ["README.md"],
    "scripts": ["README.md", "setup.sh"],
    "examples": ["README.md"],
    "assets": ["README.md"],
}


def read_top_n(n: int = TOP_N) -> list[dict]:
    """读取 CSV，返回前 N 个技能（按 All Time Installs 降序）。"""
    rows = []
    with open(CSV_PATH, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            row["installs"] = int(row["All Time Installs"] or 0)
            rows.append(row)
    rows.sort(key=lambda r: -r["installs"])
    return rows[:n]


def parse_source(source: str) -> tuple[str, str]:
    """解析 Source Repository → (owner, repo)。"""
    parts = source.split("/")
    if len(parts) >= 2:
        return parts[0], parts[1]
    return parts[0], ""


def discover_via_api(owner: str, repo: str, skill: str,
                     branch: str = "main") -> list[dict]:
    """GitHub Contents API 发现技能目录下的所有文件（递归）。"""
    url = (f"https://api.github.com/repos/{owner}/{repo}"
           f"/contents/skills/{skill}?ref={branch}")
    req = urllib.request.Request(url, headers={
        "User-Agent": "dataGet-test/1.0",
        "Accept": "application/vnd.github+json",
    })
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404 and branch == "main":
            return discover_via_api(owner, repo, skill, "master")
        return []  # 404 或 403 都视为无法发现
    except Exception:
        return []

    files: list[dict] = []
    if isinstance(data, list):
        for entry in data:
            if entry["type"] == "file":
                files.append({
                    "path": entry["path"],
                    "name": entry["name"],
                    "download_url": entry.get("download_url", ""),
                    "size": entry.get("size", 0),
                })
            elif entry["type"] == "dir":
                sub_files = discover_via_api(
                    owner, repo,
                    entry["path"].replace("skills/", "", 1),
                    branch,
                )
                files.extend(sub_files)
    elif isinstance(data, dict) and data.get("type") == "file":
        files.append({
            "path": data["path"],
            "name": data["name"],
            "download_url": data.get("download_url", ""),
            "size": data.get("size", 0),
        })
    return files


def probe_common_files(owner: str, repo: str, skill: str) -> list[dict]:
    """试探常见文件 + 子目录（raw.githubusercontent.com，无速率限制）。"""
    files: list[dict] = []
    branches = ["main", "master"]

    for branch in branches:
        # 根目录文件
        for fn in COMMON_FILES:
            url = (f"https://raw.githubusercontent.com/{owner}/{repo}"
                   f"/{branch}/skills/{skill}/{fn}")
            try:
                req = urllib.request.Request(url, headers={
                    "User-Agent": "dataGet-test/1.0",
                })
                with urllib.request.urlopen(req, timeout=10) as resp:
                    content = resp.read()
                    files.append({
                        "path": f"skills/{skill}/{fn}",
                        "name": fn,
                        "download_url": url,
                        "size": len(content),
                        "content": content,
                    })
            except Exception:
                pass

        # 子目录文件
        for subdir, filenames in COMMON_SUBDIRS.items():
            for fn in filenames:
                url = (f"https://raw.githubusercontent.com/{owner}/{repo}"
                       f"/{branch}/skills/{skill}/{subdir}/{fn}")
                try:
                    req = urllib.request.Request(url, headers={
                        "User-Agent": "dataGet-test/1.0",
                    })
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        content = resp.read()
                        files.append({
                            "path": f"skills/{skill}/{subdir}/{fn}",
                            "name": fn,
                            "download_url": url,
                            "size": len(content),
                            "content": content,
                            "subpath": f"{subdir}/{fn}",
                        })
                except Exception:
                    pass

        # 如果当前分支发现了文件，不再试另一个分支
        if files:
            break

    return files


def download_file(url: str, timeout: int = 15) -> bytes | None:
    """下载单个文件。"""
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "dataGet-test/1.0",
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except Exception:
        return None


def save_file(file_data: dict, skill_name: str):
    """将文件保存到磁盘。"""
    skill_dir = os.path.join(OUTPUT_DIR, skill_name)
    subpath = file_data.get("subpath", "")
    if subpath:
        save_path = os.path.join(skill_dir, subpath)
    else:
        save_path = os.path.join(skill_dir, file_data["name"])

    content = file_data.get("content")
    if content is None:
        content = download_file(file_data["download_url"])
        if content is None:
            return False

    os.makedirs(os.path.dirname(save_path), exist_ok=True)
    mode = "wb" if isinstance(content, bytes) else "w"
    with open(save_path, mode, encoding=None if mode == "wb" else "utf-8") as f:
        f.write(content)
    return True


def main():
    use_api = "--no-api" not in sys.argv

    # Step 1: 读取 CSV
    print("=" * 60)
    print("【Step 1】读取 metadata.csv，提取 Top 20 技能")
    print("=" * 60)
    skills = read_top_n(TOP_N)
    print(f"  读取 {len(skills)} 个技能")
    for i, s in enumerate(skills, 1):
        print(f"  {i:2d}. {s['Skill Name']:<30s} {s['installs']:>8,}  "
              f"[{s['Source Repository']}]")

    # Step 2: 文件发现 & 下载
    print("\n" + "=" * 60)
    print("【Step 2】文件发现 & 下载")
    print("=" * 60)

    total_files_discovered = 0
    total_files_downloaded = 0
    total_bytes = 0
    skills_with_files = 0
    skills_without_files = 0
    api_calls = 0

    t_start = time.time()
    per_skill_times: list[float] = []

    for idx, skill in enumerate(skills, 1):
        name = skill["Skill Name"]
        source = skill["Source Repository"]
        owner, repo = parse_source(source)
        if not repo:
            print(f"  [{idx:2d}/{TOP_N}] {name}: 无效仓库 '{source}' → 跳过")
            skills_without_files += 1
            continue

        t0 = time.time()
        files: list[dict] = []

        # 策略 1: Contents API
        if use_api:
            files = discover_via_api(owner, repo, name)
            api_calls += 1

        # 策略 2: API 失败时降级为 raw 试探
        if not files:
            files = probe_common_files(owner, repo, name)

        elapsed = time.time() - t0
        per_skill_times.append(elapsed)

        if not files:
            print(f"  [{idx:2d}/{TOP_N}] {name:<30s} 无文件发现 ({elapsed*1000:.0f}ms)")
            skills_without_files += 1
            continue

        skills_with_files += 1
        total_files_discovered += len(files)

        # 下载文件
        local_count = 0
        local_bytes = 0
        download_errors = 0
        for f in files:
            if "content" not in f or f["content"] is None:
                content = download_file(f["download_url"])
                if content is None:
                    download_errors += 1
                    continue
                f["content"] = content

            saved = save_file(f, name)
            if saved:
                local_count += 1
                local_bytes += len(f["content"])

        total_files_downloaded += local_count
        total_bytes += local_bytes

        api_label = "api" if use_api else "probe"
        status = (f"  [{idx:2d}/{TOP_N}] {name:<30s} "
                  f"{len(files):2d} files → {local_count:2d} OK"
                  f" ({local_bytes/1024:.0f}KB, {elapsed*1000:.0f}ms, {api_label})")
        if download_errors:
            status += f" [{download_errors} fail]"
        print(status)

    t_total = time.time() - t_start

    # Step 3: 性能报告
    print("\n" + "=" * 60)
    print("【性能报告】")
    print("=" * 60)

    print(f"\n  [总览]")
    print(f"    总耗时:            {t_total:.1f}s")
    print(f"    目标技能:          {TOP_N}")
    print(f"    有文件技能:        {skills_with_files}")
    print(f"    无文件技能:        {skills_without_files}")
    print(f"    发现文件总数:      {total_files_discovered}")
    print(f"    成功下载总数:      {total_files_downloaded}")
    print(f"    下载数据量:        {total_bytes/1024:.0f} KB ({total_bytes:,} bytes)")
    if use_api:
        print(f"    Contents API 调用: {api_calls} 次（未认证限额 60 req/h）")
    print(f"    下载成功率:        {total_files_downloaded/max(total_files_discovered,1)*100:.0f}%")

    print(f"\n  [速度]")
    print(f"    总速度:           {total_bytes/t_total/1024:.1f} KB/s")
    print(f"    平均每技能:       {t_total/TOP_N*1000:.0f}ms")
    print(f"    最快:             {min(per_skill_times)*1000:.0f}ms")
    print(f"    最慢:             {max(per_skill_times)*1000:.0f}ms")
    print(f"    中位数:           {sorted(per_skill_times)[len(per_skill_times)//2]*1000:.0f}ms")

    print(f"\n  [输出]")
    print(f"    目录:             {os.path.abspath(OUTPUT_DIR)}")

    # 列出各技能下载的文件数
    print(f"\n  [各技能文件数]")
    for skill in skills:
        name = skill["Skill Name"]
        skill_path = os.path.join(OUTPUT_DIR, name)
        if os.path.isdir(skill_path):
            file_count = sum(1 for _, _, files in os.walk(skill_path) for f in files)
            total_size = sum(
                os.path.getsize(os.path.join(dp, f))
                for dp, _, filenames in os.walk(skill_path)
                for f in filenames
            )
            print(f"    {name:<30s} {file_count:2d} 个文件 ({total_size/1024:.0f} KB)")
        else:
            print(f"    {name:<30s} 无下载文件")


if __name__ == "__main__":
    main()
