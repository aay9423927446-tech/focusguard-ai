import asyncio
import tempfile
import threading
import time
import unittest
from pathlib import Path

from agent_org.config import Organization
from agent_org.orchestrator import Orchestrator, Verification
from agent_org.storage import Store


ROOT = Path(__file__).resolve().parents[1]


class FakeProvider:
    def __init__(self, fail_agents=()):
        self.fail_agents = set(fail_agents)
        self.calls = {}
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()

    def complete(self, system, user, max_tokens=900):
        agent = system.split("You are ", 1)[1].split(" reporting", 1)[0]
        with self.lock:
            self.calls[agent] = self.calls.get(agent, 0) + 1
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(0.04)
        with self.lock:
            self.active -= 1
        if agent in self.fail_agents:
            raise RuntimeError("simulated provider failure")
        return f"Report from {agent}; objective context received: {bool(user)}"


class OrchestratorIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "state.sqlite3")
        self.org = Organization.load(ROOT / "agents.json")
        self.org.execution["retry_backoff_seconds"] = 0

    def tearDown(self):
        self.temp.cleanup()

    def test_independent_tasks_run_in_parallel_and_require_verification(self):
        provider = FakeProvider()
        org = Organization({**self.org.data, "task_dependencies": {},
                            "routing": [{"id":"two","keywords":["work"],"agents":["strategy","finance"],"task_kind":"planning"}]})
        result = asyncio.run(Orchestrator(org, self.store, provider).run("work on plans"))
        self.assertGreaterEqual(provider.max_active, 2)
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual({task["status"] for task in result["tasks"]}, {"awaiting_verification"})

    def test_passing_evidence_allows_reviewed_completion(self):
        provider = FakeProvider()
        org = Organization({**self.org.data, "task_dependencies": {},
                            "routing": [{"id":"one","keywords":["work"],"agents":["strategy"],"task_kind":"planning"}]})
        result = asyncio.run(Orchestrator(org, self.store, provider,
            verifier=lambda task, output: Verification(True, "unit command exited 0; 8 tests passed")).run("work"))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["tasks"][0]["status"], "completed")

    def test_failure_retries_reassigns_and_records_handoff(self):
        provider = FakeProvider(fail_agents={"Strategy Agent"})
        org = Organization({**self.org.data, "execution": {**self.org.execution, "max_attempts": 1, "retry_backoff_seconds": 0},
                            "task_dependencies": {}, "routing": [{"id":"one","keywords":["work"],"agents":["strategy"],"task_kind":"planning"}]})
        result = asyncio.run(Orchestrator(org, self.store, provider,
            verifier=lambda task, output: Verification(True, "fallback review evidence")).run("work"))
        self.assertEqual(result["tasks"][0]["status"], "completed")
        self.assertEqual(result["tasks"][0]["agent_id"], "product_manager")
        self.assertIn("handoff", [event["event"] for event in self.store.history(result["run_id"])])

    def test_dependency_waits_until_parent_has_evidence(self):
        provider = FakeProvider()
        org = Organization({**self.org.data, "routing": [{"id":"two","keywords":["code"],"agents":["engineering","qa_security"],"task_kind":"engineering"}]})
        result = asyncio.run(Orchestrator(org, self.store, provider,
            verifier=lambda task, output: Verification(True, "isolated integration check passed")).run("code change"))
        by_agent = {task["agent_id"]: task for task in result["tasks"]}
        self.assertEqual(by_agent["engineering"]["status"], "completed")
        self.assertEqual(by_agent["qa_security"]["status"], "completed")
        events = self.store.history(result["run_id"])
        completion_id = next(event["id"] for event in events if event["task_id"] == by_agent["engineering"]["id"] and event["event"] == "task_completed")
        qa_started = next(event["id"] for event in events if event["task_id"] == by_agent["qa_security"]["id"] and event["event"] == "attempt_started")
        self.assertLess(completion_id, qa_started)

    def test_ceo_review_failure_keeps_run_open(self):
        class CEOFailProvider(FakeProvider):
            def complete(self, system, user, max_tokens=900):
                if system.startswith("You are the CEO"):
                    raise RuntimeError("CEO review unavailable")
                return super().complete(system, user, max_tokens)

        org = Organization({**self.org.data, "task_dependencies": {},
                            "routing": [{"id":"one","keywords":["work"],"agents":["strategy"],"task_kind":"planning"}]})
        result = asyncio.run(Orchestrator(org, self.store, CEOFailProvider(),
            verifier=lambda task, output: Verification(True, "test evidence")).run("work"))
        self.assertEqual(result["tasks"][0]["status"], "completed")
        self.assertEqual(result["status"], "needs_review")


if __name__ == "__main__":
    unittest.main()
