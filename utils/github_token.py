"""
GitHub Token 多 Token 轮询工具。

支持:
  - GITHUB_TOKENS=token1,token2,token3  多 Token 逗号分隔
  - GITHUB_TOKEN=single_token           单 Token 向后兼容
  - round-robin 线程安全选取

用法:
    from utils.github_token import get_next_token, token_count

    token = get_next_token()       # 每次调用返回下一个 Token
    count = token_count()          # 可用 Token 数量
"""

import os
import itertools
import threading

_tokens: list[str] = []
_cycle: itertools.cycle | None = None
_lock = threading.Lock()
_loaded = False


def _load() -> list[str]:
    """从环境变量加载 Token 列表。"""
    tokens_str = os.environ.get("GITHUB_TOKENS") or os.environ.get("GITHUB_TOKEN") or ""
    if not tokens_str:
        return []
    if "," in tokens_str:
        tokens = [t.strip() for t in tokens_str.split(",") if t.strip()]
        if tokens:
            return tokens
    return [tokens_str]


def _ensure_loaded():
    global _tokens, _cycle, _loaded
    if not _loaded:
        _tokens = _load()
        _cycle = itertools.cycle(_tokens) if _tokens else None
        _loaded = True


def get_next_token() -> str | None:
    """Round-robin 返回下一个 Token，无 Token 时返回 None。线程安全。"""
    _ensure_loaded()
    if not _cycle:
        return None
    with _lock:
        return next(_cycle)


def get_all_tokens() -> list[str]:
    """返回所有可用 Token（用于日志显示）。"""
    _ensure_loaded()
    return _tokens.copy()


def token_count() -> int:
    """返回可用 Token 数量。"""
    _ensure_loaded()
    return len(_tokens)


def token_preview(full_token: str | None = None, index: int = 0) -> str:
    """生成 Token 的短标识（用于 Prometheus label / 日志显示）。

    用法:
      token_preview()          # 自动从 get_next_token 取一个
      token_preview(index=0)   # 第 1 个 Token 的预览
      token_preview(full_token="ghp_xxx...")  # 指定值
    """
    _ensure_loaded()
    if full_token:
        t = full_token
    elif _tokens and index < len(_tokens):
        t = _tokens[index]
    else:
        return "no-token"
    if len(t) > 16:
        return t[:12] + ".." + t[-4:]
    return t
