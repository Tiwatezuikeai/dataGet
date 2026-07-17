"""
skills.sh API 测试程序

调用 GET /api/v1/skills 接口获取技能数据并展示。

用法：
  # 从环境变量 SKILLS_API_KEY 读取 API Key
  python scripts/test_skills_api.py

  # 或直接传入 API Key
  python scripts/test_skills_api.py --api-key sk_live_xxx

  # 限制返回条数
  python scripts/test_skills_api.py --limit 5
"""

import argparse
import json
import os
import sys
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError


API_URL = "https://www.skills.sh/api/v1/skills"


def fetch_skills(api_key: str, limit: int = 10) -> list[dict]:
    """调用技能 API 并返回解析后的 JSON。"""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "User-Agent": "dataGet-test/1.0",
    }
    req = Request(API_URL, headers=headers)

    try:
        with urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        print(f"[错误] HTTP {e.code}: {body}", file=sys.stderr)
        sys.exit(1)
    except URLError as e:
        print(f"[错误] 网络请求失败: {e.reason}", file=sys.stderr)
        sys.exit(1)
    except json.JSONDecodeError as e:
        print(f"[错误] JSON 解析失败: {e}", file=sys.stderr)
        sys.exit(1)

    # 兼容数组格式和 { "skills": [...] } 分页格式
    if isinstance(data, list):
        skills = data
    elif isinstance(data, dict):
        skills = data.get("skills", data.get("data", []))
    else:
        print(f"[错误] 未知响应格式: {type(data)}", file=sys.stderr)
        sys.exit(1)

    return skills[:limit]


def display_skills(skills: list[dict]):
    """格式化展示技能列表。"""
    if not skills:
        print("(空)")
        return

    print(f"\n{'='*80}")
    print(f"  共获取 {len(skills)} 个技能")
    print(f"{'='*80}\n")

    for i, skill in enumerate(skills, 1):
        name = skill.get("name") or skill.get("skillId") or skill.get("id", "?")
        source = skill.get("source") or skill.get("repository", "?")
        skill_id = skill.get("skillId") or skill.get("id", "?")

        installs = skill.get("installs") or skill.get("allTimeInstalls", "?")
        weekly = skill.get("weeklyInstalls") or skill.get("weeklyInstalls", [])
        is_official = skill.get("isOfficial") or skill.get("official", False)

        print(f"  [{i:3d}] {name}")
        print(f"        ID:      {skill_id}")
        print(f"        来源:    {source}")
        print(f"        总安装量: {installs}")
        print(f"        周下载:  {sum(weekly) if isinstance(weekly, list) else weekly}")
        print(f"        官方:    {'✅' if is_official else '❌'}")
        print()


def main():
    parser = argparse.ArgumentParser(description="skills.sh API 测试工具")
    parser.add_argument(
        "--api-key",
        help="API Key，缺省时读取 SKILLS_API_KEY 环境变量",
    )
    parser.add_argument(
        "--limit", type=int, default=10,
        help="限制返回条数（默认 10）",
    )
    parser.add_argument(
        "--raw", action="store_true",
        help="输出原始 JSON",
    )
    args = parser.parse_args()

    api_key = args.api_key or os.environ.get("SKILLS_API_KEY")
    if not api_key:
        print(
            "请提供 API Key：\n"
            "  export SKILLS_API_KEY=sk_live_xxx\n"
            "  或: python scripts/test_skills_api.py --api-key sk_live_xxx",
            file=sys.stderr,
        )
        sys.exit(1)

    if not api_key.startswith("sk_"):
        print("[警告] API Key 格式似乎不正确（应以 sk_ 开头）", file=sys.stderr)

    print(f"正在请求 {API_URL} ...")
    skills = fetch_skills(api_key, limit=args.limit)

    if args.raw:
        print(json.dumps(skills, ensure_ascii=False, indent=2))
    else:
        display_skills(skills)

    print(f"完成。共获取 {len(skills)} 个技能。")


if __name__ == "__main__":
    main()
