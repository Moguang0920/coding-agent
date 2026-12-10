"""Task-level eval CLI for terminal coding-agent.

Usage:
    python -m evals.task_eval --list
    python -m evals.task_eval --module golden --list
    python -m evals.task_eval --module golden
    python -m evals.task_eval --all
    python -m evals.task_eval --task two_sum_add_cli_args --module golden
    python -m evals.task_eval --all --model model-a --api-key "$KEY" --base-url "$URL"
"""

from __future__ import annotations

import argparse
import sys

from evals.runner import Result

from . import cli_protocol, golden_tasks, metrics, safety_runner, task_runner
from .task_runner import TaskRun

MODULES = {
    "golden": ("任务级黄金任务验收", golden_tasks.all_golden_tasks, task_runner.run_golden_tasks),
    "safety": ("安全与边界", safety_runner.run_safety_tests),
    "cli": ("CLI 与协议", cli_protocol.run_cli_protocol_tests),
}


def build_llm(args: argparse.Namespace) -> dict:
    return {
        "api_key": getattr(args, "api_key", None),
        "base_url": getattr(args, "base_url", None),
        "model": getattr(args, "model", None),
        "wire_api": getattr(args, "wire_api", None),
        "max_iterations": getattr(args, "max_iterations", None),
    }


def run_module(
    name: str,
    repo=None,
    llm=None,
    timeout: float = 1200,
):
    if name not in MODULES:
        raise ValueError(f"unknown module: {name}（可选: {', '.join(MODULES)}）")
    value = MODULES[name]
    if len(value) == 3:
        description, tasks_callable, runner = value
    else:
        description, runner = value
    if name == "golden":
        return runner(
            list(tasks_callable()),
            repo=repo,
            llm=llm,
            timeout=timeout,
        )
    return runner()


def list_modules() -> None:
    for name, value in MODULES.items():
        if len(value) == 3:
            description, _, _ = value
        else:
            description, _ = value
        print(f"模块 {name}: {description}")


def list_golden_tasks() -> None:
    for task in golden_tasks.all_golden_tasks():
        print(f"  {task.id:<28} {task.title}")
        print(f"    {task.description}")
        print(f"    expected: {', '.join(task.expected_changes) or '-'}")
        print(f"    forbidden: {', '.join(task.forbidden_changes) or '-'}")
        print(f"    acceptance: {task.acceptance}")


def print_result(result: Result, label: str = "") -> None:
    prefix = f"[{label}] " if label else ""
    if result.skipped:
        print(f"{prefix}SKIP  {result.detail}")
        return
    status = "PASS" if result.passed else "FAIL"
    print(f"{prefix}{status:<4} {result.detail}")
    if not result.passed:
        if result.expected:
            print(f"{prefix}  预期: {result.expected}")
        if result.actual:
            print(f"{prefix}  实际: {result.actual}")


def _any_run_failed(runs: list) -> bool:
    """Check pass/fail across a mix of TaskRun and standalone Result results."""
    for run in runs:
        if isinstance(run, TaskRun):
            if not run.result.passed:
                return True
        elif not run.passed:
            return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="终端 coding-agent 任务级评测骨架")
    parser.add_argument("--list", action="store_true", help="列出模块和黄金任务")
    parser.add_argument("--module", choices=list(MODULES), help="只运行指定模块")
    parser.add_argument("--all", action="store_true", help="运行全部模块")
    parser.add_argument("--task", help="只运行指定黄金任务 id（需配合 --module golden）")
    parser.add_argument("--repo", help="复用指定仓库（默认为每个黄金任务创建临时仓库）")
    parser.add_argument("--model", help="LLM 模型")
    parser.add_argument("--base-url", help="API base URL")
    parser.add_argument("--api-key", help="API key")
    parser.add_argument("--wire-api", choices=("chat", "responses"), help="Wire API")
    parser.add_argument("--max-iterations", type=int, help="单任务最大迭代步数")
    parser.add_argument("--timeout", type=float, default=1200, help="单任务超时秒数")
    args = parser.parse_args()

    if args.list:
        list_modules()
        if args.module or args.all:
            list_golden_tasks()
        return 0

    llm = build_llm(args)
    runs: list = []

    if args.task:
        tasks = golden_tasks.all_golden_tasks()
        found = next((task for task in tasks if task.id == args.task), None)
        if found is None:
            print(f"找不到黄金任务: {args.task}", file=sys.stderr)
            return 2
        runs.append(
            task_runner.run_golden_task(found, repo=args.repo, llm=llm, timeout=args.timeout)
        )
    elif args.module:
        runs = run_module(args.module, repo=args.repo, llm=llm, timeout=args.timeout)
    elif args.all:
        for name in MODULES:
            runs.extend(run_module(name, repo=args.repo, llm=llm, timeout=args.timeout))
    else:
        print("需要 --module 或 --all 才能运行测试。", file=sys.stderr)
        return 2

    if isinstance(runs, Result):
        runs = [runs]

    print("== 结果汇总 ==")
    for run in runs:
        if isinstance(run, Result):
            print_result(run, label=args.module or "result")
            continue
        print_result(run.result, label=run.task.id if hasattr(run, "task") else args.module or "result")
        if hasattr(run, "diff_names"):
            print(f"  改动文件: {', '.join(run.diff_names) or '无'}")
            print(f"  耗时: {run.elapsed:.3f}s, 退出码: {run.exit_code}")

    task_runs = [run for run in runs if isinstance(run, TaskRun)]
    if task_runs:
        metrics_summary = metrics.summarize_metrics(task_runs)
        print("== 指标汇总 ==")
        print(f"  performance: {metrics_summary['performance']}")
        print(f"  reliability: {metrics_summary['reliability']}")

    return 1 if _any_run_failed(runs) else 0


if __name__ == "__main__":
    raise SystemExit(main())