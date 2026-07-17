"""
tree_matcher — 9 类仓库目录结构匹配引擎（TreeMatcher）

从 skills_discovery 爬虫中提取的 SKILL.md 发现与模糊匹配核心逻辑。
所有匹配方法均为纯函数/纯逻辑，不依赖 Scrapy 或 Redis。

导出:
  - sanitize_path, skill_dir_name, normalize_skill_name
  - calc_token_overlap_score, levenshtein
  - CONTAINER_DIRS
  - TreeMatcher 类
"""

import re
from typing import Optional


# =====================================================================
# 模块级工具函数
# =====================================================================

def sanitize_path(name: str) -> str:
    """替换文件名中的非法字符，包括空格 → 连字符以保持一致性。"""
    return re.sub(r'[\s:?<>|*"/\\]+', "-", name).strip("-")


def skill_dir_name(name: str, source: str = "") -> str:
    """计算技能输出目录名，含 source 前缀以避免跨仓库同名覆盖。"""
    skill = sanitize_path(name)
    if source:
        src_slug = sanitize_path(source.replace("/", "_"))
        return f"{src_slug}_{skill}"
    return skill


def normalize_skill_name(name: str) -> str:
    """规范化技能名用于路径匹配: 小写 + 空格/下划线→连字符。"""
    n = name.lower().strip()
    n = re.sub(r'[\s_:/-]+', '-', n)
    n = n.strip('-')
    return n


def calc_token_overlap_score(tokens_a: set[str], tokens_b: set[str]) -> float:
    """计算两组词元的重叠得分 (Jaccard + coverage 加权)。返回 0.0~1.0。"""
    if not tokens_a or not tokens_b:
        return 0.0
    overlap = tokens_a & tokens_b
    if not overlap:
        return 0.0
    union = tokens_a | tokens_b
    jaccard = len(overlap) / len(union)
    coverage = len(overlap) / min(len(tokens_a), len(tokens_b))
    return jaccard * 0.4 + coverage * 0.6


def levenshtein(s1: str, s2: str) -> int:
    """计算两个字符串的 Levenshtein 编辑距离。"""
    if len(s1) < len(s2):
        s1, s2 = s2, s1
    if not s2:
        return len(s1)
    prev = list(range(len(s2) + 1))
    for i, c1 in enumerate(s1):
        curr = [i + 1]
        for j, c2 in enumerate(s2):
            ins = curr[j] + 1
            dels = prev[j + 1] + 1
            subs = prev[j] + (0 if c1 == c2 else 1)
            curr.append(min(ins, dels, subs))
        prev = curr
    return prev[-1]


# 常见容器/配置目录 (匹配时跳过，避免误匹配到非技能目录名)
CONTAINER_DIRS: frozenset = frozenset({
    "skills", "Skills", "SKILLS", "skill", "templates", "Templates",
    "examples", "Examples", "src", "packages", "plugins", "Plugins",
    "docs", "assets", "scripts", "references", "data", "tests",
    ".claude-plugin", ".github", ".husky", "benchmarks", "docker", "bin",
    "claude-skills", "agent-skills", "gemini-skills", "openai-skills",
    "copilot-skills", "cursor-skills", "windsurf-skills",
    "superpowers", "superpowers-skills", "commands", "prompts",
    "shared", "common", "utils", "tools", "configs", "config",
    "notebooks", "workflows", "integrations", "mcp-servers",
})


# =====================================================================
# TreeMatcher 类
# =====================================================================

