"""Minimal eval framework: register cases, run them in isolation, report.

A case is a function decorated with ``@case``. It receives a fresh temporary
workspace and returns a :class:`Result`. Cases never touch the real project
directory, so running the suite is always safe.
"""

from __future__ import annotations

import gc
import shutil
import tempfile
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

PASS = "PASS"
FAIL = "FAIL"
ERROR = "ERROR"


@dataclass
class Result:
    """Outcome of one eval case."""

    passed: bool
    detail: str = ""
    expected: str = ""
    actual: str = ""
    skipped: bool = False
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def ok(cls, detail: str = "", skipped: bool = False, **data: Any) -> "Result":
        return cls(passed=True, detail=detail, skipped=skipped, data=data)

    @classmethod
    def skip(cls, detail: str = "") -> "Result":
        return cls(passed=True, detail=detail, skipped=True)

    @classmethod
    def bad(cls, detail: str, expected: str = "", actual: str = "") -> "Result":
        return cls(passed=False, detail=detail, expected=expected, actual=actual)


@dataclass
class Case:
    name: str
    module: str
    description: str
    func: Callable[[Path], Result]

    @property
    def id(self) -> str:
        return f"{self.module}/{self.name}"


REGISTRY: list[Case] = []


def case(module: str, name: str, description: str = "") -> Callable:
    """Register an eval case.

    The decorated function must accept a ``Path`` (an empty temp workspace) and
    return a :class:`Result`.
    """

    def decorator(func: Callable[[Path], Result]) -> Callable[[Path], Result]:
        REGISTRY.append(
            Case(name=name, module=module, description=description, func=func)
        )
        return func

    return decorator


def _cleanup(workdir: Path) -> None:
    """Remove a workspace. Best-effort: cleanup must never break a run."""
    try:
        shutil.rmtree(workdir, ignore_errors=True)
        if not workdir.exists():
            return
        # Retry briefly on Windows handle lag, then give up quietly.
        for delay in (0.02, 0.05, 0.1):
            time.sleep(delay)
            shutil.rmtree(workdir, ignore_errors=True)
            if not workdir.exists():
                return
    except Exception:  # noqa: BLE001 - cleanup failures must not abort the suite
        pass


_WORKSPACE_ROOT: Path | None = None


def _workspace_root() -> Path:
    """One shared root for all case workspaces, created lazily."""
    global _WORKSPACE_ROOT
    if _WORKSPACE_ROOT is None or not _WORKSPACE_ROOT.exists():
        _WORKSPACE_ROOT = Path(tempfile.mkdtemp(prefix="eval-suite-"))
    return _WORKSPACE_ROOT


def run_case(c: Case) -> tuple[Result, float]:
    """Run one case in a throwaway workspace; never raises."""
    # Reuse one root and recreate a subdirectory per case. Creating dozens of
    # separate temp roots exhausts handles on Windows and crashes long runs.
    try:
        workdir = _workspace_root() / f"{c.module}-{c.name}"
        if workdir.exists():
            shutil.rmtree(workdir, ignore_errors=True)
        workdir.mkdir(parents=True, exist_ok=True)
    except OSError:
        workdir = Path(tempfile.mkdtemp(prefix=f"eval-{c.module}-"))

    started = time.perf_counter()
    try:
        result = c.func(workdir)
        if not isinstance(result, Result):
            return (
                Result.bad(
                    "case did not return a Result",
                    expected="Result instance",
                    actual=type(result).__name__,
                ),
                time.perf_counter() - started,
            )
        return result, time.perf_counter() - started
    except Exception as e:  # noqa: BLE001 - a crashing case is an ERROR, not a FAIL
        return (
            Result(
                passed=False,
                detail=f"{type(e).__name__}: {e}",
                expected="no exception",
                actual="".join(traceback.format_exception_only(type(e), e)).strip(),
            ),
            time.perf_counter() - started,
        )
    finally:
        _cleanup(workdir)


def modules() -> list[str]:
    seen: list[str] = []
    for c in REGISTRY:
        if c.module not in seen:
            seen.append(c.module)
    return seen


def cases_for(module: str | None = None) -> list[Case]:
    if module is None:
        return list(REGISTRY)
    return [c for c in REGISTRY if c.module == module]


def find_case(case_id: str) -> Case | None:
    for c in REGISTRY:
        if c.id == case_id or c.name == case_id:
            return c
    return None
