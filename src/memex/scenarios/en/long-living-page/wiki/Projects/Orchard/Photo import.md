---
type: synthesis
title: Photo import
summary: How the photos dropped by the phones reach the library, and what the job checks before it empties the share.
entities:
  - rclone
---

# Photo import

The phones drop their photos in the `incoming` share. Every night at 03:00 the job copies them to the
library, in `library/<year>/<month>/`, from the date written in the file. Once the copy is checked
(same count, same sizes), the share is emptied.

- A marker file must be present in the share: without it the share is not mounted and the job stops.
- A photo without a date goes to `library/unsorted`.
- Two photos with the same name and different content are both kept, the second with a suffix.
