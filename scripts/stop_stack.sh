#!/bin/bash
# dataGet 分布式爬虫 — 优雅停止
#
# 使用方式:
#   bash scripts/stop_stack.sh                          # 停止全部
#   bash scripts/stop_stack.sh --keep-infra             # 保留 Redis/Prometheus/Grafana/MinIO

set -e

PROJECT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_ROOT"

KEEP_INFRA=false
[[ "$1" == "--keep-infra" ]] && KEEP_INFRA=true

echo "============================================"
echo " dataGet 分布式爬虫 — 停止"
echo "============================================"

# ── 1. 停止 Worker ──
echo ""
echo "停止 Worker..."
for service in discovery tree download; do
    if docker compose ps -q "$service" 2>/dev/null | grep -q .; then
        echo "  → 停止 $service..."
        docker compose stop "$service" 2>/dev/null || true
    fi
done

# ── 2. 等待 Workers 优雅退出 ──
echo "  等待 3 秒让 Worker 优雅退出..."
sleep 3

# ── 3. 强制清理剩余容器 ──
echo "  强制清理..."
docker compose kill discovery tree download 2>/dev/null || true
docker rm -f discovery-worker 2>/dev/null || true

# ── 4. 停止基础设施 ──
if [ "$KEEP_INFRA" = true ]; then
    echo ""
    echo "保留基础设施 (Redis/Prometheus/Grafana/MinIO)..."
else
    echo ""
    echo "停止全部基础设施..."
    docker compose down --remove-orphans --volumes 2>/dev/null || true
    echo "  全部已停止"
fi

echo ""
echo "✓ 已停止"
