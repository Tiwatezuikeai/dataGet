#!/bin/bash
# 生产者-消费者编排 — Phase 2 (本地生产者) + Phase 3 (远程消费者) 并发
#
# 启动顺序:
#   1. 隧道 → Phase 1(可选) → Phase 2(后台) → Phase 3(队列有数据后)
#   2. Phase 2 生产任务 → Redis → Phase 3 实时消费
#   3. Phase 2 完成后等待 Phase 3 处理剩余任务
#
# 关键设计: Phase 3 在 Phase 2 开始推送后再启动，避免空闲超时误退出。
#
# 用法:
#   bash scripts/run_producer_consumer_remote.sh                         # 仅 Phase 2+3（队列已有数据）
#   bash scripts/run_producer_consumer_remote.sh --phase1 2000           # 先 Phase 1 再 Phase 2+3
#   bash scripts/run_producer_consumer_remote.sh --workers 8             # 8 线程克隆
#   bash scripts/run_producer_consumer_remote.sh --max-idle 600          # 空闲超时 600 秒
#   bash scripts/run_producer_consumer_remote.sh --no-tunnel             # 复用已有隧道

# ============================================================
# 默认配置
# ============================================================
REMOTE_HOST="root@183.242.150.6"
REMOTE_PORT="32483"
PROJECT_DIR="/d/Projects/dataGet"

CLONE_WORKERS=8
PHASE3_MAX_IDLE=600
PHASE1_MAX=0                     # 0 = 跳过 Phase 1
START_TUNNEL=1

# ============================================================
# 解析参数
# ============================================================
while [[ $# -gt 0 ]]; do
    case "$1" in
        --phase1) PHASE1_MAX="$2"; shift 2 ;;
        --workers) CLONE_WORKERS="$2"; shift 2 ;;
        --max-idle) PHASE3_MAX_IDLE="$2"; shift 2 ;;
        --no-tunnel) START_TUNNEL=0 ;;
        *) echo "未知参数: $1"; exit 1 ;;
    esac
done

# ============================================================
# 辅助函数
# ============================================================

redis_local() {
    docker exec dataget-redis-1 redis-cli "$@" 2>/dev/null
}

redis_remote() {
    ssh "$REMOTE_HOST" -p "$REMOTE_PORT" "redis-cli -h localhost -p 6379 $*" 2>/dev/null
}

cleanup() {
    echo ""
    echo "⚠ 收到中断信号，清理中..."
    echo "  停止远程 Phase 3..."
    ssh "$REMOTE_HOST" -p "$REMOTE_PORT" \
        "kill \$(ps aux | grep 'skills_download' | grep -v grep | awk '{print \$2}')" 2>/dev/null
    echo "  停止本地 Phase 2..."
    kill "$PHASE2_PID" 2>/dev/null
    if [ "$START_TUNNEL" = "1" ]; then
        bash "$PROJECT_DIR/scripts/tunnel.sh" stop 2>/dev/null
    fi
    echo "  已清理"
    exit 1
}

trap cleanup SIGINT SIGTERM

# ============================================================
# Step 1: SSH 隧道
# ============================================================
echo "============================================"
echo " 生产者-消费者模式 — Phase 2 + 3"
echo "============================================"
echo "  日期:  $(date '+%Y-%m-%d %H:%M:%S')"
echo "  Workers: $CLONE_WORKERS | 空闲超时: ${PHASE3_MAX_IDLE}s"
echo "============================================"

if [ "$START_TUNNEL" = "1" ]; then
    echo ""
    echo "[1/5] SSH 隧道..."
    bash "$PROJECT_DIR/scripts/tunnel.sh" start
    if ! bash "$PROJECT_DIR/scripts/tunnel.sh" status | grep -q "运行中"; then
        echo "错误: 隧道启动失败"
        exit 1
    fi
else
    echo ""
    echo "[1/5] 跳过隧道（--no-tunnel）"
fi

