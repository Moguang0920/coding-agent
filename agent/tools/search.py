"""Regex search over files."""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path

from ..guard import safe_path

IGNORED = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vscode",
    "dist", "build", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".agent",
}


def _resolve(ctx, path: str):
    """Resolve *path* inside the working directory; ``(None, error)`` if it escapes."""
    return safe_path(ctx.workdir, path)


def _rel(ctx, p: Path) -> str:
    try:
        return str(p.relative_to(ctx.workdir))
    except ValueError:
        return str(p)


def grep(ctx, pattern: str, path: str = ".", include: str = "", context: int = 2) -> str:
    try:
        regex = re.compile(pattern)
    except re.error as e:
        return f"Error: invalid regex: {e}"

    root, error = _resolve(ctx, path)
    if error:
        return error
    if root.is_file():
        files = [root]
    elif root.exists():
        # Walk manually instead of rglob: rglob follows directory links, which
        # can expose files outside the working directory. Each directory is
        # boundary-checked before descending.
        workdir = ctx.workdir.resolve()
        files = []
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            here = Path(dirpath)
            try:
                if not here.resolve().is_relative_to(workdir):
                    dirnames[:] = []
                    continue
            except OSError:
                dirnames[:] = []
                continue
            dirnames[:] = [d for d in dirnames if d not in IGNORED]
            for name in filenames:
                candidate = here / name
                try:
                    if candidate.resolve().is_relative_to(workdir):
                        files.append(candidate)
                except OSError:
                    continue
    else:
        return f"Error: path not found: {path}"

    if include:
        files = [p for p in files if fnmatch.fnmatch(p.name, include)]

    matches: list[str] = []
    for f in files:
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines):
            if regex.search(line):
                start = max(0, i - context)
                end = min(len(lines), i + context + 1)
                block = "\n".join(f"{j + 1}:{lines[j]}" for j in range(start, end))
                matches.append(f"{_rel(ctx, f)}:{i + 1}\n{block}")

    if not matches:
        return f"No matches for /{pattern}/."
    result = "\n\n".join(matches)
    if len(result) > 12000:
        result = result[:12000] + "\n...(truncated)"
    return result
