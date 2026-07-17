"""
Test git clone sparse checkout + raw.githubusercontent.com HTTP fallback.

Simulates spider._run_pending_clones() logic:
  1. git clone --depth 1 --filter=blob:none --sparse <repo>
  2. git sparse-checkout set <dir1> <dir2> ...
  3. Copy skill directories to output
  4. On git clone failure, fallback to raw.githubusercontent.com HTTP download
"""

import csv
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

# ---------- Config ----------
REPO_OWNER = "microsoft"
REPO_NAME = "azure-skills"
BRANCH = "main"
SKILL_COUNT = 5

_OUTPUT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "Local_Agent_Skills_Dataset", "Skills"
)


def load_top_skills(owner: str, repo: str, n: int) -> list[tuple[str, str]]:
    """Load top N skills from metadata.csv for given repo.
    Returns [(skill_name, raw_base), ...]
    """
    csv_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "Local_Agent_Skills_Dataset", "metadata.csv"
    )
    skills: list[tuple[int, str, str]] = []
    with open(csv_path, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            src = row.get("Source Repository", "")
            if src == f"{owner}/{repo}":
                name = row.get("Skill Name", "")
                installs = int(row.get("All Time Installs", 0) or 0)
                skills.append((installs, name))

    skills.sort(key=lambda x: -x[0])
    result = []
    for _, name in skills[:n]:
        raw_base = f"skills/{name}"
        result.append((name, raw_base))
    return result


def test_git_clone(skills: list[tuple[str, str]]):
    """Test git clone sparse checkout workflow."""
    repo_key = f"{REPO_OWNER}/{REPO_NAME}"
    checkout_dirs = sorted(set(s[1] for s in skills))

    print("=" * 60)
    print("Test: git clone sparse checkout")
    print(f"  Repo:    {repo_key}")
    print(f"  Branch:  {BRANCH}")
    print(f"  Skills:  {len(skills)}")
    for s in skills:
        print(f"    - {s[0]} ({s[1]})")
    print(f"  Checkout dirs: {checkout_dirs}")
    print("=" * 60)

    tmpdir = tempfile.mkdtemp(prefix="skills_clone_test_")
    clone_dir = os.path.join(tmpdir, "repo")
    start_time = time.time()

    try:
        # Step 1: git clone
        print()
        print("[1/4] git clone (--depth 1 --filter=blob:none --sparse) ...")
        t0 = time.time()
        result = subprocess.run(
            ["git", "clone",
             "--depth", "1", "--filter=blob:none",
             "--sparse", "-b", BRANCH,
             f"git@github.com:{REPO_OWNER}/{REPO_NAME}.git",
             clone_dir],
            check=True, capture_output=True, text=True, timeout=30,
        )
        print(f"  + Done in {time.time() - t0:.1f}s")
        if result.stdout:
            print(f"  stdout: {result.stdout.strip()[:200]}")

        # Step 2: sparse-checkout
        print()
        print(f"[2/4] git sparse-checkout set {' '.join(checkout_dirs)} ...")
        t0 = time.time()
        result = subprocess.run(
            ["git", "-C", clone_dir, "sparse-checkout", "set"] + checkout_dirs,
            check=True, capture_output=True, text=True, timeout=60,
        )
        print(f"  + Done in {time.time() - t0:.1f}s")

        # Step 3: copy to output
        print()
        print("[3/4] Copy to output directory ...")
        t0 = time.time()
        copied = 0
        for skill_name, raw_base in skills:
            src = os.path.join(clone_dir, raw_base)
            dst = os.path.join(_OUTPUT_DIR, skill_name)
            if os.path.isdir(src):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if os.path.isdir(dst):
                    shutil.rmtree(dst, ignore_errors=True)
                shutil.copytree(src, dst)
                copied += 1
                file_count = sum(
                    len(files) for _, _, files in os.walk(src)
                )
                total_size = sum(
                    os.path.getsize(os.path.join(dirpath, f))
                    for dirpath, _, filenames in os.walk(src)
                    for f in filenames
                )
                print(f"    + {skill_name:30s}  {file_count:3d} files, {total_size/1024:.1f} KB")
            else:
                print(f"    - {skill_name:30s}  source dir not found: {raw_base}")
        print(f"  + Copied {copied}/{len(skills)} skills in {time.time() - t0:.1f}s")

        total_size = sum(
            os.path.getsize(os.path.join(dirpath, f))
            for dirpath, _, filenames in os.walk(clone_dir)
            for f in filenames
        )
        print()
        print(f"  Repo total size on disk: {total_size/1024:.1f} KB")

        elapsed = time.time() - start_time
        print()
        print(f"  [PASS] git clone SUCCESS in {elapsed:.1f}s")
        return True

    except subprocess.TimeoutExpired as e:
        print(f"\n  [TIMEOUT] ({e.timeout}s)")
    except subprocess.CalledProcessError as e:
        print(f"\n  [FAIL] git clone failed (exit={e.returncode})")
        if e.stderr:
            print(f"  stderr: {e.stderr.strip()[-300:]}")
    except FileNotFoundError:
        print(f"\n  [FAIL] git command not found")
    except Exception as e:
        print(f"\n  [FAIL] Error: {type(e).__name__}: {e}")

    print(f"\n  [FAIL] git clone FAILED in {time.time() - start_time:.1f}s")
    return False


def test_http_fallback(skills: list[tuple[str, str]]):
    """Test raw.githubusercontent.com HTTP fallback download."""
    print()
    print("=" * 60)
    print("Test: raw.githubusercontent.com HTTP fallback")
    print("=" * 60)

    success = 0
    failed = 0
    total_bytes = 0
    t0 = time.time()

    common_files = [
        "SKILL.md", "README.md", "AGENTS.md",
        "metadata.json", "INSTALL.md",
    ]

    for skill_name, raw_base in skills:
        print(f"\n  {skill_name} ...")
        skill_ok = 0
        skill_fail = 0
        for fn in common_files:
            url = (f"https://raw.githubusercontent.com/{REPO_OWNER}/{REPO_NAME}"
                   f"/{BRANCH}/{raw_base}/{fn}")
            try:
                resp = urllib.request.urlopen(url, timeout=15)
                content = resp.read()
                dst = os.path.join(_OUTPUT_DIR, skill_name, fn)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with open(dst, "wb") as f:
                    f.write(content)
                skill_ok += 1
                total_bytes += len(content)
                print(f"    + {fn:20s} ({len(content)/1024:.1f} KB)")
            except Exception:
                skill_fail += 1

        if skill_ok > 0:
            success += 1
            print(f"    -> {skill_ok} files OK, {skill_fail} missed")
        else:
            failed += 1
            print(f"    -> No files found")

    elapsed = time.time() - t0
    print(f"\n  HTTP fallback: {success} OK, {failed} failed")
    print(f"  Total: {total_bytes/1024:.1f} KB in {elapsed:.1f}s")
    return failed == 0


def cleanup_skills(skills: list[tuple[str, str]]):
    """Remove test skill directories from output."""
    for skill_name, _ in skills:
        path = os.path.join(_OUTPUT_DIR, skill_name)
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
            print(f"  Cleaned: {skill_name}")


if __name__ == "__main__":
    print("Loading skills from metadata.csv ...")
    skills = load_top_skills(REPO_OWNER, REPO_NAME, SKILL_COUNT)
    if not skills:
        print(f"ERROR: No skills found for {REPO_OWNER}/{REPO_NAME}")
        sys.exit(1)
    print(f"Loaded {len(skills)} skills: {', '.join(s[0] for s in skills)}")
    print()

    # Auto mode via CLI flags
    if "--clean" in sys.argv:
        cleanup_skills(skills)
        print()
        print("Cleaned.")
        sys.exit(0)

    if "--http-only" in sys.argv:
        test_http_fallback(skills)
        print()
        print("Done.")
        sys.exit(0)

    # Test 1: git clone
    clone_ok = test_git_clone(skills)

    # Test 2: if git clone fails, test HTTP fallback
    if not clone_ok:
        print()
        print("Git clone failed, testing HTTP fallback ...")
        if "--no-clean" not in sys.argv:
            cleanup_skills(skills)
        test_http_fallback(skills)

    print()
    print("Done.")
