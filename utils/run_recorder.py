"""
Run Recorder — 运行记录器

记录每一次完整运行（Phase 1→4 或单 Phase）的各阶段耗时与下载情况。
输出到 run_logs/ 目录，包含 JSON 详细记录和 SUMMARY.md 汇总。

用法:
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
    print(recorder.summary_text())
"""

import json
import os
import time
from datetime import datetime
from pathlib import Path

# ── 路径 ────────────────────────────────────────────────────────────────

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_LOG_DIR = _PROJECT_ROOT / "run_logs"


# ── 阶段定义 ────────────────────────────────────────────────────────────

PHASE_LABELS = {
    "skills_discovery":  "Phase 1  — API Discovery",
    "skills_tree":       "Phase 2  — Tree API 匹配",
    "skills_download":   "Phase 3  — git clone 下载",
    "skills_incremental":"Phase 4a — 增量更新检测",
}


class RunRecorder:
    """单次运行的记录器。"""

    def __init__(self, config: dict | None = None):
        self.run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.start_time = time.time()
        self.config = config or {}
        self.phases: dict[str, dict] = {}
        self._active_phase: str | None = None
        self._phase_start: float | None = None

        _LOG_DIR.mkdir(parents=True, exist_ok=True)

    # ── 阶段计时 ────────────────────────────────────────────────────────

    def phase_start(self, phase: str):
        """标记某阶段开始。

        Args:
            phase: 阶段名称，如 skills_discovery / skills_tree / skills_download
        """
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._active_phase = phase
        self._phase_start = time.time()
        self.phases.setdefault(phase, {})["start_time"] = now

    def phase_end(self, phase: str, **stats):
        """标记某阶段结束，记录耗时和统计。

        Args:
            phase: 阶段名称，须与 phase_start 一致
            **stats: 阶段统计数据（如 skills_found, ok, fail 等）
        """
        if phase not in self.phases:
            self.phases.setdefault(phase, {})
        if phase == self._active_phase and self._phase_start is not None:
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            elapsed = round(time.time() - self._phase_start, 1)
            self.phases[phase]["end_time"] = now
            self.phases[phase]["duration_seconds"] = elapsed
            self._active_phase = None
            self._phase_start = None
        self.phases[phase].update({k: v for k, v in stats.items() if v is not None})

    # ── 完整运行记录 ────────────────────────────────────────────────────

    def finalize(self):
        """完成本次记录，写入 JSON 并追加到 SUMMARY.md。"""
        total_duration = round(time.time() - self.start_time, 1)
        record = {
            "run_id": self.run_id,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "total_duration_seconds": total_duration,
            "config": self.config,
            "phases": self.phases,
        }

        # 写入 JSON
        json_path = _LOG_DIR / f"{self.run_id}.json"
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
        print(f"[RunRecorder] JSON → {json_path}")

        # 追加 SUMMARY.md
        summary_path = _LOG_DIR / "SUMMARY.md"
        summary_line = self._summary_line(total_duration)
        is_new = not summary_path.exists()
        with open(summary_path, "a", encoding="utf-8") as f:
            if is_new:
                f.write("# 运行记录汇总\n\n")
                f.write("| 运行时间 | 运行 ID | 总耗时 | Phase1 技能 | Phase2 匹配 | Phase3 OK/Skip/Fail | 磁盘技能数 | 磁盘大小 | 增量 | 配置 |\n")
                f.write("|---|---|---|---|---|---|---|---|---|---|\n")
            f.write(summary_line + "\n")

        print(f"[RunRecorder] 摘要 → {summary_path}")

    # ── 文本摘要 ────────────────────────────────────────────────────────

    def summary_text(self) -> str:
        """生成人类可读的文本摘要。"""
        total = round(time.time() - self.start_time, 1)
        lines = [
            f"╔══ 运行记录 {self.run_id} ══╗",
            f"总耗时: {_fmt_duration(total)}",
        ]
        for phase, data in self.phases.items():
            dur = data.get("duration_seconds")
            label = PHASE_LABELS.get(phase, phase)
            dur_str = _fmt_duration(dur) if dur else "-"
            stats = ", ".join(f"{k}={v}" for k, v in data.items()
                             if k not in ("start_time", "end_time", "duration_seconds"))
            lines.append(f"  {label}: {dur_str}  [{stats}]")
        lines.append("╘" + "═" * 40 + "╛")
        return "\n".join(lines)

    # ── 内部 ────────────────────────────────────────────────────────────

    def _summary_line(self, total_duration: float) -> str:
        """生成 SUMMARY.md 中的一行。"""
        p1 = self.phases.get("skills_discovery", {})
        p2 = self.phases.get("skills_tree", {})
        p3 = self.phases.get("skills_download", {})
        p4 = self.phases.get("skills_incremental", {})

        ts = datetime.now().strftime("%Y-%m-%d %H:%M")

        return (
            f"| {ts}"
            f" | `{self.run_id}`"
            f" | {_fmt_duration(total_duration)}"
            f" | {p1.get('skills_found', '-')}/{p1.get('repos_found', '-')}"
            f" | {p2.get('skills_matched', '-')}/{p2.get('repos_processed', '-')}"
            f" | {p3.get('ok', '-')}/{p3.get('skip', '-')}/{p3.get('fail', '-')}"
            f" | {p3.get('total_skills', '-')}"
            f" | {_fmt_gb(p3.get('disk_size_gb'))}"
            f" | {p4.get('new_skills', '-')}"
            f" | {_fmt_config(self.config)}"
            f" |"
        )


