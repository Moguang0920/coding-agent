"""Configuration loading from environment variables and a local .env file."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


def load_dotenv(path: str | Path | None = None) -> None:
    """Load KEY=VALUE pairs from the first .env found, without overriding env vars.

    Searches the current directory first, then the project root (parent of agent/),
    so it works regardless of where the CLI is invoked from.
    """
    candidates = [Path(path)] if path else [
        Path(".env"),
        Path(__file__).resolve().parent.parent / ".env",
    ]
    for p in candidates:
        if not p.is_file():
            continue
        for raw in p.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
        return


def _load_mcp_config() -> list[dict]:
    """Collect MCP server specs from mcp.json files and the MCP_SERVERS env var.

    mcp.json may use the standard ``{"mcpServers": {"name": {...}}}`` map or a
    plain list of ``{name, command/url, ...}`` dicts. Entries from MCP_SERVERS
    (a JSON array) are appended after file entries.
    """
    servers: list[dict] = []
    for p in (Path(__file__).resolve().parent.parent / "mcp.json", Path("mcp.json")):
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            inner = data.get("mcpServers") or data.get("servers")
            if isinstance(inner, dict):
                for name, spec in inner.items():
                    if isinstance(spec, dict):
                        servers.append({**spec, "name": spec.get("name") or name})
            elif isinstance(inner, list):
                servers.extend(item for item in inner if isinstance(item, dict))
        elif isinstance(data, list):
            servers.extend(item for item in data if isinstance(item, dict))

    env_val = os.environ.get("MCP_SERVERS", "").strip()
    if env_val:
        try:
            extra = json.loads(env_val)
        except json.JSONDecodeError:
            extra = []
        if isinstance(extra, list):
            servers.extend(item for item in extra if isinstance(item, dict))
    return servers


@dataclass
class Config:
    api_key: str = ""
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    wire_api: str = "chat"
    max_iterations: int = 25
    auto_approve: bool = False
    workdir: str = "."
    mcp_config: list[dict] = field(default_factory=list)
    sandbox: str = "off"
    sandbox_image: str = "python:3.12-slim"
    sandbox_network: str = "none"
    sandbox_memory: str = ""
    sandbox_cpus: str = ""
    mcp_failure_threshold: int = 3
    mcp_cooldown: float = 30.0
    profile_enabled: bool = True
    # 0 = no cap. A cap stops runaway generations (e.g. "annotate this whole
    # 460-line file") from hanging for many minutes on a reasoning model.
    max_tokens: int = 0
    # Fail fast when a streamed response shows no visible output/events within
    # this many seconds, instead of waiting out the full read timeout.
    first_token_timeout: float = 60.0

    @classmethod
    def from_env(cls) -> "Config":
        load_dotenv()
        return cls(
            api_key=os.environ.get(
                "OPENAI_API_KEY",
                os.environ.get("LLM_API_KEY", os.environ.get("SPARK_API_KEY", "")),
            ),
            base_url=os.environ.get(
                "OPENAI_BASE_URL", os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
            ).rstrip("/"),
            model=os.environ.get("LLM_MODEL", "gpt-4o-mini"),
            wire_api=os.environ.get("LLM_WIRE_API", "chat").strip().lower(),
            max_iterations=int(os.environ.get("AGENT_MAX_ITERATIONS", "25")),
            auto_approve=os.environ.get("AGENT_AUTO_APPROVE", "").lower()
            in ("1", "true", "yes", "on"),
            mcp_config=_load_mcp_config(),
            sandbox=os.environ.get("SANDBOX", "off").strip().lower(),
            sandbox_image=os.environ.get("SANDBOX_IMAGE", "python:3.12-slim").strip(),
            sandbox_network=os.environ.get("SANDBOX_NETWORK", "none").strip(),
            sandbox_memory=os.environ.get("SANDBOX_MEMORY", "").strip(),
            sandbox_cpus=os.environ.get("SANDBOX_CPUS", "").strip(),
            mcp_failure_threshold=int(os.environ.get("MCP_FAILURE_THRESHOLD", "3")),
            mcp_cooldown=float(os.environ.get("MCP_COOLDOWN", "30")),
            profile_enabled=os.environ.get("AGENT_PROFILE", "1").lower()
            in ("1", "true", "yes", "on"),
            max_tokens=max(0, int(os.environ.get("LLM_MAX_TOKENS", "0"))),
            first_token_timeout=max(
                0.0, float(os.environ.get("LLM_FIRST_TOKEN_TIMEOUT", "60"))
            ),
        )
