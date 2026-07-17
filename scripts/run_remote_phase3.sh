#!/bin/bash
# Phase 3 远程运行脚本 — 在 Linux 开发机上执行 skills_download
#
# 用法:
#   bash scripts/run_remote_phase3.sh                    # 完整 Phase 3（poll 模式）
#   bash scripts/run_remote_phase3.sh --mode batch        # batch 模式
#   bash scripts/run_remote_phase3.sh --max-idle 300     # 空闲超时 300 秒
#   bash scripts/run_remote_phase3.sh --workers 8        # 8 线程并行克隆
#   bash scripts/run_remote_phase3.sh --output /path     # 自定义输出目录
#   bash scripts/run_remote_phase3.sh --quick-test       # 迷你测试（3 个仓库）

# ============================================================
# 默认配置
# ============================================================
PROJECT_DIR="/root/dataGet"
OUTPUT_DIR="${SKILLS_OUTPUT_ROOT:-/root/dataGet_output}"
LOG_DIR="${OUTPUT_DIR}/logs"
MODE="poll"
MAX_IDLE=600
CLONE_WORKERS=4

# ============================================================
# 解析参数
# ============================================================
while [[ $# -gt 0 ]]; do
    case "$1" in
        --mode) MODE="$2"; shift 2 ;;
        --max-idle) MAX_IDLE="$2"; shift 2 ;;
        --workers) CLONE_WORKERS="$2"; shift 2 ;;
        --output) OUTPUT_DIR="$2"; shift 2 ;;
        --quick-test) MODE="batch"; MAX_IDLE=60; CLONE_WORKERS=2; QUICK_TEST=1 ;;
        *) echo "未知参数: $1"; exit 1 ;;
    esac
done

# ============================================================
# 环境检查
# ============================================================
cd "$PROJECT_DIR" || { echo "错误: 项目目录 $PROJECT_DIR 不存在"; exit 1; }

echo "============================================"
echo " Phase 3 — Remote skills_download"
echo "============================================"
echo "  模式:          $MODE"
echo "  输出目录:      $OUTPUT_DIR"
echo "  Clone Workers: $CLONE_WORKERS"
echo "  空闲超时:      ${MAX_IDLE}s"
echo "  日期:          $(date '+%Y-%m-%d %H:%M:%S')"
echo "============================================"

# 创建输出目录
mkdir -p "$OUTPUT_DIR/Skills" "$LOG_DIR"

# 导出环境变量（先于后续检查）
# 注意：端口 16379 通过 SSH RemoteForward 隧道映射到本地 Redis（避免与远程自有 Redis :6379 冲突）
export REDIS_PORT=16379
export REDIS_URL="redis://localhost:${REDIS_PORT}/0"
export SKILLS_OUTPUT_ROOT="$OUTPUT_DIR"

# 后台看门狗：检测 Watcher Redis 锁是否存活
# 若锁消失（Watcher 崩溃），自动终止本进程避免变成孤儿
WATCHDOG_PID=""
_start_watchdog() {
    (
    while true; do
        sleep 60
        LOCK_EXISTS=$(redis-cli -h localhost -p "${REDIS_PORT}" EXISTS incremental_watcher:running 2>/dev/null || echo "0")
        SCRAPY_PID=$(pgrep -f "scrapy crawl skills_download" 2>/dev/null | head -1)
        if [ "$LOCK_EXISTS" = "0" ] && [ -n "$SCRAPY_PID" ]; then
            echo "[$(date '+%H:%M:%S')] Watcher 锁已消失（可能已崩溃），终止 Phase 3 避免孤儿"
            kill -TERM "$SCRAPY_PID" 2>/dev/null
        fi
        # 如果 scrapy 已退出，看门狗也退出
        if [ -z "$SCRAPY_PID" ]; then
            exit 0
        fi
    done
    ) &
    WATCHDOG_PID=$!
}

# 从 .env 加载 GitHub Token（必须在 token 检查之前）
if [ -f "$PROJECT_DIR/.env" ]; then
    set -a
    source "$PROJECT_DIR/.env"
    set +a
fi

# 验证 Redis 连接
echo ""
echo "[1/4] 验证 Redis 连接..."

# 检测远程自有 Redis 是否占用了隧道转发端口
if redis-cli -h localhost -p 6379 PING 2>/dev/null; then
    echo "  ⚠ 检测到远程本机 Redis (:6379)，SSH 隧道转发端口为 ${REDIS_PORT}，无冲突"
