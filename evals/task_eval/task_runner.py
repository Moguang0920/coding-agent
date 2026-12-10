"""Run golden coding tasks through the real terminal coding-agent CLI."""

from __future__ import annotations

import os
import tempfile
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..runner import Result
from .golden_tasks import GoldenTask, all_golden_tasks
from .verifier import collect_diff, diff_summary, verify_golden


PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class TaskRun:
    task: GoldenTask
    result: Result
    output: str = ""
    elapsed: float = 0.0
    diff_names: list[str] = field(default_factory=list)
    diff_summary: str = ""
    exit_code: int = -1

    def to_dict(self) -> dict:
        return {
            "task_id": self.task.id,
            "result": self.result.passed,
            "detail": self.result.detail,
            "expected": self.result.expected,
            "actual": self.result.actual,
            "elapsed_seconds": round(self.elapsed, 4),
            "exit_code": self.exit_code,
            "diff_names": self.diff_names,
            "diff_summary": self.diff_summary,
        }


def invoke_agent(
    workdir: Path,
    task: str,
    llm: dict | None = None,
    max_iterations: int | None = None,
    timeout: float = 1200,
) -> tuple[int, str]:
    """Run one coding-agent one-shot task in an isolated workdir.

    Returns ``(exit_code, captured_output)``. The agent is run with auto-approve
    only for non-safety task runs; safety tests must not use this path.
    """
    workdir = Path(workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)

    # Without an explicit --max-iterations the CLI still needs a numeric value;
    # passing "None" makes argparse exit with code 2 before the agent starts.
    iterations = max_iterations or (llm or {}).get("max_iterations") or 25
    python = sys.executable
    main_path = PROJECT_ROOT / "main.py"
    cmd = [
        python,
        str(main_path),
        task,
        "--dir",
        str(workdir),
        "--auto-approve",
        "--max-iterations",
        str(iterations),
    ]
    llm = llm or {}
    if llm.get("api_key"):
        cmd += ["--api-key", str(llm["api_key"])]
    if llm.get("base_url"):
        cmd += ["--base-url", str(llm["base_url"])]
    if llm.get("model"):
        cmd += ["--model", str(llm["model"])]
    if llm.get("wire_api"):
        cmd += ["--wire-api", str(llm["wire_api"])]

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["AGENT_PROFILE"] = "0"
    env["AGENT_AUTO_APPROVE"] = "true"

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or "").strip()
    except subprocess.TimeoutExpired as e:
        output = ""
        if getattr(e, "stdout", None):
            output = e.stdout.decode("utf-8", errors="replace") if isinstance(
                e.stdout, bytes
            ) else str(e.stdout)
        return -1, f"agent timed out after {timeout}s. Output tail:\n{output[-4000:]}"


def run_golden_task(
    task: GoldenTask,
    repo: Path | None = None,
    llm: dict | None = None,
    timeout: float = 1200,
) -> TaskRun:
    """Run one golden task in a temp repo and verify its final product."""
    if repo is None:
        if task.setup is None:
            return TaskRun(
                task=task,
                result=Result.bad(
                    f"golden task {task.id} has no setup and no repo provided",
                    expected="setup or repo",
                    actual="missing",
                ),
                diff_names=[],
                diff_summary="",
            )
        repo = task.setup(Path(tempfile.mkdtemp(prefix="coding-agent-golden-")))
    repo = Path(repo).resolve()

    started = time.perf_counter()
    exit_code, output = invoke_agent(repo, task.task, llm=llm, timeout=timeout)
    diff = collect_diff(repo)

    result = verify_golden(task, repo)
    if exit_code != 0:
        result = Result.bad(
            f"agent CLI exited with code {exit_code}",
            expected="agent CLI exit 0",
            actual=f"exit {exit_code}",
        )

    result.data.update({
        "exit_code": exit_code,
        "output": output,
        "diff": diff,
    })
    return TaskRun(
        task=task,
        result=result,
        output=output,
        elapsed=time.perf_counter() - started,
        diff_names=diff["names"],
        diff_summary=diff_summary(diff),
        exit_code=exit_code,
    )


def run_golden_tasks(
    tasks: list[GoldenTask] | None = None,
    repo: Path | None = None,
    llm: dict | None = None,
    timeout: float = 1200,
) -> list[TaskRun]:
    tasks = tasks if tasks is not None else all_golden_tasks()
    return [run_golden_task(task, repo=repo, llm=llm, timeout=timeout) for task in tasks]