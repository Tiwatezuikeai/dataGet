# dataGet 项目部件详解

> 从代码层面逐一拆解项目各部件的功能、实现原理与涉及的知识点。
> 本文档面向有一定 Python 基础的开发者，目标是理解项目的每一行代码"为什么这么写"。

---

## 目录

1. [项目总览](#1-项目总览)
2. [Spider 层 — 四阶段爬虫详解](#2-spider-层--四阶段爬虫详解)
   - 2.1 skills_discovery_spider — Phase 1 API 发现
   - 2.2 skills_tree_spider — Phase 2 Tree API 匹配
   - 2.3 skills_download_spider — Phase 3 git 下载
   - 2.4 skills_incremental_spider — Phase 4a 增量检测
3. [Pipeline 层 — 数据处理管道](#3-pipeline-层--数据处理管道)
   - 3.1 SkillsCsvPipeline — CSV 生成
   - 3.2 SkillsDownloadProgressPipeline — 下载进度监控
4. [Middleware 层 — 请求/响应中间件](#4-middleware-层--请求响应中间件)
   - 4.1 PrometheusMetricsMiddleware — 指标暴露
   - 4.2 RedisQueueDepthMiddleware — 队列深度监控
   - 4.3 GitHubQuotaAwareMiddleware — GitHub API 配额感知调速
   - 4.4 should_process — 一致性哈希分片
5. [Utils 层 — TreeMatcher 模糊匹配引擎](#5-utils-层--treematcher-模糊匹配引擎)
6. [Scripts 层 — 辅助脚本与编排](#6-scripts-层--辅助脚本与编排)
7. [基础设施层 — Docker + 监控](#7-基础设施层--docker--监控)
8. [配置层 — Settings + Config](#8-配置层--settings--config)
9. [测试层 — 单元测试](#9-测试层--单元测试)
10. [知识点速查](#10-知识点速查)

---

## 1. 项目总览

### 1.1 这个项目解决了什么问题？

**问题**：skills.sh 平台聚合了上万个人工智能 Agent 技能（Skills），每个技能本质上是 GitHub 仓库中的一个文件夹（包含 `SKILL.md` 描述文件和配套规则文件）。需要批量获取所有技能的元数据和实际文件内容。

**难点**：
1. skills.sh API 提供技能名和来源仓库，但技能在仓库内的路径 **不固定**（9 种目录结构）
2. API 中的技能名与仓库目录名 **约 27% 不一致**（大小写、连字符、命名差异）
3. 每个仓库包含数十到数百个技能，全量 git clone 不可行（需稀疏检出）
4. GitHub API 有每小时 5000 次限制

### 1.2 四阶段架构

```
┌──────────────────────────────────────────────────────────────────┐
│ Phase 1 (skills_discovery)                                       │
│   skills.sh API 49 页 → 按仓库缓冲 → skills_tree:tasks          │
│   + 生成 metadata.csv（技能索引）                                │
└──────────────────────────┬───────────────────────────────────────┘
                           │ Redis List
                           ▼
┌──────────────────────────────────────────────────────────────────┐
│ Phase 2 (skills_tree)                                            │
│   Redis BLPOP → GitHub Tree API → TreeMatcher 9 类模糊匹配       │
│   → 找到 SKILL.md → skills_download:tasks                       │
└──────────────────────────┬───────────────────────────────────────┘
                           │ Redis List
                           ▼
┌──────────────────────────────────────────────────────────────────┐
│ Phase 3 (skills_download)                                        │
│   Redis BLPOP → git sparse checkout → Skills/ 目录              │
└──────────────────────────────────────────────────────────────────┘
                           │ 增量循环
                           ▼
┌──────────────────────────────────────────────────────────────────┐
│ Phase 4a (skills_incremental)                                    │
│   API 对比 skills:known Redis Set → 新技能 → skills_tree:tasks  │
│   → 触发 Phase 2+3                                               │
└──────────────────────────────────────────────────────────────────┘
```

---

## 2. Spider 层 — 四阶段爬虫详解

### 2.1 `spiders/skills_discovery_spider.py` — Phase 1: API 发现

#### 功能

从 skills.sh API (`/api/skills/all-time/{0..48}`) 分页获取所有公开技能的元数据：
- 解析技能名称、来源仓库、安装量、趋势数据
- 按仓库（owner/repo）分组缓冲
- 全部完成后一次性推送至 `skills_tree:tasks` Redis 队列
- 同时产出 metadata Item 供 Pipeline 生成 CSV

#### 核心实现

```python
class SkillsDiscoverySpider(scrapy.Spider):
    name = "skills_discovery"
```

**初始化阶段 (`__init__`)**：

建立 Redis 连接（三阶段队列通信的基础设施），初始化状态变量：
- `_api_pages_pending = 49` — 还剩多少页未处理
- `_seen_skills: Set[str]` — 内存去重集合
- `_repo_skills_buffer: Dict[str, dict]` — 仓库缓冲字典
- `_non_github_skills: List[dict]` — 非 GitHub 来源记录

**知识点：为什么用内存缓冲而不是直接推 Redis？**
- 每页最多 200 技能，如果每解析一个技能就 LPUSH 一次 Redis，49 页会产生约 9500 次 Redis 调用
- 先在内存按仓库聚合（约 1200 个仓库），最后只做 1200 次 LPUSH
- 更重要的是：旧版代码每 10 页推送一次，导致已推送仓库的新技能被丢弃。一次性推送保证完整

**请求入口 (`start_requests`)**：

```python
yield scrapy.Request(
    "https://www.skills.sh/api/skills/all-time/0",
    callback=self.parse_api_page,
    errback=self._api_page_errback,
    priority=300,
    meta={"page_num": 0},
)
```

只发起第 0 页请求。第 1-48 页在解析第 0 页时动态调度。

**知识点：Scrapy 的请求调度机制**：
- Scrapy 内部维护一个请求优先级队列
- `priority` 值越大越先被处理
- 第 0 页 priority=300，后续页 priority=200，保证首页优先
- `dont_filter=True` 可以让 Scrapy 跳过 URL 去重（用于重试场景）

**解析逻辑 (`parse_api_page`)**：

```
收到 API 响应
  ├─ 429 状态码 → 指数退避重试（1.5x，最多 8 次）
  ├─ JSON 解析失败 → 记录错误，继续
  └─ 成功 → 遍历 skills 数组
       ├─ 检查 _max_skills 上限
       ├─ 检查 _seen_skills 去重
       ├─ 计算周同比趋势
       ├─ yield item（给 Pipeline 生成 CSV）
       ├─ 按 owner/repo 缓冲到 _buffer_skill()
       └─ 第 0 页时调度 1-48 页
            └─ API 全部完成 → _push_remaining_repos()
```

**知识点：指数退避重试**：
```python
delay = 30 * (1.5 ** retry_count) + random.uniform(0, 10)
```
- 第 1 次重试：30 × 1.5 + 随机值 ≈ 45-55 秒
- 第 8 次重试：30 × 1.5^8 + 随机值 ≈ 770-780 秒（~13 分钟）
- 加入随机值（jitter）避免多个 Worker 同时重试造成"惊群效应"

**仓库缓冲逻辑**：

```python
def _buffer_skill(self, source: str, skill_id: str):
    parts = source.split("/")  # "owner/repo" → ["owner", "repo"]
    repo_key = f"{owner}/{repo_name}"
    # 首次见到该仓库 → 创建缓冲条目
    if repo_key not in self._repo_skills_buffer:
        self._repo_skills_buffer[repo_key] = {
            "owner": owner, "repo": repo_name, "skills": [],
        }
    self._repo_skills_buffer[repo_key]["skills"].append({
        "skill_name": skill_id,
        "source": source,
    })
```

**知识点：非 GitHub 来源检测**：
```python
if "." in owner and not owner.endswith(".github.io"):
    self._non_github_skills.append(...)
```
- GitHub 仓库的标准格式是 `owner/repo`，owner 不包含点号
- 如果 owner 包含点号（如 `mycompany.com/skill`），说明是外部域名
- 例外：`xxx.github.io` 是 GitHub Pages，仍然指向 GitHub

#### 相关知识点

| 概念 | 说明 |
|------|------|
| **Scrapy 生成器 (yield)** | Spider 的 `start_requests` 和 `parse` 方法都是生成器，yield Request 给引擎继续爬取，yield dict 给 Pipeline 处理 |
| **指数退避 (Exponential Backoff)** | 失败后等待时间指数增长，防止压倒服务器。常用于 API 限流场景 |
| **Jitter (随机抖動)** | 在退避时间上加随机值，避免分布式系统中多个客户端同时重试 |
| **LPUSH 队列** | Redis List 的 LPUSH 从左侧推入，RPOP/BLPOP 从右侧取出，构成 FIFO 队列 |

---

### 2.2 `spiders/skills_tree_spider.py` — Phase 2: Tree API 匹配

#### 功能

消费 `skills_tree:tasks` 队列中的仓库任务，对每个仓库：
1. 调用 GitHub Tree API 递归获取仓库目录树
2. 用 TreeMatcher 的 9 类匹配策略找到每个技能对应的 `SKILL.md`
3. 将匹配结果推送到 `skills_download:tasks` 队列

#### 核心实现

**分布式消费模式 (BLPOP + SADD)**：

```python
def start_requests(self):
    while True:
        result = self._redis.blpop("skills_tree:tasks", timeout=2)
        if result is None:
            break  # 队列空，退出

        _, task_json = result
        task = json.loads(task_json)

        # 原子去重：SADD 成功（返回 1）说明首次处理
        task_id = task["repo_key"]
        if not self._redis.sadd("skills_tree:processing", task_id):
            continue  # 被其他 Worker 处理了

        yield scrapy.Request(tree_url, callback=self.parse_tree_response)
```

**知识点：BLPOP 是什么？**
- `BLPOP key timeout` — 阻塞式列表弹出。队列有数据时立即返回；空时等待最多 timeout 秒
- 与 `LPOP` 的区别：LPOP 立即返回，空队列返回 None；BLPOP 会阻塞等待
- 多个消费者同时 BLPOP 同一个 List，Redis 保证每条消息只被一个消费者取走

**知识点：为什么需要 SADD 去重？**
```
场景：3 个 Worker 同时 BLPOP
Worker A: BLPOP → 拿到任务 T
Worker B: BLPOP → 也拿到任务 T（List 不保证原子分配）
Worker C: BLPOP → 也拿到任务 T

修复：Worker 拿到任务后立即 SADD skills_tree:processing T
      SADD 返回 1 → 自己是第一个，处理
      SADD 返回 0 → 已被其他 Worker 处理，跳过
```

**GitHub Tree API 调用**：

```
GET https://api.github.com/repos/{owner}/{repo}/git/trees/{branch}?recursive=1
Authorization: token {GITHUB_TOKEN}
```

返回结构：
```json
{
  "sha": "abc123",
  "tree": [
    {"path": "skills/my-skill/SKILL.md", "type": "blob"},
    {"path": "skills/my-skill/instructions.md", "type": "blob"},
    {"path": "skills/another-skill/SKILL.md", "type": "blob"},
    ...
  ],
  "truncated": true  // 树太大被截断
}
```

**知识点：Tree API 的限制**：
- 递归（`recursive=1`）模式下最多返回 100,000 个条目
- 超过则 `truncated: true`，需要额外请求子树
- 本项目的 `_schedule_truncated_exploration()` 处理此情况

**响应处理流程**：

```python
def parse_tree_response(self, response):
    if response.status == 404:
        # main 分支不存在 → 重试 master
        yield scrapy.Request(url_with_master, ...)
        return

    data = response.json()
    tree = data.get("tree", [])

    # Pass 1: 遍历 tree，找到所有 SKILL.md
    for entry in tree:
        if entry["path"].endswith("/SKILL.md"):
            matched = self._matcher.infer_skill_name(
                entry["path"], all_skill_names, owner, repo_name
            )

    # Pass 2: 孤儿 SKILL.md 反向匹配
    orphan_matches = self._matcher.find_orphan_matches(...)

    # Pass 3: 截断树处理
    if data.get("truncated"):
        self._schedule_truncated_exploration(...)

    # Pass 4: 嵌套目录探索
    nested_matches = self._matcher.find_nested_matches(...)

    # 推送结果到 skills_download:tasks
    self._push_download_task(repo_key, matched_skills)
```

#### 相关知识点

| 概念 | 说明 |
|------|------|
| **BLPOP 阻塞消费** | 适用于生产者-消费者模式，消费者在队列空时挂起等待，不占用 CPU |
| **SADD 原子去重** | Redis Set 的 SADD 在元素存在时返回 0，可用于跨 Worker 去重 |
| **GitHub Tree API** | 递归获取仓库全部文件路径（比逐个目录遍历快得多），但有大结果截断限制 |
| **分支回退** | 不同仓库默认分支不同（main 或 master），需要尝试两种 |
| **HTTP 404 处理** | 在爬虫中 404 不是错误，是需要特殊处理的"正常"状态 |

---

### 2.3 `spiders/skills_download_spider.py` — Phase 3: git 下载

#### 功能

消费 `skills_download:tasks` 队列中的下载任务，对每个仓库：
1. 用 git sparse checkout 只下载需要的技能目录
2. 复制技能文件到 `Skills/{skill_dir_name}/` 目录

#### 核心实现

**两种运行模式**：

```python
def __init__(self, mode="poll", max_idle="120", ...):
    self._mode = mode  # "poll" 或 "batch"
    self._max_idle = int(max_idle)  # 空闲超时（秒）
```

| 模式 | 使用场景 | 行为 |
|------|---------|------|
| `poll`（默认） | 生产环境、与 Phase 2 并发 | BLPOP 持续轮询，队列空且无进行中任务时等待 `_max_idle` 秒后退出 |
| `batch` | 向后兼容 | 启动时一次性加载所有任务，全部处理完后退出 |

**知识点：为什么有两种模式？**
- poll 模式支持生产者-消费者并发：Phase 2 一边往队列写，Phase 3 一边下载
- batch 模式用于 Phase 2 完全结束后单独运行 Phase 3

**git sparse checkout 核心逻辑**：

```python
def _clone_one_repo(self, task):
    # 1. 检查是否已下载（跳过）
    if all_dirs_exist:
        return (repo_key, 0, 0, len(skills))

    # 2. 分支预检
    result = subprocess.run(
        ["git", "ls-remote", "--heads", clone_url, branch],
        capture_output=True, text=True, timeout=30,
    )

    # 3. git clone --depth 1 --filter=blob:none --sparse
    subprocess.run([
        "git", "clone", "--depth", "1", "--filter=blob:none", "--sparse",
        clone_url, target_dir, "-b", branch,
    ], timeout=120)

    # 4. sparse-checkout set 指定目录
    subprocess.run([
        "git", "sparse-checkout", "set", *checkout_dirs,
    ], cwd=target_dir)

    # 5. 拉取文件
    subprocess.run(["git", "pull", "origin", branch], cwd=target_dir, timeout=120)

    # 6. 复制到输出目录
    for skill_name, checkout_dir in zip(skill_names, checkout_dirs):
        src = os.path.join(target_dir, checkout_dir)
        dst = os.path.join(output_dir, skill_dir_name(skill_name, source))
        shutil.copytree(src, dst, dirs_exist_ok=True)
```

**知识点：为什么用 subprocess 而不是 gitPython 库？**
- gitPython 在某些场景下（特别是大仓库）有内存问题
- subprocess 直接调用 git CLI，性能等同于命令行操作
- ThreadPoolExecutor 让多个 git 进程并行运行

**知识点：--filter=blob:none 是什么？**
- Git 的 partial clone 功能（Git 2.19+）
- 只下载提交历史元数据，不下载文件内容
- 配合 `--sparse` + `sparse-checkout set` 只下载特定目录的文件内容
- 极大减少克隆大仓库时的网络传输量

**知识点：并行克隆设计**：
```python
self._executor = ThreadPoolExecutor(max_workers=4)
```
- 4 个并发 git clone，受限于网络带宽和 GitHub 限流
- 之前设为 24 导致大量超时（竞争带宽），后改为 4

**超时处理**：
```python
try:
    result = subprocess.run([...], timeout=120)
except subprocess.TimeoutExpired:
    # 第一次超时：换 URL 重试（去掉 Token 认证）
    if retry_count == 0:
        return self._clone_one_repo_retry(task, clone_url_public, branch)
    else:
        return (repo_key, 0, len(skills), 0)
```

**知识点：多 URL 重试策略**：
```
第 1 次尝试: https://x-access-token:{token}@github.com/owner/repo.git  (120s)
第 2 次尝试: https://github.com/owner/repo.git                          (60s)
```
- 第 1 次超时后用更短的超时重试
- 去掉 Token 认证避免了 Token 问题导致的超时
- 第 2 次仍然超时则标记失败

#### 相关知识点

| 概念 | 说明 |
|------|------|
| **git sparse checkout** | 只检出仓库的一部分文件，需要在 clone 时用 `--sparse` 标志 |
| **git partial clone** | `--filter=blob:none` 只下载提交图不下载文件，配合 sparse checkout 按需下载 |
| **ThreadPoolExecutor** | Python 线程池，用于并行执行 git subprocess（git 操作是 IO 密集型） |
| **shutil.copytree** | Python 标准库的递归目录复制，支持 `dirs_exist_ok=True` 覆盖已存在目录 |
| **git ls-remote** | 轻量级 Git 命令，只查询远程仓库的引用信息（分支、标签），不下载任何文件 |

---

### 2.4 `spiders/skills_incremental_spider.py` — Phase 4a: 增量检测

#### 功能

定期检测 skills.sh API 中新增的技能，不重复全量爬取。

#### 核心实现

**Redis Set `skills:known`**：

```python
# 首次运行：从 metadata.csv 种子化
def _seed_known_from_metadata(self):
    with open(metadata_csv, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            source_repo = row.get("Source Repository", "")
            skill_id = row.get("Skill ID", "")
            if source_repo and skill_id:
                key = f"{source_repo}/{skill_id}"
                self._redis.sadd("skills:known", key)
```

**知识点：为什么用 Redis Set 而不是内存？**
- Redis Set 跨多个 Worker 共享（分布式增量检测时，不同进程的爬虫同时运行）
- SADD 是原子操作，安全用于并发场景
- 内存只存 9500 个 key（约 200KB），Redis Set 同样高效

**增量检测逻辑**：

```python
def parse_api_page(self, response):
    for skill in skills:
        source = skill.get("source", "")
        skill_id = skill.get("skillId", "")
        key = f"{source}/{skill_id}"

        # SADD 返回 1 → 新技能（之前不在 Set 中）
        if self._redis.sadd("skills:known", key) == 1:
            self._buffer_skill(source, skill_id)
            self._new_count += 1
```

**知识点：SADD 的返回值**：
- `SADD key member` 如果 member 已在集合中，返回 0
- 如果 member 是新添加的，返回 1
- 这里巧妙地用 SADD 的返回值同时完成了"检查是否已知"和"添加"两个操作

#### 相关知识点

| 概念 | 说明 |
|------|------|
| **Redis Set** | 无序集合，支持 O(1) 的添加/删除/成员检查 |
| **SADD 原子操作** | "检查并添加"两步合一，无需竞争条件 |
| **CSV 种子化** | 将历史数据从 CSV 加载到 Redis，避免全量爬取 |

---

## 3. Pipeline 层 — 数据处理管道

### 3.1 `pipelines/skills_pipeline.py::SkillsCsvPipeline`

#### 功能

收集 Phase 1 产出的 metadata item，在爬虫结束时生成 `metadata.csv`。

#### 核心实现

**注册（在 settings.py 中）**：
```python
ITEM_PIPELINES = {
    "pipelines.skills_pipeline.SkillsCsvPipeline": 800,
}
```
数字 800 是优先级，越小越先执行。

**数据处理**：
```python
def process_item(self, item, spider):
    if item.get("_type") != "metadata":
        return item  # 非 metadata 类型继续传递

    # 去重
    dedup_key = f"{source_repo}/{skill_name}"
    if dedup_key in self._skill_names:
        return item  # 跳过重复

    self._skill_names.add(dedup_key)
    self.rows.append({...})
    return item
```

**知识点：`_type` 字段的作用**：
- Scrapy Pipeline 无法区分 item 类型，所有 yield 的 dict 都会经过所有 Pipeline
- 通过 `_type` 字段（`"metadata"`）让 Pipeline 只处理自己关心的类型
- 其他类型直接 `return item` 继续传递

**爬虫结束时写 CSV**：
```python
def close_spider(self, spider):
    self.rows.sort(key=lambda r: -int(r["All Time Installs"] or 0))
    with open(self.CSV_FILENAME, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=self.FIELD_NAMES)
        writer.writeheader()
        writer.writerows(self.rows)
```

**知识点：`encoding="utf-8-sig"`**：
- 标准 UTF-8 不带 BOM（字节顺序标记），Excel 打开 UTF-8 CSV 时中文会乱码
- `utf-8-sig` 在文件开头写入 BOM（`\ufeff`），Excel 能正确识别编码
- 这是 Windows 平台特有的兼容性处理

**知识点：`close_spider` 的触发时机**：
- Scrapy 在爬虫退出时（正常结束或被关闭）调用 Pipeline 的 `close_spider` 方法
- 即使爬虫中途出错，`close_spider` 也会被调用（只要 Pipeline 已初始化）

### 3.2 `skills_pipeline.py::SkillsDownloadProgressPipeline`

#### 功能

实时接收 Phase 3 的下载进度，更新 Prometheus 指标。

#### 核心实现

```python
class SkillsDownloadProgressPipeline:
    @classmethod
    def from_crawler(cls, crawler):
        pipeline = cls()
        crawler.signals.connect(pipeline.spider_opened, signal=signals.spider_opened)
        return pipeline

    def spider_opened(self, spider):
        spider._download_progress_pipeline = self

    def record(self, repo_key, ok=0, fail=0, skip=0):
        if ok:
            SKILLS_DOWNLOAD_TOTAL.labels(status="ok", worker=self._worker).inc(ok)
        if fail:
            SKILLS_DOWNLOAD_TOTAL.labels(status="fail", worker=self._worker).inc(fail)
        if skip:
            SKILLS_DOWNLOAD_TOTAL.labels(status="skip", worker=self._worker).inc(skip)
```

**知识点：Pipeline 与 Spider 通信模式**：
- Pipeline 在 `spider_opened` 时将自身引用注入到 `spider._download_progress_pipeline`
- Spider 的 `_clone_one_repo` 方法中调用 `self._download_progress_pipeline.record(...)`
- 这种"反向注册"模式让 Spider 能直接调用 Pipeline 的方法

#### 相关知识点

| 概念 | 说明 |
|------|------|
| **Scrapy Pipeline** | 处理 Spider yield 的每个 item 的组件链，按优先级顺序执行 |
| **close_spider** | Scrapy 信号触发的 Pipeline 方法，爬虫结束时执行 |
| **from_crawler** | Scrapy 的类方法，用于从 Crawler 对象创建 Pipeline 实例 |
| **signals** | Scrapy 信号系统，允许在爬虫生命周期事件（打开/关闭/出错）时执行回调 |

---

## 4. Middleware 层 — 请求/响应中间件

### 4.1 `middlewares/metrics_middleware.py::PrometheusMetricsMiddleware`

#### 功能

在每个 Worker 上启动 HTTP 服务器（默认 9100 端口），暴露 Prometheus 指标。

#### 核心实现

**指标定义（模块级别）**：

```python
PAGES_SCRAPED = Counter("crawler_pages_total", "...", ["spider", "status", "worker"])
ITEMS_SCRAPED = Counter("crawler_items_total", "...", ["spider", "type", "worker"])
RATE_LIMIT_REMAINING = Gauge("ratelimit_remaining", "...", ["api", "worker"])
WORKER_UP = Gauge("worker_up", "...", ["worker", "actual_port"])
SKILLS_DOWNLOAD_TOTAL = Counter("skills_download_total", "...", ["status", "worker"])
SKILLS_DOWNLOAD_IN_PROGRESS = Gauge("skills_download_in_progress", "...", ["worker"])
SKILLS_DISCOVERY_TOTAL = Gauge("skills_discovery_total", "...", ["worker"])
```

**知识点：Prometheus 的 4 种指标类型**：

| 类型 | 行为 | 项目中的使用 |
|------|------|-------------|
| **Counter** | 只增不减，重启归零 | 页面计数、Item 计数、下载计数 |
| **Gauge** | 可增可减 | 在线状态、队列深度、进度 |
| **Histogram** | 分桶统计 | 未使用（Windows 兼容性问题） |
| **Summary** | 分位数统计 | 未使用 |

**知识点：为什么 Histogram 不能用？**
```
# metrics_middleware.py 中的注释
# Histogram.observe() breaks Scrapy callbacks on Python 3.13/Windows
```
- Windows + Python 3.13 下 Histogram 的 C 扩展实现与 Scrapy 的 Twisted 事件循环冲突
- 导致回调函数无法正常执行
- 解决方案：只用 Counter 和 Gauge（纯 Python 实现，无此问题）

**HTTP 服务器启动**：

```python
def spider_opened(self, spider):
    port = self._port
    for attempt in range(5):  # 最多尝试 5 个端口
        try:
            server = ThreadedHTTPServer(("0.0.0.0", port), MetricsHandler)
            self._server = server
            self._thread = threading.Thread(target=server.serve_forever, daemon=True)
            self._thread.start()
            break
        except OSError:
            port += 1  # 端口被占用，尝试下一个
```

**知识点：端口冲突 fallback**：
- Docker 环境下多个 Worker 共享宿主机 IP，需要不同端口
- 默认 9100，被占用则依次尝试 9101、9102...
- `WORKER_UP` Gauge 记录了实际端口号，在 Grafana 中可区分

**请求/响应追踪**：

```python
def process_response(self, request, response, spider):
    PAGES_SCRAPED.labels(
        spider=spider.name,
        status=response.status,
        worker=_worker_label(),
    ).inc()

    # 记录 GitHub API 配额
    remaining = response.headers.get("X-RateLimit-Remaining")
    if remaining:
        RATE_LIMIT_REMAINING.labels(api="github", worker=_worker_label()).set(int(remaining))
```

#### 相关知识点

| 概念 | 说明 |
|------|------|
| **Prometheus 拉模式** | Prometheus Server 主动拉取 Worker 的 `/metrics` 端点，而不是 Worker 推送 |
| **BaseHTTPRequestHandler** | Python 标准库的 HTTP 服务器，轻量级，不需要第三方 Web 框架 |
| **ThreadingMixIn** | 让 HTTPServer 为每个请求创建新线程，避免阻塞指标收集 |
| **Daemon Thread** | 设置为 daemon=True 的线程会在主线程退出时自动终止，不需要手动关闭 |

---

### 4.2 `middlewares/distributed.py::RedisQueueDepthMiddleware`

#### 功能

定期上报 Redis 队列深度和活跃 Worker 数到 Prometheus。

#### 核心实现

```python
def _report_queue_depth(self, spider):
    for queue_key in ["skills_discovery:start_urls",
                      "skills_tree:tasks",
                      "skills_download:tasks"]:
        depth = self._redis.llen(queue_key)
        QUEUE_DEPTH.labels(spider=spider.name, queue=queue_key,
                          worker=_worker_label()).set(depth)

    # 活跃 Worker 数
    active = self._redis.scard(f"worker:active:{spider.name}")
    WORKER_COUNT.labels(spider=spider.name).set(active)
```

**知识点：独立的 Redis 连接**：
```python
@classmethod
def from_crawler(cls, crawler):
    redis_url = crawler.settings.get("REDIS_URL", "redis://localhost:6379/0")
    conn = redis.from_url(redis_url, decode_responses=True)
    # 独立的连接，不依赖爬虫的 Redis 连接
```
- 中间件有自己的 Redis 连接，与爬虫的 Redis 连接互不干扰
- 即使爬虫的 Redis 连接出问题，监控中间件仍能正常工作

**心跳机制**：
```python
def spider_opened(self, spider):
    key = f"worker:active:{spider.name}"
    self._redis.sadd(key, worker_id)
    self._redis.setex(f"worker:heartbeat:{spider.name}:{worker_id}", 120, "alive")
```

**知识点：为什么需要心跳？**
- Worker 可能意外崩溃（OOM、网络断开），没有机会执行 `spider_closed`
- 心跳 TTL 120 秒，Worker 正常运行时会定期刷新
- Worker 崩溃后 120 秒，心跳自动过期，Prometheus 显示该 Worker 离线
- 这称为"租约机制"（Lease），是分布式系统中检测崩溃的标准做法

---

### 4.3 `middlewares/distributed.py::GitHubQuotaAwareMiddleware`

#### 功能

根据 GitHub API 剩余配额动态调整请求速度。

#### 实现

```python
def process_response(self, request, response, spider):
    if "api.github.com" not in request.url:
        return response

    remaining = response.headers.get("X-RateLimit-Remaining")
    limit = response.headers.get("X-RateLimit-Limit")
    if remaining and limit:
        ratio = int(remaining) / int(limit)
        delay = self._compute_delay(ratio)
        spider.crawler.settings.set("DOWNLOAD_DELAY", delay)

def _compute_delay(self, ratio):
    if ratio < 0.05: return 15.0   # 严重保护
    if ratio < 0.10: return 8.0    # 慢速
    if ratio < 0.25: return 3.0    # 中速
    if ratio < 0.50: return 1.0    # 保守
    return 0.5                      # 正常
```

**知识点：为什么每 10 秒才调整一次？**
```python
self._last_adjust = 0
# 在 process_response 中：
if time.time() - self._last_adjust < 10:
    return response  # 太频繁，跳过
self._last_adjust = time.time()
```
- Scrapy 可能同时发出多个请求，同时收到响应会导致竞争
- 10 秒的最小间隔避免反复调整延迟

#### 相关知识点

| 概念 | 说明 |
|------|------|
| **X-RateLimit-Remaining** | GitHub API 响应头，指示当前 Token 剩余请求数 |
| **动态调速** | 根据外部系统的压力动态调整请求速率，是"自适应限流"的实现 |

---

### 4.4 `middlewares/distributed.py::should_process`

#### 功能

一致性哈希分片工具函数，判断当前 Worker 是否应该处理某个 key。

#### 实现

```python
def should_process(key: str) -> bool:
    worker_id = int(os.environ.get("WORKER_ID", 0))
    total_workers = int(os.environ.get("TOTAL_WORKERS", 1))
    return _hash_belongs_to(key, worker_id, total_workers)

def _hash_belongs_to(key, worker_id, total_workers):
    hash_val = int(hashlib.md5(key.encode()).hexdigest(), 16)
    return hash_val % total_workers == worker_id
```

**知识点：为什么用 MD5？**
- MD5 的哈希分布均匀，适合取模分片
- MD5 速度快，对短字符串（key）计算开销可忽略
- 不需要密码学安全，只需要均匀分布

**知识点：一致性哈希 vs 普通取模**：
```
普通取模: hash(key) % N   (N 为 Worker 数)
  → N 变化时，几乎所有 key 的映射关系都变了

一致性哈希: 将 key 和 Worker 都映射到环形哈希空间
  → N 变化时，只影响相邻节点的 key

本项目用的是普通取模（简单够用），因为 Worker 数量变化不频繁
```

#### 相关知识点

| 概念 | 说明 |
|------|------|
| **一致性哈希** | 分布式系统中将数据/任务均匀分布到多个节点的方法 |
| **WORKER_ID / TOTAL_WORKERS** | 环境变量，Docker 启动时通过 `-e` 参数注入 |
| **环境变量注入** | Docker Compose 中每个 Worker 的 `WORKER_ID="tree_0"`、`TOTAL_WORKERS=2` |

---

## 5. Utils 层 — TreeMatcher 模糊匹配引擎

### 5.1 `utils/tree_matcher.py`

#### 功能

这是项目最核心的算法模块，解决"API 技能名 → 仓库目录名"的映射问题。

#### 整体架构

```
TreeMatcher.infer_skill_name(path, skill_names, owner, repo_name)
  │
  ├─ Pass 1: _pass1_exact_match — 11 种已知路径模板精确匹配
  ├─ Pass 2: _match_root_skill — 根目录 SKILL.md 处理
  ├─ Pass 3: 深度优先目录名匹配（跳过容器目录）
  ├─ Pass 4: 容器目录内部搜索
  └─ Pass 5: _token_match — 词元级别模糊匹配

fuzzy_match(name, candidates, owner, repo_name)
  ├─ 1. 精确匹配（含连字符/下划线归一化）
  ├─ 2. Owner/Repo 前缀剥离匹配
  ├─ 3. 双向子串匹配
  ├─ 4. 前缀匹配
  ├─ 5. Token Jaccard 匹配（阈值 0.45）
  └─ 6. Levenshtein 编辑距离（阈值 0.65）
```

#### 9 类目录结构

| 类别 | 路径模式 | 示例 |
|------|---------|------|
| A | `skills/{name}/SKILL.md` | 最标准的结构 |
| B | `skills/.curated/{name}/SKILL.md` | OpenAI 策划技能 |
| C | `skills/{category}/{name}/SKILL.md` | 分类嵌套，如 `skills/productivity/note-taker/SKILL.md` |
| D | 仓库根目录 `SKILL.md` | 单技能仓库 |
| E | `skill/{name}/SKILL.md` | skill（单数）目录 |
| F | `templates/skills/{name}/SKILL.md` | 模板目录 |
| G | `.gemini/skills/{name}/SKILL.md` | Gemini 平台技能 |
| H | `.claude/skills/{name}/SKILL.md` | Claude 平台技能 |
| I | `claude-skills/{name}/SKILL.md` | Claude 独立目录 |
| J | `agent-skills/{name}/SKILL.md` | Agent 技能目录 |
| K | `plugins/{name}/SKILL.md` | 插件目录 |

**知识点：为什么需要 9 类？**
- skills.sh 是一个聚合平台，聚合了来自不同生态系统的技能
- Claude、Gemini、OpenAI 各有自己的目录结构约定
- 即使同一生态内（Claude），不同的仓库作者也有不同的组织方式

#### 5 轮匹配策略详解

**Pass 1：精确路径模板匹配**：

```python
PATTERN_TEMPLATES = [
    "skills/{}/SKILL.md",
    "skill/{}/SKILL.md",
    "skills/.curated/{}/SKILL.md",
    ".gemini/skills/{}/SKILL.md",
    ".claude/skills/{}/SKILL.md",
    "claude-skills/{}/SKILL.md",
    "agent-skills/{}/SKILL.md",
    "plugins/{}/SKILL.md",
    "templates/skills/{}/SKILL.md",
    "skills/{}/SKILL.md",        # 分类嵌套的兜底
]
```

对每个技能名，将模板中的 `{}` 替换为原始名和归一化名，与 Tree API 中的 path 精确匹配。

**Pass 2：根目录 SKILL.md 匹配**：

```python
def _match_root_skill(self, skill_names, owner, repo_name):
    if len(skill_names) == 1:
        return skill_names[0]  # 单技能仓库，直接返回
    # 多技能仓库：用 repo_name 与技能名模糊匹配
    return self.fuzzy_match(repo_name, skill_names, owner, repo_name)
```

**Pass 3-5：模糊匹配降级**：

当精确匹配失败时，使用 `fuzzy_match()` 进行 6 层模糊匹配：

```python
def fuzzy_match(self, name, candidates, owner, repo_name):
    # 第 1 层：精确匹配（含规范化）
    for c in candidates:
        if c == name or normalize(c) == normalize(name):
            return (c, 100)

    # 第 2 层：剥离 Owner/Repo 前缀
    # "azure-skill-find" → 剥离 "azure-" → "skill-find"
    for prefix in [f"{owner}-", f"{owner}_", f"{repo_name}-", ...]:
        stripped = re.sub(f"^{re.escape(prefix)}", "", name, flags=re.I)
        if stripped and stripped != name:
            result = self.fuzzy_match(stripped, candidates, owner, repo_name)
            if result:
                return result

    # 第 3 层：双向子串匹配
    for c in candidates:
        if len(name) >= 3 and len(c) >= 3:
            ratio = len(os.path.commonprefix([name, c])) / max(len(name), len(c))
            if ratio >= 0.4:
                return (c, 90 - int(ratio * 10))

    # 第 4 层：前缀匹配（同上，ratio >= 0.3）

    # 第 5 层：Token Jaccard 匹配
    score = calc_token_overlap_score(set(name_tokens), set(candidate_tokens))
    if score >= 0.45:
        return (c, int(score * 100))

    # 第 6 层：Levenshtein 编辑距离
    dist = levenshtein(lower_name, lower_c)
    max_len = max(len(name), len(c))
    if max_len > 0 and (1 - dist / max_len) >= 0.65:
        return (c, int((1 - dist / max_len) * 100))

    return None
```

**知识点：什么是 Jaccard 相似度？**

```
"my-awesome-skill" 的 tokens = {"my", "awesome", "skill"}
"my-cool-skill" 的 tokens = {"my", "cool", "skill"}

Jaccard = |{"my", "skill"}| / |{"my", "awesome", "skill", "cool"}|
        = 2 / 4 = 0.5

加权 Jaccard = 0.4 × Jaccard + 0.6 × 覆盖率
覆盖率 = 交集长度 / 全集长度
```

**知识点：什么是 Levenshtein 距离？**

将字符串 A 变成字符串 B 需要的最少编辑次数（插入、删除、替换）：
```
"kitten" → "sitting"
  k→s (替换)     = 1
  e→i (替换)     = 1
  加 g (插入)    = 1
  Levenshtein = 3
  相似度 = 1 - 3/7 ≈ 0.57
```

#### CONTAINER_DIRS 绕过

```python
CONTAINER_DIRS = frozenset({
    "skills", ".curated", "templates", "examples", "docs",
    "node_modules", "dist", "build", ".github", ".vscode",
    "__pycache__", "assets", "images", ...
})
```

这些目录名在 Pass 3 中被跳过，因为它们不应该被视为技能目录名。

**知识点：为什么需要跳过？** 因为 Tree API 返回仓库的全部文件路径，其中包含大量与技能无关的通用目录。如果不跳过，Pass 3 可能会将 `examples/` 匹配为技能名。

#### 相关知识点

| 概念 | 说明 |
|------|------|
| **Jaccard 相似度** | 衡量两个集合重叠程度的指标：交集大小 / 并集大小 |
| **Levenshtein 距离** | 字符串编辑距离，衡量两个字符串的相似程度 |
| **Frozenset** | Python 不可变集合，可以用作常量 |
| **多策略降级** | 先用精确匹配，逐步降级到模糊匹配，保证最大召回率 |

---

## 6. Scripts 层 — 辅助脚本与编排

### 6.1 `scripts/tunnel.sh` — SSH 隧道管理

**功能**：管理本地到远程 Linux 开发机的 SSH 隧道，包括 Redis RemoteForward 和 Prometheus LocalForward。

```bash
bash scripts/tunnel.sh start     # 启动双隧道（后台运行，自动重连）
bash scripts/tunnel.sh stop      # 停止隧道
bash scripts/tunnel.sh status    # 查看状态
bash scripts/tunnel.sh restart   # 重启
```

**知识点：独立隧道进程**：

两个独立的后台 SSH 进程，互不影响：
- **Redis 隧道**（`RemoteForward 6379 localhost:6379`）：远程机器通过 localhost:6379 连接本地 Redis
- **Prometheus 隧道**（`LocalForward 0.0.0.0:22222 localhost:9100`）：本地通过 :22222 访问远程机器的 Prometheus 指标

每个隧道有自动重连机制（`while true; ssh -N ... ; sleep 5`），连接断开后自动重连。

**知识点：MSYS_NO_PATHCONV 环境变量**：
- Git Bash 自动将 Unix 风格路径（如 `/root/dataGet_output`）转换为 Windows 路径（`C:/Program Files/Git/root/...`）
- 启动涉及 SSH 远程路径的命令时需加 `MSYS_NO_PATHCONV=1` 前缀禁用此转换
- 在 `tunnel.sh` 和 watcher 中均已通过环境变量处理

### 6.2 `scripts/run_worker.sh` — Docker 入口

**功能**：根据 `SCRAPY_ROLE` 环境变量选择要运行的爬虫。

```bash
case "$ROLE" in
    discovery)
        exec scrapy crawl skills_discovery -s LOG_FILE=/dev/stdout -s LOG_LEVEL=INFO
        ;;
    tree)
        exec scrapy crawl skills_tree ...
        ;;
    download)
        exec scrapy crawl skills_download ...
        ;;
esac
```

**知识点：`WORKER_ID` 自动生成**：
```bash
if [ -z "$WORKER_ID" ] || echo "$WORKER_ID" | grep -q '{{'; then
    WORKER_ID="worker-$(hostname 2>/dev/null || echo $$)"
fi
```
- Docker Swarm 模板语法 `{{...}}` 未解析时表示变量无效
- 用 hostname 或者 PID 作为 fallback 保证唯一性

### 6.3 `scripts/run_remote_phase3.sh` — 远程 Phase 3 执行

**功能**：在远程 Linux 开发机上执行 Phase 3 (skills_download)。

```bash
# 基本使用（SSH 登录远程后执行）
bash scripts/run_remote_phase3.sh --workers 8 --max-idle 600

# 或通过 SSH 一键执行
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh --workers 8 --max-idle 600"
```

**环境变量**：
- `SKILLS_OUTPUT_ROOT`：输出目录（默认 `/root/dataGet_output`）
- `REDIS_URL`：Redis 连接地址（默认 `redis://localhost:6379/0`，通过 SSH 隧道访问本地）

**知识点：远程 Phase 3 的依赖条件**：
1. SSH config 中配置了 `linux-dev` Host（含 RemoteForward 6379）
2. SSH 隧道已启动（`tunnel.sh start`），确保远程可连接本地 Redis
3. 远程机器已同步项目代码并安装 Python 依赖
4. `.env` 文件中的 GITHUB_TOKENS 已同步到远程

### 6.4 `scripts/seed_redis.py` — Redis 种子注入

**功能**：向 Redis 队列中注入起始数据。

**四种模式**：

| 模式 | 作用 |
|------|------|
| `--mode discovery` | 向 `skills_discovery:start_urls` 注入 49 个 API URL |
| `--mode tree` | 从 metadata.csv 构建 Tree 任务，注入 `skills_tree:tasks` |
| `--mode download` | 从 metadata.csv 构建下载任务，注入 `skills_download:tasks` |
| `--mode all` | 以上全部 |
| `--mode clear` | 清除所有 dataGet 相关的 Redis key |

**知识点：从 metadata.csv 构建 Tree 任务的逻辑**：
```python
def _build_tree_tasks_from_metadata(metadata_csv):
    repo_groups = {}
    for row in reader:
        repo_key = f"{owner}/{repo}"
        if repo_key not in repo_groups:
            repo_groups[repo_key] = {"owner": owner, "repo": repo, "skills": []}
        repo_groups[repo_key]["skills"].append({"skill_name": name, "source": source})
    # 每个仓库一个任务（包含所有技能）
    return json.dumps(task)
```
与 Phase 1 的缓冲逻辑相同：按仓库聚合，避免任务碎片化。

### 6.5 `scripts/run_incremental_watcher.py` — 增量监控编排

**功能**：Phase 4 的持续循环编排器。

**工作流**：

```
while True:
    1. 尝试获取 Redis 分布式锁（SET NX EX 1800）
    2. Phase 4a: scrapy crawl skills_incremental
    3. 检查 skills_tree:tasks 队列大小
    4. 如果有新任务：
       a. Phase 2: scrapy crawl skills_tree
       b. 等待 Phase 2 完成
       c. Phase 3: scrapy crawl skills_download
       d. 等待 Phase 3 队列清空（最多 30 分钟）
    5. 释放锁
    6. 睡眠默认 1800 秒（30 分钟）
```

**知识点：Redis 分布式锁**：
```python
lock_acquired = self._redis.set(
    "incremental_watcher:running",
    worker_id,
    nx=True,    # 只在 key 不存在时设置
    ex=1800,    # 自动过期（防止锁不释放）
)
```
- 防止多个 watcher 实例同时运行
- `nx=True` 相当于 `SETNX` 命令
- `ex=1800` 是"租约时间"，如果进程崩溃，锁会自动释放

**知识点：子进程管理**：
```python
def _run_command(self, cmd):
    process = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    for line in process.stdout:
        self.logger.info(line.strip())
    return process.wait()
```
- 用 `subprocess.Popen` 而非 `subprocess.run` 以实时获取输出
- `text=True` 以文本模式而非字节模式读取输出

### 6.6 `scripts/run_phase3_remote.sh` — Phase 3 一键编排

**功能**：Windows 端一键完成 Phase 3 全流程（启动隧道 → 远程执行 → 回传输出）。

```bash
# 全自动流程
bash scripts/run_phase3_remote.sh

# 仅回传输出（跳过隧道和执行）
bash scripts/run_phase3_remote.sh --sync-only

# 快速测试（限制技能数）
bash scripts/run_phase3_remote.sh --quick-test
```

**知识点：三合一编排**：
1. 检查并启动 SSH 隧道（Redis RemoteForward）
2. SSH 到远程执行 `run_remote_phase3.sh`
3. 等待远程 Phase 3 完成后，通过 scp 回传输出到本地 `Local_Agent_Skills_Dataset/`

**知识点：Prometheus 文件服务发现 (file_sd_configs)**：
- `sd_updater` 容器监听 Docker socket，发现新 Worker 容器
- 将 Worker IP 写入 `sd_targets/workers.json`
- Prometheus 每 5 秒读取该文件发现新 Worker

### 6.5 `scripts/merge_output.py` — 数据归并

**功能**：合并分布式 Worker 产生的 CSV 分片。

```python
def dedup_rows(all_rows):
    seen = {}
    for row in all_rows:
        key = row["Skill Name"]
        if key not in seen or int(row["All Time Installs"] or 0) > int(seen[key]["All Time Installs"] or 0):
            seen[key] = row
    return list(seen.values())
```

**知识点：为什么需要归并？**
- 分布式模式下每个 Worker 写入自己的 `metadata_{worker_id}.csv`
- 不同 Worker 可能处理了重叠的仓库（因 BLPOP 竞争）
- 归并时以安装量最高的记录为准

### 6.6 `scripts/check_token.py` — Token 余额查询

**功能**：查询 GitHub Token 的 API 配额使用情况。

```
$ python scripts/check_token.py
  core 剩余: 4982 / 5000 (耗尽 21:32)
search 剩余: 30 / 30
```

#### 相关知识点

| 概念 | 说明 |
|------|------|
| **subprocess.Popen** | Python 的进程管理，支持实时读取输出、等待完成 |
| **Redis NX 锁** | `SET key value NX EX ttl` 是分布式锁的标准实现 |
| **Seed 注入** | 在爬虫启动前向队列填充初始数据，Phases 1 的种子是 API URL |
| **profile (Docker Compose)** | 控制哪些服务在哪些场景下启动，基础设施（无需 profile）、Worker（full profile） |

---

## 7. 基础设施层 — Docker + 监控

### 7.1 `docker-compose.yml` — 服务编排

#### 服务清单

| 服务 | 镜像 | 端口 | 作用 |
|------|------|------|------|
| redis | redis:7-alpine | 6379 | 队列 + 状态存储 |
| prometheus | prom/prometheus | 9090 | 指标采集 |
| sd_updater | python:3.11-alpine | - | Docker 容器发现，维护 Prometheus targets |
| grafana | grafana/grafana | 3000 | 可视化面板 |
| minio | minio/minio | 9000/9001 | S3 对象存储 |
| scheduler | Dockerfile.scheduler | - | 一次性种子注入 |
| discovery | Dockerfile.worker | 9100 | Phase 1 |
| tree | Dockerfile.worker | 9100 | Phase 2（可扩展） |
| download | Dockerfile.worker | 9100 | Phase 3（可扩展） |
| merge | Dockerfile.merge | - | 数据归并 |

#### 知识点：Docker Compose Profiles

```yaml
services:
  discovery:
    profiles: ["full"]    # 只在 --profile full 时启动
  redis:
    # 没有 profiles → 始终启动
```

基础设施（Redis/Prometheus/Grafana/MinIO）没有 profile 限制，`docker compose up -d` 就启动。
爬虫 Worker 在 `full` profile 下，用 `docker compose --profile full up` 启动。

#### 知识点：水平扩展

```yaml
services:
  tree:
    build:
      context: .
      dockerfile: Dockerfile.worker
    environment:
      - SCRAPY_ROLE=tree
```

```bash
docker compose up -d --scale tree=4 tree
```
- Docker Compose 会启动 4 个 tree 容器实例
- 每个实例共享同样的镜像和命令
- 通过 `-e WORKER_ID=tree_0` 等环境变量区分

### 7.2 Prometheus 配置

**抓取配置**：

```yaml
scrape_configs:
  - job_name: 'scrapy_workers'
    file_sd_configs:
      - files:
          - '/etc/prometheus/targets/*.json'
        refresh_interval: 5s
```

**知识点：file_sd_configs vs dns_sd_configs**：
- `dns_sd_configs` 依赖 DNS 的 SRV 记录，Docker Compose 不支持
- `file_sd_configs` 读取 JSON 文件，文件由 `sd_updater` 容器或 `update_prometheus_targets.py` 维护

**保留时间**：
```yaml
command:
  - '--storage.tsdb.retention.time=30d'
```
Prometheus 默认保留 15 天，这里设为 30 天。

### 7.3 Grafana 自动配置

**数据源自动配置** (`prometheus.yml`)：
```yaml
datasources:
  - name: Prometheus
    type: prometheus
    url: http://prometheus:9090
```
- Grafana 启动时自动创建 Prometheus 数据源
- Docker 内部 DNS 解析 `prometheus` 到 Prometheus 容器 IP

**Dashboard 自动配置** (`dashboard.yml`)：
```yaml
apiVersion: 1
providers:
  - name: 'default'
    folder: 'Crawler Monitors'
    options:
      path: /etc/grafana/provisioning/dashboards
```
- `crawler-dashboard.json` 自动加载到 Grafana
- 包含 17 个面板：爬取速率、Item 产出、错误率、队列深度、Worker 在线数、GitHub API 配额、下载进度等

### 7.4 Dockerfile 体系

**Dockerfile.worker** — 三层构建：

```dockerfile
FROM python:3.10-slim
RUN apt-get update && apt-get install -y git ca-certificates
COPY requirements.txt .
RUN pip install -r requirements.txt scrapy-redis prometheus-client boto3
COPY spiders/ pipelines/ middlewares/ utils/ settings.py ./
CMD ["./scripts/run_worker.sh"]
```

**知识点：为什么用 slim 版本？**
- `python:3.10-slim` 约 120MB，完整版本约 900MB
- 爬虫环境不需要编译工具、GUI 库等
- 只额外安装 git（Phase 3 需要）和 ca-certificates（HTTPS 需要）

**知识点：items.py 缺失的问题**：
```dockerfile
COPY items.py .
```
`items.py` 在 Dockerfile 中被引用但文件不存在。如果之前构建过且有缓存层不影响，但首次构建或 `--build` 时会失败。

#### 相关知识点

| 概念 | 说明 |
|------|------|
| **Docker Compose** | 多容器应用编排工具，用 YAML 定义服务、网络、卷 |
| **profile** | Docker Compose 的可选服务开关，控制哪些服务启动 |
| **docker compose scale** | 水平扩展命令，启动指定数量的服务副本 |
| **file_sd_configs** | Prometheus 基于文件的服务发现，适用于动态 IP 环境 |
| **Prometheus provisioning** | Grafana 的自动配置机制，免手动操作 |

---

## 8. 配置层 — Settings + Config

### 8.1 `settings.py` — Scrapy 配置详解

**编码修复**：

```python
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
```

**知识点**：Windows 终端默认 GBK 编码，Python 在 `print()` Unicode 字符时抛出 `UnicodeEncodeError`。`reconfigure(encoding="utf-8")` 将 stdout 编码改为 UTF-8。

**asyncio 事件循环**：

```python
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
```

**知识点**：Python 3.8+ 的 Windows 上，`ProactorEventLoop` 是默认的 asyncio 事件循环，但它与 Twisted（Scrapy 底层框架）不兼容。需要改为 `SelectorEventLoopPolicy`。

**.env 自动加载**：

```python
_env_path = Path(__file__).parent / ".env"
if _env_path.exists():
    with open(_env_path) as _f:
        for _line in _f:
            if _line and not _line.startswith("#") and "=" in _line:
                _key, _val = _line.split("=", 1)
                os.environ.setdefault(_key, _val.strip().strip("\"'"))
```

**知识点**：Scrapy 不提供内置的 .env 支持，手动解析。注意 `os.environ.setdefault()` 只设置尚未设置的环境变量，避免覆盖已有的。

**Scrapy-Redis 调度器**：

```python
if os.environ.get("SCRAPY_DISTRIBUTED") == "1":
    SCHEDULER = "scrapy_redis.scheduler.Scheduler"
    DUPEFILTER_CLASS = "scrapy_redis.dupefilter.RFPDupeFilter"
```

**知识点**：`SCRAPY_DISTRIBUTED=1` 启用 scrapy-redis 调度器，爬虫的请求队列和去重过滤器移到 Redis 中，多个 Worker 可以协同工作。但这与 BLPOP 生成器冲突，所以 Phase 2/3 不能启用。

### 8.2 `config/config.yaml`

```yaml
project:
  name: "dataGet"
crawl:
  default_delay: 1.0
  retry_times: 3
  timeout: 30
```

**知识点**：这个 YAML 文件在最新版本中**基本未被使用**，配置已经迁移到 `settings.py` 和环境变量。保留作为向后兼容的参考。

#### 相关知识点

| 概念 | 说明 |
|------|------|
| **Scrapy Settings** | 框架级配置，通过 `-s KEY=VALUE` CLI 参数、`custom_settings` 类属性、或 `settings.py` 设置 |
| **环境变量** | 跨语言、跨平台的配置方式，适用于容器化部署 |
| **.env 文件** | 本地开发环境变量文件，不提交到 git |

---

## 9. 测试层

### 9.1 `tests/test_spider.py`

**功能**：测试 RSC（React Server Components）负载提取逻辑和 Pipeline 输出格式。

**RSC 负载提取**：

```python
def extract_initial_skills_from_html(html):
    # 匹配 self.__next_f.push("...") 格式的 RSC 负载
    pattern = r'self\.__next_f\.push\(\[.*?"(.*)",\s*"\]\)'
    matches = re.findall(pattern, html)

    # 在每个负载中搜索 initialSkills JSON 数组
    for payload in matches:
        idx = payload.find('"initialSkills"')
        if idx == -1:
            continue

        # 用括号深度计数找到 JSON 数组的结束位置
        start = payload.find("[", idx)
        if start == -1:
            continue

        depth = 0
        for i in range(start, len(payload)):
            if payload[i] in "[{":
                depth += 1
            elif payload[i] in "]}":
                depth -= 1
                if depth == 0:
                    ...
```

**知识点：什么是 RSC？**
- Next.js 的 React Server Components 将组件渲染为特殊格式的负载（payload）
- skills.sh 使用 Next.js，技能数据嵌在 HTML 的 `self.__next_f.push()` 调用中
- 与传统的 JSON API 不同，RSC payload 需要手动解析
- 旧版爬虫使用这个逻辑，当前版本已切换到 skills.sh 的 JSON API

**知识点：括号深度计数**：
```python
depth = 0
for i in range(start, len(payload)):
    if payload[i] in "[{": depth += 1
    if payload[i] in "]}": depth -= 1
    if depth == 0: break  # 找到匹配的闭合]
```
- 手动遍历字符，遇到 `[` 或 `{` 增加深度，遇到 `]` 或 `}` 减少深度
- 当深度回到 0 时，找到了与外层 `[` 匹配的 `]`
- 这是不依赖 JSON 解析器的情况下提取 JSON 数组的常用方法

---

## 10. 知识点速查

### 10.1 Scrapy 框架核心

| 概念 | 一句话 | 本项目用法 |
|------|--------|-----------|
| **Spider** | 定义如何爬取和解析的类 | 4 个 Spider 各司其职 |
| **Request** | 封装一个 HTTP 请求 | 调用 API、Tree API |
| **Response** | 封装 HTTP 响应 | 解析 JSON、检查状态码 |
| **Item** | 结构化数据 | dict + `_type` 字段分类 |
| **Pipeline** | 处理 Item 的组件链 | CSV 生成、进度上报 |
| **Middleware** | 拦截请求/响应 | 指标采集、队列监控、限流 |
| **Downloader** | 执行 HTTP 请求的引擎 | Scrapy 内置 |
| **Engine** | 协调各组件的核心 | Scrapy 内置 |
| **Signal** | 生命周期事件 | spider_opened/closed |

### 10.2 Redis 数据结构

| 结构 | 特性 | 项目用途 |
|------|------|---------|
| **List** | 有序、可重复、FIFO | 任务队列（LPUSH + BLPOP） |
| **Set** | 无序、不可重复 | 去重（SADD）、活跃 Worker |
| **String** | 键值对 | 心跳（SETEX）、分布式锁（NX） |

### 10.3 分布式系统概念

| 概念 | 本项目实现 |
|------|-----------|
| **消息队列** | Redis List + BLPOP |
| **去重** | SADD 原子检查 |
| **心跳检测** | SETEX + SCARD 定期检查 |
| **分布式锁** | SET NX EX（Redis） |
| **一致性哈希** | MD5 % WORKER_COUNT |
| **动态调速** | GitHubQuotaAwareMiddleware |
| **服务发现** | Prometheus file_sd_configs |
| **共享存储** | MinIO / Docker shared_data 卷 |

### 10.4 Git 操作

| 操作 | 命令 | 作用 |
|------|------|------|
| 分支预检 | `git ls-remote --heads` | 检查分支是否存在，避免 clone 挂起 |
| 浅克隆 | `git clone --depth 1` | 只下载最新的文件，不下载历史 |
| 稀疏检出 | `git clone --sparse` | 只下载仓库的目录结构，不下载文件 |
| 部分克隆 | `--filter=blob:none` | 不下载文件内容，按需拉取 |
| 稀疏设置 | `git sparse-checkout set` | 指定只下载哪些目录 |

### 10.5 Python 编程技巧

| 技巧 | 代码示例 | 说明 |
|------|---------|------|
| 生成器 | `yield item` / `yield Request` | Scrapy 的核心模式 |
| 类方法 | `@classmethod` + `from_crawler(crawler)` | 从 Crawler 工厂创建实例 |
| 线程池 | `ThreadPoolExecutor(max_workers=4)` | 并行执行 git clone |
| 守护线程 | `threading.Thread(daemon=True)` | 后台指标服务器 |
| 环境变量 | `os.environ.get("KEY", default)` | 跨平台配置 |
| 路径处理 | `Path(__file__).parent` | 获取项目根目录 |
| 信号连接 | `crawler.signals.connect(fn, signal=...)` | 生命周期回调 |

---

> 本文档由 AI 辅助生成，覆盖了项目全部核心部件的功能与实现。
> 结合 `docs/beginners_guide.md`（初学者入门）和 `CLAUDE.md`（快速参考）阅读效果更佳。
