# CEO-led multi-agent organization

The CEO / Orchestrator owns founder requests, assigns specialists, reviews evidence, and reports results. Specialist model tool calls pass through a central registry that enforces agent allowlists, permission levels, project scope, founder approvals, and SQLite audit logging.

## Run

Requires Python 3.10+ and an OpenAI-compatible chat completions API. The application uses only Python's standard library.

```sh
export OPENAI_API_KEY="your-key"
python3 team.py "Research and build a product feature"
python3 team.py --project-root /path/to/authorized/project "Fix the reported bug"
```

Optional public web search uses Brave Search:

```sh
export BRAVE_SEARCH_API_KEY="your-key"
```

Without that key, `web_search` is unavailable. `web_fetch` can still retrieve a supplied public URL. TLS verification stays enabled and uses the interpreter CA bundle or a system CA bundle. Public web requests reject local/private addresses and credential or email values in URLs/search queries.

## Agent tools

- Research, Strategy, Product, Marketing, Sales, Operations, Finance, and Support can search or fetch public sources. Research prompts require source URLs and separate evidence from assumptions.
- Engineering can read and write UTF-8 text files under the explicitly authorized project root. Writes are atomic, require the current file hash for updates, redact obvious credential patterns on reads, and cannot modify the organization policy file. Engineering cannot run terminal commands.
- QA can read project files, inspect explicit-path local Git diffs, and run fixed allowlisted test commands in Docker. Containers use no network, a read-only project mount/root filesystem, dropped capabilities, `no-new-privileges`, a non-root UID, resource limits, and a private temporary filesystem. Docker runs with `--pull=never`; a missing daemon or image causes a failure, never a host execution fallback.
- Git tools are local read-only status and diff. There are no commit, push, deployment, message-sending, or financial-operation tools.
- All agents automatically receive relevant installed skill guidance and can call `skill_search` and `skill_load` to use any installed skill at any time. Skill text cannot grant tool access or override a permission check.
- All roles can search approved shared memory and propose sourced updates. The CEO reviews proposals before approving them for future agent retrieval.

Tool calls are mediated by the model adapter and `ToolRegistry`; a model cannot provide an approval ID or invoke a tool absent from its role allowlist. External, financial, production, and destructive operations require a matching founder approval record. No such side-effecting adapter is currently registered.

## Project scope and commands

`--project-root` must name an existing directory. All project file operations and Git inspection are confined to that root. Commands are fixed `argv` lists in `agents.json`; the model cannot supply shell text or arbitrary command arguments. The test command runs from `/workspace` in an already available `python:3.13-slim` image, as UID 65534, with a stripped environment, timeout, bounded output, and limits for memory, CPU, and processes. It cannot write to the mounted project or reach the network. Set a different `sandbox_image` in the project-local command configuration only after that image has been provisioned and reviewed.

The prior macOS `sandbox-exec` backend has been removed. Docker is not started automatically and images are not downloaded. If Docker or the configured image is unavailable, QA receives a failed command result and engineering work remains unverified.

## Persistent state and audit

SQLite state lives at `data/team.sqlite3` and persists between sessions. It stores runs, task attempts, handoffs, approvals, verification records, shared memory, and each tool execution's role, tool, outcome, duration, sanitized request/result summaries, and error. A `running` audit row is committed before any callback starts; a process interruption leaves it visibly incomplete. After confirming the process has ended, run `python3 team.py --recover-interrupted-tools [RUN_ID]` to mark interrupted rows `unknown`. File contents, command output, credentials, and API keys are not written to tool audit records.

```sh
python3 team.py --history
python3 team.py --history RUN_ID
python3 team.py --memory-search "project decisions"
python3 team.py --memory-add decision "Database" "Use SQLite for task history" "founder-approved"
```

If a gated tool request appears in a report, its approval ID can be decided and the exact same action can be retried. Approval records bind agent, run, task, operation, exact sanitized payload, and a 15-minute expiry; they are consumed once:

```sh
python3 team.py --approve APPROVAL_ID
python3 team.py "repeat the task"
```

## Completion and verification

Engineering output alone does not complete an engineering task. QA must independently run the configured `unit_tests` command and provide successful command evidence; QA evidence then verifies the implementation dependency. The CEO must also finish its final review. Research can be verified from successfully fetched sources. Other roles remain `awaiting_verification` unless an independent verifier is configured.

## Tests

```sh
python3 -W error::ResourceWarning -m unittest discover -s tests -v
```

Tests cover permissions, approval binding/expiry/reuse, durable and recoverable audit records, secret redaction, path confinement, file writes, Git inspection, web search/fetch contracts, provider tool-call mediation, failure/timeouts, memory process restart, skill discovery and automatic loading across all 11 roles, and Engineering-to-QA orchestration. Docker boundary tests execute a real isolated container only when both a Docker daemon and the preloaded image are available; otherwise they skip without starting Docker or pulling an image. The live provider test is separate and requires both `OPENAI_API_KEY` and `RUN_LIVE_MODEL_TEST=1`. In the assessment environment, both live tests were unavailable (Docker daemon/image unavailable; no live model key/opt-in). Mocked provider protocol tests passed. The pre-existing public fetch test uses mocked HTTP.
