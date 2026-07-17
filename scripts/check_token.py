#!/usr/bin/env python3
"""
GitHub Token 速率限额查询工具。

从环境变量或 .env 文件读取 GITHUB_TOKEN，查询 GitHub API 剩余配额。
支持多 Token 对比（同时查询 .env 和 config.yaml 中的 token）。

使用方式:
    python scripts/check_token.py                  # 查询当前 GITHUB_TOKEN
    python scripts/check_token.py --all            # 查询所有配置位置的 token
    python scripts/check_token.py --token xxx      # 查询指定 token
"""
import json
import os
import sys
import urllib.request

# Windows GBK 终端 UTF-8 输出支持
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
import urllib.error
from datetime import datetime, timezone, timedelta

# 北京时区偏移
CST = timezone(timedelta(hours=8))

# 项目根目录
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_env_file(path: str) -> dict:
    """简易 .env 文件解析，返回 {key: value}。"""
    env = {}
    if not os.path.exists(path):
        return env
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            env[key.strip()] = val.strip().strip("\"'")
    return env


def check_rate_limit(token: str, label: str = "GITHUB_TOKEN"):
    """查询单个 token 的速率限额，返回状态 dict。"""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "dataGet-check-token",
    }
    req = urllib.request.Request("https://api.github.com/rate_limit", headers=headers)

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())

        resources = data.get("resources", {})
        core = resources.get("core", {})
        search = resources.get("search", {})

        now_utc = datetime.now(timezone.utc)
        reset_ts = core.get("reset", 0)
        reset_dt = datetime.fromtimestamp(reset_ts, tz=timezone.utc)
        reset_cst = reset_dt.astimezone(CST)
        remaining_secs = max(0, (reset_dt - now_utc).total_seconds())
        reset_str = reset_cst.strftime("%H:%M:%S")

        return {
            "ok": True,
            "label": label,
            "token_preview": token[:12] + "..." + token[-4:],
            "core_limit": core.get("limit", "?"),
            "core_remaining": core.get("remaining", "?"),
            "core_used": core.get("used", "?"),
            "search_limit": search.get("limit", "?"),
            "search_remaining": search.get("remaining", "?"),
            "search_used": search.get("used", "?"),
            "reset_cst": reset_str,
            "reset_in_secs": int(remaining_secs),
        }
    except urllib.error.HTTPError as e:
        body = e.read().decode() if e.fp else ""
        msg = f"HTTP {e.code}"
        if e.code == 401:
            msg = "401 Unauthorized — Token 无效或已过期"
        elif e.code == 403:
            try:
                err_data = json.loads(body)
                msg = err_data.get("message", "403 Forbidden")
            except json.JSONDecodeError:
                msg = "403 Forbidden"
        return {"ok": False, "label": label, "error": msg}
    except urllib.error.URLError as e:
        return {"ok": False, "label": label, "error": f"网络错误: {e.reason}"}
    except Exception as e:
        return {"ok": False, "label": label, "error": str(e)}


def print_result(r: dict):
    """格式化输出单个 token 的查询结果。"""
    label = r["label"]
    if not r["ok"]:
        print(f"  [{label}] ERROR: {r['error']}")
        return

    core_pct = ""
    if isinstance(r["core_limit"], int) and r["core_limit"] > 0:
        used = r["core_used"]
        pct = used / r["core_limit"] * 100
        bar = _progress_bar(pct, 20)
        core_pct = f" {bar} {pct:.0f}%"

    search_pct = ""
    if isinstance(r["search_limit"], int) and r["search_limit"] > 0:
        used = r["search_used"]
        pct = used / r["search_limit"] * 100
        bar = _progress_bar(pct, 20)
        search_pct = f" {bar} {pct:.0f}%"

    print(f"  [{label}]  {r['token_preview']}")
    print(f"    Core API:   {r['core_remaining']:>4} / {r['core_limit']:<4} remaining{core_pct}")
    print(f"    Search API: {r['search_remaining']:>4} / {r['search_limit']:<4} remaining{search_pct}")
    min_sec = r["reset_in_secs"]
    mins, secs = divmod(min_sec, 60)
    print(f"    Reset at:   {r['reset_cst']} (in ~{mins}m{secs}s)")


