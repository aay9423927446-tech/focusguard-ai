"""Load and validate the organization and configurable keyword router."""

import json
from pathlib import Path


class ConfigError(ValueError):
    pass


class Organization:
    def __init__(self, data: dict):
        self.data = data
        self.coordinator = data["coordinator"]
        self.agents = {agent["id"]: agent for agent in data["agents"]}
        self.execution = data.get("execution", {})
        self.permissions = data.get("permissions", {})
        self._validate()

    @classmethod
    def load(cls, path: str | Path) -> "Organization":
        try:
            return cls(json.loads(Path(path).read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError, KeyError) as exc:
            raise ConfigError(f"Could not load organization config: {exc}") from exc

    def _validate(self) -> None:
        if not self.agents:
            raise ConfigError("At least one specialist is required")
        if len(self.agents) != len(self.data["agents"]):
            raise ConfigError("Agent IDs must be unique")
        known_tools = {"model", "web_search", "web_fetch", "project_read", "project_write",
                       "run_configured_command", "git_status", "git_diff", "memory_search",
                       "memory_propose", "memory_review", "skill_search", "skill_load"}
        for agent_id, agent in self.agents.items():
            if not agent.get("role") and not agent.get("responsibilities"):
                raise ConfigError(f"Agent {agent_id} needs responsibilities")
            if not agent.get("outputs"):
                raise ConfigError(f"Agent {agent_id} needs expected outputs")
            unknown_tools = set(agent.get("tools", [])) - known_tools
            if unknown_tools:
                raise ConfigError(f"Unknown tools for {agent_id}: {sorted(unknown_tools)}")
            if agent.get("permission_level", "read_only") not in self.permissions.get("levels", []):
                raise ConfigError(f"Unknown permission level for {agent_id}")
            for fallback in agent.get("fallbacks", []):
                if fallback not in self.agents:
                    raise ConfigError(f"Unknown fallback {fallback} for {agent_id}")
        for route in self.data.get("routing", []):
            if not route.get("keywords") or not route.get("agents"):
                raise ConfigError(f"Route {route.get('id', '<unnamed>')} needs keywords and agents")
            missing = set(route["agents"]) - self.agents.keys()
            if missing:
                raise ConfigError(f"Route {route.get('id')} references unknown agents: {sorted(missing)}")
        command_ids = set(self.data.get("tool_settings", {}).get("commands", {}))
        missing_commands = set(self.data.get("verification", {}).get("required_commands", [])) - command_ids
        if missing_commands:
            raise ConfigError(f"Verification references unknown commands: {sorted(missing_commands)}")

    def route(self, objective: str, requested: list[str] | None = None) -> tuple[list[str], str]:
        if requested:
            unknown = set(requested) - self.agents.keys()
            if unknown:
                raise ConfigError(f"Unknown requested agents: {sorted(unknown)}")
            return list(dict.fromkeys(requested)), "founder-selected"
        text = objective.casefold()
        matches = [route for route in self.data.get("routing", [])
                   if any(keyword.casefold() in text for keyword in route["keywords"])]
        selected = list(dict.fromkeys(agent_id for route in matches for agent_id in route["agents"]))
        if not selected:
            selected = ["strategy"] if "strategy" in self.agents else [next(iter(self.agents))]
        kinds = list(dict.fromkeys(route.get("task_kind", "general") for route in matches))
        return selected, ",".join(kinds) if kinds else "general"
