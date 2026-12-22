# Stage 1 Health-Only Verification Report

Date: 2026-11-29
Branch: `feature/jarvis-worker-health-checks`
Worktree: `D:\spideyy\_worktrees\jarvis-stage1`

## Results

| Check | Result |
|---|---:|
| Pre-change full baseline | 586 passed, 3 skipped |
| New health module tests | 10 passed |
| Focused API + health + workspace regression selection | 18 passed |
| Python compileall | PASS |
| Git diff whitespace check | PASS |
| Full post-change regression | INCOMPLETE — Windows fatal exception at 96% |

## Baseline

Command:

`python -m pytest -q backend/tests`

Result: `586 passed, 3 skipped in 194.38s`.

Saved output: `D:\spideyy\_backups\jarvis-pre-stage1-20261129-1805\baseline-tests.txt`.

## Focused tests

Health tests:

`python -m pytest -q tests/test_external_worker_health.py`

Result after final policy changes: included in the focused selection below.

Focused selection:

`python -m pytest -q tests/test_external_worker_health.py tests/test_api.py tests/test_workspace_projects.py::test_the_icon_api_has_pause_sound_and_project_windows`

Result: `18 passed in 8.29s`.

Saved implementation tests output: `D:\spideyy\_backups\jarvis-pre-stage1-20261129-1805\stage1-tests.txt`.

## Full regression failure

The post-change full suite reached 96%, then the Python 3.13 process terminated with:

`Windows fatal exception: code 0x80000003`

The stack was in garbage collection while FastAPI inspected an endpoint's source, during the existing test:

`tests/test_workspace_projects.py::test_the_icon_api_has_pause_sound_and_project_windows`

No ordinary pytest assertion failure was printed, but no final pytest summary was produced. The focused run of that same workspace-projects test subsequently passed. Available RAM measured shortly after the crash was 2.16 GiB; this may have contributed, but the cause is not proven.

Do not describe the full post-change suite as passing. Re-run it when the host has adequate memory headroom, and investigate the fatal runtime exception if it recurs.

## Live host probe

The health endpoint's underlying snapshot detected:
- Claude Code 2.1.332
- Gemini CLI 0.71.1
- Antigravity CLI 1.5.16
- 3.22 GiB available memory
- no known heavy model process after Ollama was stopped

Readiness was correctly blocked because available memory was below 3.5 GiB. Authentication is not probed in Stage 1. No worker was started.
