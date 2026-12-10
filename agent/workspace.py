"""Local workspace discovery and selection for the CLI.

A "workspace" is a directory the agent can work in. This module scans a set of
configurable search roots for directories that look like projects (contain a
marker such as ``.git``, ``pyproject.toml`` or ``package.json``), and provides
a small interactive picker used at CLI startup when ``-d`` is not given.

The discovery logic is deliberately separate from the I/O of prompting, so it
can be unit-tested with a temporary directory tree.
"""

from __future__ import annotations

import os
from pathlib import Path

# A directory is considered a project if it directly contains one of these.
PROJECT_MARKERS: tuple[str, ...] = (
    ".git",
    "pyproject.toml",
    "package.json",
    "requirements.txt",
    "setup.py",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    ".vscode",
    ".idea",
)

# Default maximum number of candidate directories shown in the picker.
DEFAULT_MAX_RESULTS = 20

# Environment variable holding a comma-separated list of extra search roots.
WORKSPACE_ROOTS_ENV = "AGENT_WORKSPACE_ROOTS"


def default_roots(base: Path) -> list[Path]:
    """Search roots considered when the user has not configured any.

    The current directory, its parent (sibling projects) and the user's home
    directory are useful defaults. Duplicate and non-existent paths are removed
    by :func:`discover_workspaces`.
    """
    return [base, base.parent, Path.home()]


def configured_roots(base: Path) -> list[Path]:
    """Resolve search roots from ``AGENT_WORKSPACE_ROOTS`` or the defaults."""
    raw = os.environ.get(WORKSPACE_ROOTS_ENV, "").strip()
    if not raw:
        return default_roots(base)
    roots: list[Path] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        path = Path(part).expanduser()
        roots.append(path if path.is_absolute() else (base / path))
    return roots or default_roots(base)


def discover_workspaces(
    roots: list[Path],
    *,
    max_results: int = DEFAULT_MAX_RESULTS,
    include_root_itself: bool = True,
) -> list[Path]:
    """Find candidate workspace directories under *roots*.

    Each root and its immediate children are checked for project markers. The
    current directory itself is always included first (when requested) so the
    user can simply keep working where they are. Results are deduplicated,
    sorted by path, and capped at *max_results*.
    """
    found: list[Path] = []

    def consider(path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            return
        if not resolved.is_dir():
            return
        if resolved in found:
            return
        try:
            if any((resolved / marker).exists() for marker in PROJECT_MARKERS):
                found.append(resolved)
        except OSError:
            return

    for root in roots:
        try:
            root = root.expanduser().resolve()
        except OSError:
            continue
        if not root.is_dir():
            continue
        if include_root_itself:
            consider(root)
        try:
            children = sorted(
                (p for p in root.iterdir() if p.is_dir()),
                key=lambda p: p.name.lower(),
            )
        except OSError:
            continue
        for child in children:
            consider(child)

    return found[:max_results]


def list_workspaces(base: Path | None = None) -> list[Path]:
    """Discover workspaces using configured roots (convenience for CLI/tests)."""
    base = (base or Path.cwd()).resolve()
    return discover_workspaces(configured_roots(base))


def pick_workspace_interactive(workspaces: list[Path]) -> Path | None:
    """Show a numbered menu and return the chosen directory.

    Returns ``None`` when the user declines to switch (empty input / ``q``).
    This function performs console I/O; callers in non-interactive contexts
    should skip it entirely.
    """
    from .console import console

    if not workspaces:
        return None

    console.print("[bold]Select a workspace[/bold] (press Enter to keep the current one):")
    for index, path in enumerate(workspaces, 1):
        console.print(f"  {index}) [cyan]{path}[/cyan]")
    console.print("  q) keep current")
    while True:
        try:
            answer = input("workspace> ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            console.print()
            return None
        if answer in ("", "q", "quit"):
            return None
        if answer.isdigit() and 1 <= int(answer) <= len(workspaces):
            return workspaces[int(answer) - 1]
        # Allow typing a path directly for anything not in the list.
        candidate = Path(answer).expanduser()
        if candidate.is_dir():
            return candidate.resolve()
        console.print("[yellow]Invalid selection. Enter a number, a path, or q.[/yellow]")
