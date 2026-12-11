# Settings: one <name>.json fragment per piece (permissions, statusline, ...), merged into a runtime settings file.

A Codex-only piece uses a sole top-level `codex` object. It is validated for
both tools, omitted from Claude settings, and rendered into Codex config.toml.
Allowed keys are `model`, `model_reasoning_effort`, `service_tier`, `agents`
(`default_subagent_model`, `default_subagent_reasoning_effort`), `tui` (only
`status_line`: a nonempty list of built-in footer item IDs such as `context-used`;
Codex has no command status line, and its experimental MCP provider stays out), and `mcp_servers`.
Each MCP server accepts only `command`, `args`, `url`, `env`: exactly one
executable command or HTTPS URL (HTTP only for `localhost`, `127.0.0.1`, or
`::1`), with argument arrays and per-process string environment maps for
commands. A shell as the direct command and extra fields are rejected. The
direct command also cannot be one of these process wrappers: `env`, `xargs`,
`nohup`, `nice`, `timeout`, `stdbuf`, `sudo`, `doas`. These are schema checks,
not a sandbox or security boundary: an allowed executable can still run
arbitrary code, including invoking a shell. Only the trusted global `catalog/settings/` may supply Codex-scoped
pieces; local overrides and project-supplied pieces are rejected. That source
restriction is the trust boundary. Project settings remain restricted to
additive deny/ask permissions. The chrome-devtools catalog arguments disable
usage statistics and Performance CrUX requests by default.
The full recipe selects codex-preferences and codex-mcp; other recipes do not.
The private game-development profile also selects game-dev-mcp, which adds the
version-pinned Sculta server only to that profile's Codex runtime.
Approval reviewer, project-doc budget, sandbox and machine integrations are
intentionally outside this allowlist.
