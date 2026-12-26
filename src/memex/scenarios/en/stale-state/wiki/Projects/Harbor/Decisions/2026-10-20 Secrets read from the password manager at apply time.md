---
type: decision
title: Secrets read from the password manager at apply time
date: 2026-10-20
status: active
---

## Context

The servers need tokens and passwords that must not sit in the repository.

## Decision

They are read from the password manager when a server is applied, and written nowhere else.

## Why

A repository is cloned on several machines; a secret in it is a secret on all of them.
