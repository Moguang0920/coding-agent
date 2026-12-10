"""Terminal output helpers built on rich."""

from __future__ import annotations

from rich.console import Console
from rich.panel import Panel

console = Console()


def show_tool_call(name: str, arguments: str) -> None:
    console.print(f"[bold cyan]-> {name}[/bold cyan] [dim]{arguments}[/dim]")


def show_tool_result(result: str) -> None:
    preview = result if len(result) <= 3000 else result[:3000] + "\n...(truncated)"
    console.print(Panel(preview, title="tool output", border_style="dim", title_align="left"))
