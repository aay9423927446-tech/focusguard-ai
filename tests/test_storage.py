import tempfile
import sqlite3
import unittest
import subprocess
import sys
from pathlib import Path

from agent_org.storage import Store


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "memory.sqlite3")
        self.run_id = self.store.create_run("Improve the product")
        self.task_id = self.store.create_task(self.run_id, "engineering", "Implement a feature")

    def tearDown(self):
        self.temp.cleanup()

    def test_task_history_and_attempts_persist(self):
        number = self.store.start_attempt(self.task_id, "engineering")
        self.store.finish_attempt(self.task_id, number, "succeeded", "Changed module")
        self.assertEqual(self.store.task(self.task_id)["attempts"], 1)
        self.assertIn("attempt_finished", [event["event"] for event in self.store.history(self.run_id)])

    def test_completion_requires_passing_evidence(self):
        with self.assertRaises(ValueError):
            self.store.complete_task(self.task_id)
        self.store.add_verification(self.task_id, True, "python -m unittest: 4 passed")
        self.store.complete_task(self.task_id)
        self.assertEqual(self.store.task(self.task_id)["status"], "completed")

    def test_memory_retrieval_is_relevant(self):
        self.store.add_memory("decision", "Database choice", "Use SQLite for persistent task history", "founder-approved")
        self.store.add_memory("bug", "Login issue", "Login form error in mobile view", "issue-3")
        results = self.store.search_memory("SQLite task history")
        self.assertEqual(results[0]["title"], "Database choice")

    def test_agent_memory_proposals_are_pending_until_reviewed(self):
        memory_id = self.store.propose_memory("decision", "Launch date", "Launch after QA", "founder meeting note", self.run_id, "strategy")
        self.assertEqual(self.store.search_memory("launch QA"), [])
        self.assertEqual(self.store.pending_memories(self.run_id)[0]["id"], memory_id)
        self.store.review_memory(memory_id, True, "ceo", "Source and decision were reviewed", self.run_id)
        self.assertEqual(self.store.search_memory("launch QA")[0]["id"], memory_id)

    def test_sensitive_approval_is_explicit(self):
        approval_id = self.store.request_approval("send_email", "external_action", "Email a prospect", "sales")
        self.assertFalse(self.store.approval_granted(approval_id))
        self.store.decide_approval(approval_id, True, "founder", "Approved for this specific email")
        self.assertTrue(self.store.approval_granted(approval_id))

    def test_memory_survives_separate_python_process(self):
        self.store.add_memory("decision", "Persistent", "survives a fresh process", "test")
        code = "from agent_org.storage import Store; import sys; s=Store(sys.argv[1]); print(s.search_memory('fresh process')[0]['content'])"
        result = subprocess.run([sys.executable, "-c", code, str(self.store.path)], capture_output=True,
                                text=True, check=True, cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(result.stdout.strip(), "survives a fresh process")

    def test_interrupted_tool_execution_is_durable_and_recoverable_as_unknown(self):
        execution_id = self.store.begin_tool_execution("qa_security", "run_configured_command", "{}",
                                                       self.run_id, self.task_id)
        reopened = Store(self.store.path)
        row = reopened.tool_executions(self.run_id, self.task_id)[0]
        self.assertEqual(row["id"], execution_id)
        self.assertEqual(row["status"], "running")
        self.assertEqual(reopened.recover_interrupted_tool_executions(self.run_id), 1)
        self.assertEqual(reopened.tool_executions(self.run_id, self.task_id)[0]["status"], "unknown")

    def test_legacy_memory_database_migrates_without_losing_rows(self):
        legacy_path = Path(self.temp.name) / "legacy.sqlite3"
        db = sqlite3.connect(legacy_path)
        try:
            with db:
                db.execute("CREATE TABLE memories(id TEXT PRIMARY KEY, category TEXT NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL, provenance TEXT NOT NULL, created_at TEXT NOT NULL)")
                db.execute("INSERT INTO memories VALUES('legacy-id','decision','Old','Keep this','old source','2025-01-01T00:00:00+00:00')")
        finally:
            db.close()
        migrated = Store(legacy_path)
        results = migrated.search_memory("old keep")
        self.assertEqual(results[0]["id"], "legacy-id")
        self.assertEqual(results[0]["status"], "approved")


if __name__ == "__main__":
    unittest.main()
