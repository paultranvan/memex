---
type: decision
title: systemd timers rather than cron
date: 2026-09-12
status: active
---

## Context

A job that runs every night can be started by cron or by a systemd timer.

## Decision

Every job is a systemd timer.

## Why

A run missed because the server was off is caught up, and the output of each run is in the journal.