fi

if ! redis-cli -h localhost -p ${REDIS_PORT} PING 2>/dev/null; then
    echo "错误: 无法连接 Redis (localhost:${REDIS_PORT})"
    echo "请确保 Windows 上的 Redis SSH 隧道已启动:"
    echo "  bash scripts/tunnel.sh start"
    exit 1
fi

# 启动 Watcher 锁看门狗（后台）
_start_watchdog
echo "  Watcher 锁看门狗已启动 (PID=$WATCHDOG_PID)"

# 检查队列
QUEUE_SIZE=$(redis-cli -h localhost -p ${REDIS_PORT} LLEN skills_download:tasks 2>/dev/null || echo "0")
echo "  skills_download:tasks 队列深度: $QUEUE_SIZE"

if [ "$QUEUE_SIZE" = "0" ]; then
    echo "⚠ 队列为空，Phase 3 将在 poll 模式下等待任务..."
    echo "  请确保 Phase 2 (skills_tree) 已启动或在运行中。"
fi

# 检查 GitHub Token（.env 已加载）
echo ""
echo "[2/4] 验证 GitHub Token..."
TOKEN_COUNT=$(cd "$PROJECT_DIR" && python3 -c "
import sys; sys.path.insert(0, '.')
from utils.github_token import token_count
print(token_count())
" 2>/dev/null || echo "0")
echo "  可用 Token: $TOKEN_COUNT 个"

if [ "$TOKEN_COUNT" = "0" ]; then
    echo "⚠ 警告: 未配置 GitHub Token"
    echo "  未认证请求限额仅 60 req/h，建议设置 GITHUB_TOKENS"
fi

# 快速测试模式
QUICK_ARGS=""
if [ "$QUICK_TEST" = "1" ]; then
    echo ""
    echo "[2.5/4] 快速测试模式 — 推送 3 个仓库到队列..."
    python3 -c "
import redis, json
r = redis.from_url(f'redis://localhost:{os.environ.get(\"REDIS_PORT\", \"16379\")}/0', decode_responses=True)
tasks = r.lrange('skills_download:tasks', 0, 2)
if tasks:
    print(f'队列中已有 {len(tasks)} 个任务，直接使用')
else:
    # 从 tree 队列取几个任务转换
    tree_tasks = r.lrange('skills_tree:tasks', 0, 2)
    for t in tree_tasks:
        task = json.loads(t)
        dl_task = {
            'repo_key': task['repo_key'],
            'owner': task['owner'],
            'repo': task['repo'],
            'branch': task.get('branch', 'main'),
            'skills': task.get('skills', []),
            'checkout_dirs': task.get('checkout_dirs', []),
        }
        r.rpush('skills_download:tasks', json.dumps(dl_task))
    print(f'从 skills_tree:tasks 转换了 {len(tree_tasks)} 个任务')
"
fi

# 日志文件名
TIMESTAMP=$(date '+%Y%m%d_%H%M%S')
LOG_FILE="$LOG_DIR/phase3_${TIMESTAMP}.log"

echo ""
echo "[3/4] 启动 skills_download..."
echo "  日志: $LOG_FILE"
echo ""

# 运行 Phase 3
cd "$PROJECT_DIR"
scrapy crawl skills_download \
    -a mode="$MODE" \
    -a max_idle="$MAX_IDLE" \
    -a clone_workers="$CLONE_WORKERS" \
    -s LOG_FILE="$LOG_FILE" \
    -s LOG_LEVEL=INFO \
    -s LOG_STDOUT=True

EXIT_CODE=$?

# 停止看门狗
kill $WATCHDOG_PID 2>/dev/null
wait $WATCHDOG_PID 2>/dev/null

# 创建固定名称的日志链接，方便本地回传
cp "$LOG_FILE" "$LOG_DIR/phase3_latest.log"

echo ""
echo "[4/4] 完成"
echo "  Skills 目录: $OUTPUT_DIR/Skills/（仅远程保留，不回传本地）"
echo "  运行日志:    $LOG_FILE"
echo "  最新日志:    $LOG_DIR/phase3_latest.log（固定路径，便于本地 scp 回传）"

echo "============================================"
echo " Phase 3 完成 $(date '+%Y-%m-%d %H:%M:%S')"
echo "============================================"
echo ""
echo "如需回传日志到本地，在本地执行:"
echo "  scp linux-dev:${LOG_DIR}/phase3_latest.log ./logs/remote/"
echo ""

exit $EXIT_CODE
