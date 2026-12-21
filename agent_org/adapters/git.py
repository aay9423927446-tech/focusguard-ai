"""Read-only local Git inspection scoped to the authorized project."""

import subprocess
import os
from pathlib import Path

from .project import ProjectFiles


class GitAdapter:
    def __init__(self, root: str | Path, project_files: ProjectFiles, timeout=10):
        self.root = Path(root).resolve(strict=True)
        self.files = project_files
        self.timeout = timeout

    def _run(self, args):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("GIT_CONFIG_") and not any(marker in key.casefold() for marker in
                                  ("key", "token", "secret", "password", "credential", "auth", "private", "database", "db_url", "uri", "dsn", "cookie", "session"))}
        environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_OPTIONAL_LOCKS="0")
        try:
            result = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=self.root, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                    encoding="utf-8", errors="replace", timeout=self.timeout,
                                    shell=False, check=False, env=environment)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Git inspection failed: {type(exc).__name__}") from exc
        if result.returncode:
            raise RuntimeError(f"Git returned exit code {result.returncode}: {result.stderr[:500]}")
        return result.stdout[:32_000]

    def status(self):
        return {"status": self._run(["status", "--short", "--branch"])}

    def diff(self, paths: list[str]):
        if not paths:
            raise ValueError("Pass explicit paths to prevent accidental secret disclosure")
        safe_paths = [str(self.files.resolve(path).relative_to(self.root)) for path in paths]
        return {"paths": safe_paths, "diff": self._run(["diff", "--no-ext-diff", "--no-textconv", "--unified=3", "--", *safe_paths])}
