"""Tool contracts, permission checks, approval matching, and execution audit."""

import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from .secrets import redact_secrets


class PermissionDenied(PermissionError):
    pass


class ApprovalRequired(PermissionDenied):
    def __init__(self, approval_id: str, message: str):
        super().__init__(f"{message}. Founder approval ID: {approval_id}")
        self.approval_id = approval_id


LEVELS = {"read_only": 0, "project_read": 1, "project_write": 2,
          "coordination": 2, "external_action": 3, "financial": 3,
          "production": 3, "destructive": 3}


def _hash_text(value: str) -> dict:
    encoded = value.encode("utf-8", errors="replace")
    return {"bytes": len(encoded), "sha256": hashlib.sha256(encoded).hexdigest()}


def safe_summary(value, key=""):
    """Keep useful metadata in audit rows while omitting secrets and file contents."""
    lowered = key.casefold()
    if any(marker in lowered for marker in ("password", "secret", "token", "api_key", "authorization", "credential")):
        return "[redacted]"
    if isinstance(value, dict):
        return {str(k): safe_summary(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe_summary(item, key) for item in value[:50]]
    if isinstance(value, str):
        if any(marker in lowered for marker in ("content", "body", "stdout", "stderr", "output", "html")):
            return _hash_text(value)
        value = redact_secrets(value)
        return value[:300] if len(value) <= 300 else {"preview": value[:120], **_hash_text(value)}
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:300]


class ToolRegistry:
    """Only registered and role-allowed tools can run; every attempt is audited."""

    def __init__(self, store=None, approval_required=None):
        self.store = store
        self.approval_required = set(approval_required or ("external_action", "financial", "production", "destructive"))
        self._tools = {}

    def register(self, name, callback, permission="read_only", description="", parameters=None, contextual=False):
        if name in self._tools:
            raise ValueError(f"Tool already registered: {name}")
        self._tools[name] = {"callback": callback, "permission": permission,
                             "description": description or name,
                             "parameters": parameters or {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
                             "contextual": contextual}

    def available_for(self, agent: dict) -> list[str]:
        return [name for name in agent.get("tools", []) if name in self._tools]

    def specifications_for(self, agent: dict) -> list[dict]:
        return [{"type": "function", "function": {"name": name, "description": self._tools[name]["description"],
                 "parameters": self._tools[name]["parameters"]}} for name in self.available_for(agent)]

    def invoke(self, name, arguments: dict, agent: dict, run_id=None, task_id=None):
        store = self.store
        if store is None:
            raise PermissionDenied("Tool execution requires an audit store")
        safe_args = safe_summary(arguments)
        request_summary = json.dumps(safe_args, sort_keys=True, ensure_ascii=False)
        payload_hash = hashlib.sha256(json.dumps(arguments, sort_keys=True, separators=(",", ":"),
                                                 ensure_ascii=False).encode("utf-8")).hexdigest()
        started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        tick = time.monotonic()
        status, result_summary, error = "denied", "", ""
        # This transaction commits before validation or any adapter callback. A process
        # crash therefore leaves a visible `running` row that recovery can mark unknown.
        execution_id = store.begin_tool_execution(agent.get("id", "unknown"), name,
                                                  request_summary, run_id, task_id)
        try:
            if name not in self._tools:
                raise PermissionDenied(f"Tool adapter is unavailable: {name}")
            if name not in agent.get("tools", []):
                raise PermissionDenied(f"Agent {agent.get('id', agent.get('name'))} is not allowed to use {name}")
            definition = self._tools[name]
            required = definition["permission"]
            role_level = LEVELS.get(agent.get("permission_level", "read_only"), -1)
            required_level = LEVELS.get(required, 99)
            if role_level < required_level:
                raise PermissionDenied(f"Agent permission {agent.get('permission_level')} cannot use {required} tool")
            self._validate_arguments(arguments, definition["parameters"])
            if required in self.approval_required:
                agent_id = agent.get("id", "unknown")
                approval = store.find_approval(name, required, request_summary, agent_id, run_id, task_id, payload_hash)
                if approval and approval["status"] == "denied":
                    raise PermissionDenied(f"Founder previously denied this {name} operation")
                if approval and approval["status"] == "approved":
                    store.consume_approval(approval["id"], name, required, agent_id, run_id, task_id)
                else:
                    approval_id = approval["id"] if approval and approval["status"] == "pending" else store.request_approval(
                        name, required, request_summary, agent_id, run_id, task_id,
                        payload_hash=payload_hash)
                    raise ApprovalRequired(approval_id, f"Founder approval required for {name}")
            callback_arguments = dict(arguments)
            if definition["contextual"]:
                callback_arguments.update(run_id=run_id, task_id=task_id, agent=agent)
            result = definition["callback"](**callback_arguments)
            status = "succeeded"
            result_summary = json.dumps(safe_summary(result), sort_keys=True, ensure_ascii=False)
            return result
        except ApprovalRequired as exc:
            status, error = "approval_required", str(exc)
            raise
        except Exception as exc:
            status, error = "failed" if not isinstance(exc, PermissionDenied) else "denied", str(exc)[:500]
            raise
        finally:
            duration = int((time.monotonic() - tick) * 1000)
            store.finish_tool_execution(execution_id, status, result_summary, error, duration)

    @staticmethod
    def _validate_arguments(arguments, schema):
        if not isinstance(arguments, dict):
            raise ValueError("Tool arguments must be a JSON object")
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        missing = [key for key in required if key not in arguments]
        if missing:
            raise ValueError(f"Missing tool arguments: {', '.join(missing)}")
        if schema.get("additionalProperties") is False:
            unknown = set(arguments) - properties.keys()
            if unknown:
                raise ValueError(f"Unknown tool arguments: {', '.join(sorted(unknown))}")
        types = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}
        for key, value in arguments.items():
            kind = properties.get(key, {}).get("type")
            expected = types.get(kind)
            if expected and (not isinstance(value, expected) or (kind == "integer" and isinstance(value, bool))):
                raise ValueError(f"Tool argument {key} must be {kind}")


def resolve_skills(skill_ids: list[str], roots: list[str | Path]) -> dict[str, str | None]:
    """Compatibility lookup for explicit skill IDs; use SkillCatalog for discovery."""
    found = {}
    for skill_id in skill_ids:
        path = next((Path(root) / skill_id / "SKILL.md" for root in roots
                     if (Path(root) / skill_id / "SKILL.md").is_file()), None)
        found[skill_id] = str(path) if path else None
    return found


def require_approval(permission: str, approval_required: list[str]) -> bool:
    return permission in set(approval_required)
