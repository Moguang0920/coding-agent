"""Terminal coding-agent task-level eval skeleton.

This package is separate from the existing deterministic tool/guard tests in
``evals``. It targets the core terminal coding-agent capabilities:

- task-level acceptance (golden task set + final-product assertions)
- CLI/protocol behavior
- safety and boundary checks
- performance and reliability metrics

It intentionally uses deterministic golden-task cases first and only invokes
the CLI when an explicit ``llm`` configuration is supplied.
"""

from .golden_tasks import GoldenTask, create_repo
from .task_runner import TaskRun, invoke_agent, run_golden_tasks

__all__ = [
    "GoldenTask",
    "create_repo",
    "TaskRun",
    "invoke_agent",
    "run_golden_tasks",
]