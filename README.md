# bowlroll-grab

An ArchiveTeam-style warrior pipeline for [bowlroll.net](https://bowlroll.net/),
a long-running Japanese file-sharing site widely used for distributing MMD
(MikuMikuDance) models and motions, UTAU voicebanks, and related 3DCG/tool
files. This is a new, independent project proposal -- it has not gone through
ArchiveTeam's review process, and there is no evidence of an existing AT
project covering this site.

## Scope

Every file's page -- title, uploader, description, tags, comments,
related-file links, thumbnail, checksums -- and every uploader's profile
page -- bio fields, self-introduction text, avatar, their page's own
recent-uploads widget and complete file listing -- is visible to anyone with
no account, and archived unconditionally. External links found in a
description, in comments, or in a profile's self-introduction/linked site
are also collected (`outlinks` -- candidates for ArchiveTeam's **URLs**
project, tracker `urls`, IA collection `archiveteam_urls` -- not the
older, unrelated URLTeam project -- see `bowlcore.extract_outlinks()`).
ArchiveTeam's real, official `*-grab` projects feed these into the URLs
project automatically, at archive time, via a live backfeed API
(`POST https://legacy-api.arpa.li/backfeed/legacy/<key>`, confirmed
directly from `deviantart-grab`/`reddit-grab`/`subscene-grab`/
`bufftoon-grab`/`youtube-grab`'s own source) -- this pipeline implements
the identical mechanism (`warcutil.submit_backfeed()`, wired in via
`BR_URLS_BACKFEED_KEY`), but ships it **off by default**, because `<key>`
is a project-and-queue-specific credential only ArchiveTeam issues once a
project is actually registered, and this one isn't (see "Still open" /
SUBMISSION.md). Without a key, outlinks fall back to the sidecar/WARC
`resource` record they've always gotten. **Downloading** the file itself is
a separate, per-file
permission the uploader sets (`download_control`): `public` (anyone), `login`
(any account), `permission` (the uploader's individually-approved followers
only), or `private`/`expired`/`limited` (nobody, or nobody more).

This pipeline does not implement bowlroll's login flow (credentials, 2FA,
follow-approval are out of scope), but it does unlock a file beyond a plain
anonymous request in two narrow, specific ways:

