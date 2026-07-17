# dataGet

基于 Python Scrapy 的分布式爬虫，从 [skills.sh](https://skills.sh) 平台批量获取所有公开的 Agent 技能，解析其真实 GitHub 存储路径。Phase 1+2 本地执行发现与匹配，Phase 3 通过 Redis 队列驱动远程 Linux 机器执行 git sparse checkout（Skills 数据文件保留在远程，仅日志回传本地）。

---

## 架构

三阶段流水线架构，阶段间通过 Redis 队列异步通信。Phase 1+2 本地执行，Phase 3 远程 Linux 执行（Skills 保留远程，仅日志回传）：

```
skills.sh API (49 页)
      │
      ▼ Phase 1: API Discovery (skills_discovery) [本地]
      │  按仓库缓冲技能 → 推送 skills_tree:tasks
      ▼
    Phase 2: Tree API 匹配 (skills_tree) [本地]
      │  GitHub Tree API 递归扫描 + 9 类模糊匹配
      │  推送 skills_download:tasks
      ▼
    Phase 3: git sparse checkout (skills_download) [远程 Linux]
      │  git clone --depth 1 --sparse → Skills/（保留远程）
      ▼
  logs/remote/  ← scp 回传远程日志
  Local_Agent_Skills_Dataset/
    └── metadata.csv     ← Phase 1 本地生成
```

## 快速开始（SSH 隧道 + 远程 Phase 3 — 推荐）

```bash
# 1. 启动基础设施（Redis）
docker compose up -d redis

# 2. 启动 SSH 隧道（连接远程 Linux 开发机）
bash scripts/tunnel.sh start

# 3. Phase 1: API Discovery
scrapy crawl skills_discovery

# 4. Phase 2: Tree API 匹配
scrapy crawl skills_tree

# 5. Phase 3: 远程 Linux 上执行 git sparse checkout
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh --workers 8 --max-idle 600"

# 6. 增量监控（持续检测新技能）
python scripts/run_incremental_watcher.py --remote-phase3 --interval 1800
```

### 监控面板

启动脚本会自动打开 Grafana 面板 **http://localhost:3000**（admin/admin），也可手动访问。预置监控面板包含：

| 面板 | 说明 |
|------|------|
| 爬取速率 | 页面/分钟趋势（按 Worker/爬虫过滤） |
| 队列深度 | skills_tree:tasks / skills_download:tasks 积压 |
| GitHub API 配额 | 剩余请求数实时监控 |
| Skills 下载进度 | 累计 OK/Fail/Skip + 实时速率 |
| 成功率 | OK/(OK+Fail) 百分比 |
| Cloning In Progress | 当前正在克隆的仓库数 |

## 本地运行

### 环境要求

- Python 3.10+
- Redis（Docker `docker compose up -d redis`）
- Git 2.25+
- SSH 访问远程 Linux 开发机（Phase 3 在该机器上运行，利用 Linux 原生 git 性能）
- Docker（仅用于 Redis / Prometheus / Grafana 等基础设施）

### 安装

```bash
pip install -r requirements.txt
```

### 配置 GitHub Token

```bash
# 方式 A：环境变量
export GITHUB_TOKEN=ghp_xxxxx

# 方式 B：.env 文件（自动加载，已 gitignore）
echo 'GITHUB_TOKEN=ghp_xxxxx' > .env
```

未设置 Token 时 GitHub API 限制 60 req/h，设置后提升至 5000 req/h。

### 运行

```bash
# 0. 启动 SSH 隧道（Redis RemoteForward → 远程 :16379 → 本地 :6379）
bash scripts/tunnel.sh start

# Phase 1: API 发现（skills.sh 49 页 → Redis）[本地]
scrapy crawl skills_discovery

# Phase 2: Tree API 发现（GitHub Tree API → 9 类匹配）[本地]
scrapy crawl skills_tree

# Phase 3: 远程 Linux 上 git sparse checkout [远程，Skills 保留远程]
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh --workers 8 --max-idle 600"

# 回传日志到本地
scp linux-dev:/root/dataGet_output/logs/phase3_latest.log ./logs/remote/

# 生产者-消费者模式（Phase 2 本地 + Phase 3 远程并发）
ssh linux-dev "cd /root/dataGet && nohup bash scripts/run_remote_phase3.sh \
  --workers 8 --max-idle 1800 > /tmp/phase3.log 2>&1 &"
sleep 5
scrapy crawl skills_tree

# 增量监控（持续检测 + 远程 Phase 3，自动回传日志）
python scripts/run_incremental_watcher.py --remote-phase3 --interval 1800
```

### Phase 3 输出目录说明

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

## 输出目录结构

```
Local_Agent_Skills_Dataset/
├── metadata.csv              # 全部技能元数据（名称、来源仓库、安装量、趋势）
└── Skills/
    ├── {owner-repo_skill-name}/
    │   ├── SKILL.md          # 技能主文件
    │   ├── rules/
    │   └── ...               # 仓库中该技能目录的完整文件
    └── ...
```

### metadata.csv 字段

| 字段 | 说明 |
|------|------|
| Skill Name | 技能显示名称 |
| Source Repository | 来源仓库（Owner/Repo） |
| Target GitHub Path | GitHub 拉取路径 |
| All Time Installs | 历史总安装量 |
| 24h Installs | 近 24 小时安装量 |
| Trending % | 周同比变化率 |
| Is Official | 官方认证 |

## 在全新机器上部署

### 本地机器（Windows，执行 Phase 1+2）

#### 步骤 1：基础环境

```bash
# Python 3.10+（确认版本）
python --version

# Git 2.25+（稀疏检出需要）
git --version
```

#### 步骤 2：克隆项目并安装依赖

```bash
git clone <仓库地址> dataGet
cd dataGet
pip install -r requirements.txt
```

#### 步骤 3：配置 SSH 连接远程 Linux 机器

编辑 `~/.ssh/config`，追加：

```
Host linux-dev
  HostName <远程机器IP>
  User root
  Port <SSH端口>
  IdentityFile ~/.ssh/id_rsa  # 或你的私钥路径
  TCPKeepAlive yes
  ServerAliveInterval 30
```

验证连接：

```bash
ssh linux-dev "hostname"
```

#### 步骤 4：配置 GitHub Token

```bash
# 在项目根目录创建 .env 文件
echo 'GITHUB_TOKENS=ghp_token1,ghp_token2' > .env
```

支持多 Token 轮询（逗号分隔），未设置时限制 60 req/h，设置后 5000 req/h 每个 Token。

#### 步骤 5：启动 Redis

**选项 A — Docker（推荐）**：

```bash
docker compose up -d redis
```

**选项 B — 原生 Windows Redis**：

下载 Redis for Windows 或通过 WSL 启动：

```bash
# WSL Ubuntu
wsl --install -d Ubuntu
wsl sudo apt install redis-server
wsl sudo service redis-server start
# 确认 Redis 在 localhost:6379 监听
```

#### 步骤 6：验证本地环境

```bash
# 验证 Redis
python -c "import redis; redis.from_url('redis://localhost:6379/0').ping(); print('Redis OK')"

# 验证 GitHub Token 数
python -c "from utils.github_token import token_count; print(f'Token 数: {token_count()}')"
```

---

### 远程 Linux 机器（执行 Phase 3）

#### 步骤 1：同步代码与依赖

```bash
# 从本地推送或直接在远程 clone
cd /root
git clone <仓库地址> dataGet
cd dataGet
pip install -r requirements.txt
```

#### 步骤 2：配置 .env（与本地相同的 Token）

```bash
echo 'GITHUB_TOKENS=ghp_token1,ghp_token2' > .env
```

#### 步骤 3：创建输出目录

```bash
mkdir -p /root/dataGet_output/Skills /root/dataGet_output/logs
```

#### 步骤 4：验证远程环境

```bash
# 验证 Python + Git
python --version
git --version

# 验证通过 SSH 隧道能连本地 Redis（隧道启动后才能测试）
redis-cli -h localhost -p 6379 PING
```

---

### 运行全流程

```bash
# Terminal 1：启动 SSH 隧道（保持运行）
bash scripts/tunnel.sh start

# Terminal 2：三阶段执行
scrapy crawl skills_discovery       # Phase 1（本地）
scrapy crawl skills_tree            # Phase 2（本地）
ssh linux-dev "cd /root/dataGet && bash scripts/run_remote_phase3.sh \
  --workers 8 --max-idle 600"      # Phase 3（远程）

# 增量监控（持续运行）
python scripts/run_incremental_watcher.py --remote-phase3 --interval 1800
```

## 性能参考

| 规模 | Phase 1 | Phase 2 | Phase 3 | 总计 |
|------|:-------:|:-------:|:-------:|:----:|
| 1000 skills | ~1.5 min | ~3 min | ~5 min | **~10 min** |
| 2000 skills | ~1.5 min | ~8 min | ~12 min | **~21 min** |
| 全量 ~9600 | ~5 min | ~30 min | ~45 min | **~80 min** |

## 文件说明

| 文件 | 职责 |
|------|------|
| `spiders/skills_discovery_spider.py` | Phase 1: API Discovery → Redis |
| `spiders/skills_tree_spider.py` | Phase 2: Tree API 发现 |
| `spiders/skills_download_spider.py` | Phase 3: git sparse checkout |
| `utils/tree_matcher.py` | 9 类模糊匹配引擎 |
| `pipelines/skills_pipeline.py` | CSV 生成 + 下载进度监控 |
| `middlewares/metrics_middleware.py` | Prometheus 指标暴露 |
| `middlewares/distributed.py` | 队列深度/GitHub 配额/分片中间件 |
| `scripts/tunnel.sh` | SSH 隧道管理（Redis + Prometheus） |
| `scripts/run_remote_phase3.sh` | 远程 Phase 3 执行脚本 |
| `scripts/check_token.py` | GitHub Token 余额查询 |
