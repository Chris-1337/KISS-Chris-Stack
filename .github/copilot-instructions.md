# KISS-Chris-Stack

Read [AGENTS.md](../AGENTS.md) for repository rules and follow the [canonical KISS-Chris-Stack skill](../skills/kiss-chris-stack/SKILL.md) for workflow and evidence requirements. Preserve project approvals, trust boundaries, and enabled evaluation gates.

On Copilot hosts that support selecting or delegating to custom agents, use the separate [test](agents/kiss-stack-test.agent.md), [implementation](agents/kiss-stack-implementation.agent.md), and [evaluation](agents/kiss-stack-evaluation.agent.md) profiles for stack work. For Copilot code review, use repository instructions and relevant skills where the host supports them.

Treat Codex-native goals, MCP tools, plugin lifecycle and hooks, and native Wayfinder integration as host-dependent. Report a blocker when the selected workflow requires a capability the host lacks. Discovery remains unverified until demonstrated in a live Copilot session on the target surface. See the [Copilot support guide](../docs/GITHUB-COPILOT.md).
