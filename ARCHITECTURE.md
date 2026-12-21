# Multi-agent organization architecture

## CEO and handoffs

The CEO / Orchestrator owns founder requests and final review. It routes configurable tasks, schedules independent tasks in parallel, resolves dependencies, retries failures, reassigns to configured fallbacks, and escalates exhausted work. Agents communicate through persisted task handoffs. Completion requires a passing verification record and a successful CEO review.

## Tool-call path

The OpenAI-compatible provider now supports structured function calls. Each call goes through `ToolRegistry` for schema validation, role allowlisting, permission checks, exact-payload approval matching, and audit recording before its adapter runs. Tool output returns to the calling agent; sensitive credentials are never supplied as model tool arguments.

The registered adapters are:

| Adapter | Contract and boundary | Allowed roles |
|---|---|---|
| `web_search` | Optional Brave Search API; query returns title, URL, snippet, and retrieval time. Requires `BRAVE_SEARCH_API_KEY` in the process environment. | Strategy, Research, Product, Marketing, Sales, Operations, Finance, Support |
| `web_fetch` | Fetch public HTTP(S) URL, reject private/internal destinations and credential-bearing URLs, verify TLS, limit body size/time, extract visible text, and return source metadata. | Strategy, Research, Product, Marketing, Sales, Operations, Finance, Support |
| `project_read` / `project_write` | UTF-8 text files beneath the founder-selected project root. Reject traversal, symlink escapes, credential-like filenames, and policy-file writes. Writes are atomic and updates require a content hash. | Engineering (read/write); QA (read only) |
| `run_configured_command` | Runs a named fixed `argv` from `tool_settings.commands` in a local, pre-provisioned Docker image with `--pull=never`; no model-supplied shell, executable, or arguments. Enforces no network, read-only root filesystem and project mount, dropped capabilities, no-new-privileges, non-root UID, memory/CPU/PID limits, private `/tmp`, timeout, output cap, and sanitized environment. No socket is mounted in the container. | QA |
| `git_status` / `git_diff` | Local read-only inspection; diff requires explicit safe project paths. External diff and text conversion are disabled. | Engineering, QA |
| `memory_search` / `memory_propose` / `memory_review` | Query approved SQLite memory, propose sourced entries as pending, and let the CEO approve/reject proposals for future retrieval. | All agents search/propose; CEO reviews |
| `skill_search` / `skill_load` | Search installed skill metadata and load any installed skill instruction on demand. Relevant skill text is also loaded automatically per role/task. A skill cannot add tools or permissions. | Every role, including CEO |

The policy registry is the sole tool gateway. Unknown tools, invalid schemas, denied permissions, and approval-required requests are logged. Sensitive approvals bind the exact tool, permission, requesting agent, run, task, and sanitized exact payload. They expire after 15 minutes by default and are atomically consumed once. A model cannot supply an approval ID.

## Research evidence and QA

Research instructions require citations for tool-backed claims and a separate list of assumptions or unknowns. Web tools return source URLs and retrieval timestamps. QA is assigned downstream of Engineering. The QA task can run only its configured checks and inspect project files; successful command results are retained as evidence. That evidence verifies both QA and its awaiting Engineering dependency. An LLM assertion without an executed check cannot complete work.

Research tasks require a successful source fetch to be auto-verified. Strategy and business-planning tasks remain awaiting verification unless a suitable independent verifier is configured.

## Scope, credentials, and approval

The organization config lives with the runner, while `--project-root` selects the only tree available to project-file and Git adapters. The engineering file adapter denies writes to the organization policy file. Engineering has no command execution tool. QA uses Docker-only fixed commands, strips credential-named environment variables, caps output, and fails closed if Docker or its preloaded image is unavailable. The former `sandbox-exec` approach depended on a deprecated macOS facility that does not support third-party custom sandboxes.

API keys stay in environment variables and are used only in provider request headers. The Brave key is not sent to the model. File, web, skill, memory, approval, and audit text receives common credential redaction. Audit rows summarize file and command payloads with hashes rather than retaining their raw contents.

No message-sending, financial, deployment, Git push, or destructive tool is registered. The central registry requires a matching founder approval before any registered tool with `external_action`, `financial`, `production`, or `destructive` permission can execute.

## Shared state and audit

SQLite is the durable source for run, task, attempt, handoff, approval, memory, verification, tool-execution, and event history. Approved memory alone is retrieved by agents. Agent proposals stay pending until the CEO reviews them. Tool invocation first commits a `running` execution row and start event; only then may the adapter callback begin. Completion updates that same row. If the process ends before finalization, the record remains `running` and can be explicitly marked `unknown` with `--recover-interrupted-tools [RUN_ID]` after confirming the process stopped. A crash cannot be represented as success.

## Verification and limits

The suite includes unit tests for adapter contracts, role permissions, approval binding/expiry/reuse, write-ahead audit and interrupted-call recovery, memory persistence across a process restart, and skill discovery/loading across all 11 roles. The Engineering-to-QA orchestration test uses a controlled command callback; a separate test executes real Docker isolation boundaries (read-only project and no network) only when Docker and the configured image are already available. In this environment, that test skipped because the daemon/image were unavailable. No Docker startup or image pull was attempted. A separate opt-in live provider tool-call test requires an API key and `RUN_LIVE_MODEL_TEST=1`; it skipped because no key/opt-in was present. Mocked provider protocol tests passed. No live provider success is claimed.

Docker is not available as a running service in this environment, so the actual container boundary and live QA test command remain unverified here. Configure and start Docker only through founder-approved host operations, then provision the configured `python:3.13-slim` image separately and rerun the integration test. A live model call also remains pending an explicitly configured provider credential and opt-in. The environment has no `BRAVE_SEARCH_API_KEY`, so Brave Search is unavailable.
