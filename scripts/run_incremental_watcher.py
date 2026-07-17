"""
Incremental Watcher — Phase 4: 持续检测 skills.sh API 新技能并触发更新。

工作流（循环）:
  1. Phase 4a: scrapy crawl skills_incremental（检测新技能，推送至 skills_tree:tasks）
  2. 检查 skills_tree:tasks 队列，有任务则执行 Phase 2 + Phase 3
  3. Phase 2:   scrapy crawl skills_tree（Tree API 匹配）
  4. Phase 3:   scrapy crawl skills_download（git sparse checkout）
  5. 间隔 sleep → 回到步骤 1

启动时机：
  - Phase 3 队列为空且无 processing 中条目
  - 编排脚本等待 Phase 3 完成后再启动

用法:
  python scripts/run_incremental_watcher.py                         # 持续运行（默认间隔 30 分钟）
  python scripts/run_incremental_watcher.py --once                  # 单次检测（不循环）
  python scripts/run_incremental_watcher.py --interval 300          # 每 5 分钟检测一次
  python scripts/run_incremental_watcher.py --max-idle 120          # Phase 3 空闲超时
  python scripts/run_incremental_watcher.py --clone-workers 8       # 克隆并发数
"""

import argparse
import os
import subprocess
import sys
import time

# Windows 编码修复 — Git Bash 下 Python 检测 stdout 为 gbk (codepage 936)，
# 中文输出会乱码或抛出 UnicodeEncodeError。强制 UTF-8 使终端输出正常。
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import redis as redis_module


