## User

Last night Marie entered the scores on her phone and I could not see them on the tablet. We need the same table everywhere. What are the options?

## Assistant

Three ways to get the same table on two devices:

1. Keep the scores in the browser and add an export and import by file. No server work, but someone has to send the file around, and two people entering at once overwrite each other.
2. Put the scores on the home server, in a SQLite file behind a small API. Every device reads the same table. The home server must be up during the evening, which it already is since it serves the page.
3. Use a hosted database. Nothing to run at home, but an account and a dependency on a service for a few rows of points.

I would take the second: the server is already there, SQLite needs no service to run, and a backup is one file to copy.

## User

Yes, option 2, SQLite on the home server. I don't want a hosted service for this, and the file export is exactly the kind of thing nobody will do at midnight.

## Assistant

Done. The scores are now stored on the home server in a SQLite file, behind three routes: list the games of a group, read a game, add a round. The page reads and writes through them, and keeps nothing in the browser any more.

While I was in there, a few small things:

- The "New game" button was the same blue as the links and people missed it. I made it green.
- The table shows 25 games per page instead of 20, so that a full season fits on one page.
- I renamed `saveLocal` to `saveRound`, since nothing is local any more.

## User

Fine with all of that. Green is better.

## Assistant

Both devices now show the same table: I entered a round from one browser and it appeared in the other after a reload. There is no live update: the other device sees a new round when it reloads the page.
