"""Fixed-command execution in an explicitly configured, fail-closed Docker sandbox."""

import hashlib
import os
import shutil
import selectors
import subprocess
import time
import uuid
from pathlib import Path


class CommandError(RuntimeError):
    pass


class CommandRunner:
    def __init__(self, root, commands, output_limit=16_000, docker_binary=None):
        self.root = Path(root).resolve(strict=True)
        self.commands = commands
        self.output_limit = int(output_limit)
        self.docker = docker_binary or shutil.which("docker")

    def run(self, command_id):
        if command_id not in self.commands:
            raise PermissionError(f"Command is not in the configured allowlist: {command_id}")
        config = self.commands[command_id]
        argv = config.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(part, str) for part in argv):
            raise ValueError("Configured command argv must be a non-empty string list")
        image = config.get("sandbox_image")
        if not image or not isinstance(image, str):
            raise CommandError("Sandbox image is not configured; refusing to run command")
        if not self.docker:
            raise CommandError("Docker CLI is unavailable; refusing to run command")
        timeout = float(config.get("timeout_seconds", 120))
        memory = str(config.get("memory_limit", "1g"))
        cpus = str(config.get("cpu_limit", "1"))
        pids = str(int(config.get("pids_limit", 128)))
        # --pull=never prevents implicit downloads. There is no unsandboxed fallback.
        container_name = "agent-qa-" + uuid.uuid4().hex
        docker_argv = [self.docker, "run", "--rm", "--name", container_name, "--pull=never", "--network=none",
                       "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                       "--user", str(config.get("user", "65534:65534")),
                       "--memory", memory, "--cpus", cpus, "--pids-limit", pids,
                       "--tmpfs", "/tmp:rw,noexec,nosuid,size=256m,uid=65534,gid=65534,mode=700",
                       "--mount", f"type=bind,src={self.root},dst=/workspace,readonly",
                       "--workdir", "/workspace", "--env", "PYTHONDONTWRITEBYTECODE=1",
                       "--env", "PYTHONNOUSERSITE=1", image, *argv]
        started = time.monotonic()
        environment = {key: value for key, value in os.environ.items()
                       if not any(marker in key.casefold() for marker in
                                  ("key", "token", "secret", "password", "credential", "auth", "private", "database", "db_url", "uri", "dsn", "cookie", "session"))}
        process = None
        selector = None
        captures = {"stdout": bytearray(), "stderr": bytearray()}
        hashes = {"stdout": hashlib.sha256(), "stderr": hashlib.sha256()}
        totals = {"stdout": 0, "stderr": 0}
        try:
            process = subprocess.Popen(docker_argv, cwd=self.root, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       shell=False, env=environment)
            selector = selectors.DefaultSelector()
            for label, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
                selector.register(stream, selectors.EVENT_READ, label)
            while selector.get_map():
                remaining = timeout - (time.monotonic() - started)
                if remaining <= 0:
                    process.kill()
                    process.wait()
                    self._remove_container(container_name)
                    raise CommandError(f"Sandboxed command timed out after {timeout:g}s: {command_id}")
                for key, _ in selector.select(min(0.1, remaining)):
                    chunk = os.read(key.fileobj.fileno(), 8192)
                    label = key.data
                    if not chunk:
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                        continue
                    totals[label] += len(chunk)
                    hashes[label].update(chunk)
                    remaining_capacity = max(0, self.output_limit - len(captures[label]))
                    if remaining_capacity:
                        captures[label].extend(chunk[:remaining_capacity])
            return_code = process.wait()
        except CommandError:
            raise
        except OSError as exc:
            if process and process.poll() is None:
                process.kill()
                process.wait()
            raise CommandError(f"Sandbox runtime could not start command {command_id}: {exc}") from exc
        finally:
            if selector is not None:
                selector.close()
            if process is not None:
                for stream in (process.stdout, process.stderr):
                    if stream and not stream.closed:
                        stream.close()
        stdout = captures["stdout"].decode("utf-8", errors="replace")
        stderr = captures["stderr"].decode("utf-8", errors="replace")
        if return_code != 0 and ("Unable to find image" in stderr or "pull access denied" in stderr):
            raise CommandError(f"Sandbox image is not available locally; no image was downloaded: {image}")
        return {"command_id": command_id, "argv": argv, "exit_code": return_code,
                "passed": return_code == 0,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "stdout": stdout[:self.output_limit], "stderr": stderr[:self.output_limit],
                "stdout_sha256": hashes["stdout"].hexdigest(),
                "stderr_sha256": hashes["stderr"].hexdigest(),
                "output_truncated": totals["stdout"] > self.output_limit or totals["stderr"] > self.output_limit,
                "cwd": str(self.root), "sandbox": "docker", "network": "none",
                "filesystem": "read-only project; private tmpfs /tmp", "privileged": False}

    def _remove_container(self, name):
        """Best-effort bounded cleanup when the docker client exceeded its deadline."""
        try:
            subprocess.run([self.docker, "rm", "--force", name], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=5, shell=False, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
