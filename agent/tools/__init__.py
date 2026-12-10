"""Tool registry: schemas exposed to the LLM and the execution dispatcher."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..memory import memory
from .files import edit_file, list_files, read_file, write_file
from .search import grep
from .shell import run_command


@dataclass
class ToolContext:
    workdir: Path
    approve: Callable[[str], bool] = lambda _: True
    memory: Any = None
    sandbox: Any = None


TOOLS: dict[str, Callable] = {
    "list_files": list_files,
    "read_file": read_file,
    "write_file": write_file,
    "edit_file": edit_file,
    "grep": grep,
    "run_command": run_command,
    "memory": memory,
}

SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files and directories under a path (like ls/tree).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path relative to the working directory. Default '.'.",
                    },
                    "depth": {
                        "type": "integer",
                        "description": "Maximum directory depth. Default 2.",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a file's contents. Use offset/limit to page through long files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path (relative or absolute)."},
                    "offset": {
                        "type": "integer",
                        "description": "Line to start from (0-based). Default 0.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum lines to return. Default 2000.",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create a file or overwrite it completely with the given content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path (relative or absolute)."},
                    "content": {"type": "string", "description": "Full file content to write."},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": (
                "Replace the first exact occurrence of old_string with new_string. "
                "old_string must match the file text exactly, including whitespace."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path (relative or absolute)."},
                    "old_string": {"type": "string", "description": "Exact text to replace."},
                    "new_string": {"type": "string", "description": "Replacement text."},
                },
                "required": ["path", "old_string", "new_string"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep",
            "description": "Search files for a regex pattern and return matching lines with context.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regular expression to search for."},
                    "path": {
                        "type": "string",
                        "description": "File or directory to search. Default '.'.",
                    },
                    "include": {
                        "type": "string",
                        "description": "Optional glob to filter filenames, e.g. '*.py'.",
                    },
                    "context": {
                        "type": "integer",
                        "description": "Lines of context around each match. Default 2.",
                    },
                },
                "required": ["pattern", "path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": (
                "Run a shell command in the working directory. The user is asked for "
                "approval before execution."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "The shell command to run."},
                    "timeout": {
                        "type": "integer",
                        "description": "Timeout in seconds. Default 120.",
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory",
            "description": (
                "Persist or retrieve long-term memory across sessions. Use 'add' to "
                "remember a fact, decision or user preference; 'read' to recall; "
                "'clear' to wipe the memory file."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "description": "One of: add, read, clear.",
                        "enum": ["add", "read", "clear"],
                    },
                    "content": {
                        "type": "string",
                        "description": "The fact/note to remember. Required for 'add'.",
                    },
                },
                "required": ["action"],
            },
        },
    },
]


def execute(name: str, arguments: str, ctx: ToolContext) -> str:
    if name not in TOOLS:
        return f"Error: unknown tool '{name}'."
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError as e:
        return f"Error: invalid tool arguments JSON: {e}"
    if not isinstance(args, dict):
        return "Error: tool arguments must be a JSON object."

    try:
        return str(TOOLS[name](ctx, **args))
    except TypeError as e:
        return f"Error: bad arguments for {name}: {e}"
    except Exception as e:  # noqa: BLE001 - report any tool failure back to the LLM
        return f"Error executing {name}: {e}"
