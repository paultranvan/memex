---
type: project
title: Beacon
summary: Beacon checks that my services answer, shows their state on a static page and alerts me on Telegram.
entities:
  - Telegram
  - Caddy
---

# Beacon

## In brief

Beacon checks every five minutes that my services answer, writes their state to a static page and
sends an alert on Telegram when one stays down for two checks in a row. The checks run from a small
rented server, outside the house.

## Key points

- The checks run from a rented server since 2026-10-12: from the home server, a power cut at home silenced the status page along with everything else.
- The status page is one static file, rebuilt after each round of checks and served by Caddy.
- Alerts go through Telegram only. SMS alerts were dropped on 2026-11-02: the gateway closed its service, and Telegram had never missed an alert in three months.
- A service is declared down after two failed checks in a row, to ignore a single lost request.

## Decisions

- [[Projects/Beacon/Decisions/2026-10-12 Checks run from a rented server outside the house|Checks from a rented server]]: what watches the house must not be in the house.
- [[Projects/Beacon/Decisions/2026-09-05 Status page generated as a static file|Static status page]]: it must stay readable when everything else is down.
- [[Projects/Beacon/Decisions/2026-08-20 SMS alerts through a paid gateway|SMS alerts through a gateway]]: a second channel in case Telegram is down.
- [[Projects/Beacon/Decisions/2026-08-03 Checks run from the home server|Checks from the home server]]: no extra machine to pay for.

## Open questions

- Whether to check from two places, to tell a dead service from a dead network.
