"""Persistent project memory, task state, approvals, and append-only audit events."""

import json
import hashlib
import sqlite3
import uuid
from datetime import datetime, timezone
from contextlib import contextmanager
from pathlib import Path

from .secrets import redact_secrets


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def _init_db(self):
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, objective TEXT NOT NULL, status TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, report TEXT
                );
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
                    agent_id TEXT NOT NULL, objective TEXT NOT NULL, context TEXT NOT NULL,
                    dependencies TEXT NOT NULL, expected_deliverables TEXT NOT NULL,
                    status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                    result TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS attempts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id),
                    number INTEGER NOT NULL, agent_id TEXT NOT NULL, started_at TEXT NOT NULL,
                    finished_at TEXT, status TEXT NOT NULL, output TEXT, error TEXT
                );
                CREATE TABLE IF NOT EXISTS verifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id),
                    passed INTEGER NOT NULL, evidence TEXT NOT NULL, verifier TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY, category TEXT NOT NULL, title TEXT NOT NULL,
                    content TEXT NOT NULL, provenance TEXT NOT NULL, created_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'approved', added_by TEXT NOT NULL DEFAULT 'founder',
                    run_id TEXT, reviewed_by TEXT, reviewed_at TEXT, review_note TEXT
                );
                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY, operation TEXT NOT NULL, permission TEXT NOT NULL,
                    details TEXT NOT NULL, status TEXT NOT NULL, requested_by TEXT NOT NULL,
                    requested_at TEXT NOT NULL, decided_at TEXT, decided_by TEXT, decision_note TEXT,
                    run_id TEXT, task_id TEXT, expires_at TEXT, payload_hash TEXT
                );
                CREATE TABLE IF NOT EXISTS handoffs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id),
                    from_agent TEXT NOT NULL, to_agent TEXT NOT NULL, objective TEXT NOT NULL,
                    context TEXT NOT NULL, task_id TEXT REFERENCES tasks(id), created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, task_id TEXT,
                    actor TEXT NOT NULL, event TEXT NOT NULL, details TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tool_executions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, task_id TEXT,
                    agent_id TEXT NOT NULL, tool_name TEXT NOT NULL, status TEXT NOT NULL,
                    request_summary TEXT NOT NULL, result_summary TEXT, error TEXT,
                    started_at TEXT NOT NULL, finished_at TEXT NOT NULL, duration_ms INTEGER NOT NULL
                );
            """)
            memory_columns = {row["name"] for row in db.execute("PRAGMA table_info(memories)").fetchall()}
            for name, declaration in (("status", "TEXT NOT NULL DEFAULT 'approved'"),
                                      ("added_by", "TEXT NOT NULL DEFAULT 'founder'"),
                                      ("run_id", "TEXT"), ("reviewed_by", "TEXT"),
                                      ("reviewed_at", "TEXT"), ("review_note", "TEXT")):
                if name not in memory_columns:
                    db.execute(f"ALTER TABLE memories ADD COLUMN {name} {declaration}")
            approval_columns = {row["name"] for row in db.execute("PRAGMA table_info(approvals)").fetchall()}
            for name in ("run_id", "task_id", "expires_at", "payload_hash"):
                if name not in approval_columns:
                    db.execute(f"ALTER TABLE approvals ADD COLUMN {name} TEXT")

    def _event(self, db, actor, event, details, run_id=None, task_id=None):
        safe_details = redact_secrets(json.dumps(details, ensure_ascii=False))
        db.execute("INSERT INTO events(run_id,task_id,actor,event,details,created_at) VALUES(?,?,?,?,?,?)",
                   (run_id, task_id, actor, event, safe_details, utcnow()))

    def create_run(self, objective: str) -> str:
        objective = redact_secrets(objective)
        run_id, now = str(uuid.uuid4()), utcnow()
        with self._connect() as db:
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?,NULL)", (run_id, objective, "running", now, now))
            self._event(db, "ceo", "run_created", {"objective": objective}, run_id=run_id)
        return run_id

    def finish_run(self, run_id: str, status: str, report: str):
        report = redact_secrets(report)
        with self._connect() as db:
            db.execute("UPDATE runs SET status=?,report=?,updated_at=? WHERE id=?", (status, report, utcnow(), run_id))
            self._event(db, "ceo", "run_finished", {"status": status}, run_id=run_id)

    def create_task(self, run_id: str, agent_id: str, objective: str, context: str = "",
                    dependencies=(), deliverables=()) -> str:
        objective, context = redact_secrets(objective), redact_secrets(context)
        task_id, now = str(uuid.uuid4()), utcnow()
        with self._connect() as db:
            db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,0,NULL,NULL,?,?)",
                       (task_id, run_id, agent_id, objective, context, json.dumps(list(dependencies)),
                        json.dumps(list(deliverables)), "pending", now, now))
            self._event(db, "ceo", "task_created", {"agent_id": agent_id, "dependencies": list(dependencies)}, run_id, task_id)
        return task_id

    def task(self, task_id: str) -> dict | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            return dict(row) if row else None

    def tasks(self, run_id: str | None = None) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM tasks WHERE run_id=? ORDER BY created_at,id", (run_id,)).fetchall() if run_id else db.execute("SELECT * FROM tasks ORDER BY created_at,id").fetchall()
            return [dict(row) for row in rows]

    def set_task_status(self, task_id: str, status: str, actor="ceo", **details):
        with self._connect() as db:
            task = db.execute("SELECT run_id FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                raise KeyError(task_id)
            db.execute("UPDATE tasks SET status=?,updated_at=? WHERE id=?", (status, utcnow(), task_id))
            self._event(db, actor, "task_status", {"status": status, **details}, task["run_id"], task_id)

    def set_dependencies(self, task_id: str, dependencies: list[str]):
        with self._connect() as db:
            task = db.execute("SELECT run_id FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                raise KeyError(task_id)
            db.execute("UPDATE tasks SET dependencies=?,updated_at=? WHERE id=?",
                       (json.dumps(dependencies), utcnow(), task_id))
            self._event(db, "ceo", "dependencies_set", {"dependencies": dependencies}, task["run_id"], task_id)

    def start_attempt(self, task_id: str, agent_id: str) -> int:
        with self._connect() as db:
            task = db.execute("SELECT run_id,attempts FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                raise KeyError(task_id)
            number = task["attempts"] + 1
            db.execute("UPDATE tasks SET attempts=?,status='running',agent_id=?,updated_at=? WHERE id=?",
                       (number, agent_id, utcnow(), task_id))
            db.execute("INSERT INTO attempts(task_id,number,agent_id,started_at,status) VALUES(?,?,?,?,?)",
                       (task_id, number, agent_id, utcnow(), "running"))
            self._event(db, agent_id, "attempt_started", {"attempt": number}, task["run_id"], task_id)
            return number

    def finish_attempt(self, task_id: str, number: int, status: str, output=None, error=None):
        output = redact_secrets(output) if isinstance(output, str) else output
        error = redact_secrets(error) if isinstance(error, str) else error
        with self._connect() as db:
            task = db.execute("SELECT run_id FROM tasks WHERE id=?", (task_id,)).fetchone()
            db.execute("UPDATE attempts SET finished_at=?,status=?,output=?,error=? WHERE task_id=? AND number=?",
                       (utcnow(), status, output, error, task_id, number))
            db.execute("UPDATE tasks SET result=?,error=?,updated_at=? WHERE id=?", (output, error, utcnow(), task_id))
            self._event(db, "ceo", "attempt_finished", {"attempt": number, "status": status, "error": error}, task["run_id"], task_id)

    def add_verification(self, task_id: str, passed: bool, evidence: str, verifier: str = "qa_security") -> int:
        evidence = redact_secrets(evidence)
        if not evidence.strip():
            raise ValueError("Verification evidence must not be empty")
        with self._connect() as db:
            task = db.execute("SELECT run_id FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                raise KeyError(task_id)
            cursor = db.execute("INSERT INTO verifications(task_id,passed,evidence,verifier,created_at) VALUES(?,?,?,?,?)",
                                (task_id, int(passed), evidence, verifier, utcnow()))
            self._event(db, verifier, "verification_recorded", {"passed": passed, "evidence": evidence}, task["run_id"], task_id)
            return cursor.lastrowid

    def verifications(self, task_id: str) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM verifications WHERE task_id=? ORDER BY id", (task_id,)).fetchall()
            return [dict(row) for row in rows]

    def complete_task(self, task_id: str, actor="ceo"):
        with self._connect() as db:
            task = db.execute("SELECT run_id FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                raise KeyError(task_id)
            evidence = db.execute("SELECT 1 FROM verifications WHERE task_id=? AND passed=1 AND length(trim(evidence))>0 LIMIT 1", (task_id,)).fetchone()
            if not evidence:
                raise ValueError("Cannot complete task without passing verification evidence")
            db.execute("UPDATE tasks SET status='completed',updated_at=? WHERE id=?", (utcnow(), task_id))
            self._event(db, actor, "task_completed", {"verified": True}, task["run_id"], task_id)

    def add_memory(self, category: str, title: str, content: str, provenance: str,
                   status="approved", added_by="founder", run_id=None) -> str:
        title, content, provenance = redact_secrets(title), redact_secrets(content), redact_secrets(provenance)
        memory_id = str(uuid.uuid4())
        with self._connect() as db:
            db.execute("INSERT INTO memories(id,category,title,content,provenance,created_at,status,added_by,run_id) VALUES(?,?,?,?,?,?,?,?,?)",
                       (memory_id, category, title, content, provenance, utcnow(), status, added_by, run_id))
            self._event(db, added_by, "memory_added", {"memory_id": memory_id, "category": category, "title": title,
                        "provenance": provenance, "status": status}, run_id=run_id)
        return memory_id

    def propose_memory(self, category: str, title: str, content: str, provenance: str, run_id=None, added_by="agent") -> str:
        if not provenance.strip():
            raise ValueError("Memory proposals require provenance")
        return self.add_memory(category, title, content, provenance, "pending", added_by, run_id)

    def pending_memories(self, run_id: str | None = None) -> list[dict]:
        with self._connect() as db:
            if run_id:
                rows = db.execute("SELECT * FROM memories WHERE status='pending' AND run_id=? ORDER BY created_at", (run_id,)).fetchall()
            else:
                rows = db.execute("SELECT * FROM memories WHERE status='pending' ORDER BY created_at").fetchall()
            return [dict(row) for row in rows]

    def review_memory(self, memory_id: str, approved: bool, reviewer: str, note="", run_id=None):
        note = redact_secrets(note)
        status = "approved" if approved else "rejected"
        with self._connect() as db:
            row = db.execute("SELECT run_id,status FROM memories WHERE id=?", (memory_id,)).fetchone()
            if not row or row["status"] != "pending" or (run_id and row["run_id"] != run_id):
                raise ValueError("Memory proposal is unavailable or already reviewed")
            db.execute("UPDATE memories SET status=?,reviewed_by=?,reviewed_at=?,review_note=? WHERE id=?",
                       (status, reviewer, utcnow(), note, memory_id))
            self._event(db, reviewer, "memory_reviewed", {"memory_id": memory_id, "status": status, "note": note}, row["run_id"])

    def search_memory(self, query: str, limit=8) -> list[dict]:
        terms = {term.casefold().strip(".,:;!?()[]") for term in query.split() if len(term) > 2}
        with self._connect() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM memories WHERE status='approved'").fetchall()]
        def score(item):
            haystack = (item["category"] + " " + item["title"] + " " + item["content"]).casefold()
            return sum(1 for term in terms if term in haystack)
        ranked = sorted(rows, key=lambda item: (score(item), item["created_at"]), reverse=True)
        return [item for item in ranked if score(item)][:max(0, limit)]

    def request_approval(self, operation: str, permission: str, details: str, requested_by: str,
                         run_id=None, task_id=None, ttl_seconds=900, payload_hash=None) -> str:
        details = redact_secrets(details)
        approval_id, now = str(uuid.uuid4()), utcnow()
        expires_at = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() + max(1, ttl_seconds), timezone.utc).isoformat(timespec="seconds")
        with self._connect() as db:
            db.execute("INSERT INTO approvals(id,operation,permission,details,status,requested_by,requested_at,run_id,task_id,expires_at,payload_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (approval_id, operation, permission, details, "pending", requested_by, now, run_id, task_id, expires_at, payload_hash or hashlib.sha256(details.encode()).hexdigest()))
            self._event(db, requested_by, "approval_requested", {"operation": operation, "permission": permission, "details": details, "run_id": run_id, "task_id": task_id}, run_id, task_id)
        return approval_id

    def find_approval(self, operation: str, permission: str, details: str, requested_by=None,
                      run_id=None, task_id=None, payload_hash=None) -> dict | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM approvals WHERE operation=? AND permission=? AND details=? AND requested_by=? AND run_id IS ? AND task_id IS ? AND payload_hash=? AND status IN ('pending','approved','denied') AND (expires_at IS NULL OR expires_at>?) ORDER BY requested_at DESC LIMIT 1",
                             (operation, permission, details, requested_by, run_id, task_id,
                              payload_hash or hashlib.sha256(details.encode()).hexdigest(), utcnow())).fetchone()
            return dict(row) if row else None

    def begin_tool_execution(self, agent_id, tool_name, request_summary, run_id=None, task_id=None) -> int:
        """Commit a running record before allowing a tool callback to begin."""
        request_summary = redact_secrets(request_summary)
        started_at = utcnow()
        with self._connect() as db:
            cursor = db.execute("INSERT INTO tool_executions(run_id,task_id,agent_id,tool_name,status,request_summary,result_summary,error,started_at,finished_at,duration_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                (run_id, task_id, agent_id, tool_name, "running", request_summary, "", "", started_at, started_at, 0))
            execution_id = cursor.lastrowid
            self._event(db, agent_id, "tool_execution_started", {"execution_id": execution_id, "tool": tool_name, "request": request_summary}, run_id, task_id)
            return execution_id

    def finish_tool_execution(self, execution_id, status, result_summary="", error="", duration_ms=0):
        if status not in {"succeeded", "failed", "denied", "approval_required", "unknown"}:
            raise ValueError("Invalid tool execution status")
        result_summary, error = redact_secrets(result_summary), redact_secrets(error)
        with self._connect() as db:
            row = db.execute("SELECT run_id,task_id,agent_id,tool_name FROM tool_executions WHERE id=? AND status='running'", (execution_id,)).fetchone()
            if not row:
                raise ValueError("Tool execution is missing or already finalized")
            db.execute("UPDATE tool_executions SET status=?,result_summary=?,error=?,finished_at=?,duration_ms=? WHERE id=? AND status='running'",
                       (status, result_summary, error, utcnow(), max(0, int(duration_ms)), execution_id))
            self._event(db, row["agent_id"], "tool_execution_finished", {"execution_id": execution_id, "tool": row["tool_name"], "status": status, "error": error}, row["run_id"], row["task_id"])

    def record_tool_execution(self, agent_id: str, tool_name: str, status: str,
                              request_summary: str, result_summary: str = "", error: str = "",
                              run_id: str | None = None, task_id: str | None = None,
                              started_at: str | None = None, duration_ms: int = 0) -> int:
        started_at = started_at or utcnow()
        request_summary, result_summary = redact_secrets(request_summary), redact_secrets(result_summary)
        error = redact_secrets(error)
        finished_at = utcnow()
        with self._connect() as db:
            cursor = db.execute("INSERT INTO tool_executions(run_id,task_id,agent_id,tool_name,status,request_summary,result_summary,error,started_at,finished_at,duration_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                (run_id, task_id, agent_id, tool_name, status, request_summary,
                                 result_summary, error, started_at, finished_at, max(0, int(duration_ms))))
            execution_id = cursor.lastrowid
            self._event(db, agent_id, "tool_execution", {"execution_id": execution_id, "tool": tool_name,
                        "status": status, "request": request_summary, "result": result_summary,
                        "error": error, "duration_ms": duration_ms}, run_id, task_id)
            return execution_id

    def tool_executions(self, run_id: str | None = None, task_id: str | None = None) -> list[dict]:
        query, params = "SELECT * FROM tool_executions WHERE 1=1", []
        if run_id is not None:
            query += " AND run_id=?"
            params.append(run_id)
        if task_id is not None:
            query += " AND task_id=?"
            params.append(task_id)
        query += " ORDER BY id"
        with self._connect() as db:
            return [dict(row) for row in db.execute(query, params).fetchall()]

    def recover_interrupted_tool_executions(self, run_id=None) -> int:
        """Mark durable `running` rows unknown after an operator confirms a process restart."""
        with self._connect() as db:
            query = "SELECT id,run_id,task_id,agent_id,tool_name FROM tool_executions WHERE status='running'"
            params = ()
            if run_id is not None:
                query += " AND run_id=?"
                params = (run_id,)
            rows = db.execute(query, params).fetchall()
            for row in rows:
                db.execute("UPDATE tool_executions SET status='unknown',error='Process ended before result was recorded',finished_at=? WHERE id=? AND status='running'",
                           (utcnow(), row["id"]))
                self._event(db, "recovery", "tool_execution_recovered_unknown",
                            {"execution_id": row["id"], "tool": row["tool_name"]}, row["run_id"], row["task_id"])
            return len(rows)

    def decide_approval(self, approval_id: str, approved: bool, decided_by: str, note=""):
        note = redact_secrets(note)
        status = "approved" if approved else "denied"
        with self._connect() as db:
            db.execute("UPDATE approvals SET status=?,decided_at=?,decided_by=?,decision_note=? WHERE id=? AND status='pending'",
                       (status, utcnow(), decided_by, note, approval_id))
            if db.total_changes == 0:
                raise ValueError("Approval does not exist or is no longer pending")
            self._event(db, decided_by, "approval_decided", {"status": status, "note": note})

    def approval_granted(self, approval_id: str, operation: str | None = None, permission: str | None = None) -> bool:
        with self._connect() as db:
            row = db.execute("SELECT status,operation,permission,expires_at FROM approvals WHERE id=?", (approval_id,)).fetchone()
            return bool(row and row["status"] == "approved"
                        and (row["expires_at"] is None or row["expires_at"] > utcnow())
                        and (operation is None or row["operation"] == operation)
                        and (permission is None or row["permission"] == permission))

    def consume_approval(self, approval_id: str, operation: str, permission: str,
                         requested_by: str, run_id=None, task_id=None) -> None:
        with self._connect() as db:
            cursor = db.execute("UPDATE approvals SET status='consumed',decided_at=?,decided_by='tool_registry',decision_note='Consumed by one tool execution' WHERE id=? AND operation=? AND permission=? AND requested_by=? AND run_id IS ? AND task_id IS ? AND status='approved' AND (expires_at IS NULL OR expires_at>?)",
                                (utcnow(), approval_id, operation, permission, requested_by, run_id, task_id, utcnow()))
            if cursor.rowcount != 1:
                raise ValueError("Approval is not valid for this operation or has already been consumed")
            self._event(db, "tool_registry", "approval_consumed", {"operation": operation, "permission": permission, "run_id": run_id, "task_id": task_id}, run_id, task_id)

    def add_handoff(self, run_id: str, from_agent: str, to_agent: str, objective: str, context: str, task_id=None):
        objective, context = redact_secrets(objective), redact_secrets(context)
        with self._connect() as db:
            db.execute("INSERT INTO handoffs(run_id,from_agent,to_agent,objective,context,task_id,created_at) VALUES(?,?,?,?,?,?,?)",
                       (run_id, from_agent, to_agent, objective, context, task_id, utcnow()))
            self._event(db, from_agent, "handoff", {"to_agent": to_agent, "objective": objective}, run_id, task_id)

    def history(self, run_id: str | None = None) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM events WHERE run_id=? ORDER BY id" , (run_id,)).fetchall() if run_id else db.execute("SELECT * FROM events ORDER BY id").fetchall()
            return [dict(row) for row in rows]
