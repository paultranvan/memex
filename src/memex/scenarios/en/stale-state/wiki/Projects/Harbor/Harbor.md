---
type: project
title: Harbor
summary: Harbor describes my servers and deploys my applications to them; the build pipeline is written but not applied.
entities:
  - Ansible
  - Telegram
  - GitHub
---

# Harbor

## In brief

Harbor is the private repository that describes my servers and deploys my applications to them. One
command applies the description to a server; a second one shows what would change. The build pipeline
that turns an issue into a reviewed pull request is written, not applied.

## Key points

- Three servers are described: `staging`, `prod` and `backup`. The list is in `servers.toml`, the roles in `roles/`.
- Every lasting change goes through the description: a change made by hand shows up as drift at the next check.
- Secrets are never in the repository: they are read from the password manager when a server is applied. See [[Projects/Harbor/Decisions/2026-10-20 Secrets read from the password manager at apply time|the decision]].
- Applications are deployed by pushing a commit to their `release` branch; the server builds in a sandbox and switches a link. Detail in [[Projects/Harbor/Releases|Releases]].
- Build pipeline: written and proposed on 2026-11-10 (proposal branch), not applied nor tested end to end; how it works and its risks are in [[Projects/Harbor/Build pipeline|Build pipeline]].
- State on 2026-11-10: the dry run of `staging` (17 changes) passes; the real run is to be started by hand. It restarts the dashboard, which cuts the sessions in progress.
- The token of the notification bot cannot be checked in a dry run: it is only read at apply time.
- Backups of `prod` go to `backup` every night; restoring was tried once, on 2026-10-28.

## Decisions

- [[Projects/Harbor/Decisions/2026-11-10 The build pipeline asks before it merges|The pipeline asks before it merges]]: a button in Telegram, never an automatic merge.
- [[Projects/Harbor/Decisions/2026-10-20 Secrets read from the password manager at apply time|Secrets read at apply time]]: nothing secret in the repository or on the disk of the workstation.

## Open questions

- Apply the build pipeline on `staging`, then try it on one application.
- Whether `prod` gets the pipeline at all.
