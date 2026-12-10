"""Eval cases: LLM client guards (first-token watchdog, output caps)."""

from __future__ import annotations

import time
from pathlib import Path
from unittest import mock

from agent.config import Config
from agent.llm import LLMClient, LLMError, _iter_sse_events

from .runner import Result, case

MODULE = "llm"


class _FakeResponse:
    def __init__(self, lines: list[str], status: int = 200) -> None:
        self._lines = lines
        self.status_code = status

    def iter_lines(self):
        return iter(self._lines)


class _FakeStream:
    def __init__(self, response) -> None:
        self._response = response

    def __enter__(self):
        return self._response

    def __exit__(self, *args):
        return False


def _client(*, max_tokens: int = 0, first_timeout: float = 0) -> LLMClient:
    config = Config(
        api_key="k", base_url="http://x", model="m", wire_api="responses",
        max_tokens=max_tokens, first_token_timeout=first_timeout,
    )
    return LLMClient(config)


@case(MODULE, "watchdog_fails_on_silent_stream", "只有心跳/元数据事件时首字节超时应报错")
def watchdog_heartbeats_timeout(wd: Path) -> Result:
    c = _client(first_timeout=0.05)
    # A real stuck stream: heartbeats plus metadata events, but no output.
    lines = [": heartbeat", 'data: {"type":"response.created"}', ""] * 100

    def gen():
        for line in lines:
            time.sleep(0.001)
            yield line

    on_line = c._start_watchdog()
    try:
        list(_iter_sse_events(gen(), on_line))
    except LLMError as e:
        if "first-token timeout" not in str(e):
            return Result.bad("错误信息不明确", expected="含 first-token timeout", actual=str(e)[:120])
        return Result.ok("心跳/元数据流触发首字节超时")
    return Result.bad("未触发首字节超时", expected="LLMError", actual="无异常")


@case(MODULE, "watchdog_allows_quick_output", "真实文本事件应重置看门狗不被误杀")
def watchdog_allows_quick_output(wd: Path) -> Result:
    c = _client(first_timeout=0.2)
    on_line = c._start_watchdog()
    lines = [
        'data: {"type":"response.created"}',
        'data: {"type":"response.output_text.delta","delta":"ok"}',
    ]

    def gen():
        for line in lines:
            time.sleep(0.1)
            yield line

    try:
        events = list(_iter_sse_events(gen(), on_line))
    except LLMError as e:
        return Result.bad("真实输出被误杀", expected="通过", actual=str(e)[:100])
    if len(events) != 2:
        return Result.bad("事件数不对", expected=2, actual=str(len(events)))
    return Result.ok("文本事件在超时前到达，正常通过")


@case(MODULE, "watchdog_metadata_not_progress", "元数据与推理事件不应重置超时")
def watchdog_metadata_not_progress(wd: Path) -> Result:
    c = _client(first_timeout=0.05)
    on_line = c._start_watchdog()
    try:
        # Metadata and reasoning deltas must not count as visible progress.
        on_line('data: {"type":"response.created"}')
        on_line('data: {"type":"response.reasoning_summary_text.delta","delta":"..."}')
        time.sleep(0.08)
        on_line(": heartbeat")
    except LLMError:
        return Result.ok("元数据/推理未重置看门狗，超时生效")
    return Result.bad("推理被当成进展", expected="LLMError", actual="无异常")


@case(MODULE, "watchdog_disabled", "超时设为 0 时应完全禁用看门狗")
def watchdog_disabled(wd: Path) -> Result:
    c = _client(first_timeout=0)
    on_line = c._start_watchdog()
    time.sleep(0.05)
    on_line(": heartbeat")
    return Result.ok("禁用时不报错")


@case(MODULE, "chat_max_tokens_in_payload", "chat 请求应带 max_tokens")
def chat_max_tokens_in_payload(wd: Path) -> Result:
    c = _client(max_tokens=321)
    c.config.wire_api = "chat"
    captured: dict = {}

    def fake_stream(method, url, json=None, headers=None):
        captured["payload"] = json
        return _FakeStream(_FakeResponse([
            'data: {"choices":[{"delta":{"content":"hi"}}]}',
            "data: [DONE]",
        ]))

    with mock.patch.object(c._client, "stream", side_effect=fake_stream):
        c.chat([{"role": "user", "content": "x"}])
    if captured.get("payload", {}).get("max_tokens") != 321:
        return Result.bad("缺少 max_tokens", expected=321, actual=str(captured.get("payload")))
    return Result.ok("max_tokens=321 已注入")


@case(MODULE, "responses_max_tokens_in_payload", "responses 请求应带 max_output_tokens")
def responses_max_tokens_in_payload(wd: Path) -> Result:
    c = _client(max_tokens=654)
    captured: dict = {}

    def fake_stream(method, url, json=None, headers=None):
        captured["payload"] = json
        return _FakeStream(_FakeResponse([
            'data: {"type":"response.output_text.delta","delta":"ok"}',
            "data: [DONE]",
        ]))

    with mock.patch.object(c._client, "stream", side_effect=fake_stream):
        c.chat([{"role": "user", "content": "x"}])
    if captured.get("payload", {}).get("max_output_tokens") != 654:
        return Result.bad("缺少 max_output_tokens", expected=654, actual=str(captured.get("payload")))
    return Result.ok("max_output_tokens=654 已注入")


@case(MODULE, "no_cap_by_default", "默认不应发送任何上限字段")
def no_cap_by_default(wd: Path) -> Result:
    c = _client()
    captured: dict = {}

    def fake_stream(method, url, json=None, headers=None):
        captured["payload"] = json
        return _FakeStream(_FakeResponse(["data: [DONE]"]))

    with mock.patch.object(c._client, "stream", side_effect=fake_stream):
        c.chat([{"role": "user", "content": "x"}])
    p = captured.get("payload", {})
    if "max_tokens" in p or "max_output_tokens" in p:
        return Result.bad("默认带了上限", expected="无上限字段", actual=str(p))
    return Result.ok("默认不限制输出")
