import asyncio
import tempfile
import unittest
from pathlib import Path

from agent_org.adapters import build_registry
from agent_org.config import Organization
from agent_org.orchestrator import Orchestrator
from agent_org.storage import Store
from agent_org.skills import SkillCatalog


ROOT = Path(__file__).resolve().parents[1]


class FakeToolModel:
    def complete(self, system, user, max_tokens=900):
        return "CEO reviewed specialist reports and recorded the available evidence."

    def complete_agent(self, system, user, registry, agent, run_id, task_id, max_tokens=900):
        if agent["id"] == "engineering":
            registry.invoke("project_write", {"path": "src/app.py", "content": "answer = 42\n"}, agent, run_id, task_id)
            return "Engineering added src/app.py."
        if agent["id"] == "qa_security":
            registry.invoke("project_read", {"path": "src/app.py"}, agent, run_id, task_id)
            registry.invoke("run_configured_command", {"command_id": "unit_tests"}, agent, run_id, task_id)
            return "QA ran the configured unit tests and reviewed their output."
        return f"{agent['name']} reviewed the assigned objective."


class RuntimeIntegrationTests(unittest.TestCase):
    def test_all_eleven_roles_receive_skill_discovery_and_load_tools(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            (root / "skills" / "verification").mkdir(parents=True)
            (root / "skills" / "verification" / "SKILL.md").write_text(
                "---\nname: Verification\ndescription: test and verify software\n---\nRun checks and report evidence. UNIQUE_PHASE3_SKILL", encoding="utf-8")
            org = Organization.load(ROOT / "agents.json")
            store = Store(Path(temp) / "state.sqlite3")
            registry = build_registry(org, store, root)
            roles = [org.coordinator, *org.agents.values()]
            self.assertEqual(len(roles), 11)
            for role in roles:
                with self.subTest(role=role["id"]):
                    self.assertIn("skill_search", registry.available_for(role))
                    self.assertIn("skill_load", registry.available_for(role))
                    found = registry.invoke("skill_search", {"query": "test verify software"}, role)
                    self.assertTrue(any(item["id"] == "verification" for item in found))
                    loaded = registry.invoke("skill_load", {"skill_id": "verification", "offset": 0}, role)
                    self.assertIn("report evidence", loaded["instructions"])

            class CapturingModel(FakeToolModel):
                def __init__(self):
                    self.systems = {}
                def complete_agent(self, system, user, registry, agent, run_id, task_id, max_tokens=900):
                    self.systems[agent["id"]] = system
                    return "Observed role context."

            data = Organization.load(ROOT / "agents.json").data
            data["execution"]["max_attempts"] = 1
            data["execution"]["retry_backoff_seconds"] = 0
            data["verification"]["required_commands"] = []
            capture = CapturingModel()
            for role in roles[1:]:
                isolated_store = Store(Path(temp) / f"{role['id']}.sqlite3")
                isolated_org = Organization(data)
                isolated_registry = build_registry(isolated_org, isolated_store, root)
                isolated_registry._tools["run_configured_command"]["callback"] = lambda command_id: {
                    "command_id": command_id, "passed": True, "exit_code": 0, "stdout_sha256": "evidence"}
                orchestrator = Orchestrator(isolated_org, isolated_store, capture,
                                            tool_registry=isolated_registry, project_root=root)
                orchestrator.skill_catalog = SkillCatalog([root / "skills"])
                asyncio.run(orchestrator.run("verify project", requested_agents=[role["id"]]))
            self.assertEqual(set(capture.systems), {role["id"] for role in roles})
            for role_id, system in capture.systems.items():
                with self.subTest(auto_loaded_role=role_id):
                    self.assertIn("UNIQUE_PHASE3_SKILL", system)

    def test_engineering_and_independent_qa_execute_scoped_tools(self):
        with tempfile.TemporaryDirectory() as temp:
            project_root = Path(temp) / "product"
            (project_root / "tests").mkdir(parents=True)
            (project_root / "tests" / "test_smoke.py").write_text(
                "import unittest\nfrom pathlib import Path\nclass Smoke(unittest.TestCase):\n def test_product(self): self.assertIn('answer = 42', Path('src/app.py').read_text())\n", encoding="utf-8")
            store = Store(Path(temp) / "state.sqlite3")
            data = Organization.load(ROOT / "agents.json").data
            org = Organization(data)
            registry = build_registry(org, store, project_root)
            # This checks the orchestrator's evidence dependency. Real Docker
            # isolation is covered separately and is skipped if no engine/image exists.
            registry._tools["run_configured_command"]["callback"] = lambda command_id: {
                "command_id": command_id, "passed": True, "exit_code": 0,
                "stdout": "1 test passed", "stdout_sha256": "test-evidence"}
            result = asyncio.run(Orchestrator(org, store, FakeToolModel(), tool_registry=registry,
                                              project_root=project_root).run("build software code"))
            by_agent = {task["agent_id"]: task for task in result["tasks"]}
            self.assertEqual(result["status"], "completed")
            self.assertEqual(by_agent["engineering"]["status"], "completed")
            self.assertEqual(by_agent["qa_security"]["status"], "completed")
            tool_events = store.tool_executions(result["run_id"])
            self.assertEqual([event["tool_name"] for event in tool_events], ["project_write", "project_read", "run_configured_command"])
            self.assertTrue(all(event["status"] == "succeeded" for event in tool_events))
            self.assertIn("stdout_sha256", result["report"])

    def test_qa_does_not_complete_engineering_without_file_write_evidence(self):
        class NoWriteModel(FakeToolModel):
            def complete_agent(self, system, user, registry, agent, run_id, task_id, max_tokens=900):
                if agent["id"] == "qa_security":
                    registry.invoke("run_configured_command", {"command_id": "unit_tests"}, agent, run_id, task_id)
                return "No implementation changes were made."

        with tempfile.TemporaryDirectory() as temp:
            project_root = Path(temp) / "product"
            (project_root / "tests").mkdir(parents=True)
            (project_root / "tests" / "test_smoke.py").write_text(
                "import unittest\nclass Smoke(unittest.TestCase):\n def test_ok(self): self.assertTrue(True)\n", encoding="utf-8")
            store = Store(Path(temp) / "state.sqlite3")
            data = Organization.load(ROOT / "agents.json").data
            org = Organization(data)
            registry = build_registry(org, store, project_root)
            registry._tools["run_configured_command"]["callback"] = lambda command_id: {
                "command_id": command_id, "passed": True, "exit_code": 0,
                "stdout": "1 test passed", "stdout_sha256": "test-evidence"}
            result = asyncio.run(Orchestrator(org, store, NoWriteModel(), tool_registry=registry,
                                              project_root=project_root).run("build software code"))
            by_agent = {task["agent_id"]: task for task in result["tasks"]}
            self.assertEqual(result["status"], "needs_review")
            self.assertEqual(by_agent["engineering"]["status"], "awaiting_verification")
            self.assertEqual(by_agent["qa_security"]["status"], "escalated")

    def test_engineering_cannot_call_test_runner_and_attempt_is_audited(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            root.mkdir()
            store = Store(Path(temp) / "state.sqlite3")
            org = Organization.load(ROOT / "agents.json")
            registry = build_registry(org, store, root)
            run_id = store.create_run("permission test")
            task_id = store.create_task(run_id, "engineering", "permission test")
            with self.assertRaises(PermissionError):
                registry.invoke("run_configured_command", {"command_id": "unit_tests"},
                                org.agents["engineering"], run_id, task_id)
            self.assertEqual(store.tool_executions(run_id, task_id)[0]["status"], "denied")

    def test_agent_memory_proposal_requires_ceo_review_before_retrieval(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            root.mkdir()
            store = Store(Path(temp) / "state.sqlite3")
            org = Organization.load(ROOT / "agents.json")
            registry = build_registry(org, store, root)
            run_id = store.create_run("memory review")
            task_id = store.create_task(run_id, "research", "memory review")
            proposal = registry.invoke("memory_propose", {"category": "finding", "title": "User need",
                "content": "Users need an offline mode", "provenance": "interview summary"},
                org.agents["research"], run_id, task_id)
            self.assertEqual(store.search_memory("offline mode"), [])
            with self.assertRaises(PermissionError):
                registry.invoke("memory_review", {"memory_id": proposal["memory_id"], "approved": True, "note": "verified"},
                                org.agents["research"], run_id, task_id)
            registry.invoke("memory_review", {"memory_id": proposal["memory_id"], "approved": True, "note": "source reviewed"},
                            org.coordinator, run_id, None)
            self.assertEqual(store.search_memory("offline mode")[0]["id"], proposal["memory_id"])


if __name__ == "__main__":
    unittest.main()