* **A password the uploader published themselves**, in plain text, in the
  file's own public description. This is a documented, real pattern --
  ArchiveTeam's own [uploader.jp wiki page](https://wiki.archiveteam.org/index.php/Uploader.jp)
  describes exactly this for a different Japanese host ("Files can be put
  behind a password, provided by the uploader next to where the URL is
  pasted... also in the file comment or account description"), and it's
  real and common on bowlroll.net too. `bowlcore.extract_public_password()`
  was shaped entirely by sampling real descriptions -- a targeted web
  search, then live random and recently-uploaded `download_key=true` files
  pulled directly off the site -- not written from guesses. The literal
  form varies more than it first looked: `Password/パスワード: betaMiku4`,
  `DLキー： ar844775`, bare `鍵:DEC741` (no "DL" prefix), `Pass nyannyan`
  (no separator at all), `パスワード　「youmou」` (full-width space, no colon,
  bracket-quoted) are all real examples now handled, always restricted to a
  plain ASCII token. A later round of live sampling found bowlroll also
  draws real, substantial upload traffic from the Chinese-speaking MMD
  community, with its own password labels -- `下载密码`/`解压密码` (download/
  extraction password) and bare `密码` are now recognized too, found from a
  live sample plus real, file-id-specific community reports of the exact
  label used in specific files' own descriptions. Sampling also found this
  label is at least as often followed by something that is NOT a usable
  password -- a reference to find it elsewhere (another site's video
  description, an image, a value computed from both, or a separate terms-
  of-use section), a RIDDLE the downloader has to answer themselves ("pass:
  Who is the singer of this song?", "p@ss：ミクさんの年齢（公式設定）" -- one
  real uploader's entire catalog uses riddles this way, sampled live),
  ordinary prose that merely mentions the word, or explicit followers-only
  language -- and none of those are extracted. A deeper round of live
  sampling (pulling a prolific uploader's full file catalog, not just the
  site's small "latest 20" window) also found real LITERAL passwords this
  project's ASCII-only capture couldn't reach at all: two of one uploader's
  own files use real usernames, in Japanese/katakana, directly as the
  password itself (`PW: スガゼリ/KrmNami`, `PW: 浅蝕帯`) -- not a formula
  referring to one, an actual literal value. A second, narrower pass handles
  this: a per-character guard excludes common Chinese/Japanese grammatical
  particles from the character class itself (a SENTENCE needs particles to
  be grammatical; a short username essentially never has any), which
  generalizes to riddle/reference sentences built from words never seen
  before, not just ones on a list -- plus a trailing-boundary check closing
  a real leak that same sampling surfaced (the particle guard stops a
  candidate from continuing past a particle, but on its own would still
  accept the truncated prefix before it as if that were a complete, valid
  token). A third round of the same catalog-level sampling found a
  genuinely important bug in the EXISTING code, not just a gap: a real
  COMMENT on a popular file -- "So Were is the Pass for this One? It's NOT
  (sm39317209)!" -- was being wrongly parsed as if "for" were the password,
  because `find_published_password()` checks every comment on a file by
  design, not just the uploader's own text, and an ordinary English
  function word in a QUESTION about the password satisfied the same bare-
  whitespace capture "Pass nyannyan" legitimately needs. Fixed two ways: a
  large, principled function-word blocklist addition (articles,
  prepositions, pronouns, auxiliary verbs -- a password is essentially never
  one of these), plus a same-line question-mark check that rejects a whole
  line if it's phrased as a question, which generalizes beyond any fixed
  word list. The same round also found a password containing "/" was being
  silently truncated (`Pass:KhaslanaD/N/A` -> `KhaslanaD`, fixed by allowing
  "/" in the ASCII capture too) and a real, deliberately-unhandled gap: a
  literal password CAN be a multi-word phrase with spaces
  (`Pass:Keep it Always Forever`) -- not fixed, because the one safe-looking
  heuristic for "more text belongs to the password" is indistinguishable
  from the far more common "more text is just trailing commentary after a
  single-token password" (`Password: osmikuv4x see readme`, a real sample
  already relied on), and getting that the wrong way round is worse than
  the current wasted-attempt cost. See the function's docstring for the
  exact real examples of each that shaped it, on all sides.
* **An operator's own session** (`SESSION_COOKIE` in `pipeline.py`, read
  from the `BR_SESSION_COOKIE` environment variable, unset -- i.e. fully
  anonymous -- by default): used *only* as a fallback after the anonymous
  attempt is refused, and *only* for the download-check request and the
  file fetch that follows a success. The page, thumbnail, description,
  tags, comments and related-file fetches stay anonymous regardless of
  whether a session is configured. Getting a session actually usable does
  require one authenticated page load first (bowlroll's csrf tokens are
  session-bound -- a token scraped anonymously is refused on an
  authenticated request), but that load is never written to the WARC and
  nothing from it is kept beyond the token string: the authenticated view
  of the page itself must never become part of the archive. The
  download-check and file-fetch transactions that *do* use the session ARE
  recorded to the WARC with the `Cookie` header included as actually sent
  -- an explicit operator choice: the WARC should show precisely what
  happened. Operators who configure this are choosing to publish that
  session value as part of the archive; never hardcode a real session
  value into this repo, each operator sets their own, locally, if they want
  this at all. (`Authorization` -- unused anywhere in this codebase today
  -- still gets redacted by `http_request()` if one is ever added; only
  `Cookie` was made an exception, on request.)

**What either unlocks in practice is modest.** Sampling found the site's
real, dominant gate is "the uploader specifically approved this account as a
follower" (`permission`) -- not just having an account -- which a generic
session satisfies for essentially nothing. Whatever is still refused after
both is recorded as gated and left alone: not retried with a guessed
password, not probed further. Same rule this project's sibling
(`da-archiver`, for deviantart.com) follows for mature/gated content it has
no key for: never bypass an access control.

Sampling ~25 real files (the live "latest uploads" feed, plus the oldest ids
on the site) found zero set to fully-anonymous `public`. Gated-by-default
appears to be this site's real-world norm across *all* uploads -- but
bowlroll.net is also widely used as a private file-sharing tool, not only
as a public content site, so a random sample across every upload is
dominated by that private-sharing use. That does not make the genuinely
public content low-value: most publicly-circulated MMD models in the
community are hosted here, and this project captures full bytes for
whatever is public, plus whatever a published password or an operator's
own follow-relationships add on top. Metadata (itself genuinely at risk --
file pages, descriptions and comments disappear the moment an account is
deleted or a file is removed, same as any other site) is captured
unconditionally regardless of gating.

## How it works

Traced from bowlroll's own page JavaScript (every endpoint below was
confirmed against the real, live site, not guessed):

