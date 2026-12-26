---
type: decision
title: Status page generated as a static file
date: 2026-09-05
status: active
---

## Context

The status page is what is opened when something is wrong.

## Decision

It is one static file, rebuilt after each round of checks.

## Why

It must stay readable when the database, the application server and everything else are down.
