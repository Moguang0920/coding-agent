"""File operations: list, read, write, edit."""

from __future__ import annotations

from pathlib import Path

from ..guard import safe_path


def _resolve(ctx, path: str):
    """Resolve *path* inside the working directory; ``(None, error)`` if it escapes."""
    return safe_path(ctx.workdir, path)


def list_files(ctx, path: str = ".", depth: int = 2) -> str:
    """List files and directories, skipping common noise directories."""
    root, error = _resolve(ctx, path)
    if error:
        return error
    if not root.exists():
        return f"Error: path not found: {path}"
    if root.is_file():
        return str(root)

    ignored = {
        ".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vscode",
        "dist", "build", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".agent",
    }
    out: list[str] = []

    def walk(p: Path, d: int) -> None:
        if d < 0:
            return
        try:
            entries = sorted(p.iterdir(), key=lambda x: (x.is_file(), x.name.lower()))
        except PermissionError:
            return
        for e in entries:
            if e.name in ignored:
                continue
            # A symlink may point outside the working directory; skip anything
            # whose resolved path escapes the root.
            try:
                if not e.resolve().is_relative_to(root):
                    continue
            except OSError:
                continue
            rel = e.relative_to(root)
            if e.is_dir():
                out.append(f"{rel}/")
                if d > 0:
                    walk(e, d - 1)
            else:
                out.append(str(rel))

    walk(root, depth)
    if not out:
        return "(empty directory)"
    return "\n".join(out)


def read_file(ctx, path: str, offset: int = 0, limit: int = 2000) -> str:
    p, error = _resolve(ctx, path)
    if error:
        return error
    if not p.is_file():
        return f"Error: file not found: {path}"
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as e:
        return f"Error reading {path}: {e}"
    if not lines:
        return "(empty file)"
    start = max(0, offset)
    chunk = lines[start:start + limit]
    if not chunk:
        return f"Error: offset {offset} is past end (file has {len(lines)} lines)."
    return "\n".join(chunk)


def write_file(ctx, path: str, content: str) -> str:
    p, error = _resolve(ctx, path)
    if error:
        return error
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    except OSError as e:
        return f"Error writing {path}: {e}"
    return f"Wrote {len(content)} bytes to {path}."


def edit_file(ctx, path: str, old_string: str, new_string: str) -> str:
    """Replace the first exact occurrence of old_string with new_string."""
    p, error = _resolve(ctx, path)
    if error:
        return error
    if not p.is_file():
        return f"Error: file not found: {path}"
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        return f"Error reading {path}: {e}"

    count = text.count(old_string)
    if count == 0:
        return f"Error: old_string not found in {path}. No changes made."
    if count > 1:
        return (
            f"Error: old_string appears {count} times in {path}. "
            "Provide more surrounding context to make it unique."
        )
    p.write_text(text.replace(old_string, new_string, 1), encoding="utf-8")
    return f"Replaced 1 occurrence in {path}."
