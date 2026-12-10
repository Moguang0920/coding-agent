"""Eval cases: session logging, user profile, token usage accounting."""

from __future__ import annotations

from pathlib import Path

from agent.llm import _extract_usage
from agent.logger import SessionLogger
from agent.profile import UserProfile

from .runner import Result, case

MODULE = "logging"


# ---------------------------------------------------------------------------
# SessionLogger
# ---------------------------------------------------------------------------


@case(MODULE, "log_creates_file", "启动应创建日志文件并写会话头")
def log_creates_file(wd: Path) -> Result:
    log = SessionLogger(wd, {"Model": "m", "Wire API": "chat"})
    if not log.path.is_file():
        return Result.bad("日志文件未创建", expected="存在", actual="不存在")
    text = log.path.read_text(encoding="utf-8")
    for token in ["Agent session log", "Working dir", "Model", "Wire API"]:
        if token not in text:
            return Result.bad("会话头不完整", expected=f"含 {token}", actual=text[:120])
    log.close()
    return Result.ok(f"日志 {log.path.name} 已创建")


@case(MODULE, "log_records_full_cycle", "任务/工具/回答应完整记录")
def log_records_full_cycle(wd: Path) -> Result:
    log = SessionLogger(wd)
    log.log_task("列出文件")
    log.log_tool_call("list_files", '{"path": "."}')
    log.log_tool_result("a.txt")
    log.log_answer("找到 a.txt")
    log.close()
    text = log.path.read_text(encoding="utf-8")
    required = ["Task 1", "列出文件", "list_files", "a.txt", "Final answer", "找到 a.txt", "Session ended"]
    missing = [t for t in required if t not in text]
    if missing:
        return Result.bad("日志内容不完整", expected=f"含 {required}", actual=f"缺 {missing}")
    return Result.ok("任务、工具调用、结果、回答、结束标记齐全")


@case(MODULE, "log_counts_tasks_and_tools", "结束时应统计任务数与工具调用数")
def log_counts_tasks_and_tools(wd: Path) -> Result:
    log = SessionLogger(wd)
    log.log_task("t1")
    log.log_tool_call("a", "{}")
    log.log_tool_call("b", "{}")
    log.log_task("t2")
    log.log_tool_call("c", "{}")
    log.close()
    text = log.path.read_text(encoding="utf-8")
    if "Tasks: 2" not in text or "Tool calls: 3" not in text:
        return Result.bad("统计数字不对", expected="Tasks: 2 / Tool calls: 3", actual=text[-200:])
    return Result.ok("统计为 2 个任务、3 次工具调用")


@case(MODULE, "log_filters_secrets", "敏感配置项不应写入日志")
def log_filters_secrets(wd: Path) -> Result:
    secret = "sk-super-secret-value-12345"
    log = SessionLogger(
        wd,
        {
            "Model": "m",
            "API Key": secret,
            "access_token": secret,
            "MY_SECRET": secret,
            "password": secret,
            "credential": secret,
        },
    )
    log.close()
    text = log.path.read_text(encoding="utf-8")
    if secret in text:
        return Result.bad("密钥泄露到日志", expected="不含密钥", actual="密钥出现在日志中")
    if "Model" not in text:
        return Result.bad("非敏感项也被过滤了", expected="保留 Model", actual=text[:160])
    return Result.ok("5 类敏感字段全部过滤，非敏感项保留")


@case(MODULE, "log_truncates_long_result", "超长工具结果应截断并标注")
def log_truncates_long_result(wd: Path) -> Result:
    log = SessionLogger(wd)
    log.log_tool_result("x" * 9000)
    log.close()
    text = log.path.read_text(encoding="utf-8")
    if "truncated" not in text:
        return Result.bad("未截断", expected="含 truncated", actual=text[:120])
    if "9000" not in text:
        return Result.bad("未标注原始长度", expected="含 9000", actual=text[-200:])
    return Result.ok("已截断并标注原始长度")


