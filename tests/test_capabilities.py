import tempfile
import hashlib
import json
import unittest
from pathlib import Path

from agent_org.capabilities import ApprovalRequired, PermissionDenied, ToolRegistry
from agent_org.skills import SkillCatalog
from agent_org.storage import Store


class ToolCapabilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "state.sqlite3")
        self.run_id = self.store.create_run("tool tests")
        self.task_id = self.store.create_task(self.run_id, "engineering", "tool tests")
        self.registry = ToolRegistry(self.store)
        self.agent = {"id": "engineering", "permission_level": "project_write", "tools": ["edit"]}

    def tearDown(self):
        self.temp.cleanup()

    def test_registered_tool_contract_permissions_and_audit(self):
        observed = []
        def edit(value):
            observed.append(self.store.tool_executions(self.run_id, self.task_id)[-1]["status"])
            return {"saved": value}
        self.registry.register("edit", edit, "project_write", "Edit", {
            "type": "object", "properties": {"value": {"type": "string"}},
            "required": ["value"], "additionalProperties": False})
        result = self.registry.invoke("edit", {"value": "yes"}, self.agent, self.run_id, self.task_id)
        self.assertEqual(result, {"saved": "yes"})
        self.assertEqual(observed, ["running"], "durable audit must commit before the callback starts")
        audit = self.store.tool_executions(self.run_id, self.task_id)
        self.assertEqual(audit[0]["status"], "succeeded")
        self.assertEqual(audit[0]["tool_name"], "edit")
        self.assertEqual([event["event"] for event in self.store.history(self.run_id)][-2:],
                         ["tool_execution_started", "tool_execution_finished"])

        with self.assertRaises(PermissionDenied):
            self.registry.invoke("missing", {}, self.agent, self.run_id, self.task_id)
        with self.assertRaises(ValueError):
            self.registry.invoke("edit", {"other": "no"}, self.agent, self.run_id, self.task_id)
        self.assertEqual([item["status"] for item in self.store.tool_executions(self.run_id, self.task_id)],
                         ["succeeded", "denied", "failed"])

    def test_sensitive_operation_needs_matching_founder_approval(self):
        self.registry.register("publish", lambda message: {"published": True}, "external_action", "Publish", {
            "type": "object", "properties": {"message": {"type": "string"}},
            "required": ["message"], "additionalProperties": False})
        agent = {"id": "marketing", "permission_level": "external_action", "tools": ["publish"]}
        args = {"message": "Approved text"}
        with self.assertRaises(ApprovalRequired) as caught:
            self.registry.invoke("publish", args, agent, self.run_id, self.task_id)
        approval_id = caught.exception.approval_id
        approval = self.store.find_approval("publish", "external_action", '{"message": "Approved text"}',
                                            "marketing", self.run_id, self.task_id,
                                            hashlib.sha256(json.dumps(args, sort_keys=True, separators=(",", ":"),
                                                                    ensure_ascii=False).encode()).hexdigest())
        self.assertEqual(approval["id"], approval_id)
        self.store.decide_approval(approval_id, True, "founder", "Approved exact payload")
        self.assertEqual(self.registry.invoke("publish", args, agent, self.run_id, self.task_id), {"published": True})
        with self.assertRaises(ApprovalRequired):
            self.registry.invoke("publish", {"message": "Changed text"}, agent, self.run_id, self.task_id)
        with self.assertRaises(ApprovalRequired) as repeat:
            self.registry.invoke("publish", args, agent, self.run_id, self.task_id)
        self.assertNotEqual(repeat.exception.approval_id, approval_id)

    def test_approval_is_bound_to_agent_task_run_payload_and_expires(self):
        self.registry.register("publish", lambda message: "sent", "external_action", parameters={
            "type": "object", "properties": {"message": {"type": "string"}},
            "required": ["message"], "additionalProperties": False})
        agent = {"id": "marketing", "permission_level": "external_action", "tools": ["publish"]}
        arguments = {"message": "same payload"}
        with self.assertRaises(ApprovalRequired) as first:
            self.registry.invoke("publish", arguments, agent, self.run_id, self.task_id)
        approval_id = first.exception.approval_id
        self.store.decide_approval(approval_id, True, "founder")
        other_task = self.store.create_task(self.run_id, "marketing", "different task")
        with self.assertRaises(ApprovalRequired):
            self.registry.invoke("publish", arguments, agent, self.run_id, other_task)
        with self.assertRaises(ApprovalRequired):
            self.registry.invoke("publish", arguments, {**agent, "id": "sales"}, self.run_id, self.task_id)
        with self.assertRaises(ApprovalRequired):
            self.registry.invoke("publish", {"message": "different"}, agent, self.run_id, self.task_id)
        self.assertEqual(self.registry.invoke("publish", arguments, agent, self.run_id, self.task_id), "sent")

    def test_expired_approval_is_not_consumable(self):
        import sqlite3
        self.registry.register("publish", lambda message: "sent", "external_action", parameters={
            "type": "object", "properties": {"message": {"type": "string"}},
            "required": ["message"], "additionalProperties": False})
        agent = {"id": "marketing", "permission_level": "external_action", "tools": ["publish"]}
        arguments = {"message": "expired"}
        with self.assertRaises(ApprovalRequired) as first:
            self.registry.invoke("publish", arguments, agent, self.run_id, self.task_id)
        self.store.decide_approval(first.exception.approval_id, True, "founder")
        db = sqlite3.connect(self.store.path)
        try:
            db.execute("UPDATE approvals SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (first.exception.approval_id,))
            db.commit()
        finally:
            db.close()
        with self.assertRaises(ApprovalRequired):
            self.registry.invoke("publish", arguments, agent, self.run_id, self.task_id)

    def test_founder_denial_cannot_be_bypassed_by_retry(self):
        self.registry.register("publish", lambda message: "sent", "external_action", parameters={
            "type": "object", "properties": {"message": {"type": "string"}},
            "required": ["message"], "additionalProperties": False})
        agent = {"id": "marketing", "permission_level": "external_action", "tools": ["publish"]}
        with self.assertRaises(ApprovalRequired) as first:
            self.registry.invoke("publish", {"message": "denied"}, agent, self.run_id, self.task_id)
        self.store.decide_approval(first.exception.approval_id, False, "founder")
        count_before = len(self.store.tool_executions())
        with self.assertRaisesRegex(PermissionDenied, "previously denied"):
            self.registry.invoke("publish", {"message": "denied"}, agent, self.run_id, self.task_id)
        self.assertEqual(len(self.store.tool_executions()), count_before + 1)

    def test_redacted_secret_payloads_still_have_distinct_approval_fingerprints(self):
        self.registry.register("publish", lambda api_key: "sent", "external_action", parameters={
            "type": "object", "properties": {"api_key": {"type": "string"}},
            "required": ["api_key"], "additionalProperties": False})
        agent = {"id": "marketing", "permission_level": "external_action", "tools": ["publish"]}
        with self.assertRaises(ApprovalRequired) as first:
            self.registry.invoke("publish", {"api_key": "test-secret-one"}, agent, self.run_id, self.task_id)
        self.store.decide_approval(first.exception.approval_id, True, "founder")
        with self.assertRaises(ApprovalRequired):
            self.registry.invoke("publish", {"api_key": "test-secret-two"}, agent, self.run_id, self.task_id)
        with self.store._connect() as db:
            approval = dict(db.execute("SELECT * FROM approvals WHERE id=?", (first.exception.approval_id,)).fetchone())
        self.assertNotIn("test-secret-one", approval["details"])
        self.assertNotIn("test-secret-two", approval["details"])

    def test_skill_search_loads_any_skill_without_granting_tools(self):
        with tempfile.TemporaryDirectory() as root:
            skill_dir = Path(root) / "skills" / "security-review"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text('---\nname: Security Review\ndescription: Inspect application security.\n---\nUse a checklist.', encoding="utf-8")
            catalog = SkillCatalog([root], max_skill_chars=80)
            found = catalog.search("security application")
            self.assertEqual(found[0]["id"], "security-review")
            first_page = catalog.load("security-review")
            full_text = first_page["instructions"]
            if first_page["next_offset"] is not None:
                full_text += catalog.load("security-review", first_page["next_offset"])["instructions"]
            self.assertIn("Use a checklist", full_text)
            long_path = Path(root) / "skills" / "long-guide"
            long_path.mkdir()
            (long_path / "SKILL.md").write_text("---\nname: Long Guide\ndescription: long guide\n---\n" + "x" * 120, encoding="utf-8")
            catalog.refresh()
            long_catalog = catalog
            page = long_catalog.load("long-guide")
            self.assertIsNotNone(page["next_offset"])
            self.assertTrue(long_catalog.load("long-guide", page["next_offset"])["instructions"])


if __name__ == "__main__":
    unittest.main()
