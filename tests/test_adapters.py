import json
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_org.adapters.commands import CommandError, CommandRunner
from agent_org.adapters.git import GitAdapter
from agent_org.adapters.project import ProjectFiles, ProjectScopeError
from agent_org.adapters.web import BraveSearch, WebAccessError, WebFetcher, validate_public_url


class FakeResponse:
    def __init__(self, body, content_type="application/json", url="https://public.example/source"):
        self.body = body
        self.headers = {"Content-Type": content_type}
        self.url = url

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        return self.body[:size]

    def geturl(self):
        return self.url


class FakeOpener:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.request = response, error, None

    def open(self, request, timeout):
        self.request = request
        if self.error:
            raise self.error
        return self.response


class ProjectFileAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "project"
        self.root.mkdir()
        self.files = ProjectFiles(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_scoped_read_write_and_optimistic_conflict(self):
        first = self.files.write("src/app.py", "value = 1\n")
        read = self.files.read("src/app.py")
        self.assertEqual(read["sha256"], first["sha256"])
        updated = self.files.write("src/app.py", "value = 2\n", read["sha256"])
        self.assertNotEqual(updated["sha256"], read["sha256"])
        with self.assertRaises(ValueError):
            self.files.write("src/app.py", "value = 3\n")

    def test_path_escape_secret_and_policy_write_are_denied(self):
        with self.assertRaises(ProjectScopeError):
            self.files.read("../outside.txt")
        with self.assertRaises(ProjectScopeError):
            ProjectFiles(Path.home())
        with self.assertRaises(ProjectScopeError):
            self.files.read(".env.local")
        with self.assertRaises(ProjectScopeError):
            self.files.write("agents.json", "{}")
        outside = Path(self.temp.name) / "outside"
        outside.write_text("secret", encoding="utf-8")
        try:
            (self.root / "external-link").symlink_to(outside)
        except OSError:
            self.skipTest("Symlink creation is unavailable")
        with self.assertRaises(ProjectScopeError):
            self.files.read("external-link")

    def test_obvious_inline_credentials_are_redacted(self):
        self.files.write("settings.py", 'api_key = "short-secret-value"\n')
        self.assertIn("[REDACTED]", self.files.read("settings.py")["content"])
        self.assertNotIn("short-secret-value", self.files.read("settings.py")["content"])


class CommandAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "project"
        self.root.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def fake_process(returncode=0, stdout=b"passed", stderr=b""):
        class FakeProcess:
            def __init__(self):
                self.returncode = returncode
                out_read, out_write = os.pipe()
                err_read, err_write = os.pipe()
                os.write(out_write, stdout)
                os.write(err_write, stderr)
                os.close(out_write)
                os.close(err_write)
                self.stdout = os.fdopen(out_read, "rb")
                self.stderr = os.fdopen(err_read, "rb")
            def poll(self): return self.returncode
            def wait(self): return self.returncode
            def kill(self): self.returncode = -9
        return FakeProcess()

    def test_unavailable_docker_fails_closed_and_never_runs_host_command(self):
        runner = CommandRunner(self.root, {"ok": {"argv": ["python3", "-c", "print('should not run')"],
                                               "timeout_seconds": 1, "sandbox_image": "local:test"}}, docker_binary=None)
        runner.docker = None
        with self.assertRaisesRegex(CommandError, "Docker CLI is unavailable"):
            runner.run("ok")
        with self.assertRaises(PermissionError):
            runner.run("arbitrary")

    def test_docker_invocation_has_required_isolation_flags(self):
        from unittest.mock import patch
        runner = CommandRunner(self.root, {"ok": {"argv": ["python3", "-c", "print('passed')"],
                                               "timeout_seconds": 5, "sandbox_image": "local:test"}}, docker_binary="docker")
        with patch("agent_org.adapters.commands.subprocess.Popen", return_value=self.fake_process()) as invoke:
            self.assertTrue(runner.run("ok")["passed"])
        args = invoke.call_args.args[0]
        for flag in ("--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
                     "--security-opt=no-new-privileges", "--memory", "--cpus", "--pids-limit",
                     "--user", "65534:65534"):
            self.assertIn(flag, args)
        self.assertIn("readonly", next(part for part in args if "dst=/workspace" in part))
        self.assertNotIn("--privileged", args)
        self.assertFalse(any("docker.sock" in part for part in args))

    def test_missing_or_unavailable_image_does_not_pull_or_fallback(self):
        from unittest.mock import patch
        runner = CommandRunner(self.root, {"ok": {"argv": ["python3", "-m", "unittest"],
                                               "sandbox_image": "missing:test"}}, docker_binary="docker")
        with patch("agent_org.adapters.commands.subprocess.Popen",
                   return_value=self.fake_process(125, b"", b"Unable to find image locally")) as invoke:
            with self.assertRaisesRegex(CommandError, "no image was downloaded"):
                runner.run("ok")
        self.assertIn("--pull=never", invoke.call_args.args[0])

    def test_output_is_bounded_while_hash_covers_full_stream(self):
        from unittest.mock import patch
        runner = CommandRunner(self.root, {"ok": {"argv": ["python3", "-c", "pass"],
                                               "sandbox_image": "local:test"}},
                               output_limit=100, docker_binary="docker")
        output = b"x" * 500
        with patch("agent_org.adapters.commands.subprocess.Popen",
                   return_value=self.fake_process(0, output, b"")):
            result = runner.run("ok")
        self.assertEqual(len(result["stdout"]), 100)
        self.assertTrue(result["output_truncated"])
        self.assertEqual(result["stdout_sha256"], hashlib.sha256(output).hexdigest())

    def test_command_timeout_is_reported(self):
        from unittest.mock import patch
        runner = CommandRunner(self.root, {"slow": {"argv": ["python3", "-c", "pass"],
                                              "timeout_seconds": 0.2, "sandbox_image": "local:test"}}, docker_binary="docker")
        class SlowProcess:
            def __init__(self):
                out_read, out_write = os.pipe()
                err_read, err_write = os.pipe()
                self.stdout, self.stderr = os.fdopen(out_read, "rb"), os.fdopen(err_read, "rb")
                self.out_write, self.err_write = out_write, err_write
                self.returncode = None
            def poll(self): return self.returncode
            def wait(self): self.returncode = -9; return self.returncode
            def kill(self):
                self.returncode = -9
                os.close(self.out_write); os.close(self.err_write)
        with patch("agent_org.adapters.commands.subprocess.Popen", side_effect=lambda *a, **k: SlowProcess()), \
             patch("agent_org.adapters.commands.subprocess.run") as cleanup:
            with self.assertRaisesRegex(CommandError, "timed out"):
                runner.run("slow")
        self.assertEqual(cleanup.call_args.args[0][1:3], ["rm", "--force"])


class GitAdapterTests(unittest.TestCase):
    def test_read_only_status_and_path_scoped_diff(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            file = root / "app.txt"
            file.write_text("before\n", encoding="utf-8")
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "add", "app.txt"], cwd=root, check=True)
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "init"], cwd=root, check=True)
            file.write_text("after\n", encoding="utf-8")
            adapter = GitAdapter(root, ProjectFiles(root))
            self.assertIn("##", adapter.status()["status"])
            self.assertIn("after", adapter.diff(["app.txt"])["diff"])
            with self.assertRaises(ValueError):
                adapter.diff([])
            with self.assertRaises(ProjectScopeError):
                adapter.diff([".env"])


