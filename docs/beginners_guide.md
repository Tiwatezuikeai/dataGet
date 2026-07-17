# dataGet 项目初学者指南

> 面向 Python 爬虫初学者的知识点总结，涵盖 Scrapy 框架、分布式爬虫、GitHub API 集成等核心概念。
> ✅ = 基础知识 | ⭐ = 重点 | 🔥 = 难点

---

## 目录

1. [项目整体认知](#1-项目整体认知)
2. [Python 基础要求](#2-python-基础要求)
3. [Scrapy 框架核心概念](#3-scrapy-框架核心概念)
4. [爬虫生命周期与中间件](#4-爬虫生命周期与中间件)
5. [Pipeline 数据处理](#5-pipeline-数据处理)
6. [Redis 与分布式队列](#6-redis-与分布式队列)
7. [GitHub API 集成](#7-github-api-集成)
8. [TreeMatcher 模糊匹配引擎](#8-treematcher-模糊匹配引擎)
9. [Docker 与容器化部署](#9-docker-与容器化部署)
10. [Prometheus + Grafana 监控](#10-prometheus--grafana-监控)
11. [Windows 兼容性注意事项](#11-windows-兼容性注意事项)
12. [常见问题与调试技巧](#12-常见问题与调试技巧)

---

## 1. 项目整体认知

### 1.1 项目要做什么？ ⭐

dataGet 是一个从 [skills.sh](https://skills.sh) 平台批量抓取 **AI Agent 技能** 的爬虫项目。它的核心流程是：

```
skills.sh 网站（展示所有 AI 技能）
    ↓  Phase 1：爬取 API 获取技能列表
GitHub 仓库（技能实际存储位置）
    ↓  Phase 2：Tree API 找到技能文件路径
本地磁盘（下载到本地）
    ↓  Phase 3：git sparse checkout 下载技能文件夹
增量监控（持续检测新技能）
    ↓  Phase 4：定期对比 API，发现新增技能
```

### 1.2 为什么需要四个阶段？

每个阶段解决一个特定问题，这是初学者容易困惑的地方：

| 阶段 | 爬虫名 | 输入 | 输出 | 为什么需要 |
|------|--------|------|------|-----------|
| Phase 1 | `skills_discovery` | skills.sh API 49 页 | `skills_tree:tasks` 队列 | 获取所有技能名称及其所属 GitHub 仓库 |
| Phase 2 | `skills_tree` | 仓库任务 | `skills_download:tasks` 队列 | 扫描 GitHub 仓库目录树，找到 SKILL.md 的实际路径 |
| Phase 3 | `skills_download` | 下载任务 | `Skills/` 目录 | 用 git 稀疏检出下载技能文件夹 |
| Phase 4 | `skills_incremental` | skills.sh API | 新 `skills_tree:tasks` | 定期检查并下载新增技能 |

**初学者常见问题**：为什么不直接 git clone 整个仓库？
- 某些仓库包含数百个技能（如 `microsoft/azure-skills`），全部下载体积巨大
- 使用 git sparse checkout（稀疏检出）只下载需要的文件夹，节省带宽和磁盘

### 1.3 数据流全貌 🔥

```
skills.sh API (49页, 每页200技能)
    │
    ▼
Phase 1: skills_discovery 爬虫
    │  解析 API JSON → 按仓库分组缓冲
    │  推送 → Redis 队列 `skills_tree:tasks`
    │  同时 → metadata.csv（技能索引）
    ▼
Phase 2: skills_tree 爬虫
    │  BLPOP 消费 `skills_tree:tasks`
    │  调用 GitHub Tree API → 递归扫描仓库目录树
    │  TreeMatcher 9 类模糊匹配 → 找到 SKILL.md 路径
    │  推送 → Redis 队列 `skills_download:tasks`
    ▼
Phase 3: skills_download 爬虫
    │  BLPOP 消费 `skills_download:tasks`
    │  git ls-remote 预检分支 → git sparse checkout
    │  下载到 → `Local_Agent_Skills_Dataset/Skills/{skill_name}/`
    ▼
Phase 4: skills_incremental 爬虫
    │  定期对比 Redis Set `skills:known`
    │  发现新技能 → 推送至 `skills_tree:tasks` → 触发 Phase 2+3
```

---

## 2. Python 基础要求

### 2.1 必需的前置知识 ✅

- **Python 基础语法**：类、继承、装饰器、生成器（yield）
- **HTTP 协议基础**：GET/POST、状态码（200/404/429/500）、请求头
- **JSON 数据处理**：`json.loads()`、字典/列表操作
- **Git 基础**：clone、branch、sparse checkout 概念

### 2.2 需要了解的 Python 概念

| 概念 | 在项目中的使用 |
|------|---------------|
| **生成器 (yield)** | Scrapy 爬虫的核心机制，`start_requests()` 和 `parse()` 都是生成器 |
| **类继承** | 所有爬虫继承 `scrapy.Spider`，中间件继承特定基类 |
| **环境变量** | `os.getenv('GITHUB_TOKEN')` 读取敏感信息 |
| **上下文管理 (with)** | 文件读写、Redis 连接 |
| **异常处理** | try/except 捕获网络错误、解析错误 |

---

## 3. Scrapy 框架核心概念 ⭐

### 3.1 Scrapy 是什么？

Scrapy 是一个 Python 爬虫框架。它处理了爬虫开发中的大量通用问题：

- **请求调度**：自动管理请求队列
- **并发控制**：控制同时发出的请求数量
- **重试机制**：失败自动重试
- **解析管道**：将解析结果传递给 Pipeline
- **中间件系统**：在请求/响应处理链中插入自定义逻辑

### 3.2 Scrapy 架构图

```
                    ┌──────────────┐
                    │   Spiders    │ (你写的爬虫代码)
                    └──────┬───────┘
                           │ 返回 Items / Requests
            ┌──────────────┼──────────────┐
            ▼              ▼              ▼
    ┌────────────┐ ┌────────────┐ ┌────────────┐
    │ Middlewares │ │ Middlewares │ │ Middlewares │ (请求/响应处理)
    └────────────┘ └────────────┘ └────────────┘
            │              │              │
            ▼              ▼              ▼
    ┌────────────┐                   ┌────────────┐
    │ Downloader │ ──── Internet ──→ │  Web       │
    └────────────┘                   └────────────┘
            │
            ▼
    ┌────────────┐
    │  Pipelines │ (数据处理、存储)
    └────────────┘
```

### 3.3 Spider 的基本结构 ✅

```python
import scrapy

class MySpider(scrapy.Spider):
    name = "my_spider"  # 爬虫唯一标识

    # 可选：覆盖全局设置
    custom_settings = {
        "CONCURRENT_REQUESTS": 8,
        "DOWNLOAD_DELAY": 0.5,
    }

    def start_requests(self):
        """入口点：生成初始请求"""
        urls = ["https://api.example.com/page/0"]
        for url in urls:
            yield scrapy.Request(url, callback=self.parse)

    def parse(self, response):
        """处理响应，提取数据"""
        # response.body 是响应内容
        # response.json() 如果是 JSON 响应
        data = response.json()
        for item in data["skills"]:
            yield {"_type": "metadata", "name": item["name"]}
            # yield 字典 → 自动传递给 Pipeline
```

**初学者必知**：
- `yield` 可以返回 `dict`（数据项）或 `scrapy.Request`（新请求）
- `callback` 指定处理响应的函数，默认是 `parse`
- `name` 是爬虫的唯一标识，运行时通过 `scrapy crawl name` 启动

### 3.4 Request 和 Response 详解 ⭐

#### Request 常用参数

```python
yield scrapy.Request(
    url="https://api.github.com/repos/owner/repo/git/trees/main?recursive=1",
    callback=self.parse_tree_response,   # 处理响应的函数
    errback=self.handle_error,           # 错误处理函数
    headers={"Authorization": "token xxx"},  # 自定义请求头
    meta={"repo_key": "owner/repo"},     # 传递额外数据
    priority=100,                        # 优先级（越大越先处理）
    dont_filter=True,                    # 不过滤重复URL
)
```

- **`meta` 参数**：在请求和响应之间传递数据的"背包"，在 `response.meta` 中读取
- **`priority`**：控制请求处理顺序，Phase 2 中 Tree API 请求 priority=100，截断子树探索 priority=75
- **`dont_filter`**：默认 Scrapy 会过滤重复 URL，设置为 True 则跳过

#### Response 常用操作

```python
def parse(self, response):
    # response.url        — 最终 URL（可能经过重定向）
    # response.status     — HTTP 状态码
    # response.body       — 原始字节内容
    # response.text       — 解码后的字符串
    # response.json()     — 解析为 JSON（最常用）
    # response.meta       — 取回 Request 中传递的数据
    # response.headers    — 响应头

    data = response.json()
    self.logger.info(f"Got {len(data)} items from {response.url}")
```

### 3.5 爬虫的运行方式 ⭐

```bash
# 基本运行
scrapy crawl skills_discovery

# 带参数（在爬虫中通过 __init__ 的 kwargs 接收）
scrapy crawl skills_discovery -a max_skills=100

# 设置日志级别
scrapy crawl skills_discovery -s LOG_LEVEL=INFO

# 指定日志文件
scrapy crawl skills_discovery -s LOG_FILE=crawl.log
```

爬虫接收参数的方式：

```python
class SkillsDiscoverySpider(scrapy.Spider):
    name = "skills_discovery"

    def __init__(self, max_skills=None, **kwargs):
        super().__init__(**kwargs)
        self.max_skills = int(max_skills) if max_skills else None
```

---

## 4. 爬虫生命周期与中间件 ⭐

### 4.1 爬虫生命周期

```
spider_opened()  ← 爬虫启动时调用
    │
start_requests() ← 生成初始请求
    │
    ▼  (循环)
Request → Downloader → Response → Parse → Items/Requests
    │                                       │
    │  process_request()                    │  process_response()
    │  (请求发送前)                          │  (收到响应后)
    ▼                                       ▼
Middleware 1 → Middleware 2 → ... → Middleware N
    │
    ▼
spider_closed()  ← 爬虫关闭时调用
```

### 4.2 中间件的分类

Scrapy 中有三种中间件，初学者常常混淆：

| 类型 | 基类 | 作用 | 例子 |
|------|------|------|------|
| **Downloader Middleware** | 无特定基类 | 在请求/响应前后执行 | `PrometheusMetricsMiddleware` |
| **Spider Middleware** | 较少用 | 在 Spider 处理前后执行 | 项目中未使用 |
| **Extension** | `Extension` | 在爬虫生命周期事件触发 | 项目中未使用 |

本项目中的中间件都是 **Downloader Middleware**，通过 `process_request()` 和 `process_response()` 方法拦截请求和响应。

### 4.3 中间件优先级

在 `settings.py` 中通过数字设置优先级：

```python
DOWNLOADER_MIDDLEWARES = {
    "middlewares.metrics_middleware.PrometheusMetricsMiddleware": 100,
    "middlewares.distributed.RedisQueueDepthMiddleware": 200,
    "middlewares.distributed.GitHubQuotaAwareMiddleware": 350,
}
```

**数字越小**，越靠近引擎（越早处理请求，越晚处理响应）：

```
引擎 → MW:100 → MW:200 → MW:350 → Downloader
       (请求流程：100 → 200 → 350)
       (响应流程：350 → 200 → 100 ← 从 Downloader 返回)
```

### 4.4 PrometheusMetricsMiddleware（优先级 100）🔥

```python
class PrometheusMetricsMiddleware:
    def from_crawler(cls, crawler):
        # 从设置中读取端口号
        return cls(port)

    def spider_opened(self, spider):
        # 启动 HTTP 服务，暴露 /metrics 和 /health 端点
        # 设置 WORKER_UP = 1

    def process_response(self, request, response, spider):
        # 每次收到响应：PAGES_SCRAPED 计数器 +1
        # 如果响应头有 X-RateLimit-Remaining：更新 RATE_LIMIT_REMAINING

    def spider_closed(self, spider):
        # 设置 WORKER_UP = 0，关闭 HTTP 服务
```

**初学者注意**：这个中间件在每个 Worker 上启动一个独立的 HTTP 服务器（默认 9100 端口），让 Prometheus 可以拉取指标。这是"拉模式"监控的典型实现。

### 4.5 GitHubQuotaAwareMiddleware（优先级 350）🔥

这个中间件动态调整爬虫速度，保护 GitHub API 配额不过度消耗：

```python
# 四个阈值，剩余配额越低，延迟越大
quota_remaining / quota_limit:
  > 50%  → 不调整（默认 0.5s 延迟）
  > 25%  → 1s 延迟
  > 10%  → 3s 延迟
  > 5%   → 8s 延迟
  ≤ 5%   → 15s 延迟（严重保护模式）
```

**为什么需要这个？** GitHub 未认证 API 每小时仅 60 次请求，认证后 5000 次。如果不控制速度，几分钟就会用完配额。

---

## 5. Pipeline 数据处理 ⭐

### 5.1 Pipeline 的作用

Pipeline 是 Scrapy 中处理**爬取结果**的组件。爬虫 yield 的每个 dict 都会依次经过所有 Pipeline。

### 5.2 SkillsCsvPipeline 🔥

```python
class SkillsCsvPipeline:
    def process_item(self, item, spider):
        # 1. 只处理 _type == "metadata" 的 item
        # 2. 按 (source_repository, skill_name) 去重
        # 3. 收集到 self.rows 列表中

    def close_spider(self, spider):
        # 1. 按安装量降序排序
        # 2. 写入 metadata.csv（UTF-8 BOM 编码）
```

**初学者关键点**：
- `process_item` 返回 item 继续传递，或 `DropItem()` 丢弃
- `close_spider` 在爬虫结束时自动调用，用于做汇总工作
- CSV 编码用 `UTF-8 BOM`（`\ufeff`），否则 Excel 打开中文会乱码

### 5.3 如何在爬虫中访问 Pipeline？

```python
# Pipeline 中的特殊模式：从 crawler 注册自己
class SkillsDownloadProgressPipeline:
    def from_crawler(cls, crawler):
        pipeline = cls()
        crawler.signals.connect(pipeline.spider_opened, signal=signals.spider_opened)
        return pipeline

# 爬虫中访问
self._download_progress_pipeline.record(repo_key, ok=1, fail=0, skip=0)
```

---

## 6. Redis 与分布式队列 🔥

### 6.1 为什么需要 Redis？

Phase 1、2、3 是**异步解耦**的，通过 Redis 队列通信：

```
Phase 1 (生产者)  →  Redis Queue  →  Phase 2 (消费者/生产者)  →  Redis Queue  →  Phase 3 (消费者)
skills_discovery           skills_tree       skills_tree              skills_download    skills_download
                     :tasks            :tasks
```

好处：
- 三阶段可以独立启停、独立扩缩容
- 单个阶段失败不影响其他阶段
- 可以并行多个 Worker 消费同一个队列

### 6.2 Redis 数据结构在项目中的使用 ✅

| 数据结构 | 用途 | Key 示例 |
|---------|------|---------|
| **List** | 任务队列 | `skills_tree:tasks` |
| **Set** | 去重 / 处理中标记 | `skills_tree:processing` |
| **String** | 计数器 / 锁 | `incremental:lock` |

### 6.3 BLPOP 消费模式 ⭐

这是 Phase 2 和 Phase 3 的核心模式：

```python
def start_requests(self):
    while True:
        # BLPOP：阻塞式弹出，队列为空时等待（不占用CPU）
        # 支持多个 Worker 争抢同一个队列
        result = redis_client.blpop("skills_tree:tasks", timeout=30)
        if result is None:
            break  # 超时无数据，结束

        _, task_json = result
        task = json.loads(task_json)

        # SADD 检查是否已被其他 Worker 处理
        if not redis_client.sadd("skills_tree:processing", task_id):
            continue  # 已被其他 Worker 处理，跳过

        yield scrapy.Request(tree_url, ...)
```

**为什么用 BLPOP 而不是 LPOP？** `BLPOP` 是阻塞操作，队列为空时挂起等待而不是轮询，避免 CPU 空转。`timeout=30` 表示最多等 30 秒，超时后返回 None 让爬虫可以结束。

### 6.4 SADD 处理中集合 ⭐

为什么需要 `skills_tree:processing` Set？

```
场景：两个 Worker 同时 BLPOP 到同一个任务
Worker A: BLPOP → 拿到任务 ✅
Worker B: BLPOP → 也拿到任务 ✅（因为 Redis List 不是原子分配）
```

解决：BLPOP 后立即 `SADD` 检查，已存在的说明被其他 Worker 处理了。

### 6.5 一致性哈希分片 🔥

在分布式模式下，用 `should_process(key)` 函数判断当前 Worker 是否应该处理某个任务：

```python
def should_process(key):
    worker_id = int(os.getenv("WORKER_ID", 0))
    total_workers = int(os.getenv("TOTAL_WORKERS", 1))
    # MD5 哈希取模
    hash_val = int(hashlib.md5(key.encode()).hexdigest(), 16)
    return hash_val % total_workers == worker_id
```

这确保同一 key 总是被同一个 Worker 处理，避免重复工作。

---

## 7. GitHub API 集成 ⭐

### 7.1 API 认证

```bash
# 设置 GitHub Token（不设置则每小时仅 60 次请求）
export GITHUB_TOKEN=ghp_xxxxx
```

Token 优先级：
1. 环境变量 `GITHUB_TOKEN`
2. `.env` 文件

### 7.2 Tree API 🔥

这是 Phase 2 的核心 API，用于获取仓库的完整目录树：

```
GET https://api.github.com/repos/{owner}/{repo}/git/trees/{branch}?recursive=1
```

返回结构：
```json
{
  "sha": "abc123",
  "tree": [
    {"path": "skills/my-skill/SKILL.md", "type": "blob", "mode": "100644"},
    {"path": "skills/my-skill/instructions.md", "type": "blob"},
    {"path": "skills/another-skill/SKILL.md", "type": "blob"},
    {"path": "README.md", "type": "blob"}
  ],
  "truncated": false
}
```

**关键注意点**：
- `truncated: true` 表示树太大被截断，需要额外请求子树
- 仓库可能有几万文件，递归 Tree API 是最快的方式
- 不同仓库使用不同默认分支（main/master）

### 7.3 API 限流处理

GitHub 认证后每小时 5000 次请求。本项目用两种方式应对：

1. **配额感知中间件**：动态调速，配额低时放慢速度
2. **多 URL 重试**：先用 Token 请求，失败后用无认证请求

```python
# 在爬虫中看到的 retry 模式
def _make_tree_request(self, task):
    headers = {"Authorization": f"token {self.github_token}"} if self.github_token else {}
    yield scrapy.Request(url, headers=headers, callback=self.parse_tree_response)
```

### 7.4 git ls-remote 预检分支

Phase 3 中，在 git clone 之前先用 `git ls-remote` 检查分支是否存在：

```bash
git ls-remote --heads https://github.com/owner/repo.git main
```

如果分支不存在，就不执行 clone，避免 git 命令挂起 60 秒。

---

## 8. TreeMatcher 模糊匹配引擎 🔥

### 8.1 为什么需要模糊匹配？

**核心问题**：skills.sh API 中的技能名与 GitHub 仓库中的目录名**不一定一致**。

例如：
- API 中技能名是 `"My Awesome Skill"`，但目录是 `my-awesome-skill`
- API 中技能名是 `"Azure-Skill-Find-Things"`，但目录在 `skills/find-things/`
- API 中技能名是 `"plugin/skill-name"`，但目录是 `plugins/skill-name/SKILL.md`

约 **27%** 的技能名与目录名不一致，需要模糊匹配。

### 8.2 九类目录结构

TreeMatcher 支持 9 类仓库目录结构（A-K 类）：

| 类别 | 路径模式 | 示例 |
|------|---------|------|
| A | `skills/{name}/SKILL.md` | `skills/my-skill/SKILL.md` |
| B | `skills/.curated/{name}/SKILL.md` | OpenAI 精选技能 |
| C | `skills/{category}/{name}/SKILL.md` | `skills/productivity/note-taker/SKILL.md` |
| D | 仓库根目录 `SKILL.md` | 单技能仓库 |
| E | `skill/{name}/SKILL.md` | 单数形式 |
| F | `templates/skills/{name}/SKILL.md` | 模板目录 |
| G | `.gemini/skills/{name}/SKILL.md` | Gemini 平台 |
| H | `.claude/skills/{name}/SKILL.md` | Claude 平台 |
| I | `claude-skills/{name}/SKILL.md` | Claude 独立目录 |
| J | `agent-skills/{name}/SKILL.md` | Agent 技能目录 |
| K | `plugins/{name}/SKILL.md` | 插件目录 |

### 8.3 五轮匹配策略（Pass）🔥

`infer_skill_name()` 方法依次执行 5 轮匹配：

```
Pass 1: 精确路径模板匹配
   ├── 遍历 11 种路径模板
   └── 匹配成功 → 立即返回

Pass 2: 根目录 SKILL.md 匹配
   ├── 仓库只有一个 SKILL.md
   └── 匹配仓库名/owner名

Pass 3: 深度优先目录名匹配
   ├── 从路径末尾向前遍历目录
   ├── 跳过容器目录 (node_modules, dist 等)
   └── 跳过点目录 (.github, .vscode 等)

Pass 4: 容器目录内部搜索
   └── 在 build/ 等目录内查找

Pass 5: 词元级别匹配
   ├── 使用 Token Jaccard 相似度
   └── 最低阈值 0.45
```

### 8.4 六层模糊匹配（fuzzy_match）

当精确匹配失败时，`fuzzy_match()` 使用六层策略：

1. **精确匹配**（含连字符/下划线归一化）
2. **Owner/Repo 前缀剥离**（多级剥离）
3. **双向子串匹配**（A 包含 B 或 B 包含 A）
4. **前缀匹配**
5. **Token Jaccard 匹配**（阈值 0.45）
6. **Levenshtein 编辑距离**（阈值 0.65）

**什么是 Jaccard 相似度？** 🔥
```
Token 集合 A = {"my", "awesome", "skill"}
Token 集合 B = {"my", "cool", "skill"}
Jaccard = |A ∩ B| / |A ∪ B| = 2 / 4 = 0.5
```
值越接近 1 越相似。

**什么是 Levenshtein 距离？**
```
"kitten" → "sitting" 需要 3 次编辑：
  k→s (替换), e→i (替换), 加 g (插入)
```
对于短字符串，距离越小越相似。

---

## 9. Docker 与容器化部署 ⭐

### 9.1 Docker 基础概念 ✅

初学者需要理解的 Docker 概念：

| 概念 | 类比 | 说明 |
|------|------|------|
| **Image（镜像）** | 安装盘 | 包含代码和环境的只读模板 |
| **Container（容器）** | 运行的电脑 | 镜像的运行实例 |
| **Volume（卷）** | 外接硬盘 | 持久化数据，容器删除后数据还在 |
| **Network（网络）** | 网线 | 容器间通信 |
| **Compose** | 一键启动 | 编排多个容器的工具 |

### 9.2 Phase 3 远程架构 ⭐

Phase 3 (skills_download) 不再在 Docker 中运行，而是通过 SSH 在远程 Linux 开发机上执行：

```
┌─────────────────────────────────────────────────────┐
│ Windows 本地 (你正在使用的机器)                        │
│                                                     │
│  Phase 1: scrapy crawl skills_discovery              │
│  Phase 2: scrapy crawl skills_tree                    │
│  SSH 隧道: bash scripts/tunnel.sh start              │
│    └─ RemoteForward 6379 → 远程 localhost:6379       │
│                                                     │
│  Docker: redis prometheus grafana minio              │
└──────────────────┬──────────────────────────────────┘
                   │ SSH
                   ▼
┌─────────────────────────────────────────────────────┐
│ 远程 Linux 开发机 (Ubuntu 24.04)                      │
│                                                     │
│  Phase 3: bash scripts/run_remote_phase3.sh          │
│    ├─ git sparse checkout (Linux 原生 git)            │
│    ├─ 输出 → /root/dataGet_output/                   │
│    └─ 通过 SSH 隧道连接本地 Redis                     │
└─────────────────────────────────────────────────────┘
```

**为什么从 Docker 迁移到远程 Linux？**

| 问题 | Docker 方案 | 远程 Linux 方案 |
|------|-----------|---------------|
| git 性能 | Linux 容器内 git 性能好 | Linux 原生 git，性能一致 |
| WSL2 网络 | GnuTLS TLS 错误导致无法连接 GitHub | 无此问题 |
| 资源争用 | 与本地开发共享资源 | 独立 Linux 机器，资源充足 |
| 输出访问 | Docker 命名卷在 WSL2 内部，不易访问 | 直接通过 scp/tar 回传 |

**前置条件**：
1. 远程 Linux 机器已配置 SSH 免密登录
2. SSH config 中配置了 `linux-dev` Host
3. 远程机器上已同步项目代码并安装 Python 依赖
4. 本地启动 SSH 隧道后，远程机器可通过 `localhost:6379` 访问本地 Redis

### 9.3 Docker Compose 服务架构

```
┌─────────────────────────────────────────────────┐
│                  本地环境                          │
│                                                   │
│  ┌─────────┐  ┌──────────┐  ┌────────┐          │
│  │  Redis   │  │Prometheus│  │Grafana │          │
│  │ :6379   │  │ :9090    │  │ :3000  │          │
│  └─────────┘  └──────────┘  └────────┘          │
│                                                   │
│  Phase 1 (本地)  Phase 2 (本地)  SSH 隧道          │
│  skills_disc.    skills_tree    tunnel.sh start    │
│                                     │ RemoteForward│
│  ┌─────────┐  ┌────────────┐       │ 6379         │
│  │  MinIO  │  │ sd_updater │       ▼              │
│  │ :9000   │  │ (full prof)│   ┌──────────┐      │
│  └─────────┘  └────────────┘   │ 远程 Linux │     │
│                                │ Phase 3   │      │
│                                │ git clone  │      │
│                                └──────────┘      │
└─────────────────────────────────────────────────┘
```

### 9.4 docker-compose.yml 关键配置

当前 Docker Compose 主要用于基础设施服务，Phase 3 已迁移到远程 Linux：

```yaml
services:
  redis:
    image: redis:7-alpine
    ports: ["6379:6379"]
    healthcheck:  # 健康检查：确保 Redis 就绪后再启动其他服务
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s

  prometheus:
    image: prom/prometheus
    ports: ["9090:9090"]
    volumes:
      - ./prometheus:/etc/prometheus
    command:
      - '--storage.tsdb.retention.time=30d'

  grafana:
    image: grafana/grafana
    ports: ["3000:3000"]
    volumes:
      - ./monitoring/grafana/datasources:/etc/grafana/provisioning/datasources
      - ./monitoring/grafana/dashboards:/etc/grafana/provisioning/dashboards

  minio:
    image: minio/minio
    ports: ["9000:9000", "9001:9001"]
```

```bash
# 启动基础设施
docker compose up -d redis prometheus grafana minio

# 启动 SSH 隧道（连接远程 Linux 开发机）
bash scripts/tunnel.sh start
```

**Profile 是什么？** Docker Compose 的 profile 机制允许选择性启动服务。不加 `--profile full` 时，只启动 Redis/Prometheus/Grafana 等基础设施不加 `-p`。

### 9.5 Phase 3 远程执行

Phase 3 在远程 Linux 机器上通过 SSH 执行，利用 `clone_workers` 参数控制并行克隆线程数：

```bash
# 通过 SSH 远程执行 Phase 3
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh --workers 8 --max-idle 600"

# 使用增量监控（自动管理远程 Phase 3）
python scripts/run_incremental_watcher.py --remote-phase3 --interval 1800
```

`--workers` 参数控制并发的 git clone 线程数（默认 8），受限于网络带宽和 GitHub 限流。

---

## 10. Prometheus + Grafana 监控 ⭐

### 10.1 监控架构

```
┌─────────────┐    拉取 /metrics     ┌─────────────┐
│  Worker:9100 │ ──────────────────→ │ Prometheus   │
│  Worker:9100 │                     │ :9090        │
│  Worker:9100 │                     └──────┬──────┘
│  Worker:9100 │                            │ 查询
└─────────────┘                             ▼
                                     ┌─────────────┐
                                     │  Grafana     │
                                     │  :3000       │
                                     └─────────────┘
```

**拉模式（Pull Model）**：Prometheus 主动去各 Worker 拉取指标，而不是 Worker 主动推送。优点是 Worker 崩溃不会导致数据丢失。

### 10.2 项目定义的指标 ✅

| 指标名 | 类型 | 含义 |
|--------|------|------|
| `crawler_pages_total` | Counter | 已爬取页面数（按爬虫、状态码、Worker 分类） |
| `crawler_items_total` | Counter | 已产出 Item 数 |
| `crawler_queue_depth` | Gauge | Redis 队列当前深度 |
| `ratelimit_remaining` | Gauge | GitHub API 剩余配额 |
| `worker_count` | Gauge | 在线 Worker 数 |
| `skills_download_total` | Counter | 下载成功/失败数 |
| `worker_up` | Gauge | Worker 是否在线 |

**Counter vs Gauge 的区别** ⭐：
- **Counter**：只增不减（页面计数、Item 计数）
- **Gauge**：可增可减（队列深度、在线 Worker 数、API 剩余配额）

### 10.3 Prometheus 服务发现

Docker 环境通过 `file_sd_configs`（文件服务发现）动态发现 Worker：

```
sd_updater 容器监听 Docker socket
    ↓  发现新容器启动
写入 targets JSON 文件
    ↓
Prometheus 自动加载新配置
    ↓  开始拉取指标
```

---

## 11. Windows 兼容性注意事项 ⭐

### 11.1 编码问题（已知 Bug）

Windows 终端默认使用 GBK 编码（codepage 936），Python 的 `print()` 输出 Unicode 字符时会报错：

```python
# 错误示例（已在代码中修复）
print("⚠ 警告")  # UnicodeEncodeError: U+26A0 无法编码

# 修复方法
sys.stdout.reconfigure(encoding="utf-8")  # settings.py 第10行

# 更好的做法（项目中统一使用）
self.logger.warning("警告")  # logger 自动处理编码
```

### 11.2 asyncio 事件循环

Windows 上的 Python 3.8+ 需要额外设置才能使用 asyncio：

```python
# settings.py 第15-19行
import sys
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
```

### 11.3 Git 性能问题

**重要**：Windows 下的 git 性能远低于 Linux。因此 Phase 3 (git sparse checkout) 通过 SSH 在远程 Linux 开发机上执行，利用 Linux 原生 git 性能。本地 Phase 1 和 Phase 2 仅涉及 HTTP API 调用，不受 git 性能影响。

```bash
# 远程 Linux 执行 Phase 3（推荐）
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh --workers 8 --max-idle 600"
```

### 11.4 孤儿进程清理

Git Bash 下后台进程容易变成孤儿进程（PPID=1）：

```bash
# 运行前检查并清理
ps aux | grep -E '(python|scrapy)' | grep -v grep | awk '{print $1}' | xargs kill -9
```

⚠ **注意**：Git Bash 下 PID 在第 1 列，Linux 在第 2 列。

---

## 12. 常见问题与调试技巧

### 12.1 运行前 Checklist ✅

```bash
# 1. Redis 是否运行？
redis-cli ping  # 应返回 PONG

# 2. GitHub Token 是否设置？
echo $GITHUB_TOKEN

# 3. 是否有孤儿进程？
ps aux | grep -E '(python|scrapy)' | grep -v grep

# 4. Redis 队列是否为空（避免旧数据干扰）？
redis-cli FLUSHDB
```

### 12.2 常见错误及解决

| 错误 | 原因 | 解决 |
|------|------|------|
| `429 Too Many Requests` | API 限流 | 检查 Token，降低并发数 |
| `Redis connection refused` | Redis 未启动 | `docker compose up -d redis` |
| `BLPOP timeout` | 队列为空，爬虫正常结束 | 不是错误 |
| `git clone 超时` | Windows git 性能不足 | 使用远程 Linux 执行 Phase 3 |
| `UnicodeEncodeError` | Windows GBK 编码 | 确认 `sys.stdout.reconfigure(encoding="utf-8")` |
| `No module named scrapy` | 依赖未安装 | `pip install -r requirements.txt` |

### 12.3 调试技巧

**1. 限制技能数量进行测试**

```bash
scrapy crawl skills_discovery -a max_skills=20
```

**2. 查看 Redis 队列内容**

```bash
redis-cli LLEN skills_tree:tasks              # 队列长度
redis-cli LRANGE skills_tree:tasks 0 5         # 查看前5个任务
redis-cli SMEMBERS skills_tree:processing | head -5  # 处理中的任务
```

**3. 查看 Prometheus 指标**

```bash
curl http://localhost:9100/metrics | grep crawler
```

**4. 单步跟踪 Scrapy**

```bash
# 日志中查看每个请求
scrapy crawl skills_discovery -s LOG_LEVEL=DEBUG
```

### 12.4 关键调试端口

| 服务 | 端口 | 说明 |
|------|------|------|
| Redis | 6379 | `redis-cli` 连接 |
| Prometheus | 9090 | Web UI 查询指标 |
| Grafana | 3000 | admin/admin 登录 |
| Worker Metrics | 9100 | `/metrics` 端点 |
| MinIO API | 9000 | S3 兼容对象存储 |
| MinIO Console | 9001 | Web 管理界面 |

---

## 附录：推荐学习路径

如果你是 Python 爬虫初学者，建议按以下顺序学习：

1. **Step 1: Python 基础**（变量、函数、类、文件操作）
2. **Step 2: HTTP 协议**（GET/POST、状态码、请求头）
3. **Step 3: Scrapy 入门**（创建一个简单爬虫提取数据）
4. **Step 4: Scrapy 进阶**（中间件、Pipeline、设置）
5. **Step 5: Redis 基础**（数据结构、命令行操作）
6. **Step 6: Docker 基础**（镜像、容器、docker-compose）
7. **Step 7: Git 进阶**（sparse checkout、ls-remote）
8. **Step 8: 监控**（Prometheus 指标类型、Grafana 面板）

---

## 附录：核心文件速查表

| 文件 | 核心作用 | 必读程度 |
|------|---------|---------|
| `spiders/skills_discovery_spider.py` | Phase 1 API 发现 | ⭐⭐ |
| `spiders/skills_tree_spider.py` | Phase 2 Tree API 匹配 | ⭐⭐⭐ |
| `spiders/skills_download_spider.py` | Phase 3 git 下载 | ⭐⭐ |
| `spiders/skills_incremental_spider.py` | Phase 4 增量检测 | ⭐ |
| `utils/tree_matcher.py` | 模糊匹配引擎 | ⭐⭐⭐(最难) |
| `pipelines/skills_pipeline.py` | CSV 生成 | ⭐ |
| `middlewares/metrics_middleware.py` | Prometheus 指标 | ⭐⭐ |
| `middlewares/distributed.py` | 分布式队列+配额感知 | ⭐⭐ |
| `settings.py` | 全局配置 | ⭐⭐⭐ |
| `docker-compose.yml` | 容器编排 | ⭐⭐ |
| `scripts/tunnel.sh` | SSH 隧道管理 | ⭐⭐ |
| `scripts/run_remote_phase3.sh` | 远程 Phase 3 执行 | ⭐⭐ |
| `scripts/run_incremental_watcher.py` | 增量监控编排 | ⭐ |
| `tasks/task1.MD` | 原始需求文档 | ⭐ |

---

> 本文档由 AI 辅助生成，旨在帮助新加入项目的开发者快速理解项目全貌。
> 如有疑问，请先阅读 `CLAUDE.md` 和 `tasks/task1.MD` 了解项目背景。
