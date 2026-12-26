---
type: synthesis
title: Backups
summary: What is backed up, where the two copies go, how long they are kept and how a restore is tried.
entities:
  - restic
---

# Backups

restic backs up `/home`, `/etc` and the photo library every night at 02:00, first to the disk in the
garage, then to the object storage. Snapshots are kept seven days, four weeks and twelve months.
A restore of one folder drawn at random is tried on the first Sunday of each month.
