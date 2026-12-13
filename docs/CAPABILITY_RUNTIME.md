# JARVIS capability runtime

## Runtime safety boundary

The runtime is deliberately separate from installation. An installed package remains
`installed_disabled` and is never launched automatically. This milestone adds a
fail-closed Linux runtime primitive; it does not yet connect package installation to
the active JARVIS tool registry.

- Linux only, requiring `bubblewrap` and usable unprivileged user namespaces.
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

Windows execution is intentionally disabled. CI now runs the runtime tests on a native
Windows runner and asserts that launch fails closed there. This is a regression gate,
not Windows sandbox support: a Windows Job Object plus restricted-token/AppContainer
policy must still be implemented and security-tested before runtime enablement.
This code does not yet provide a Windows sandbox, network allowlists, durable
runtime inventory, UI enable/disable controls, or registration into the main tool
executor. Do not remove the `installed_disabled` gate based on this primitive alone.

## Operational notes

The initial Linux profile is intentionally restrictive and may reject MCP servers
that need network access, write access, native libraries outside the mounted system
paths, or additional capabilities. Expand permissions only through explicit policy
design and adversarial tests, not by silently weakening the sandbox.
