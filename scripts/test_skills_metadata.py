"""
skills.sh API 元数据分步测试脚本（含详细耗时统计）

分步流程：
  Step 1 - 获取 API page 0，查看数据结构
  Step 2 - 获取全部 49 页数据，去重合并
  Step 3 - 保存为 metadata.csv

用法：
  python scripts/test_skills_metadata.py                    # 完整运行（串行）
  python scripts/test_skills_metadata.py --concurrent        # 并发模式（ThreadPoolExecutor）
  python scripts/test_skills_metadata.py --pages 3          # 仅测试前 N 页
  python scripts/test_skills_metadata.py --csv-only         # 仅重新生成 CSV（使用已有缓存）
  python scripts/test_skills_metadata.py --proxy            # 启用 IP 代理池绕过限流
  python scripts/test_skills_metadata.py --concurrent --proxy # 并发 + 代理池

性能分析：
  --perf  模式下输出：每页耗时、min/max/avg、吞吐量、数据量统计
  --concurrent  启用并发请求（与 --perf 可同时使用）
  --proxy       IP 代理轮换（环境变量 PROXY_LIST 或 proxies.txt，自动回退免费代理）
"""

import csv
import json
import os
import random
import sys
import threading
import time
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed


# ======================================================================
# IP 代理池（用于绕过 API 限流）
# ======================================================================

class ProxyPool:
    """轻量代理池：管理一组 HTTP/Socks 代理，轮换使用。

    代理来源（优先级）：
      1. 环境变量 PROXY_LIST — 逗号分隔，如 http://user:pass@ip:port
      2. 文件 proxies.txt — 每行一个代理
      3. 免费代理 API — 自动抓取（proxyscrape.com）
    """

    def __init__(self, proxy_file: str = "proxies.txt"):
        self._proxies: list[dict] = []
        self._idx = 0
        self._load_from_env()
        if not self._proxies:
            self._load_from_file(proxy_file)
        if self._proxies:
            print(f"  [代理池] 已加载 {len(self._proxies)} 个代理")

    def _load_from_env(self):
        env_list = os.environ.get("PROXY_LIST", "")
        if env_list:
            for p in env_list.split(","):
                p = p.strip()
                if p:
                    self._proxies.append({"http": p, "https": p})

    def _load_from_file(self, path: str):
        if not os.path.exists(path):
            return
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    self._proxies.append({"http": line, "https": line})

    def fetch_free_proxies(self, timeout: int = 15) -> int:
        """从多个免费源获取代理（同时获取 HTTP + HTTPS + SOCKS4 混搭）。"""
        sources = [
            ("https://api.proxyscrape.com/v2/"
             "?request=displayproxies&protocol=https&timeout=10000&country=all",
             "proxyscrape https"),
            ("https://api.proxyscrape.com/v2/"
             "?request=displayproxies&protocol=http&timeout=10000&country=all",
             "proxyscrape http"),
            ("https://raw.githubusercontent.com/TheSpeedX/"
             "PROXY-List/master/http.txt", "github http"),
            ("https://raw.githubusercontent.com/ShiftyTR/"
             "Proxy-List/master/https.txt", "github https"),
        ]
        total = 0
        for url, label in sources:
            try:
                req = urllib.request.Request(url, headers={
                    "User-Agent": "dataGet/1.0",
                })
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read().decode("utf-8")
                count = 0
                for line in raw.splitlines():
                    line = line.strip()
                    if line and ":" in line and not line.startswith("#"):
                        self._proxies.append({
                            "http": f"http://{line}",
                            "https": f"http://{line}",
                        })
                        count += 1
                total += count
                print(f"  [代理池] {label}: {count} 个")
            except Exception as e:
                print(f"  [代理池] {label}: 获取失败 - {e}")
        if total:
            print(f"  [代理池] 共获取 {total} 个代理（去重前）")
            self._dedup()
        return total

    def _dedup(self):
        """去除重复代理。"""
        seen = set()
        deduped = []
        for p in self._proxies:
            key = p.get("http", "")
            if key not in seen:
                seen.add(key)
                deduped.append(p)
        self._proxies = deduped
        print(f"  [代理池] 去重后: {len(self._proxies)} 个")

    def verify_proxies(self, test_url: str = "https://www.skills.sh",
                       max_workers: int = 30, timeout: int = 5) -> int:
        """并发测试代理可用性，移除不可用的代理。"""
        if not self._proxies:
            return 0
        print(f"  [代理池] 正在测试 {len(self._proxies)} 个代理的可用性...")
        good: list[dict] = []
        lock = threading.Lock()
        tested = 0

        def test(proxy: dict):
            nonlocal tested
            try:
                ph = urllib.request.ProxyHandler(proxy)
                opener = urllib.request.build_opener(ph)
                opener.open(test_url, timeout=timeout)
                with lock:
                    good.append(proxy)
            except Exception:
                pass
            finally:
                with lock:
                    tested += 1
                    if tested % 200 == 0:
                        print(f"  [代理池]  已测试 {tested}/{len(self._proxies)}...")

        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            ex.map(test, self._proxies)

        self._proxies = good
        print(f"  [代理池] 可用代理: {len(good)}/{tested}")
        return len(good)

    @property
    def available(self) -> bool:
        return len(self._proxies) > 0

    def get_proxy(self) -> dict:
        """轮换获取下一个代理。"""
        if not self._proxies:
            return {}
        proxy = self._proxies[self._idx]
        self._idx = (self._idx + 1) % len(self._proxies)
        return proxy

