"""Eval suite for coding-agent. Run with: python -m evals.run"""

from .runner import (  # noqa: F401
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
