#!/bin/bash
# SSH 隧道管理 — Redis (16379 → 6379) + Prometheus (22222)
#
# 两个独立隧道进程（互不影响）:
#   Redis 隧道:     RemoteForward 16379 → 本地 localhost:6379（自动重连）
#                     远程机器连接 localhost:16379 即转发到本地 Redis（:6379）
#                     使用 16379 避免与远程自有 Redis（:6379）端口冲突
#   Prometheus 隧道: LocalForward 22222 → 远程 localhost:9100（自动重连）
#
# 关键设计:
#   - SSH config 中 linux-dev 不包含转发指令，转发全部由本脚本显式管理
#   - 每个隧道独立进程，单一转发失败不影响另一个
#   - 验证直接通过本地端口进行（docker exec / curl），不触发 SSH 转发
#
# 用法:
#   bash scripts/tunnel.sh start       启动隧道（后台运行）
#   bash scripts/tunnel.sh stop        停止隧道
#   bash scripts/tunnel.sh status      查看隧道状态
#   bash scripts/tunnel.sh restart     重启隧道

TUNNEL_REDIS_PID_FILE="/tmp/dataGet-tunnel-redis.pid"
TUNNEL_PROM_PID_FILE="/tmp/dataGet-tunnel-prom.pid"
SSH_HOST="linux-dev"
SSH_LOG="/tmp/dataGet-tunnel.log"

ensure_ssh_config() {
    if ! grep -q "Host linux-dev" ~/.ssh/config 2>/dev/null; then
        echo "错误: SSH config 中未找到 'linux-dev' 主机配置。"
        echo "请先在 ~/.ssh/config 中添加:"
        echo ""
        echo "  Host linux-dev"
        echo "    HostName <your-linux-dev-ip>"
        echo "    User root"
        echo "    Port 32483"
        exit 1
    fi
}

verify_redis() {
    if docker exec dataget-redis-1 redis-cli PING 2>/dev/null | grep -q "PONG"; then
        echo "  ✓ Redis :6379"
        return 0
    else
        echo "  ✗ Redis :6379 — 无法连接"
        return 1
    fi
}

verify_prometheus() {
    if curl -sf http://localhost:22222/metrics > /dev/null 2>&1; then
        echo "  ✓ Prometheus :22222 (远程 :9100)"
        return 0
    else
        echo "  ~ Prometheus :22222 (远程可能尚未启动指标服务器)"
        return 1
    fi
}

start_tunnel() {
    ensure_ssh_config

    # 清理所有遗留 SSH 进程（MSYS2/Git Bash 幽灵进程无法被普通 kill 终止）
    # 使用 wmic 确保端口转发不被旧进程占用
    wmic process where "name='ssh.exe'" call terminate > /dev/null 2>&1
    sleep 3

    # 检查是否部分已在运行
    local redis_alive=0
    local prom_alive=0

    if [ -f "$TUNNEL_REDIS_PID_FILE" ]; then
        local pid
        pid=$(cat "$TUNNEL_REDIS_PID_FILE")
        if kill -0 "$pid" 2>/dev/null; then
            redis_alive=1
        else
            rm -f "$TUNNEL_REDIS_PID_FILE"
        fi
    fi

    if [ -f "$TUNNEL_PROM_PID_FILE" ]; then
        local pid
        pid=$(cat "$TUNNEL_PROM_PID_FILE")
        if kill -0 "$pid" 2>/dev/null; then
            prom_alive=1
        else
            rm -f "$TUNNEL_PROM_PID_FILE"
        fi
    fi

    if [ "$redis_alive" = "1" ] && [ "$prom_alive" = "1" ]; then
        echo "隧道均已在运行"
        verify_redis
        verify_prometheus
        return 0
    fi

    # ---- Redis 隧道（auto-reconnect，关键路径） ----
    if [ "$redis_alive" = "0" ]; then
        nohup bash -c "
            while true; do
                echo \"[\$(date '+%H:%M:%S')] Redis 隧道连接: ${SSH_HOST} ...\" >> ${SSH_LOG}
                ssh -N \
                    -o ExitOnForwardFailure=yes \
                    -o ServerAliveInterval=30 \
                    -o ServerAliveCountMax=3 \
                    -o TCPKeepAlive=yes \
                    -o StrictHostKeyChecking=accept-new \
                    -o \"RemoteForward 16379 localhost:6379\" \
                    ${SSH_HOST} 2>>${SSH_LOG}
                echo \"[\$(date '+%H:%M:%S')] Redis 隧道断开，5 秒后重连...\" >> ${SSH_LOG}
                sleep 5
            done
        " > /dev/null 2>&1 &
        local redis_pid=$!
        echo "$redis_pid" > "$TUNNEL_REDIS_PID_FILE"
        echo "Redis 隧道启动中 (PID=$redis_pid)..."
    else
        echo "Redis 隧道已在运行，跳过"
    fi

    # ---- Prometheus 隧道（auto-reconnect，不影响核心功能） ----
    if [ "$prom_alive" = "0" ]; then
        nohup bash -c "
            while true; do
                echo \"[\$(date '+%H:%M:%S')] Prometheus 隧道连接: ${SSH_HOST} ...\" >> ${SSH_LOG}
                ssh -N \
                    -o ExitOnForwardFailure=yes \
                    -o ServerAliveInterval=30 \
                    -o ServerAliveCountMax=3 \
                    -o TCPKeepAlive=yes \
                    -o StrictHostKeyChecking=accept-new \
                    -o \"LocalForward 0.0.0.0:22222 localhost:9100\" \
                    ${SSH_HOST} 2>>${SSH_LOG}
                echo \"[\$(date '+%H:%M:%S')] Prometheus 隧道断开，5 秒后重连...\" >> ${SSH_LOG}
                sleep 5
            done
        " > /dev/null 2>&1 &
        local prom_pid=$!
        echo "$prom_pid" > "$TUNNEL_PROM_PID_FILE"
        echo "Prometheus 隧道启动中 (PID=$prom_pid)..."
    else
        echo "Prometheus 隧道已在运行，跳过"
    fi

    # 等待建立
    sleep 3

    local has_error=0
    echo ""
    echo "转发检查:"
    verify_redis || has_error=1
    verify_prometheus
    echo "日志: $SSH_LOG"

    return $has_error
}

