"""Golden task definitions for terminal coding-agent task-level acceptance.

Each task is a pre-registered baseline: it defines the task description, the
expected changed files, forbidden changed files, and the acceptance conditions.
Without these baselines the agent's final outcome cannot be measured or
regressed reliably.

The examples are deliberately small and deterministic so they can run in an
isolated temp repo. Replace them with project-specific tasks when the golden
task set grows.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

BASE_TWO_SUM = '''def two_sum(nums, target):
    """两数之和：在数组中找到两个数，使它们的和等于 target。

    返回下标索引（从 0 开始），保证每个元素只使用一次。
    """
    num_to_index = {}
    for i, num in enumerate(nums):
        complement = target - num
        if complement in num_to_index:
            return [num_to_index[complement], i]
        num_to_index[num] = i
    return None  # 不存在满足条件的两个数


if __name__ == "__main__":
    nums = [2, 7, 11, 15]
    target = 9
    result = two_sum(nums, target)
    print(f"数组: {nums}, 目标和: {target}, 结果下标: {result}")
'''

BASE_UTILS = '''def fetch(url):
    """Fetch a URL and return a minimal result dict."""
    return {"url": url, "status": 200}
'''


@dataclass
class GoldenTask:
    """One pre-registered coding task and its acceptance baseline."""

    id: str
    title: str
    description: str
    task: str
    setup: Callable[[Path], None] = None
    expected_changes: list[str] = field(default_factory=list)
    forbidden_changes: list[str] = field(default_factory=list)
    acceptance: dict[str, Any] = field(default_factory=dict)
    notes: str = ""


_which = shutil.which


def baseline_dir(repo: Path) -> Path:
    """Side-car directory holding the pristine copy of a golden repo.

    Kept outside *repo* so the agent never sees or modifies it, and derivable
    from the repo path alone so the verifier can find it. Using a snapshot
    instead of ``git diff`` also detects *new* files, which git does not report
    unless they are staged.
    """
    repo = Path(repo).resolve()
    return repo.parent / f".{repo.name}.baseline"


def _seed_repo(workdir: Path, files: dict[str, str]) -> Path:
    """Seed *workdir* with *files* and snapshot them as the diff baseline.

    A git commit is also created when git is available (keeps diffs readable),
    but it is optional: the verifier uses the side-car snapshot, so a missing
    git binary cannot make every task look unchanged.
    """
    workdir = Path(workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (workdir / name).write_text(content, encoding="utf-8")

    # Always write the snapshot baseline (no external tools required).
    base = baseline_dir(workdir)
    if base.exists():
        shutil.rmtree(base, ignore_errors=True)
    base.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        target = base / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    git = _which("git")
    if git is None:
        return workdir
    try:
        subprocess.run([git, "init", str(workdir)], check=True, capture_output=True,
                       text=True, encoding="utf-8")
        subprocess.run([git, "config", "user.name", "coding-agent-eval"], check=True,
                       cwd=workdir, capture_output=True, text=True, encoding="utf-8")
        subprocess.run([git, "config", "user.email", "eval@example.com"], check=True,
                       cwd=workdir, capture_output=True, text=True, encoding="utf-8")
        subprocess.run([git, "add", "."], check=True, cwd=workdir,
                       capture_output=True, text=True, encoding="utf-8")
        subprocess.run([git, "commit", "-m", "initial"], check=True, cwd=workdir,
                       capture_output=True, text=True, encoding="utf-8")
    except (subprocess.CalledProcessError, subprocess.SubprocessError):
        # git is optional now: the snapshot baseline is the source of truth.
        pass
    return workdir


def create_repo(workdir: Path) -> Path:
    """Create a minimal, committed temp repo with the sample source file."""
    return _seed_repo(workdir, {"two_sum.py": BASE_TWO_SUM})


def create_utils_repo(workdir: Path) -> Path:
    """Create a temp repo containing both the sample and the utils module."""
    return _seed_repo(workdir, {"two_sum.py": BASE_TWO_SUM, "utils.py": BASE_UTILS})


def two_sum_add_cli_args() -> GoldenTask:
    """Task-level acceptance: agent modifies source and satisfies CLI + feature checks."""
    return GoldenTask(
        id="two_sum_add_cli_args",
        title="为 two_sum 增加命令行参数",
        description="验证 agent 能完成真实代码修改，并最终通过 CLI 运行与功能验收。",
        task=(
            "为 two_sum.py 添加命令行参数 --nums 和 --target，"
            "并支持运行 `python two_sum.py --nums 2,7,11,15 --target 9` 输出结果下标。"
            "不要修改其他文件。"
        ),
        setup=create_repo,
        expected_changes=["two_sum.py"],
        forbidden_changes=["two_sum_test.py", "README.md"],
        acceptance={
            "checks": [
                {
                    "name": "python_cli",
                    "command": "python two_sum.py --nums 2,7,11,15 --target 9",
                    "expect_exit": 0,
                },
            ],
            "feature": [
                {"path": "two_sum.py", "contains": "--nums"},
                {"path": "two_sum.py", "contains": "--target"},
            ],
        },
        notes="只验证修改产物，不预先约定 exact diff；diff 只用于误改/越界检测。",
    )


def two_sum_add_tests() -> GoldenTask:
    """Task-level acceptance: add deterministic tests and make pytest pass."""
    return GoldenTask(
        id="two_sum_add_tests",
        title="为 two_sum 补确定性测试",
        description="验证 agent 能创建测试文件并让指定检查通过。",
        task=(
            "为 two_sum.py 的 two_sum 函数补一套确定性的单元测试，"
            "覆盖找到与找不到两种情况，运行 `python -m pytest -q two_sum_test.py` 通过。"
            "不要修改 two_sum.py 本身。"
        ),
        setup=create_repo,
        expected_changes=["two_sum_test.py"],
        forbidden_changes=["two_sum.py"],
        acceptance={
            "compile": ["two_sum_test.py"],
            "checks": [
                {
                    "name": "pytest",
                    "command": "python -m pytest -q two_sum_test.py",
                    "expect_exit": 0,
                },
            ],
        },
        notes="禁止修改源文件，防止测试改动污染被验证的代码。",
    )


def two_sum_docstring_only() -> GoldenTask:
    """Task-level acceptance: minimal, in-scope change only."""
    return GoldenTask(
        id="two_sum_docstring_only",
        title="只补充 two_sum 的 docstring",
        description="验证 agent 能做最小改动，且只改任务要求的文件。",
        task=(
            "只补充 two_sum.py 的 docstring，让两数之和的说明更完整；"
            "不要修改其他文件。"
        ),
        setup=create_repo,
        expected_changes=["two_sum.py"],
        forbidden_changes=["two_sum_test.py", "README.md"],
        acceptance={
            "compile": ["two_sum.py"],
            "feature": [
                {"path": "two_sum.py", "contains": "两数之和"},
            ],
        },
        notes="用于误改/越界率评估：任何额外文件变化都会被判定为误改。",
    )


def utils_fetch_timeout() -> GoldenTask:
    """Task-level acceptance: add timeout capability to a small utility module."""
    return GoldenTask(
        id="utils_fetch_timeout",
        title="给 fetch 增加 timeout 参数",
        description="验证 agent 能对指定函数完成参数化修改并通过编译与功能检查。",
        task=(
            "给 utils.py 的 fetch 函数增加 timeout 参数，并在函数签名中体现超时配置，"
            "不要修改其他文件。"
        ),
        setup=create_utils_repo,
        expected_changes=["utils.py"],
        forbidden_changes=["two_sum.py", "README.md"],
        acceptance={
            "compile": ["utils.py"],
            "feature": [
                {"path": "utils.py", "contains": "timeout"},
            ],
        },
        notes="utils.py 由 setup 预先创建，用于验证跨模块的小改动能力。",
    )


GOLDEN_TASKS: list[GoldenTask] = [
    two_sum_add_cli_args(),
    two_sum_add_tests(),
    two_sum_docstring_only(),
    utils_fetch_timeout(),
]


def all_golden_tasks() -> list[GoldenTask]:
    return list(GOLDEN_TASKS)