# ============================================================
# Step 2: 可选 Phase 1
# ============================================================
if [ "$PHASE1_MAX" -gt 0 ]; then
    echo ""
    echo "[2/5] Phase 1: skills_discovery (max=$PHASE1_MAX)..."
    echo "  日志: logs/phase1_prodcon.log"
    cd "$PROJECT_DIR" && python -m scrapy crawl skills_discovery \
        -a max_skills="$PHASE1_MAX" \
        -s LOG_LEVEL=INFO \
        -s LOG_FILE=logs/phase1_prodcon.log
    echo "  Phase 1 完成"
else
    echo ""
    echo "[2/5] 跳过 Phase 1"
fi

# ============================================================
# Step 3: 启动 Phase 2 生产者（本地，后台）
# ============================================================
echo ""
echo "[3/5] 启动 Phase 2 生产者（本地，后台）..."
echo "  skills_tree:tasks 队列: $(redis_local LLEN skills_tree:tasks)"
echo "  日志: logs/phase2_prodcon.log"

# 清除旧的完成标志
redis_remote DEL skills_download:completed > /dev/null

# 后台启动 Phase 2
cd "$PROJECT_DIR" && python -m scrapy crawl skills_tree \
    -s LOG_LEVEL=INFO \
    -s LOG_FILE=logs/phase2_prodcon.log &
PHASE2_PID=$!
echo "  Phase 2 PID: $PHASE2_PID"

# ============================================================
# Step 4: 等待 Phase 2 开始推送，再启动 Phase 3
# ============================================================
echo ""
echo "[4/5] 等待 Phase 2 推送任务到 skills_download:tasks..."

# 最多等 120 秒（60 次 × 2 秒）
TASKS_FOUND=0
for i in $(seq 1 60); do
    # 检查 Phase 2 是否还活着
    if ! kill -0 "$PHASE2_PID" 2>/dev/null; then
        echo "  Phase 2 已退出，检查队列..."
        break
    fi

    DL_COUNT=$(redis_local LLEN skills_download:tasks)
    if [ "$DL_COUNT" -gt 0 ]; then
        echo "  skills_download:tasks 队列: $DL_COUNT (Phase 2 已开始推送)"
        TASKS_FOUND=1
        break
    fi

    if [ $((i % 10)) -eq 0 ]; then
        echo "  [${i}s] 等待 Phase 2 推送... (队列: $DL_COUNT)"
    fi
    sleep 2
done

if [ "$TASKS_FOUND" = "0" ]; then
    DL_COUNT=$(redis_local LLEN skills_download:tasks)
    TREE_LEFT=$(redis_local LLEN skills_tree:tasks)
    echo "  Phase 2 未推送任务到下载队列 (download:$DL_COUNT, tree:$TREE_LEFT)"
    echo "  可能队列已为空或 Phase 2 已完成。继续启动 Phase 3。"
fi

# ============================================================
# Step 5: 启动 Phase 3 消费者（远程）
# ============================================================
echo ""
echo "[5/5] 启动 Phase 3 消费者（远程）..."
echo "  Linux 开发机: $REMOTE_HOST:$REMOTE_PORT"

# 检查远程 Redis
if ! ssh "$REMOTE_HOST" -p "$REMOTE_PORT" \
    "redis-cli -h localhost -p 6379 PING" 2>/dev/null | grep -q "PONG"; then
    echo "错误: 远程无法连接 Redis"
    cleanup
fi

DL_COUNT=$(redis_remote LLEN skills_download:tasks)
echo "  skills_download:tasks 队列: $DL_COUNT"

# 远程后台启动 Phase 3（nohup 保证 SSH 断开后继续运行）
# 注意: < /dev/null 确保 nohup 正确脱离 SSH 会话，否则 SSH 会挂起等待子进程
ssh "$REMOTE_HOST" -p "$REMOTE_PORT" \
    "cd /root/dataGet && nohup bash scripts/run_remote_phase3.sh \
        --workers $CLONE_WORKERS \
        --max-idle $PHASE3_MAX_IDLE \
        > /tmp/phase3_nohup.log 2>&1 < /dev/null &" 2>/dev/null

