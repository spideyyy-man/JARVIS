# JARVIS capability runtime

## Runtime safety boundary

The runtime is deliberately separate from installation. An installed package remains
`installed_disabled` and is never launched automatically. This milestone adds Linux
bubblewrap and Windows AppContainer launch adapters, but does not connect package
installation to the active JARVIS tool registry.

- The Linux adapter requires `bubblewrap` and usable unprivileged user namespaces.
- All namespaces are isolated, including the network namespace. Network access is denied.
- The package directory is mounted read-only; only an ephemeral `/tmp` is writable.
- The host Python executable is used in isolated mode (`-I`) and only the approved
  package directory is added to the module search path.
- CPU, address-space, file-size and open-file limits are applied as defense in depth.
  The OS sandbox remains the primary boundary.
- MCP stdout is read with a configured stream limit; oversized lines are rejected
  before JSON decoding. Shutdown signals the sandbox process group so child servers
  cannot remain running after the launcher exits.
- MCP stdio messages are bounded JSON-RPC lines. Startup performs initialize and
  tools/list; tool names and a restricted JSON Schema subset are validated.
- Tool calls must match the validated name and basic input schema. Tool results are
  explicitly marked untrusted and size-limited.
- The process is explicitly started/stopped by a caller; no startup hook or automatic
  activation is added.

## Not enabled yet

Windows now has an explicit AppContainer launch path. Each process receives a fresh
profile SID with zero requested capabilities, so it has no network capability. The
launcher grants that SID read/execute access only to the installed package and the
Python runtime, plus modify access to a private directory inside the AppContainer
profile. The installed package is not writable. A native Windows integration test
checks the AppContainer token, loopback denial, package write denial, private-temp
write access and termination of a spawned child process. A Windows Job Object is assigned while the process is suspended and
enforces a process-tree kill-on-close rule, total CPU-time budget, active-process cap,
job memory cap and CPU hard cap. Private-temp usage is monitored and the job is
terminated if it crosses its configured threshold; this is a polling guard, not a
filesystem quota.
The Windows adapter is still a security-sensitive first implementation and is not
enabled by default. It requires native Windows CI to pass on every change and a
manual review on the target Windows host before activation. It does not yet provide
network allowlists, durable runtime inventory, UI enable/disable controls, or
registration into the main tool executor.

## Owner-controlled runtime lifecycle

The capability runtime manager exposes an authenticated inventory at
`GET /api/capabilities/runtimes`. An owner can start an installed capability with
`POST /api/capabilities/requests/{id}/runtime/start` and a JSON body containing an
explicit dotted Python module entry point (for example, `{"module":"package.server"}`).
The owner can stop it with `POST /api/capabilities/requests/{id}/runtime/stop`.
The install directory and its `site-packages` child are revalidated before launch;
the module name is restricted to Python identifiers. Runtime state and discovered
tool metadata are persisted for health visibility; an unexpected leader-process exit
is surfaced as failed. A JARVIS restart marks any previously running runtime stopped
and never relaunches it. JARVIS shutdown stops
managed process trees.

The UI exposes the module entry point and separate Start/Stop controls only after
installation. A running runtime's discovered tools are displayed as inventory only:
they are not registered with the main JARVIS tool executor and cannot be called by
agents. Uninstall is blocked by both the UI and backend while the runtime is starting, running, or stopping; stop it first.
This is an explicit lifecycle/health milestone, not tool-executor integration.
Do not remove the `installed_disabled` gate based on this primitive alone.

## Operational notes

The initial Linux profile is intentionally restrictive and may reject MCP servers
that need network access, write access, native libraries outside the mounted system
paths, or additional capabilities. Expand permissions only through explicit policy
design and adversarial tests, not by silently weakening the sandbox.
