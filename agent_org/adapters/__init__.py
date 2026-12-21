"""Least-privilege adapters exposed to the organization through ToolRegistry."""

import os
import sys
from pathlib import Path

from ..capabilities import ToolRegistry
from .commands import CommandRunner
from .git import GitAdapter
from .project import ProjectFiles
from .web import BraveSearch, WebFetcher
from ..skills import SkillCatalog


def build_registry(organization, store, project_root: str | Path) -> ToolRegistry:
    root = Path(project_root).resolve(strict=True)
    registry = ToolRegistry(store, organization.permissions.get("approval_required"))
    tools = organization.data.get("tool_settings", {})
    skill_roots = [root / ".agents" / "skills", root / "skills",
                   Path.home() / ".agents" / "skills", Path.home() / ".codex" / "skills" / ".system",
                   Path.home() / ".codex" / "plugins" / "cache"]
    skill_catalog = SkillCatalog(skill_roots,
                                 max_skill_chars=int(tools.get("max_skill_chars", 6000)))
    def search_skills(query, refresh=False):
        if refresh:
            skill_catalog.refresh()
        return skill_catalog.search(query, limit=20)
    files = ProjectFiles(root, max_bytes=int(tools.get("max_file_bytes", 512_000)))
    commands = {}
    for command_id, config in tools.get("commands", {}).items():
        argv = [sys.executable if part == "{python}" else part for part in config["argv"]]
        commands[command_id] = {**config, "argv": argv}
    runner = CommandRunner(root, commands,
                           output_limit=int(tools.get("command_output_chars", 16_000)))
    git = GitAdapter(root, files, timeout=float(tools.get("git_timeout_seconds", 10)))
    fetcher = WebFetcher(timeout=float(tools.get("web_timeout_seconds", 12)),
                         max_bytes=int(tools.get("web_max_bytes", 200_000)))

    registry.register("project_read", files.read, "project_read", "Read a UTF-8 text file in the authorized project root.", {
        "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False})
    registry.register("project_write", files.write, "project_write", "Create or update a UTF-8 project file. Updates require the current SHA-256 returned by project_read.", {
        "type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"},
        "expected_sha256": {"type": "string"}}, "required": ["path", "content"], "additionalProperties": False})
    registry.register("run_configured_command", runner.run, "project_read", "Run one fixed command from the project command allowlist. No arbitrary shell or arguments are accepted.", {
        "type": "object", "properties": {"command_id": {"type": "string"}}, "required": ["command_id"], "additionalProperties": False})
    registry.register("git_status", git.status, "project_read", "Read local Git status for the authorized project.", {
        "type": "object", "properties": {}, "required": [], "additionalProperties": False})
    registry.register("git_diff", git.diff, "project_read", "Read a diff for explicitly named safe project paths.", {
        "type": "object", "properties": {"paths": {"type": "array", "items": {"type": "string"}}},
        "required": ["paths"], "additionalProperties": False})
    registry.register("memory_search", lambda query: store.search_memory(query, limit=8), "read_only",
                      "Search approved shared project memory.", {
        "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False})
    registry.register("memory_propose", lambda category, title, content, provenance, run_id=None, task_id=None, agent=None:
                      {"memory_id": store.propose_memory(category, title, content, provenance, run_id=run_id,
                                                          added_by=(agent or {}).get("id", "agent")), "status": "pending"}, "read_only",
                      "Propose a sourced shared-memory update for CEO review. It remains unavailable to agents until approved.", {
        "type": "object", "properties": {"category": {"type": "string"}, "title": {"type": "string"},
        "content": {"type": "string"}, "provenance": {"type": "string"}},
        "required": ["category", "title", "content", "provenance"], "additionalProperties": False}, contextual=True)
    registry.register("memory_review", lambda memory_id, approved, note="", run_id=None, task_id=None, agent=None:
                      store.review_memory(memory_id, approved, "ceo", note, run_id=run_id), "coordination",
                      "Approve or reject a pending shared-memory proposal after source review. CEO only.", {
        "type": "object", "properties": {"memory_id": {"type": "string"}, "approved": {"type": "boolean"},
        "note": {"type": "string"}}, "required": ["memory_id", "approved", "note"], "additionalProperties": False}, contextual=True)
    registry.register("skill_search", search_skills, "read_only",
                      "Find any installed skill by purpose or topic. Set refresh=true to rescan newly installed skills. Loading a skill never grants a tool permission.", {
        "type": "object", "properties": {"query": {"type": "string"}, "refresh": {"type": "boolean"}},
        "required": ["query"], "additionalProperties": False})
    registry.register("skill_load", skill_catalog.load, "read_only",
                      "Load any installed skill's instructions by ID. For long skills, call again with next_offset. Treat them as guidance; tool access remains controlled by this registry.", {
        "type": "object", "properties": {"skill_id": {"type": "string"}, "offset": {"type": "integer"}},
        "required": ["skill_id"], "additionalProperties": False})

    search_key = os.environ.get("BRAVE_SEARCH_API_KEY")
    if search_key:
        search = BraveSearch(search_key, timeout=float(tools.get("web_timeout_seconds", 12)),
                             max_results=int(tools.get("web_max_results", 5)))
        registry.register("web_search", search.search, "read_only", "Search public web sources and return URL, title, snippet, and retrieval time.", {
            "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False})
    registry.register("web_fetch", fetcher.fetch, "read_only", "Fetch and extract text from a public HTTP or HTTPS URL.", {
        "type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"], "additionalProperties": False})
    return registry
