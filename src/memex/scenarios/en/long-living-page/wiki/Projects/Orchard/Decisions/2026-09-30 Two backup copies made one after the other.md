---
type: decision
title: Two backup copies made one after the other
date: 2026-09-30
status: active
---

## Context

The backup goes to a local disk and to an object storage.

## Decision

The two copies are made one after the other, each from the source, and the second runs whatever the first did.

## Why

A full or absent local disk must not leave the night without any backup.
