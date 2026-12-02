# Internal development notes (not part of the project submission)

Bug/discovery history kept here for future-project lessons, not because a
reviewer or operator of *this* project needs it. See README.md/SUBMISSION.md
for the current, factual state of the project.

## What was fixed during a comprehensiveness sweep

Prompted by "is there anything else missing that isn't saved," and
surfaced concretely by the random sampling done for the corpus-size
estimate:

* **`/file/deleted` tombstone pages were not recognized as not-found.**
  `is_not_found()` only matched the redirect a *never-existed* id gets
  (`/errors/404.html`); a file that existed and was later deleted by its
  uploader redirects to a distinct `/file/deleted` page instead, which has
  no `#initialize` div and was falling through into a confusing
  `"unparseable"` status (still correctly treated as bad by the pipeline —
  no data was ever fabricated — but mislabeled, and given a WARC record it
  shouldn't get). Found because 37 of 71 "found" samples in the random
  sample turned out to be this, not a 404 or a real file.
* **Passwords were only checked against a file's own description.** The
  ArchiveTeam Uploader.jp precedent this feature cites names three places a
  published password turns up: the description, a comment, or the
  uploader's account bio. Comments were already fetched (for outlinks) at
  zero extra request cost; the account bio costs one more request, made
  only when the first two come up empty.
* **Outlinks were not collected at all** (unlike this project's
  deviantart.com sibling). Now collected from a file's description +
  comments and a profile's self-introduction + linked-site field.
* **A profile's self-introduction text** (`GET /api/user/<id>/message`) was
  a real, working, previously-untraced endpoint, found while re-scanning
  the profile page's JS bundle for this sweep. Now fetched and recorded.

General lesson: a "found" sample in a corpus-size survey is worth manually
inspecting a subset of, not just counting -- that's how the `/file/deleted`
tombstone-mislabeling bug surfaced (most of what the survey counted as
"found" was actually this unhandled case, not a real live file).