# ---------- 配置 ----------
API_BASE = "https://www.skills.sh/api/skills/all-time"
TOTAL_PAGES = 49  # API 总页数
PAGE_SIZE = 200   # 每页条数
CACHE_DIR = os.path.join(os.path.dirname(__file__), "..", ".cache_skills")
CSV_DIR = os.path.join(os.path.dirname(__file__), "..", "Local_Agent_Skills_Dataset")
CSV_PATH = os.path.join(CSV_DIR, "metadata.csv")

CSV_FIELDS = [
    "Skill Name",
    "Source Repository",
    "All Time Installs",
    "24h Installs",
    "Trending %",
    "Is Official",
]


def fetch_page(page: int, retries: int = 3, proxy: dict | None = None) -> dict:
    """获取指定页的 API 数据（带重试 + 代理降级）。"""
    url = f"{API_BASE}/{page}"
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "dataGet-test/1.0",
                "Accept": "application/json",
            })
            proxy_handler = urllib.request.ProxyHandler(proxy or {})
            opener = urllib.request.build_opener(proxy_handler)
            with opener.open(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 429:
                wait = (3 ** attempt) + random.uniform(0, 2)
                proxy_label = f" [proxy: {proxy.get('http', 'N/A')[:20]}...]" if proxy else ""
                print(f"    [429] page {page}: 等待 {wait:.0f}s ({attempt+1}/{retries}){proxy_label}")
                time.sleep(wait)
            elif e.code >= 500 and attempt < retries - 1:
                time.sleep(2 ** attempt)
            else:
                raise
        except (urllib.error.URLError, OSError) as e:
            # 代理失败 → 标记此代理不可用，尝试直连
            if proxy:
                bad_proxy = proxy.get("http", "")
                print(f"    [proxy fail] page {page}: {bad_proxy[:30]}... → 降级直连")
                return fetch_page(page, retries=retries - attempt - 1, proxy=None)
            last_err = e
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
            else:
                raise
    raise last_err or Exception(f"page {page}: 所有重试耗尽")


def extract_skills(page_data: dict) -> list[dict]:
    """从 API 响应中提取技能列表。"""
    skills = page_data.get("skills", [])
    page = page_data.get("page", -1)
    print(f"    → page={page}, 本页 {len(skills)} 条技能")
    return skills


def deduplicate(all_skills: list[dict]) -> list[dict]:
    """以 (source, skillId) 为 key 去重。"""
    seen: set[str] = set()
    result: list[dict] = []
    for s in all_skills:
        key = f"{s.get('source', '')}/{s.get('skillId', '')}"
        if key in seen:
            continue
        seen.add(key)
        result.append(s)
    return result


def build_csv_rows(skills: list[dict]) -> list[dict]:
    """将 API 技能数据转换为 CSV 行。"""
    rows = []
    for s in skills:
        weekly = s.get("weeklyInstalls", [])
        last_week = weekly[-1] if weekly else 0
        prev_week = weekly[-2] if len(weekly) >= 2 else 0
        trending = round((last_week - prev_week) / prev_week * 100, 1) if prev_week > 0 else 0

        rows.append({
            "Skill Name": s.get("name", s.get("skillId", "")),
            "Source Repository": s.get("source", ""),
            "All Time Installs": s.get("installs", 0),
            "24h Installs": round(last_week / 7) if last_week else 0,
            "Trending %": trending,
            "Is Official": "Yes" if s.get("isOfficial") else "",
        })
    return rows


def write_csv(rows: list[dict], sort_by_installs: bool = True):
    """写入 CSV 文件（默认按总下载量降序）。"""
    os.makedirs(CSV_DIR, exist_ok=True)

    if sort_by_installs:
        rows.sort(key=lambda r: -(r["All Time Installs"] or 0))

    with open(CSV_PATH, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    print(f"\n  [CSV] 已保存: {CSV_PATH}")
    print(f"  共 {len(rows)} 条记录")


def step1_inspect_page0():
    """Step 1: 获取第 0 页，查看数据结构。"""
    print("=" * 60)
    print("【Step 1】获取 API Page 0，查看数据结构")
    print("=" * 60)

    data = fetch_page(0)
    skills = data.get("skills", [])
    page = data.get("page", -1)
    total = data.get("total", len(skills))

    print(f"\n  API 响应字段: {list(data.keys())}")
    print(f"  page={page}, total={total}, 本页 skills={len(skills)}")
    print(f"  第 1 条示例:")
    if skills:
        first = skills[0]
        for k, v in first.items():
            print(f"    {k}: {v}")
    print(f"\n  所有可用字段: {list(skills[0].keys()) if skills else 'N/A'}")

    return skills


def step2_fetch_all(pages: int = TOTAL_PAGES, use_cache: bool = True, perf_mode: bool = False,
                    proxy_pool: ProxyPool | None = None):
    """Step 2: 获取多页数据，去重合并。"""
    print("\n" + "=" * 60)
    print(f"【Step 2】逐页获取 API 数据（共 {pages} 页）")
    print("=" * 60)

    os.makedirs(CACHE_DIR, exist_ok=True)
    all_skills: list[dict] = []

    # 性能计时
    timings: list[float] = []
    byte_sizes: list[int] = []
    skill_counts: list[int] = []
    fetch_ts: list[float] = []

    for p in range(pages):
        cache_file = os.path.join(CACHE_DIR, f"page_{p}.json")

        if use_cache and os.path.exists(cache_file):
            t0 = time.time()
            with open(cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            skills = data.get("skills", [])
            elapsed = time.time() - t0
            print(f"  page {p}: 从缓存读取 ({len(skills)} 条, {elapsed*1000:.0f}ms)")
        else:
            try:
                t0 = time.time()
                proxy = proxy_pool.get_proxy() if proxy_pool else {}
                label = f" [proxy]" if proxy else ""
                data = fetch_page(p, proxy=proxy)
                elapsed = time.time() - t0
                skills = data.get("skills", [])
                byte_sizes.append(len(json.dumps(data)))
                fetch_ts.append(elapsed)
                # 写入缓存
                with open(cache_file, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)
                print(f"  page {p}: 获取成功 ({len(skills)} 条, {elapsed*1000:.0f}ms{label})")
            except Exception as e:
                print(f"  page {p}: [失败] - {e}")
                continue

        timings.append(elapsed)
        skill_counts.append(len(skills))
        all_skills.extend(skills)

        # 实时去重统计
        unique = deduplicate(all_skills)
        print(f"    累计: {len(all_skills)} 条（去重后 {len(unique)} 条）")

        # 限速
        if p < pages - 1 and not use_cache:
            time.sleep(0.3)

    print(f"\n  [OK] 全部获取完毕: 原始 {len(all_skills)} 条")

    # 最终去重
    final = deduplicate(all_skills)
    print(f"  [OK] 去重后: {len(final)} 条")
    print(f"  [去重] 移除: {len(all_skills) - len(final)} 条重复")

    # 下载量分布
    install_ranges = [
        (10000, None, ">= 10,000"),
        (1000, 10000, "1,000 ~ 9,999"),
        (100, 1000, "100 ~ 999"),
        (1, 100, "1 ~ 99"),
        (0, 1, "0"),
    ]
    print(f"\n  下载量分布:")
    for lo, hi, label in install_ranges:
        if hi is None:
            count = sum(1 for s in final if s.get("installs", 0) >= lo)
        else:
            count = sum(1 for s in final if lo <= s.get("installs", 0) < hi)
        print(f"    {label}: {count} 个技能")

    # ---- 性能报告 ----
    if perf_mode and fetch_ts:
        _print_perf_report(fetch_ts, byte_sizes, skill_counts, pages)

    return final


def step2_fetch_all_concurrent(pages: int = TOTAL_PAGES, max_workers: int = 3,
                                perf_mode: bool = False,
                                proxy_pool: ProxyPool | None = None):
    """Step 2 并发版：使用 ThreadPoolExecutor 同时请求所有页面。"""
    print("\n" + "=" * 60)
    print(f"【Step 2 - 并发】请求 {pages} 页（max_workers={max_workers}）")
    print("=" * 60)

    os.makedirs(CACHE_DIR, exist_ok=True)
    results: dict[int, list[dict]] = {}
    timings: dict[int, float] = {}
    byte_sizes: dict[int, int] = {}

    def fetch_one(p: int) -> tuple[int, list[dict], float, int]:
        proxy = proxy_pool.get_proxy() if proxy_pool else {}
        label = " [proxy]" if proxy else ""
        t0 = time.time()
        data = fetch_page(p, proxy=proxy)
        elapsed = time.time() - t0
        skills = data.get("skills", [])
        size = len(json.dumps(data))
        cache_file = os.path.join(CACHE_DIR, f"page_{p}.json")
        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        return p, skills, elapsed, size

    pool_start = time.time()
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(fetch_one, p): p for p in range(pages)}
        done_count = 0
        for future in as_completed(futures):
            done_count += 1
            p, skills, elapsed, size = future.result()
            results[p] = skills
            timings[p] = elapsed
            byte_sizes[p] = size

            # 累计去重统计
            all_so_far = []
            for i in range(pages):
                if i in results:
                    all_so_far.extend(results[i])
            unique = deduplicate(all_so_far)
            print(f"  page {p}: {len(skills)} 条 ({elapsed*1000:.0f}ms) "
                  f"[{done_count}/{pages} 完成, 去重后 {len(unique)} 条]"
                  f"{' [proxy]' if proxy_pool else ''}")
    pool_elapsed = time.time() - pool_start

    # 合并结果（按页码排序）
    all_skills: list[dict] = []
    for p in range(pages):
        all_skills.extend(results.get(p, []))

    print(f"\n  [OK] 全部获取完毕: 原始 {len(all_skills)} 条")

    final = deduplicate(all_skills)
    print(f"  [OK] 去重后: {len(final)} 条")
    print(f"  [去重] 移除: {len(all_skills) - len(final)} 条重复")

    # 下载量分布
    install_ranges = [
        (10000, None, ">= 10,000"),
        (1000, 10000, "1,000 ~ 9,999"),
        (100, 1000, "100 ~ 999"),
        (1, 100, "1 ~ 99"),
        (0, 1, "0"),
    ]
    print(f"\n  下载量分布:")
    for lo, hi, label in install_ranges:
        if hi is None:
            count = sum(1 for s in final if s.get("installs", 0) >= lo)
        else:
            count = sum(1 for s in final if lo <= s.get("installs", 0) < hi)
        print(f"    {label}: {count} 个技能")

    # 性能报告
    if perf_mode and timings:
        t_list = [timings[p] for p in sorted(timings)]
        b_list = [byte_sizes[p] for p in sorted(byte_sizes)]
        s_list = [len(results[p]) for p in sorted(results)]
        _print_perf_report(t_list, b_list, s_list, pages)

        # 额外：并发提升比
        total_sum = sum(t_list)
        speedup = total_sum / pool_elapsed if pool_elapsed > 0 else 0
        print(f"\n  [并发加速]")
        print(f"    串行等效:   {total_sum:.1f}s（49 页延迟累加）")
        print(f"    并发墙钟:   {pool_elapsed:.1f}s（线程池实际耗时）")
        print(f"    加速比:     {speedup:.1f}x")
        print(f"    线程数:     {max_workers}")

    return final


def _print_perf_report(timings: list[float], byte_sizes: list[int],
                       skill_counts: list[int], total_pages: int):
    """打印详细性能分析报告。"""
    n = len(timings)
    if n == 0:
        return
    total_time = sum(timings)
    total_bytes = sum(byte_sizes)
    total_skills = sum(skill_counts)
    min_t = min(timings)
    max_t = max(timings)
    avg_t = total_time / n

    print("\n" + "=" * 60)
    print("[性能分析]")
    print("=" * 60)

    print(f"\n  总获取页数:   {n} / {total_pages}")
    print(f"  总耗时:       {total_time:.1f}s")
    print(f"  总数据量:     {total_bytes / 1024:.0f} KB ({total_bytes:,} bytes)")
    print(f"  总技能数:     {total_skills}")

    print(f"\n  [网络延迟]")
    print(f"    min:     {min_t*1000:.0f}ms")
    print(f"    max:     {max_t*1000:.0f}ms")
    print(f"    avg:     {avg_t*1000:.0f}ms")
    print(f"    median:  {sorted(timings)[n//2]*1000:.0f}ms")

    print(f"\n  [吞吐量]")
    print(f"    页面:    {n / total_time:.1f} pages/s")
    print(f"    数据:    {total_bytes / total_time / 1024:.1f} KB/s")
    print(f"    技能:    {total_skills / total_time:.0f} skills/s")
    print(f"    每页:    {total_time / n*1000:.0f}ms/page avg")

    print(f"\n  [慢页面] (top 3)")
    slow_pages = sorted(zip(timings, range(n)), reverse=True)[:3]
    for t, p in slow_pages:
        print(f"    page {p}: {t*1000:.0f}ms ({skill_counts[p]} 技能, {byte_sizes[p]/1024:.0f}KB)")

    print(f"\n  [响应大小]")
    print(f"    min:     {min(byte_sizes)/1024:.0f} KB")
    print(f"    max:     {max(byte_sizes)/1024:.0f} KB")
    print(f"    avg:     {sum(byte_sizes)/len(byte_sizes)/1024:.0f} KB")

    print(f"\n  [去重效率]")
    print(f"    API 原始: {sum(skill_counts)}")
    # approximate: dedup is done after all pages
    print(f"    网络耗时占比: {total_time:.1f}s (不含去重和 CSV 写入)")


def step3_save_csv(skills: list[dict]):
    """Step 3: 保存为 CSV。"""
    print("\n" + "=" * 60)
    print("【Step 3】保存为 CSV 文件")
    print("=" * 60)

    rows = build_csv_rows(skills)
    write_csv(rows)

    # 展示前 10 条
    print(f"\n  下载量 Top 10:")
    print(f"  {'Skill Name':<30} {'Installs':>10} {'Trending':>8}")
    print(f"  {'-'*30} {'-'*10} {'-'*8}")
    for row in sorted(rows, key=lambda r: -(r["All Time Installs"] or 0))[:10]:
        print(f"  {row['Skill Name']:<30} {row['All Time Installs']:>10,} {row['Trending %']:>7}%")

    return rows


def step3_regen_csv_from_cache():
    """仅从缓存重新生成 CSV（用于 --csv-only 模式）。"""
    print("=" * 60)
    print("【仅 CSV 生成】从缓存加载数据重新生成 CSV")
    print("=" * 60)

    all_skills = []
    pages_found = 0
    for p in range(TOTAL_PAGES):
        cache_file = os.path.join(CACHE_DIR, f"page_{p}.json")
        if os.path.exists(cache_file):
            with open(cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            all_skills.extend(data.get("skills", []))
            pages_found += 1

    print(f"  缓存找到 {pages_found}/{TOTAL_PAGES} 页, {len(all_skills)} 条原始记录")

    if not all_skills:
        print("  [失败] 无缓存数据，请先运行完整测试")
        return []

    final = deduplicate(all_skills)
    print(f"  去重后: {len(final)} 条")
    rows = build_csv_rows(final)
    write_csv(rows)
    return rows


def main():
    args = set(sys.argv[1:])

    if "--csv-only" in args:
        step3_regen_csv_from_cache()
        return

    # 可选限制页数
    pages = TOTAL_PAGES
    for a in args:
        if a.startswith("--pages="):
            pages = int(a.split("=", 1)[1])
        elif a == "--no-cache":
            pass  # use_cache = False handled below

    use_cache = "--no-cache" not in args
    perf_mode = "--perf" in args
    concurrent = "--concurrent" in args
    use_proxy = "--proxy" in args

    # 代理池初始化
    proxy_pool: ProxyPool | None = None
    if use_proxy:
        proxy_pool = ProxyPool()
        if not proxy_pool.available:
            print("  [代理池] 本地无代理，尝试从免费 API 获取...")
            proxy_pool.fetch_free_proxies()
        if not proxy_pool.available:
            print("  [代理池] 警告：无可用代理，将使用直连")
        else:
            print(f"  [代理池] 共 {len(proxy_pool._proxies)} 个代理可用")

    # ---- 分步执行 ----
    t_start = time.time()

    skills0 = step1_inspect_page0()
    print(f"\n  [OK] Step 1 完成: Page 0 共 {len(skills0)} 条技能")

    if concurrent:
        final_skills = step2_fetch_all_concurrent(
            pages=pages, perf_mode=perf_mode,
            proxy_pool=proxy_pool,
        )
    else:
        final_skills = step2_fetch_all(
            pages=pages, use_cache=use_cache, perf_mode=perf_mode,
            proxy_pool=proxy_pool,
        )

    t_csv_start = time.time()
    step3_save_csv(final_skills)
    t_csv = time.time() - t_csv_start

    t_total = time.time() - t_start

    print("\n" + "=" * 60)
    print("[完成] 分步测试全部完成")
    print("=" * 60)
    print(f"\n  CSV 文件: {CSV_PATH}")
    print(f"  总技能数: {len(final_skills)}")
    count_zero = sum(1 for s in final_skills if s.get("installs", 0) == 0)
    print(f"  有下载量: {len(final_skills) - count_zero} 个")
    print(f"  下载量为 0: {count_zero} 个")

    print(f"\n  [总耗时]")
    print(f"    Step 1+2 (API 获取): {t_csv_start - t_start:.1f}s")
    print(f"    Step 3 (CSV 写入):   {t_csv:.1f}s")
    print(f"    总计:                {t_total:.1f}s")

    if perf_mode:
        api_time = t_csv_start - t_start
        mode = f"{'并发' if concurrent else '串行'}{'+代理' if use_proxy else ''}"
        print(f"    === {mode}模式: {api_time:.1f}s 墙钟 ===")


if __name__ == "__main__":
    main()
