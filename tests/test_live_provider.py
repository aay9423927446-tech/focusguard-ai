"""Opt-in live model-provider test, kept separate from mocked provider tests."""

import os
import tempfile
import unittest
from pathlib import Path

from agent_org.capabilities import ToolRegistry
from agent_org.provider import OpenAICompatibleProvider
from agent_org.storage import Store


@unittest.skipUnless(os.environ.get("OPENAI_API_KEY") and os.environ.get("RUN_LIVE_MODEL_TEST") == "1",
                     "Live provider call requires OPENAI_API_KEY and explicit RUN_LIVE_MODEL_TEST=1")
class LiveProviderToolCallTests(unittest.TestCase):
    def test_configured_provider_executes_and_audits_model_tool_call(self):
        with tempfile.TemporaryDirectory() as temp:
            store = Store(Path(temp) / "state.sqlite3")
            store.add_memory("test", "Unique phrase", "provider tool call evidence", "fixture")
            registry = ToolRegistry(store)
            registry.register("memory_search", lambda query: store.search_memory(query), parameters={
                "type": "object", "properties": {"query": {"type": "string"}},
                "required": ["query"], "additionalProperties": False})
            agent = {"id": "research", "permission_level": "read_only", "tools": ["memory_search"]}
            output = OpenAICompatibleProvider(timeout=30).complete_agent(
                "Use the memory_search tool to find the phrase requested. Report the returned phrase.",
                "Find the memory containing 'provider tool call evidence'.", registry, agent,
                store.create_run("live model tool call"), None, max_tokens=120, max_tool_calls=2)
            self.assertTrue(output.strip())
            calls = store.tool_executions()
            self.assertTrue(calls)
            self.assertEqual(calls[0]["tool_name"], "memory_search")
            self.assertEqual(calls[0]["status"], "succeeded")


if __name__ == "__main__":
    unittest.main()
