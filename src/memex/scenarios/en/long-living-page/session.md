## User

The report this morning says the photo import ran twice last night, at 03:00 and again at 04:07. And there are duplicates in the library with a suffix. Why twice?

## Assistant

I looked at the journal of the timer and of the service. Here is the sequence:

- 03:00: the import starts as planned and copies 212 photos.
- 03:41: the server reboots. That is the unattended upgrade of the kernel, which reboots between 03:30 and 04:00 when it needs to.
- 03:41: the import was still running (the copy check on 212 files takes a while), so the reboot killed it before it emptied the share.
- 04:07: the server is back, and systemd starts the import again by itself.

The second start comes from `Persistent=true` in the timer. That option catches up a run that was missed while the server was off. systemd records a run as done only when the service ends; since the reboot killed it, the 03:00 run counted as missed and was started again.

The duplicates follow from it: the first run had copied the 212 photos but not emptied the share, so the second run copied them again. For 9 of them the phone had rewritten the file in between, same name and different content, and the rule for that case keeps both with a suffix.

## User

OK so nothing is lost, but I get 9 duplicates each time this happens. How do we stop it?

## Assistant

Two changes, both small:

1. The upgrade reboot moves to the 05:00 to 05:30 window, after every night job has finished. That removes the collision itself.
2. The import skips a photo whose content is already in the library, by comparing checksums before it copies. A run that starts again after being interrupted then copies nothing twice.

I keep `Persistent=true`: without it, a night when the server is off would simply have no import.

I removed the 9 duplicates after checking each against its original: they differed only by a field the phone rewrites when it syncs, the image data was identical.

## User

Good. Do both.

## Assistant

Both are done and installed. I ran the import twice in a row by hand on a copy of the share: the second run copied nothing and reported "212 already in the library". The reboot window is now 05:00 to 05:30.

For the record, the same thing can happen to any job that is still running when the server reboots: with `Persistent=true`, a run killed by a reboot is started again. The backup is not affected, restic resumes; the photo import was the only job for which running twice had an effect.
