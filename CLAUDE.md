# dataGet 项目概览

基于 Python Scrapy 的网络爬虫项目，从 [skills.sh](https://skills.sh) 平台批量获取所有公开的 Agent 技能，解析其真实 GitHub 存储路径。Phase 1+2 本地执行发现与匹配，Phase 3 通过 Redis 队列驱动远程 Linux 机器执行 git sparse checkout（Skills 保留远程，仅日志回传本地）。支持单机运行和 Redis 分布式部署。

## 项目结构

```
dataGet/
├── spiders/                    # 爬虫文件（每个爬虫独立一个文件）
│   ├── __init__.py
│   ├── skills_discovery_spider.py # skills_discovery（Phase 1: API Discovery → Redis）
│   ├── skills_tree_spider.py       # skills_tree（Phase 2: Tree API 发现 → Redis）
│   ├── skills_download_spider.py   # skills_download（Phase 3: git clone）
│   └── skills_incremental_spider.py # skills_incremental（Phase 4a: 增量更新检测）
├── pipelines/                  # 数据处理管道
│   ├── __init__.py
│   └── skills_pipeline.py      # CSV 生成管道 + 下载进度跟踪
├── middlewares/                 # 下载器中间件
│   ├── __init__.py
│   ├── metrics_middleware.py   # Prometheus 指标暴露（:9100）
│   └── distributed.py          # 队列深度 + 配额感知 + 哈希分片工具
├── utils/                      # 工具模块
│   ├── __init__.py
│   ├── github_token.py         # 多 Token round-robin 管理 + 配额查询
│   ├── tree_matcher.py         # TreeMatcher: 9 类模糊匹配引擎（共享核心逻辑）
│   └── run_recorder.py         # RunRecorder: 运行记录器（各阶段耗时+下载统计）
├── config/                     # 全局配置
│   └── config.yaml             # 项目配置（Token 通过 .env 传入）
├── monitoring/                 # 监控基础设施配置
│   └── grafana/
│       ├── dashboards/
│       │   ├── dashboard.yml           # Dashboard provisioning
│       │   └── crawler-dashboard.json  # dataGet 爬虫监控面板
│       └── datasources/
│           └── prometheus.yml          # Prometheus 数据源配置
├── prometheus/                 # Prometheus Server 配置（Docker 挂载）
│   └── prometheus.yml          # 抓取配置（Worker dns_sd）
├── docs/                       # 架构文档
│   ├── distributed_crawler_architecture.md
│   └── distributed_crawler_complete_guide.md
├── reports/                    # 分析报告
│   └── download_analysis_1000_2026-06-03.md
├── dailyWork/                  # 每日工作日志（YYYY-MM-DD.md 或 MM.DD-MM.DD.md）
├── logs/                       # 运行日志
├── tests/                      # 测试文件
│   ├── __init__.py
│   └── test_spider.py          # 爬虫解析逻辑单元测试
├── scripts/                    # 辅助脚本 & 入口
│   ├── run_spider.py           # 爬虫通用运行入口
│   ├── run_incremental_watcher.py # Phase 4: 增量更新监控编排脚本
│   ├── seed_redis.py           # 种子数据推送到 Redis（分布式）
│   ├── run_worker.sh           # Worker 容器入口（Docker）
│   ├── run_distributed_test.sh # 分布式端到端测试
│   ├── test_distributed.py     # 分布式模式测试脚本
│   ├── test_skills_api.py      # skills.sh API 接口测试
│   ├── test_skills_metadata.py # 元数据测试
│   ├── test_git_clone.py       # git clone 稀疏检出测试
│   ├── test_download_top20.py  # Top20 下载测试
│   ├── analyze_rsc.py          # RSC 首页数据与 Sitemap 对比分析
│   ├── scan_rsc.py             # RSC 负载中分页模式的扫描分析
│   ├── check_install_data.py   # 首页 RSC 安装量数据覆盖分析
│   ├── check_pagination.py     # 不同分页参数对首页 RSC 的影响测试
│   ├── check_page.py           # 详情页 RSC 安装量指标分析
│   ├── merge_csv.py            # CSV 合并工具
│   ├── merge_output.py         # 输出目录合并工具
│   ├── tunnel.sh                # SSH 隧道管理（Redis + Prometheus）
│   ├── run_remote_phase3.sh     # 远程 Phase 3 执行脚本（日志回传，Skills 保留远程）
│   └── ...
├── tasks/                      # 任务需求文档
│   └── task1.MD                # Task1: skills.sh 批量技能爬取
├── data/                       # 数据输出（当前为空，输出在 Local_Agent_Skills_Dataset/）
├── Local_Agent_Skills_Dataset/ # 最终数据集输出目录
│   ├── metadata.csv            # 全局技能索引与数据统计
│   ├── metadata_local.csv      # 本地备份
│   └── Skills/                 # 技能文件
├── settings.py                 # Scrapy 全局设置（单机+分布式双模式）
├── scrapy.cfg                  # Scrapy 配置文件
├── docker-compose.yml          # Docker 基础设施编排
├── Dockerfile.worker           # Worker 容器镜像
├── Dockerfile.scheduler        # Scheduler 容器镜像
├── Dockerfile.merge            # 数据归并容器镜像
├── requirements.txt            # Python 依赖
└── CLAUDE.md                   # 项目上下文说明（本文件）
```

## 核心规范

### 1. 新建爬虫规则
- 每个爬虫在 `spiders/` 下手动创建独立文件
- 爬虫类必须继承 `scrapy.Spider`
- 命名规范：`{目标站点}_spider.py`，类名 `{目标站点}Spider`
- 每个爬虫必须有清晰的 `name` 属性，作为运行时唯一标识
- 可选的 `custom_settings` 用于爬虫级覆盖全局设置

### 2. Item 规范
- 结构化数据使用 `dict` 配合 `_type` 字段区分类型（当前仅 `metadata`）

### 3. Pipeline 规范
- 每个 Pipeline 类应专注单一职责
- `process_item` 返回 `item` 继续传递，或 `DropItem` 丢弃
- `close_spider` 用于爬虫结束时做汇总操作（如写 CSV）

### 4. 中间件规范
- `PrometheusMetricsMiddleware`（100）— 每个 Worker 启动 HTTP :9100 暴露指标
- `RedisQueueDepthMiddleware`（200）— 定期上报 Redis 队列深度到 Prometheus
- `GitHubQuotaAwareMiddleware`（350）— 分布式模式下动态调速保护 API 配额
- `should_process(key)` 工具函数（`middlewares.distributed`）— 一致性哈希分片判断

### 5. 命名规范
- 目录/文件：小写+下划线（snake_case）
- 类名：驼峰（PascalCase）
- 爬虫 name 属性：小写+下划线

### 6. 运行方式（三阶段架构，本地 Phase 1+2 + 远程 Phase 3）

> **Phase 3 远程架构**：Phase 1 (skills_discovery) 和 Phase 2 (skills_tree) 在本地 Windows 执行，Phase 3 (skills_download) 通过 SSH 在远程 Linux 开发机上运行（利用 Linux 原生 git 性能）。Phase 2 将下载任务推送到 Redis 队列，远程 Phase 3 从 Redis 消费并执行 git sparse checkout。Skills 数据文件保留在远程不回传，仅回传运行日志到本地 `logs/remote/`。

```bash
# 基础设施：启动 SSH 隧道（Redis RemoteForward → 远程 :16379 → 本地 :6379）
bash scripts/tunnel.sh start

# Phase 1 + Phase 2 本地执行
scrapy crawl skills_discovery                # Phase 1: API Discovery → skills_tree:tasks（本地）
scrapy crawl skills_tree                     # Phase 2: Tree API 发现 → skills_download:tasks（本地）

# Phase 3: 在远程 Linux 上执行 git sparse checkout（Skills 保留远程，日志可回传）
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh --workers 8 --max-idle 600"

# 回传远程 Phase 3 日志到本地 logs/remote/
scp linux-dev:/root/dataGet_output/logs/phase3_latest.log ./logs/remote/

# 生产者-消费者模式（Phase 2 本地 + Phase 3 远程并发）
# 先通过 SSH 在远程启动 Phase 3 消费者
ssh linux-dev "cd /root/dataGet && nohup bash scripts/run_remote_phase3.sh \
  --workers 8 --max-idle 600 > /tmp/phase3.log 2>&1 &"
sleep 5
# 再启动本地 Phase 2 生产者
scrapy crawl skills_tree
# Phase 3 空闲超时后自动退出

# Phase 4: 增量更新检测（Phase 3 完成后启动）
scrapy crawl skills_incremental                   # 单次检测
scrapy crawl skills_incremental -a max_skills=50  # 限制新技能数
python scripts/run_incremental_watcher.py                      # 持续监控（默认 30 分钟间隔）
python scripts/run_incremental_watcher.py --once               # 单次检测
python scripts/run_incremental_watcher.py --interval 300       # 每 5 分钟检测
python scripts/run_incremental_watcher.py --max-skills 100     # 每轮上限 100 新技能

# 增量监控 + 远程 Phase 3（推荐持续运行方式）
python scripts/run_incremental_watcher.py --remote-phase3 --interval 1800

# 限制技能数量
scrapy crawl skills_discovery -a max_skills=100
scrapy crawl skills_tree               # 只处理已推送的仓库
# Phase 3 远程执行
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh --workers 4 --max-idle 120"

# 通过脚本
python scripts/run_spider.py <spider_name>
```

> **⚠ 运行前必读**：确保没有孤儿进程残留。前一运行的 bg 进程（`run_in_background`）或中断未清理的 Scrapy 进程会同时向 Redis 推送数据，导致 API 429 限流和队列污染。运行前执行：
> ```bash
> ps aux | grep -E '(python|scrapy)' | grep -v grep | awk '{print $1}' | xargs kill -9 2>/dev/null
> # 清理 Redis 队列（Docker 或 Python 方式）
> docker exec dataget-redis-1 redis-cli FLUSHDB 2>/dev/null || \
>   python -c "import redis; redis.from_url('redis://localhost:6379/0').flushdb()" 2>/dev/null
> ```

#### Phase 3 远程输出配置

Phase 3 在远程 Linux 机器上运行，输出目录默认为 `/root/dataGet_output/`（可通过 `--output` 参数修改）。Skills 数据文件保留在远程，**不回传到本地**。仅回传运行日志到本地 `logs/remote/` 目录。

```bash
# 远程输出目录结构
/root/dataGet_output/
├── logs/                    # Phase 3 运行日志
│   ├── phase3_20260717_120000.log   # 时间戳日志
│   └── phase3_latest.log           # 固定路径最新日志（便于 scp 回传）
└── Skills/                  # 技能文件（仅远程保留，不回传）
    └── {owner_repo_skill}/

# 回传远程 Phase 3 日志到本地
scp linux-dev:/root/dataGet_output/logs/phase3_latest.log ./logs/remote/

# watcher 模式下自动回传日志到 logs/remote/（无需手动 scp）
python scripts/run_incremental_watcher.py --remote-phase3
```

远程输出目录在 `run_remote_phase3.sh` 中通过 `SKILLS_OUTPUT_ROOT` 环境变量配置。
本地日志存储在 `logs/remote/` 目录，watcher 自动按时间戳保存并保留一份 `phase3_latest.log` 覆盖。

### 7. 配置管理
- `settings.py`：Scrapy 框架级配置（Redist 连接全局可用，含 Scrapy-Redis 可选开关）
- `config/config.yaml`：项目级业务配置
- `.env` 文件：敏感信息（GitHub Token 等），不提交到 git
- 爬虫级覆盖配置写在爬虫类的 `custom_settings` 中
- 环境变量 `SCRAPY_DISTRIBUTED=1` 启用 Scrapy-Redis 调度器（可选）
- **Redis 始终必需**（三阶段队列通信依赖），默认连接 `localhost:6379`

### 8. Task 管理
- 任务需求文档以 `task{N}.md`（或 `.MD`）命名放在 `tasks/` 目录
- 每个任务完成后，更新本 CLAUDE.md 的 "已完成任务" 章节
- 新需求以新的 task 文件追加，不要修改已完成的任务内容

### 9. 每日工作日志
- 每次工作结束或有阶段性成果时，总结写入 `dailyWork/{YYYY-MM-DD}.md`
- 日志格式包含：改动文件、关键数据（性能指标/产出统计）、修复的 Bug、遗留问题
- 同一日多次工作追加到同一文件，不覆盖
- 日志内容简明扼要，重点记录决策原因和可量化的结果
- 不记录琐碎的试错过程，只记录有意义的结论和变更

---

## 已完成任务

### Task1: skills.sh 批量技能爬取 ✅

**目标**：从 [skills.sh](https://skills.sh) 平台批量获取所有公开的 Agent 技能，解析其真实存储路径，并将所有技能文件夹下载到本地统一目录结构中。

**核心文件**：

| 文件 | 职责 |
|------|------|
| `spiders/skills_discovery_spider.py` | Phase 1: API Discovery → skills_tree:tasks |
| `spiders/skills_tree_spider.py` | Phase 2: Tree API 发现 → skills_download:tasks |
| `spiders/skills_download_spider.py` | Phase 3: git sparse checkout |
| `spiders/skills_incremental_spider.py` | Phase 4a: 增量更新检测 |
| `utils/tree_matcher.py` | 共享 9 类模糊匹配引擎 |
| `pipelines/skills_pipeline.py` | 管道：CSV 生成 + 空目录创建 |
| `scripts/run_incremental_watcher.py` | Phase 4: 增量监控编排脚本 |
| `task1.MD` | 任务全部文档 |

**数据流**：
```
┌──────────────────────────────────────────────────────────────────────┐
│ Phase 1 (skills_discovery)         Phase 2 (skills_tree)                   │
│ skills.sh API 49页             Redis → Tree API                      │
│   → 按仓库缓冲                  → 9类匹配 SKILL.md                    │
│   → skills_tree:tasks          → skills_download:tasks               │
│                                    ↕ 生产者-消费者并发                  │
│                              Phase 3 (skills_download)               │
│                              Redis → git sparse checkout             │
│                              → Skills/ 目录                           │
│                                    ↓                                  │
│                              Phase 4 (skills_incremental)            │
│                              skills.sh API 对比 skills:known         │
│                              → 新技能推入 skills_tree:tasks          │
│                              → 触发 Phase 2+3 增量处理               │
│                              → loop (默认 30 分钟间隔)               │
└──────────────────────────────────────────────────────────────────────┘
```

**URL → GitHub 路径映射**：
```
API source:  {owner}/{repo}/{skill_name}
  ↓ 拆分 + 拼接
Tree API:    api.github.com/repos/{owner}/{repo}/git/trees/{branch}?recursive=1
Git Clone:   https://github.com/{owner}/{repo}.git → sparse checkout skills/{name}/
```

**关键技术细节**：
- API 分页 `/api/skills/all-time/{0..48}` 共 49 页，提供 installs / weeklyInstalls 等指标
- 支持 9 大类仓库目录结构匹配（A-K 类），含规范化名匹配、词元 Jaccard、Levenshtein 模糊匹配
- 约 27% 技能的 API 名与 repo 目录名不一致，需 Tree API + 多策略模糊匹配纠正
- **文件发现三层策略**：
  1. Tree API 递归扫描仓库目录树（需 Token，5000 req/h）
  2. 截断 Tree 的深度探索 + 根目录非递归 Tree 兜底
  3. 孤儿 SKILL.md 反向匹配 + 嵌套技能目录探索
- **git clone 保护**：
  - `git ls-remote --heads` 预检分支是否存在，避免 `--sparse -b` 在分支不存在时 hang 60s
  - 多 URL 重试（Token → 无认证）
  - 断裂符号链接自动检测 + sparse-checkout add 修复
- CSV 字段：Skill Name, Source Repository, Target GitHub Path, All Time Installs, 24h Installs, Trending %, Is Official
- **三个阶段完全解耦**，通过 Redis 队列异步通信，每阶段可独立 Scale Out
- `TreeMatcher` 共享匹配逻辑在 `utils/tree_matcher.py` 中，三爬虫共用

**已修复的 Bug**：
- **增量推送丢失技能**（2026-06-28）：旧版 `_push_repos_to_tree_queue()` 每 10 页增量推送，已推送过的仓库新发现的技能被静默丢弃。修复：改为 API 全部完成后一次性推送所有仓库（含完整技能列表），Phase 1 产出 1223 个仓库任务（含全部 9547 技能），而非 90 万+ 单技能任务。
- **`⚠` UnicodeEncodeError**（2026-06-28）：`print("⚠ ...")` 在 Windows GBK 终端抛出 `UnicodeEncodeError`（U+26A0 无法编码），导致 19 次 Spider error，截断仓库技能全部丢失。修复：`settings.py` 中 `sys.stdout.reconfigure(encoding="utf-8")`，所有 `print()` 替换为 `self.logger.*()`。

**运行说明**：
```bash
# Phase 1 + Phase 2 本地执行（需要 SSH 隧道）
bash scripts/tunnel.sh start                            # 启动 Redis 隧道
scrapy crawl skills_discovery                           # Phase 1（本地）
scrapy crawl skills_tree                                # Phase 2（本地）
# Phase 3 远程执行（Skills 保留远程，日志通过 scp 回传）
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh \
  --workers 8 --max-idle 600"

# 回传日志到本地
scp linux-dev:/root/dataGet_output/logs/phase3_latest.log ./logs/remote/

# 生产者-消费者模式（Phase 2 本地 + Phase 3 远程并发）
scrapy crawl skills_discovery                           # Phase 1
# 先通过 SSH 在远程启动 Phase 3 消费者
ssh linux-dev "cd /root/dataGet && nohup bash scripts/run_remote_phase3.sh \
  --workers 8 --max-idle 1800 > /tmp/phase3.log 2>&1 &"
sleep 5
# 再启动本地 Phase 2 生产者
scrapy crawl skills_tree

# 测试（限制数量）
scrapy crawl skills_discovery -a max_skills=50
scrapy crawl skills_tree
bash scripts/tunnel.sh start                            # 确保隧道运行中
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh \
  --workers 4 --max-idle 120 --output /tmp/test_output"
```

---

### Phase 4: 增量更新检测 ✅

**目标**：Phase 3 完成后启动持续监控，定期检测 skills.sh API 的新增技能并自动触发增量下载。

**核心原理**：
- Redis Set `skills:known` 存储所有已知技能的 `{source}/{skillId}` 键
- 首次增量运行时从 `metadata.csv` 种子化 `skills:known`
- 每次检测：获取 API 全部 49 页，对比 `skills:known`，新技能缓冲到仓库推送至 `skills_tree:tasks`
- 检测到新任务后自动触发 Phase 2 (skills_tree) + Phase 3 (skills_download)

**启动时机**：
- Phase 3 队列 `skills_download:tasks` 为空
- Phase 3 processing 集合 `skills_download:processing` 为空
- Phase 3 进程已退出（编排脚本中 `subprocess.wait()` 确认）

**核心文件**：

| 文件 | 职责 |
|------|------|
| `spiders/skills_incremental_spider.py` | Phase 4a: API 检测 → 对比 skills:known → 推送新任务 |
| `scripts/run_incremental_watcher.py` | 持续循环编排：Phase 4a → Phase 2 → Phase 3 |

**Redis Key**：
- `skills:known` — Set，已知技能 `{source}/{skillId}` 集合（从 metadata.csv 种子化）

**运行方式**：
```bash
# 单次增量检测
scrapy crawl skills_incremental

# 持续监控（推荐）
python scripts/run_incremental_watcher.py                       # 默认 30 分钟间隔
python scripts/run_incremental_watcher.py --once                # 单次检测
python scripts/run_incremental_watcher.py --interval 300        # 5 分钟间隔
python scripts/run_incremental_watcher.py --max-skills 100      # 单轮上限

# 持续监控 + 远程 Phase 3（推荐）
python scripts/run_incremental_watcher.py --remote-phase3 --interval 1800
```

**"9000 + 500" 模拟场景**：
```
Phase 1 -a max_skills=9000  →  metadata.csv 仅含 9000 条
Incremental Watcher 首次运行 → seeds skills:known from metadata.csv (9000)
API 返回 ~9500 条            →  ~500 不在 skills:known → 被检测为"新"
→ 触发 mini Phase 2 + 3      →  这 500 个技能被下载
```

---

## 监控与基础设施

### Docker 服务栈
```bash
docker compose up -d                           # 启动所有服务
docker compose up -d --scale worker=4 worker   # 扩展 Worker
docker compose up -d --profile full            # 含 scheduler + worker 完整模式
```

| 服务 | 端口 | 说明 |
|------|------|------|
| Redis | 6379 | 分布式队列、去重、限速计数 |
| Prometheus | 9090 | 指标采集（30 天保留） |
| Grafana | 3000 | 可视化面板（admin/admin） |
| MinIO | 9000/9001 | 对象存储（minioadmin/minioadmin） |
| Worker | 9100 | Prometheus 指标端口 |

### Grafana Dashboard
- 面板 `crawler-dashboard.json` 通过 provisioning 自动加载
- 包含：爬取速率、Item 产出、错误率、队列深度、在线 Workers、GitHub API 配额
- 支持按 Worker / 爬虫名称过滤

### Prometheus 指标
- `crawler_pages_total{spider, status, worker}` — 页面爬取计数（含 API + Tree API）
- `crawler_items_total{spider, type, worker}` — Item 产出计数（仅 skills_discovery）
- `crawler_queue_depth{spider, queue, worker}` — Redis 队列深度（skills_tree:tasks / skills_download:tasks）
- `ratelimit_remaining{api, worker}` — GitHub API 剩余配额
- `worker_count{spider}` — 在线 Worker 数

### 爬虫 Worker 角色
- **discovery**（`skills_discovery`）：Phase 1 — skills.sh API 49 页 → 按仓库缓冲 → 推送 `skills_tree:tasks`
- **tree**（`skills_tree`）：Phase 2 — Redis 消费者 → Tree API 递归发现 + 9 类匹配 → 推送 `skills_download:tasks`
- **download**（`skills_download`）：Phase 3 — Redis 消费者 → git sparse checkout → Skills/ 目录

三阶段通过 Redis 队列异步通信，每个角色可独立水平扩展（N 个 tree worker + N 个 download worker），
所有 Worker 的 Prometheus 指标统一由 Grafana 面板展示。

## 开发指南

- Python 版本：3.10+
- 首次使用安装依赖：`pip install -r requirements.txt`
- 敏感信息（GitHub Token 等）通过 `.env` 文件或环境变量传入，不要提交到 git
- GitHub API 未认证时限制 60 req/hour，可通过设置 `GITHUB_TOKEN` 环境变量提升
- 测试文件放在 `tests/` 目录，命名 `test_*.py`，运行：`python -m pytest tests/`
- `scripts/test_skills_api.py` 需 `SKILLS_API_KEY` 环境变量（或 `--api-key` 参数）

### 代码修改测试规范
- **代码修改后，未经用户提示不得运行全量测试**（如完整的 Phase 1+2+3 全量爬取），以免过早消耗 API 限额和 token 额度
- 代码修改后的验证应使用局部测试或小规模测试（如 `-a max_skills=20`），经用户确认后再进行全量运行

### 工作收尾规范
- **总结工作时，必须将本次的修改同步更新到 CLAUDE.md、memory 等基础文件内**（如新增文件、修复的 Bug、架构变更），确保下一次会话能拿到正确的上下文
- **总结工作时，必须关闭由本项目开启的一切应用**（SSH 隧道、Docker 容器、后台 watcher 进程等），避免资源泄漏和孤儿进程残留

### Windows 编码说明
- Git Bash 下 Python 检测 `sys.stdout.encoding` 为 `gbk`（codepage 936），`print()` 输出中文/Unicode 字符时会乱码或抛出 `UnicodeEncodeError`
- `settings.py` 启动时自动执行 `sys.stdout.reconfigure(encoding="utf-8")` 修复
- 所有爬虫代码中已禁用 `print()`，统一使用 `self.logger.*()` — 同时写入日志文件和终端
- **禁止在爬虫代码中使用 `print()` 输出中文或 Unicode 字符（如 ⚠）**，一律用 `self.logger.info()`/`.warning()`

### 孤儿进程清理
- `run_in_background` 启动的后台进程在 Shell 关闭后可能变为孤儿进程（PPID=1），持续向 Redis 写入数据
- 这些进程会导致 Phase 1 被多次并行执行 → API 429 限流 → Phase 2/3 重复消费 → 无限循环
- **运行前检查**：`ps aux | grep -E '(python|scrapy)' | grep -v grep`
- **强制清理**：`ps aux | grep -E '(python|scrapy)' | grep -v grep | awk '{print $1}' | xargs kill -9`
  - Windows/Git Bash 下 PID 在**第 1 列**，Linux 在第 2 列，注意区分

## 运行记录 (RunRecorder)

每次运行（单 Phase 或全流程）的结果通过 `utils/run_recorder.py` 记录到 `run_logs/` 目录。

### 输出文件

| 文件 | 格式 | 说明 |
|------|------|------|
| `run_logs/{run_id}.json` | JSON | 完整运行记录（各阶段起止时间、耗时、统计数据） |
| `run_logs/SUMMARY.md` | Markdown 表格 | 所有运行的汇总对比表（每行一次运行） |

### 用法

```python
# 在编排脚本中记录运行
from utils.run_recorder import RunRecorder

recorder = RunRecorder(config={"clone_workers": 8, "max_idle": 600})

recorder.phase_start("skills_discovery")
# ... 运行 Phase 1 ...
recorder.phase_end("skills_discovery", skills_found=9547, repos_found=1223)

recorder.phase_start("skills_tree")
# ... 运行 Phase 2 ...
recorder.phase_end("skills_tree", repos_processed=1223, skills_matched=8551)

recorder.phase_start("skills_download")
# ... 运行 Phase 3 ...
recorder.phase_end("skills_download", ok=4225, skip=1720, fail=8,
                   total_skills=8541, disk_size_gb=1.3)

recorder.phase_start("skills_incremental")
# ... 运行 Phase 4 ...
recorder.phase_end("skills_incremental", new_skills=50)

recorder.finalize()
```

```bash
# 命令行查看历史记录
python -m utils.run_recorder list          # 列出最近运行
python -m utils.run_recorder show <run_id> # 查看某次详情
```

### 记录字段说明

| 阶段 | 可用统计字段 |
|------|-------------|
| skills_discovery | `skills_found`, `repos_found` |
| skills_tree | `repos_processed`, `skills_matched` |
| skills_download | `ok`, `skip`, `fail`, `total_skills`, `disk_size_gb` |
| skills_incremental | `new_skills` |

### 在增量 Watcher 中使用参考

`run_incremental_watcher.py` 和未来的编排脚本可以导入 `RunRecorder`，在每个阶段前后调用 `phase_start()` / `phase_end()`，最后 `finalize()` 输出到 `run_logs/`。

### Token 优先级
1. 环境变量 `GITHUB_TOKEN`
2. `.env` 文件中的 `GITHUB_TOKEN`

### Token 剩余配额查询
```bash
# 查询当前生效的 GITHUB_TOKEN 剩余配额
python scripts/check_token.py

# 查询指定 token
python scripts/check_token.py --token ghp_xxxxx
```

### 分布式运行注意事项

**SCRAPY_DISTRIBUTED 适用范围**：
- `SCRAPY_DISTRIBUTED=1` 启用 scrapy-redis 调度器，**只能用于 discovery（Phase 1）**
- tree（Phase 2）和 download（Phase 3）**不要设置** `SCRAPY_DISTRIBUTED=1`，它们有自己的 BLPOP + SADD 分布式消费逻辑
- scrapy-redis 调度器会绕过 `start_requests()`，导致 BLPOP 生成器永不执行

**Scrapy 版本限制**：
- Docker 中 Scrapy >=2.14.0 会重构 `start_requests()` 为异步迭代，导致阻塞式 BLPOP 生成器不被调用
- `requirements.txt` 已锁定 `scrapy>=2.11.0,<2.14.0`
- 本地开发环境（Scrapy 2.12.x）不受影响

**Docker 运行流程**：

### 方式 A：本地 Phase 1+2 + 远程 Phase 3（推荐）

```bash
# === Terminal 1: 启动 SSH 隧道（保持运行） ===
bash scripts/tunnel.sh start

# === Terminal 2: 执行全流程 ===
# 1. Phase 1: API Discovery（本地）
scrapy crawl skills_discovery

# 2. Phase 2: Tree API 匹配（本地）
scrapy crawl skills_tree

# 3. Phase 3: 在远程 Linux 上执行 git sparse checkout（Skills 保留远程）
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh --workers 8 --max-idle 600"

# 4. 回传远程日志到本地 logs/remote/
scp linux-dev:/root/dataGet_output/logs/phase3_latest.log ./logs/remote/

# 5. （可选）启动增量监控
python scripts/run_incremental_watcher.py --remote-phase3 --interval 1800
```

### 方式 B：生产者-消费者并发（Phase 2 本地 + Phase 3 远程）

```bash
# 1. 启动 SSH 隧道
bash scripts/tunnel.sh start

# 2. Phase 1: API Discovery（本地）
scrapy crawl skills_discovery

# 3. 远程启动 Phase 3 消费者（后台）
ssh linux-dev "cd /root/dataGet && nohup bash scripts/run_remote_phase3.sh \
  --workers 8 --max-idle 1800 > /tmp/phase3.log 2>&1 &"

# 4. 本地启动 Phase 2 生产者（Tree API 匹配）
# 每完成一个仓库，立即推送到 skills_download:tasks，Phase 3 实时消费
scrapy crawl skills_tree

# 5. 等待 Phase 3 完成（空闲超时自动退出）
# 6. 回传日志
scp linux-dev:/root/dataGet_output/logs/phase3_latest.log ./logs/remote/
```

### 方式 C：增量监控模式（持续运行）

```bash
# 1. 启动 SSH 隧道
bash scripts/tunnel.sh start

# 2. 首次全量运行
scrapy crawl skills_discovery
scrapy crawl skills_tree
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh --workers 8 --max-idle 600"

# 3. 启动增量监控（每 30 分钟检测新技能，自动触发远程 Phase 3 + 回传日志）
python scripts/run_incremental_watcher.py --remote-phase3 --interval 1800

# 查看本地已回传的远程日志
ls -la logs/remote/

# 查看远程 Phase 3 日志（ssh 直连）
ssh linux-dev "tail -f /root/dataGet_output/logs/phase3_latest.log"

# 查看 Watcher 日志（Terminal 2）
# （运行 watcher 的终端直接输出）
```

### 方式 D：基础设施管理

```bash
# 启动 Docker 基础设施（Redis / Prometheus / Grafana）
docker compose up -d redis prometheus grafana minio

# 启动 SSH 隧道
bash scripts/tunnel.sh start

# 停止隧道
bash scripts/tunnel.sh stop

# 查看隧道状态
bash scripts/tunnel.sh status
```
