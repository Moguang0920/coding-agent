"""Interactive eval runner.

Usage:
    python -m evals.run                    # interactive menu
    python -m evals.run --all              # run everything, non-interactive
    python -m evals.run --module guard     # run one module
    python -m evals.run --case guard/path_blocks_parent_escape
    python -m evals.run --list             # list all cases
"""

from __future__ import annotations

import argparse
import gc
import sys
from pathlib import Path

# Allow running as `python evals/run.py` as well as `python -m evals.run`.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evals.runner import (  # noqa: E402
    ERROR,
    FAIL,
    PASS,
    Case,
    Result,
    cases_for,
    find_case,
    modules,
    run_case,
)

# Importing the case modules populates the registry.
import evals.cases_eval_infra  # noqa: E402,F401
import evals.cases_guard  # noqa: E402,F401
import evals.cases_llm  # noqa: E402,F401
import evals.cases_logging  # noqa: E402,F401
import evals.cases_mcp  # noqa: E402,F401
import evals.cases_session  # noqa: E402,F401
import evals.cases_workspace  # noqa: E402,F401

GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
CYAN = "\033[36m"
DIM = "\033[2m"
RESET = "\033[0m"


def color(text: str, code: str) -> str:
    if not sys.stdout.isatty():
        return text
    return f"{code}{text}{RESET}"


def status_label(result: Result) -> str:
    if result.skipped:
        return color("SKIP", YELLOW)
    return color(PASS, GREEN) if result.passed else color(FAIL, RED)


def print_result(c: Case, result: Result, elapsed: float, verbose: bool) -> None:
    print(f"  {status_label(result)}  {c.id}  {color(f'{elapsed*1000:.0f}ms', DIM)}")
    if verbose or not result.passed:
        if result.detail:
            print(f"        {result.detail}")
        if not result.passed:
            if result.expected:
                print(f"        {color('预期:', CYAN)} {result.expected}")
            if result.actual:
                print(f"        {color('实际:', YELLOW)} {result.actual}")


def run_all(selected: list[Case], verbose: bool = False) -> int:
    if not selected:
        print(color("没有匹配的用例。", YELLOW))
        return 0

    passed = failed = skipped = 0
    failures: list[tuple[Case, Result]] = []
    current_module = None

    for c in selected:
        if c.module != current_module:
            current_module = c.module
            print(f"\n{color(f'== {current_module} ==', CYAN)}")
        result, elapsed = run_case(c)
        print_result(c, result, elapsed, verbose)
        sys.stdout.flush()
        if result.skipped:
            skipped += 1
        elif result.passed:
            passed += 1
        else:
            failed += 1
            failures.append((c, result))

    total = passed + failed + skipped
    print(f"\n{color('—— 汇总 ——', DIM)}")
    print(
        f"  共 {total} 条：{color(f'{passed} 通过', GREEN)}"
        f"  {color(f'{failed} 失败', RED) if failed else color('0 失败', DIM)}"
        f"  {color(f'{skipped} 跳过', YELLOW) if skipped else ''}"
    )
    if failures:
        print(f"\n{color('失败用例：', RED)}")
        for c, r in failures:
            print(f"  - {c.id}: {r.detail}")
            if r.expected:
                print(f"      预期 {r.expected}")
            if r.actual:
                print(f"      实际 {r.actual}")
    return 1 if failed else 0


def list_cases(only_module: str | None = None) -> None:
    for module in modules():
        if only_module and module != only_module:
            continue
        group = cases_for(module)
        print(f"\n{color(f'== {module} ({len(group)}) ==', CYAN)}")
        for c in group:
            print(f"  {c.id:<48} {color(c.description, DIM)}")


def show_case(c: Case) -> None:
    print(f"\n{color(c.id, CYAN)}")
    print(f"  模块: {c.module}")
    print(f"  说明: {c.description}")
    print(f"  函数: {c.func.__name__}")
    print(f"\n{color('—— 运行 ——', DIM)}")
    result, elapsed = run_case(c)
    print_result(c, result, elapsed, verbose=True)


def interactive() -> int:
    print(color("coding-agent 评测集", CYAN))
    print(color("输入编号或命令，回车确认。输入 q 退出。\n", DIM))

    while True:
        mods = modules()
        print(color("模块：", CYAN))
        for i, m in enumerate(mods, 1):
            print(f"  {i}) {m}  ({len(cases_for(m))} 条)")
        print(f"  a) 全部运行 ({len(cases_for())} 条)")
        print("  l) 列出所有用例")
        print("  v) 切换详细模式")
        print("  q) 退出")

        try:
            choice = input("\n选择 > ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0

        if choice in ("q", "quit", "exit"):
            return 0
        if choice == "l":
            list_cases()
            continue
        if choice == "a":
            code = run_all(cases_for())
            print()
            continue
        if choice == "v":
            verbose = not verbose
            print(f"详细模式：{'开' if verbose else '关'}")
            continue
        if choice.isdigit() and 1 <= int(choice) <= len(mods):
            module = mods[int(choice) - 1]
            group = cases_for(module)
            print(f"\n{color(f'== {module} ==', CYAN)}")
            for i, c in enumerate(group, 1):
                print(f"  {i}) {c.name:<40} {color(c.description, DIM)}")
            print("  0) 运行全部")
            try:
                sub = input("\n选择用例 > ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                continue
            if sub == "0":
                run_all(group)
            elif sub.isdigit() and 1 <= int(sub) <= len(group):
                show_case(group[int(sub) - 1])
            elif sub:
                print(color("无效选择。", YELLOW))
            print()
            continue
        if choice:
            # allow typing a case id directly
            found = find_case(choice)
            if found:
                show_case(found)
            else:
                print(color("无效选择。", YELLOW))
        print()


verbose = False


def main() -> int:
    parser = argparse.ArgumentParser(description="coding-agent 评测集")
    parser.add_argument("--all", action="store_true", help="运行全部用例")
    parser.add_argument("--module", help="只运行指定模块")
    parser.add_argument("--case", help="只运行指定用例（id 或名称）")
    parser.add_argument("--list", action="store_true", help="列出所有用例")
    parser.add_argument("-v", "--verbose", action="store_true", help="显示通过用例的详情")
    parser.add_argument("--out", help="把结果写入文件（避免长输出被管道截断）")
    args = parser.parse_args()

    if args.list:
        list_cases(args.module)
        return 0
    if args.case:
        found = find_case(args.case)
        if not found:
            print(color(f"找不到用例: {args.case}", RED))
            return 2
        return run_all([found], args.verbose)
    if args.module:
        if args.module not in modules():
            print(color(f"未知模块: {args.module}（可选: {', '.join(modules())}）", RED))
            return 2
        return run_all(cases_for(args.module), args.verbose)
    if args.all:
        print(color("提示：全量约需 60 秒（session 模块的文件快照较慢）。", DIM))
        print(color("      若在受限终端被中断，请改用 --module 分模块运行。", DIM))
        return run_all(cases_for(), args.verbose)

    global verbose
    verbose = args.verbose
    return interactive()


if __name__ == "__main__":
    raise SystemExit(main())