class IncrementalWatcher:
    """增量更新检测循环编排。"""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.python = sys.executable
        self._pid = os.getpid()

        # Redis 连接
        redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
        self._redis = redis_module.from_url(redis_url, decode_responses=True)
        self._redis.ping()
        print(f"[Watcher] Redis 已连接: {redis_url}")

        # 锁 key（防止多实例重叠运行）
        self._lock_key = "incremental_watcher:running"
        self._lock_value = str(self._pid)

        # 统计
        self._cycle_count = 0
        self._total_new_skills = 0
        self._last_known_size = 0

    # ============ Phase 队列检查 ============

    def _phase3_is_done(self) -> bool:
        """检查 Phase 3 是否已完成（队列空 + processing 空）。"""
        task_queue = self._redis.llen("skills_download:tasks")
        processing = self._redis.scard("skills_download:processing")
        return task_queue == 0 and processing == 0

    def _has_tree_tasks(self) -> bool:
        """检查是否有待处理的 Phase 2 任务。"""
        return self._redis.llen("skills_tree:tasks") > 0

    # ============ 锁管理 ============

    def _pid_alive(self, pid: int) -> bool:
        """检查 PID 是否存活（跨平台）。"""
        try:
            os.kill(pid, 0)
            return True
        except (OSError, PermissionError):
            return False

    def _acquire_lock(self) -> bool:
        """尝试获取运行锁（PID 作为锁值，新实例可检测旧实例是否存活）。"""
        locked = self._redis.set(self._lock_key, self._lock_value,
                                  nx=True, ex=600)
        if locked is not None:
            return True

        # 锁被占用 → 检查持有者是否存活
        current_val = self._redis.get(self._lock_key)
        if current_val and current_val.isdigit():
            old_pid = int(current_val)
            if not self._pid_alive(old_pid):
                self.log(f"锁持有者 PID={old_pid} 已死，继承锁", error=True)
                self._redis.delete(self._lock_key)
                locked = self._redis.set(self._lock_key, self._lock_value,
                                          nx=True, ex=600)
                if locked is not None:
                    return True

        return False

    def _release_lock(self):
        """释放锁（仅当锁值仍为自己时）。"""
        try:
            own = self._redis.get(self._lock_key)
            if own == self._lock_value:
                self._redis.delete(self._lock_key)
        except Exception:
            pass

    def _cleanup_stale_instances(self):
        """启动时清理同一主机上残留的旧 watcher 进程。"""
        my_pid = self._pid
        count = 0
        try:
            if sys.platform == "win32":
                result = subprocess.run(
                    ["tasklist", "/FI", "IMAGENAME eq python.exe", "/FO", "CSV"],
                    capture_output=True, text=True, timeout=10,
                )
                # tasklist CSV 格式: "name","pid",...
                for line in result.stdout.splitlines():
                    if "run_incremental_watcher" in line:
                        parts = line.split(",")
                        if len(parts) >= 2:
                            pid_str = parts[1].strip('"')
                            try:
                                pid = int(pid_str)
                                if pid != my_pid:
                                    os.kill(pid, 9)
                                    count += 1
                            except (ValueError, OSError):
                                pass
            else:
                result = subprocess.run(
                    ["ps", "aux"], capture_output=True, text=True, timeout=10,
                )
                for line in result.stdout.splitlines():
                    if "run_incremental_watcher" in line:
                        parts = line.split()
                        if len(parts) >= 2:
                            pid_str = parts[1]
                            try:
                                pid = int(pid_str)
                                if pid != my_pid:
                                    os.kill(pid, 9)
                                    count += 1
                            except (ValueError, OSError):
                                pass
        except Exception as e:
            self.log(f"清理旧实例异常: {e}", error=True)

        if count:
            self.log(f"清理 {count} 个残留 watcher 进程", error=True)

    # ============ 各阶段执行 ============

    def _run_spider(self, spider_name: str, extra_args: list[str] | None = None,
                    timeout: int | None = None) -> int:
        """运行 scrapy crawl 并等待完成，返回 exit code。"""
        cmd = [
            self.python, "-m", "scrapy", "crawl", spider_name,
            "-s", "LOG_LEVEL=INFO",
        ]
        if extra_args:
            cmd.extend(extra_args)

        self.log(f"启动 {spider_name} ...")
        result = subprocess.run(
            cmd, cwd=self.project_root,
            capture_output=False,
            timeout=timeout,
        )
        return result.returncode

    def _phase_4a_detect(self) -> bool:
        """Phase 4a: 检测新技能。

        Returns: True 表示发现新技能且已推送到 skills_tree:tasks
        """
        extra = []
        if self.args.max_skills is not None:
            extra.extend(["-a", f"max_skills={self.args.max_skills}"])

        ret = self._run_spider("skills_incremental", extra_args=extra)

        # 检查是否有新任务
        queue_size = self._redis.llen("skills_tree:tasks")
        if queue_size > 0:
            self.log(f"Phase 4a 发现新技能，skills_tree:tasks 队列: {queue_size} 个仓库任务")
            return True
        return False

    def _phase_2_tree(self):
        """Phase 2: Tree API 匹配。"""
        self._run_spider("skills_tree")

    def _phase_3_download(self):
        """Phase 3: git sparse checkout。

        当 --remote-phase3 启用时，通过 SSH 在远程机器执行 skills_download。
        需要 SSH 隧道（RemoteForward 6379）确保远程可访问本地 Redis。
        """
        if self.args.remote_phase3:
            self._phase_3_remote()
        else:
            self._phase_3_local()

    def _phase_3_local(self):
        """Phase 3 本地执行（默认）。"""
        extra = [
            "-a", f"mode=poll",
            "-a", f"max_idle={self.args.max_idle}",
            "-a", f"clone_workers={self.args.clone_workers}",
        ]
        self._run_spider("skills_download", extra_args=extra,
                        timeout=self.args.max_idle + 3600)

    def _phase_3_remote(self):
        """Phase 3 远程执行：通过 SSH 在远程开发机上运行 skills_download。

        依赖条件：
        - SSH config 中已配置 {self.args.remote_host} Host
        - SSH 隧道已启动（tunnel.sh start）确保远程可连接本地 Redis
        - 远程机器上已同步项目代码并安装依赖
        - .env 文件中的 GITHUB_TOKENS 已同步到远程
        """
        import subprocess
        self.log(f"远程 Phase 3: 通过 SSH 在 {self.args.remote_host} 执行 skills_download ...")

        remote_cmd = (
            f"cd /root/dataGet && "
            f"nohup bash scripts/run_remote_phase3.sh "
            f"--workers {self.args.clone_workers} "
            f"--max-idle {self.args.max_idle} "
            f"--output {self.args.remote_output} "
            f"> /tmp/phase3_incremental.log 2>&1 < /dev/null &"
        )

        # SSH 执行（后台启动）
        ssh_cmd = [
            "ssh", self.args.remote_host, remote_cmd,
        ]
        subprocess.run(ssh_cmd, capture_output=True, timeout=30)
        self.log(f"远程 Phase 3 已在 {self.args.remote_host} 上后台启动")

        # 等待 Phase 3 完成（队列清空 + processing 清空）
        self.log("等待远程 Phase 3 消费队列...")
        wait_start = time.time()
        max_wait = self.args.max_idle + 3600
        dl_queue = self._redis.llen("skills_download:tasks")
        dl_processing = self._redis.scard("skills_download:processing")
        while (dl_queue > 0 or dl_processing > 0) and (time.time() - wait_start < max_wait):
            time.sleep(10)
            dl_queue = self._redis.llen("skills_download:tasks")
            dl_processing = self._redis.scard("skills_download:processing")

        elapsed = time.time() - wait_start
        self.log(f"远程 Phase 3 完成 (队列={dl_queue}, processing={dl_processing}, 等待={int(elapsed)}s)")

        # 回传远程 Phase 3 日志到本地 logs/remote/
        self._retrieve_remote_logs()

    def _retrieve_remote_logs(self):
        """从远程主机 scp Phase 3 日志到本地 logs/remote/ 目录。"""
        local_log_dir = os.path.join(self.project_root, "logs", "remote")
        os.makedirs(local_log_dir, exist_ok=True)

        # 查找远程最新日志
        result = subprocess.run(
            ["ssh", self.args.remote_host,
             f"ls -t {self.args.remote_output}/logs/phase3_*.log 2>/dev/null | head -1"],
            capture_output=True, text=True, timeout=15,
        )
        if result.returncode != 0 or not result.stdout.strip():
            self.log("远程无 Phase 3 日志文件可回传", error=True)
            return

        remote_log_path = result.stdout.strip()
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        local_path = os.path.join(local_log_dir, f"phase3_remote_{timestamp}.log")

        scp_result = subprocess.run(
            ["scp", f"{self.args.remote_host}:{remote_log_path}", local_path],
            capture_output=True, text=True, timeout=60,
        )
        if scp_result.returncode == 0:
            # 同时保留一份 phase3_latest.log 覆盖
            latest_path = os.path.join(local_log_dir, "phase3_latest.log")
            import shutil
            shutil.copy2(local_path, latest_path)
            self.log(f"远程日志已回传: {local_path}")
        else:
            self.log(f"远程日志回传失败: {scp_result.stderr.strip()[:200]}", error=True)

    # ============ 等待条件 ============

    def _wait_for_phase3_completion(self):
        """等待 Phase 3 完成（队列空 + processing 空）。"""
        if self.args.skip_wait:
            return

        self.log("等待 Phase 3 完成（队列空 + 无进行中克隆）...")
        wait_start = time.time()
        while not self._phase3_is_done():
            elapsed = time.time() - wait_start
            if elapsed > 1800:  # 最多等 30 分钟
                self.log("等待 Phase 3 超时（30min），跳过等待继续")
                return
            if int(elapsed) % 30 == 0:
                q = self._redis.llen("skills_download:tasks")
                p = self._redis.scard("skills_download:processing")
                self.log(f"  Phase 3 仍在运行: queue={q}, processing={p} (等待 {int(elapsed)}s)")
            time.sleep(5)

        self.log("Phase 3 已完成")

    # ============ 循环主逻辑 ============

    def run(self):
        """主循环。"""
        self.log("=" * 60)
        self.log(f"Incremental Watcher 启动")
        self.log(f"  间隔:       {self.args.interval}s")
        self.log(f"  Phase 3 空闲超时: {self.args.max_idle}s")
        self.log(f"  克隆线程:   {self.args.clone_workers}")
        self.log(f"  Tree 并发:  {self.args.tree_workers}")
        self.log(f"  新技能上限: {self.args.max_skills or '不限'}")
        self.log(f"  模式:       {'单次检测' if self.args.once else '持续循环'}")
        self.log("=" * 60)
        print()

        # 等待 Phase 3 完成
        self._wait_for_phase3_completion()

        while True:
            self._cycle_count += 1
            self.log(f"── 第 {self._cycle_count} 轮增量检测 ──")

            # 获取运行锁
            if not self._acquire_lock():
                self.log("另一实例正在运行，跳过本轮")
                time.sleep(self.args.interval)
                continue

            try:
                # Phase 4a: 检测新技能
                has_new = self._phase_4a_detect()

                if has_new:
                    # Phase 2: Tree API 匹配
                    self.log("新技能发现，启动 Phase 2 (skills_tree)...")
                    self._phase_2_tree()

                    # 检查 Phase 2 是否产生了下载任务
                    dl_queue = self._redis.llen("skills_download:tasks")
                    if dl_queue > 0:
                        self.log(f"Phase 2 完成，启动 Phase 3 (skills_download)，队列: {dl_queue}")
                        self._phase_3_download()
                    else:
                        self.log("Phase 2 未产生下载任务，跳过 Phase 3")

                    # 汇总统计
                    new_count = self._redis.scard("skills:known") - self._last_known_size
                    self._total_new_skills += max(0, new_count)
                else:
                    self.log("skills.sh 无新增技能")
            except Exception as e:
                self.log(f"增量检测异常: {e}", error=True)
            finally:
                self._release_lock()

            # 记录本轮后的已知集大小
            self._last_known_size = self._redis.scard("skills:known")

            # 输出累计统计
            self.log(
                f"第 {self._cycle_count} 轮完成 — skills:known 共 "
                f"{self._redis.scard('skills:known')} 条, "
                f"累计新增 {self._total_new_skills} 技能"
            )

            # 单次模式退出
            if self.args.once:
                self.log("单次模式退出")
                break

            # 间隔等待
            next_run = self.args.interval
            self.log(f"等待 {next_run}s 后下一轮检测...")
            print()
            time.sleep(next_run)

    def log(self, msg: str, error: bool = False):
        prefix = "[Watcher]" if not error else "[Watcher ERROR]"
        ts = time.strftime("%H:%M:%S")
        print(f"{ts} {prefix} {msg}")


