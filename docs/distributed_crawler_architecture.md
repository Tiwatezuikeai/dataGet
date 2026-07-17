# dataGet 分布式爬虫架构

> 基于 dataGet 项目实际落地的四阶段分布式爬虫架构
> 2026-07-13（更新）

---

## 目录

1. [架构总览](#1-架构总览)
2. [四阶段数据流](#2-四阶段数据流)
3. [Redis 队列体系](#3-redis-队列体系)
4. [分布式消费模型](#4-分布式消费模型)
5. [一致性哈希分片](#5-一致性哈希分片)
6. [GitHub 配额管理](#6-github-配额管理)
7. [Phase 3 远程架构](#7-phase-3-远程架构)
8. [分布式中间件体系](#8-分布式中间件体系)
9. [监控与可观测性](#9-监控与可观测性)
10. [Docker 基础设施](#10-docker-基础设施)
11. [运行模式与部署方案](#11-运行模式与部署方案)
12. [增量更新机制](#12-增量更新机制)
13. [幂等性与一致性设计](#13-幂等性与一致性设计)
14. [迁移路线 vs 实际架构](#14-迁移路线-vs-实际架构)

---

## 1. 架构总览

### 1.1 核心设计原则

| 原则 | 说明 |
|------|------|
| **生产者-消费者** | Phase 2 和 Phase 3 通过 Redis 队列异步解耦，可独立水平扩展 |
| **Shared-Nothing** | 每个爬虫 Worker 独立运行，通过 Redis 通信，无共享文件系统依赖 |
| **幂等性** | git sparse checkout 覆盖写天然幂等；Redis SADD 原子去重 |
| **分片消费** | 一致性哈希确保同一技能始终被同一 Worker 处理 |
| **外部调速** | 全局 Redis 计数器协调 GitHub API 配额，避免多节点超额 |

### 1.2 分阶段架构

dataGet 的爬虫流水线分为 **4 个阶段**，通过 3 个 Redis 队列异步串联：

```
Phase 1 (skills_discovery)           Phase 2 (skills_tree)
skills.sh API 49页                    Redis → Tree API 递归发现
  → 按仓库缓冲                          → 9 类模糊匹配 SKILL.md
  → skills_tree:tasks                  → skills_download:tasks
                                              ↕ 生产者-消费者并发
                                       Phase 3 (skills_download)
                                       Redis → git sparse checkout
                                       → Skills/ 目录 + metadata.csv
                                              ↓
                                       Phase 4 (skills_incremental)
                                       skills.sh API 对比 skills:known
                                       → 新技能 → 触发 Phase 2+3
```

### 1.3 与 Scrapy-Redis 的关系

本项目 **并未使用 Scrapy-Redis 调度器**作为主要分布式方案。Scrapy-Redis 的 `SCHEDULER` 替换仅可选用于 Phase 1（通过 `SCRAPY_DISTRIBUTED=1` 环境变量），且 scrapy-redis 调度器会绕过 `start_requests()`，导致 BLPOP 生成器永不执行。

实际的分布式消费基于原生 Redis **BLPOP + SADD 原子操作**实现：

- **Phase 2**（`skills_tree`）：从 `skills_tree:tasks` BLPOP 仓库任务，SADD 去重
- **Phase 3**（`skills_download`）：从 `skills_download:tasks` BLPOP 技能任务，SADD 去重

---

## 2. 四阶段数据流

### 2.1 Phase 1: API Discovery（skills_discovery）

```
输入: skills.sh API 49 页分页 (/api/skills/all-time/{0..48})
输出: Redis List `skills_tree:tasks`（仓库级任务）
爬虫: spiders/skills_discovery_spider.py
```

- 逐页爬取 API，提取 `{owner}/{repo}/{skill_name}` 三元组
- 按 `{owner}/{repo}` 缓冲技能列表，API 全部完成后**一次性**推送仓库任务
- 每个仓库任务包含该仓库下**全部技能的完整列表**
- 可选项 `max_skills` 限制总处理技能数
- 产出字段：`installs`, `weeklyInstalls`, `is_official`, `skill_name`, `source`

**为什么按仓库缓冲推送？**

避免每页增量推送导致已推送仓库的新技能被静默丢弃（2026-06-28 修复的 Bug）。

### 2.2 Phase 2: Tree API 发现（skills_tree）

```
输入: Redis List `skills_tree:tasks`（仓库级任务）
输出: Redis List `skills_download:tasks`（单技能任务）
爬虫: spiders/skills_tree_spider.py
```

- BLPOP 消费仓库任务
- 对每个仓库调用 GitHub Tree API 递归扫描目录树
- 使用 `TreeMatcher`（9 类模糊匹配引擎）将 API 技能名匹配到仓库目录
- 匹配成功的技能 → `skills_download:tasks`
- 匹配失败时执行截断 Tree + 非递归 Tree 兜底 + 孤儿 SKILL.md 反向匹配

**关键数据**：
- ~27% 技能的 API 名与仓库目录名不一致
- TreeMatcher 支持：规范化名匹配、词元 Jaccard、Levenshtein 等 9 类策略

**文件发现三层策略**：
1. Tree API 递归扫描（需 Token，5000 req/h）
2. 截断 Tree + 根目录非递归 Tree 兜底
3. 孤儿 SKILL.md 反向匹配 + 嵌套技能目录探索

### 2.3 Phase 3: git clone 下载（skills_download）

```
输入: Redis List `skills_download:tasks`（单技能任务）
输出: Local_Agent_Skills_Dataset/Skills/{skill_name}/ 目录
爬虫: spiders/skills_download_spider.py
运行位置: **远程 Linux 开发机**（通过 SSH 隧道连本地 Redis）
```

- BLPOP 消费技能下载任务
- `git ls-remote --heads` 预检分支是否存在（避免 `--sparse -b` hang 60s）
- `git sparse-checkout` 仅检出 `skills/{name}/` 目录
- 多 URL 重试（Token → 无认证）
- 断裂符号链接自动检测 + sparse-checkout add 修复
- 同时更新 `metadata.csv`

**为什么 Phase 3 跑在远程 Linux 上？**

Windows git 在 sparse-checkout 场景下存在性能问题（文件路径处理、符号链接支持差），而 Linux 原生 git 性能稳定。通过 SSH RemoteForward 隧道连接本地 Redis。

### 2.4 Phase 4: 增量更新（skills_incremental）

```
输入: skills.sh API 全部 49 页
对比: Redis Set `skills:known`
输出: 新技能 → skills_tree:tasks → 触发 Phase 2+3
爬虫: spiders/skills_incremental_spider.py
编排: scripts/run_incremental_watcher.py
```

- 从 `metadata.csv` 种子化 `skills:known`
- 每次检测：获取 API 全部 49 页，对比 `skills:known`
- 新技能按仓库缓冲后推送至 `skills_tree:tasks`
- 检测到新任务后自动触发 Phase 2 + Phase 3

---

## 3. Redis 队列体系

### 3.1 Key 设计

| Key | 类型 | 用途 |
|-----|------|------|
| `skills_tree:tasks` | List | Phase 2 消费队列（仓库级任务，JSON） |
| `skills_tree:processing` | Set | Phase 2 正在处理的仓库（防重复消费） |
| `skills_tree:dupefilter` | Set | Phase 2 已处理的仓库去重 |
| `skills_download:tasks` | List | Phase 3 消费队列（单技能任务，JSON） |
| `skills_download:processing` | Set | Phase 3 正在处理的技能 |
| `skills:known` | Set | 已知技能 `{source}/{skillId}` 键 |
| `worker:heartbeat:{spider}` | String | Worker 心跳（TTL=120s） |
| `worker:active:{spider}` | Set | 活跃 Worker 集合 |
| `ratelimit:github_api:*` | String/Counter | GitHub API 配额计数 |

### 3.2 队列消费流程

```
生产者                          Redis                              消费者
skills_discovery  ──LPUSH──→  skills_tree:tasks  ──BLPOP──→  skills_tree
                              (List, 仓库级)
                                                                    │
skills_tree        ──LPUSH──→  skills_download:tasks  ──BLPOP──→  skills_download
                              (List, 技能级)

去重保障:
  SADD skills_tree:dupefilter repo_key       ← 跳过已处理的仓库
  SADD skills_download:processing skill_key   ← 防重复消费
```

### 3.3 原子去重核心

```python
# 所有 Worker 共享同一 Redis SADD 判断
added = redis.sadd("skills_tree:dupefilter", repo_key)
if not added:
    # 已存在 → 跳过（即使从队列中 POP 出来）
    continue

# SADD 是原子操作：100 个 Worker 同时检查同一 key 也只有一个能新增
```

---

## 4. 分布式消费模型

### 4.1 BLPOP 生产者-消费者

Phase 2 和 Phase 3 使用 **Redis BLPOP（阻塞式弹出）** 实现天然的生产者-消费者模式：

```python
# skills_tree_spider.py 核心消费循环
def start_requests(self):
    while True:
        # BLPOP: 阻塞等待，直到队列有数据
        task_data = self._redis.blpop("skills_tree:tasks", timeout=30)
        if task_data is None:
            # 超时无数据 → 退出
            break

        _, task_json = task_data
        task = json.loads(task_json)

        # SADD 检查去重
        added = self._redis.sadd("skills_tree:dupefilter", task["repo_key"])
        if not added:
            continue  # 已被其他 Worker 处理

        yield scrapy.Request(
            url=f"https://api.github.com/repos/{task['owner']}/{task['repo']}/git/trees/{task['branch']}?recursive=1",
            callback=self.parse_tree,
            meta={"task": task}
        )
```

### 4.2 多 Worker 竞争消费

当 N 个 Phase 3 Worker 同时运行时：

```
Worker 1: BLPOP skills_download:tasks → skill_A → SADD processing → git clone
Worker 2: BLPOP skills_download:tasks → skill_B → SADD processing → git clone
Worker 3: BLPOP skills_download:tasks → skill_C → SADD processing → git clone
...
Worker N: BLPOP → 队列为空 → 阻塞等待 → 新任务到达时随机分配给一个 Worker
```

**Scrapy 版本限制**：
- Scrapy >= 2.14.0 重构 `start_requests()` 为异步迭代，导致阻塞式 BLPOP 生成器不被调用
- `requirements.txt` 已锁定 `scrapy>=2.11.0,<2.14.0`

### 4.3 SCRAPY_DISTRIBUTED 适用范围

| 爬虫 | Scrapy-Redis 调度器 | 分布式消费方式 |
|------|-------------------|--------------|
| `skills_discovery` | 可选（`SCRAPY_DISTRIBUTED=1`） | 单机即可，非瓶颈 |
| `skills_tree` | **不要启用** | BLPOP + SADD 自实现 |
| `skills_download` | **不要启用** | BLPOP + SADD 自实现 |
| `skills_incremental` | 不适用 | 单机，仅对比 skills:known |

---

## 5. 一致性哈希分片

### 5.1 分片判定函数

```python
# middlewares/distributed.py
def should_process(key: str) -> bool:
    """根据 WORKER_ID / TOTAL_WORKERS 环境变量判定当前 Worker 是否应处理此 key。"""
    wid = int(os.environ.get("WORKER_ID", "0"))
    total = int(os.environ.get("TOTAL_WORKERS", "1"))
    return _hash_belongs_to(key, wid, total)

def _hash_belongs_to(key: str, worker_id: int, total_workers: int) -> bool:
    if total_workers <= 1:
        return True
    hash_val = int(hashlib.md5(key.encode()).hexdigest(), 16)
    return hash_val % total_workers == worker_id
```

### 5.2 为什么需要分片？

当多个 Phase 2 Worker 同时从 `skills_tree:tasks` 消费时，可能两个 Worker 同时 POP 同一个仓库的两个技能任务——SADD 去重可以防止重复处理，但会造成浪费。

一致性哈希分片确保：

```
技能 "python-agent" → hash % 4 = 2 → 仅 Worker 2 处理
技能 "data-analyzer" → hash % 4 = 0 → 仅 Worker 0 处理
```

### 5.3 Worker 环境变量

| 变量 | 示例 | 说明 |
|------|------|------|
| `WORKER_ID` | `0` | 当前 Worker 编号（0-based） |
| `TOTAL_WORKERS` | `4` | 总 Worker 数 |

---

## 6. GitHub 配额管理

### 6.1 多 Token Round-Robin

```python
# utils/github_token.py
# 支持多个 GITHUB_TOKEN 轮换，自动管理配额
```

**Token 优先级**：
1. 环境变量 `GITHUB_TOKEN`
2. `.env` 文件中的 `GITHUB_TOKEN`
3. 多 Token 以逗号分隔，自动 round-robin

### 6.2 配额感知中间件

```python
# middlewares/distributed.py - GitHubQuotaAwareMiddleware
# 动态调整 DOWNLOAD_DELAY 基于剩余配额百分比

QUOTA_THRESHOLDS = [
    (0.05, 15.0),   # < 5%  → 15 秒延迟
    (0.10, 8.0),    # < 10% → 8 秒
    (0.25, 3.0),    # < 25% → 3 秒
    (0.50, 1.0),    # < 50% → 1 秒
]
```

- 从 GitHub API 响应头 `X-RateLimit-Remaining` 提取剩余配额
- 上报至 Prometheus（区分 Token 标识）
- 每 10 秒可调整一次，避免频繁抖动

### 6.3 全局限速原理

多个 Worker 共享同一个 GitHub Token 时，需要全局协调：

```python
# 分布式配额感知关键点
# 每个 Worker 独立读取 API 返回的 X-RateLimit-Remaining
# 写入 Redis → 所有 Worker 可见
# 但核心调速手段是: 各 Worker 根据自身看到的剩余配额自调节
```

未认证时限制 60 req/h，认证后 5000 req/h（多 Token 可线性叠加）。

---

## 7. Phase 3 远程架构

### 7.1 为什么 Phase 3 跑在远程 Linux 上？

| 方面 | Windows 本地 | 远程 Linux |
|------|-------------|-----------|
| git sparse-checkout | 路径处理慢，符号链接支持差 | 原生性能良好 |
| 并发 clone | 文件句柄限制 | 8-16 路并发稳定 |
| 磁盘 IO | 有限 | 更高吞吐 |
| 进程稳定性 | 长期运行可能 hang | systemd 管理更可靠 |

### 7.2 SSH 隧道架构

```
本地 Windows                          远程 Linux (Ubuntu 24.04)
┌─────────────────────┐              ┌────────────────────────┐
│  Redis (localhost:6379) │◄────SSH───│  Phase 3 Worker        │
│  Prometheus (loc:9090) │───RemoteFwd│  skills_download_spider│
│  Grafana (loc:3000)   │            │  git sparse checkout   │
│                       │            │  → /root/dataGet_output/│
│  Phase 1 (本地)       │            └────────────────────────┘
│  Phase 2 (本地)       │
└─────────────────────┘
     ▲                         SSH RemoteForward
     │                         localhost:6379 → remote localhost:6379
     │
  scripts/tunnel.sh start
```

### 7.3 远程执行脚本

```bash
# 远程 Phase 3 入口
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh \
  --workers 8 --max-idle 600"
```

- `--workers`: 并发 clone 数
- `--max-idle`: 队列空闲超时（秒），超时后自动退出
- `--output`: 输出目录（默认 `/root/dataGet_output/`）
- 通过 `SKILLS_OUTPUT_ROOT` 环境变量配置输出位置

### 7.4 输出回传

```bash
# 回传远程输出到本地
bash scripts/run_phase3_remote.sh --sync-only

# 或手动 scp
scp -r linux-dev:/root/dataGet_output/Local_Agent_Skills_Dataset/Skills \
  ./Local_Agent_Skills_Dataset/
```

---

## 8. 分布式中间件体系

### 8.1 中间件注册顺序

```python
# settings.py 分布式模式自动注册
DOWNLOADER_MIDDLEWARES = {
    "middlewares.metrics_middleware.PrometheusMetricsMiddleware": 100,
    "middlewares.distributed.RedisQueueDepthMiddleware": 200,
    "middlewares.distributed.GitHubQuotaAwareMiddleware": 350,
}
```

### 8.2 中间件职责

| 中间件 | 优先级 | 职责 |
|--------|--------|------|
| `PrometheusMetricsMiddleware` | 100 | 每个 Worker 启动 HTTP :9100 暴露指标 |
| `RedisQueueDepthMiddleware` | 200 | 定期上报 Redis 队列深度到 Prometheus + Worker 心跳 |
| `GitHubQuotaAwareMiddleware` | 350 | GitHub API 配额感知的动态调速 |

### 8.3 队列深度监控

`RedisQueueDepthMiddleware` 监控以下队列：

- `skills_discovery:start_urls`
- `skills_tree:tasks`
- `skills_download:tasks`

同时维护 Worker 心跳和活跃 Worker 计数：

```python
# 心跳
redis.setex("worker:heartbeat:skills_download", 120, time.time())

# 活跃 Worker 集合
redis.sadd("worker:active:skills_download", worker_id)
redis.expire("worker:active:skills_download", 300)
```

---

## 9. 监控与可观测性

### 9.1 Prometheus 指标

| 指标 | 类型 | 标签 | 说明 |
|------|------|------|------|
| `crawler_pages_total` | Counter | `spider, status, worker` | 页面爬取计数（含 API + Tree API） |
| `crawler_items_total` | Counter | `spider, type, worker` | Item 产出计数（仅 skills_discovery） |
| `crawler_queue_depth` | Gauge | `spider, queue, worker` | Redis 队列深度 |
| `ratelimit_remaining` | Gauge | `api, worker, token` | GitHub API 剩余配额（区分 Token） |
| `worker_count` | Gauge | `spider` | 在线 Worker 数量 |

### 9.2 指标暴露方式

每个 Worker 在启动时调用 `start_http_server(9100)`，Prometheus 通过 **Pull 模式**从各 Worker 采集：

```python
# middlewares/metrics_middleware.py
@classmethod
def from_crawler(cls, crawler):
    port = crawler.settings.getint("PROMETHEUS_PORT", 9100)
    start_http_server(port)
    return cls()
```

### 9.3 Grafana Dashboard

预置面板 `monitoring/grafana/dashboards/crawler-dashboard.json`，通过 Provisioning 自动加载：

| 面板 | 指标源 | 作用 |
|------|--------|------|
| 爬取速率 | `crawler_pages_total` | 各 Worker 爬取速率曲线 |
| Item 产出 | `crawler_items_total` | 技能发现速率 |
| 错误率 | `crawler_pages_total{status="5xx"}` | 失败请求占比 |
| 队列深度 | `crawler_queue_depth` | 各队列积压程度 |
| 在线 Workers | `worker_count` | 各角色 Worker 存活数 |
| GitHub API 配额 | `ratelimit_remaining` | 各 Token 剩余配额 |

### 9.4 运行记录（RunRecorder）

```python
# utils/run_recorder.py
recorder = RunRecorder(config={"clone_workers": 8, "max_idle": 600})
recorder.phase_start("skills_discovery")
# ... run ...
recorder.phase_end("skills_discovery", skills_found=9547, repos_found=1223)
recorder.finalize()
```

输出到 `run_logs/{run_id}.json` 和 `run_logs/SUMMARY.md`。

| 阶段 | 可用统计字段 |
|------|-------------|
| skills_discovery | `skills_found`, `repos_found` |
| skills_tree | `repos_processed`, `skills_matched` |
| skills_download | `ok`, `skip`, `fail`, `total_skills`, `disk_size_gb` |
| skills_incremental | `new_skills` |

---

## 10. Docker 基础设施

### 10.1 服务栈

| 服务 | 端口 | 说明 |
|------|------|------|
| Redis | 6379 | 分布式队列、去重、限速计数 |
| Prometheus | 9090 | 指标采集（30 天保留） |
| Grafana | 3000 | 可视化面板（admin/admin） |
| MinIO | 9000/9001 | 对象存储（可选，数据回传备用） |

### 10.2 容器镜像

| 镜像 | 基础 | 用途 |
|------|------|------|
| `Dockerfile.worker` | python:3.10-slim | Worker 容器（含 git） |
| `Dockerfile.scheduler` | python:3.10-slim | 调度器容器 |
| `Dockerfile.merge` | python:3.10-slim | 数据归并容器 |

### 10.3 Profiles 机制

```yaml
services:
  scheduler:
    profiles: ["full"]       # 仅 --profile full 时启动
    restart: "no"
  worker:
    profiles: ["full"]
  merge:
    profiles: ["merge-only"]
  redis:
    # 无 profile → 默认始终启动
```

### 10.4 Prometheus 配置

`prometheus/prometheus.yml` 使用 **dns_sd** 自动发现 Worker，每个 Worker 暴露 `:9100`。

---

## 11. 运行模式与部署方案

### 11.1 方式 A：SSH 隧道 + 远程 Phase 3（推荐全量运行）

```bash
# Terminal 1: 启动 SSH 隧道
bash scripts/tunnel.sh start

# Terminal 2: 全流程
scrapy crawl skills_discovery          # Phase 1（本地）
scrapy crawl skills_tree               # Phase 2（本地）
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh \
  --workers 8 --max-idle 600"          # Phase 3（远程）

# 可选：回传输出
bash scripts/run_phase3_remote.sh --sync-only
```

### 11.2 方式 B：生产者-消费者并发（推荐 Phase 2+3 并发）

```bash
# 1. SSH 隧道
bash scripts/tunnel.sh start

# 2. Phase 1
scrapy crawl skills_discovery

# 3. 远程启动 Phase 3 消费者（后台）
ssh linux-dev "cd /root/dataGet && nohup bash scripts/run_remote_phase3.sh \
  --workers 8 --max-idle 1800 > /tmp/phase3.log 2>&1 &"

# 4. 本地启动 Phase 2 生产者
scrapy crawl skills_tree
# Phase 2 每完成一个仓库 → LPUSH skills_download:tasks → Phase 3 实时消费

# 5. Phase 3 空闲超时后自动退出
```

### 11.3 方式 C：增量持续监控

```bash
# 首次全量运行后
python scripts/run_incremental_watcher.py --remote-phase3 --interval 1800
# 每 30 分钟检测新技能，自动触发远程 Phase 3
```

### 11.4 限制测试

```bash
scrapy crawl skills_discovery -a max_skills=50
scrapy crawl skills_tree
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh \
  --workers 4 --max-idle 120 --output /tmp/test_output"
```

### 11.5 基础设施管理

```bash
# 启动服务
docker compose up -d redis prometheus grafana minio

# SSH 隧道
bash scripts/tunnel.sh start
bash scripts/tunnel.sh stop
bash scripts/tunnel.sh status
```

### 11.6 孤儿进程清理

```bash
# 运行前必查：确保没有残留的 Python/Scrapy 进程
ps aux | grep -E '(python|scrapy)' | grep -v grep

# 强制清理
ps aux | grep -E '(python|scrapy)' | grep -v grep | awk '{print $1}' | xargs kill -9
# Windows/Git Bash PID 在第 1 列，Linux 在第 2 列

# 清空 Redis 队列
redis-cli FLUSHDB
```

---

## 12. 增量更新机制

### 12.1 原理

```
Redis Set `skills:known` ← 种子化自 metadata.csv
        │
        ▼ 每次检测
skills.sh API (49页) → 对比 skills:known
        │
        ▼ 发现有不在 skills:known 中的技能
按仓库缓冲 → 推送 skills_tree:tasks
        │
        ▼
触发 Phase 2 (skills_tree) + Phase 3 (skills_download)
```

### 12.2 启动条件

- `skills_download:tasks` 队列为空
- `skills_download:processing` 集合为空
- Phase 3 进程已退出

### 12.3 编排脚本

```bash
# 持续监控（推荐）
python scripts/run_incremental_watcher.py                    # 默认 30 分钟
python scripts/run_incremental_watcher.py --interval 300     # 5 分钟
python scripts/run_incremental_watcher.py --max-skills 100   # 单轮上限
python scripts/run_incremental_watcher.py --remote-phase3    # 触发远程 Phase 3

# 单次检测
scrapy crawl skills_incremental
scrapy crawl skills_incremental -a max_skills=50
```

### 12.4 "9000 + 500" 模拟场景

```
Phase 1 -a max_skills=9000  →  metadata.csv 仅含 9000 条
Incremental Watcher 首次     →  seeds skills:known from metadata.csv (9000)
API 返回 ~9500 条            →  ~500 不在 skills:known → 检测为"新"
                            →  触发 mini Phase 2+3 → 这 500 个技能被下载
```

---

## 13. 幂等性与一致性设计

### 13.1 文件下载幂等性

git sparse checkout 是**覆盖写**：无论执行多少次，同一技能文件的内容相同。

### 13.2 去重幂等性

```python
# Redis SADD 原子操作
redis.sadd("skills_tree:dupefilter", repo_key)
# 无论多少 Worker 同时执行，集合中只有一个副本
```

### 13.3 数据合并幂等性

CSV 行级去重（`metadata.csv` 中同一技能不会重复行）。

### 13.4 最终一致性

每个 Worker 写本地 Skills/ 目录（远程 Phase 3 写远程目录），最终通过 `rsync`/`scp` 同步到本地：

```
Phase 3 Worker: git clone → 远程 /root/dataGet_output/Skills/{name}/
                                            ↓ scp 同步
本地: Local_Agent_Skills_Dataset/Skills/{name}/
```

---

## 14. 迁移路线 vs 实际架构

### 14.1 初始设想 vs 最终落地

| 设想方案 | 实际落地 | 差异原因 |
|---------|---------|---------|
| Scrapy-Redis 调度器全覆盖 | 仅 Phase 1 可选，Phase 2/3 用 BLPOP | BLPOP 更灵活，避免异步迭代兼容问题 |
| MinIO 对象存储 | 本地文件系统 + scp 回传 | 数据量级无需对象存储，简化运维 |
| S3 Pipeline | 本地 CSV 写入 | 单机输出足够，减少依赖 |
| Merge Node | 单机 metadata.csv | 无需分片合并 |
| Bloom Filter | Redis Set | 当前 ~1 万技能，Set 完全足够 |
| Dead Letter Queue | 日志记录 + 重试 | 规模小无需专用 DLQ |
| Bloom Filter 去重 | Redis Set + 业务去重 | 当前去重量级小 |
| Kubernetes 编排 | Docker Compose + SSH | 简化运维，核心在远程 Linux |

### 14.2 最终架构的核心特点

1. **轻量**：仅依赖 Redis（必须）+ Docker（可选）
2. **灵活**：Phase 2+3 生产者-消费者并发，也可单机顺序执行
3. **实用**：Phase 3 利用远程 Linux git 性能，避免 Windows 兼容问题
4. **可观测**：Prometheus + Grafana + RunRecorder 三重记录
5. **增量**：Phase 4 支持持续增量，无需全量重跑

### 14.3 关键组件映射

| 文件 | 职责 |
|------|------|
| `spiders/skills_discovery_spider.py` | Phase 1: API Discovery → skills_tree:tasks |
| `spiders/skills_tree_spider.py` | Phase 2: Tree API 发现 → skills_download:tasks |
| `spiders/skills_download_spider.py` | Phase 3: git sparse checkout |
| `spiders/skills_incremental_spider.py` | Phase 4: 增量更新检测 |
| `middlewares/distributed.py` | 队列深度 + 配额感知 + 哈希分片 |
| `middlewares/metrics_middleware.py` | Prometheus :9100 指标暴露 |
| `utils/tree_matcher.py` | 9 类模糊匹配引擎 |
| `utils/github_token.py` | 多 Token round-robin |
| `utils/run_recorder.py` | 运行记录器 |
| `pipelines/skills_pipeline.py` | CSV 生成 + 下载进度跟踪 |
| `scripts/run_remote_phase3.sh` | 远程 Phase 3 执行入口 |
| `scripts/run_incremental_watcher.py` | 增量监控编排 |

### 14.4 数据流总结

```
                            ┌─────────────────────────────────────────────┐
                            │               dataGet 爬虫流水线              │
                            ├─────────────────────────────────────────────┤
                            │                                             │
 Phase 1 (本地)              │  skills.sh API                             │
 skills_discovery            │    → 49 页分页爬取                          │
  -a max_skills=N            │    → 按 {owner}/{repo} 缓冲                │
                            │    → 一次性推送仓库任务                       │
                            └──────────────┬──────────────────────────────┘
                                           │ LPUSH
                                           ▼
                            ┌─────────────────────────────────────────────┐
 Phase 2 (本地)              │  Redis List: skills_tree:tasks              │
 skills_tree                 │    → BLPOP 消费仓库任务                      │
 最大 1 个 Worker            │    → GitHub Tree API 递归扫描                │
                            │    → TreeMatcher 9 类匹配                   │
                            │    → 匹配成功 → LPUSH 技能任务               │
                            └──────────────┬──────────────────────────────┘
                                           │ LPUSH
                                           ▼
                            ┌─────────────────────────────────────────────┐
 Phase 3 (远程 Linux)        │  Redis List: skills_download:tasks          │
 skills_download             │    → BLPOP 消费技能任务                      │
 可 N 个 Worker              │    → git sparse checkout                   │
 SSH 隧道连 Redis            │    → Skills/ 目录 + metadata.csv           │
                            └──────────────┬──────────────────────────────┘
                                           │ scp 回传
                                           ▼
                            ┌─────────────────────────────────────────────┐
 Phase 4 (本地/持续)         │  增量更新检测                                │
 skills_incremental          │    → skills.sh API 49 页                   │
 run_incremental_watcher.py  │    → 对比 skills:known                     │
 --remote-phase3             │    → 新技能 → 触发 Phase 2+3               │
                            └─────────────────────────────────────────────┘
```

---

> **文档说明**：本文档基于 dataGet 项目 2026-07-13 的实际情况编写，描述的是已经落地运行的架构，而非设计方案。项目核心是"三阶段 Redis 队列 + 远程 Linux SSH 执行 + 增量更新"的轻量分布式流水线。
