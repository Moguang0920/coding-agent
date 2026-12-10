#!/usr/bin/env python
"""CLI entry point for the coding agent.

Examples:
    python main.py "Fix the failing test in tests/test_foo.py"
    python main.py -m deepseek-chat --base-url https://api.deepseek.com/v1
    python main.py            # interactive mode
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Windows consoles default to GBK, which garbles CJK text written to stdout.
# Force UTF-8 before importing agent modules (so rich picks it up too).
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (OSError, ValueError):
        pass

from agent.agent import Agent
from agent.config import Config
from agent.console import console
from agent.llm import LLMError
from agent.sandbox import SandboxError
from agent.session import SessionManager, SessionStateError
from agent.workspace import list_workspaces, pick_workspace_interactive


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="A terminal coding agent.")
    p.add_argument(
        "task", nargs="*", help="Task to perform (one-shot). Omit to enter interactive mode."
    )
    p.add_argument("-m", "--model", default=None, help="Model name (default: $LLM_MODEL).")
    p.add_argument("--base-url", default=None, help="API base URL (default: $OPENAI_BASE_URL).")
    p.add_argument("--api-key", default=None, help="API key (default: $OPENAI_API_KEY).")
    p.add_argument(
        "--wire-api",
        choices=("chat", "responses"),
        default=None,
        help="Wire API: 'chat' (chat/completions) or 'responses' (Responses API).",
    )
    p.add_argument("-d", "--dir", default=None, help="Working directory (default: current).")
    p.add_argument(
        "--pick-workspace",
        action="store_true",
        help="Interactively select a local workspace at startup (even in non-TTY).",
    )
    p.add_argument(
        "--no-workspace-picker",
        action="store_true",
        help="Disable the startup workspace picker even in an interactive terminal.",
    )
    p.add_argument(
        "-y", "--auto-approve", action="store_true", help="Run shell commands without asking."
    )
    p.add_argument("--max-iterations", type=int, default=None, help="Maximum agent steps.")
    p.add_argument(
        "--sandbox",
        choices=("off", "docker"),
        default=None,
        help="Run shell commands in a sandbox: 'docker' (default: $SANDBOX).",
    )
    p.add_argument("--sandbox-image", default=None, help="Sandbox image (default: $SANDBOX_IMAGE).")
    p.add_argument(
        "--sandbox-network", default=None, help="Sandbox network mode (default: $SANDBOX_NETWORK)."
    )
    return p


def run_task(agent: Agent, task: str) -> int:
    try:
        agent.run(task)
    except LLMError as e:
        console.print(f"[red]{e}[/red]")
        return 1
    console.print()
    return 0


def ask_yes_no(prompt: str) -> bool:
    while True:
        try:
            answer = input(f"{prompt} [y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            console.print()
            return False
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no", ""):
            return False
        console.print("[yellow]Please answer y or n.[/yellow]")


def main() -> int:
    args = build_parser().parse_args()
    config = Config.from_env()

    if args.model:
        config.model = args.model
    if args.base_url:
        config.base_url = args.base_url.rstrip("/")
    if args.api_key:
        config.api_key = args.api_key
    if args.wire_api:
        config.wire_api = args.wire_api
    if args.dir:
        config.workdir = args.dir
    if args.auto_approve:
        config.auto_approve = True
    if args.max_iterations:
        config.max_iterations = args.max_iterations
    if args.sandbox:
        config.sandbox = args.sandbox
    if args.sandbox_image:
        config.sandbox_image = args.sandbox_image
    if args.sandbox_network:
        config.sandbox_network = args.sandbox_network

    if not config.api_key:
        console.print(
            "[red]Missing API key.[/red] Set OPENAI_API_KEY, use --api-key, or create a .env file."
        )
        return 1

    # Workspace selection: when -d is absent, offer a local project picker in
    # interactive terminals. --pick-workspace forces it; --no-workspace-picker
    # or a non-TTY stdin keeps the current directory (safe for CI/scripts).
    if not args.dir and not args.no_workspace_picker:
        interactive = sys.stdin.isatty() or args.pick_workspace
        if interactive:
            candidates = list_workspaces(Path(config.workdir).resolve())
            if candidates:
                chosen = pick_workspace_interactive(candidates)
                if chosen is not None:
                    config.workdir = str(chosen)
                    console.print(f"[green]Workspace:[/green] [cyan]{chosen}[/cyan]")

    try:
        agent = Agent(config)
    except SandboxError as e:
        console.print(f"[red]Sandbox error: {e}[/red]")
        return 1
    session = SessionManager(Path(config.workdir).resolve())
    try:
        _ = session.is_active  # fail fast on a corrupt branch stack
    except SessionStateError as e:
        console.print(f"[red]{e}[/red]")
        agent.close()
        return 1

    try:
        task = " ".join(args.task).strip()

        if task:
            return run_task(agent, task)

        console.print(
            f"[bold]Coding agent[/bold]  model=[cyan]{config.model}[/cyan] "
            f"base_url=[cyan]{config.base_url}[/cyan] wire_api=[cyan]{config.wire_api}[/cyan]"
        )
        console.print(
            f"sandbox: [cyan]{config.sandbox}[/cyan]  "
            f"MCP tools: [cyan]{agent.mcp_tool_count}[/cyan]  "
            f"memory: [cyan]{agent.memory.path}[/cyan]"
        )
        console.print(
            "Type a task, '/back_up' to branch, '/end_session' to finish it, "
            "or 'exit'/'quit' to leave.\n"
        )

        while True:
            try:
                line = input("you> ").strip()
            except (EOFError, KeyboardInterrupt):
                console.print()
                break
            if not line:
                continue

            command = line.lower()
            if command in ("exit", "quit", "q"):
                while session.is_active:
                    keep = ask_yes_no(
                        f"Branch active (depth {session.depth}). Save it before leaving?"
                    )
                    saved = session.end_session(keep, agent.messages)
                    agent.reset_context(saved)
                    agent.use_memory_file(session.current_memory_path())
                    agent.logger.log_event(
                        f"Exit: branch {'saved' if keep else 'discarded'} "
                        f"({session.depth} left)"
                    )
                    console.print(
                        f"[green]Branch saved ({session.depth} left).[/green]"
                        if keep
                        else "[yellow]Branch discarded, files restored.[/yellow]"
                    )
                break

            if command == "/back_up":
                try:
                    branch_id = session.back_up(agent.messages)
                except RuntimeError as e:
                    console.print(f"[red]{e}[/red]")
                    continue
                agent.use_memory_file(session.current_memory_path())
                agent.logger.log_event(
                    f"Backed up and branched {branch_id} (depth {session.depth})"
                )
                console.print(
                    f"[green]Backed up and branched[/green] [cyan]{branch_id}[/cyan] "
                    f"[dim](depth {session.depth})[/dim]. "
                    f"New context and memory go to [dim]{session.branch_dir(branch_id)}[/dim]."
                )
                continue

            if command == "/end_session":
                if not session.is_active:
                    console.print("[yellow]No active branch. Use /back_up first.[/yellow]")
                    continue
                save = ask_yes_no("Save this session's conversation and files?")
                try:
                    messages = session.end_session(save, agent.messages)
                except RuntimeError as e:
                    console.print(f"[red]{e}[/red]")
                    continue
                agent.reset_context(messages)
                agent.use_memory_file(session.current_memory_path())
                target = "parent branch" if session.is_active else "main line"
                agent.logger.log_event(
                    f"Session {'saved' if save else 'discarded'} to the {target}"
                )
                console.print(
                    f"[green]Session saved to the {target}.[/green]"
                    if save
                    else "[yellow]Session discarded. Files, context and memory restored.[/yellow]"
                )
                continue

            run_task(agent, line)
            session.persist_context(agent.messages)

        return 0
    finally:
        agent.close()


if __name__ == "__main__":
    raise SystemExit(main())
