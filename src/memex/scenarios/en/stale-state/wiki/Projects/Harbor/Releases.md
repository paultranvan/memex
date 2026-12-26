---
type: synthesis
title: Releases
summary: From a push on the release branch to the switch on the server, and how to go back.
entities:
  - GitHub
---

# Releases

A push on the `release` branch of an application is seen by the server within a minute. It builds the
commit in a sandbox without network, runs the smoke test, then switches the `current` link. Going back
is switching the link to the previous build; the data are not rolled back.
