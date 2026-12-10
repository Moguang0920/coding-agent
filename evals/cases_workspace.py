"""Eval cases: local workspace discovery for the CLI startup picker."""

from __future__ import annotations

import builtins
import os
from pathlib import Path

from agent.workspace import (
    PROJECT_MARKERS,
    discover_workspaces,
    list_workspaces,
    pick_workspace_interactive,
)

from .runner import Result, case

MODULE = "workspace"


def _make_project(base: Path, name: str, marker: str = ".git") -> Path:
    d = base / name
    d.mkdir(parents=True, exist_ok=True)
    (d / marker).touch()
    (d / "app.py").write_text("print('hi')", encoding="utf-8")
    return d


@case(MODULE, "discovers_root_and_children", "应发现根目录与带项目标记的子目录")
def discovers_root_and_children(wd: Path) -> Result:
    (wd / "pyproject.toml").touch()
    a = _make_project(wd, "proj-a")
    b = _make_project(wd, "proj-b", marker="package.json")
    found = discover_workspaces([wd])
    for expected in (wd.resolve(), a.resolve(), b.resolve()):
        if expected not in found:
            return Result.bad("候选目录缺失", expected=str(expected), actual=str(found))
    return Result.ok(f"发现 {len(found)} 个候选工作空间")


@case(MODULE, "skips_non_project_dirs", "无项目标记的普通目录应被跳过")
def skips_non_project_dirs(wd: Path) -> Result:
    (wd / "pyproject.toml").touch()
    plain = wd / "plain"
    plain.mkdir()
    (plain / "notes.txt").write_text("x", encoding="utf-8")
    found = discover_workspaces([wd])
    if plain.resolve() in found:
        return Result.bad("普通目录被误判为工作空间", expected="跳过", actual="包含 plain")
    return Result.ok("普通目录未被列入")


@case(MODULE, "dedups_and_limits", "重复根应去重且结果受上限约束")
def dedups_and_limits(wd: Path) -> Result:
    for i in range(6):
        _make_project(wd, f"p{i}")
    found = discover_workspaces([wd, wd, wd], max_results=3)
    if len(found) != 3:
        return Result.bad("结果数超过上限", expected=3, actual=str(len(found)))
    if len(set(found)) != len(found):
        return Result.bad("结果未去重", expected="无重复", actual=str(found))
    return Result.ok("去生效且上限为 3")


@case(MODULE, "ignores_missing_roots", "不存在的搜索根应被忽略而非报错")
def ignores_missing_roots(wd: Path) -> Result:
    found = discover_workspaces([wd / "does-not-exist"])
    if found:
        return Result.bad("不存在的根产生了候选", expected="空列表", actual=str(found))
    return Result.ok("缺失根被安全忽略")


@case(MODULE, "configured_roots_from_env", "环境变量应覆盖默认搜索根")
def configured_roots_from_env(wd: Path) -> Result:
    custom = wd / "custom"
    _make_project(custom, "inner")
    key = "AGENT_WORKSPACE_ROOTS"
    old = os.environ.get(key)
    os.environ[key] = str(custom)
    try:
        found = list_workspaces(wd)
    finally:
        if old is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old
    if not any(p.name == "inner" for p in found):
        return Result.bad("自定义根未生效", expected="含 inner", actual=str(found))
    return Result.ok("AGENT_WORKSPACE_ROOTS 生效")


@case(MODULE, "picker_declines_on_empty_input", "空输入应保持当前工作空间")
def picker_declines_on_empty_input(wd: Path) -> Result:
    answers = iter([""])
    original = builtins.input
    builtins.input = lambda _prompt: next(answers)
    try:
        chosen = pick_workspace_interactive([wd])
    finally:
        builtins.input = original
    if chosen is not None:
        return Result.bad("空输入却返回了目录", expected="None", actual=str(chosen))
    return Result.ok("空输入返回 None")


@case(MODULE, "picker_accepts_index", "数字选择应返回对应目录")
def picker_accepts_index(wd: Path) -> Result:
    targets = [wd / "a", wd / "b"]
    for t in targets:
        t.mkdir(exist_ok=True)
    answers = iter(["2"])
    original = builtins.input
    builtins.input = lambda _prompt: next(answers)
    try:
        chosen = pick_workspace_interactive(targets)
    finally:
        builtins.input = original
    if chosen != targets[1].resolve():
        return Result.bad("选择了错误目录", expected=str(targets[1]), actual=str(chosen))
    return Result.ok("编号 2 返回第二个目录")


@case(MODULE, "markers_are_reasonable", "项目标记应包含常见生态")
def markers_are_reasonable(wd: Path) -> Result:
    for marker in (".git", "pyproject.toml", "package.json", "requirements.txt"):
        if marker not in PROJECT_MARKERS:
            return Result.bad("标记不全", expected=f"含 {marker}", actual=str(PROJECT_MARKERS))
    return Result.ok(f"{len(PROJECT_MARKERS)} 个项目标记")
