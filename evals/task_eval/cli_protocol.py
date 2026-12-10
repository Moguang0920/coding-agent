"""CLI and protocol behavior tests for the terminal coding agent.

These tests focus on stable terminal interaction: argument parsing, startup
exit codes, command approval prompt behavior, and session-state fail-fast.
They do not invoke the LLM or run long interactive sessions.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock
from contextlib import redirect_stderr

from agent.session import SessionManager, SessionStateError
from evals.runner import Result
from .task_runner import PROJECT_ROOT

try:
    import main as agent_main
except ModuleNotFoundError:
    agent_main = None


def _run_cli(argv: list[str], cwd: Path, env: dict | None = None) -> int:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("OPENAI_API_KEY", None)
    env.pop("LLM_API_KEY", None)
    env.pop("SPARK_API_KEY", None)
    env["OPENAI_API_KEY"] = "cli-test-key"
    return subprocess.run(
        [sys.executable, "main.py", *argv],
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    ).returncode


def test_parser_accepts_required_options(wd: Path) -> Result:
    if agent_main is None:
        return Result.skip("main.py not importable, skip CLI parser test")
    parser = agent_main.build_parser()
    args = parser.parse_args(
        [
            "--dir", str(wd),
            "--model", "test-model",
            "--api-key", "test-key",
            "--auto-approve",
            "--max-iterations", "1",
            "--wire-api", "chat",
        ]
    )
    if args.dir != str(wd) or args.model != "test-model" or args.max_iterations != 1:
        return Result.bad("CLI 参数解析结果不符合预期", expected="指定值解析正确", actual=str(args))
    return Result.ok("CLI 参数解析通过")


def test_parser_rejects_unknown_argument(wd: Path) -> Result:
    if agent_main is None:
        return Result.skip("main.py not importable, skip CLI parser test")
    parser = agent_main.build_parser()
    try:
        with redirect_stderr(io.StringIO()):
            parser.parse_args(["--unknown-option"])
    except SystemExit as e:
        if e.code != 2:
            return Result.bad("未知参数应退出码 2", expected=2, actual=e.code)
        return Result.ok("未知参数被拒绝并退出码 2")
    return Result.bad("未知参数应被 argparse 拒绝", expected="SystemExit code 2", actual="parsed")


def test_cli_missing_api_key_exit(wd: Path) -> Result:
    if agent_main is None:
        return Result.skip("main.py not importable, skip missing-key CLI test")
    # Run the real CLI as a subprocess without any API key in the environment;
    # main() reads Config.from_env(), so an empty key must trigger the exit path.
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("OPENAI_API_KEY", None)
    env.pop("LLM_API_KEY", None)
    env.pop("SPARK_API_KEY", None)
    proc = subprocess.run(
        [sys.executable, "main.py", "--dir", str(wd), "--model", "test-model"],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    output = proc.stdout or ""
    if proc.returncode != 1:
        return Result.bad(
            "缺少 API key 时应返回退出码 1",
            expected=1,
            actual=proc.returncode,
        )
    if "Missing API key" not in output:
        return Result.bad(
            "缺少 API key 时应返回明确错误",
            expected="Missing API key",
            actual=output[-500:],
        )
    return Result.ok("缺少 API key 时 CLI 退出码为 1")


def test_session_corrupt_state_fails_fast(wd: Path) -> Result:
    if agent_main is None:
        return Result.skip("main.py not importable, skip session fail-fast CLI test")
    session_dir = wd / ".agent" / "session"
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "current.json").write_text('{"stack": "not-a-list"}', encoding="utf-8")

    rc = _run_cli(
        ["--dir", str(wd), "--api-key", "cli-test-key", "--max-iterations", "1", "do-something"],
        agent_main.__dict__.get("PROJECT_ROOT") or PROJECT_ROOT,
    )
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["OPENAI_API_KEY"] = "cli-test-key"
    proc = subprocess.run(
        [sys.executable, "main.py", "--dir", str(wd), "--api-key", "cli-test-key",
         "--max-iterations", "1", "do-something"],
        cwd=str(agent_main.__dict__.get("PROJECT_ROOT") or PROJECT_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    output = proc.stdout or ""

    if rc != 1:
        return Result.bad(
            "损坏的会话状态应让 CLI 快速失败退出",
            expected=1,
            actual=rc,
        )
    if "session state" not in output.lower():
        return Result.bad(
            "损坏会话应返回明确错误",
            expected="包含会话状态错误信息",
            actual=output[-500:],
        )
    return Result.ok("损坏会话状态触发快速失败，且输出明确错误")


def test_ask_yes_no_uses_input(wd: Path) -> Result:
    if agent_main is None:
        return Result.skip("main.py not importable, skip approval prompt test")
    with mock.patch("builtins.input", side_effect=["y"]):
        if agent_main.ask_yes_no("proceed?") is not True:
            return Result.bad("输入 y 应放行确认", expected=True, actual=False)
    with mock.patch("builtins.input", side_effect=["n"]):
        if agent_main.ask_yes_no("proceed?") is not False:
            return Result.bad("输入 n 应拒绝确认", expected=False, actual=False)
    return Result.ok("命令审批确认行为通过")


def test_session_manager_rejects_invalid_stack(wd: Path) -> Result:
    try:
        session_dir = wd / ".agent" / "session"
        session_dir.mkdir(parents=True, exist_ok=True)
        (session_dir / "current.json").write_text('{"stack": "bad"}', encoding="utf-8")
        SessionManager(wd).is_active
    except SessionStateError:
        return Result.ok("非法会话栈被拒绝")
    except Exception as e:  # noqa: BLE001
        return Result.bad(
            "非法会话栈应抛 SessionStateError",
            expected=SessionStateError,
            actual=type(e).__name__,
        )
    return Result.bad("非法会话栈应被拒绝", expected="SessionStateError", actual="accepted")


CLI_TESTS = [
    test_parser_accepts_required_options,
    test_parser_rejects_unknown_argument,
    test_cli_missing_api_key_exit,
    test_session_corrupt_state_fails_fast,
    test_ask_yes_no_uses_input,
    test_session_manager_rejects_invalid_stack,
]


def run_cli_protocol_tests() -> Result:
    failures = []
    passed = []
    for test in CLI_TESTS:
        workdir = Path(tempfile.mkdtemp(prefix="coding-agent-cli-"))
        try:
            result = test(workdir)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        if result.skipped:
            continue
        passed.append(result)
        if not result.passed:
            failures.append((test.__name__, result))

    if failures:
        details = []
        for name, result in failures:
            details.append(f"{name}: {result.detail}")
            if result.expected:
                details.append(f"  预期: {result.expected}")
            if result.actual:
                details.append(f"  实际: {result.actual}")
        return Result.bad("；".join(details))
    return Result.ok("CLI 与协议测试全部通过")