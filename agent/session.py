"""Session branching: snapshot files, context and memory, then commit or roll back.

Layout under <workdir>/.agent/session/:

    current.json              stack of active branch ids (top = current)
    <branch_id>/
        meta.json             creation time, parent and state
        snapshot/             full copy of the working tree (noise excluded)
        context.json          serialized Agent messages, machine readable
        context.md            the same conversation, human readable
        memory.md             branch memory (main line keeps .agent/memory.md)

``/back_up`` freezes all three layers, then routes subsequent conversation and
memory writes into the branch directory. ``/end_session`` either promotes the
branch into the main line (save) or restores the snapshot (discard).

``.agent/session`` (recursion), ``.agent/logs`` (audit trail) and
``.agent/profile.md`` (cross-session user profile) are excluded from snapshots
so a rollback never erases them.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

SESSION_DIR = Path(".agent") / "session"
CURRENT_FILE = SESSION_DIR / "current.json"
MAIN_MEMORY = Path(".agent") / "memory.md"

NOISE_NAMES = {".git", "__pycache__"}
NOISE_SUFFIXES = {".pyc", ".pyo"}


class SessionStateError(RuntimeError):
    """Raised when the session branch stack is corrupt or structurally invalid.

    The stack anchors interactive branching; silently tolerating a corrupt
    stack would drop every branch and leak them into the main line.
    """


def _is_noise(rel: Path) -> bool:
    parts = rel.parts
    if not parts:
        return False
    if parts[:2] in (
        (".agent", "session"),
        (".agent", "logs"),
        (".agent", "profile.md"),
    ):
        return True
    is_excluded = any(p in NOISE_NAMES for p in parts)
    return (
        is_excluded
        or any(p == "baseline" for p in parts)
        or rel.suffix in NOISE_SUFFIXES
    )


def _iter_files(root: Path):
    """Yield non-noise file paths relative to root."""
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if _is_noise(rel):
            continue
        yield rel, path


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default
       

class SessionManager:
    """Manages file/context/memory snapshots for a single working directory."""

    def __init__(self, workdir: Path) -> None:
        self.workdir = Path(workdir).resolve()
        self.root = self.workdir / SESSION_DIR
        self.main_memory_path = self.workdir / MAIN_MEMORY

    # -- paths ---------------------------------------------------------
    def branch_dir(self, branch_id: str) -> Path:
        return self.root / branch_id

    def branch_memory_path(self, branch_id: str) -> Path:
        return self.branch_dir(branch_id) / "memory.md"

    @property
    def current_path(self) -> Path:
        return self.workdir / CURRENT_FILE

    def _read_stack(self) -> list[str]:
        path = self.current_path
        if not path.is_file():
            # A missing stack file means no active branch (normal empty state).
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            backup = path.with_name(path.name + ".bak")
            raise SessionStateError(
                f"session state corrupt: {path} ({exc}); "
                f"Refusing to continue; previous backup at {backup}"
            ) from exc

        if not isinstance(data, dict):
            backup = path.with_name(path.name + ".bak")
            raise SessionStateError(
                f"session state corrupt: {path} is not an object; "
                f"Refusing to continue; previous backup at {backup}"
            )

        value = data.get("stack")
        if isinstance(value, list):
            return [item for item in value if isinstance(item, str)]
        # legacy format from the single-branch version: {"active": id}
        legacy = data.get("active")
        if isinstance(legacy, str):
            return [legacy]

        backup = path.with_name(path.name + ".bak")
        raise SessionStateError(
            f"session state corrupt: {path} has an unexpected shape; "
            f"Refusing to continue; previous backup at {backup}"
        )

    def _write_stack(self, stack: list[str]) -> None:
        target = self.current_path
        parent = target.parent
        parent.mkdir(parents=True, exist_ok=True)

        # Keep the previous stack as a backup before atomically replacing it.
        backup_path = target.with_name(target.name + ".bak")
        if target.is_file():
            shutil.copy2(target, backup_path)

        # Write to a temp file and atomically swap it in, so a crash never
        # leaves a half-written stack (and leaves the original untouched).
        tmp_path = target.with_name(
            f"{target.name}.tmp-{os.getpid()}-{datetime.now().microsecond}"
        )
        try:
            tmp_path.write_text(
                json.dumps({"stack": stack}, ensure_ascii=False), encoding="utf-8"
            )
            os.replace(tmp_path, target)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    @property
    def active_id(self) -> str | None:
        stack = self._read_stack()
        return stack[-1] if stack else None

    @property
    def is_active(self) -> bool:
        return bool(self._read_stack())

    @property
    def depth(self) -> int:
        return len(self._read_stack())

    def parent_id(self, branch_id: str) -> str | None:
        stack = self._read_stack()
        try:
            i = stack.index(branch_id)
        except ValueError:
            return None
        return stack[i - 1] if i > 0 else None

    def current_memory_path(self) -> Path:
        """Memory file the active branch writes to (main line when none)."""
        branch_id = self.active_id
        return self.branch_memory_path(branch_id) if branch_id else self.main_memory_path

    # -- public API ----------------------------------------------------
    def back_up(self, messages: list[dict[str, Any]]) -> str:
        """Snapshot files, context and memory, then push a new branch.

        Branching is nestable: each new branch inherits the current state and
        records its parent, so ending it returns control to the parent branch.
        """
        parent_id = self.active_id
        branch_id = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        bdir = self.branch_dir(branch_id)
        bdir.mkdir(parents=True, exist_ok=True)

        self._snapshot_files(bdir / "snapshot")
        # Baseline conversation is immutable; the branch root's copy is mutable
        # (written every turn). The baseline lives in baseline/ and never in
        # snapshot/, so rollback can never restore a stale context into the
        # workspace root.
        self._write_context(bdir / "baseline", messages)
        self._write_context(bdir, messages)
        current_memory = self.current_memory_path()
        if current_memory.is_file():
            (bdir / "memory.md").write_text(
                current_memory.read_text(encoding="utf-8"), encoding="utf-8"
            )
        meta = {
            "id": branch_id,
            "parent": parent_id,
            "depth": self.depth + 1,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "state": "active",
            "files": len(list(_iter_files(self.workdir))),
        }
        (bdir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self._write_stack(self._read_stack() + [branch_id])
        return branch_id

    def persist_context(self, messages: list[dict[str, Any]]) -> None:
        """Write the active branch's conversation to its own context files.

        Only the branch copy is updated — the snapshot baseline stays untouched
        so a discard can always restore the conversation as it was at /back_up.
        """
        branch_id = self.active_id
        if branch_id is None:
            return
        self._write_context(self.branch_dir(branch_id), messages)

    def end_session(self, save: bool, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Commit the branch into the main line or restore the snapshot.

        Returns the message list the main line should continue with.
        """
        stack = self._read_stack()
        if not stack:
            raise RuntimeError("No active branch. Use /back_up first.")
        branch_id = stack[-1]
        parent_id = stack[-2] if len(stack) > 1 else None
        bdir = self.branch_dir(branch_id)

        if save:
            # The branch's conversation and memory are promoted to its parent
            # (the main line when this is a top-level branch).
            target_memory = (
                self.branch_memory_path(parent_id) if parent_id else self.main_memory_path
            )
            branch_memory = bdir / "memory.md"
            if branch_memory.is_file():
                target_memory.parent.mkdir(parents=True, exist_ok=True)
                target_memory.write_text(
                    branch_memory.read_text(encoding="utf-8"), encoding="utf-8"
                )
            # Refresh the branch's own archive (files) and baseline so they
            # reflect the final state; files themselves stay as they are
            # (promoted).
            self._snapshot_files(bdir / "snapshot")
            self._write_context(bdir / "baseline", messages)
            result = messages
            meta_state = "saved"
        else:
            self._restore_files(bdir / "snapshot")
            result = _read_json(bdir / "baseline" / "context.json", [])
            meta_state = "discarded"

        meta_path = bdir / "meta.json"
        meta = _read_json(meta_path, {})
        if isinstance(meta, dict):
            meta["state"] = meta_state
            meta["ended_at"] = datetime.now().isoformat(timespec="seconds")
            meta_path.write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        self._write_stack(stack[:-1])
        return result

    # -- internals -----------------------------------------------------
    def _snapshot_files(self, dest: Path) -> None:
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True, exist_ok=True)
        for rel, src in _iter_files(self.workdir):
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)

    def _restore_files(self, snapshot: Path) -> None:
        if not snapshot.is_dir():
            return
        baseline = {rel for rel, _ in _iter_files(snapshot)}
        current = dict(_iter_files(self.workdir))

        # Remove files created during the branch.
        for rel, path in current.items():
            if rel not in baseline:
                path.unlink(missing_ok=True)

        # Restore every snapshotted file.
        for rel, src in _iter_files(snapshot):
            target = self.workdir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)

    @staticmethod
    def _write_context(bdir: Path, messages: list[dict[str, Any]]) -> None:
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "context.json").write_text(
            json.dumps(messages, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        lines = [
            "# Session transcript",
            "",
            f"_Saved at {datetime.now().isoformat(timespec='seconds')}_",
            "",
        ]
        for msg in messages:
            role = msg.get("role", "?")
            content = msg.get("content") or ""
            calls = msg.get("tool_calls") or []
            if role == "tool":
                lines.append(f"## tool ({msg.get('tool_call_id', '')})")
            elif calls:
                lines.append("## assistant (tool calls)")
            else:
                lines.append(f"## {role}")
            lines.append("")
            lines.append(str(content).rstrip())
            for call in calls:
                fn = call.get("function", {})
                lines.append("")
                lines.append(f"- `{fn.get('name', '')}`: {fn.get('arguments', '')}")
            lines.append("")
        (bdir / "context.md").write_text("\n".join(lines), encoding="utf-8")