class TreeMatcher:
    """SKILL.md 发现与多策略模糊匹配引擎。

    支持 9 大类仓库目录结构 (A-K 类)，含精确匹配、规范化名匹配、
    子串匹配、前缀匹配、词元 Jaccard 匹配、Levenshtein 编辑距离兜底。

    用法:
        matcher = TreeMatcher(github_token="ghp_xxx")
        skill_name = matcher.infer_skill_name(
            "skills/my-skill/SKILL.md",
            ["my-skill", "other-skill"],
            owner="octocat", repo_name="hello-world",
        )
    """

    # 快速路径模板 (Pass 1)
    _PASS1_PATTERNS = [
        "skills/{}/SKILL.md", "skills/.curated/{}/SKILL.md",
        "skills/.system/{}/SKILL.md", "skill/{}/SKILL.md", "{}/SKILL.md",
        ".gemini/skills/{}/SKILL.md", ".claude/skills/{}/SKILL.md",
        "claude-skills/{}/SKILL.md", "agent-skills/{}/SKILL.md",
        "plugins/{}/SKILL.md", ".github/skills/{}/SKILL.md",
    ]

    # 嵌套 skills 目录中应跳过的前缀层
    _NESTED_SKIP = {"skills", "skill", "src", "docs", "tests", "examples"}

    # 隐藏配置目录 (纯配置类，跳过)
    _SKIP_DOT_DIRS = {
        ".git", ".github", ".vscode", ".idea", ".husky",
        ".claude-plugin", ".devcontainer", ".cursor",
    }

    def __init__(self, github_token: Optional[str] = None, logger=None):
        self._github_token = github_token
        self.logger = logger

    # ==================================================================
    # 核心入口
    # ==================================================================

    def infer_skill_name(self, path: str, skill_names: list[str],
                         owner: str = "", repo_name: str = "") -> Optional[str]:
        """从文件路径推断技能名称，支持 9 大类仓库结构。

        类别覆盖:
          A. skills/{name}/SKILL.md                     (标准 — 最常见)
          B. skills/.curated/{name}/SKILL.md            (OpenAI curated)
          C. skills/category/.../ {name}/SKILL.md       (google, bytedance, binance)
          D. SKILL.md (root level)                      (单技能仓库 ~40% 兜底)
          E. skill/{name}/SKILL.md / skill/SKILL.md     (非标准容器 ~10%)
          F. templates/skills/.../ {name}/SKILL.md      (嵌套模板 ~5%)
          G. .gemini/skills/{name}/SKILL.md             (Gemini 技能仓库)
          H. .claude/skills/{name}/SKILL.md             (Claude 配置仓库)
          I. claude-skills/{name}/SKILL.md              (非标 Claude 技能)
          J. agent-skills/{name}/SKILL.md               (非标 agent 技能)
          K. plugins/{name}/SKILL.md                    (插件式技能)
        """
        parts = path.split("/")
        filename = parts[-1]

        if filename != "SKILL.md":
            return None

        # ---- Pass 1: 精确路径匹配 (快速路径) ----
        matched = self._pass1_exact_match(path, skill_names)
        if matched:
            return matched

        # ---- Pass 2: ROOT-LEVEL SKILL.md (类别 D) ----
        if path == "SKILL.md":
            return self._match_root_skill(skill_names, owner, repo_name)

        # ---- Pass 3: 深度优先目录名匹配 ----
        dir_names = parts[:-1]
        for dir_name in reversed(dir_names):
            if dir_name in CONTAINER_DIRS:
                continue
            if dir_name.startswith("."):
                if dir_name in self._SKIP_DOT_DIRS:
                    continue
            matched = self.fuzzy_match(dir_name, skill_names, owner, repo_name)
            if matched:
                return matched

        # ---- Pass 4: 容器内直接搜索 ----
        if len(dir_names) >= 1:
            for dir_name in reversed(dir_names):
                matched = self.fuzzy_match(dir_name, skill_names, owner, repo_name)
                if matched:
                    return matched

        # ---- Pass 5: 词元级匹配 ----
        return self._token_match(dir_names, skill_names, owner, repo_name)

    # ==================================================================
    # 内部匹配策略
    # ==================================================================

    def _pass1_exact_match(self, path: str, skill_names: list[str]) -> Optional[str]:
        """Pass 1: 精确路径匹配 (快速路径)。"""
        for skill_name in skill_names:
            name_norm = normalize_skill_name(skill_name)
            for tmpl in self._PASS1_PATTERNS:
                if path == tmpl.format(skill_name) or path == tmpl.format(name_norm):
                    return skill_name

            # 嵌套 skills 目录: {1-2 层前缀}/skills/{name}/SKILL.md
            suffix = f"/skills/{skill_name}/SKILL.md"
            suffix_norm = f"/skills/{name_norm}/SKILL.md"
            if path.endswith(suffix) or path.endswith(suffix_norm):
                prefix_parts = (path[:-len(suffix)].split("/")
                                if path.endswith(suffix)
                                else path[:-len(suffix_norm)].split("/"))
                if 1 <= len(prefix_parts) <= 2:
                    if not any(p.lower() in self._NESTED_SKIP for p in prefix_parts):
                        return skill_name
        return None

    def _match_root_skill(self, skill_names: list[str],
                          owner: str, repo_name: str) -> Optional[str]:
        """处理根目录 SKILL.md — 仓库即技能的情况 (类别 D)。"""
        if len(skill_names) == 1:
            return skill_names[0]

        repo_lower = repo_name.lower().replace("-", "").replace("_", "")
        best = None
        best_score = 0
        for sn in skill_names:
            sn_lower = sn.lower().replace("-", "").replace("_", "")
            if sn_lower == repo_lower:
                return sn
            if sn_lower in repo_lower or repo_lower in sn_lower:
                score = len(sn_lower) / max(len(repo_lower), 1)
                if score > best_score:
                    best_score = score
                    best = sn
        return best or skill_names[0]

    def _token_match(self, dir_names: list[str], skill_names: list[str],
                     owner: str = "", repo_name: str = "") -> Optional[str]:
        """词元级匹配: 通过词元重叠度匹配目录名与技能名。"""
        candidate_tokens = []
        for d in reversed(dir_names):
            if d not in CONTAINER_DIRS and not d.startswith("."):
                candidate_tokens.append(d)
            if len(candidate_tokens) >= 2:
                break

        if not candidate_tokens:
            return None

        best_match = None
        best_score = 0.0

        for skill_name in skill_names:
            skill_tokens = set(re.split(r'[-_\s]+', normalize_skill_name(skill_name)))
            if not skill_tokens:
                continue
            for cand in candidate_tokens:
                cand_tokens = set(re.split(r'[-_\s]+', cand.lower()))
                if not cand_tokens:
                    continue
                score = calc_token_overlap_score(skill_tokens, cand_tokens)
                if score > best_score:
                    best_score = score
                    best_match = skill_name

        return best_match if best_match and best_score >= 0.45 else None

    # ==================================================================
    # 模糊匹配 (多策略)
    # ==================================================================

    def fuzzy_match(self, name: str, candidates: list[str],
                    owner: str = "", repo_name: str = "") -> Optional[str]:
        """多策略模糊匹配，处理 skills.sh 与实际目录名不一致。

        策略层级 (按置信度递减):
          1. 精确匹配 + 下划线/连字符归一化
          2. Owner/Repo 前缀剥离（多级）
          3. 双向子串匹配
          4. 前缀匹配
          5. 词元级 Jaccard 匹配
          6. Levenshtein 编辑距离兜底
        """
        # 1. 精确匹配
        if name in candidates:
            return name
        # 1b. -/_ 归一化
        name_normalized = name.replace("_", "-")
        candidates_normalized = {c: c.replace("_", "-") for c in candidates}
        for c, c_norm in candidates_normalized.items():
            if c_norm == name_normalized:
                return c

        # 2. Owner/Repo 前缀剥离
        _prefix_sources = {f"{owner}-", f"{repo_name}-", f"{owner}_", f"{repo_name}_"}
        owner_first = owner.split("-")[0] if "-" in owner else ""
        repo_first = repo_name.split("-")[0] if "-" in repo_name else ""
        if owner_first and len(owner_first) >= 3:
            _prefix_sources.add(f"{owner_first}-")
            _prefix_sources.add(f"{owner_first}_")
        if repo_first and len(repo_first) >= 3:
            _prefix_sources.add(f"{repo_first}-")
            _prefix_sources.add(f"{repo_first}_")
        if owner and len(owner) >= 3:
            _prefix_sources.add(f"{owner}-")
            _prefix_sources.add(f"{owner}_")

        for prefix in sorted(_prefix_sources, key=len, reverse=True):
            if name.startswith(prefix):
                stripped = name[len(prefix):]
                if stripped in candidates:
                    return stripped
                stripped_norm = stripped.replace("_", "-")
                for c, c_norm in candidates_normalized.items():
                    if c_norm == stripped_norm:
                        return c

        # 2b. 反向前缀剥离: 从 candidates 中剥离 owner/repo 前缀
        for prefix in sorted(_prefix_sources, key=len, reverse=True):
            for c in candidates:
                if c.startswith(prefix):
                    stripped_c = c[len(prefix):]
                    if stripped_c == name:
                        return c
                    stripped_c_norm = stripped_c.replace("_", "-")
                    if stripped_c_norm == name_normalized:
                        return c
                    if stripped_c and len(stripped_c) >= 3 and stripped_c in name:
                        return c
                    if name and len(name) >= 3 and name in stripped_c:
                        ratio = len(name) / len(stripped_c)
                        if ratio >= 0.4:
                            return c

        # 3. 双向子串匹配
        for c in sorted(candidates, key=len, reverse=True):
            if c and len(c) >= 3 and c in name:
                return c
        for c in sorted(candidates, key=len, reverse=True):
            if c and name and len(name) >= 3 and name in c:
                ratio = len(name) / len(c)
                if ratio >= 0.4:
                    return c

        # 4. 前缀匹配
        for c in sorted(candidates, key=len, reverse=True):
            if c and name and len(name) >= 3 and (c.startswith(f"{name}-") or c.startswith(f"{name}_")):
                ratio = len(name) / len(c)
                if ratio >= 0.3:
                    return c

        # 5. 词元级 Jaccard 匹配
        name_tokens = set(re.split(r'[-_\s]+', name_normalized))
        if name_tokens:
            best_token_match = None
            best_token_score = 0.0
            for c in candidates:
                c_tokens = set(re.split(r'[-_\s]+', c.lower()))
                if not c_tokens:
                    continue
                score = calc_token_overlap_score(name_tokens, c_tokens)
                if score > best_token_score:
                    best_token_score = score
                    best_token_match = c
            if best_token_match and best_token_score >= 0.45:
                return best_token_match

        # 6. Levenshtein 编辑距离兜底
        best_edit_match = None
        best_edit_ratio = 0.0
        for c in candidates:
            dist = levenshtein(name_normalized, c.lower())
            max_len = max(len(name_normalized), len(c))
            if max_len == 0:
                continue
            ratio = 1.0 - dist / max_len
            if ratio > best_edit_ratio:
                best_edit_ratio = ratio
                best_edit_match = c
        if best_edit_match and best_edit_ratio >= 0.65:
            return best_edit_match

        return None

    # ==================================================================
    # 孤儿 SKILL.md 反向匹配
    # ==================================================================

    def find_orphan_matches(
        self,
        orphan_skillmd: list[tuple[str, str]],
        pending_names: list[str],
        owner: str = "",
        repo_name: str = "",
    ) -> list[tuple[str, str]]:
        """反向匹配: 将孤儿 SKILL.md 分配给未匹配的技能名。

        Args:
            orphan_skillmd: [(path, raw_base), ...] — 未匹配的 SKILL.md 路径
            pending_names: [skill_name, ...] — 等待匹配的技能名

        Returns:
            [(skill_name, raw_base), ...] — 成功匹配的对
        """
        if not orphan_skillmd or not pending_names:
            return []

        remaining = pending_names[:]
        result: list[tuple[str, str]] = []

        # Build orphan features
        orphan_features = []
        for o_path, o_base in orphan_skillmd:
            parts = o_path.split("/")
            dir_names = [d for d in parts[:-1] if d
                         and not d.startswith(".")
                         and d.lower() not in CONTAINER_DIRS]
            all_tokens = set()
            for d in dir_names:
                all_tokens.update(re.split(r'[-_\s]+', d.lower()))
            orphan_features.append((o_path, o_base, dir_names, all_tokens))

        for skill_name in remaining[:]:
            best_base = None
            best_score = 0
            skill_norm = normalize_skill_name(skill_name)
            skill_tokens = set(re.split(r'[-_\s]+', skill_norm))

            for o_path, o_base, dir_names, all_tokens in orphan_features:
                for dir_name in reversed(dir_names):
                    score = 0

                    # Strategy 1: Exact match (case-insensitive)
                    if dir_name.lower() == skill_name.lower():
                        score = 100
                    # Strategy 2: Normalized exact match
                    elif normalize_skill_name(dir_name) == skill_norm:
                        score = 95
                    # Strategy 3: Substring
                    elif dir_name.lower() in skill_name.lower():
                        ratio = len(dir_name) / len(skill_name)
                        score = 75 + ratio * 10 if ratio >= 0.4 else 0
                    elif skill_name.lower() in dir_name.lower():
                        ratio = len(skill_name) / len(dir_name)
                        score = 70 + ratio * 10 if ratio >= 0.4 else 0
                    # Strategy 4: Token-level Jaccard
                    elif skill_tokens and all_tokens:
                        score = calc_token_overlap_score(skill_tokens, all_tokens) * 60
                    # Strategy 5: Common prefix
                    else:
                        common = 0
                        for a, b in zip(dir_name.lower(), skill_name.lower()):
                            if a == b:
                                common += 1
                            else:
                                break
                        score = common / max(len(dir_name), len(skill_name), 1) * 60

                    if score > best_score:
                        best_score = score
                        best_base = o_base

                # Strategy 6: Levenshtein against ALL dir names in path
                if best_score < 40:
                    for dir_name in reversed(dir_names):
                        dist = levenshtein(skill_norm, normalize_skill_name(dir_name))
                        max_len = max(len(skill_norm), len(normalize_skill_name(dir_name)))
                        if max_len > 0:
                            ratio = 1.0 - dist / max_len
                            score = ratio * 70
                            if score > best_score:
                                best_score = score
                                best_base = o_base

            if best_base and best_score >= 30:
                result.append((skill_name, best_base))
                remaining.remove(skill_name)
                orphan_features = [f for f in orphan_features if f[1] != best_base]

        # 单技能 repo 兜底: 剩余 1 个技能 + 有孤儿 → 用第一个孤儿
        if len(remaining) == 1 and orphan_features:
            skill_name = remaining[0]
            _, best_base, _, _ = orphan_features[0]
            result.append((skill_name, best_base))

        return result

    # ==================================================================
    # 嵌套 skills 目录探索
    # ==================================================================

    def find_nested_matches(
        self,
        tree_entries: list[dict],
        pending_names: set[str],
        owner: str = "",
        repo_name: str = "",
    ) -> list[tuple[str, str]]:
        """探索嵌套 skills 目录: {top-dir}/skills/{name}/SKILL.md。

        Args:
            tree_entries: Tree API 的 tree 数组
            pending_names: 待匹配的技能名集合

        Returns:
            [(skill_name, raw_base), ...]
        """
        if not pending_names:
            return []

        # 从 tree 中提取所有 SKILL.md, 关注 {prefix}/skills/{name}/SKILL.md
        nested_map: dict[str, list[str]] = {}

        for entry in tree_entries:
            if entry.get("type") != "blob":
                continue
            path: str = entry["path"]
            if not path.endswith("/SKILL.md") or path == "SKILL.md":
                continue

            parts = path.split("/")
            if len(parts) < 3:
                continue

            # 倒序查找 skills/skill 容器
            skill_container_idx = -1
            for i in range(len(parts) - 2, -1, -1):
                if parts[i].lower() in {"skills", "skill"}:
                    skill_container_idx = i
                    break

            if skill_container_idx < 0:
                continue

            prefix_depth = skill_container_idx
            if prefix_depth < 1 or prefix_depth > 2:
                continue

            name_idx = skill_container_idx + 1
            if name_idx >= len(parts) - 1:
                continue
            dir_name = parts[name_idx]

            raw_base = "/".join(parts[:-1])
            if dir_name not in nested_map:
                nested_map[dir_name] = []
            nested_map[dir_name].append(raw_base)

        if not nested_map:
            return []

        result: list[tuple[str, str]] = []

        for skill_name in list(pending_names):
            best_raw_base = None
            best_score = 0
            skill_norm = normalize_skill_name(skill_name)

            for dir_name, bases in nested_map.items():
                dir_norm = normalize_skill_name(dir_name)
                score = 0

                if skill_name.lower() == dir_name.lower():
                    score = 100
                elif skill_norm == dir_norm:
                    score = 95
                elif skill_name.lower() in dir_name.lower():
                    ratio = len(skill_name) / len(dir_name)
                    score = 70 + ratio * 15 if ratio >= 0.4 else 0
                elif dir_name.lower() in skill_name.lower():
                    ratio = len(dir_name) / len(skill_name)
                    score = 65 + ratio * 15 if ratio >= 0.4 else 0
                else:
                    st = set(re.split(r'[-_\s]+', skill_norm))
                    dt = set(re.split(r'[-_\s]+', dir_norm))
                    score = calc_token_overlap_score(st, dt) * 60

                if score > best_score:
                    best_score = score
                    best_raw_base = bases[0]

            if best_raw_base and best_score >= 60:
                result.append((skill_name, best_raw_base))
                pending_names.discard(skill_name)

        return result

    # ==================================================================
    # 截断 Tree 恢复辅助
    # ==================================================================

    def find_matches_in_truncated_tree(
        self,
        tree: list[dict],
        pending_skills: list[dict],
        owner: str = "",
        repo_name: str = "",
    ) -> list[tuple[str, str]]:
        """在截断的 tree 数据中尝试通过目录名匹配恢复未匹配的技能。

        Returns:
            [(skill_name, raw_base), ...]
        """
        # 收集 tree 中所有目录路径
        dirs_found: set[str] = set()
        for entry in tree:
            if entry.get("type") == "tree":
                dirs_found.add(entry["path"])

        result: list[tuple[str, str]] = []
        for s in pending_skills[:]:
            skill_name = s["skill_name"]
            for d in sorted(dirs_found, key=len, reverse=True):
                d_name = d.rstrip("/").rsplit("/", 1)[-1] if "/" in d else d
                if d_name == skill_name:
                    result.append((skill_name, f"skills/{skill_name}"))
                    break
                matched = self.fuzzy_match(d_name, [skill_name], owner, repo_name)
                if matched:
                    result.append((skill_name, f"skills/{skill_name}"))
                    break

        return result
