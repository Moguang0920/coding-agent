"""Minimal MCP (Model Context Protocol) client.

Supports two transports:

- ``stdio``: spawn a local MCP server and speak newline-delimited JSON-RPC 2.0.
- ``http``: POST JSON-RPC to a remote endpoint (JSON or SSE response).

The manager initialises every configured server, lists its tools, namespaces
them as ``mcp__<server>__<tool>``, and exposes them alongside the built-in tools.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from .console import console
from .llm import _restore_proxy_env, _sanitize_proxy_env
from .mcp_validate import validate as validate_arguments


class MCPError(RuntimeError):
    pass


def _jsonrpc(method: str, params: dict[str, Any], rid: int) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}


def _sanitize_name(name: str) -> str:
    out = "".join(c if c.isalnum() or c in "_-" else "_" for c in name)
    return out.strip("_") or "server"


class StdioMCPServer:
    def __init__(
        self,
        command: str,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
    ) -> None:
        self.command = command
        self.args = args or []
        self.extra_env = env or {}
        self.cwd = cwd
        self._proc: subprocess.Popen | None = None
        self._q: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._next_id = 0

    def start(self) -> None:
        merged_env = {**os.environ, **self.extra_env}
        self._proc = subprocess.Popen(
            [self.command, *self.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=merged_env,
            cwd=self.cwd,
        )
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        for line in self._proc.stdout:
            line = line.strip()
            if line:
                self._q.put(line)

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float = 60.0,
    ) -> Any:
        if self._proc is None:
            raise MCPError("server not started")
        with self._lock:
            self._next_id += 1
            rid = self._next_id
            assert self._proc.stdin is not None
            try:
                self._proc.stdin.write(json.dumps(_jsonrpc(method, params or {}, rid)) + "\n")
                self._proc.stdin.flush()
            except OSError as e:
                raise MCPError(f"failed to write to server: {e}") from e

        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MCPError(f"timeout waiting for '{method}' response")
            if self._proc.poll() is not None and self._q.empty():
                raise MCPError(f"server exited (code {self._proc.returncode}) during '{method}'")
            try:
                line = self._q.get(timeout=remaining)
            except queue.Empty:
                raise MCPError(f"timeout waiting for '{method}' response")
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") != rid:
                continue
            if "error" in msg:
                err = msg["error"]
                raise MCPError(f"MCP error {err.get('code')}: {err.get('message')}")
            return msg.get("result")

    def close(self) -> None:
        if self._proc is None:
            return
        try:
            self._proc.terminate()
        except OSError:
            pass
        try:
            self._proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._proc.kill()
        self._proc = None


class HttpMCPServer:
    def __init__(self, url: str, headers: dict[str, str] | None = None) -> None:
        self.url = url
        self.headers = headers or {}
        original = _sanitize_proxy_env()
        try:
            self._client = httpx.Client(timeout=60.0)
        finally:
            _restore_proxy_env(original)
        self._next_id = 0

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float = 60.0,
    ) -> Any:
        self._next_id += 1
        rid = self._next_id
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.headers,
        }
        try:
            resp = self._client.post(
                self.url, json=_jsonrpc(method, params or {}, rid), headers=headers, timeout=timeout
            )
        except httpx.HTTPError as e:
            raise MCPError(f"HTTP error calling {self.url}: {e}") from e
        if resp.status_code != 200:
            raise MCPError(f"MCP HTTP {resp.status_code}: {resp.text[:300]}")
        if "text/event-stream" in resp.headers.get("content-type", ""):
            return self._parse_sse(resp.text, rid)
        try:
            data = resp.json()
        except ValueError as e:
            raise MCPError(f"invalid JSON from MCP server: {e}") from e
        return self._extract(data)

    @staticmethod
    def _parse_sse(text: str, rid: int) -> Any:
        for raw in text.splitlines():
            if not raw.startswith("data:"):
                continue
            data = raw[len("data:"):].strip()
            if not data or data == "[DONE]":
                continue
            try:
                msg = json.loads(data)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == rid:
                return HttpMCPServer._extract(msg)
        raise MCPError("no matching response in SSE stream")

    @staticmethod
    def _extract(msg: dict[str, Any]) -> Any:
        if "error" in msg:
            err = msg["error"]
            raise MCPError(f"MCP error {err.get('code')}: {err.get('message')}")
        return msg.get("result")


@dataclass
class MCPServerSpec:
    name: str
    transport: str  # "stdio" | "http"
    command: str | None = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    backup: MCPServerSpec | None = None


@dataclass
class ServerState:
    """Runtime health of one MCP server: failure count and circuit breaker."""

    spec: MCPServerSpec
    failures: int = 0
    open_until: float = 0.0
    backup: MCPServerSpec | None = None
    use_backup: bool = False

    def is_open(self) -> bool:
        return time.monotonic() < self.open_until

    def record_failure(self, threshold: int, cooldown: float) -> bool:
        """Record a failure; return True when the circuit just tripped."""
        self.failures += 1
        if self.failures >= threshold:
            self.open_until = time.monotonic() + cooldown
            self.failures = 0
            return True
        return False

    def record_success(self) -> None:
        self.failures = 0


class MCPManager:
    def __init__(
        self,
        servers: list[dict[str, Any]],
        failure_threshold: int = 3,
        cooldown: float = 30.0,
    ) -> None:
        self._specs = self._parse(servers)
        self._servers: dict[str, Any] = {}
        self._states: dict[str, ServerState] = {}
        self.failure_threshold = max(1, failure_threshold)
        self.cooldown = cooldown
        # namespaced tool name -> (server_name, original tool name, input schema)
        self._tools: dict[str, tuple[str, str, dict[str, Any]]] = {}
        self._tool_schemas: list[dict[str, Any]] = []

    @staticmethod
    def _parse(servers: list[dict[str, Any]]) -> list[MCPServerSpec]:
        specs: list[MCPServerSpec] = []
        for i, s in enumerate(servers):
            name = s.get("name") or f"server{i}"
            spec = MCPManager._spec_from(s, name)
            if spec is None:
                console.print(
                    f"[yellow]MCP server '{name}' skipped: need 'command' (stdio) or 'url' (http).[/yellow]"
                )
                continue
            spec.backup = MCPManager._spec_from(s.get("backup") or {}, f"{name}-backup")
            specs.append(spec)
        return specs

    @staticmethod
    def _spec_from(s: dict[str, Any], name: str) -> MCPServerSpec | None:
        if not isinstance(s, dict):
            return None
        if s.get("url"):
            return MCPServerSpec(
                name=name, transport="http", url=s["url"], headers=s.get("headers") or {}
            )
        if s.get("command"):
            return MCPServerSpec(
                name=name,
                transport="stdio",
                command=s["command"],
                args=s.get("args") or [],
                env=s.get("env") or {},
                cwd=s.get("cwd"),
            )
        return None

    @staticmethod
    def _connect(spec: MCPServerSpec) -> tuple[Any, list[dict[str, Any]]]:
        if spec.transport == "stdio":
            server: Any = StdioMCPServer(spec.command, spec.args, spec.env, spec.cwd)
            server.start()
        else:
            server = HttpMCPServer(spec.url, spec.headers)
        server.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "coding-agent", "version": "0.2.0"},
            },
        )
        result = server.request("tools/list", {})
        tools = result.get("tools", []) if isinstance(result, dict) else []
        return server, [t for t in tools if isinstance(t, dict)]

    def start(self) -> list[dict[str, Any]]:
        for spec in self._specs:
            try:
                server, tools = self._connect(spec)
                state = ServerState(spec=spec)
            except Exception as e:  # noqa: BLE001 - one bad server must not kill the agent
                console.print(f"[yellow]MCP server '{spec.name}' unavailable: {e}[/yellow]")
                if not spec.backup:
                    continue
                try:
                    server, tools = self._connect(spec.backup)
                    state = ServerState(spec=spec, backup=spec.backup, use_backup=True)
                    console.print(f"[green]MCP server '{spec.name}' using backup.[/green]")
                except Exception as be:  # noqa: BLE001
                    console.print(f"[yellow]MCP backup '{spec.backup.name}' unavailable: {be}[/yellow]")
                    continue
            self._servers[spec.name] = server
            self._states[spec.name] = state
            for tool in tools:
                self._register(spec.name, tool)
        return self._tool_schemas

    def _register(self, server_name: str, tool: dict[str, Any]) -> None:
        raw = tool.get("name") or f"tool{len(self._tools)}"
        ns = f"mcp__{_sanitize_name(server_name)}__{_sanitize_name(raw)}"

        schema = tool.get("inputSchema")
        if not isinstance(schema, dict):
            schema = {"type": "object", "properties": {}}
        if schema.get("type") != "object":
            schema = {"type": "object", "properties": schema.get("properties") or {}}
        schema.pop("$schema", None)
        self._tools[ns] = (server_name, raw, schema)
        description = (tool.get("description") or "").strip() or f"MCP tool '{raw}'."

        self._tool_schemas.append(
            {
                "type": "function",
                "function": {"name": ns, "description": description, "parameters": schema},
            }
        )

    def call(self, namespaced: str, arguments: str) -> str:
        if namespaced not in self._tools:
            return f"Error: unknown MCP tool '{namespaced}'."
        server_name, tool_name, schema = self._tools[namespaced]
        state = self._states.get(server_name)
        if state is None or self._servers.get(server_name) is None:
            return f"Error: MCP server '{server_name}' is not running."

        if state.is_open():
            if self._failover(state, namespaced):
                state = self._states[server_name]
                server_name, tool_name, schema = self._tools[namespaced]
            else:
                remaining = max(0, state.open_until - time.monotonic())
                return (
                    f"Error: MCP server '{server_name}' is circuit-open "
                    f"(retry in {remaining:.0f}s). Tool '{namespaced}' temporarily unavailable."
                )

        try:
            args = json.loads(arguments or "{}")
        except json.JSONDecodeError as e:
            return f"Error: invalid arguments JSON: {e}"
        if not isinstance(args, dict):
            return "Error: tool arguments must be a JSON object."

        error = validate_arguments(args, schema)
        if error:
            return f"Error: invalid arguments for '{namespaced}': {error}"

        server = self._servers.get(server_name)
        if server is None:
            return f"Error: MCP server '{server_name}' is not running."
        try:
            result = server.request("tools/call", {"name": tool_name, "arguments": args})
        except Exception as e:  # noqa: BLE001 - return a usable error to the model
            tripped = state.record_failure(self.failure_threshold, self.cooldown)
            fallback = ""
            if tripped and not state.use_backup and state.spec.backup:
                if self._failover(state, namespaced):
                    fallback = " Switched to backup server."
                else:
                    fallback = " Backup server also unavailable."
            elif tripped:
                fallback = f" Circuit opened for {self.cooldown:.0f}s."
            return f"Error: MCP call failed: {e}.{fallback}"
        state.record_success()
        return self._render(result)

    def _failover(self, state: ServerState, namespaced: str) -> bool:
        """Switch a degraded server to its backup; re-register its tools."""
        backup = state.spec.backup
        if not backup:
            return False
        try:
            server, tools = self._connect(backup)
        except Exception:  # noqa: BLE001
            return False
        state.use_backup = True
        state.failures = 0
        state.open_until = 0.0
        old_server = self._servers.get(state.spec.name)
        if old_server and hasattr(old_server, "close"):
            try:
                old_server.close()
            except Exception:  # noqa: BLE001
                pass
        self._servers[state.spec.name] = server
        # Re-register tools for the backup server, replacing (not duplicating)
        # schema entries so the model does not see two copies of each tool.
        prefix = f"mcp__{_sanitize_name(state.spec.name)}__"
        for key in [k for k in self._tools if k.startswith(prefix)]:
            del self._tools[key]
        self._tool_schemas[:] = [
            s
            for s in self._tool_schemas
            if not s.get("function", {}).get("name", "").startswith(prefix)
        ]
        for tool in tools:
            self._register(state.spec.name, tool)
        return True

    @staticmethod
    def _render(result: Any) -> str:
        if not isinstance(result, dict):
            return str(result)
        parts: list[str] = []
        for item in result.get("content") or []:
            t = item.get("type")
            if t == "text":
                parts.append(item.get("text") or "")
            elif t == "image":
                parts.append("[image]")
            elif t == "resource":
                res = item.get("resource") or {}
                parts.append(f"[resource: {res.get('uri') or res.get('text') or res}]")
        text = "\n".join(p for p in parts if p)
        if not text and result.get("structuredContent") is not None:
            text = json.dumps(result["structuredContent"], ensure_ascii=False)
        text = text or "(no output)"
        if result.get("isError"):
            text = "MCP tool error: " + text
        return text

    def tool_count(self) -> int:
        return len(self._tool_schemas)

    def close(self) -> None:
        for server in self._servers.values():
            if hasattr(server, "close"):
                server.close()
        self._servers.clear()
