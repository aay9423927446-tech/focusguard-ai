import json
import io
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from agent_org.capabilities import ToolRegistry
from agent_org.provider import ModelError, OpenAICompatibleProvider
from agent_org.storage import Store


class HttpResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


class ProviderToolCallTests(unittest.TestCase):
    def test_model_tool_calls_are_mediated_and_audited(self):
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / "state.sqlite3")
            run_id = store.create_run("tool call")
            task_id = store.create_task(run_id, "research", "tool call")
            registry = ToolRegistry(store)
            registry.register("echo", lambda message: {"echo": message}, "read_only", "Echo", {
                "type": "object", "properties": {"message": {"type": "string"}},
                "required": ["message"], "additionalProperties": False})
            agent = {"id": "research", "permission_level": "read_only", "tools": ["echo"]}
            responses = [
                HttpResponse({"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "call-1", "type": "function", "function": {"name": "echo", "arguments": '{"message":"hello"}'}}
                ]}}]}),
                HttpResponse({"choices": [{"message": {"role": "assistant", "content": "Echo completed."}}]}),
            ]
            provider = OpenAICompatibleProvider(api_key="test-key")
            with patch("agent_org.provider.urllib.request.urlopen", side_effect=responses) as mocked:
                answer = provider.complete_agent("system", "user", registry, agent, run_id, task_id)
            self.assertEqual(answer, "Echo completed.")
            self.assertEqual(mocked.call_count, 2)
            request_payload = json.loads(mocked.call_args_list[0].args[0].data)
            self.assertEqual(request_payload["tools"][0]["function"]["name"], "echo")
            self.assertEqual(store.tool_executions(run_id, task_id)[0]["status"], "succeeded")

    def test_provider_timeout_and_http_errors_do_not_expose_response_secrets(self):
        provider = OpenAICompatibleProvider(api_key="do-not-log-this")
        with patch("agent_org.provider.urllib.request.urlopen", side_effect=TimeoutError()):
            with self.assertRaisesRegex(ModelError, "TimeoutError") as caught:
                provider.complete("system", "user")
            self.assertNotIn("do-not-log-this", str(caught.exception))
        http_error = urllib.error.HTTPError("https://api.example", 401, "unauthorized", {}, io.BytesIO(b"credential-do-not-print"))
        with patch("agent_org.provider.urllib.request.urlopen", side_effect=http_error):
            with self.assertRaisesRegex(ModelError, "HTTP 401") as caught:
                provider.complete("system", "user")
            self.assertNotIn("credential-do-not-print", str(caught.exception))
        http_error.close()


if __name__ == "__main__":
    unittest.main()
