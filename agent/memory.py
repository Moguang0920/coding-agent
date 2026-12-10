"""Persistent project memory: a markdown file the agent can read and update."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .guard import sanitize_memory_entry

MEMORY_DIR = ".agent"
MEMORY_FILE = "memory.md"
MAX_PROMPT_CHARS = 6000


class MemoryStore:
    def __init__(self, workdir: Path) -> None:
        self.path = workdir / MEMORY_DIR / MEMORY_FILE

    def set_path(self, path: Path) -> None:
        """Point the store at a different file (e.g. a branch's memory)."""
        self.path = Path(path)

    def load(self) -> str:
        if not self.path.is_file():
            return ""
        return self.path.read_text(encoding="utf-8")

    def add(self, entry: str) -> str:
        # Memory is injected into the system prompt, so an injected instruction
        # stored here would persist across sessions.
        clean, refusal = sanitize_memory_entry(entry)
        if refusal:
            return refusal
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        block = f"\n## {stamp}\n{clean.strip()}\n"
        with self.path.open("a", encoding="utf-8") as f:
            f.write(block)
        return f"Remembered: {clean.strip()[:200]}"

    def read(self) -> str:
        text = self.load().strip()
        return text or "(memory is empty)"

    def clear(self) -> str:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("", encoding="utf-8")
        return "Memory cleared."

    def augment_prompt(self, base: str) -> str:
        """Append the current memory to the system prompt so it is always visible."""
        text = self.load().strip()
        if not text:
            return base
        if len(text) > MAX_PROMPT_CHARS:
            text = "...(older entries omitted)\n\n" + text[-MAX_PROMPT_CHARS:]
        return base + f"\n\n## Long-term memory ({self.path})\n{text}\n"


def memory(ctx, action: str, content: str = "") -> str:
    """Persist or retrieve long-term memory across sessions."""
    store = getattr(ctx, "memory", None)
    if store is None:
        return "Error: memory is not available."
    if action == "add":
        if not content.strip():
            return "Error: 'content' is required for action 'add'."
        return store.add(content)
    if action == "read":
        return store.read()
    if action == "clear":
        return store.clear()
    return f"Error: unknown action '{action}'. Use 'add', 'read' or 'clear'."
