"""Run the deterministic + task-level eval suites inside a Docker container.

Why: on some hosts (notably Windows with a file-system shim) deleting the many
tiny temp workspaces used by the eval framework is extremely slow, dominating
runtime. Inside a Linux container those deletions are fast.

The project directory is bind-mounted at /workspace, results are written to
<project>/.agent/docker-eval/<timestamp>/ on the host, and the process exit
code mirrors the suite result (0 = all pass, 1 = failures).

Usage:
    python -m evals.run_docker
    python -m evals.run_docker --suite evals:guard --suite task:safety
    python -m evals.run_docker --golden            # needs SPARK_API_KEY in env
    python -m evals.run_docker --network bridge    # default is none
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_IMAGE = "python:3.12-slim"
EVAL_IMAGE = "coding-agent-eval:local"


def build_container_command(
    suites: list[str],
    *,
    results_dir: str,
    golden: bool,
    skip_install: bool,
) -> list[str]:
    """Build the shell command executed inside the container."""
    # No `set -e`: every suite must run and write its own status file even when
    # an earlier one fails, otherwise a failed suite looks like a missing file.
    parts = ["cd /workspace"]
    if not skip_install:
        parts.append("python -m pip install --quiet -r requirements.txt")
    parts.append(f"mkdir -p {results_dir}")

    def run(label: str, command: str) -> None:
        # Status files let the host decide pass/fail without fragile text scraping.
        parts.append(
            f'{command} > {results_dir}/{label}.txt 2>&1; '
            f'echo $? > {results_dir}/{label}.status'
        )

    if "evals" in suites:
        run("evals", "python -m evals.run --all")
    for module in ("guard", "logging", "mcp", "session", "workspace", "eval_infra", "llm"):
        if f"evals:{module}" in suites:
            run(f"evals-{module}", f"python -m evals.run --module {module}")
    for module in ("safety", "cli"):
        if f"task:{module}" in suites:
            run(f"task-{module}", f"python -m evals.task_eval --all --module {module}")
    if golden:
        run("task-golden", "python -m evals.task_eval --all --module golden")

    return ["sh", "-c", " && ".join(parts)]


def main() -> int:
    parser = argparse.ArgumentParser(description="Run evals inside a Docker container.")
    parser.add_argument(
        "--image", default=None,
        help="Docker image to use. Default: build/use coding-agent-eval:local with deps baked in.",
    )
    parser.add_argument(
        "--network", default="none", help="Docker network mode (default: %(default)s)"
    )
    parser.add_argument(
        "--suite",
        action="append",
        default=None,
        help="Suite to run: 'evals', 'evals:<module>' or 'task:<module>'. Repeatable.",
    )
    parser.add_argument("--golden", action="store_true", help="Also run LLM-backed golden tasks.")
    parser.add_argument(
        "--install", action="store_true",
        help="Run pip install inside the container (skill needed only with a bare image).",
    )
    default_tag = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    parser.add_argument("--tag", default=default_tag, help="Results subdirectory tag.")
    args = parser.parse_args()

    suites = list(args.suite) if args.suite else ["evals", "task:safety", "task:cli"]

    image = args.image or EVAL_IMAGE
    if not args.image:
        # Build once (cached on subsequent runs) so tests can stay fully offline.
        print(f"Building eval image {image} ...")
        build = subprocess.run(
            ["docker", "build", "-t", image, "-f", "Dockerfile.eval", str(PROJECT_ROOT)]
        )
        if build.returncode != 0:
            print("[error] failed to build eval image", file=sys.stderr)
            return 1

    results_rel = f"/workspace/.agent/docker-eval/{args.tag}"
    results_host = PROJECT_ROOT / ".agent" / "docker-eval" / args.tag
    results_host.mkdir(parents=True, exist_ok=True)

    shell_cmd = build_container_command(
        suites,
        results_dir=results_rel,
        golden=args.golden,
        skip_install=not args.install,
    )

    workdir = str(PROJECT_ROOT).replace("\\", "/")
    docker_cmd = [
        "docker", "run", "--rm",
        "-v", f"{workdir}:/workspace",
        "-w", "/workspace",
        "--network", args.network,
    ]
    # Pass credentials as env vars (never written to a file or the command string).
    if args.golden:
        for env_name in ("SPARK_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL", "LLM_MODEL", "LLM_WIRE_API"):
            if os.environ.get(env_name):
                docker_cmd += ["-e", env_name]
    docker_cmd += [image, *shell_cmd]

    print(f"Results will be written to {results_host}")
    print(f"Suites: {', '.join(suites)}{' + golden' if args.golden else ''}")
    proc = subprocess.run(docker_cmd)
    if proc.returncode != 0:
        print(f"[warn] docker exited with {proc.returncode}; see output above.", file=sys.stderr)

    # The container writes one <label>.status file per suite. Aggregate them to
    # decide the overall result, independent of `docker run`'s own exit code.
    statuses = sorted(results_host.glob("*.status"))
    if not statuses:
        return 1
    failed = [p.name for p in statuses if p.read_text(encoding="utf-8").strip() != "0"]
    for path in sorted(results_host.glob("*.txt")):
        print(f"--- {path.name} ---")
        print(path.read_text(encoding="utf-8", errors="replace")[-1500:])
    if failed:
        print("Suites with failures: " + ", ".join(failed))
        return 1
    print("All container suites passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
