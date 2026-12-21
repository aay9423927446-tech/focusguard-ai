"""Actual Docker boundary tests. These skip when the approved local runtime is absent."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_org.adapters.commands import CommandError, CommandRunner


IMAGE = "python:3.13-slim"
DOCKER = shutil.which("docker")


def docker_ready():
    if not DOCKER:
        return False
    probe = subprocess.run([DOCKER, "info", "--format", "{{.ServerVersion}}"],
                           capture_output=True, text=True, timeout=4)
    image = subprocess.run([DOCKER, "image", "inspect", IMAGE], capture_output=True,
                           text=True, timeout=4) if probe.returncode == 0 else None
    return probe.returncode == 0 and image is not None and image.returncode == 0


@unittest.skipUnless(docker_ready(), "Docker daemon or preloaded python:3.13-slim image unavailable; no startup or pull attempted")
class DockerSandboxBoundaryTests(unittest.TestCase):
    def test_container_cannot_write_project_or_reach_network(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            root.mkdir()
            root.chmod(0o755)
            code = (
                "from pathlib import Path; import socket; "
                "write_blocked=False; "
                "\ntry: Path('/workspace/escape.txt').write_text('bad')"
                "\nexcept OSError: write_blocked=True; "
                "net_blocked=False; "
                "\ntry: socket.create_connection(('1.1.1.1', 53), timeout=1)"
                "\nexcept OSError: net_blocked=True; "
                "\nassert write_blocked, 'project mount was writable'; "
                "assert net_blocked, 'network was reachable'"
            )
            runner = CommandRunner(root, {"boundary": {"argv": ["python3", "-c", code],
                                                        "sandbox_image": IMAGE, "timeout_seconds": 8}}, DOCKER)
            result = runner.run("boundary")
            self.assertTrue(result["passed"], result["stderr"])
            self.assertFalse((root / "escape.txt").exists())


if __name__ == "__main__":
    unittest.main()
