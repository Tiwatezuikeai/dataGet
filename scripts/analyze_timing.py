"""分析 Phase 3 (skills_download) 的时间分布"""
from datetime import datetime

# 原始进度数据：(时间, 累计仓库, 累计OK技能, 累计失败)
progress = [
    ("10:00:29", 50, 747, 0),
    ("10:02:16", 100, 1960, 0),
    ("10:03:44", 150, 2522, 0),
    ("10:09:30", 200, 3856, 4),
    ("10:24:24", 250, 4183, 26),
    ("10:26:36", 300, 4694, 26),
    ("10:32:01", 350, 5309, 26),
    ("10:37:26", 400, 5509, 29),
    ("10:50:02", 450, 5888, 37),
    ("11:08:53", 500, 6269, 40),
    ("11:42:22", 550, 6587, 51),
    ("11:56:19", 600, 6793, 115),
    ("12:08:27", 650, 7204, 122),
    ("12:28:37", 700, 7482, 127),
    ("13:04:19", 750, 7626, 148),
    ("13:20:00", 800, 7727, 172),
    ("13:34:59", 850, 8097, 183),
    ("13:55:59", 900, 8234, 215),
    ("14:22:30", 950, 8435, 227),
]

start = datetime.strptime("2026-06-29 09:59:17", "%Y-%m-%d %H:%M:%S")

labels = ["冷启动", "快速仓", "中速仓", "超时涌现", "慢速仓", "超时地狱"]
cuts = [50, 200, 400, 600, 800, 950]

print(f"{'批次':>8}  {'时段':>12}  {'耗时':>7}  {'仓库':>5}  {'技能+':>7}  {'失败+':>7}  {'速率':>8}  {'阶段':>10}")
print("=" * 75)

prev_ts = start
prev_repos = 0
prev_skills = 0
prev_fails = 0
phases = {}

for i, (tstr, repos, skills, fails) in enumerate(progress):
    ts = datetime.strptime(f"2026-06-29 {tstr}", "%Y-%m-%d %H:%M:%S")
    delta_repos = repos - prev_repos
    delta_skills = skills - prev_skills
    delta_fails = fails - prev_fails
    duration = (ts - prev_ts).total_seconds()
    rate = delta_repos / (duration / 60) if duration > 0 else 0

    for cutoff, label in zip(cuts, labels):
        if repos <= cutoff:
            phase = label
            break

    batch = f"{prev_repos}-{repos}"
    print(f"{batch:>8}  {prev_ts.strftime('%H:%M')}-{ts.strftime('%H:%M')}  {duration/60:>6.1f}m  {delta_repos:>5}  {delta_skills:>+7}  {delta_fails:>+7}  {rate:>7.1f}/m  {phase:>10}")

    if phase not in phases:
        phases[phase] = {"time": 0, "repos": 0, "skills": 0, "fails": 0}
    phases[phase]["time"] += duration
    phases[phase]["repos"] += delta_repos
    phases[phase]["skills"] += delta_skills
    phases[phase]["fails"] += delta_fails
    prev_ts = ts
    prev_repos = repos
    prev_skills = skills
    prev_fails = fails

total_time = (prev_ts - start).total_seconds()
print(f"\nPhase 3 总耗时: {total_time/60:.1f} 分钟 ({total_time/3600:.2f} 小时)")
print(f"处理仓库: {prev_repos}/1015, 技能: {prev_skills}, 失败: {prev_fails}")
print()

print("=" * 65)
print("阶段汇总 (按仓库特征分组):")
print("-" * 65)
for label in labels:
    if label in phases:
        p = phases[label]
        pct = p["time"] / total_time * 100
        min_per_repo = (p["time"] / p["repos"]) / 60 if p["repos"] > 0 else 0
        skills_per_min = p["skills"] / (p["time"] / 60) if p["time"] > 0 else 0
        print(f"  {label:>8}: {p['time']/60:>5.1f}m {pct:>5.1f}%  "
              f"| {p['repos']:>3} repos  {p['skills']:>5} skills  {p['fails']:>3} fail "
              f"| {skills_per_min:>4.0f} skills/min")

