"""
启动增量 Watcher（持久化后台进程）。

在 Windows 上创建一个真正独立的后台进程（不依赖任何 shell），
确保 watcher 能在 system idle 期间持续运行。

用法:
  python scripts/start_watcher.py                  # 启动（默认 30 分钟间隔）
  python scripts/start_watcher.py --interval 300    # 5 分钟间隔
  python scripts/start_watcher.py --once            # 单次运行
  python scripts/start_watcher.py --stop            # 停止已运行的 watcher
"""

import argparse
import os
import signal
import subprocess
import sys
import time

import redis as redis_module

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PID_FILE = os.path.join(PROJECT_ROOT, "watcher_pid.txt")
LOG_FILE = os.path.join(PROJECT_ROOT, "watcher_persistent.log")


def stop_watcher():
    """停止正在运行的 watcher。"""
    if not os.path.isfile(PID_FILE):
        print("没有运行中的 watcher（PID 文件不存在）")
        return

    with open(PID_FILE) as f:
        pid_str = f.read().strip()

    if not pid_str or not pid_str.isdigit():
        print(f"无效的 PID: {pid_str}")
        os.remove(PID_FILE)
        return

    pid = int(pid_str)
    try:
        os.kill(pid, signal.SIGTERM)
        print(f"已发送 SIGTERM 到 watcher (PID={pid})")
    except OSError as e:
        print(f"无法终止 PID={pid}: {e}")

    # 清理 Redis 锁
    try:
        r = redis_module.from_url("redis://localhost:6379/0", decode_responses=True)
        r.delete("incremental_watcher:running")
        for k in r.scan_iter("worker:*"):
            r.delete(k)
    except Exception:
        pass

    if os.path.isfile(PID_FILE):
        os.remove(PID_FILE)


def start_watcher(args: argparse.Namespace):
    """在后台启动增量 watcher。"""
    # 检查是否已有运行中的实例
    if os.path.isfile(PID_FILE):
        with open(PID_FILE) as f:
            old_pid = f.read().strip()
        if old_pid and old_pid.isdigit():
            try:
                os.kill(int(old_pid), 0)
                print(f"Watcher 已在运行 (PID={old_pid})")
                print(f"如需重启，先运行: python scripts/start_watcher.py --stop")
                return
            except OSError:
                print(f"发现过期 PID 文件 ({old_pid})，将被覆盖")
                os.remove(PID_FILE)

    # 构建命令行
    cmd = [
        sys.executable.replace("python.exe", "pythonw.exe"),
        "-u",
        os.path.join(PROJECT_ROOT, "scripts", "run_incremental_watcher.py"),
    ]

    if args.interval:
        cmd.extend(["--interval", str(args.interval)])
    if args.max_idle:
        cmd.extend(["--max-idle", str(args.max_idle)])
    if args.clone_workers:
        cmd.extend(["--clone-workers", str(args.clone_workers)])
    if args.tree_workers:
        cmd.extend(["--tree-workers", str(args.tree_workers)])
    if args.max_skills:
        cmd.extend(["--max-skills", str(args.max_skills)])
    if args.remote_phase3:
        cmd.append("--remote-phase3")
    if args.remote_host:
        cmd.extend(["--remote-host", args.remote_host])
    if args.remote_output:
        cmd.extend(["--remote-output", args.remote_output])
    if args.skip_wait:
        cmd.append("--skip-wait")
    if args.once:
        cmd.append("--once")

    # 清理 Redis 锁
    try:
        r = redis_module.from_url("redis://localhost:6379/0", decode_responses=True)
        r.delete("incremental_watcher:running")
        for k in r.scan_iter("worker:*"):
            r.delete(k)
    except Exception as e:
        print(f"警告: Redis 清理失败: {e}")

    # 启动 watcher（pythonw = 无窗口，CREATE_NO_WINDOW = 无控制台）
    log_fp = open(LOG_FILE, "a", encoding="utf-8")
    log_fp.write(f"\n{'='*60}\n")
    log_fp.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 启动 watcher\n")
    log_fp.write(f"  命令: {' '.join(cmd)}\n")
    log_fp.write(f"{'='*60}\n")
    log_fp.flush()

    DETACHED_PROCESS = 8
    CREATE_NO_WINDOW = 0x08000000

    proc = subprocess.Popen(
        cmd,
        cwd=PROJECT_ROOT,
        creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL,
        stdout=log_fp,
        stderr=subprocess.STDOUT,
    )
    log_fp.close()

    # 保存 PID
    with open(PID_FILE, "w") as f:
        f.write(str(proc.pid))

    print(f"Watcher 已启动 (PID={proc.pid})")
    print(f"日志文件: {LOG_FILE}")
    print(f"PID 文件: {PID_FILE}")
    print(f"间隔: {args.interval}s")
    print(f"远程 Phase 3: {'是' if args.remote_phase3 else '否'}")

    # 等待一会儿检查进程是否存活
    time.sleep(5)
    try:
        os.kill(proc.pid, 0)
        print(f"进程存活确认 ✓")
    except OSError:
        print(f"警告: 进程似乎已退出")
        # 检查日志
        if os.path.isfile(LOG_FILE):
            with open(LOG_FILE) as f:
                lines = f.readlines()
                for line in lines[-10:]:
                    print(f"  {line.rstrip()}")


def main():
    parser = argparse.ArgumentParser(description="启动/停止增量 Watcher")
    parser.add_argument("--interval", type=int, default=1800, help="检测间隔（秒）")
    parser.add_argument("--max-idle", type=int, default=600)
    parser.add_argument("--clone-workers", type=int, default=8)
    parser.add_argument("--tree-workers", type=int, default=4)
    parser.add_argument("--max-skills", type=int, default=None)
    parser.add_argument("--remote-phase3", action="store_true", help="远程执行 Phase 3")
    parser.add_argument("--remote-host", type=str, default="linux-dev")
    parser.add_argument("--remote-output", type=str, default="/root/dataGet_output")
    parser.add_argument("--skip-wait", action="store_true")
    parser.add_argument("--once", action="store_true", help="单次模式")
    parser.add_argument("--stop", action="store_true", help="停止 watcher")

    args = parser.parse_args()

    if args.stop:
        stop_watcher()
        return

    start_watcher(args)


if __name__ == "__main__":
    main()