class WebAdapterTests(unittest.TestCase):
    def test_fetch_extracts_visible_text_and_records_source(self):
        opener = FakeOpener(FakeResponse(b"<html><script>bad()</script><p>Verified result</p></html>", "text/html"))
        fetcher = WebFetcher(opener=opener, resolver=lambda *args, **kwargs: [(None, None, None, None, ("8.8.8.8", 443))])
        result = fetcher.fetch("https://public.example/source")
        self.assertIn("Verified result", result["text"])
        self.assertNotIn("bad()", result["text"])
        self.assertEqual(result["url"], "https://public.example/source")

    def test_fetch_failure_and_private_host_are_rejected(self):
        fetcher = WebFetcher(opener=FakeOpener(error=TimeoutError()), resolver=lambda *args, **kwargs: [(None, None, None, None, ("8.8.8.8", 443))])
        with self.assertRaises(WebAccessError):
            fetcher.fetch("https://public.example/source")
        with self.assertRaises(WebAccessError):
            validate_public_url("http://127.0.0.1/admin")

    def test_search_uses_api_key_header_and_returns_source_metadata(self):
        payload = {"web": {"results": [{"title": "Source", "url": "https://public.example/a", "description": "Evidence"}]}}
        opener = FakeOpener(FakeResponse(json.dumps(payload).encode()))
        search = BraveSearch("do-not-log-this", opener=opener)
        result = search.search("product evidence")
        self.assertEqual(result["results"][0]["url"], "https://public.example/a")
        self.assertEqual(opener.request.get_header("X-subscription-token"), "do-not-log-this")
        with self.assertRaises(ValueError):
            search.search("find account person@example.com")
        fetcher = WebFetcher(opener=FakeOpener(FakeResponse(b"ok")), resolver=lambda *args, **kwargs: [(None, None, None, None, ("8.8.8.8", 443))])
        with self.assertRaises(WebAccessError):
            fetcher.fetch("https://public.example/?api_key=secret-value")


if __name__ == "__main__":
    unittest.main()
