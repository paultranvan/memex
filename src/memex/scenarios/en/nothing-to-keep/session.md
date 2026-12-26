## User

When I delete a round the total at the bottom stays the same until I reload. Can you look?

## Assistant

Found it. The function that deletes a round removes it from the list but does not call the function that redraws the totals; adding a round does call it. I added the call after the deletion.

## User

Works. There is also a typo in the header, "Scroes".

## Assistant

Fixed: the header now reads "Scores". I also ran the tests: the eleven of them pass.

## User

Thanks, commit that.

## Assistant

Committed: "Redraw the totals after a round is deleted; fix a typo in the header".
