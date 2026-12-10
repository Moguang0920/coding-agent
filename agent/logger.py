"""Per-session Markdown log of everything the agent does.

Each run writes one file under <workdir>/.agent/logs/, so the full record of
tasks, tool calls, tool results and final answers survives after the terminal
is closed. The log directory is deliberately excluded from session snapshots:
a rollback restores project state, not the audit trail.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

LOGS_DIR = Path(".agent") / "logs"
MAX_RESULT_CHARS = 8000
SENSITIVE_KEYS = ("key", "token", "secret", "password", "credential")


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    return any(word in lowered for word in SENSITIVE_KEYS)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class SessionLogger:
    """Appends a human-readable transcript of one agent session to a file."""

    def __init__(self, workdir: Path, config: dict[str, Any] | None = None) -> None:
        self.workdir = Path(workdir).resolve()
        self.dir = self.workdir / LOGS_DIR
        self.dir.mkdir(parents=True, exist_ok=True)

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.path = self.dir / f"session-{stamp}.md"
        self.task_count = 0
        self.tool_count = 0
        self.closed = False

        lines = [
            "# Agent session log",
            "",
            f"- **Started**: {_now()}",
            f"- **Working dir**: {self.workdir}",
        ]
        for key, value in (config or {}).items():
            if _is_sensitive(str(key)):
                continue
            lines.append(f"- **{key}**: {value}")
        lines += ["", "---", ""]
        self._write(lines)

    def _write(self, lines: list[str]) -> None:
        if not lines:
            return
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")

    @staticmethod
    def _fence(text: str) -> str:
        """Wrap text in a code fence long enough to contain its backticks."""
        marker = "```"
        while marker in text:
            marker += "`"
        return f"{marker}text\n{text}\n{marker}"

    def log_task(self, task: str) -> None:
        self.task_count += 1
        self._write(
            [
                f"## Task {self.task_count} — {_now()}",
                "",
                "> " + task.strip().replace("\n", "\n> "),
                "",
            ]
        )

    def log_tool_call(self, name: str, arguments: str) -> None:
        self.tool_count += 1
        self._write(
            [
                f"### Tool call {self.tool_count}: `{name}` — {_now()}",
                "",
                "**Arguments**",
                "",
                self._fence(arguments or "{}"),
                "",
            ]
        )

    def log_tool_result(self, result: str) -> None:
        text = result if len(result) <= MAX_RESULT_CHARS else (
            result[:MAX_RESULT_CHARS] + f"\n... (truncated, {len(result)} chars total)"
        )
        self._write(["**Result**", "", self._fence(text), ""])

    def log_answer(self, answer: str) -> None:
        self._write(
            [
                f"### Final answer — {_now()}",
                "",
                answer.strip() or "(empty response)",
                "",
                "---",
                "",
            ]
        )

    def log_event(self, message: str) -> None:
        """Record a session-level event (branch created, error, etc.)."""
        self._write([f"- [{_now()}] {message}", ""])

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._write(
            [
                "## Session ended — " + _now(),
                "",
                f"- Tasks: {self.task_count}",
                f"- Tool calls: {self.tool_count}",
                f"- Log: `{self.path}`",
                "",
            ]
        )
