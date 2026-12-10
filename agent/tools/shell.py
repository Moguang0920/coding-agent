"""Shell command execution, gated by user approval."""

from __future__ import annotations

import subprocess

from ..guard import check_command


def run_command(ctx, command: str, timeout: int = 120) -> str:
    # Block before approval so auto-approve (-y) cannot bypass the guard.
    refusal = check_command(command)
    if refusal:
        return refusal
    if not ctx.approve(command):
        return "Command was NOT approved by the user and was not executed."
    sandbox = getattr(ctx, "sandbox", None)
    if sandbox is not None:
        return sandbox.run(command, timeout)
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=str(ctx.workdir),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"Error: command timed out after {timeout}s."

    out = proc.stdout
    if proc.stderr:
        out += "\n[stderr]\n" + proc.stderr
    out = out.strip() or "(no output)"
    if len(out) > 20000:
        out = out[:20000] + "\n...(truncated)"
    return f"exit code: {proc.returncode}\n{out}"