```
GET  /file/<id>                        page shell + embedded metadata
GET  /api/file/<id>/message            description text
GET  /api/file/<id>/tags               tags
GET  /api/file/<id>/comments?page=N    comments (paginated)
GET  /api/file/<id>/into-files         related/linked files
POST /api/file/<id>/download-check     -> {"url": "..."} iff allowed
GET  /user/<id>                        profile page shell + embedded bio
GET  /api/user/<id>/message            self-introduction text (説明文)
GET  /api/user/<id>/latest-files       the profile page's home-tab recent-
                                        activity widget (capped by design)
GET  /api/user/<id>/displayed-files    the "ファイル一覧" tab's COMPLETE file
                                        listing, paginated (page/next_flag)
```

`displayed-files`, not `latest-files`, is the complete per-user listing --
confirmed against a 35-file uploader (page 1 alone returned all 35,
`next_flag: 0`) after an earlier version of this project tested only
`latest-files`, found it capped at ~12 regardless of any pagination
parameter tried, and wrongly concluded no complete listing existed at all.

Both page shells also carry their illustration as a standard OpenGraph
`<meta property="og:image">` tag -- the file's thumbnail, or the user's
avatar (frequently hosted off-site entirely, on Twitter/Facebook/GitHub's own
profile-picture proxy) -- fetched and archived the same as everything else.
The file page's MD5/SHA1 checksums sit in a plain, static, readonly `<input>`
(an earlier version of this project wrongly assumed they were JS-rendered
and skipped them) and are scraped too.

