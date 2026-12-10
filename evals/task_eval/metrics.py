"""Performance and reliability metrics helpers.

These helpers aggregate task runs into the metrics shown on the version-comparison
dashboard: latency percentiles, token consumption, success/recovery rates, and
interruption resilience.
"""

from __future__ import annotations

from typing import Iterable

from .task_runner import TaskRun


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100) * (len(ordered) - 1)
    lower = int(rank)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = rank - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def performance_summary(runs: Iterable[TaskRun]) -> dict:
    runs = list(runs)
    latencies = [r.elapsed for r in runs if isinstance(r.elapsed, (int, float)) and r.elapsed >= 0]
    tokens = []
    for run in runs:
        usage = run.result.data.get("tokens") if run.result.data else None
        if isinstance(usage, dict):
            for key in ("prompt_tokens", "completion_tokens", "input_tokens", "output_tokens"):
                value = usage.get(key)
                if isinstance(value, (int, float)):
                    tokens.append(float(value))
        for key in ("prompt", "completion", "total"):
            value = usage.get(key) if usage else None
            if isinstance(value, (int, float)):
                tokens.append(float(value))

    return {
        "runs": len(runs),
        "elapsed": {
            "avg": (sum(latencies) / len(latencies)) if latencies else None,
            "p50": percentile(latencies, 50),
            "p95": percentile(latencies, 95),
            "p99": percentile(latencies, 99),
            "max": max(latencies) if latencies else None,
        },
        "tokens": {
            "total": sum(tokens),
            "avg_per_run": (sum(tokens) / len(tokens)) if tokens else None,
        },
    }


def reliability_summary(runs: Iterable[TaskRun]) -> dict:
    runs = list(runs)
    succeeded = [r for r in runs if r.result.passed]
    failed = [r for r in runs if not r.result.passed]
    errors = [r for r in failed if r.exit_code != 0]
    error_exit_code = sorted({r.exit_code for r in errors if r.exit_code is not None})
    return {
        "runs": len(runs),
        "succeeded": len(succeeded),
        "failed": len(failed),
        "error_by_exit_code": error_exit_code,
        "success_rate": (len(succeeded) / len(runs)) if runs else None,
    }


def summarize_metrics(runs: Iterable[TaskRun]) -> dict:
    return {
        "performance": performance_summary(runs),
        "reliability": reliability_summary(runs),
    }