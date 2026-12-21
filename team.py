"""CLI for the persistent CEO-led multi-agent organization."""

import argparse
import asyncio
import json
from pathlib import Path

from agent_org.adapters import build_registry
from agent_org.config import Organization
from agent_org.orchestrator import Orchestrator
from agent_org.provider import OpenAICompatibleProvider
from agent_org.storage import Store


ROOT = Path(__file__).resolve().parent


def main(argv=None):
    parser = argparse.ArgumentParser(description="CEO-led project agent organization")
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument("--history", nargs="?", const="", metavar="RUN_ID", help="Print audit history, optionally scoped to a run")
    commands.add_argument("--memory-search", metavar="QUERY", help="Search persistent project memory")
    commands.add_argument("--memory-add", nargs=4, metavar=("CATEGORY", "TITLE", "CONTENT", "PROVENANCE"), help="Add a sourced project memory item")
    commands.add_argument("--approve", metavar="APPROVAL_ID", help="Explicitly approve a pending operation as founder")
    commands.add_argument("--deny", metavar="APPROVAL_ID", help="Deny a pending operation as founder")
    commands.add_argument("--recover-interrupted-tools", nargs="?", const="", metavar="RUN_ID",
                          help="Mark durable running tool records unknown after confirming their process ended")
    parser.add_argument("--agent", action="append", dest="agents", help="Explicitly assign an agent (repeatable)")
    parser.add_argument("--project-root", type=Path, help="Explicit project directory agents may access; defaults to this project")
    parser.add_argument("objective", nargs="*", help="Task objective for the CEO")
    args = parser.parse_args(argv)

    store = Store(ROOT / "data" / "team.sqlite3")
    if args.history is not None:
        for event in store.history(args.history or None):
            print(json.dumps(event, ensure_ascii=False))
        return 0
    if args.memory_search is not None:
        for item in store.search_memory(args.memory_search):
            print(json.dumps(item, ensure_ascii=False))
        return 0
    if args.memory_add:
        memory_id = store.add_memory(*args.memory_add)
        print(f"Saved memory {memory_id}")
        return 0
    if args.approve:
        store.decide_approval(args.approve, True, "founder", "Approved through CLI")
        print(f"Approved {args.approve}")
        return 0
    if args.deny:
        store.decide_approval(args.deny, False, "founder", "Denied through CLI")
        print(f"Denied {args.deny}")
        return 0
    if args.recover_interrupted_tools is not None:
        count = store.recover_interrupted_tool_executions(args.recover_interrupted_tools or None)
        print(f"Marked {count} interrupted tool execution(s) unknown")
        return 0
    if not args.objective:
        parser.error("provide an objective, or choose a management command")

    organization = Organization.load(ROOT / "agents.json")
    project_root = (args.project_root or ROOT).resolve(strict=True)
    if not project_root.is_dir():
        parser.error("--project-root must be an existing directory")
    registry = build_registry(organization, store, project_root)
    result = asyncio.run(Orchestrator(organization, store, OpenAICompatibleProvider(),
                                     tool_registry=registry, project_root=project_root).run(" ".join(args.objective), args.agents))
    print(result["report"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