def _progress_bar(pct: float, width: int) -> str:
    filled = int(pct / 100 * width)
    filled = min(filled, width)
    return "#" * filled + "." * (width - filled)


def main():
    # 从参数读取 token
    tokens_to_check = []
    args = sys.argv[1:]

    if "--token" in args:
        idx = args.index("--token")
        if idx + 1 < len(args):
            tokens_to_check.append(("指定 Token", args[idx + 1]))

    # 从环境变量读取
    env_tokens_str = os.environ.get("GITHUB_TOKENS") or os.environ.get("GITHUB_TOKEN") or None

    # 从 .env 读取
    env_path = os.path.join(PROJECT_ROOT, ".env")
    env_vars = load_env_file(env_path)
    dotenv_tokens_str = env_vars.get("GITHUB_TOKENS") or env_vars.get("GITHUB_TOKEN")

    # 从 config.yaml 读取
    import yaml  # type: ignore
    config_path = os.path.join(PROJECT_ROOT, "config", "config.yaml")
    config_token = None
    try:
        with open(config_path, encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
        config_token = (cfg or {}).get("github", {}).get("token")
    except (FileNotFoundError, yaml.YAMLError, ImportError):
        pass

    show_all = "--all" in args
    active_tokens: list[tuple[str, str]] = []

    def _parse_tokens(s: str) -> list[str]:
        """解析逗号分隔的 token 列表，去空白。"""
        if not s:
            return []
        tokens = [t.strip() for t in s.split(",") if t.strip()]
        return tokens if tokens else []

    if not tokens_to_check:
        if show_all:
            seen: set[str] = set()
            # 环境变量中的多 Token
            if env_tokens_str:
                for t in _parse_tokens(env_tokens_str):
                    if t not in seen:
                        tokens_to_check.append(("环境变量", t))
                        seen.add(t)
            # .env 中的多 Token
            if dotenv_tokens_str:
                for t in _parse_tokens(dotenv_tokens_str):
                    if t not in seen:
                        tokens_to_check.append((".env 文件", t))
                        seen.add(t)
            # config.yaml 的单 Token
            if config_token and config_token not in seen:
                tokens_to_check.append(("config.yaml", config_token))
                seen.add(config_token)
            if not tokens_to_check:
                print("未找到任何 Token (环境变量、.env、config.yaml 中均无)")
                sys.exit(1)
        else:
            # 默认: 环境变量 → .env
            active_tokens_str = env_tokens_str or dotenv_tokens_str
            if not active_tokens_str:
                print("未找到 GITHUB_TOKEN / GITHUB_TOKENS (环境变量和 .env 中均无)")
                print("提示: 设置环境变量或写入 .env 文件")
                print("  echo 'GITHUB_TOKEN=ghp_你的token' > .env")
                print("  或")
                print("  echo 'GITHUB_TOKENS=token1,token2,token3' >> .env")
                sys.exit(1)
            all_parsed = _parse_tokens(active_tokens_str)
            if len(all_parsed) == 1:
                tokens_to_check = [("GITHUB_TOKEN", all_parsed[0])]
            else:
                for i, t in enumerate(all_parsed):
                    tokens_to_check.append((f"Token #{i + 1}", t))

    print("=" * 60)
    print("  GitHub Token Rate Limit Check")
    print("=" * 60)
    print()

    results: list[dict] = []
    for label, token in tokens_to_check:
        if not token or token == "None":
            print(f"  [{label}] 空值，跳过")
            print()
            continue
        result = check_rate_limit(token, label)
        results.append(result)
        print_result(result)
        print()

    # 多 Token 健康概览
    if len(results) > 1:
        ok = sum(1 for r in results if r["ok"])
        print("-" * 60)
        print(f"  Health: {ok}/{len(results)} tokens OK")
        for r in results:
            icon = "[OK]" if r["ok"] else "[ERR]"
            label = r["label"]
            if r["ok"]:
                remaining = r.get("core_remaining", "?")
                limit = r.get("core_limit", "?")
                print(f"    {icon} {label}  ({remaining}/{limit})")
            else:
                print(f"    {icon} {label}: {r.get('error', 'unknown error')}")


if __name__ == "__main__":
    main()
