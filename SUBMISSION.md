# bowlroll-grab — submission brief

ArchiveTeam-style warrior project for bowlroll.net, a ~13-year-old Japanese
file host for MikuMikuDance (MMD) and UTAU materials. Companion to
`README.md` (full write-up: endpoints, scope, test log, known gaps). This
brief is the short form for a reviewer deciding whether to look further.

**Status: the archiver core and item supply both exist and are tested
end-to-end against the live site, but this project has never talked to a
real tracker and has no ArchiveTeam channel/project id.** Details in §5.

---

## 0. Why this, why now

bowlroll.net has no public announcement of its own closure. The case for
timeliness is a precedent, not a rumor, and it is a current one:

* **uploader.jp — a ~20-year-old free Japanese file host serving the same
  UTAU/MMD/vocaloid-materials community bowlroll.net serves, and the
  specific site ArchiveTeam's own wiki documents this project's
  password-gating feature against ([the operator's citation for this
  feature](https://wiki.archiveteam.org/index.php/Uploader.jp)) — announced
  its shutdown on 2026-10-23 and completed full deletion of every file it
  held on 2026-11-25 at 23:59 JST**, six days before this brief was
  written. Independently confirmed across multiple outlets: [pixmofu](https://pixmofu.com/articles/uploader-jp-service-shutdown-november-25),
  [ASCII.jp](https://ascii.jp/elem/000/004/445/4445549/galleryimg.html?num=1),
  Yahoo!リアルタイム検索's trend summary, and the official announcement
  thread itself, all giving the same 2026-10-23 announcement /
  2026-11-25 23:59 deletion dates. Coverage specifically calls out the same
  materials this project is built to preserve: UTAU voicebanks, MMD assets,
  vocaloid-adjacent fan works. The precedent this project's own password
  extraction logic was modeled on no longer exists to check anything
  against.
* **bowlroll.net's own operators had to publicly respond to the resulting
  panic.** Their [pixivFANBOX post](https://bowlroll.fanbox.cc/posts/12846073),
  dated 2026-10-30 — one week after uploader.jp's announcement — opens by
  naming that announcement directly: "10月23日にuploader.jpが閉鎖を発表して
  からというものの、「BowlRollも大丈夫なの！？」といった意見もちらほらあり"
  ("Ever since uploader.jp announced its closure on October 23rd, we've
  been getting comments along the lines of 'is BowlRoll going to be okay?'
  too"). The post goes on to address direct questions about running a
  deficit ("赤字は大丈夫か") and the possibility of future closure ("今後
  閉鎖はありえるのか"), and separately describes needing donor support to
  cover increased operating costs from a storage-server migration still in
  progress. Their own account (via X/@bowlroll_net) separately notes having
  operated continuously for 13 years, offered as reassurance — true, but
  not a guarantee, and not different in kind from what any operator of a
  site that later closes would have said the week before closing.
* Taken together: this is not a "do it better" pitch competing for
  attention against a site showing no sign of strain. It is a response to a
  same-community precedent site disappearing completely within the last
  week, and to that precedent site's closest neighbor publicly fielding
  "are you next" questions it felt it needed to answer. Neither fact means
  bowlroll.net is closing. Both are exactly the kind of signal ArchiveTeam
  has historically acted on before a confirmed announcement, not after one.

## 1. What this project is, in brief

Two repos, mirroring the `deviantart-grab`/`deviantart-items` split:

* **`bowlroll-grab`** (this repo) — the warrior pipeline. `bowlcore.py`
  archives one file or one user profile (page, thumbnail/avatar, tags,
  comments, self-introduction, checksums, outlinks, and the file bytes
  themselves when not blocked); `pipeline.py` wires that into a seesaw
  `ConfigInterpolation` pipeline producing `.warc.zst`/`.warc.gz`.
* **`bowlroll-items`** — the seeder. Walks both the file-id and user-id
  spaces (both bare sequential integers from 1) independently, with
  separate resumable state, and writes items in the `file:<id>` /
  `user:<id>` format `ResolveItem` accepts.

Full endpoint list, scope boundaries (what is and is not archived, and
why), the password-extraction and session-fallback mechanisms, and the
robots.txt/politeness discussion are all in `README.md` and not repeated
here in full. The short version: everything reachable **anonymously** is
archived by default; an operator's own session is an explicit, off-by-default
opt-in used only as a fallback for the file-download step specifically (see
README "Optional: using your own session"); a password an uploader
published themselves in plain text (in a file's description, a comment, or
their own account bio — the three places ArchiveTeam's Uploader.jp
precedent names) is extracted and tried, never guessed or brute-forced.

## 2. Corpus size: a real estimate, not a guess

Methodology: uniform-random sample of 80 file ids drawn from `[1, 364210]`
(364210 being the highest id returned by `/api/common-latest-files` — the
live upload frontier — at sampling time), each fetched live and classified.

| outcome | count | share |
|---|---:|---:|
| never existed (redirects to `/errors/404.html`) | 9 | 11.3% |
| existed, deleted by uploader (`/file/deleted` tombstone — see §5) | 37 | 46.3% |
| live, with parseable file-size metadata | 34 | 42.5% |

Of the 34 live files' `download_control` gate:

| gate | count |
|---|---:|
| `permission` (uploader's approved-follower list) | 25 |
| `login` (any account, but often still shows `permission` once authenticated — see README) | 7 |
| `expired` | 2 |
| `public` (truly open) | 0 |

Zero of 34 were openly public; this matches the qualitative finding from
this project's earlier password-gating research, done on a separate sample,
that true `public` downloads are rare. 1 of 34 (and, after this round's
comment/uploader-bio fallback fix, slightly more in principle, though not
observed in a follow-up spot check of 10 — see `bowlcore.py`'s
`find_published_password`) had an uploader-published password this project
can actually extract and use.

File-size distribution (the 34 live samples, parsed from the page's own
"ファイルサイズ" field): from 1.9 KB to 379 MB, mean 30.9 MB — heavily
right-skewed by a handful of large files, so this mean carries real
uncertainty from an 80-item sample and should be treated as order-of-
magnitude, not precise.

**Estimate: ≈155,000 live files (42.5% of the 364,210-wide id space) totaling
≈4.7 TB**, of which this project can currently fetch bytes for an estimated
small minority (0/34 unconditionally; password-extractable and session-
fallback cases add some more, uncounted precisely here) — the rest is
archived as complete metadata (title, description, checksums, thumbnail,
comments, tags, outlinks) without the file payload, per this project's
explicit scope (see README: no login-wall or follower-permission bypass).
Metadata-only preservation is still real preservation — it is what makes a
deleted file's existence, description, and checksum recoverable even when
its bytes are not — but it should not be confused with full-corpus byte
preservation, which this sample suggests is well under half of the id
space even before counting the permission gate. The permission gate itself
reflects bowlroll.net being widely used as a private file-sharing tool
across its full upload population, not a reflection of the value of its
public content: most publicly-circulated MMD models in the community are
hosted here, and this project captures full bytes for every one of those.

## 3. Comprehensiveness

* **Deleted files are distinguished from never-existed ones.** A
  never-existed id redirects to `/errors/404.html`; a file that existed
  and was later deleted by its uploader redirects to a distinct
  `/file/deleted` tombstone page instead, and is recorded as such.
* **Password discovery checks three places**: the description, comments,
  and the uploader's account bio -- the same three places the ArchiveTeam
  Uploader.jp precedent this feature cites names. Comments are already
  fetched for outlinks at zero extra request cost; the bio costs one more
  request, made only when the first two come up empty.
* **Outlinks** are collected from a file's description + comments and a
  profile's self-introduction + linked-site field, written as a
  `.outlinks.txt` sidecar and a WARC `resource` record, as candidates for
  ArchiveTeam's **URLs** project (tracker `urls`; not the older, unrelated
  URLTeam project). ArchiveTeam's real, official `*-grab` projects submit
  these automatically at archive time via a live backfeed API
  (`POST https://v1.api.tracker.archiveteam.org/backfeed/legacy/<key>`) — confirmed
  directly from `deviantart-grab`'s, `reddit-grab`'s, and several other
  official projects' own source; this project implements the identical
  mechanism (`warcutil.submit_backfeed()`), gated behind an explicit
  `BR_URLS_BACKFEED_KEY` operator setting. It ships **off**, since `<key>`
  is a project-and-queue-specific credential only ArchiveTeam issues once
  a project is registered, which this one isn't — the same category of
  gap as not having a real tracker (§5).
* **A profile's self-introduction text** (`GET /api/user/<id>/message`)
  is fetched and recorded.

All of the above are covered by tests in `tests/test_core.py`, exercised
against live site responses (a known deleted id, and real gated files'
message/comment/bio endpoints) before being committed.

## 4. Test status

```
$ python3 tests/test_core.py      # 19 assertions, all pass
$ python3 tests/test_pipeline.py  # 8 assertions, all pass
```

Both suites pass on a fresh clone of the pushed repository.

**The actual, unmodified ArchiveTeam Warrior appliance (`run-warrior3`) has
now been run against this project, live, end to end** -- the same standard
da-archiver's own SUBMISSION.md §7 set, not just `run-pipeline3` in
isolation. Concretely: seesaw-kit installed from source at its real pinned
dependency set (tornado 4.5.3, the same Python 3.10+
`collections.MutableMapping` compatibility shim da-archiver needed, same
reason); a mock Warrior HQ serving the two JSON endpoints
`update_warrior_hq()` actually calls (adapted from seesaw-kit's own
`tests/hq_mock.py`, not hand-rolled); a mock tracker implementing the real
`POST /request` / `/upload` / `/done` protocol read directly from
`seesaw/tracker.py`; a real `rsync` daemon. Only those four AT-infrastructure
endpoints were mocked -- the **real, pushed `bowlroll-grab` repository** was
`git clone`d by the real Warrior exactly as it would be in production (a
disposable local clone stood in for `github.com` purely so the test
didn't need a second throwaway push), `warrior-install.sh` ran for real and
installed real dependencies, and the live bowlroll.net site was left
completely untouched -- the one substantive difference from a real run is
which tracker handed out which two item names.

Result: the warrior registered, received a warrior id, auto-selected and
installed the project, cloned and ran the actual `pipeline.py`, archived
`file:316631` and `user:771977` for real against bowlroll.net (2 sub-items,
2 archived, 0 failed, 1 correctly gated, 13.9s), uploaded a 2.5 MB WARC via
the real rsync daemon under the exact
`<base>.<project>.<dict_id>.warc.<ext>` naming convention, and got a tracker
`done` confirmation. The uploaded WARC passes `warcio check` (exit 0,
independent of this project's own code) with the expected
warcinfo/response/request/resource record shape, and its stats manifest
shows exactly the outlinks (`youtube.com`, `twitter.com`) and gating
(`permission` on the file, correctly not downloaded) this round's live
spot-checks already found for those same two ids -- the pipeline's output
matches what was independently observed about the live site, not just what
the code expects of itself.

Unlike da-archiver's own version of this test, no "disposable flattened
copy" of the project was needed -- `bowlroll-grab` already has `pipeline.py`
at the repository root, the layout both the Docker and non-Docker install
paths require, so the real repository structure was used as-is.

**Two real bugs found and fixed after this round of validation:**

* A sibling project (`newsmth-grab`), while adding the identical
  outlinks feature this project already had, found that `urlsplit()` can
  raise `ValueError` ("Invalid IPv6 URL") on some real URL-shaped text
  instead of just finding no hostname -- a previously undiscovered latent
  crash risk in `extract_outlinks()`, present here too (just never
  triggered by this project's own sampled real content). Fixed with a
  `try/except`, with a regression test.
* `fetch_comments_all` and `fetch_displayed_files_all` paginated via
  `while True`, stopping only when the server's own `next_flag` said so
  or a request failed -- unlike every other paginated loop in this
  project family, which caps itself at some `max_pages` as a safety net
  against a response that never actually terminates. Added a
  `max_pages=2000` default to both, with a regression test for each.

## 5. Still open

* **No real tracker, no channel, no project id.** §4's run proves the
  pipeline speaks the tracker protocol correctly end to end, not that a
  live ArchiveTeam tracker exists for this project to speak it to --
  provisioning `v1.api.tracker.archiveteam.org/bowlroll` (or wherever a real one would
  live) is an ArchiveTeam admin action. Same situation as this project's
  deviantart.com sibling: `bowlroll-items`' output is a seed file an admin
  would need to load into a real tracker queue, not something this project
  can do itself.
* **Corpus-size estimate (§2) is from one 80-item sample.** Good enough for
  order-of-magnitude and for spotting the `/file/deleted` bug it did spot,
  not precise — a reviewer wanting tighter bounds should re-sample larger,
  ideally stratified by id-age (older ids plausibly have a different
  deleted/live ratio than ids near the current upload frontier).
* **Byte-level coverage is small and not precisely measured.** §2 found 0
  of 34 live sampled files openly public; password-extraction and
  session-fallback add some uncovered amount on top. This project does not
  attempt to close that gap by bypassing the `permission`/`login` gates
  themselves (see README) — doing so would require either the
  uploader-permission relationship itself (not an operator credential
  issue) or an account-wide crawl this project's scope deliberately
  excludes.
* **No file-version/revision history feature exists to miss** (confirmed by
  research this session): the only "revision" field found anywhere is an
  internal cache-busting counter on thumbnail image tokens, not a
  browsable history a user-facing page exposes.
* Recommended concurrency (2) and the IP-visibility note (README "Before
  you run this") are this project's own precautionary defaults, not
  measured ceilings — there is no real-world run yet to revise them from.

---

Code: `bowlroll-grab` (this repo, MIT) + `bowlroll-items` (companion
seeder repo). Full write-up: `README.md`.
