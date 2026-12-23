# Phase 12D release polish

Base `ca21d3591e6e93ad66dc19839bac78128b03db5e` from `origin/main`. No preflight branch was advertised.

| Item | State |
| --- | --- |
| Legal and community | Complete |
| README | Complete |
| Architecture decisions | Complete |
| Reference and configuration drift | Complete |
| Evidence index | Complete |
| Mock client examples | Complete |
| Version and release workflow | Complete |
| Clean checkout quickstart CI | Complete |
| Repository hygiene and links | Complete |
| Local validation and exact-SHA hosted CI | In progress |

Existing material includes the README, architecture and demo guides, dashboard screenshots, changelog, security and operations documentation, OpenAPI export, one OpenAI client example, mock Compose overlay, qualification reports, and backend and dashboard CI.

Resume validation with the Linux Docker backend test profile, the Ruff and mypy
checks, the OpenAPI and configuration exports in check mode, the combined coverage
job, the dashboard workflow, the local Markdown links job and both README scripts.
Use the exact output of `git rev-parse HEAD` to look up hosted runs. No release
tags or GitHub releases are needed to validate this branch.

Local mock quickstart and smoke passed in a fresh Compose project. Dashboard
lint, TypeScript, schema drift, build and bundle checks passed, along with six
unit and five Compose-backed Playwright tests. Backend Ruff, formatting, strict
mypy and OpenAPI drift passed in Linux. Backend runtime and combined coverage
results are tracked separately from the mock smoke.
