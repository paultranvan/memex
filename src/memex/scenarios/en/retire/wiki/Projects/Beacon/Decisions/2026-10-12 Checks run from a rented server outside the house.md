---
type: decision
title: Checks run from a rented server outside the house
date: 2026-10-12
status: active
---

## Context

On 2026-10-09 the house lost power for three hours. Most of the services Beacon watches are at home,
and so was Beacon: the status page said nothing and no alert left.

## Decision

The checks run from a small rented server outside the house. This replaces the choice of 2026-08-03
to run them from the home server.

## Why

What watches the house must not be in the house.

## Consequences

One more machine to pay for and to keep up to date.
