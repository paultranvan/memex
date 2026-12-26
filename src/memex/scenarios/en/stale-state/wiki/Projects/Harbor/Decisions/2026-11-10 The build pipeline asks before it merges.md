---
type: decision
title: The build pipeline asks before it merges
date: 2026-11-10
status: active
---

## Context

The build pipeline can open and review a pull request without anyone.

## Decision

It never merges by itself: a message with a button arrives in Telegram, and the merge waits for it.

## Why

A review by an agent catches mistakes, not a change nobody wanted.
