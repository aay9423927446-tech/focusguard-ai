# Existing system inventory

Inspected before the multi-agent upgrade.

## Files

- `README.md`: documents a Python CLI that calls an OpenAI-compatible endpoint.
- `agents.json`: defines Ben plus eleven starter specialist entries. Entries contain only IDs, names, short descriptions, and a few parent links.
- `team.py`: loads the role definitions, picks specialists from hardcoded substring groups, invokes each selected model call serially, and asks Ben to combine reports when multiple specialists match.

## Current behavior and gaps

- Requires `OPENAI_API_KEY`; endpoint and model can be configured by environment variables.
- Does not persist project memory, tasks, approvals, events, or agent outputs.
- Does not plan dependencies, run specialists in parallel, retry failures, or reassign work.
- Does not define task contracts, permission levels, tool scopes, or evidence required for completion.
- Exposes no external tools. Existing agent output is advisory text and is not execution evidence.
- Has no tests or package dependencies.

## Existing project capabilities

The project has no skill or tool registry. The workspace has Codex skills for AI agent systems, project verification, startup validation, technical research, and workflow automation. The upgrade should reference these skills and use available tools through adapters; it must not copy their functionality into duplicate project skills or alter global Codex configuration.

## Scope constraints

Keep implementation and durable state under this project. Preserve the existing CLI entry point and environment-based endpoint configuration. SQLite state is local to the project and should not store secrets.

## Phase 2 current integration inventory

- `agent_org/provider.py`: model adapter now supports OpenAI-compatible structured function calls while preserving `complete()` for plain text.
- `agent_org/capabilities.py`: central tool contract registry validates schemas, role tool allowlists, permission ranks, exact-payload approvals, and writes sanitized execution audit records.
- `agent_org/adapters/`: public web search/fetch, path-confined text file access, fixed-command execution, and local read-only Git inspection.
- `agent_org/skills.py`: indexes skill roots once per process, loads relevant instructions automatically, and supports explicit search/load by every agent.
- `agent_org/storage.py`: adds tool execution audit records and pending/approved/rejected memory proposal lifecycle using SQLite migration.
- `agent_org/orchestrator.py`: invokes registered tool calls, exposes dynamic skills to every agent, and requires QA command evidence before approving engineering dependencies.
- `team.py`: adds `--project-root` and connects the provider, registry, and orchestrator.

The suite verifies mocked search and model protocols, local Git, scoped project file work, and a real command run in a temporary test project. A live HTTPS fetch of `https://example.com` succeeded. The local Brave API key is absent, so live search was not run. The configured macOS QA sandbox is fail-closed but could not be applied by this managed execution host; its successful sandboxed behavior remains unverified here.