# 确认 Phase 3 已启动
PHASE3_OK=0
for i in $(seq 1 15); do
    PHASE3_PID_REMOTE=$(ssh "$REMOTE_HOST" -p "$REMOTE_PORT" \
        "ps aux | grep 'skills_download' | grep -v grep | awk '{print \$2}'" 2>/dev/null)
    if [ -n "$PHASE3_PID_REMOTE" ]; then
        echo "  Phase 3 PID: $PHASE3_PID_REMOTE (远程)"
        PHASE3_OK=1
        break
    fi
    sleep 2
done

if [ "$PHASE3_OK" = "0" ]; then
    echo "⚠ Phase 3 未启动（可能已完成），继续等待 Phase 2+3 完成"
fi

# ============================================================
# 等待 Phase 2 完成
# ============================================================
echo ""
echo "  等待 Phase 2 完成..."
while kill -0 "$PHASE2_PID" 2>/dev/null; do
    sleep 5
done
wait "$PHASE2_PID" 2>/dev/null
PHASE2_EXIT=$?
echo "  Phase 2 退出码: $PHASE2_EXIT"

# ============================================================
# 等待 Phase 3 消费完成
# ============================================================
echo ""
echo "  等待 Phase 3 消费剩余任务..."
echo "  轮询 skills_download:completed 标志（每 30 秒）"

POLL_COUNT=0
while true; do
    COMPLETED=$(redis_remote GET skills_download:completed)
    QUEUE=$(redis_remote LLEN skills_download:tasks)
    PROCESSING=$(redis_remote SCARD skills_download:processing)
    REMOTE_ALIVE=$(ssh "$REMOTE_HOST" -p "$REMOTE_PORT" \
        "ps aux | grep 'skills_download' | grep -v grep | wc -l" 2>/dev/null)

    if [ -n "$COMPLETED" ]; then
        COMPLETED_AT=$(date -d "@$COMPLETED" '+%H:%M:%S' 2>/dev/null || echo "$COMPLETED")
        echo ""
        echo "  ✓ Phase 3 完成标志已设置 (完成时间: $COMPLETED_AT)"
        echo "  队列: $QUEUE | processing: $PROCESSING"
        break
    fi

    POLL_COUNT=$((POLL_COUNT + 1))
    echo "  [${POLL_COUNT}] 等待 Phase 3... 队列:$QUEUE processing:$PROCESSING alive:$REMOTE_ALIVE"

    if [ "$REMOTE_ALIVE" = "0" ] && [ "$QUEUE" = "0" ] && { [ "$PROCESSING" = "0" ] || [ "$PROCESSING" = "" ]; }; then
        echo "  Phase 3 进程已退出且无待处理任务"
        break
    fi

    sleep 30
done

# ============================================================
# 汇总
# ============================================================
echo ""
echo "============================================"
echo " 全部完成！"
echo "============================================"

REMOTE_SKILLS=$(ssh "$REMOTE_HOST" -p "$REMOTE_PORT" \
    "find /root/dataGet_output/Skills -mindepth 1 -maxdepth 1 -type d 2>/dev/null | wc -l" 2>/dev/null || echo "?")
REMOTE_SIZE=$(ssh "$REMOTE_HOST" -p "$REMOTE_PORT" \
    "du -sh /root/dataGet_output/Skills/ 2>/dev/null | cut -f1" 2>/dev/null || echo "?")

echo "  Phase 2 退出:   $PHASE2_EXIT"
echo "  远程 Skills:    $REMOTE_SKILLS 个"
echo "  远程大小:       $REMOTE_SIZE"

echo ""
echo "  Redis 最终状态:"
echo "    skills_download:completed: $(redis_remote GET skills_download:completed || echo '(empty)')"
echo "    skills_download:tasks:     $(redis_remote LLEN skills_download:tasks)"
echo "    skills_download:processing: $(redis_remote SCARD skills_download:processing)"

if [ "$START_TUNNEL" = "1" ]; then
    bash "$PROJECT_DIR/scripts/tunnel.sh" stop 2>/dev/null
fi

echo ""
echo "============================================"
