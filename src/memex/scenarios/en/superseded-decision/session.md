## User

I broke October. I imported the same bank export twice last Tuesday, noticed today, and wanted to take the file back from the NAS. The copy on the NAS has the doubled lines too.

## Assistant

That is what a mirror does: rsync copied the broken file over the good one the night after the import. The NAS holds the folder as it was last night, and nothing older.

October is not lost: the data folder is a git repository and the last commit before the import is from Monday. I restored the month file from that commit and imported the export once. The totals match the bank statement again.

But git only saved us because the month file was committed. The receipts are not in git, they are PDFs and you left them out on purpose. A receipt overwritten or deleted by mistake would be gone from the NAS the next night.

## User

Right. So the backup protects against a dead disk and not against me. What would?

## Assistant

Something that keeps versions. Three options:

1. Keep rsync and add `--backup-dir`, which moves what a run overwrites or deletes into a dated folder. It is the smallest change, but the dated folders pile up without any pruning and restoring a state means rebuilding it by hand from several folders.
2. Snapshots on the NAS itself. Your NAS model does not offer them on that volume.
3. restic to the NAS: each night is a snapshot, a file can be read back as it was on any kept night, and pruning is one policy line. The copy is no longer readable as plain files, you need restic to read it.

I would take restic, with 30 daily and 12 monthly snapshots. The loss is the copy readable as it is, which was the reason for rsync in September.

## User

Take restic. Readable-as-is was nice but a backup I cannot go back in time with is half a backup. Keep 30 days and 12 months. Remove the rsync job, I don't want two things to look after.

## Assistant

Done:

- restic runs every night at 01:00 to a repository on the NAS and keeps 30 daily and 12 monthly snapshots.
- The rsync job is removed, and the old mirror folder on the NAS is deleted after a first restic snapshot was checked.
- I tried a restore: the October file as it was on Monday comes back identical to the git version.

The repository password is in your password manager under "ledger restic"; without it the backup cannot be read.
