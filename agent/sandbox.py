"""Docker-based sandbox for running shell commands in isolation.

Commands are executed in a throwaway container with the working directory
bind-mounted at /workspace. Network access is disabled by default (--network
none); set SANDBOX_NETWORK to opt into connectivity (e.g. 'bridge').
"""

from __future__ import annotations

import os
import subprocess

from .console import console


class SandboxError(RuntimeError):
    pass


class DockerSandbox:
    def __init__(
        self,
        image: str,
        workdir,
        network: str = "none",
        memory: str = "",
        cpus: str = "",
    ) -> None:
        self.image = image
        # Docker on Windows wants forward slashes for the host bind path.
        self.workdir = str(workdir).replace("\\", "/")
        self.network = network
        self.memory = memory
        self.cpus = cpus
        self._counter = 0

    def prepare(self) -> None:
        """Verify Docker is reachable and the image is available; pull if needed."""
        proc = subprocess.run(["docker", "info"], capture_output=True, text=True)
        if proc.returncode != 0:
            raise SandboxError(
                "Docker daemon is not reachable. Start Docker Desktop, or run with "
                "--sandbox off."
            )
        inspect = subprocess.run(
            ["docker", "image", "inspect", self.image], capture_output=True, text=True
        )
        if inspect.returncode != 0:
            console.print(f"[yellow]Pulling sandbox image [bold]{self.image}[/bold]...[/yellow]")
            pull = subprocess.run(["docker", "pull", self.image], capture_output=True, text=True)
            if pull.returncode != 0:
                raise SandboxError(f"failed to pull image {self.image}: {pull.stderr[-300:]}")

    def run(self, command: str, timeout: int = 120) -> str:
        self._counter += 1
        name = f"coding-agent-sandbox-{os.getpid()}-{self._counter}"
        cmd = [
            "docker", "run", "--rm", "--name", name,
            "-w", "/workspace",
            "-v", f"{self.workdir}:/workspace",
        ]
        if self.network:
            cmd += ["--network", self.network]
        if self.memory:
            cmd += ["--memory", self.memory]
        if self.cpus:
            cmd += ["--cpus", self.cpus]
        cmd += [self.image, "sh", "-c", command]

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)
            return f"Error: command timed out after {timeout}s (sandbox container killed)."
        except OSError as e:
            return f"Error launching sandbox: {e}"

        out = proc.stdout
        if proc.stderr:
            out += "\n[stderr]\n" + proc.stderr
        out = out.strip() or "(no output)"
        if len(out) > 20000:
            out = out[:20000] + "\n...(truncated)"
        return f"exit code: {proc.returncode}\n{out}"
