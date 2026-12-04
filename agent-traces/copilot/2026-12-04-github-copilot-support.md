# GitHub Copilot repository support

## Goal and change

Expose KISS-Chris-Stack to GitHub Copilot through repository instructions, an agent skill, and separate test, implementation, and evaluation profiles. The entry points reuse the shared workflow so project rules stay in one place. The compatibility guide records which Copilot capabilities GitHub documents and which still require host evidence.

- `.github/copilot-instructions.md` and `.github/skills/kiss-chris-stack/SKILL.md` direct Copilot to `AGENTS.md` and the existing stack skill.
- `.github/agents/kiss-stack-{test,implementation,evaluation}.agent.md` describe the three role boundaries.
- `docs/GITHUB-COPILOT.md` records surface support and host limits. `tests/test_copilot_support.py` checks the entry points, role profiles, and compatibility claims.

## Independent verification

Branch `codex/github-copilot-support` was evaluated at base commit `d15bf912cde1ff3846f533bc333710222fdc3f15` with task-owned dirty SHA-256 `182e3048a5246bd398f7720aad359ad520b5a61ce520aad3e7147d17c3e2a931`. The results below cover that pre-trace fingerprint. This trace was added after the scan.

| Criterion | Observed result |
| --- | --- |
| Copilot repository contract | All 7 checks in `tests/test_copilot_support.py` passed. |
| Windows regression suite | 941 passed and 9 skipped. |
| Supplemental cloud tests and Node hook coverage | 68 supplemental tests passed. Node hook line coverage measured 96.29%. |
| Repository SonarQube gate | Task `e61a0b79-e942-4fee-91b4-ad98d5af61e7`, analysis `350318a9-7d88-42c3-93aa-3843e720ae5c`. All 10 gate conditions passed with zero bugs, vulnerabilities, code smells, or accepted issues. |

Local evidence is retained in `.sonar-evidence/copilot-evaluation.json` and `.scannerwork/report-task.txt`.

## Remaining verification

Live discovery and role-profile loading remain unverified in Copilot IDE, CLI, cloud agent, and code review sessions. GitHub.com and its pull request review service cannot use this unpublished local branch. Copilot support for Codex-native goals, tools, role dispatch, and plugin lifecycle remains unverified. This change introduced no MCP connection, credential, service deployment, or repository publication.
