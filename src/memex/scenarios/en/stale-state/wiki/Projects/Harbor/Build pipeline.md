---
type: synthesis
title: Build pipeline
summary: How the build pipeline of Harbor turns an issue into a reviewed pull request, and what could go wrong when it is applied.
entities:
  - GitHub
  - Telegram
---

# Build pipeline

An issue carrying the label `build` is picked up by a first agent, which writes the change and opens a
pull request. The checks run; a second agent reads the diff without the conclusions of the first. When
it approves, a message with two buttons arrives in Telegram: merge, or drop.

## State

Written and proposed on 2026-11-10. Not applied on any server yet, and never tried end to end.

## Risks

- Applying it restarts the dashboard: the sessions in progress are cut.
- The token of the bot is read at apply time only: a wrong token is not seen in a dry run.
