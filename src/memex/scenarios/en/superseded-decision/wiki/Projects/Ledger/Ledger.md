---
type: project
title: Ledger
summary: Ledger keeps the household accounts in plain text files, imports the bank exports and builds the reports read on a phone.
entities:
  - Python
  - rsync
  - git
---

# Ledger

## In brief

Ledger keeps the household accounts: one plain text file per month, filled from the exports of the bank,
and static reports rebuilt after each import. The data live in a git repository of their own, apart from
the code.

## Key points

- Import: a bank export is downloaded by hand, then `ledger import` adds its lines to the month file and gives each a category from the rules.
- A line without a category stops the import; it is fixed in the rules, not in the month file.
- Reports: one page per month and one per year, static HTML, read on a phone.
- Backups: rsync mirrors the data folder to the NAS every night at 01:00; the copy on the NAS is readable as it is.
- A month is closed on the 10th of the next one and never edited afterwards.

## Decisions

- [[Projects/Ledger/Decisions/2026-10-19 Budget by envelope, set once a year|Budget by envelope, set once a year]]: envelopes by category, set in January and only reviewed in July.
- [[Projects/Ledger/Decisions/2026-10-02 Receipts kept as PDF next to the month file|Receipts kept as PDF next to the month file]]: each receipt is a PDF in the folder of its month, named after the line it proves.
- [[Projects/Ledger/Decisions/2026-09-14 Backups with rsync to the NAS|Backups with rsync to the NAS]]: rsync mirrors the folder to the NAS every night: simple, and the copy is readable as it is.
- [[Projects/Ledger/Decisions/2026-09-01 Python standard library only|Python standard library only]]: standard library only: nothing to install, nothing to update.
- [[Projects/Ledger/Decisions/2026-08-20 Rules for categorising kept with the data|Rules for categorising kept with the data]]: the rules live in the data repository, not in the code: they are data.
- [[Projects/Ledger/Decisions/2026-08-09 No multi-currency|No multi-currency]]: one currency only; a foreign purchase is entered at the amount the bank debited.
- [[Projects/Ledger/Decisions/2026-07-28 Reports as static HTML|Reports as static HTML]]: reports are static HTML files, rebuilt after each import: nothing to run to read them.
- [[Projects/Ledger/Decisions/2026-07-15 Bank exports imported by hand, no bank API|Bank exports imported by hand, no bank API]]: exports are downloaded and imported by hand: no password given to a third party.
- [[Projects/Ledger/Decisions/2026-07-03 Categories fixed in a file, not free text|Categories fixed in a file, not free text]]: categories come from one file; an unknown one is an error at import.
- [[Projects/Ledger/Decisions/2026-06-21 Amounts in cents as integers|Amounts in cents as integers]]: amounts in cents, as integers: no rounding anywhere.
- [[Projects/Ledger/Decisions/2026-06-10 One file per month|One file per month]]: one file per month: short files, and a month once closed is never touched again.
- [[Projects/Ledger/Decisions/2026-06-02 Plain text files rather than a database|Plain text files rather than a database]]: plain text rather than a database: readable with any editor, diffable in git.

## Open questions

- Whether the receipts older than ten years can be dropped.
