---
type: project
title: Orchard
summary: Orchard holds the scheduled jobs of my home server: backups, photo import, feeds, certificates, and the reports they send.
entities:
  - systemd
  - restic
  - rclone
  - Caddy
  - Telegram
---

# Orchard

## In brief

Orchard is the repository of the scheduled jobs of my home server: backups, the import of photos from
the phones, the feeds reader, the renewal of certificates, and the report sent every morning. Each job
is a script and a systemd timer; one command installs them all. Everything runs as the user `orchard`,
which owns nothing else.

## Key points

- One folder per job under `jobs/`: the script, its timer, its service, and a `README` of five lines. The installer links them into `/etc/systemd/system` and reloads systemd.
- Every job writes one line to `/var/log/orchard/<job>.log` when it starts and one when it ends, with its duration and its exit code. The morning report reads these lines and nothing else.
- The morning report leaves at 07:30 through the Telegram bot: one line per job, the failed ones first. A job that did not run at all is reported as loudly as one that failed.
- Backups: restic, every night at 02:00, to the disk in the garage and then to the object storage. The two copies are made one after the other so that a full disk does not stop the second. Detail in [[Projects/Orchard/Backups|Backups]].
- A restore is tried on the first Sunday of each month, on one folder drawn at random, and its result is in the report.
- Photo import: every night at 03:00, rclone copies what the phones dropped in the `incoming` share to the library, sorted by year and month from the date in the file, then empties the share. Detail in [[Projects/Orchard/Photo import|Photo import]].
- Photos without a date in the file go to `library/unsorted` and are listed in the report; they are never guessed from the name.
- Feeds: the reader fetches every thirty minutes; a feed that fails ten times in a row is paused and reported once.
- Certificates: Caddy renews them by itself; a job checks each morning that none expires within ten days, because a silent renewal failure was only noticed when a browser complained.
- The disk in the garage sleeps; the backup wakes it and waits up to ninety seconds. A backup that starts before the disk answers fails with an input/output error that looks like a dead disk.
- The object storage bills per request: restic is run with a pack size of 64 MB there, which cut the monthly cost by about four.
- Secrets (the repository password, the storage keys, the token of the bot) are in files of `/etc/orchard/secrets`, readable by `orchard` only, and never in the repository.
- The installer refuses to run if the working copy has uncommitted changes, so that what runs on the server is always a commit.
- Time: the server clock is in UTC, the timers are written in local time with an explicit zone.
- Logs are kept ninety days, then removed by a job of their own.
- A job never runs twice at once: each takes a lock file under `/run/orchard`, and a second start leaves at once with a line in its log saying so.
- A job that lasts more than three times its usual duration is reported the next morning even if it succeeded: a backup that slows down is the first sign of a disk that fails.
- The report itself is watched from outside: if the phone received nothing by 08:00, a second machine sends a one-line alert through another bot.
- Adding a job is copying `jobs/_template`, filling four fields and running the installer; the report picks it up from its log without being told.
- The scripts are plain shell with `set -eu`; anything longer than sixty lines is rewritten in Python, which is on the server for the feeds reader anyway.
- The user `orchard` has no shell and no sudo; the two commands that need root (waking the disk, reloading Caddy) are allowed one by one in a sudoers file that the installer writes.

## Decisions

- [[Projects/Orchard/Decisions/2026-09-12 systemd timers rather than cron|systemd timers rather than cron]]: a missed run is caught up, and the journal holds the output.
- [[Projects/Orchard/Decisions/2026-09-30 Two backup copies made one after the other|Two copies, one after the other]]: a failure of the first must not stop the second.
- [[Projects/Orchard/Decisions/2026-10-14 One line per job in the morning report|One line per job in the report]]: a report that is read every day must fit on a phone screen.

## Dead ends

- Running the jobs in containers: each needed the disks, the secrets and the network of the host, so the container isolated nothing and added a build.
- Healthchecks by an outside service: it only said that the server was up, not that a job had done its work.

## Known problems

- After a power cut the disk in the garage may come back under another device name: the backup finds it by its label, never by `/dev/sdX`.
- rclone reports success when the share is not mounted, since an empty folder is a valid source: the job checks for a marker file first.

- The Telegram bot refuses a message longer than 4,096 characters: with more than about forty jobs the report would be cut, so it is split by groups of twenty lines.
- A timer written without a zone is read in UTC by systemd on this server: a job meant for 02:00 local time ran at 03:00 or 04:00 depending on the season, until every timer got its zone.

## Open questions

- Whether the photos of the old camera, which carry no date, should be sorted by hand.
- Moving the feeds reader to another machine: it is the only job that needs the network all day.