def main():
    parser = argparse.ArgumentParser(
        description="Incremental Watcher — Phase 4: 持续检测 skills.sh 新技能",
    )
    parser.add_argument(
        "--interval", type=int, default=1800,
        help="检测间隔秒数（默认 1800 = 30 分钟）",
    )
    parser.add_argument(
        "--max-idle", type=int, default=120,
        help="Phase 3 空闲超时秒数（默认 120）",
    )
    parser.add_argument(
        "--clone-workers", type=int, default=4,
        help="Phase 3 并行克隆线程数（默认 4）",
    )
    parser.add_argument(
        "--tree-workers", type=int, default=4,
        help="Phase 2 Tree API 并发请求数（默认 4）",
    )
    parser.add_argument(
        "--max-skills", type=int, default=None,
        help="单轮新技能处理上限（默认不限）",
    )
    parser.add_argument(
        "--once", action="store_true",
        help="单次检测模式（不循环）",
    )
    parser.add_argument(
        "--skip-wait", action="store_true",
        help="跳过等待 Phase 3 完成",
    )
    parser.add_argument(
        "--remote-phase3", action="store_true",
        help="远程执行 Phase 3（通过 SSH 在远程 Linux 机器上运行 git clone）",
    )
    parser.add_argument(
        "--remote-host", type=str, default="linux-dev",
        help="远程 SSH 主机（SSH config Host 名称，默认 linux-dev）",
    )
    parser.add_argument(
        "--remote-output", type=str, default="/root/dataGet_output",
        help="远程机器 Skills 输出目录（默认 /root/dataGet_output）",
    )
    args = parser.parse_args()

    # 检查 Redis
    redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    try:
        r = redis_module.from_url(redis_url, decode_responses=True)
        r.ping()
        r.close()
    except Exception as e:
        print(f"[ERROR] Redis 不可用 ({redis_url}): {e}", file=sys.stderr)
        sys.exit(1)

    watcher = IncrementalWatcher(args)
    try:
        watcher.run()
    except KeyboardInterrupt:
        print("\n[Watcher] 用户中断，退出")
    except Exception as e:
        print(f"[Watcher] 致命错误: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
