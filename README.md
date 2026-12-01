# bowlroll-grab (logged-out content)

An ArchiveTeam-style warrior pipeline for [bowlroll.net](https://bowlroll.net/),
a long-running Japanese file-sharing site widely used for distributing MMD
(MikuMikuDance) models and motions, UTAU voicebanks, and related 3DCG/tool
files. This is a new, independent project proposal -- it has not gone through
ArchiveTeam's review process, and there is no evidence of an existing AT
project covering this site.

## Scope: logged-out only

Every file's page -- title, uploader, description, tags, comments,
related-file links, thumbnail, checksums -- and every uploader's profile
page -- bio fields, avatar, their page's own recent-uploads widget -- is
visible to anyone with no account. **Downloading** the file itself is a
separate, per-file permission the uploader sets (`download_control`):
`public` (anyone), `login` (any account), `permission` (the uploader's
individually-approved followers only), or `private`/`expired`/`limited`
(nobody, or nobody more).

This pipeline does **not** implement bowlroll's login flow. It archives every
file's metadata unconditionally, and genuinely attempts the real
download-check request anonymously for every file; when that succeeds (a
`public` file) the bytes are archived too. When it's refused, the file is
recorded as gated and left alone -- not retried with a guessed download key,
not worked around. That's the same rule this project's sibling
(`da-archiver`, for deviantart.com) follows for mature/gated content it has
no key for: never bypass an access control.

**What this means in practice**: sampling ~25 real files (the live
"latest uploads" feed, plus the oldest ids on the site) found zero set to
`public`. Gated-by-default appears to be this site's real-world norm, not the
exception. So realistically, this pass mostly preserves the metadata layer
(which is itself genuinely at risk -- file pages, descriptions and comments
disappear the moment an account is deleted or a file is removed, same as any
other site) while archiving the actual file bytes only for the minority that
happen to be public. A follow-up, explicitly-authorized logged-in pass could
reach much more of the actual file content, but that is a separate, later
phase and is not what this repository does.

## How it works

Traced from bowlroll's own page JavaScript (every endpoint below was
confirmed against the real, live site, not guessed):

```
GET  /file/<id>                     page shell + embedded metadata
GET  /api/file/<id>/message         description text
GET  /api/file/<id>/tags            tags
GET  /api/file/<id>/comments?page=N comments (paginated)
GET  /api/file/<id>/into-files      related/linked files
POST /api/file/<id>/download-check  -> {"url": "..."} iff anonymously allowed
GET  /user/<id>                     profile page shell + embedded bio
GET  /api/user/<id>/latest-files    the profile page's own recent-uploads
                                     widget (capped -- see bowlcore.py)
```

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
ArchiveTeam/IIPC WARC follows, built on
[`warcio`](https://github.com/webrecorder/warcio), the library ArchiveTeam's
own Python-based pipelines (`NewsGrabber-Warrior`, `instaudio-grab`) import
directly rather than hand-rolling record framing. `.warc.zst` (zstd, with the
project's shared trained dictionary when available) is used when
`zstandard` is installed; otherwise plain `.warc.gz`.

### `robots.txt`, and why the download IS fetched anyway

`https://bowlroll.net/robots.txt` disallows `/file/*/download-execution/`
among a few login/logout paths. This pipeline never crawls that path as a
generic link to follow -- the ONLY way it ever reaches a URL under it is the
one, specific url the site's own `/download-check` endpoint hands back for
the one, specific file currently being archived, exactly what clicking the
real "Download" button does. That is categorically different from a crawler
discovering and walking the path itself, which is what the Disallow exists to
stop, and it is also this project's entire purpose (preserving the file
itself, not just its page) -- identical in spirit to how real ArchiveTeam
`wget-at` projects run with `-e robots=off` specifically to fetch the actual
preservation target. Flagged here rather than silently decided either way;
a real ArchiveTeam review should weigh in before this runs at scale.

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

## Tests

```
pip install warcio zstandard
python3 tests/test_core.py tests/test_pipeline.py
```

Both are fully offline (`test_core.py` mocks every HTTP call; `test_pipeline.py`
stubs seesaw itself). Run `bowlcore.py` directly against the live site to
exercise the real network path:

```
python3 -c "import bowlcore; print(bowlcore.archive_file('329670', '/tmp/out', log=print))"
python3 -c "import bowlcore; print(bowlcore.archive_profile('771977', '/tmp/out', log=print))"
```

## Other problems

This hasn't gone through ArchiveTeam's review process yet -- there is no
official channel for it. Open an issue here in the meantime.
