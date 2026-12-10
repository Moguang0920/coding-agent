"""The agent loop: call the LLM, execute its tool calls, feed results back, repeat."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from .config import Config
from .console import console, show_tool_call, show_tool_result
from .guard import wrap_untrusted
from .llm import LLMClient
from .logger import SessionLogger
from .memory import MemoryStore
from .mcp import MCPManager
from .profile import UserProfile
from .prompt import SYSTEM_PROMPT
from .sandbox import DockerSandbox
from .tools import SCHEMAS, ToolContext, execute


class Agent:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.llm = LLMClient(config)
        workdir = Path(config.workdir).resolve()
        self.logger = SessionLogger(
            workdir,
            {
                "Model": config.model,
                "Base URL": config.base_url,
                "Wire API": config.wire_api,
                "Sandbox": config.sandbox,
            },
        )
        self.memory = MemoryStore(workdir)
        self.sandbox = None
        if config.sandbox == "docker":
            self.sandbox = DockerSandbox(
                image=config.sandbox_image,
                workdir=workdir,
                network=config.sandbox_network,
                memory=config.sandbox_memory,
                cpus=config.sandbox_cpus,
            )
            self.sandbox.prepare()
        self.ctx = ToolContext(
            workdir=workdir, approve=self._approve, memory=self.memory, sandbox=self.sandbox
        )
        self.mcp = MCPManager(
            config.mcp_config,
            failure_threshold=config.mcp_failure_threshold,
            cooldown=config.mcp_cooldown,
        )
        mcp_tools = self.mcp.start()
        self.mcp_tool_count = len(mcp_tools)
        self.schemas = SCHEMAS + mcp_tools
        base_prompt = SYSTEM_PROMPT
        if self.sandbox is not None:
            base_prompt += (
                f"\nSandbox: shell commands run inside a throwaway Docker container "
                f"(image {config.sandbox_image}) with the working directory mounted at "
                f"/workspace and network mode '{config.sandbox_network}'. Use paths "
                f"relative to the working directory."
            )
        self.profile = UserProfile(workdir, enabled=config.profile_enabled)
        self.base_prompt = base_prompt
        self.messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": self.memory.augment_prompt(self.profile.augment_prompt(base_prompt)),
            }
        ]
        self._streamed = False
        self.token_totals: dict[str, int] = {"prompt": 0, "completion": 0, "total": 0}

    def _system_content(self) -> str:
        return self.memory.augment_prompt(self.profile.augment_prompt(self.base_prompt))

    def reset_context(self, messages: list[dict[str, Any]]) -> None:
        """Replace the conversation, rebuilding the system prompt from memory."""
        self.messages = [
            {"role": "system", "content": self._system_content()}
        ] + [m for m in messages if m.get("role") != "system"]

    def use_memory_file(self, path: Path) -> None:
        """Switch memory to a file (branch memory or main line memory)."""
        self.memory.set_path(path)
        self.messages[0]["content"] = self._system_content()

    def _approve(self, command: str) -> bool:
        if self.config.auto_approve:
            return True
        tag = " [sandbox]" if self.sandbox is not None else ""
        console.print(f"[yellow]Run command?{tag}[/yellow] [bold]{command}[/bold]")
        answer = input("  [y]es / [n]o / [a]lways: ").strip().lower()
        if answer in ("a", "always"):
            self.config.auto_approve = True
            return True
        return answer in ("y", "yes")

    def _on_text(self, text: str) -> None:
        self._streamed = True
        sys.stdout.write(text)
        sys.stdout.flush()

    def run(self, task: str) -> str:
        """Run one user task and return the final assistant answer."""
        self.logger.log_task(task)
        self.messages.append({"role": "user", "content": task})
        round_usage: dict[str, int] = {"prompt": 0, "completion": 0, "total": 0}

        def on_usage(usage: dict[str, int]) -> None:
            for key in round_usage:
                round_usage[key] += usage.get(key, 0)

        for _ in range(self.config.max_iterations):
            self._streamed = False
            message = self.llm.chat(
                self.messages, tools=self.schemas, on_text=self._on_text, on_usage=on_usage
            )
            self.messages.append(message)

            tool_calls = message.get("tool_calls")
            if not tool_calls:
                if self._streamed:
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                answer = message.get("content") or ""
                self._finish_run(answer, round_usage)
                return answer

            if self._streamed:
                sys.stdout.write("\n")
                sys.stdout.flush()

            for call in tool_calls:
                name = call["function"]["name"]
                arguments = call["function"]["arguments"]
                show_tool_call(name, arguments)
                self.logger.log_tool_call(name, arguments)
                if name.startswith("mcp__"):
                    result = self.mcp.call(name, arguments)
                else:
                    result = execute(name, arguments, self.ctx)
                show_tool_result(result)
                self.logger.log_tool_result(result)
                # Tool output may contain attacker-controlled text (file
                # contents, MCP responses). Mark it as data so an injected
                # instruction inside it is not mistaken for a real task.
                self.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": wrap_untrusted(name, result),
                    }
                )

        answer = "Stopped: reached the maximum number of iterations."
        self._finish_run(answer, round_usage)
        return answer

    def _finish_run(self, answer: str, usage: dict[str, int]) -> None:
        self.logger.log_answer(answer)
        self.profile.observe(self.messages)
        self.messages[0]["content"] = self._system_content()
        for key in self.token_totals:
            self.token_totals[key] += usage.get(key, 0)
        if usage.get("total"):
            console.print(
                f"[dim]tokens: prompt={usage['prompt']} completion={usage['completion']} "
                f"total={usage['total']} (session total={self.token_totals['total']})[/dim]"
            )

    def close(self) -> None:
        if self.token_totals["total"]:
            console.print(
                f"[cyan]Session tokens: prompt={self.token_totals['prompt']} "
                f"completion={self.token_totals['completion']} "
                f"total={self.token_totals['total']}[/cyan]"
            )
            self.logger.log_event(
                f"Session tokens: prompt={self.token_totals['prompt']} "
                f"completion={self.token_totals['completion']} "
                f"total={self.token_totals['total']}"
            )
        self.logger.close()
        self.mcp.close()
