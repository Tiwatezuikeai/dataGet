# 分布式爬虫完全指南

> 从原理到实战，完整讲解分布式爬虫架构设计
> 以 dataGet 项目为例，贯穿所有知识点

---

## 目录

1. [分布式爬虫概述](#1-分布式爬虫概述)
2. [核心挑战与设计目标](#2-核心挑战与设计目标)
3. [架构模式详解](#3-架构模式详解)
4. [消息队列选型](#4-消息队列选型)
5. [请求调度机制](#5-请求调度机制)
6. [分布式去重](#6-分布式去重)
7. [速率限制与流量控制](#7-速率限制与流量控制)
8. [任务分片与一致性哈希](#8-任务分片与一致性哈希)
9. [Worker 角色分离](#9-worker-角色分离)
10. [监控与可观测性](#10-监控与可观测性)
11. [数据一致性与幂等性](#11-数据一致性与幂等性)
12. [容器化部署](#12-容器化部署)
13. [实战：从单机到分布式迁移](#13-实战从单机到分布式迁移)
14. [生产环境最佳实践](#14-生产环境最佳实践)
15. [常见问题与面试题](#15-常见问题与面试题)

---

## 1. 分布式爬虫概述

### 1.1 什么是分布式爬虫

**分布式爬虫** 是将爬取任务分散到多台机器（节点）上协同执行的系统。与单机爬虫不同，分布式爬虫通过协调多个节点实现：

- **任务共享**：多个节点从同一个任务池中领取 URL，各自独立爬取
- **去重协作**：所有节点共享去重判断，避免同一 URL 被重复爬取
- **数据汇总**：各节点爬取的数据汇聚到同一存储系统
- **水平扩展**：增加节点即可线性提升爬取能力

```
                      ┌─────────────────┐
                      │   任务调度中心    │  (Redis / RabbitMQ / Kafka)
                      │   (URL 队列)     │
                      └────────┬────────┘
                               │
            ┌──────────────────┼──────────────────┐
            ▼                  ▼                  ▼
       ┌────────┐        ┌────────┐        ┌────────┐
       │ Node 1 │        │ Node 2 │        │ Node N │
       │ Scrapy │        │ Scrapy │  ...   │ Scrapy │
       └───┬────┘        └───┬────┘        └───┬────┘
           │                 │                  │
           └─────────────────┼──────────────────┘
                             ▼
                      ┌──────────────┐
                      │  数据存储     │  (对象存储 / 数据库)
                      └──────────────┘
```

### 1.2 单机 vs 分布式

| 维度 | 单机爬虫 | 分布式爬虫 |
|------|---------|-----------|
| **并发能力** | 受单机 CPU/内存/带宽限制 | 可水平扩展至 N 台机器 |
| **爬取速度** | 受限于单机性能上限 | 理论上 N 倍线性提升 |
| **容错性** | 进程崩溃 = 任务全部丢失 | 单节点故障不影响整体 |
| **任务持久化** | 队列在内存中，重启丢失 | 队列在 Redis 中，可断点续爬 |
| **IP 分散** | 单 IP 易被反爬封锁 | 多 IP 降低被封概率 |
| **管理复杂度** | 简单，单节点管理 | 需要编排系统（Docker/K8s） |
| **适用规模** | 千级 ~ 百万级 URL | 百万级 ~ 十亿级 URL |

### 1.3 何时需要分布式

不是所有爬虫都需要分布式架构。以下情况应考虑：

1. **爬取规模大**：URL 数量在百万级以上，单机需要数天甚至数周才能完成
2. **时效要求高**：需要在短时间内完成全量爬取（如几小时内）
3. **反爬策略严格**：需要多 IP 轮换、分布式代理池
4. **高可用要求**：爬虫需要 7×24 运行，不能因为单点故障中断
5. **API 配额有限**：如 GitHub API 未认证时 60 req/h，多节点可线性扩展可用配额

> **反例**：如果只有几千个 URL、时效宽松、单机几分钟就能跑完，就不需要分布式。

#### dataGet 案例

dataGet 项目从 skills.sh 平台爬取 Agent 技能，面临以下挑战：

```python
# 单机模式痛点（settings.py）
CONCURRENT_REQUESTS = 8           # 并发有限
DOWNLOAD_DELAY = 0.5              # 需要延迟避免被封
# GitHub API 未认证时仅 60 req/h，认证后 5000 req/h
# 约 20,000 个技能，单机 git clone 需要数小时
```

分布式化后，多 Worker 并行爬取可将时间从数小时缩短到几十分钟。

---

## 2. 核心挑战与设计目标

### 2.1 核心挑战

| 挑战 | 描述 | 解决方案 |
|------|------|---------|
| **任务调度** | 如何将 URL 分配给多个 Worker，避免争抢和遗漏 | Redis 队列 + 原子弹出 |
| **请求去重** | 多个 Worker 如何判断 URL 是否已被爬取 | Redis Set / Bloom Filter |
| **速率限制** | 如何控制全局请求速率，避免触发反爬 | 令牌桶 / 滑动窗口 |
| **数据一致** | 多 Worker 写入同一存储如何保证不冲突 | 幂等性设计 + 分片输出 |
| **监控告警** | 如何实时掌握集群状态 | Prometheus + Grafana |
| **优雅降级** | 部分节点故障时系统如何处理 | 心跳检测 + 任务超时重入 |

### 2.2 设计原则

**1. 无共享架构（Shared-Nothing）**

每个 Worker 独立运行，不共享内存/文件系统，仅通过消息队列通信：

```
Worker A 的内存    Worker B 的内存    Worker C 的内存
     │                  │                  │
     └──────────────────┼──────────────────┘
                        ▼
                   Redis 队列
              (唯一的共享状态)
```

**2. 数据与计算分离**

```
┌──────────────┐    ┌──────────────┐    ┌──────────────┐
│  Spider      │    │  Pipeline    │    │  存储        │
│  (爬取+解析)  │ →  │  (清洗+转换)  │ →  │  (CSV/DB/S3) │
└──────────────┘    └──────────────┘    └──────────────┘
   可分布式扩展         可分布式扩展         可独立扩展
```

**3. 幂等性**

同一请求被多次处理产生相同结果。这是分布式系统中最关键的设计原则。

**4. 优雅降级**

部分节点故障不影响整体任务推进。降级路径：

```
Git Clone 失败 → 跳过并记录失败原因 → 输出日志
```

---

## 3. 架构模式详解

### 3.1 主从模式（Master-Worker）

一个 Master 节点负责任务调度和分发，多个 Worker 节点执行爬取。

```
         ┌──────────┐
         │  Master  │  ←─ 负责任务调度、去重、监控
         │  Scheduler│
         └────┬─────┘
              │ 分配任务
     ┌────────┼────────┐
     ▼        ▼        ▼
 ┌──────┐ ┌──────┐ ┌──────┐
 │Worker│ │Worker│ │Worker│  ←─ 只负责爬取和解析
 │   1  │ │   2  │ │   N  │
 └──────┘ └──────┘ └──────┘
```

**优点**：架构清晰，Master 集中管控
**缺点**：Master 单点瓶颈，Master 故障则整个系统不可用
**适用**：中小规模集群（< 50 节点）

### 3.2 对等模式（Peer-to-Peer）

所有节点对等，通过分布式协调服务（如 ZooKeeper）协商任务分配。

```
 ┌──────┐    ┌──────┐    ┌──────┐
 │ Peer │◄──►│ Peer │◄──►│ Peer │
 │  1   │    │  2   │    │  N   │
 └──────┘    └──────┘    └──────┘
     ▲          ▲            ▲
     └──────────┼────────────┘
                ▼
          ┌──────────┐
          │ ZooKeeper │  ←─ 协调服务
          └──────────┘
```

**优点**：无单点故障，高可用
**缺点**：实现复杂，协调开销大
**适用**：大规模集群（100+ 节点），如百度的爬虫系统

### 3.3 消息队列模式（推荐）

基于消息队列（Redis / RabbitMQ / Kafka）解耦任务生产和消费。

```
 ┌──────────────┐     ┌──────────────┐
 │  URL 生产者   │ ──→ │  消息队列     │ ←── ┌─────────┐
 │  (Spider)    │     │  (Redis)     │ ──→ │ Worker  │
 └──────────────┘     └──────────────┘     │  池     │
                                            └─────────┘
```

**优点**：生产者和消费者完全解耦，可独立扩缩容
**缺点**：需要额外维护消息队列组件
**适用**：大多数分布式爬虫场景

#### dataGet 的消息队列模式

dataGet 使用 Redis List 作为消息队列，通过 `lpush`（生产者）和 `brpop`（消费者）实现：

```python
# 生产者：seed_redis.py 注入 API 分页 URL
redis_client.lpush("skills_discovery:start_urls",
    "https://www.skills.sh/api/skills/all-time/0")

# 消费者：Scrapy-Redis Scheduler 自动从队列中 brpop 取出 URL
# (由 scrapy_redis.scheduler.Scheduler 内部实现)
```

**两种队列设计**：

```
Queue 1: skills_discovery:start_urls  ──→ discovery Worker 消费（API 分页）
Queue 2: skills_download:tasks         ──→ download Worker 消费（git clone 任务）
```

队列深度可通过中间件上报到 Prometheus：

```python
# middlewares/distributed.py
QUEUE_DEPTH = Gauge("crawler_queue_depth", "Redis queue depth", ["spider", "queue"])

def _report_queue_depth(self, spider):
    r = spider._redis
    for queue_name in ["skills_discovery:start_urls", "skills_download:tasks"]:
        depth = r.llen(queue_name)
        QUEUE_DEPTH.labels(spider=spider.name, queue=queue_name).set(depth)
```

---

## 4. 消息队列选型

### 4.1 Redis

| 特性 | 说明 |
|------|------|
| **数据结构** | List (队列), Set (去重), Sorted Set (优先级/滑动窗口) |
| **持久化** | RDB/AOF，重启不丢数据 |
| **原子操作** | LPUSH/RPOP, SADD, INCR 等均原子 |
| **性能** | 单机 ~10 万 ops，满足爬虫需求 |
| **适用** | 中小规模爬虫，任务量 < 1000 万 |

**Redis 作为队列的核心操作**：

```python
# 生产者
redis.lpush("queue:urls", url)       # O(1)
# 消费者（阻塞）
url = redis.brpop("queue:urls", timeout=30)  # O(1)，阻塞等待

# 去重
added = redis.sadd("dupefilter:seen", fingerprint)  # 返回 1=新，0=重复
# 队列长度（监控）
size = redis.llen("queue:urls")
```

### 4.2 RabbitMQ

| 特性 | 说明 |
|------|------|
| **协议** | AMQP，支持 ACK 确认机制 |
| **路由** | Exchange 支持 topic/direct/fanout 多种路由 |
| **持久化** | 消息可持久化到磁盘 |
| **适用** | 需要可靠投递、复杂路由规则的场景 |

### 4.3 Kafka

| 特性 | 说明 |
|------|------|
| **吞吐** | 百万级 msg/s，适合超大规模 |
| **分区** | 天然支持分区并行消费 |
| **回溯** | 消息可回溯重放 |
| **适用** | 超大规模爬虫（> 1 亿 URL），数据流管道 |

### 4.4 选型对比

| 特性 | Redis | RabbitMQ | Kafka |
|------|-------|----------|-------|
| 吞吐量 | ~10 万/s | ~1 万/s | ~100 万/s |
| 持久化 | RDB/AOF | 全持久化 | 全持久化+复制 |
| 消息确认 | 无（需自行实现） | ACK 机制 | Offset 提交 |
| 复杂度 | 低 | 中 | 高 |
| 运维成本 | 低 | 中 | 高 |
| dataGet 选型 | **✓** | | |

#### dataGet 为什么选择 Redis

1. **Scrapy-Redis 原生支持**：无需额外适配代码
2. **多种数据结构**：List(队列) + Set(去重) + Sorted Set(限速) 一栈解决
3. **运维简单**：Redis 7 Alpine 镜像仅 30MB
4. **量级匹配**：dataGet 约 2 万技能、数百仓库，Redis 完全胜任

```yaml
# docker-compose.yml
redis:
  image: redis:7-alpine
  ports:
    - "6379:6379"
  healthcheck:
    test: ["CMD", "redis-cli", "ping"]
```

---

## 5. 请求调度机制

### 5.1 单机调度 vs 分布式调度

**单机 Scrapy 调度器**（默认）：

```python
class MemoryScheduler:
    """单机调度器：队列在内存中，爬虫重启即丢失"""
    def __init__(self):
        self.queue = []          # 内存队列
        self.dupefilter = set()  # 内存去重集合

    def enqueue_request(self, request):
        fingerprint = self._fingerprint(request)
        if fingerprint not in self.dupefilter:
            self.dupefilter.add(fingerprint)
            self.queue.append(request)

    def next_request(self):
        return self.queue.pop(0) if self.queue else None

    # 问题：爬虫崩溃后，queue 和 dupefilter 全部丢失
```

**分布式 Scrapy-Redis 调度器**：

```python
class RedisScheduler:
    """分布式调度器：队列和去存在 Redis 中，爬虫重启不丢失"""
    def __init__(self, redis_client):
        self.redis = redis_client
        self.queue_key = "spider:requests"
        self.dupefilter_key = "spider:dupefilter"

    def enqueue_request(self, request):
        fingerprint = self._fingerprint(request)
        # SADD 原子操作，跨 Worker 共享去重
        added = self.redis.sadd(self.dupefilter_key, fingerprint)
        if added:  # 1 = 新 URL
            self.redis.lpush(self.queue_key, self._serialize(request))

    def next_request(self):
        # brpop = 阻塞弹出，无任务时等待
        data = self.redis.brpop(self.queue_key, timeout=30)
        return self._deserialize(data) if data else None
```

### 5.2 Scrapy-Redis 调度器配置

dataGet 在分布式模式下的调度器配置：

```python
# settings.py（分布式模式下启用）
SCHEDULER = "scrapy_redis.scheduler.Scheduler"     # Redis 调度器
SCHEDULER_PERSIST = True                            # 爬虫关闭后不删除队列
SCHEDULER_FLUSH_ON_START = False                    # 启动时不清空（断点续爬）
SCHEDULER_QUEUE_CLASS = "scrapy_redis.queue.SpiderPriorityQueue"  # 优先级队列
DUPEFILTER_CLASS = "scrapy_redis.dupefilter.RFPDupeFilter"        # Redis 去重
```

**关键决策**：

| 配置 | dataGet 取值 | 原因 |
|------|-------------|------|
| `SCHEDULER_PERSIST` | `True` | 爬虫重启后不丢失队列，支持断点续爬 |
| `SCHEDULER_FLUSH_ON_START` | `False` | 不清空已有队列，避免重复注入 |
| `queue_class` | `SpiderPriorityQueue` | 基于 Redis Sorted Set，支持优先级排序 |

### 5.3 断点续爬机制

通过 `SCHEDULER_PERSIST = True`，即使所有 Worker 宕机：

```
Worker 宕机前：
  Redis 中 skills_discovery:start_urls = [url_1, url_2, ..., url_N]

重启 Worker 后：
  Scheduler 从 Redis 读取队列 → 继续爬取 → 无重复无遗漏
```

这就是 **队列持久化** 的价值——单机爬虫无法做到这一点。

---

## 6. 分布式去重

### 6.1 为什么需要分布式去重

在分布式系统中，多个 Worker 可能同时请求同一个 URL：

```
时间线：
t1: Worker A 弹出 url_1 → 开始爬取
t1: Worker B 弹出 url_1 → 也开始了！（重复！）
t2: Worker B 的请求先完成 → 存入数据库
t3: Worker A 的请求后完成 → 覆盖数据库（结果一致还好，不一致则出错）
```

去重机制确保：**一个 URL 在整个集群中只被爬取一次**。

### 6.2 请求指纹

Scrapy 使用 SHA1 指纹来唯一标识一个请求：

```python
import hashlib

def request_fingerprint(request):
    """生成请求的唯一指纹"""
    fp = hashlib.sha1()
    fp.update(request.method.encode())   # GET
    fp.update(request.url.encode())      # https://skills.sh/api/skills/all-time/0
    fp.update(request.body or b"")       # 请求体
    return fp.hexdigest()
    # 结果: "7e8c1f3d2a9b4c5e6f7a8b9c0d1e2f3a4b5c6d7e"
```

指纹的特点：
- 同一 URL + 同一方法 = 同一指纹
- 不同 URL 几乎不可能产生相同指纹（SHA1 碰撞概率 1/2^160）

### 6.3 三种去重方案

#### 方案一：Redis Set（Scrapy-Redis 默认）

```python
class RedisDupeFilter:
    """基于 Redis Set 的去重器"""

    def __init__(self, redis_client, key="dupefilter"):
        self.redis = redis_client
        self.key = key

    def request_seen(self, request):
        fp = request_fingerprint(request)
        # SADD：如果成员已存在返回 0，新添加返回 1
        # 原子操作，Worker A 和 B 同时 SADD 不会冲突
        return not self.redis.sadd(self.key, fp)

    def clear(self):
        self.redis.delete(self.key)
```

**优点**：
- 实现简单，100% 准确（无漏判）
- Redis SADD 是原子操作，并发安全

**缺点**：
- 内存占用大：每个指纹占 40 字节 + Redis 开销 ≈ 80 字节
- 2000 万 URL ≈ 1.6 GB 内存

#### 方案二：布隆过滤器（Bloom Filter）

```python
import hashlib
import math

class BloomFilter:
    """
    概率性去重器。
    特点：
      - 说"不在" → 一定不在（无漏判）
      - 说"在" → 可能在（有误判率）
    """

    def __init__(self, capacity=1000000, error_rate=0.01):
        """
        capacity: 预计要存储的元素数量
        error_rate: 可接受的误判率（1% = 0.01）
        """
        # 计算最优位数组大小
        self.bit_size = int(-capacity * math.log(error_rate) / (math.log(2) ** 2))
        # 计算最优哈希函数数量
        self.num_hashes = int(self.bit_size / capacity * math.log(2))
        # 位数组（Python 整数模拟）
        self.bit_array = 0

    def _hashes(self, item):
        """生成 k 个哈希值"""
        fp = hashlib.md5(item.encode()).hexdigest()    # 128 位
        fp2 = hashlib.sha1(item.encode()).hexdigest()  # 160 位
        # 通过 md5 + sha1 组合生成多个哈希值
        return [(int(fp, 16) + i * int(fp2, 16)) % self.bit_size
                for i in range(self.num_hashes)]

    def add(self, item):
        """将元素加入过滤器"""
        for h in self._hashes(item):
            self.bit_array |= (1 << h)

    def might_contain(self, item):
        """判断元素是否可能存在（有误判率）"""
        for h in self._hashes(item):
            if not (self.bit_array & (1 << h)):
                return False  # 一定不存在
        return True  # 可能存在（有误判率）
```

**误判率与空间对比**：

| URL 数量 | Redis Set | Bloom Filter (1% 误判) | 节省 |
|---------|-----------|----------------------|------|
| 100 万 | 80 MB | ~12 MB | 85% |
| 1000 万 | 800 MB | ~120 MB | 85% |
| 1 亿 | 8 GB | ~1.2 GB | 85% |

**布隆过滤器不能删除** —— 一旦置 1 的位无法清除。如果需要支持删除，使用 **Counting Bloom Filter**。

#### 方案三：Redis 布隆过滤器模块

Redis Stack 提供了 `BF` 模块，直接在 Redis 端执行：

```bash
# Redis 端操作
BF.RESERVE dupefilter 0.01 1000000  # 创建（误判率 1%，容量 100 万）
BF.ADD dupefilter "fingerprint_abc"  # 添加
BF.EXISTS dupefilter "fingerprint_abc"  # 检查
```

### 6.4 dataGet 的去重配置

dataGet 默认使用 Scrapy-Redis 的 `RFPDupeFilter`：

```python
DUPEFILTER_CLASS = "scrapy_redis.dupefilter.RFPDupeFilter"
```

它内部使用 Redis Set 来存储请求指纹。对于 dataGet 约 2 万技能、数百页 API 的量级，Redis Set 完全足够（内存占用 < 10 MB）。

---

## 7. 速率限制与流量控制

### 7.1 为什么需要速率限制

```
请求速率过快 → 触发反爬机制（429 Too Many Requests）→ IP 被封 → 爬虫失效
                         ↓
              GitHub API 限额耗尽 → 无法继续爬取
                         ↓
              目标服务器负载过高 → 影响其他用户
```

### 7.2 三种经典限流算法

#### 固定窗口计数器

```python
import time

class FixedWindowCounter:
    """固定窗口计数器：每 60 秒最多 100 次请求"""

    def __init__(self, limit=100, window=60):
        self.limit = limit
        self.window = window
        self.counter = 0
        self.window_start = time.time()

    def allow(self):
        now = time.time()
        # 如果超出窗口，重置
        if now - self.window_start > self.window:
            self.counter = 0
            self.window_start = now

        if self.counter < self.limit:
            self.counter += 1
            return True
        return False
```

**问题**：窗口边界可能产生双倍流量（窗口末尾大量请求 + 窗口开始大量请求）。

#### 滑动窗口（Redis Sorted Set）

```python
import time

class SlidingWindowLimiter:
    """
    滑动窗口限流：基于 Redis Sorted Set。
    每个请求的时间戳作为 score，窗口外的过期删除。
    """

    def __init__(self, redis_client, key="ratelimit", limit=100, window=60):
        self.redis = redis_client
        self.key = key
        self.limit = limit
        self.window = window

    def allow(self, request_id=None):
        now = time.time()
        request_id = request_id or str(now)
        window_start = now - self.window

        # 使用管道（pipeline）保证原子性
        pipe = self.redis.pipeline()
        pipe.zadd(self.key, {request_id: now})    # 添加当前请求
        pipe.zremrangebyscore(self.key, 0, window_start)  # 移除过期
        pipe.zcard(self.key)                      # 统计窗口内请求数
        pipe.expire(self.key, self.window + 1)    # 设置过期
        _, _, count, _ = pipe.execute()

        return count <= self.limit
```

**优点**：不会出现流量突刺
**缺点**：消耗更多内存和 CPU

#### 令牌桶

```python
import time

class TokenBucket:
    """
    令牌桶限流：以固定速率生成令牌，桶满则停止生成。
    允许短时间突发（桶内可积累令牌）。

    参数：
      capacity: 桶容量（最大突发量）
      rate:     令牌生成速率（个/秒）
    """

    def __init__(self, capacity=100, rate=10):
        self.capacity = capacity
        self.rate = rate
        self.tokens = capacity
        self.last_refill = time.time()

    def _refill(self):
        now = time.time()
        elapsed = now - self.last_refill
        new_tokens = elapsed * self.rate
        self.tokens = min(self.capacity, self.tokens + new_tokens)
        self.last_refill = now

    def allow(self, tokens=1):
        self._refill()
        if self.tokens >= tokens:
            self.tokens -= tokens
            return True
        return False
```

**令牌桶 vs 滑动窗口**：

| 特性 | 令牌桶 | 滑动窗口 |
|------|--------|---------|
| 突发能力 | 支持（桶内可积累令牌） | 不支持（窗口内严格限流） |
| 实现复杂度 | 低 | 中 |
| Redis 友好度 | 高（仅需 INCR + EXPIRE） | 低（需要 ZADD + ZREMRANGE） |
| 适用场景 | 需要允许短时间突发的场景 | 严格匀速的场景 |

### 7.3 dataGet 的 GitHub 配额感知限流

dataGet 通过 `GitHubQuotaAwareMiddleware` 实时感知配额并动态调整延迟：

```python
class GitHubQuotaAwareMiddleware:
    """
    当 GitHub API 余额 < 10% 时大幅降速，
    余额恢复后还原速度。
    """

    # 配额阈值和对应的延迟
    QUOTA_THRESHOLDS = [
        (0.05, 15.0),   # < 5%  → 15 秒延迟
        (0.10, 8.0),    # < 10% → 8 秒
        (0.25, 3.0),    # < 25% → 3 秒
        (0.50, 1.0),    # < 50% → 1 秒
    ]

    def process_response(self, request, response, spider):
        if "api.github.com" not in request.url:
            return response  # 只处理 GitHub API 请求

        # 从响应头读取配额信息
        remaining = response.headers.get(b"X-RateLimit-Remaining")
        limit = response.headers.get(b"X-RateLimit-Limit")

        if remaining and limit:
            ratio = int(remaining) / int(limit)

            # 上报 Prometheus
            RATE_LIMIT_REMAINING.labels(api="github").set(remaining)

            # 根据剩余比例动态调整延迟
            for threshold, delay in self.QUOTA_THRESHOLDS:
                if ratio < threshold:
                    spider.crawler.settings.set("DOWNLOAD_DELAY", delay)
                    break

        return response
```

**工作流程**：

```
Request → GitHub API → Response (含 X-RateLimit-Remaining 头)
                             ↓
                    配额充足？→ 正常速率 (0.5s 延迟)
                             ↓
                    配额 < 50% → 降速至 1s 延迟
                             ↓
                    配额 < 10% → 紧急降速至 8s 延迟
                             ↓
                    配额 < 5%  → 龟速模式 15s 延迟
```

**注册方式**（settings.py）：

```python
DOWNLOADER_MIDDLEWARES.update({
    "middlewares.distributed.GitHubQuotaAwareMiddleware": 350,
})
```

### 7.4 分布式环境下的限流

在分布式环境中，限流需要全局协调：

```python
class RedisTokenBucket:
    """基于 Redis 的全局令牌桶"""

    def __init__(self, redis_client, key="token_bucket", capacity=100, rate=10):
        self.redis = redis_client
        self.key = key
        self.capacity = capacity
        self.rate = rate

    def allow(self):
        """Redis Lua 脚本保证原子性"""
        lua_script = """
            local key = KEYS[1]
            local capacity = tonumber(ARGV[1])
            local rate = tonumber(ARGV[2])
            local now = tonumber(ARGV[3])

            -- 获取上次检查时间和当前令牌数
            local last = redis.call('GET', key .. ':last')
            local tokens = redis.call('GET', key .. ':tokens')

            if last == nil then
                -- 初始化
                redis.call('SET', key .. ':last', now)
                redis.call('SET', key .. ':tokens', capacity - 1)
                return 1
            end

            -- 补充令牌
            local elapsed = now - tonumber(last)
            local new_tokens = math.min(capacity, tonumber(tokens) + elapsed * rate)

            if new_tokens >= 1 then
                redis.call('SET', key .. ':tokens', new_tokens - 1)
                redis.call('SET', key .. ':last', now)
                return 1  -- 允许
            else
                return 0  -- 限制
            end
        """
        return self.redis.eval(lua_script, 1, self.key, self.capacity, self.rate, time.time())
```

---

## 8. 任务分片与一致性哈希

### 8.1 为什么需要任务分片

在分布式爬虫中，多个 Worker 可能同时对同一个目标发起请求：

```
无分片时：
  Worker A ──→ github.com/anthropics/skills (Tree API)
  Worker B ──→ github.com/anthropics/skills (Tree API)  ← 重复!
  Worker C ──→ github.com/anthropics/skills (git clone) ← 重复!

有分片时：
  Worker A ──→ github.com/anthropics/skills (Tree API)
  Worker B ──→ (等待) ← 此仓库已分配给 Worker A
  Worker C ──→ (等待)
```

### 8.2 取模分片（简单但不灵活）

```python
class ModSharding:
    """取模分片：简单但不灵活"""

    def __init__(self, worker_id, total_workers):
        self.worker_id = worker_id
        self.total_workers = total_workers

    def belongs_to_me(self, key):
        """判断 key 是否属于当前 Worker"""
        hash_val = hash(key)
        return hash_val % self.total_workers == self.worker_id
```

**问题**：增加/减少节点时，`total_workers` 变化导致大量 key 重新分配。

```
4节点时: key_A → hash % 4 = 0 → Worker 0
5节点时: key_A → hash % 5 = 3 → Worker 3 (迁移！)
```

**80% 的 key 需要迁移** —— 对于爬虫来说意味着大量重复请求。

### 8.3 一致性哈希

一致性哈希通过环形哈希空间，将节点迁移量降到最低：

```python
import hashlib

class ConsistentHash:
    """
    一致性哈希：增删节点时只影响少量 key。

    dataGet 中用于将按仓库分片，同仓库技能始终分配给同一 Worker。
    """

    def __init__(self, nodes=None, virtual_nodes=150):
        """
        nodes:         物理节点列表，如 ["worker-0", "worker-1", "worker-2", "worker-3"]
        virtual_nodes: 每个物理节点的虚拟节点数量（越多分布越均匀）
        """
        self.virtual_nodes = virtual_nodes
        self.ring = {}       # 哈希值 → 节点名
        self.sorted_keys = []  # 排序后的哈希值列表
        self.nodes = set()

        if nodes:
            for node in nodes:
                self.add_node(node)

    def _hash(self, key):
        """计算 MD5 哈希值"""
        return int(hashlib.md5(key.encode()).hexdigest(), 16)

    def add_node(self, node):
        """添加物理节点（及其虚拟节点）"""
        self.nodes.add(node)
        for i in range(self.virtual_nodes):
            virtual_key = f"{node}:virtual:{i}"
            hash_val = self._hash(virtual_key)
            self.ring[hash_val] = node
            self.sorted_keys.append(hash_val)
        self.sorted_keys.sort()

    def remove_node(self, node):
        """移除物理节点"""
        self.nodes.discard(node)
        for i in range(self.virtual_nodes):
            virtual_key = f"{node}:virtual:{i}"
            hash_val = self._hash(virtual_key)
            self.ring.pop(hash_val, None)
            self.sorted_keys.remove(hash_val)

    def get_node(self, key):
        """返回 key 对应的节点"""
        if not self.ring:
            return None
        hash_val = self._hash(key)
        # 二分查找第一个 ≥ hash_val 的节点
        for h in self.sorted_keys:
            if h >= hash_val:
                return self.ring[h]
        # 环状回绕到第一个节点
        return self.ring[self.sorted_keys[0]]
```

**节点增减的影响对比**：

```
取模分片 (4→5 节点):     80% 的 key 需要迁移 ❌
一致性哈希 (4→5 节点):    ~20% 的 key 需要迁移 ✅
```

一致性哈希还通过 **虚拟节点** 解决分布不均匀问题 —— 每个物理节点有 150 个虚拟节点，分布更均匀。

### 8.4 dataGet 的分片实现

dataGet 的 `WorkShardingMiddleware` 实现了基于仓库名的分片：

```python
class WorkShardingMiddleware:
    """
    一致性哈希分片中间件。
    确保同一个仓库的所有技能由同一个 Worker 处理。
    """

    def __init__(self):
        self.worker_id = int(os.environ.get("WORKER_ID", "0"))
        self.total_workers = int(os.environ.get("TOTAL_WORKERS", "1"))

    def belongs_to_me(self, key: str) -> bool:
        """判断 key（如仓库名 'anthropics/skills'）是否属于当前 Worker"""
        if self.total_workers <= 1:
            return True  # 单机模式，全部处理
        hash_val = int(hashlib.md5(key.encode()).hexdigest(), 16)
        return hash_val % self.total_workers == self.worker_id
```

**环境变量配置**：

```
Worker 1: WORKER_ID=0, TOTAL_WORKERS=4 → 处理 hash % 4 == 0 的仓库
Worker 2: WORKER_ID=1, TOTAL_WORKERS=4 → 处理 hash % 4 == 1 的仓库
Worker 3: WORKER_ID=2, TOTAL_WORKERS=4 → 处理 hash % 4 == 2 的仓库
Worker 4: WORKER_ID=3, TOTAL_WORKERS=4 → 处理 hash % 4 == 3 的仓库
```

---

## 9. Worker 角色分离

### 9.1 单一角色的局限

如果所有 Worker 做同样的事（既爬 API 又 git clone）：

```
每个 Worker 都要:
  1. 爬取 skills.sh API (消耗少)
  2. 请求 GitHub Tree API (受配额限制)
  3. git clone 仓库 (耗网络/磁盘)

问题:
  - 有的 Worker 在 git clone 时，Tree API 配额空转
  - 大量重复的 Tree API 请求浪费配额
  - 磁盘空间因重复 clone 而浪费
```

### 9.2 角色分离设计

```
Discovery Worker（1 个）:
  Phase 1: API 分页获取技能列表
  Phase 2: Tree API 发现文件结构
  → 输出：metadata.csv + 下载任务写入 Redis

Download Worker（N 个）:
  Phase 3: 从 Redis 消费下载任务
            git sparse checkout 克隆仓库
  → 输出：技能文件到共享存储
```

### 9.3 dataGet 的角色实现

```bash
# scripts/run_worker.sh
case "$ROLE" in
    discovery)
        echo "→ 启动 skills_discovery 发现爬虫 (Phase 1 + 2)"
        exec scrapy crawl skills_discovery -s LOG_FILE=/dev/stdout
        ;;
    download)
        echo "→ 启动 skills_download 下载爬虫 (Phase 3)"
        exec scrapy crawl skills_download -s LOG_FILE=/dev/stdout
        ;;
esac
```

**Docker Compose 配置**：

```yaml
worker:
  environment:
    - SCRAPY_ROLE=download  # 默认角色
  deploy:
    replicas: 0  # 默认不启动

# 启动命令：
docker compose --profile full up -d \
  -e SCRAPY_ROLE=discovery worker  # 1 个 discovery
docker compose --profile full up -d \
  --scale worker=4 worker          # 4 个 download
```

### 9.4 角色分离的优势

| 维度 | 单一角色 | 分离角色 |
|------|---------|---------|
| **配额利用** | git clone 时 Tree API 配额空转 | Discovery Worker 独占 Tree API 配额 |
| **磁盘效率** | 所有 Worker 都有完整代码 | 仅 Download Worker 需要大磁盘 |
| **扩缩容** | 只能整体扩缩 | Discovery 和 Download 独立扩缩 |
| **故障影响** | Discovery 故障 → 整个系统不可用 | Discovery 故障 → Download 继续处理已有任务 |

---

## 10. 监控与可观测性

### 10.1 监控体系结构

```
┌──────────────┐    scrape     ┌──────────────┐    query     ┌──────────────┐
│  Spider       │ ──────────→  │  Prometheus  │ ←────────── │   Grafana    │
│  (metrics.py) │   :9100      │   :9090      │             │   :3000      │
└──────────────┘               └──────────────┘             └──────────────┘
       │                              │
       │ 暴露指标                       │ 存储 30 天
       ▼                              ▼
  crawler_pages_total            TSDB (时间序列数据库)
  crawler_items_total
  crawler_queue_depth
  ratelimit_remaining
```

### 10.2 Prometheus 指标类型

Prometheus 有四种核心指标类型：

```
1. Counter（计数器）: 只增不减
   crawler_pages_total{spider="skills_discovery", status="200"} 12345
   → 查询速率: rate(crawler_pages_total[1m])

2. Gauge（仪表盘）: 可增可减
   crawler_queue_depth{spider="skills_discovery", queue="skills_discovery:start_urls"} 49
   → 直接查看当前值

3. Histogram（直方图）: 分布统计
   crawler_request_duration_seconds_bucket{le="0.1"} 120
   crawler_request_duration_seconds_bucket{le="0.5"} 500
   → 查询 P95: histogram_quantile(0.95, rate(crawler_request_duration_seconds_bucket[5m]))

4. Summary（摘要）: 类似 Histogram，但客户端计算分位数
```

### 10.3 dataGet 的 Prometheus 中间件

```python
# middlewares/metrics_middleware.py
from prometheus_client import Counter, Gauge, Histogram, start_http_server

# 定义指标
PAGES_SCRAPED = Counter(
    "crawler_pages_total",    # 指标名
    "Total pages scraped",     # 说明
    ["spider", "status"],      # 标签：爬虫名和 HTTP 状态码
)

ITEMS_SCRAPED = Counter(
    "crawler_items_total",
    "Total items scraped",
    ["spider", "type"],
)

QUEUE_DEPTH = Gauge(
    "crawler_queue_depth",
    "Current Redis queue depth",
    ["spider", "queue"],
)

RATE_LIMIT_REMAINING = Gauge(
    "ratelimit_remaining",
    "API rate limit remaining",
    ["api"],
)

REQUEST_DURATION = Histogram(
    "crawler_request_duration_seconds",
    "Request duration in seconds",
    ["spider", "method"],
    buckets=[0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0],  # 分桶
)

class PrometheusMetricsMiddleware:
    """将爬虫指标暴露给 Prometheus 采集"""

    def __init__(self):
        start_http_server(9100)  # 启动 HTTP 服务器暴露 /metrics

    def process_response(self, request, response, spider):
        # 记录页面爬取
        PAGES_SCRAPED.labels(
            spider=spider.name,
            status=response.status,
        ).inc()

        # 记录请求耗时
        REQUEST_DURATION.labels(
            spider=spider.name,
            method=request.method,
        ).observe(request.meta.get("download_latency", 0))

        return response
```

### 10.4 Grafana 看板配置

dataGet 使用 Grafana Provisioning 自动配置看板：

```yaml
# monitoring/grafana/datasources/prometheus.yml
apiVersion: 1
datasources:
  - name: Prometheus
    type: prometheus
    url: http://prometheus:9090  # Docker 内 DNS
    isDefault: true
```

**预置看板指标面板**：

| 面板 | 查询 | 指标 |
|------|------|------|
| 爬取速率 | `sum(rate(crawler_pages_total[1m]))` | 页/秒 |
| Item 产出速率 | `sum(rate(crawler_items_total[1m]))` | 条/秒 |
| 错误率 | `sum(rate(crawler_pages_total{status=~"5..\|4.."}[1m])) / sum(rate(crawler_pages_total[1m])) * 100` | 百分比 |
| 队列深度 | `crawler_queue_depth` | 当前队列积压 |
| Worker 数量 | `count(crawler_pages_total) by (spider)` | 在线节点数 |
| 响应延迟 | `histogram_quantile(0.95, rate(crawler_request_duration_seconds_bucket[5m]))` | P95 延迟 |
| 配额剩余 | `ratelimit_remaining{api="github"}` | GitHub API 配额 |

### 10.5 告警规则（预留）

```yaml
# prometheus/alerts.yml
groups:
  - name: crawler_alerts
    rules:
      - alert: QueueTooDeep
        expr: crawler_queue_depth > 10000
        for: 5m
        labels: { severity: warning }
        annotations:
          summary: "队列积压超过 10000"

      - alert: WorkerDown
        expr: count(crawler_pages_total) by (spider) < 2
        for: 2m
        labels: { severity: critical }
        annotations:
          summary: "Worker 数量不足"

      - alert: HighErrorRate
        expr: rate(crawler_pages_total{status=~"5..|4.."}[5m]) / rate(crawler_pages_total[5m]) > 0.1
        for: 5m
        labels: { severity: critical }
        annotations:
          summary: "错误率超过 10%"
```

---

## 11. 数据一致性与幂等性

### 11.1 分布式爬虫的数据一致性问题

```
场景：两个 Worker 同时处理同一个技能

Worker A:     读 URL → 解析 → 写入 metadata.csv
Worker B:     读 URL → 解析 → 写入 metadata.csv

同时写入 → 文件内容冲突 / CSV 行重复 / 覆盖丢失
```

### 11.2 幂等性设计

**幂等（Idempotent）**：同一个操作执行一次和执行多次的结果相同。

#### 文件写入幂等

```python
def save_skill_file(file_path: str, content: bytes):
    """幂等的文件写入：同路径同内容多次写入结果一致"""
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    with open(file_path, "wb") as f:
        f.write(content)
    # 多次写入同一个文件，最终内容相同 → 幂等
```

#### Redis 去重幂等

```python
# SADD 是幂等的：同一个指纹添加多次也只算一次
redis.sadd("dupefilter:seen", fingerprint)
# 结果：无论调用多少次，集合中只有一个 fingerprint
```

#### CSV 写入幂等

dataGet 的 `SkillsCsvPipeline` 在分布式模式下通过分片输出 + 最终归并保证一致性：

```python
# 每个 Worker 写自己的分片文件
metadata_worker_0.csv  # Worker 0
metadata_worker_1.csv  # Worker 1
# ... 最终由 merge 服务归并去重
```

### 11.3 分片输出与归并

```
Worker 0 ─→ metadata_worker_0.csv ──┐
Worker 1 ─→ metadata_worker_1.csv ──┤──→ Merge Service ─→ metadata.csv
Worker 2 ─→ metadata_worker_2.csv ──┤      (去重合并)
Worker 3 ─→ metadata_worker_3.csv ──┘
```

### 11.4 分布式锁（可选）

对于某些需要严格互斥的操作，可以使用 Redis 分布式锁：

```python
import time
import uuid

class RedisLock:
    """基于 Redis 的分布式锁"""

    def __init__(self, redis_client, lock_key, ttl=30):
        self.redis = redis_client
        self.lock_key = lock_key
        self.ttl = ttl
        self.token = str(uuid.uuid4())

    def acquire(self):
        """获取锁（SET NX 原子操作）"""
        result = self.redis.set(
            self.lock_key,
            self.token,
            nx=True,          # 只在 key 不存在时设置
            ex=self.ttl,      # 自动过期，防止死锁
        )
        return result is True

    def release(self):
        """释放锁（Lua 脚本保证只有持有者能释放）"""
        lua = """
            if redis.call("GET", KEYS[1]) == ARGV[1] then
                return redis.call("DEL", KEYS[1])
            else
                return 0
            end
        """
        self.redis.eval(lua, 1, self.lock_key, self.token)
```

---

## 12. 容器化部署

### 12.1 为什么用 Docker

| 优势 | 说明 |
|------|------|
| **环境一致性** | 开发、测试、生产使用同一镜像 |
| **快速扩缩容** | `docker compose --scale worker=4 worker` |
| **资源隔离** | 每个 Worker 独立容器，互不影响 |
| **服务编排** | Docker Compose 一站式管理所有组件 |

### 12.2 dataGet 的 Docker 架构

```
                    ┌────── Redis ──────┐
       Scheduler ──▶│  队列 + 去重 + 限速  │◀────── Prometheus
                    └────────┬───────────┘       + Grafana
                             │
        ┌────────────────────┼────────────────────┐
        ▼                    ▼                    ▼
 Discovery Worker      Download Worker 1    Download Worker N
 (API 爬取)            (git sparse clone)   (git sparse clone)
        │                    │                    │
        └────────────────────┼────────────────────┘
                             ▼
                        MinIO 对象存储
                        (可选，替代本地文件系统)
```

### 12.3 Dockerfile 设计

**Worker Dockerfile**：
```dockerfile
FROM python:3.10-slim

WORKDIR /app

# 安装系统依赖
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \                    # git 稀疏检出需要
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# 安装 Python 依赖
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install scrapy-redis prometheus-client

# 复制项目代码
COPY spiders/ ./spiders/
COPY pipelines/ ./pipelines/
COPY middlewares/ ./middlewares/
COPY utils/ ./utils/
COPY scrapy.cfg .
COPY items.py .
COPY settings.py .

VOLUME ["/app/data"]  # 技能文件输出目录

COPY scripts/run_worker.sh .
CMD ["./scripts/run_worker.sh"]
```

**设计要点**：
- 多阶段构建（本例未使用，但推荐复杂项目使用）
- 只复制需要的代码，最小化镜像体积
- `VOLUME` 声明挂载点，便于持久化

### 12.4 Docker Compose Profiles

dataGet 使用 Compose Profiles 控制哪些服务启动：

```bash
# 只启动基础设施（监控栈）
docker compose up -d
# 启动: redis, prometheus, grafana, minio

# 启动完整爬虫栈（含 scheduler + workers）
docker compose --profile full up -d --scale worker=4 worker
# 额外启动: scheduler, worker-1, worker-2, worker-3, worker-4

# 启动数据归并
docker compose --profile merge-only up merge
# 额外启动: merge
```

**Profile 定义**：
```yaml
scheduler:
  profiles:
    - full       # 只在 --profile full 时启动

worker:
  profiles:
    - full       # 只在 --profile full 时启动

merge:
  profiles:
    - merge-only # 只在 --profile merge-only 时启动
```

### 12.5 健康检查

```yaml
redis:
  healthcheck:
    test: ["CMD", "redis-cli", "ping"]
    interval: 5s    # 每 5 秒检查一次
    timeout: 3s     # 超时 3 秒
    retries: 5      # 连续失败 5 次标记为 unhealthy

# 其他服务依赖 Redis 的健康状态：
worker:
  depends_on:
    redis:
      condition: service_healthy  # 等 Redis 就绪后才启动
```

### 12.6 网络设计

```yaml
networks:
  crawler_net:
    driver: bridge  # 隔离网络

# 所有服务在同一个网络内，通过服务名互相访问：
# Grafana → Prometheus:  http://prometheus:9090
# Worker → Redis:         redis://redis:6379/0
# Prometheus → Worker:    host.docker.internal:9100 (宿主机)
```

---

## 13. 实战：从单机到分布式迁移

### 13.1 迁移路线图

```
Step 1: 提取配置到环境变量
        settings.py 中原本硬编码 → os.environ.get()

Step 2: 引入 Scrapy-Redis
        替换 SCHEDULER + DUPEFILTER → 队列和去重迁移到 Redis

Step 3: 角色分离
        Discovery Worker: API 爬取 + 文件发现
        Download Worker:  git clone + 文件写入

Step 4: Docker 容器化
        编写 Dockerfile + docker-compose.yml

Step 5: 添加监控
        Prometheus 指标 + Grafana 看板

Step 6: (可选) 对象存储
        本地文件系统 → MinIO / S3
```

### 13.2 dataGet 的迁移实践

**Step 1: 环境变量提取**

```python
# 迁移前
REDIS_URL = "redis://localhost:6379/0"

# 迁移后
REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
SKILLS_OUTPUT_ROOT = os.environ.get(
    "SKILLS_OUTPUT_ROOT",
    "/app/data/Local_Agent_Skills_Dataset",
)
```

**Step 2: Scrapy-Redis 引入**

```python
# 通过环境变量控制，单机/分布式共用同一份配置
_DISTRIBUTED = os.environ.get("SCRAPY_DISTRIBUTED", "0") == "1"

if _DISTRIBUTED:
    SCHEDULER = "scrapy_redis.scheduler.Scheduler"
    DUPEFILTER_CLASS = "scrapy_redis.dupefilter.RFPDupeFilter"
```

**Step 3: 角色分离**

```bash
# 原本只有一个爬虫做所有事
scrapy crawl skills_discovery

# 分离后
SCRAPY_ROLE=discovery scrapy crawl skills_discovery   # 发现
SCRAPY_ROLE=download  scrapy crawl skills_download  # 下载
```

### 13.3 关键配置对比

| 配置项 | 单机模式 | 分布式模式 |
|--------|---------|-----------|
| 调度器 | 内存队列 | Redis List |
| 去重 | 内存 Set | Redis Set |
| 队列持久化 | 无 | `SCHEDULER_PERSIST = True` |
| 断点续爬 | 不支持 | 支持 |
| 统计收集 | 本地 | Redis 聚合 |
| 输出路径 | `./Local_Agent_Skills_Dataset/` | `/app/data/Local_Agent_Skills_Dataset/` |
| 日志 | 文件 | stdout（Docker 日志驱动） |

### 13.4 启动命令对照

```bash
# ── 单机模式 ──
scrapy crawl skills_discovery                               # 全部
scrapy crawl skills_discovery -a max_skills=100             # 前 100 个

# ── 分布式模式（Docker） ──
docker compose up -d                                   # 启动监控栈
docker compose --profile full up scheduler             # 注入任务（一次性）
docker compose --profile full up -d --scale worker=4 worker  # 启动 4 个 Worker

# ── 分布式模式（本地开发） ──
export SCRAPY_DISTRIBUTED=1 REDIS_URL=redis://localhost:6379/0
scrapy crawl skills_discovery -a max_skills=100              # 本地调试
```

---

## 14. 生产环境最佳实践

### 14.1 基础设施

| 组件 | 建议 |
|------|------|
| **Redis** | 集群部署（Redis Cluster），避免单点故障 |
| **Prometheus** | 设置数据保留期和远程存储（Thanos / Cortex） |
| **Grafana** | 配置 LDAP/OAuth 认证，告警通知到钉钉/邮件 |
| **容器编排** | 生产环境使用 Kubernetes 替代 Docker Compose |
| **对象存储** | 使用 MinIO 集群或云服务（S3/OSS） |

### 14.2 爬虫健壮性

```python
# 1. 重试机制
RETRY_TIMES = 3
RETRY_HTTP_CODES = [500, 502, 503, 504, 429]

# 2. 超时保护
DOWNLOAD_TIMEOUT = 30  # 30 秒无响应则超时

# 3. 动态延迟
AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 1.0
AUTOTHROTTLE_MAX_DELAY = 30.0

# 4. 错误日志
# 记录失败请求以便重试分析
```

### 14.3 容错与恢复

| 故障场景 | 处理策略 |
|---------|---------|
| Worker 崩溃 | Kubernetes 自动重启，Redis 队列中的任务不会丢失 |
| Redis 宕机 | Redis Cluster 自动切换主从 |
| API 限流 | 等待配额恢复后自动继续 |
| 磁盘写满 | Prometheus 告警，Worker 暂停写入 |
| 网络中断 | 请求超时后重试，直至恢复 |

### 14.4 性能优化

```python
# 1. 批量写入（而非逐条）
BATCH_SIZE = 100  # 每 100 条写入一次

# 2. 连接池复用
DOWNLOADER_CLIENTCONTEXTFACTORY = "myproject.MyClientContextFactory"

# 3. 异步 DNS 解析
DNSCACHE_ENABLED = True
DNS_TIMEOUT = 10

# 4. 压缩传输
DOWNLOADER_MIDDLEWARES = {
    'scrapy.downloadermiddlewares.httpcompression.HttpCompressionMiddleware': 810,
}
```

### 14.5 安全注意事项

1. **Token 管理**：永远不要将 Token 写入代码或 Docker 镜像
   ```yaml
   # 通过环境变量传入
   environment:
     - GITHUB_TOKEN=${GITHUB_TOKEN:-}
   ```
2. **网络隔离**：爬虫网络与数据库网络分离
3. **日志脱敏**：不在日志中打印 Token、密码等敏感信息
4. **资源限制**：限制单个 Worker 的内存和 CPU 使用
   ```yaml
   worker:
     deploy:
       resources:
         limits:
           memory: 2G
           cpus: "1.0"
   ```

---

## 15. 常见问题与面试题

### 15.1 常见问题

**Q: Scrapy-Redis 如何保证请求不丢失？**

A: 通过 Redis 持久化和 `SCHEDULER_PERSIST = True`。请求被 `lpush` 到 Redis List 后，即使 Worker 崩溃，请求仍在 Redis 中，重启后可继续消费。

**Q: 布隆过滤器的误判率如何计算？**

A: `error_rate ≈ (1 - e^(-k * n / m))^k`，其中 k 是哈希函数数量、n 是元素数量、m 是位数组大小。通常设置为 1% 即可满足爬虫去重需求。

**Q: 一致性哈希的虚拟节点数量如何选择？**

A: 通常 100-200 个。太少分布不均匀，太多增加内存开销。dataGet 使用 150。

**Q: 分布式爬虫的爬取速度能线性提升吗？**

A: 理论上是 N 倍，但实际受限于：1) 目标服务器的带宽（目标有限流）；2) API 配额限制；3) 共享存储的 IO 瓶颈。通常 4-8 个节点时接近线性，再增加收益递减。

**Q: 如何调试分布式爬虫？**

A: 先在单机模式下调试核心逻辑，然后启动 2 个 Worker 验证分布式功能，最后逐步扩展到全量集群。

### 15.2 面试题精选

**1. Redis List 做任务队列，如何实现优先级？**

使用 Redis Sorted Set 替代 List。分数（score）表示优先级：

```python
# 高优先级任务 score=1，低优先级 score=100
redis.zadd("queue:urls", {"urgent_url": 1, "normal_url": 100})
# 取出优先级最高的任务
task = redis.zpopmin("queue:urls")
```

**2. 布隆过滤器能否支持删除操作？**

标准的布隆过滤器不支持删除。如果需要删除，使用 **Counting Bloom Filter**（将位扩展为计数器）或 **Cuckoo Filter**。

**3. 分布式爬虫如何做增量爬取？**

1. 记录每个 URL 的爬取时间戳（Redis Hash）
2. 周期性重新爬取时，只爬取超过指定间隔的 URL
3. 使用 Webhook / RSS 订阅实时变更

**4. 多个 Worker 同时处理同一 URL 怎么办？**

四级防御：
1. **去重层**：Redis SADD 分布式去重（第一道防线）
2. **分片层**：一致性哈希确保同仓库同 Worker（第二道防线）
3. **锁定层**：Redis 分布式锁（可选，第三道防线）
4. **幂等层**：文件覆盖写入无害（最终防线）

**5. 如何评估需要多少个 Worker？**

估算公式：

```
所需 Worker 数 = (总 URL 数 × 单 URL 耗时) / (期望完成时间)
```

示例：
- 20,000 个技能 × 每个 git clone 30 秒 = 600,000 秒 ≈ 7 天（单机）
- 期望 2 小时完成 → 需要 7×24/2 ≈ 84 个 Worker

实际上 git clone 不是纯串行的，可以通过 `ThreadPoolExecutor` 并发克隆，18 个 Worker 即可达到不错的效率。

**6. Scrapy 的 `CONCURRENT_REQUESTS` 和 Worker 数量的关系？**

```
总并发 = Worker 数量 × 每 Worker 的 CONCURRENT_REQUESTS

示例：
  4 个 Worker × 16 CONCURRENT_REQUESTS = 64 并发连接

但不能无限提高——受限于目标服务器和网络带宽。
```

---

## 附录：核心术语表

| 术语 | 说明 |
|------|------|
| **Spider** | Scrapy 爬虫类，负责解析网页提取数据 |
| **Scheduler** | 调度器，管理请求队列 |
| **Dupefilter** | 去重过滤器，判断 URL 是否已被爬取 |
| **Pipeline** | 数据管道，处理爬取到的数据 |
| **Middleware** | 中间件，在请求/响应处理链中插入逻辑 |
| **Worker** | 工作节点，运行爬虫的进程或容器 |
| **Fingerprint** | 请求指纹，唯一标识一个请求 |
| **Sparse Checkout** | Git 稀疏检出，只克隆指定目录 |
| **Scrape Interval** | Prometheus 采集指标的间隔 |
| **Provisioning** | Grafana 的自动配置机制 |

---

## 附：dataGet 项目文件索引

| 文件 | 用途 | 关键行号 |
|------|------|---------|
| `settings.py` | 分布式模式配置 | L78-117 |
| `middlewares/distributed.py` | 分布式中间件（队列深度/配额感知/分片） | 全文 |
| `middlewares/metrics_middleware.py` | Prometheus 指标中间件 | 全文 |
| `scripts/seed_redis.py` | Redis 队列种子脚本 | 全文 |
| `scripts/run_worker.sh` | Worker 启动入口（角色选择） | 全文 |
| `docker-compose.yml` | Docker 服务编排 | 全文 |
| `Dockerfile.worker` | Worker 容器镜像构建 | 全文 |
| `Dockerfile.scheduler` | 调度器容器镜像构建 | 全文 |
| `monitoring/grafana/datasources/prometheus.yml` | Grafana 数据源自动配置 | 全文 |
| `monitoring/grafana/dashboards/crawler-dashboard.json` | 爬虫监控看板 | 全文 |
| `prometheus/prometheus.yml` | Prometheus 采集配置 | 全文 |
| `spiders/skills_discovery_spider.py` | 核心爬虫（skills_discovery） | 全文 |
| `spiders/skills_download_spider.py` | 下载爬虫（skills_download） | 全文 |

---

> 本文档结合 dataGet 项目实际代码，完整讲解了分布式爬虫的原理、架构、关键技术和实战部署。
> 项目地址：https://github.com/your-org/dataGet（示例）