# ── 辅助函数 ────────────────────────────────────────────────────────────

def _fmt_duration(seconds: float) -> str:
    """将秒数格式化为可读字符串。"""
    if seconds < 60:
        return f"{seconds:.0f}s"
    if seconds < 3600:
        return f"{seconds/60:.1f}min"
    return f"{seconds/3600:.1f}h"


def _fmt_gb(val) -> str:
    """格式化 GB 值。"""
    if val is None or val == "-":
        return "-"
    return f"{val}GB"


def _fmt_config(config: dict) -> str:
    """将配置压缩为短字符串。"""
    if not config:
        return "-"
    parts = []
    for k, v in sorted(config.items()):
        if k in ("clone_workers", "max_idle", "mode", "remote_host"):
            parts.append(f"{k}={v}")
    return " ".join(parts)


# ── 独立运行：打印已有记录 ──────────────────────────────────────────────

def list_runs(limit: int = 10, json_only: bool = False):
    """列出最近的运行记录。

    Args:
        limit: 显示最近多少条
        json_only: True 只列出 JSON 文件名，False 打印摘要
    """
    json_files = sorted(_LOG_DIR.glob("*.json"), reverse=True)[:limit]
    if not json_files:
        print("run_logs/ 中没有运行记录")
        return

    if json_only:
        for f in json_files:
            print(f.name)
        return

    for f in json_files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            total = data.get("total_duration_seconds", 0)
            p3 = data.get("phases", {}).get("skills_download", {})
            ok = p3.get("ok", "-")
            fail = p3.get("fail", "-")
            skip = p3.get("skip", "-")
            ts = data.get("timestamp", "?")
            print(f"  [{data['run_id']}]  {ts}  "
                  f"耗时:{_fmt_duration(total)}  "
                  f"P3 OK/Skip/Fail={ok}/{skip}/{fail}")
        except (json.JSONDecodeError, KeyError):
            print(f"  {f.name}  (解析失败)")


def show_run(run_id: str):
    """打印指定 run_id 的完整详情。"""
    fpath = _LOG_DIR / f"{run_id}.json"
    if not fpath.exists():
        print(f"未找到运行记录: {run_id}")
        return
    data = json.loads(fpath.read_text(encoding="utf-8"))
    total = data.get("total_duration_seconds", 0)
    print(f"运行: {data.get('run_id', '?')}")
    print(f"时间: {data.get('timestamp', '?')}")
    print(f"总耗时: {_fmt_duration(total)}")
    print(f"配置: {json.dumps(data.get('config', {}), ensure_ascii=False)}")
    print()

    phases = data.get("phases", {})
    for pname, pdata in sorted(phases.items()):
        dur = pdata.get("duration_seconds")
        label = PHASE_LABELS.get(pname, pname)
        dur_str = _fmt_duration(dur) if dur else "-"
        stats = {k: v for k, v in pdata.items()
                 if k not in ("start_time", "end_time", "duration_seconds")}
        stats_str = ", ".join(f"{k}={v}" for k, v in stats.items()) if stats else "(无统计)"
        print(f"  {label}: {dur_str}  [{stats_str}]")


# ── CLI ─────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("用法:")
        print("  python -m utils.run_recorder list         # 列出最近 10 条记录")
        print("  python -m utils.run_recorder show <id>    # 查看某次记录详情")
        sys.exit(0)

    cmd = sys.argv[1]
    if cmd == "list":
        list_runs()
    elif cmd == "show" and len(sys.argv) >= 3:
        show_run(sys.argv[2])
    else:
        print(f"未知命令: {cmd}")