@case(MODULE, "log_fence_survives_backticks", "内容含三反引号时围栏不应破损")
def log_fence_survives_backticks(wd: Path) -> Result:
    log = SessionLogger(wd)
    log.log_tool_result("before ``` inside ``` after")
    log.close()
    text = log.path.read_text(encoding="utf-8")
    if "before" not in text or "after" not in text:
        return Result.bad("内容丢失", expected="保留 before/after", actual=text[:160])
    return Result.ok("围栏自动加长，内容完整")


@case(MODULE, "log_close_is_idempotent", "重复 close 不应重复写结束标记")
def log_close_is_idempotent(wd: Path) -> Result:
    log = SessionLogger(wd)
    log.close()
    log.close()
    text = log.path.read_text(encoding="utf-8")
    count = text.count("Session ended")
    if count != 1:
        return Result.bad("结束标记重复", expected="1 次", actual=f"{count} 次")
    return Result.ok("close 幂等")


# ---------------------------------------------------------------------------
# UserProfile
# ---------------------------------------------------------------------------


@case(MODULE, "profile_extracts_stack", "应从对话识别技术栈")
def profile_extracts_stack(wd: Path) -> Result:
    p = UserProfile(wd)
    p.observe(
        [
            {"role": "user", "content": "用 Python 写 pytest 测试"},
            {"role": "assistant", "content": "好的"},
        ]
    )
    if "Python" not in p.data["stack"]:
        return Result.bad("未识别 Python", expected="stack 含 Python", actual=str(p.data["stack"]))
    return Result.ok(f"stack={p.data['stack']}")


@case(MODULE, "profile_extracts_tasks", "应识别任务类型")
def profile_extracts_tasks(wd: Path) -> Result:
    p = UserProfile(wd)
    p.observe([{"role": "user", "content": "帮我修复这个报错，然后重构一下"}])
    tasks = p.data["tasks"]
    if "调试排错" not in tasks or "重构优化" not in tasks:
        return Result.bad("任务类型识别不全", expected="含调试排错和重构优化", actual=str(tasks))
    return Result.ok(f"tasks={tasks}")


@case(MODULE, "profile_detects_language", "应识别对话语言")
def profile_detects_language(wd: Path) -> Result:
    p = UserProfile(wd)
    p.observe([{"role": "user", "content": "帮我看看这段代码为什么跑不起来，麻烦详细一点说明"}])
    if "中文" not in p.data["languages"]:
        return Result.bad("未识别中文", expected="含中文", actual=str(p.data["languages"]))
    return Result.ok(f"languages={p.data['languages']}")


@case(MODULE, "profile_persists", "画像应持久化并可重新加载")
def profile_persists(wd: Path) -> Result:
    p = UserProfile(wd)
    p.observe([{"role": "user", "content": "用 Python 和 Docker 部署"}])
    reloaded = UserProfile(wd)
    if "Python" not in reloaded.data["stack"]:
        return Result.bad("重载后丢失技术栈", expected="含 Python", actual=str(reloaded.data["stack"]))
    if "Docker/运维" not in reloaded.data["stack"]:
        return Result.bad("重载后丢失 Docker", expected="含 Docker/运维", actual=str(reloaded.data["stack"]))
    return Result.ok("跨实例持久化正常")


@case(MODULE, "profile_injects_prompt", "画像应注入系统提示词")
def profile_injects_prompt(wd: Path) -> Result:
    p = UserProfile(wd)
    p.observe([{"role": "user", "content": "用 Python 写测试"}])
    prompt = p.augment_prompt("BASE")
    if "User profile" not in prompt or "Python" not in prompt:
        return Result.bad("未注入", expected="含 User profile 和 Python", actual=prompt[:160])
    if not prompt.startswith("BASE"):
        return Result.bad("破坏了原有提示词", expected="以 BASE 开头", actual=prompt[:60])
    return Result.ok("画像追加在原提示词之后")


