"""Eval cases: MCP argument validation, circuit breaker, backup failover."""

from __future__ import annotations

import time
from pathlib import Path

from agent.mcp import MCPManager, MCPServerSpec, ServerState
from agent.mcp_validate import validate

from .runner import Result, case

MODULE = "mcp"

SCHEMA = {
    "type": "object",
    "required": ["path"],
    "properties": {
        "path": {"type": "string", "minLength": 1},
        "depth": {"type": "integer", "minimum": 1, "maximum": 5},
        "mode": {"type": "string", "enum": ["fast", "slow"]},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": False,
}


@case(MODULE, "validate_accepts_valid", "合规参数应通过校验")
def validate_accepts_valid(wd: Path) -> Result:
    for args in (
        {"path": "."},
        {"path": "src", "depth": 3},
        {"path": "src", "mode": "fast", "tags": ["a", "b"]},
    ):
        err = validate(args, SCHEMA)
        if err:
            return Result.bad(f"合规参数被拒: {args}", expected="通过", actual=err)
    return Result.ok("3 组合规参数全部通过")


@case(MODULE, "validate_missing_required", "缺必填字段应报错")
def validate_missing_required(wd: Path) -> Result:
    err = validate({}, SCHEMA)
    if not err or "missing required field 'path'" not in err:
        return Result.bad(
            "未检测到缺必填", expected="missing required field 'path'", actual=str(err)
        )
    return Result.ok(err)


@case(MODULE, "validate_wrong_type", "类型错误应报错")
def validate_wrong_type(wd: Path) -> Result:
    cases = {
        "depth 为字符串": ({"path": ".", "depth": "x"}, "expected integer"),
        "path 为数字": ({"path": 1}, "expected string"),
        "tags 为字符串": ({"path": ".", "tags": "a"}, "expected array"),
        "tags 元素为数字": ({"path": ".", "tags": [1]}, "tags[0]"),
    }
    for label, (args, expect) in cases.items():
        err = validate(args, SCHEMA)
        if not err or expect not in err:
            return Result.bad(f"{label} 未被识别", expected=expect, actual=str(err))
    return Result.ok(f"{len(cases)} 种类型错误全部识别")


@case(MODULE, "validate_numeric_bounds", "数值越界应报错")
def validate_numeric_bounds(wd: Path) -> Result:
    low = validate({"path": ".", "depth": 0}, SCHEMA)
    if not low or "below minimum" not in low:
        return Result.bad("低于下限未识别", expected="below minimum", actual=str(low))
    high = validate({"path": ".", "depth": 99}, SCHEMA)
    if not high or "above maximum" not in high:
        return Result.bad("高于上限未识别", expected="above maximum", actual=str(high))
    return Result.ok(f"下限 {low} / 上限 {high}")


@case(MODULE, "validate_enum", "枚举外的值应报错")
def validate_enum(wd: Path) -> Result:
    err = validate({"path": ".", "mode": "turbo"}, SCHEMA)
    if not err or "not in enum" not in err:
        return Result.bad("枚举外值未识别", expected="not in enum", actual=str(err))
    return Result.ok(err)


@case(MODULE, "validate_additional_properties", "多余字段应报错")
def validate_additional_properties(wd: Path) -> Result:
    err = validate({"path": ".", "extra": 1}, SCHEMA)
    if not err or "unexpected field" not in err:
        return Result.bad("多余字段未识别", expected="unexpected field", actual=str(err))
    return Result.ok(err)


@case(MODULE, "validate_string_length", "字符串长度约束应生效")
def validate_string_length(wd: Path) -> Result:
    err = validate({"path": ""}, SCHEMA)
    if not err or "shorter than" not in err:
        return Result.bad("空字符串未识别", expected="shorter than", actual=str(err))
    return Result.ok(err)


@case(MODULE, "validate_nested_ref", "嵌套对象与本地 $ref 应生效")
def validate_nested_ref(wd: Path) -> Result:
    schema = {
        "type": "object",
        "properties": {"item": {"$ref": "#/$defs/Item"}},
        "$defs": {
            "Item": {
                "type": "object",
                "required": ["id"],
                "properties": {"id": {"type": "integer"}},
            }
        },
    }
    if validate({"item": {"id": 1}}, schema) is not None:
        return Result.bad("合规嵌套参数被拒", expected="通过", actual=str(validate({"item": {"id": 1}}, schema)))
    err = validate({"item": {}}, schema)
    if not err or "missing required field 'id'" not in err:
        return Result.bad("$ref 未展开", expected="missing required field 'id'", actual=str(err))
    return Result.ok(f"$ref 展开正常: {err}")


@case(MODULE, "validate_ignores_unknown_keywords", "未知关键字应被忽略而非报错")
def validate_ignores_unknown_keywords(wd: Path) -> Result:
    schema = {
        "type": "object",
        "properties": {"x": {"type": "string", "x-vendor-hint": "anything", "deprecated": True}},
        "x-custom": 123,
    }
    err = validate({"x": "ok"}, schema)
    if err is not None:
        return Result.bad("未知关键字导致误拒", expected="通过", actual=err)
    return Result.ok("未知关键字被忽略")


@case(MODULE, "validate_ref_cycle_safe", "$ref 循环引用不应死循环")
def validate_ref_cycle_safe(wd: Path) -> Result:
    schema = {
        "type": "object",
        "properties": {"a": {"$ref": "#/$defs/A"}},
        "$defs": {"A": {"$ref": "#/$defs/A"}},
    }
    try:
        validate({"a": {}}, schema)
    except RecursionError:
        return Result.bad("遇到循环引用时栈溢出", expected="安全返回", actual="RecursionError")
    return Result.ok("循环引用安全处理")


@case(MODULE, "circuit_opens_at_threshold", "连续失败到阈值应打开熔断器")
def circuit_opens_at_threshold(wd: Path) -> Result:
    state = ServerState(spec=MCPServerSpec(name="s", transport="http", url="http://x"))
    if state.record_failure(3, 1.0) is not False:
        return Result.bad("第 1 次失败就熔断", expected="False", actual="True")
    if state.record_failure(3, 1.0) is not False:
        return Result.bad("第 2 次失败就熔断", expected="False", actual="True")
    if state.record_failure(3, 1.0) is not True:
        return Result.bad("第 3 次失败未熔断", expected="True", actual="False")
    if not state.is_open():
        return Result.bad("熔断器未打开", expected="is_open()=True", actual="False")
    return Result.ok("第 3 次失败时熔断")


@case(MODULE, "circuit_resets_on_success", "成功调用应清零失败计数")
def circuit_resets_on_success(wd: Path) -> Result:
    state = ServerState(spec=MCPServerSpec(name="s", transport="http", url="http://x"))
    state.record_failure(3, 1.0)
    state.record_failure(3, 1.0)
    state.record_success()
    if state.failures != 0:
        return Result.bad("成功后计数未清零", expected="0", actual=str(state.failures))
    if state.record_failure(3, 1.0) is not False:
        return Result.bad("清零后单次失败就熔断", expected="False", actual="True")
    return Result.ok("成功清零后重新计数")


@case(MODULE, "circuit_closes_after_cooldown", "冷却结束后熔断器应关闭")
def circuit_closes_after_cooldown(wd: Path) -> Result:
    state = ServerState(spec=MCPServerSpec(name="s", transport="http", url="http://x"))
    for _ in range(3):
        state.record_failure(3, 0.3)
    if not state.is_open():
        return Result.bad("熔断器未打开", expected="True", actual="False")
    time.sleep(0.4)
    if state.is_open():
        return Result.bad("冷却后仍熔断", expected="False", actual="True")
    return Result.ok("冷却 0.3s 后已关闭")


@case(MODULE, "spec_parses_backup", "backup 字段应被解析")
def spec_parses_backup(wd: Path) -> Result:
    specs = MCPManager._parse(
        [{"name": "a", "url": "http://a", "backup": {"url": "http://b"}}]
    )
    if len(specs) != 1:
        return Result.bad("spec 数量不对", expected="1", actual=str(len(specs)))
    backup = specs[0].backup
    if backup is None or backup.url != "http://b":
        return Result.bad("backup 未解析", expected="url=http://b", actual=str(backup))
    if backup.name != "a-backup":
        return Result.bad("backup 命名不符", expected="a-backup", actual=backup.name)
    return Result.ok(f"backup={backup.name} url={backup.url}")


@case(MODULE, "spec_skips_invalid", "既无 command 也无 url 的配置应被跳过")
def spec_skips_invalid(wd: Path) -> Result:
    specs = MCPManager._parse(
        [
            {"name": "ok", "url": "http://a"},
            {"name": "bad"},
            {"name": "stdio", "command": "cmd", "args": ["x"]},
        ]
    )
    if len(specs) != 2:
        return Result.bad("无效 spec 未被跳过", expected="2", actual=str(len(specs)))
    if {s.name for s in specs} != {"ok", "stdio"}:
        return Result.bad("保留的 spec 不对", expected="ok, stdio", actual=str([s.name for s in specs]))
    return Result.ok("无效配置被跳过，有效配置保留")


@case(MODULE, "spec_detects_transport", "传输类型应正确识别")
def spec_detects_transport(wd: Path) -> Result:
    specs = MCPManager._parse(
        [
            {"name": "h", "url": "http://a"},
            {"name": "s", "command": "cmd"},
        ]
    )
    got = {s.name: s.transport for s in specs}
    if got.get("h") != "http" or got.get("s") != "stdio":
        return Result.bad("传输类型识别错误", expected="h=http, s=stdio", actual=str(got))
    return Result.ok(str(got))


@case(MODULE, "threshold_clamped", "熔断阈值应至少为 1")
def threshold_clamped(wd: Path) -> Result:
    mgr = MCPManager([], failure_threshold=0, cooldown=1)
    if mgr.failure_threshold != 1:
        return Result.bad("阈值未钳制", expected="1", actual=str(mgr.failure_threshold))
    return Result.ok("阈值 0 被钳制为 1")


@case(MODULE, "unreachable_server_is_graceful", "连接失败的服务器应优雅降级而非抛异常")
def unreachable_server_is_graceful(wd: Path) -> Result:
    # Simulate an unreachable server by making _connect raise. This exercises
    # the same start() error path without spawning a process or opening a
    # socket, so the suite leaves no OS resources behind.
    mgr = MCPManager([], failure_threshold=2, cooldown=1)
    mgr._specs = [MCPServerSpec(name="dead", transport="http", url="http://127.0.0.1:9/mcp")]

    def boom(spec):
        raise RuntimeError("simulated connection failure")

    original = mgr._connect
    mgr._connect = boom  # type: ignore[method-assign]
    try:
        schemas = mgr.start()
    except Exception as e:  # noqa: BLE001
        return Result.bad(
            "start() 未吞掉单个服务器的失败",
            expected="返回空列表并继续",
            actual=f"{type(e).__name__}: {e}",
        )
    finally:
        mgr._connect = original  # type: ignore[method-assign]
        mgr.close()
    if schemas:
        return Result.bad("失败服务器仍注册了工具", expected="空列表", actual=str(len(schemas)))
    if mgr._states:
        return Result.bad("失败服务器仍留下状态", expected="无状态", actual=str(list(mgr._states)))
    return Result.ok("失败服务器被跳过，未注册工具、未留状态")
