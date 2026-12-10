"""Eval cases: session branching, snapshot/rollback, nested branches, atomic stack."""

from __future__ import annotations

import json
from pathlib import Path

from agent.session import SessionManager, SessionStateError

from .runner import Result, case

MODULE = "session"

BASE = [{"role": "system", "content": "sys"}, {"role": "user", "content": "u0"}]


def _seed(wd: Path) -> None:
    """Minimal workspace. Kept tiny on purpose: every back_up copies the whole
    tree, so extra files multiply runtime across the session cases."""
    (wd / "app.py").write_text("v0", encoding="utf-8")
    (wd / ".agent").mkdir(exist_ok=True)
    (wd / ".agent" / "memory.md").write_text("M0", encoding="utf-8")


@case(MODULE, "backup_creates_snapshot", "/back_up 应创建文件快照与基线上下文")
def backup_creates_snapshot(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    bid = sm.back_up(BASE)
    bdir = sm.branch_dir(bid)
    checks = {
        "快照含 app.py": (bdir / "snapshot" / "app.py").is_file(),
        "基线含 context.json": (bdir / "baseline" / "context.json").is_file(),
        "基线含 context.md": (bdir / "baseline" / "context.md").is_file(),
        "分支含 memory.md": (bdir / "memory.md").is_file(),
        "meta.json 存在": (bdir / "meta.json").is_file(),
        "已激活": sm.is_active,
    }
    failed = [k for k, ok in checks.items() if not ok]
    if failed:
        return Result.bad("快照结构不完整", expected="全部存在", actual=f"缺 {failed}")
    if (bdir / "snapshot" / "app.py").read_text() != "v0":
        return Result.bad("快照内容不对", expected="v0", actual="其他")
    return Result.ok(f"分支 {bid} 结构完整")


@case(MODULE, "baseline_not_in_snapshot", "基线上下文不应污染快照目录")
def baseline_not_in_snapshot(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    bid = sm.back_up(BASE)
    snap = sm.branch_dir(bid) / "snapshot"
    leaked = [p.name for p in snap.glob("context.*")]
    if leaked:
        return Result.bad(
            "基线上下文出现在快照里，回滚会污染工作区",
            expected="snapshot 下无 context.*",
            actual=str(leaked),
        )
    if not (sm.branch_dir(bid) / "baseline" / "context.json").is_file():
        return Result.bad("基线目录缺失", expected="baseline/context.json", actual="不存在")
    return Result.ok("基线独立存放，未污染快照")


@case(MODULE, "rollback_restores_files", "丢弃分支应恢复文件")
def rollback_restores_files(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    sm.back_up(BASE)
    (wd / "app.py").write_text("v1", encoding="utf-8")
    (wd / "new.txt").write_text("created", encoding="utf-8")
    sm.end_session(save=False, messages=[])
    if (wd / "app.py").read_text() != "v0":
        return Result.bad("文件未恢复", expected="v0", actual=(wd / "app.py").read_text())
    if (wd / "new.txt").exists():
        return Result.bad("分支期间新建的文件未删除", expected="不存在", actual="存在")
    return Result.ok("文件恢复且新增文件已删除")


@case(MODULE, "rollback_restores_context", "丢弃分支应恢复对话上下文")
def rollback_restores_context(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    sm.back_up(BASE)
    branch = BASE + [{"role": "assistant", "content": "branch work"}]
    sm.persist_context(branch)
    restored = sm.end_session(save=False, messages=branch)
    if restored != BASE:
        return Result.bad("上下文未回滚", expected=str(BASE), actual=str(restored))
    return Result.ok("上下文回到 back_up 时刻")


@case(MODULE, "rollback_preserves_user_context_file", "用户自己的 context.json 不应被覆盖")
def rollback_preserves_user_context_file(wd: Path) -> Result:
    _seed(wd)
    (wd / "context.json").write_text("USER_DATA", encoding="utf-8")
    sm = SessionManager(wd)
    sm.back_up(BASE)
    (wd / "app.py").write_text("v1", encoding="utf-8")
    sm.end_session(save=False, messages=[])
    if (wd / "context.json").read_text() != "USER_DATA":
        return Result.bad(
            "用户文件被覆盖", expected="USER_DATA", actual=(wd / "context.json").read_text()
        )
    if (wd / "context.md").exists():
        return Result.bad("凭空生成了 context.md", expected="不存在", actual="存在")
    return Result.ok("用户同名文件完好，无多余文件")


@case(MODULE, "rollback_clean_workdir", "干净工作区回滚后不应多出文件")
def rollback_clean_workdir(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    sm.back_up(BASE)
    (wd / "app.py").write_text("v1", encoding="utf-8")
    sm.end_session(save=False, messages=[])
    stray = [p.name for p in wd.glob("context.*")]
    if stray:
        return Result.bad("回滚产生了多余文件", expected="无 context.*", actual=str(stray))
    return Result.ok("工作区干净")


@case(MODULE, "save_promotes_memory", "保存分支应把记忆写回主线")
def save_promotes_memory(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    bid = sm.back_up(BASE)
    sm.branch_memory_path(bid).write_text("M1", encoding="utf-8")
    kept = BASE + [{"role": "assistant", "content": "kept"}]
    result = sm.end_session(save=True, messages=kept)
    if result != kept:
        return Result.bad("保存后对话未保留", expected=str(kept), actual=str(result))
    if (wd / ".agent" / "memory.md").read_text() != "M1":
        return Result.bad(
            "记忆未写回主线", expected="M1", actual=(wd / ".agent" / "memory.md").read_text()
        )
    return Result.ok("记忆写回主线且对话保留")


@case(MODULE, "save_keeps_file_changes", "保存分支应保留文件改动")
def save_keeps_file_changes(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    sm.back_up(BASE)
    (wd / "app.py").write_text("v1", encoding="utf-8")
    sm.end_session(save=True, messages=BASE)
    if (wd / "app.py").read_text() != "v1":
        return Result.bad("保存后文件被还原", expected="v1", actual=(wd / "app.py").read_text())
    return Result.ok("文件改动被采纳")


@case(MODULE, "nested_inherits_state", "嵌套分支应继承父分支状态")
def nested_inherits_state(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    a = sm.back_up(BASE)
    (wd / "app.py").write_text("v1", encoding="utf-8")
    sm.branch_memory_path(a).write_text("M1", encoding="utf-8")
    msgs = BASE + [{"role": "assistant", "content": "a1"}]
    b = sm.back_up(msgs)
    checks = {
        "深度为 2": sm.depth == 2,
        "当前分支是 b": sm.active_id == b,
        "父级是 a": sm.parent_id(b) == a,
        "继承父记忆 M1": sm.branch_memory_path(b).read_text() == "M1",
        "继承父文件 v1": (sm.branch_dir(b) / "snapshot" / "app.py").read_text() == "v1",
    }
    failed = [k for k, ok in checks.items() if not ok]
    if failed:
        return Result.bad("继承不完整", expected="全部满足", actual=f"失败: {failed}")
    return Result.ok(f"嵌套 {a} -> {b} 继承正确")


@case(MODULE, "nested_save_to_parent", "子分支保存应写回父分支")
def nested_save_to_parent(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    a = sm.back_up(BASE)
    b = sm.back_up(BASE)
    sm.branch_memory_path(b).write_text("M2", encoding="utf-8")
    sm.end_session(save=True, messages=BASE)
    if sm.active_id != a or sm.depth != 1:
        return Result.bad("弹栈后未回到父分支", expected="父分支 a, 深度 1", actual=f"{sm.active_id}, {sm.depth}")
    if sm.branch_memory_path(a).read_text() != "M2":
        return Result.bad(
            "记忆未写回父分支", expected="M2", actual=sm.branch_memory_path(a).read_text()
        )
    return Result.ok("子分支记忆上交父分支")


@case(MODULE, "nested_discard_keeps_parent", "子分支丢弃应保留父分支")
def nested_discard_keeps_parent(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    a = sm.back_up(BASE)
    (wd / "app.py").write_text("vA", encoding="utf-8")
    msgs_a = BASE + [{"role": "assistant", "content": "A"}]
    sm.back_up(msgs_a)
    (wd / "app.py").write_text("vB", encoding="utf-8")
    (wd / "tmp.txt").write_text("t", encoding="utf-8")
    restored = sm.end_session(save=False, messages=[])
    if restored != msgs_a:
        return Result.bad("未回滚到父分支上下文", expected=str(msgs_a), actual=str(restored))
    if sm.active_id != a:
        return Result.bad("父分支未保持激活", expected=a, actual=str(sm.active_id))
    if (wd / "app.py").read_text() != "vA":
        return Result.bad("父分支文件被破坏", expected="vA", actual=(wd / "app.py").read_text())
    if (wd / "tmp.txt").exists():
        return Result.bad("子分支文件残留", expected="不存在", actual="存在")
    return Result.ok("父分支完好，只回滚子分支")


@case(MODULE, "stack_atomic_write", "分支栈应原子写并保留上一状态备份")
def stack_atomic_write(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    session_dir = wd / ".agent" / "session"

    # First back_up has no previous state, so no backup is expected yet.
    first = sm.back_up(BASE)
    if (session_dir / "current.json.bak").exists():
        return Result.bad("首次建栈就产生了备份", expected="无备份", actual="备份存在")

    # A second push has a previous state to preserve.
    second = sm.back_up(BASE)
    backup = session_dir / "current.json.bak"
    if not backup.is_file():
        return Result.bad("第二次压栈未保留备份", expected="current.json.bak", actual="不存在")
    saved = json.loads(backup.read_text(encoding="utf-8")).get("stack")
    if saved != [first]:
        return Result.bad("备份内容不是上一状态", expected=f"[{first}]", actual=str(saved))
    leftovers = list(session_dir.glob("current.json.tmp-*"))
    if leftovers:
        return Result.bad("临时文件未清理", expected="无 tmp 残留", actual=str(leftovers))
    if sm.active_id != second:
        return Result.bad("当前分支不对", expected=second, actual=str(sm.active_id))
    return Result.ok("备份为上一状态，无临时残留")


@case(MODULE, "stack_corrupt_raises", "栈文件损坏应抛错而非静默丢失")
def stack_corrupt_raises(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    sm.back_up(BASE)
    (wd / ".agent" / "session" / "current.json").write_text("{broken", encoding="utf-8")
    try:
        _ = sm.active_id
    except SessionStateError as e:
        if "Refusing to continue" not in str(e):
            return Result.bad("错误信息不明确", expected="含 Refusing to continue", actual=str(e)[:120])
        return Result.ok(str(e)[:100])
    return Result.bad("损坏时静默返回空栈", expected="SessionStateError", actual="未抛异常")


@case(MODULE, "stack_invalid_shape_raises", "非法结构的栈文件应抛错")
def stack_invalid_shape_raises(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    cur = wd / ".agent" / "session" / "current.json"
    cur.parent.mkdir(parents=True, exist_ok=True)
    cur.write_text(json.dumps([]), encoding="utf-8")
    try:
        _ = sm.depth
    except SessionStateError:
        return Result.ok("数组结构被拒绝")
    return Result.bad("非法结构未报错", expected="SessionStateError", actual="未抛异常")


@case(MODULE, "stack_missing_is_empty", "栈文件不存在应视为空栈")
def stack_missing_is_empty(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    if sm.active_id is not None or sm.is_active or sm.depth != 0:
        return Result.bad("无栈文件时状态不对", expected="None/False/0", actual=f"{sm.active_id}/{sm.is_active}/{sm.depth}")
    return Result.ok("无栈文件 = 空栈")


@case(MODULE, "stack_legacy_format", "旧格式 {active: id} 应仍可读")
def stack_legacy_format(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    cur = wd / ".agent" / "session" / "current.json"
    cur.parent.mkdir(parents=True, exist_ok=True)
    cur.write_text(json.dumps({"active": "legacy-id"}), encoding="utf-8")
    if sm.active_id != "legacy-id" or sm.depth != 1:
        return Result.bad("旧格式未识别", expected="legacy-id, 深度 1", actual=f"{sm.active_id}, {sm.depth}")
    return Result.ok("旧格式兼容")


@case(MODULE, "snapshot_excludes_noise", "快照应排除噪声文件与运行时目录")
def snapshot_excludes_noise(wd: Path) -> Result:
    _seed(wd)
    (wd / "__pycache__").mkdir()
    (wd / "__pycache__" / "x.pyc").write_text("c", encoding="utf-8")
    (wd / ".agent" / "logs").mkdir()
    (wd / ".agent" / "logs" / "l.md").write_text("log", encoding="utf-8")
    (wd / ".agent" / "profile.md").write_text("p", encoding="utf-8")
    sm = SessionManager(wd)
    bid = sm.back_up(BASE)
    snap = sm.branch_dir(bid) / "snapshot"
    leaked = []
    if (snap / "__pycache__").exists():
        leaked.append("__pycache__")
    if (snap / ".agent" / "logs").exists():
        leaked.append(".agent/logs")
    if (snap / ".agent" / "profile.md").exists():
        leaked.append(".agent/profile.md")
    if leaked:
        return Result.bad("噪声/运行时目录进了快照", expected="全部排除", actual=str(leaked))
    return Result.ok("噪声与日志、画像目录均被排除")


@case(MODULE, "rollback_preserves_logs", "回滚不应删除运行日志")
def rollback_preserves_logs(wd: Path) -> Result:
    _seed(wd)
    logs = wd / ".agent" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "session-1.md").write_text("audit", encoding="utf-8")
    sm = SessionManager(wd)
    sm.back_up(BASE)
    (wd / "app.py").write_text("v1", encoding="utf-8")
    sm.end_session(save=False, messages=[])
    if not (logs / "session-1.md").is_file():
        return Result.bad("审计日志被回滚删除", expected="保留", actual="已删除")
    return Result.ok("审计日志完好")


@case(MODULE, "end_without_branch_raises", "无分支时 end_session 应报错")
def end_without_branch_raises(wd: Path) -> Result:
    _seed(wd)
    sm = SessionManager(wd)
    try:
        sm.end_session(save=False, messages=[])
    except RuntimeError as e:
        if "No active branch" not in str(e):
            return Result.bad("错误信息不对", expected="含 No active branch", actual=str(e))
        return Result.ok(str(e))
    return Result.bad("无分支时未报错", expected="RuntimeError", actual="未抛异常")