# === 超时精确分析 ===
print()
print("=" * 65)
print("超时成本精算 (考虑 8 线程并行):")
print("-" * 65)

timeout_count = 281
workers = 8

# 超时的墙钟时间：在最坏的情况下，所有8个线程同时超时
# 实际观察: 速率从 25repo/min 降到 1.5repo/min 是超时的累积效应
# 不同阶段超时的比例: 早期4个, 后期每批 ~40-50个
# 用 wall-clock 估算:

# Phase 1: 0-200 repos, 10min, 几乎没有超时
# Phase 2: 200-400 repos, 28min, 超时开始出现 (~10次)
# Phase 3: 400-600 repos, 79min, 超时涌现 (~60次)
# Phase 4: 600-800 repos, 84min, 慢速仓 (~100次)
# Phase 5: 800-950 repos, 63min, 超时地狱 (~110次)

print(f"  超时总次数: {timeout_count} 次")
print(f"  单次超时原耗时: 60s")
print(f"  其中有重试的约 50%: 60s+60s=120s")
print(f"  超时线程总耗时: 281*60 + 140*60 = {281*60 + 140*60}s = {(281*60 + 140*60)/60:.0f}m")
print(f"  8线程并行墙钟损失: {(281*60 + 140*60)/8/60:.0f}m")
print()

# 计算"有用的"时间
# 假设 788 个成功仓库平均耗时 15s (含克隆+sparse-checkout)
clone_work = 788 * 15  # 成功仓库的克隆时间
sparse_work = 1015 * 5  # sparse-checkout 平均 5s
check_branch = 1015 * 15  # ls-remote 预检
useful = clone_work + sparse_work
overhead = check_branch + (281 * 60 + 140 * 60)

print("时间分配 (8线程并行视角):")
print(f"  ├─ 有效克隆:    {clone_work}s = {clone_work/60:.0f}m ({clone_work/(clone_work+overhead)*100:.0f}%)")
print(f"  ├─ sparse-checkout: {sparse_work}s = {sparse_work/60:.0f}m")
print(f"  ├─ ls-remote:   {check_branch}s = {check_branch/60:.0f}m ({check_branch/(clone_work+overhead)*100:.0f}%)")
print(f"  └─ 超时等待:    {281*60 + 140*60}s = {(281*60 + 140*60)/60:.0f}m ({(281*60 + 140*60)/(clone_work+overhead)*100:.0f}%)")
print()

# 优化后预期
clone_opt = 788 * 15
sparse_opt = 1015 * 5
ls_opt = 0  # 删除 ls-remote
timeout_opt = 281 * 25 + 140 * 15  # 首试 25s，重试 15s
total_opt = clone_opt + sparse_opt + timeout_opt  # ls-remote 没了
total_opt_parallel = total_opt / 8
overhead_opt = timeout_opt
print(f"优化后预期 (24线程, 25s/15s超时, 无ls-remote):")
print(f"  ├─ 有效克隆:    {clone_opt}s = {clone_opt/60:.0f}m")
print(f"  ├─ sparse-checkout: {sparse_opt}s = {sparse_opt/60:.0f}m")
print(f"  ├─ ls-remote:   0s (已删除)")
print(f"  ├─ 超时等待:    {timeout_opt}s = {timeout_opt/60:.0f}m (含重试)")
print(f"  ├─ 线程总耗时:  {total_opt}s = {total_opt/60:.0f}m")
print(f"  ├─ 24线程墙钟:  {total_opt/24/60:.0f}m (估计)")
print(f"  └─ 相比原版提速: {total_time/60:.0f}m -> {total_opt/24/60:.0f}m")
