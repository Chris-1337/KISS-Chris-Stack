# GitHub Copilot support

This repository exposes KISS-Chris-Stack through repository instructions in `.github/copilot-instructions.md` and the `kiss-chris-stack` agent skill in `.github/skills/kiss-chris-stack/SKILL.md`. These entry points direct Copilot to `AGENTS.md` and the shared stack workflow in `skills/kiss-chris-stack/SKILL.md`.

## Capability matrix

The table summarizes documented GitHub Copilot capabilities as of 2026-12-04. IDE support varies by editor, feature, and extension version. [GitHub customization matrix](https://docs.github.com/en/copilot/reference/customization-cheat-sheet) · [Instruction support by client](https://docs.github.com/en/copilot/reference/custom-instructions-support) · [Instruction scopes](https://docs.github.com/en/copilot/concepts/prompting-and-context/custom-instructions)

| Copilot surface | Repository instructions | Agent skills | MCP | Custom agents |
| --- | --- | --- | --- | --- |
| VS Code Chat / agent mode | Repository-wide, path-specific, and `AGENTS.md` | Project skills such as `.github/skills/*/SKILL.md` | Copilot harness reads `.mcp.json` at the workspace root or the user configuration at `~/.copilot/mcp-config.json` by default. [VS Code MCP configuration](https://code.visualstudio.com/docs/agents/reference/mcp-configuration#_configure-mcp-for-copilot) | Repository profiles under `.github/agents/` |
| Copilot CLI | Repository-wide, path-specific, and `AGENTS.md` | Project skills such as `.github/skills/*/SKILL.md` | CLI configuration, including `~/.copilot/mcp-config.json` or `.github/mcp.json` | Repository profiles under `.github/agents/` |
| Copilot cloud agent on GitHub.com | Repository-wide, path-specific, and `AGENTS.md` | Project skills such as `.github/skills/*/SKILL.md` | Repository Copilot settings on GitHub.com | Repository profiles under `.github/agents/` |
| Copilot code review | GitHub.com pull request review supports repository-wide, path-specific, and `AGENTS.md` instructions. VS Code code review lists repository-wide instructions. | Relevant repository skills can be used in GitHub.com pull request review | GitHub.com pull request review can use MCP tools from repository Copilot settings when allowed | Selectable custom agent profiles are unverified for the built-in review feature |

Repository-wide instructions use `.github/copilot-instructions.md`. Path-specific instructions use `.github/instructions/**/*.instructions.md`. GitHub.com Chat lists repository-wide instructions. [Instruction support by client](https://docs.github.com/en/copilot/reference/custom-instructions-support)

Copilot CLI requires an installed, signed-in client and a trusted working directory. Organization-provided access can require an enabled CLI policy. MCP access depends on client configuration, permissions, and any applicable organization policy. GitHub.com cloud and review availability also depends on the account and repository settings. [Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/use-copilot-cli/overview) · [CLI skills](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-skills) · [CLI MCP](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers) · [Cloud agent customization](https://docs.github.com/en/copilot/how-tos/copilot-on-github/customize-copilot/customize-cloud-agent) · [Copilot MCP](https://docs.github.com/en/copilot/concepts/customizations/mcp) · [Copilot code review](https://docs.github.com/en/copilot/concepts/agent-capabilities/agent-powered-workflows-and-operations/code-review)

## KISS-Chris-Stack verification

Support for Codex-native goals, native tools and role dispatch, and the Codex marketplace plugin lifecycle and hooks is unverified in Copilot. The repository entry points supply workflow guidance. Actual tool availability and execution depend on the host. [Codex plugin lifecycle](adr/0002-codex-marketplace-und-lifecycle.md) · [Host test protocols](HOST-TESTS.md)

File and contract checks verify repository paths and content. Installed host discovery requires a live session on the target Copilot surface and observable evidence that it loaded the instruction or skill. Verify an MCP tool call, custom agent, or review behavior separately when claiming that capability. The project feedback records contain no Copilot-specific observations. [Project feedback records](../agent-traces/user-feedback/README.md)
