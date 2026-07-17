#!/bin/bash
# dataGet 分布式爬虫 — 一键启动
# 按顺序启动基础设施 → 种子注入 → Phase 1 → Phase 2+3
#
# 使用方式:
#   bash scripts/start_stack.sh                      # 默认 2 Tree + 2 Download
#   TREE_WORKERS=4 DOWNLOAD_WORKERS=4 bash scripts/start_stack.sh  # 自定义数量
#   bash scripts/start_stack.sh --quick              # 跳过 Phase 1（队列已有数据）

set -e

PROJECT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_ROOT"

TREE_WORKERS="${TREE_WORKERS:-2}"
DOWNLOAD_WORKERS="${DOWNLOAD_WORKERS:-2}"
QUICK_MODE=false
[[ "$1" == "--quick" ]] && QUICK_MODE=true

echo "============================================"
echo " dataGet 分布式爬虫 — 启动"
echo "   Tree Workers:    $TREE_WORKERS"
echo "   Download Workers: $DOWNLOAD_WORKERS (各 4 克隆线程)"
echo "   Quick Mode:      $QUICK_MODE"
echo "============================================"

# ── 1. 启动基础设施 ──
echo ""
echo "[1/5] 启动基础设施 (Redis, Prometheus, Grafana, MinIO)..."
docker compose up -d redis prometheus grafana minio

# 自动打开监控面板
python -m webbrowser "http://localhost:3000" 2>/dev/null || \
    echo "  可手动打开监控面板: http://localhost:3000 (admin/admin)"

# ── 2. 等待 Redis 就绪 ──
echo ""
echo "[2/5] 等待 Redis 就绪..."
for i in $(seq 1 30); do
    if docker compose exec redis redis-cli ping 2>/dev/null | grep -q PONG; then
        echo "  Redis 就绪"
        break
    fi
    sleep 1
done

# ── 3. 注入种子数据 ──
echo ""
echo "[3/5] 注入种子数据到 Redis 队列..."
docker compose run --rm scheduler

# ── 4. Phase 1: Discovery（除非 --quick）──
if [ "$QUICK_MODE" = false ]; then
    echo ""
    echo "[4/5] 启动 Discovery Worker (Phase 1: API 发现)..."
    docker compose run -d --name discovery-worker discovery
    echo "  等待 Phase 1 完成..."
    if docker wait discovery-worker 2>/dev/null; then
        echo "  Phase 1 完成"
        docker rm discovery-worker 2>/dev/null || true
    else
        echo "  ⚠ Phase 1 容器已退出或不存在，继续执行..."
    fi
else
    echo ""
    echo "[4/5] --quick 模式: 跳过 Phase 1"
fi

# ── 5. 启动 Phase 2 + 3 ──
echo ""
echo "[5/5] 启动 Tree + Download Workers (Phase 2+3)..."
docker compose up -d --scale tree=$TREE_WORKERS --scale download=$DOWNLOAD_WORKERS tree download

# 更新 Prometheus targets（等待容器就绪后获取实际 IP）
echo "  更新 Prometheus targets..."
sleep 3
python "$PROJECT_ROOT/scripts/update_prometheus_targets.py" 2>/dev/null || \
    echo "  ⚠ Prometheus targets 更新跳过"

echo ""
echo "============================================"
echo " ✓ 启动完成!"
echo "============================================"
echo "  Grafana:     http://localhost:3000 (admin/admin)"
echo "  Prometheus:  http://localhost:9090"
echo "  MinIO API:   http://localhost:9000"
echo "  MinIO Console: http://localhost:9001"
echo ""
echo " 查看日志:"
echo "    docker compose logs -f tree download"
echo " 停止:"
echo "    bash scripts/stop_stack.sh"
echo "============================================"