@case(MODULE, "profile_disabled", "关闭画像时应完全不注入")
def profile_disabled(wd: Path) -> Result:
    p = UserProfile(wd, enabled=False)
    p.observe([{"role": "user", "content": "用 Python 写测试"}])
    if p.augment_prompt("BASE") != "BASE":
        return Result.bad("关闭后仍注入", expected="原样返回 BASE", actual=p.augment_prompt("BASE")[:120])
    if p.path.exists():
        return Result.bad("关闭后仍写文件", expected="不写文件", actual="文件存在")
    return Result.ok("关闭时不注入也不落盘")


@case(MODULE, "profile_ignores_non_user", "只应统计用户消息")
def profile_ignores_non_user(wd: Path) -> Result:
    p = UserProfile(wd)
    p.observe(
        [
            {"role": "assistant", "content": "我用 Python 和 Docker 帮你处理"},
            {"role": "system", "content": "system prompt with React"},
        ]
    )
    if p.data["stack"]:
        return Result.bad("把助手/系统消息算进去了", expected="空", actual=str(p.data["stack"]))
    if p.data["interactions"] != 0:
        return Result.bad("交互计数不对", expected="0", actual=str(p.data["interactions"]))
    return Result.ok("仅统计用户消息")


@case(MODULE, "profile_no_raw_text_stored", "画像不应原样存储用户文本")
def profile_no_raw_text_stored(wd: Path) -> Result:
    marker = "UNIQUE_MARKER_TEXT_98765"
    p = UserProfile(wd)
    p.observe([{"role": "user", "content": f"帮我用 Python 修复 {marker} 的问题"}])
    text = p.path.read_text(encoding="utf-8")
    if marker in text:
        return Result.bad("画像原样存储了用户文本", expected="不含原文标记", actual="标记出现在文件中")
    return Result.ok("只存分类标签，不存原文")


# ---------------------------------------------------------------------------
# Token usage
# ---------------------------------------------------------------------------


@case(MODULE, "usage_chat_format", "Chat Completions 的 usage 字段应被解析")
def usage_chat_format(wd: Path) -> Result:
    got = _extract_usage({"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
    want = {"prompt": 10, "completion": 5, "total": 15}
    if got != want:
        return Result.bad("解析结果不对", expected=str(want), actual=str(got))
    return Result.ok(str(got))


@case(MODULE, "usage_responses_format", "Responses API 的 usage 字段应被解析")
def usage_responses_format(wd: Path) -> Result:
    got = _extract_usage({"input_tokens": 7, "output_tokens": 3})
    want = {"prompt": 7, "completion": 3, "total": 10}
    if got != want:
        return Result.bad("解析结果不对", expected=str(want), actual=str(got))
    return Result.ok(f"total 自动求和: {got}")


@case(MODULE, "usage_nested_tokens", "嵌套的 tokens 对象应被解析")
def usage_nested_tokens(wd: Path) -> Result:
    got = _extract_usage(
        {"input_tokens": {"total_tokens": 4}, "output_tokens": {"total_tokens": 2}}
    )
    want = {"prompt": 4, "completion": 2, "total": 6}
    if got != want:
        return Result.bad("嵌套结构解析不对", expected=str(want), actual=str(got))
    return Result.ok(str(got))


@case(MODULE, "usage_missing_returns_none", "无 usage 时应返回 None 而非报错")
def usage_missing_returns_none(wd: Path) -> Result:
    for raw in (None, {}, {"foo": "bar"}, {"prompt_tokens": None}, "not a dict"):
        got = _extract_usage(raw)
        if got is not None:
            return Result.bad(f"无 usage 时返回了值: {raw}", expected="None", actual=str(got))
    return Result.ok("5 种无 usage 情况均返回 None")


@case(MODULE, "usage_total_fallback", "缺 total 时应自动求和")
def usage_total_fallback(wd: Path) -> Result:
    got = _extract_usage({"prompt_tokens": 100, "completion_tokens": 50})
    if got is None or got["total"] != 150:
        return Result.bad("total 未自动求和", expected="150", actual=str(got))
    return Result.ok("total = prompt + completion")
