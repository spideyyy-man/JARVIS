# External Worker Health Checks — Stage 1

Status: Implemented in `feature/jarvis-worker-health-checks`. Focused tests pass; full regression is not yet green.

## Scope

This stage exposes read-only health information for the installed Claude Code, Gemini CLI and Antigravity CLI executables. It does **not** dispatch work, start an agent session, grant permissions, or write to project files.

Authenticated endpoint:

`GET /api/workers/health`

The endpoint uses JARVIS's existing API-token middleware. It runs fixed version probes and returns:
- executable presence and parsed version;
- probe status and readiness;
- host available memory, CPU sample and known heavy local model/build process names;
- an explicit `dispatch_enabled: false` flag.

## Process and privacy boundaries

- Executable names and arguments are fixed in code: `claude --version`, `gemini --version`, and `agy --version`.
- The executable is resolved through PATH; subprocess invocation uses an argument list with `shell=False`.
- Probes have a 5-second timeout, no stdin, a temporary working directory and a minimal environment allowlist.
- Raw stdout/stderr, environment values, credentials, auth files and account configuration are never returned or logged.
- Authentication is deliberately **not checked** in Stage 1; `auth_status` is `not_checked`.
- Major-version policy is fail-closed against the currently observed CLI majors (Claude 2, Gemini 0, Antigravity 1). A major-version change needs review before it is considered supported.
- No worker process is started or stopped by the health endpoint.

## Resource gate

A runtime is marked ready only when:
- its executable exists;
- its version probe succeeds and matches the reviewed major version;
- at least 3.5 GiB of physical memory is available; and
- no known heavy local workload process is active (Ollama, llama-server, LM Studio or Blender).

A blocked status is informational. The endpoint does not kill processes or try to free memory.

## Current host observation

At the latest successful health probe:
- Claude Code: 2.1.332 detected
- Gemini CLI: 0.71.1 detected
- Antigravity CLI: 1.5.16 detected
- Available memory: 3.22 GiB
- Known heavy local workload processes: none
- Overall resource readiness: blocked (below the 3.5 GiB threshold)
- Dispatch: disabled

Ollama's desktop app and server were subsequently stopped with the user's permission. The app had restarted its server once after the initial stop. No external worker was launched.

## Verification

- Baseline before implementation: 586 passed, 3 skipped in 194.38s.
- Stage-specific health tests: 10 passed.
- Focused API/regression selection: 18 passed.
- Full post-change suite: reached 96%, then the Python 3.13 process terminated with Windows fatal exception `0x80000003` during garbage collection inside FastAPI endpoint inspection in an existing workspace-projects test. No pytest summary was produced. This is not counted as a pass; root cause remains unconfirmed.
- `compileall` and `git diff --check`: passed.

See `EXTERNAL-WORKER-HEALTH-STAGE1-TEST-REPORT.md` for exact test evidence.
