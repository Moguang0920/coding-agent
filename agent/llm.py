"""Minimal OpenAI-compatible client built on httpx.

Supports two wire APIs, selectable via Config.wire_api:

- "chat"      -> POST {base_url}/chat/completions  (Chat Completions)
- "responses" -> POST {base_url}/responses          (Responses API, e.g. iFlytek Spark)

Both stream text and accumulate tool calls, so the same client works against
OpenAI, DeepSeek, Qwen, Moonshot, iFlytek Spark, Ollama, vLLM, LM Studio, etc.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterable
from typing import Any

import httpx

from .config import Config


class LLMError(RuntimeError):
    pass


def _sanitize_proxy_env() -> dict[str, str]:
    """Rewrite bracketed IPv6 entries in NO_PROXY and return the originals.

    httpx's get_environment_proxies() treats a bracketed IPv6 entry such as
    "[::1]" as a hostname, emits the mount key "all://*[::1]", and its URL
    parser then crashes ("Invalid port") on Python 3.14. Stripping the brackets
    lets httpx recognise it as IPv6 ("::1" -> "all://[::1]") which parses fine.
    """
    original: dict[str, str] = {}
    for var in ("NO_PROXY", "no_proxy"):
        value = os.environ.get(var)
        if not value:
            continue
        original[var] = value
        entries = []
        for entry in value.split(","):
            entry = entry.strip()
            if entry.startswith("[") and entry.endswith("]"):
                entry = entry[1:-1]
            entries.append(entry)
        os.environ[var] = ",".join(entries)
    return original


def _restore_proxy_env(original: dict[str, str]) -> None:
    for var, value in original.items():
        os.environ[var] = value


def _extract_usage(raw: Any) -> dict[str, int] | None:
    """Normalise token usage from chat or responses wire formats."""
    if not isinstance(raw, dict):
        return None
    prompt = raw.get("prompt_tokens")
    completion = raw.get("completion_tokens")
    if prompt is None:
        prompt = (raw.get("input_tokens") or {}).get("total_tokens") if isinstance(raw.get("input_tokens"), dict) else raw.get("input_tokens")
    if completion is None:
        completion = (raw.get("output_tokens") or {}).get("total_tokens") if isinstance(raw.get("output_tokens"), dict) else raw.get("output_tokens")
    if not isinstance(prompt, (int, float)) and not isinstance(completion, (int, float)):
        return None
    total = raw.get("total_tokens")
    if not isinstance(total, (int, float)):
        total = (prompt or 0) + (completion or 0)
    return {
        "prompt": int(prompt or 0),
        "completion": int(completion or 0),
        "total": int(total),
    }


def _iter_sse_events(
    lines: Iterable[str], on_line: Callable[[str], None] | None = None
) -> Iterable[dict[str, Any]]:
    """Yield parsed JSON objects from an SSE stream.

    ``on_line`` is called for every raw line (including SSE heartbeats), which
    lets callers detect "connected but no real event for a long time" without
    relying on the socket read timeout — gateways often send keepalive bytes
    that reset it while the model itself produces nothing.
    """
    for line in lines:
        if on_line is not None:
            on_line(line)
        if not line.startswith("data:"):
            continue
        data = line[len("data:"):].strip()
        if data == "[DONE]":
            break
        try:
            yield json.loads(data)
        except json.JSONDecodeError:
            continue


class LLMClient:
    def __init__(self, config: Config, timeout: float = 300.0) -> None:
        self.config = config
        self.max_tokens = max(0, int(getattr(config, "max_tokens", 0) or 0))
        self.first_token_timeout = max(
            0.0, float(getattr(config, "first_token_timeout", 0) or 0)
        )
        # Clamp the socket read timeout to the first-token budget when one is
        # set. This covers a gateway that stays completely silent (no bytes at
        # all, so the line-level watchdog never runs). Once output starts,
        # httpx resets the read timer on every chunk, so steady streams with
        # gaps smaller than the budget are unaffected.
        read_timeout = timeout
        if self.first_token_timeout > 0:
            read_timeout = min(timeout, self.first_token_timeout)
        original = _sanitize_proxy_env()
        try:
            self._client = httpx.Client(timeout=httpx.Timeout(read_timeout))
        finally:
            _restore_proxy_env(original)
        self._headers = {"Authorization": f"Bearer {config.api_key}"}
        self.url_chat = f"{config.base_url}/chat/completions"
        self.url_responses = f"{config.base_url}/responses"

    # SSE event types that represent real model progress. Gateways emit plenty
    # of other events (response.created, in_progress, keepalives) that must NOT
    # reset the first-token watchdog — otherwise a stuck stream looks alive.
    # Reasoning deltas are deliberately NOT progress here: a stuck reasoning
    # model can emit thousands of them while never producing an answer (seen
    # on Spark x2.6: 932 reasoning deltas and no output_text for minutes).
    _PROGRESS_EVENTS = frozenset(
        {
            "response.output_text.delta",
            "response.function_call_arguments.delta",
            "response.completed",
        }
    )

    def _start_watchdog(self) -> Callable[[str], None]:
        """Return a per-line hook that fails fast on a stream with no output.

        The hook checks the deadline on *every* raw line (including heartbeats,
        which keep the socket read timer alive) but only treats an actual text,
        reasoning or tool-call event as progress. Metadata events such as
        ``response.created`` do not count, so a reasoning model that connects
        and then stalls is caught within ``first_token_timeout`` seconds.
        """
        started = time.monotonic()
        seen = {"progress": False}

        def on_line(line: str) -> None:
            if line.startswith("data:") and not seen["progress"]:
                try:
                    event = json.loads(line[len("data:"):].strip())
                    if isinstance(event, dict) and event.get("type") in self._PROGRESS_EVENTS:
                        seen["progress"] = True
                except json.JSONDecodeError:
                    pass
            if (
                self.first_token_timeout > 0
                and not seen["progress"]
                and time.monotonic() - started > self.first_token_timeout
            ):
                raise LLMError(
                    f"No output from model '{self.config.model}' within "
                    f"{self.first_token_timeout:.0f}s (first-token timeout). "
                    "The gateway connected but produced no answer text or "
                    "tool call — often a reasoning model looping on a long "
                    "generation, or a rate limit. Try a smaller task or a "
                    "different model, or raise LLM_FIRST_TOKEN_TIMEOUT."
                )

        return on_line

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------
    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        on_text: Callable[[str], None] | None = None,
        on_usage: Callable[[dict[str, int]], None] | None = None,
    ) -> dict[str, Any]:
        """Return one assistant message ready to append into the conversation.

        Shape: {"role": "assistant", "content": str | None, "tool_calls": list | None}.
        ``on_usage`` receives {"prompt": n, "completion": n, "total": n} when the
        provider reports token counts; providers that omit usage are tolerated.
        """
        try:
            if self.config.wire_api == "responses":
                return self._responses(messages, tools, on_text, on_usage)
            return self._chat_completions(messages, tools, on_text, on_usage)
        except httpx.TimeoutException as e:
            raise LLMError(
                f"No response from model '{self.config.model}' within "
                f"{self.first_token_timeout or 'the configured'}s "
                f"(read timeout). The gateway accepted the request but stayed "
                "silent. Try a smaller task or a different model."
            ) from e

    # ------------------------------------------------------------------
    # Chat Completions wire API
    # ------------------------------------------------------------------
    def _chat_completions(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        on_text: Callable[[str], None] | None,
        on_usage: Callable[[dict[str, int]], None] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            payload["tools"] = tools
        if self.max_tokens > 0:
            payload["max_tokens"] = self.max_tokens

        content_parts: list[str] = []
        tool_calls: dict[int, dict[str, Any]] = {}
        on_line = self._start_watchdog()

        with self._client.stream("POST", self.url_chat, json=payload, headers=self._headers) as resp:
            if resp.status_code != 200:
                raise LLMError(self._error_body(resp))
            for chunk in _iter_sse_events(resp.iter_lines(), on_line):
                usage = _extract_usage(chunk.get("usage"))
                if usage and on_usage:
                    on_usage(usage)
                choice = (chunk.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}

                if delta.get("content"):
                    content_parts.append(delta["content"])
                    if on_text:
                        on_text(delta["content"])

                for tc in delta.get("tool_calls") or []:
                    idx = tc.get("index", 0)
                    entry = tool_calls.setdefault(
                        idx, {"id": "", "function": {"name": "", "arguments": ""}}
                    )
                    if tc.get("id"):
                        entry["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        entry["function"]["name"] += fn["name"]
                    if fn.get("arguments"):
                        entry["function"]["arguments"] += fn["arguments"]

        content = "".join(content_parts) or None
        calls = [
            {
                "id": entry["id"] or f"call_{i}",
                "type": "function",
                "function": {
                    "name": entry["function"]["name"],
                    "arguments": entry["function"]["arguments"] or "{}",
                },
            }
            for i, entry in sorted(tool_calls.items())
        ]

        if calls:
            message: dict[str, Any] = {"role": "assistant", "tool_calls": calls}
            if content is not None:
                message["content"] = content
            return message
        return {"role": "assistant", "content": content or ""}

    # ------------------------------------------------------------------
    # Responses wire API
    # ------------------------------------------------------------------
    @staticmethod
    def _responses_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        result = []
        for tool in tools:
            fn = tool["function"]
            result.append(
                {
                    "type": "function",
                    "name": fn["name"],
                    "description": fn.get("description", ""),
                    "parameters": fn.get("parameters", {"type": "object", "properties": {}}),
                }
            )
        return result

    @staticmethod
    def _responses_input(messages: list[dict[str, Any]]) -> tuple[str | None, list[dict[str, Any]]]:
        """Map a chat-flavoured message list to (instructions, input_items).

        Assistant tool-call turns are implicit: the tool messages that follow are
        emitted as `function_call_output` items referencing their call_id.
        """
        instructions: str | None = None
        items: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role")
            if role == "system":
                instructions = msg.get("content") or ""
            elif role == "user":
                items.append({"role": "user", "content": msg.get("content") or ""})
            elif role == "assistant":
                content = msg.get("content")
                if content:
                    items.append({"role": "assistant", "content": content})
            elif role == "tool":
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": msg.get("tool_call_id", ""),
                        "output": msg.get("content") or "",
                    }
                )
        return instructions, items

    @staticmethod
    def _item_text(item: dict[str, Any]) -> str:
        content = item.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "".join(
                c.get("text", "") for c in content if c.get("type") == "output_text"
            )
        return ""

    def _responses(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        on_text: Callable[[str], None] | None,
        on_usage: Callable[[dict[str, int]], None] | None = None,
    ) -> dict[str, Any]:
        instructions, input_items = self._responses_input(messages)
        payload: dict[str, Any] = {
            "model": self.config.model,
            "input": input_items,
            "stream": True,
        }
        if instructions:
            payload["instructions"] = instructions
        if tools:
            payload["tools"] = self._responses_tools(tools)
        if self.max_tokens > 0:
            # Responses API calls this max_output_tokens; some OpenAI-compatible
            # gateways accept both, so send the canonical field.
            payload["max_output_tokens"] = self.max_tokens

        text_parts: list[str] = []
        output: list[dict[str, Any]] = []
        on_line = self._start_watchdog()

        with self._client.stream("POST", self.url_responses, json=payload, headers=self._headers) as resp:
            if resp.status_code != 200:
                raise LLMError(self._error_body(resp))
            for event in _iter_sse_events(resp.iter_lines(), on_line):
                event_type = event.get("type")
                if event_type == "response.output_text.delta":
                    delta = event.get("delta") or ""
                    text_parts.append(delta)
                    if on_text:
                        on_text(delta)
                elif event_type == "response.completed":
                    response = event.get("response") or {}
                    output = response.get("output") or []
                    usage = _extract_usage(response.get("usage"))
                    if usage and on_usage:
                        on_usage(usage)

        final_text = "".join(text_parts).strip() or None
        if not final_text:
            # Fallback for providers that only report text via a message item.
            final_text = "".join(
                self._item_text(item) for item in output if item.get("type") == "message"
            ) or None

        tool_calls = [
            {
                "id": item.get("call_id") or item.get("id") or f"call_{i}",
                "type": "function",
                "function": {
                    "name": item.get("name", ""),
                    "arguments": item.get("arguments") or "{}",
                },
            }
            for i, item in enumerate(output)
            if item.get("type") == "function_call"
        ]

        if tool_calls:
            message: dict[str, Any] = {"role": "assistant", "tool_calls": tool_calls}
            if final_text:
                message["content"] = final_text
            return message
        return {"role": "assistant", "content": final_text or ""}

    # ------------------------------------------------------------------
    @staticmethod
    def _error_body(resp: httpx.Response) -> str:
        body = resp.read().decode("utf-8", "replace")
        return f"API error {resp.status_code}: {body[:500]}"
