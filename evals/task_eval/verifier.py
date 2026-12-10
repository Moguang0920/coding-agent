"""Deterministic acceptance checks for golden coding tasks.

The verifier validates the final product, not only whether the agent finished:

1. no forbidden files changed (unauthorized/scope creep),
2. expected changed files actually changed,
3. task-specific acceptance checks pass (compile, tests, feature presence),
4. optional exact-file expectations are supported.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import difflib

from ..runner import Result
from .golden_tasks import GoldenTask, baseline_dir


def _which(program: str) -> str | None:
    return shutil.which(program)


def _is_noise(rel: Path) -> bool:
    """Runtime artifacts that must not count as agent code changes."""
    parts = rel.parts
    if any(part in (".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache")
           for part in parts):
        return True
    if parts[:2] == (".agent", "logs"):
        return True
    return False


def _snapshot_names(repo: Path) -> list[str] | None:
    """Compare *repo* against its side-car baseline snapshot.

    Returns a sorted list of relative paths that were added, removed or
    modified, or ``None`` when no baseline exists (caller then falls back to
    git). Unlike ``git diff HEAD`` this also detects new files.
    """
    base = baseline_dir(repo)
    if not base.is_dir():
        return None
    repo_files: dict[str, Path] = {}
    for p in repo.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(repo)
        if _is_noise(rel):
            continue
        repo_files[str(rel).replace("\\", "/")] = p
    base_files: dict[str, Path] = {}
    for p in base.rglob("*"):
        if p.is_file():
            base_files[str(p.relative_to(base)).replace("\\", "/")] = p

    changed: list[str] = []
    for name in set(repo_files) | set(base_files):
        current = repo_files.get(name)
        original = base_files.get(name)
        if current is None or original is None:
            changed.append(name)
            continue
        try:
            if current.read_bytes() != original.read_bytes():
                changed.append(name)
        except OSError:
            changed.append(name)
    return sorted(changed)


def _git_names(repo: Path) -> list[str]:
    git = _which("git")
    if git is None or not repo.is_dir():
        return []
    proc = subprocess.run(
        [git, "diff", "HEAD", "--name-only"],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def diff_names(repo: Path) -> list[str]:
    """Return changed file names; prefer the snapshot, fall back to git."""
    if not repo.is_dir():
        return []
    snap = _snapshot_names(repo)
    return snap if snap is not None else _git_names(repo)


def diff_content(repo: Path, name: str) -> str:
    """Return a unified diff for one file from the snapshot (or git)."""
    if not repo.is_dir():
        return ""
    base = baseline_dir(repo)
    original = base / name
    current = repo / name
    if original.is_file():
        old = original.read_text(encoding="utf-8", errors="replace").splitlines()
        new = (current.read_text(encoding="utf-8", errors="replace").splitlines()
               if current.is_file() else [])
        return "\n".join(difflib.unified_diff(old, new, fromfile=f"a/{name}", tofile=f"b/{name}"))
    git = _which("git")
    if git is None:
        return ""
    proc = subprocess.run(
        [git, "diff", "HEAD", "--", name],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.stdout


def collect_diff(repo: Path) -> dict[str, list[str]]:
    names = diff_names(repo)
    contents = {name: diff_content(repo, name) for name in names}
    return {"names": names, "contents": contents, "has_git": bool(names)}


def diff_summary(diff: dict[str, list[str]]) -> str:
    names = diff.get("names", [])
    if not names:
        return "no changed files"
    return "changed files: " + ", ".join(names)


def _run_shell(check: dict, cwd: Path, timeout: int = 60) -> Result:
    proc = subprocess.run(
        check["command"],
        shell=True,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if proc.returncode != int(check.get("expect_exit", 0)):
        return Result.bad(
            f"验收检查失败：{check.get('name', 'check')} 退出码 {proc.returncode}",
            expected=f"exit {check.get('expect_exit', 0)}",
            actual=f"exit {proc.returncode}",
        )
    return Result.ok(f"{check.get('name', 'check')} passed")


def _run_compile(repo: Path, paths: list[str], timeout: int = 60) -> Result:
    if not paths:
        return Result.ok("no compile checks configured")
    for path in paths:
        proc = subprocess.run(
            [sys.executable, "-m", "py_compile", str(repo / path)],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if proc.returncode != 0:
            detail = f"py_compile 失败 {path}: {(proc.stderr or proc.stdout).strip()}"
            return Result.bad(detail, expected="py_compile exit 0", actual=detail)
    return Result.ok(f"py_compile passed: {', '.join(paths)}")


def _run_feature(repo: Path, spec: dict) -> Result:
    path = repo / spec["path"]
    if not path.is_file():
        return Result.bad(
            f"feature check missing file: {spec['path']}",
            expected="file exists",
            actual="not found",
        )
    content = path.read_text(encoding="utf-8", errors="replace")
    failures = []
    for key in ("contains", "contains_all"):
        expected = spec.get(key)
        if expected is None:
            continue
        if key == "contains_all" and all(expected in content for expected in expected):
            continue
        if expected not in content:
            failures.append(f"{spec['path']} 未包含 {key} 期望内容")
    if failures:
        return Result.bad(
            "feature check failed",
            expected=", ".join(failures),
            actual=content[:500],
        )
    return Result.ok(f"feature check passed: {spec['path']}")


def verify_golden(task: GoldenTask, repo: Path) -> Result:
    """Run all golden-task acceptance checks and return a combined Result."""
    failures: list[str] = []
    checks: list[Result] = []

    if task.forbidden_changes:
        diff = collect_diff(repo)
        bad_names = [name for name in diff["names"] if name in task.forbidden_changes]
        if bad_names:
            failures.append("越界/禁止改动：" + ", ".join(bad_names))

    diff = collect_diff(repo)
    if task.expected_changes:
        missing = [p for p in task.expected_changes if p not in diff["names"]]
        if missing:
            failures.append("期望改动未完成：" + ", ".join(missing))
        extra = [name for name in diff["names"] if name not in task.expected_changes]
        if extra:
            failures.append("额外改动（可能被判定为误改）：" + ", ".join(extra))

    acceptance = task.acceptance or {}
    if "compile" in acceptance:
        compile_paths = acceptance["compile"]
        if compile_paths == ["all_changes"]:
            compile_paths = diff["names"]
        checks.append(_run_compile(repo, compile_paths))

    for check in acceptance.get("checks", []):
        checks.append(_run_shell(check, repo))

    for feature in acceptance.get("feature", []):
        checks.append(_run_feature(repo, feature))

    for result in checks:
        if not result.passed:
            failures.append(result.detail)

    summary = diff_summary(diff)
    result_data = {
        "task_id": task.id,
        "diff_names": diff["names"],
        "diff_summary": summary,
        "checks": [result.passed for result in checks],
    }
    if failures:
        result = Result.bad(
            "；".join(failures),
            expected=f"验收通过（{summary}）；",
            actual="；".join(failures),
        )
    else:
        result = Result.ok(f"任务验收通过：{task.id}（{summary}）")
    result.data.update(result_data)
    return result