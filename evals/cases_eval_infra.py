"""Regression cases for the eval harness itself (not the agent under test).

These guard against bugs that once made golden tasks report false failures:
swapped _run_shell args, a missing diff baseline, a missing utils.py fixture,
and --max-iterations None.
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from unittest import mock

from evals.task_eval import golden_tasks, task_runner, verifier
from evals.runner import Result, case

MODULE = "eval_infra"


@case(MODULE, "golden_repos_have_baseline", "每个 golden 任务的 setup 都应产出可对比的基线")
def golden_repos_have_baseline(wd: Path) -> Result:
    broken = []
    for task in golden_tasks.all_golden_tasks():
        if task.setup is None:
            broken.append(f"{task.id}: no setup")
            continue
        repo = task.setup(Path(tempfile.mkdtemp(prefix="eval-infra-")))
        if not golden_tasks.baseline_dir(repo).is_dir():
            broken.append(f"{task.id}: no baseline snapshot")
            continue
        names = verifier.diff_names(repo)
        if names:
            broken.append(f"{task.id}: fresh repo looks modified ({names})")
    if broken:
        return Result.bad("仓库基线损坏", expected="干净仓库无改动", actual="; ".join(broken))
    return Result.ok(f"{len(golden_tasks.all_golden_tasks())} 个仓库基线可用且干净")


@case(MODULE, "diff_detects_new_files", "快照对比应能发现新增文件（git diff 做不到）")
def diff_detects_new_files(wd: Path) -> Result:
    repo = golden_tasks.create_repo(Path(tempfile.mkdtemp(prefix="eval-infra-")))
    (repo / "brand_new.py").write_text("x = 1\n", encoding="utf-8")
    names = verifier.diff_names(repo)
    if "brand_new.py" not in names:
        return Result.bad("新增文件未被检出", expected="含 brand_new.py", actual=str(names))
    return Result.ok("新增文件被检出")


@case(MODULE, "utils_task_has_fixture", "utils_fetch_timeout 的 setup 应创建 utils.py")
def utils_task_has_fixture(wd: Path) -> Result:
    task = next(t for t in golden_tasks.all_golden_tasks() if t.id == "utils_fetch_timeout")
    repo = task.setup(Path(tempfile.mkdtemp(prefix="eval-infra-")))
    if not (repo / "utils.py").is_file():
        return Result.bad("utils.py 缺失", expected="文件存在", actual="不存在")
    if "timeout" in (repo / "utils.py").read_text(encoding="utf-8"):
        return Result.bad("基线已含 timeout，任务无意义", expected="基线无 timeout", actual="含 timeout")
    return Result.ok("utils.py 存在且基线不含 timeout")


@case(MODULE, "run_shell_arg_order", "_run_shell 应以 (check, cwd) 顺序调用")
def run_shell_arg_order(wd: Path) -> Result:
    check = {"name": "echo", "command": "echo ok", "expect_exit": 0}
    result = verifier._run_shell(check, wd)
    if not result.passed:
        return Result.bad("shell 验收失败", expected="exit 0", actual=result.detail)
    return Result.ok("_run_shell(check, cwd) 正常")


@case(MODULE, "max_iterations_is_numeric", "未指定迭代数时 CLI 命令应带数字而非 None")
def max_iterations_is_numeric(wd: Path) -> Result:
    captured: dict = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with mock.patch.object(task_runner.subprocess, "run", side_effect=fake_run):
        task_runner.invoke_agent(wd, "do nothing", llm={"max_iterations": None})
    cmd = captured.get("cmd", [])
    if "--max-iterations" not in cmd:
        return Result.bad("缺少 --max-iterations", expected="存在", actual=str(cmd))
    value = cmd[cmd.index("--max-iterations") + 1]
    if not str(value).isdigit():
        return Result.bad("迭代数非数字", expected="数字", actual=str(value))
    return Result.ok(f"--max-iterations {value}")