stop_tunnel() {
    local any=0

    if [ -f "$TUNNEL_REDIS_PID_FILE" ]; then
        local pid
        pid=$(cat "$TUNNEL_REDIS_PID_FILE")
        if kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null
            echo "Redis 隧道已停止 (PID=$pid)"
            any=1
        fi
        rm -f "$TUNNEL_REDIS_PID_FILE"
    fi

    if [ -f "$TUNNEL_PROM_PID_FILE" ]; then
        local pid
        pid=$(cat "$TUNNEL_PROM_PID_FILE")
        if kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null
            echo "Prometheus 隧道已停止 (PID=$pid)"
            any=1
        fi
        rm -f "$TUNNEL_PROM_PID_FILE"
    fi

    if [ "$any" = "0" ]; then
        echo "隧道未在运行"
    fi
}

status_tunnel() {
    local redis_ok=0
    local prom_ok=0

    echo "状态:"
    if [ -f "$TUNNEL_REDIS_PID_FILE" ]; then
        local pid
        pid=$(cat "$TUNNEL_REDIS_PID_FILE")
        if kill -0 "$pid" 2>/dev/null; then
            echo "  Redis 隧道: 运行中 (PID=$pid)"
            redis_ok=1
        else
            echo "  Redis 隧道: 进程不存在"
            rm -f "$TUNNEL_REDIS_PID_FILE"
        fi
    else
        echo "  Redis 隧道: 未运行"
    fi

    if [ -f "$TUNNEL_PROM_PID_FILE" ]; then
        local pid
        pid=$(cat "$TUNNEL_PROM_PID_FILE")
        if kill -0 "$pid" 2>/dev/null; then
            echo "  Prometheus 隧道: 运行中 (PID=$pid)"
            prom_ok=1
        else
            echo "  Prometheus 隧道: 进程不存在"
            rm -f "$TUNNEL_PROM_PID_FILE"
        fi
    else
        echo "  Prometheus 隧道: 未运行"
    fi

    echo ""
    echo "转发检查:"
    verify_redis
    verify_prometheus

    echo ""
    echo "最近日志:"
    tail -3 "$SSH_LOG" 2>/dev/null || echo "  (无日志)"
}

case "${1:-status}" in
    start)
        start_tunnel
        ;;
    stop)
        stop_tunnel
        ;;
    restart)
        stop_tunnel
        sleep 1
        start_tunnel
        ;;
    status)
        status_tunnel
        ;;
    *)
        echo "用法: $0 {start|stop|status|restart}"
        exit 1
        ;;
esac
