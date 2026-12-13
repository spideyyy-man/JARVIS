# JARVIS capability management

## Current lifecycle

1. Discovery reads the in-process tool registry and known MCP configuration files as data. It never launches configured commands.
2. An install request is validated and persisted as `pending`.
3. The owner reviews the request in the approval tray and chooses **Approve plan** or **Reject**.
4. A separately clicked **Install verified wheel** action is accepted only for an approved request.
5. The initial installer downloads one exact-version wheel from the canonical PyPI index, verifies its SHA-256 digest, checks wheel metadata, then unpacks it into `<JARVIS data directory>/capabilities/<request id>`.
6. The installed package is recorded as `installed_disabled`. It is not added to PATH, globally installed, imported into the JARVIS process, or launched.

## First adapter limits

- Python wheels only; canonical source must be `https://pypi.org/simple`.
- JARVIS can query official PyPI metadata for an exact release and propose a non-yanked universal wheel with its SHA-256 digest.
- Exact distribution version and SHA-256 digest are mandatory.
- Platform-specific wheels, source distributions, multiple candidate wheels, oversized wheels, packages declaring dependencies, startup hooks, unsafe archive paths, symbolic links, and packages with mismatched metadata are rejected.
- The installer invokes pip with argument arrays and `shell=False`, strips unrelated environment variables, uses isolated pip configuration, downloads wheels only, and installs offline with `--require-hashes` and `--no-deps`.
- No administrator elevation or global environment modification.
- A failed verification does not publish files into the managed install directory.

## Not implemented yet

- Automatic hash discovery and provenance attestations.
- Dependency graph resolution with separately pinned/approved hashes.
- Windows OS-level sandboxing (restricted token/AppContainer + Job Object) and a tested Windows runtime.
- Runtime inventory, owner-controlled enable/disable UI, and registration into the main JARVIS tool executor.
- Uninstall/rollback UI and recovery after power loss.
- npm, binaries, browser extensions, and other package ecosystems.

A Linux bubblewrap-only MCP runtime primitive is documented in [CAPABILITY_RUNTIME.md](CAPABILITY_RUNTIME.md). It is not wired into the main tool executor. Windows remains fail-closed. Do not treat an `installed_disabled` package as a usable JARVIS capability until platform isolation, permission enforcement, health checks, owner-controlled activation, and tool registration are implemented and tested.


## Recovery and removal

Interrupted `installing` requests are marked `failed` on manager initialization.
Only partial directories beneath the JARVIS-managed capability root are cleaned;
a new install requires a fresh owner approval. A completed managed install can be
removed through the authenticated uninstall endpoint only with an explicit
`confirm: true` request. Removal is restricted to the exact recorded request
directory beneath the managed root. This does not remove packages installed
outside JARVIS and does not enable or stop an MCP process.