Every one of those is written to the per-item WARC as a real, HTTP-framed
`response` record paired with a `request` record (status line, headers,
`WARC-IP-Address`, `WARC-Concurrent-To`) -- the convention every other
ArchiveTeam/IIPC WARC follows, written by a small, hand-rolled WARC/1.0
writer (`warcutil.py`) with no WARC-library dependency: ArchiveTeam's own
wiki rates `warcio` "No" for writing WARCs (long-standing data-preservation
bugs), and `qwarc` -- AT's own rapid-archiving framework -- has been
removing it from its writer for the same reason. `.warc.zst` (zstd, with the
project's shared trained dictionary when available) is used when
`zstandard` is installed; otherwise plain `.warc.gz`.

### `robots.txt`, and why the download IS fetched anyway

`https://bowlroll.net/robots.txt` disallows `/file/*/download-execution/`
among a few login/logout paths. This pipeline fetches it anyway, and that is
not a judgment call this project is making alone: [ArchiveTeam's own wiki
policy](https://wiki.archiveteam.org/index.php?title=Robots.txt) is to
disregard `robots.txt` for the most part, on the grounds that it is a
standard built for search engines, not preservation, and real `wget-at`
projects run with `-e robots=off` as a matter of course, not an exception.
The Internet Archive reached the same conclusion for the same reason and
has not honored `robots.txt` site-wide [since 2017](https://blog.archive.org/2017/04/17/robots-txt-meant-for-search-engines-dont-work-well-for-web-archives/).
This project's own use of the path is additionally narrower than either of
those general policies needs it to be: it is never crawled or walked as a
generic link -- the only way it is ever reached is the one, specific url the
site's own `/download-check` endpoint hands back for the one, specific file
currently being archived, exactly what clicking the real "Download" button
does, which is this project's entire purpose (preserving the file itself,
not just its page).

### Before you run this: concurrency and IP visibility

ArchiveTeam project channel topics conventionally state a recommended
concurrency and flag anything an operator should know; this project has no
channel to have stated them in, so: **recommended concurrency: 2** per
warrior instance. `bowlroll.net/robots.txt` declares no `Crawl-delay` at all
(unlike deviantart.com's, which specifies `1`) -- `DELAY` (`BR_DELAY`,
default 2.0s between sub-items) is this project's own, more conservative
choice, not something the site asks for, and it has not been tested at any
concurrency from any warrior-like IP, so 2 is a precautionary default
pending real-world reports, not a measured ceiling.

And: running this exposes your public IP to bowlroll.net, to whatever
third-party host serves an avatar (Twitter/Facebook/GitHub's own
profile-picture proxies), and to ArchiveTeam's tracker/rsync target when
reporting progress and uploading (ordinary server-side connection logging
in every case) -- neither is specific to this project, but AT's convention
is to say so.

## Setup instructions

### Docker (recommended)

```
docker build -t bowlroll-grab .
docker run bowlroll-grab --concurrent 2 YOURNICKHERE
```

### Without Docker

```
pip install -r requirements.txt
pip install git+https://github.com/ArchiveTeam/seesaw-kit.git
run-pipeline --concurrent 2 pipeline.py YOURNICKHERE
```

Seesaw-kit (last released 2017) needs a small Python 3.10+ compatibility shim
for both itself and its pinned `tornado` dependency; `warrior-install.sh`
installs it automatically inside Docker. Outside Docker, on Python 3.10+,
install it yourself before running anything that imports `seesaw`:

```
python3 -c "import sysconfig,shutil; p=sysconfig.get_paths()['purelib']; \
  shutil.copy('_py310_compat.py', p); \
  open(p+'/_py310_compat.pth','w').write('import _py310_compat')"
```

### Optional: using your own session

Unset by default -- fully anonymous. To let the download fallback described
above use your own bowlroll.net account, export your session cookie (e.g.
`brid=...`, from a logged-in browser's devtools) as an environment variable
before starting the pipeline, and never commit it anywhere:

```
export BR_SESSION_COOKIE="brid=your-own-session-value-here"
```

### Optional: live outlinks submission to ArchiveTeam's URLs project

Unset by default -- outlinks stay sidecar/WARC-only. If this project is
ever registered with ArchiveTeam and issued its own backfeed key for the
URLs project's queue (see "Scope" above for what that key actually is and
why a real one can't be hardcoded here), set it to turn on live,
per-batch submission:

```
export BR_URLS_BACKFEED_KEY="urls-the-real-key-archiveteam-issued-this-project"
```

Never set this to another project's real key (e.g. deviantart-grab's own,
visible in its public source) -- that submits this project's discovered
outlinks into a live production queue under someone else's project
identity, without authorization.

## Tests

```
pip install zstandard
python3 tests/test_core.py tests/test_pipeline.py
```

Both are fully offline (`test_core.py` mocks every HTTP call; `test_pipeline.py`
stubs seesaw itself). Run `bowlcore.py` directly against the live site to
exercise the real network path:

```
python3 -c "import bowlcore; print(bowlcore.archive_file('329670', '/tmp/out', log=print))"
python3 -c "import bowlcore; print(bowlcore.archive_profile('771977', '/tmp/out', log=print))"
```

Beyond these unit tests, the actual, unmodified `run-warrior3` ArchiveTeam
Warrior appliance has been run against this exact repository end to end
(mock tracker/rsync/Warrior HQ standing in for the real AT infrastructure;
the live bowlroll.net site was not mocked) -- see `SUBMISSION.md` §4 for
the full setup and result.

## Corpus size: a real estimate, not a guess

Methodology: a uniform-random sample of 80 file ids drawn from
`[1, 364210]` (the live upload frontier at sampling time, per the site's
own `/api/common-latest-files`), each fetched live and classified (see
`SUBMISSION.md` §2 for the full breakdown):

| outcome | share |
|---|---:|
| never existed (404) | 11.3% |
| existed, deleted by uploader | 46.3% |
| live, with parseable file-size metadata | 42.5% |

**Estimate: ≈155,000 live files totaling ≈4.7 TB.** Metadata-only
preservation (description, checksum, uploader) is real and unconditional
for the never-existed and deleted cases too -- the table above is
specifically about recoverable **file bytes**. Of the 42.5% live share,
only a further subset is openly downloadable without an account (see
"Scope" above for the `download_control` gate): 0 of the 34 live files
sampled in this round were gate-free. That gate rate reflects bowlroll.net
also being widely used as a private file-sharing tool across the full
population of uploads this sample draws from, not a reflection of the
value of its public content -- most publicly-circulated MMD models in the
community are hosted here, and this project captures full bytes for
every one of those. Byte-coverage across *all* uploads is narrower than
sibling tstorage.info's (see that project's own README) specifically
because a large share of bowlroll.net's total upload volume is
private-by-design, not because the site's public content is thin.

## Other problems

This hasn't gone through ArchiveTeam's review process yet -- there is no
official channel for it. Open an issue here in the meantime.

See `SUBMISSION.md` for the short-form reviewer brief: why this project
exists now (a same-community precedent site's recent total shutdown, and
bowlroll.net's own operators publicly fielding "are you next" questions),
the full corpus-size breakdown, and what's still open.
