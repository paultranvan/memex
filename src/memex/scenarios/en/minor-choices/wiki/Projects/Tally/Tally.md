---
type: project
title: Tally
summary: Tally keeps the scores of our board game evenings, in a web page that works on a phone.
entities:
  - JavaScript
  - Caddy
---

# Tally

## In brief

Tally keeps the scores of our board game evenings: a web page, made for a phone, where a game is
created, players are added and points are entered round by round. It is served by Caddy on the home
server. Scores are kept in the browser that entered them.

## Key points

- One page, no framework: plain JavaScript and one stylesheet.
- A game is a list of rounds; the total is computed when shown, never stored.
- The look of the screens is described in [[Projects/Tally/Interface|Interface]].

## Decisions

- [[Projects/Tally/Decisions/2026-10-05 No account, one shared link per group|No account]]: a group shares one link; whoever has it can enter scores.

## Open questions

- Scores entered on one phone are not seen on another.
