"""bowlcore.py - archive bowlroll.net files and user profiles: file pages
(description, tags, comments, related-file links, thumbnail, outlinks),
profile pages (bio fields, self-introduction text, avatar, recent-uploads
widget, complete file listing, outlinks) -- all public, no account needed --
plus a file's own bytes when, and only when, an anonymous request is
actually let through.

bowlroll.net lets anyone view a file's page with no account at all, but
gates the download step behind a per-file `download_control`: "public"
(anyone -- confirmed rare: sampling ~25 real files across the latest-uploads
feed and old low ids found none), "login" (any account), "permission"
(the uploader's approved followers only), and "private"/"expired"/"limited"
(nobody, or nobody more). This project does not implement bowlroll's login
flow (credentials, 2FA, follow-approval are all out of scope for an
anonymous archiver) -- every file's metadata is archived regardless of
`download_control`, and the file's bytes are archived only when the site's
own `/download-check` endpoint actually returns one to an anonymous
request. A gated file is recorded as gated, not attempted further: the
same "never bypass an access control" rule this crawler's sibling project
(da-archiver, for deviantart.com) follows.

Reverse-engineered from bowlroll's own page JavaScript (every endpoint below
was traced from the real minified source, not guessed), confirmed by
exercising each one against real, live file pages:

    GET  /file/<id>                       page shell + embedded metadata
    GET  /api/file/<id>/message            description text
    GET  /api/file/<id>/tags               tag list
    GET  /api/file/<id>/comments?page=N    comments, paginated
    GET  /api/file/<id>/into-files         related/linked files
    POST /api/file/<id>/download-check     -> {"url": "..."} iff allowed
    GET  /user/<id>                       profile page shell + embedded bio
    GET  /api/user/<id>/message            self-introduction text ("説明文" --
                                           bowlroll's own label for it)
    GET  /api/user/<id>/latest-files       the profile page's own recent-
                                           uploads widget (capped, not a full
                                           listing -- see archive_profile)
    GET  /api/user/<id>/displayed-files    the complete file listing from the
                                           "ファイル一覧" tab, paginated

Both page shells also carry their illustration as a standard OpenGraph
`<meta property="og:image">` tag (the file's thumbnail; the user's avatar,
frequently hosted off-site entirely on Twitter/Facebook/GitHub's own
profile-picture proxy) -- fetched and archived the same as everything else.

Plain external links found in a file's description/comments, or a user's
self-introduction/linked site, are collected as `outlinks` -- candidates for
ArchiveTeam's URLs project (tracker `urls`, IA collection `archiveteam_urls`;
NOT the older, unrelated URLTeam project, which only archives URL-shortener
mappings like bit.ly). ArchiveTeam's real, official `*-grab` projects feed
these into the URLs project automatically at archive time via a live
backfeed API (`POST https://legacy-api.arpa.li/backfeed/legacy/<key>`,
confirmed directly from deviantart-grab/reddit-grab/etc.'s own source, see
warcutil.submit_backfeed's docstring) -- `pipeline.py` implements the
identical mechanism behind an explicit, off-by-default operator setting,
since `<key>` is a project-and-queue-specific credential only ArchiveTeam
issues once a project is registered, which this one isn't. See
extract_outlinks for what is and isn't a candidate, and the sidecar/WARC
resource record each one gets regardless of whether backfeed is configured.

User ids are, like file ids, a bare sequential integer space starting at 1
(confirmed by sampling low ids and the current frontier via
`/api/common-latest-files`'s own `user_id` fields) -- `bowlroll-items` seeds
both independently.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import warcutil

BASE = "https://bowlroll.net"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

INIT_DIV_RE = re.compile(r'<div class="(?:file|user)" id="initialize"([^>]*)>')
ATTR_RE = re.compile(r'data-([a-zA-Z_]+)="([^"]*)"')
DETAIL_RE = re.compile(r"<dt>([^<]+)</dt><dd[^>]*>([^<]*)</dd>")
# Japanese detail labels -> manifest field names, exactly as the page shows
# them (see "ファイル名"/"ファイルサイズ" <dt> elements).
DETAIL_FIELDS = {
    "ファイル名": "filename",
    "ファイルサイズ": "filesize_display",
}
# The MD5/SHA1 are NOT in those <dt>/<dd> pairs -- they sit in a readonly
# <input>, filled in server-side (confirmed by viewing the raw HTML; an
# earlier version of this file wrongly assumed they were JS-rendered from
# data fetched some other way, and skipped them entirely).
MD5_RE = re.compile(r'id="file-show-input-copy-md5"[^>]*value="([^"]*)"')
SHA1_RE = re.compile(r'id="file-show-input-copy-sha1"[^>]*value="([^"]*)"')
# The real thumbnail/avatar url -- not the "...thumbnail_now_loading_*.gif"
# lazyload placeholder that sits in the <img src=>, confirmed present on
# both file and user pages as the standard OpenGraph image tag.
OG_IMAGE_RE = re.compile(r'<meta property="og:image" content="([^"]*)"')
TITLE_RE = re.compile(r"<title>([^<]*)</title>")


class BowlError(Exception):
    """Raised for any unrecoverable fetch/parse problem."""


# --------------------------------------------------------------------------
# low-level HTTP, with the same WARC-provenance capture as the deviantart
# archiver's dacore.http_get: a WARC `response` record needs the real HTTP
# transaction (status line + headers), and a paired `request` record needs
# what was actually asked for, not just what came back.
# --------------------------------------------------------------------------
def http_request(url, method="GET", data=None, headers=None, retries=4,
                 timeout=60, backoff=3.0):
    """Returns (status, body_bytes, headers_dict). Never raises on a plain
    HTTP error status (403/404/etc. are meaningful outcomes here, not
    failures) -- only on a genuine network failure after retries."""
    hdrs = {"User-Agent": UA, "Accept-Language": "ja,en-US;q=0.9,en;q=0.8"}
    if headers:
        hdrs.update(headers)
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")

    parsed = urllib.parse.urlsplit(url)
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    request_line = "%s %s HTTP/1.1" % (method, path)
    request_headers = ([("Host", parsed.netloc)] + list(hdrs.items())
                       + [("Accept-Encoding", "identity"), ("Connection", "close")])
    # Cookie is recorded as actually sent, not redacted -- an explicit
    # operator choice (the WARC should show precisely what happened,
    # including which session was used, for anyone verifying the capture
    # later). Operators who configure SESSION_COOKIE are choosing to publish
    # that value as part of the archive and should treat it accordingly
    # (e.g. a session dedicated to this, not reused elsewhere, if that
    # matters to them). Authorization stays redacted by default -- nothing
    # in this codebase sends one today, but a bearer token is a different
    # kind of secret than a site's own session cookie and defaults to the
    # more conservative choice if one is ever added.
    recorded_request_headers = [
        (k, "[REDACTED]" if k.lower() in ("authorization",) else v)
        for k, v in request_headers
    ]

    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
            try:
                resp = urllib.request.urlopen(req, timeout=timeout)
            except urllib.error.HTTPError as exc:
                resp = exc  # HTTPError IS a response-like object (has .read/.headers/.code)
            with resp:
                resp_body = resp.read()
                status = resp.code if hasattr(resp, "code") else resp.status
                hd = dict(resp.headers)
                try:
                    ver = {9: "HTTP/1.0", 10: "HTTP/1.1", 11: "HTTP/1.1"}.get(
                        getattr(resp, "version", 11), "HTTP/1.1")
                except Exception:
                    ver = "HTTP/1.1"
                reason = getattr(resp, "reason", "") or ""
                lines = ["%s %s %s" % (ver, status, reason)]
                for k, v in resp.headers.items():
                    lines.append("%s: %s" % (k, v))
                hd["__raw_head__"] = ("\r\n".join(lines) + "\r\n\r\n").encode(
                    "utf-8", "replace")
                hd["__request_line__"] = request_line
                hd["__request_headers__"] = recorded_request_headers
                hd["__final_url__"] = resp.geturl() if hasattr(resp, "geturl") else url
                try:
                    hd["__ip__"] = resp.fp.raw._sock.getpeername()[0]
                except Exception:
                    hd["__ip__"] = None
                return status, resp_body, hd
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
            if attempt < retries - 1:
                time.sleep(backoff * (attempt + 1))
                continue
            raise BowlError("network error for %s: %s" % (url, exc)) from exc
    raise BowlError("gave up on %s: %s" % (url, last))


def http_get_json(url, log=print):
    status, body, hdrs = http_request(url)
    if status != 200:
        log("  %s -> HTTP %s" % (url, status))
        return None, hdrs
    try:
        return json.loads(body.decode("utf-8", "replace")), hdrs
    except ValueError:
        return None, hdrs


# --------------------------------------------------------------------------
# page / API parsing
# --------------------------------------------------------------------------
def parse_init(html):
    """The `#initialize` div's `data-*` attributes: id, csrf_token,
    download_control, download_key, r18_flag, user_id, user_name, ..."""
    m = INIT_DIV_RE.search(html)
    if not m:
        return None
    return dict(ATTR_RE.findall(m.group(1)))


def parse_details(html):
    """Filename/filesize off the file-information <dl>, plus the MD5/SHA1
    out of their readonly <input>s (see MD5_RE/SHA1_RE)."""
    out = {}
    for label, value in DETAIL_RE.findall(html):
        field = DETAIL_FIELDS.get(label.strip())
        if field:
            out[field] = value.strip()
    m = MD5_RE.search(html)
    if m:
        out["md5"] = m.group(1)
    m = SHA1_RE.search(html)
    if m:
        out["sha1"] = m.group(1)
    return out


def parse_og_image(html):
    m = OG_IMAGE_RE.search(html)
    return m.group(1) if m else None


def parse_title(html):
    m = TITLE_RE.search(html)
    return m.group(1).strip() if m else None


def is_not_found(status, final_url):
    """True for both ways a file/user id can be unreachable: an id that never
    existed (302s to /errors/404.html) and a file that existed but was
    deleted by its uploader (302s to the distinct /file/deleted tombstone --
    confirmed by random-sampling the id space: most samples that returned
    200 with no parseable detail were this case, not a 404)."""
    final_url = final_url or ""
    return (status == 404 or final_url.endswith("/errors/404.html")
            or final_url.endswith("/file/deleted"))


# --------------------------------------------------------------------------
# password-gated files: the ArchiveTeam uploader.jp precedent
# (https://wiki.archiveteam.org/index.php/Uploader.jp) -- "Files can be put
# behind a password, provided by the uploader next to where the URL is
# pasted ('パス：XYZ', 'pass：XYZ'), also in the file comment or account
# description." Confirmed real and common on bowlroll.net too by sampling
# real file descriptions. This is not a bypass: the password is public
# information the uploader chose to publish themselves, in the one place
# anyone who finds the file is guaranteed to see -- not guessed,
# brute-forced, or taken from anywhere the uploader didn't put it for this
# purpose.
#
# Sampling real descriptions (both a targeted web search and live random/
# recent download_key=true files pulled directly off the site) found the
# label is at least as often followed by a REFERENCE to find the password
# elsewhere as by the literal password, and that the literal form itself
# varies more than the first pass here assumed:
#   literal (extract):   "Password/パスワード: betaMiku4"     (colon)
#                         "DLキー： ar844775"                  (full-width colon)
#                         "鍵:DEC741"                          (bare "鍵", no "DL")
#                         "Pass nyannyan"                      (NO separator at all)
#                         "パスワード　「youmou」"              (no colon; full-width
#                                                              space; bracket-quoted)
#                         "Pass:PhainonSTAR"                   (live sample, 2026-12)
#   reference (do not):  "パスワードはこちらです http://nicovideo.jp/..."
#                         "DLパスは公開画像に記載しています" (in an image)
#                         "DL鍵：8桁数字＝動画番号+投稿日" (computed from a
#                         video id/date -- not extractable at all)
#                         "(PWはこちら↑)" (points at a link just above)
#                         "the password is https://youtube.com/..." (a link)
#                         "ダウンロード鍵は、以下動画の説明文にて https://youtu.be/..."
#                         (live sample, 2026-12 -- full word "ダウンロード鍵",
#                         not the "DL鍵" abbreviation, still just a pointer)
#                         "合計16文字のパスワードは利用規約内に記載" (live sample,
#                         2026-12 -- points at a separate terms-of-use section)
#   explicitly private:  "パスワードは相互フォロワー限定 http://privatter..."
#                         (followers-only; must never be used even though a
#                         link follows the label)
#   a RIDDLE, not a
#   literal password
#   (do not extract):    "pass:Who is the singer of this song？（Chinese）"
#                         (live sample, 2026-12) -- the "password" is really
#                         a question the downloader has to answer themselves;
#                         same disposition as a computed value, just phrased
#                         as a question. "Who" alone is 3 ASCII letters and
#                         satisfies the literal-capture length/charset on its
#                         own, so it needs its own rejection (see
#                         NOT_A_PASSWORD_RE's who/what/when/where/why/how/
#                         which) -- being on the "reference/computed" list
#                         isn't enough when the giveaway word is the START of
#                         a sentence, not a pointer word. One real uploader's
#                         own catalog (sampled live, 2026-12) turned out to
#                         use this convention -- always a riddle, never a
#                         literal value, across every file of theirs sampled
#                         -- for an entire personal "p@ss：<riddle in
#                         Japanese>" labeling style; see PASSWORD_LABEL_CJK_RE
#                         for why none of those extract either.
#
# A live sample pulled directly off the site in 2026-12 ("下载密码：模型原作者
# 名字（全名）加改模作者名字（两个汉字）中间没有符号" -- "the download password is
# [original author's full name] + [two characters of the editing author's
# name], no symbol between them") surfaced a label category the first pass
# here missed entirely: bowlroll draws real, substantial upload traffic from
# the Chinese-speaking MMD community (that file's own description is written
# almost entirely in Chinese), and they use their own password labels, not
# just translated/mixed Japanese or English ones. That particular sample is
# itself a computed value, not extractable -- same disposition as its
# Japanese "DL鍵：8桁数字＝..." counterpart -- but it is real, direct evidence
# that "下载密码" (download password) is a real label in real descriptions, so
# a LITERAL one in that form needs to be caught too. A follow-up targeted
# search for the same context (real Chinese-language discussion of specific,
# named bowlroll/niconico file ids and the exact label seen in each one's own
# description) turned up "解压密码" (extraction/unzip password) repeated
# across multiple independent, file-id-specific real reports -- e.g. "bowlroll
# 上144150...解压密码就在readme里" (file 144150's extraction password is in its
# own readme) and "没有下载密码但是有解压密码，readme里有提示" (file 180520 has no
# download password but does have an extraction password, hinted in the
# readme) -- the same real-label-naming pattern as "解凍パスワード" already
# covered for Japanese, just not yet for Chinese.
#
# "鍵"/"キー" bare (meaning just "key") are real, ordinary Japanese words
# with plenty of unrelated uses, so they're only accepted here with an
# explicit colon-like separator, not bowlroll's own looser "just whitespace"
# form that the more specific/English labels get -- the explicit separator
# is the signal that THIS particular "key" is being used as a label. Bare
# "密码" (just "password" in Chinese) gets the same treatment for the same
# reason -- no live sample of a colon-less bare "密码" was found, so it is
# not given the looser form the way bare "Pass"/"パス" are.
# --------------------------------------------------------------------------
PASSWORD_LABEL_RE = re.compile(
    r"[*]{0,2}(?:"
      r"(?:Password|パスワード|パス|Pass|PW|p@ss|DL\s*[キ鍵]ー?|ダウンロード鍵|解凍パスワード|DLパス|"
      r"下载密码|解压密码)[*]{0,2}"
      r"(?:[^\S\n]*[/／]?[^\S\n]*(?:パスワード)?[^\S\n]*[:：=→][^\S\n]*"  # colon/equals/arrow
      r"|[^\S\n]+)"  # or just whitespace ("Pass nyannyan", no colon at all)
      r"|"
      r"(?:鍵|キー|密码)[*]{0,2}[^\S\n]*[:：=→][^\S\n]*"  # bare "key"/"password": separator required
    r")"
    r"[*]{0,2}[「\"'(（]?"
    # Reject a url outright, in a lookahead, BEFORE the ASCII-word capture
    # below gets a chance to run: that capture stops at the first ":" in
    # "http://...", i.e. at "http" -- which would otherwise slip past a
    # post-capture "starts with http" check entirely, since by then the
    # "://" is gone.
    r"(?!https?://)"
    # ASCII only, deliberately: every literal password actually found while
    # sampling real descriptions was plain ASCII alphanumeric. Allowing
    # Japanese characters here was the one real miss while testing this
    # against real samples: "DL鍵：8桁数字＝動画番号..." (a formula referring
    # to an external video, not a password) matched as one until this was
    # narrowed, because its text happens not to start with any of the
    # NOT_A_PASSWORD_RE marker words below.
    #
    # "/" is included despite not being a typical "password character": a
    # live sample ("Pass:KhaslanaD/N/A") is a real literal password built
    # from two show-title abbreviations joined with one, truncated to
    # "KhaslanaD" without it -- the same real shape "スガゼリ/KrmNami" already
    # established for PASSWORD_LABEL_CJK_RE, just in plain ASCII this time.
    r"([A-Za-z0-9_/-]{3,30})",
    re.IGNORECASE)
# A candidate immediately after the label that is actually a pointer
# elsewhere, or ordinary descriptive prose, not a password -- only relevant
# for the bare-whitespace separator form, where there is no colon to signal
# "a value follows" the way there usually is.
#
# A live sample ("pass:Who is the singer of this song？（Chinese）") found a
# whole category this list missed: a RIDDLE -- the "password" is really a
# question the downloader has to answer themselves, same disposition as a
# puzzle/computed-value password (see PASSWORD_LABEL_CJK_RE below for the
# non-ASCII version of the same thing), just phrased as an English question
# this time. Unlike the bare-whitespace case the rest of this list exists
# for, this one slips in through the COLON-separated path: "Who" alone
# satisfies the length-3 ASCII capture and isn't on the list otherwise,
# so a real-sentence lead-in word has to be rejected on its own terms, not
# just here/see/refer-style pointer words.
#
# A second live sample -- this time a real COMMENT, not the uploader's own
# description, on a popular file: "So Were is the Pass for this One? It's
# NOT (sm39317209)!" -- found this list still wasn't enough: a commenter
# ASKING about the password (not the uploader stating it) hits the bare-
# whitespace branch exactly the way "Pass nyannyan" legitimately does,
# and "for" is an ordinary English function word, not a pointer/riddle
# word, so it wasn't on this list either. This matters specifically because
# `find_published_password()` checks every comment on a file, not just the
# uploader's own text, by design (see its docstring) -- a real risk, not a
# hypothetical one, since a wrongly-"extracted" word would get submitted to
# bowlroll's own download-check as an incorrect guess. Common English
# function words (articles, prepositions, conjunctions, auxiliary verbs,
# pronouns) are added wholesale here rather than chasing individual
# examples one at a time, since a password is essentially never one of
# these by construction, and a sentence ABOUT a password uses them
# constantly.
NOT_A_PASSWORD_RE = re.compile(
    r"^(?:here|see|refer|is|are|was|not|none|no|system|unknown|hidden|"
    r"protected|required|needed|included|same|given|found|located|written|"
    r"who|what|when|where|why|how|which|"
    # common English function words -- a sentence ABOUT a password (a
    # question, a request, a description of where to find it) is built from
    # these; an actual password essentially never is one
    r"a|an|the|for|and|or|but|nor|so|yet|in|on|at|to|of|by|with|from|"
    r"this|that|these|those|it|its|you|your|i|we|they|he|she|him|her|"
    r"them|his|their|our|my|me|us|do|does|did|has|have|had|can|could|"
    r"will|would|should|must|may|might|shall|if|than|then|also|too|"
    # a bilingual label written in the OTHER order ("パスワード Password :")
    # must not capture the second label word as if it were the value
    r"password|pass|pw)$", re.IGNORECASE)
PRIVATE_HINT_RE = re.compile(
    r"フォロワー限定|相互フォロワー|限定公開|プライベート|DM(?:で|にて)|followers?[\s-]?only",
    re.IGNORECASE)

# A second, narrower pass for a real pattern the ASCII-only capture above
# cannot reach at all: a LITERAL password that is itself non-ASCII. Live
# samples, both from the same uploader's own separate files ("PW: スガゼリ/
# KrmNami", "PW: 浅蝕帯" -- real usernames, used directly as the password,
# not a formula referring to one) -- confirm this is a real, deliberate
# convention, not a one-off. It is not folded into PASSWORD_LABEL_RE above
# because the risk that justified ASCII-only there is exactly as real here:
# Japanese/Chinese do not space-delimit words, so a POINTER or RIDDLE
# sentence ("the password is in the video described below"; "pw：在这首歌出现
# 的集数里，拒绝了舞蹈特训的外星人的名字" -- a real live sample: "the name (4
# Japanese characters) of the alien who refused dance training, in the
# episode this song appears in") is, to a character class alone,
# indistinguishable from a username.
#
# Two independent defenses, matching the two different shapes those turned
# out to take in real samples:
#
# 1. A per-character guard excludes a short list of Chinese/Japanese
#    grammatical particles (の/は/が/を/に/で/と, 的/了/这/那/里/是/在/有/不/就/
#    都/也/和/与/或/把/被/给) from the character class itself, rather than
#    pattern-matching whole words afterwards -- a SENTENCE needs particles to
#    be grammatical ("在...里" = "in the ... [that]...", "...的..." =
#    possessive), a short username/proper-noun essentially never does, and
#    this generalizes to sentences built from words this file has never
#    seen, not just ones on a list. Confirmed against the real riddle sample
#    above: "在" alone (the first character) is excluded, so the match
#    cannot even begin.
# 2. NOT_A_PASSWORD_CJK_RE rejects a candidate containing any of a short list
#    of words that showed up, repeatedly, across every real "pointer" sample
#    sampled so far (both in this file and the session that preceded it) --
#    for a terse NOUN-PHRASE pointer ("上記参照", "記載") that carries no
#    particles at all for (1) to catch.
#
# Neither is an attempt at an exhaustive dictionary or a real NLP parse --
# just the real vocabulary and grammatical shape actually observed in real
# samples. Colon/equals/arrow is always required here -- no live sample of a
# bare, separator-less non-ASCII value was found, so (unlike bare "Pass"/
# "パス") it is not given that form.
#
# A third defense closes a leak the first two don't: the particle guard only
# stops a candidate from CONTINUING past a particle -- it doesn't reject
# outright having matched a shorter, truncated prefix up to that point. A
# real sample makes the risk concrete: "p@ss：ミクさんの年齢（公式設定）" (a
# riddle -- the password is Miku's canonical age, not literal) stops
# correctly at "の", but without a check on what follows, "ミクさん" (truncated
# off the front of that same sentence, not a password at all) would have
# been accepted as if it were a complete, valid token. A trailing negative
# lookahead rejects the whole match whenever another CJK character
# immediately follows it, since every real literal sample is reliably
# followed by punctuation, a bracket, whitespace, or the end of the string --
# never more CJK text that the particle guard merely gave up on.
#
# "p@ss" (an obfuscated "pass", avoiding a literal "pass"/"password" string)
# and the full-width arrow "→" as a bare separator are both real, repeated
# conventions from one uploader's own files, sampled live -- always in front
# of a riddle in that sampling, never a literal value, but real and
# deliberate either way, so both forms are recognized here too (and in
# PASSWORD_LABEL_RE above, for a literal ASCII one in that shape).
_CJK_RANGE = "぀-ヿ一-龯"
_CJK_PARTICLES = "のはがをにでと的了这那里是在有不就都也和与或把被给"
PASSWORD_LABEL_CJK_RE = re.compile(
    r"[*]{0,2}(?:Password|パスワード|パス|Pass|PW|p@ss|DL\s*[キ鍵]ー?|ダウンロード鍵|解凍パスワード|DLパス|"
    r"下载密码|解压密码|鍵|キー|密码)[*]{0,2}"
    r"[^\S\n]*[/／]?[^\S\n]*(?:パスワード)?[^\S\n]*[:：=→][^\S\n]*"
    r"[*]{0,2}[「\"'(（]?"
    r"(?!https?://)"
    r"((?:(?![" + _CJK_PARTICLES + r"])[" + _CJK_RANGE + r"])"
    r"(?:(?![" + _CJK_PARTICLES + r"])[" + _CJK_RANGE + r"A-Za-z0-9_/-]){1,19})"
    # If a CJK character immediately follows the captured span, the particle
    # guard above stopped mid-run rather than at a real token boundary --
    # e.g. "ミクさんの年齢" stops at "の", but silently accepting the "ミクさん"
    # prefix as if it were a complete, valid token would still be wrong (it's
    # a truncated fragment of a sentence, not a username). Reject the whole
    # match rather than leak a truncated prefix: a real username is reliably
    # followed by punctuation, a bracket, whitespace, or the end of the
    # string in every live sample, never more CJK text.
    r"(?![" + _CJK_RANGE + r"])",
    re.IGNORECASE)
NOT_A_PASSWORD_CJK_RE = re.compile(
    r"こちら|参照|記載|上記|下記|動画|説明|欄|以下|画像|コメント|桁|数字|名字|名前|投稿|日時"
)


def extract_public_password(message):
    """A password the uploader posted themselves, in plain text, in the
    file's own description -- never guessed, never fetched from anywhere
    else. Returns the password string, or None when nothing safely
    extractable was found: a reference to another site/image/computed value,
    or explicit followers-only language anywhere in the text, are both
    treated as "no usable password" rather than guessed at.

    Known, deliberate gap: a live sample ("Pass:Keep it Always Forever")
    showed a real literal password can itself be a multi-word phrase with
    spaces. This returns just the first word ("Keep") for that case -- a
    guess that will simply fail bowlroll's own download-check, same net
    effect as returning None, just with one wasted attempt -- rather than
    trying to capture the whole phrase. The reason is a second, equally
    real, far more common live sample this would collide with: "Password/
    パスワード: osmikuv4x see readme" -- trailing commentary (not part of the
    password) after a single-token real password. Both look identical to a
    simple heuristic ("more word-like text follows on the same line"), and
    getting this tradeoff wrong in the other direction -- silently
    swallowing real trailing commentary into a wrong, longer "password" --
    is strictly worse than the current wasted-attempt cost, so this is left
    unhandled rather than guessed at with an unreliable heuristic."""
    if not message:
        return None
    if PRIVATE_HINT_RE.search(message):
        return None
    for m in PASSWORD_LABEL_RE.finditer(message):
        candidate = m.group(1)
        if NOT_A_PASSWORD_RE.match(candidate):
            continue
        # A second, more general defense alongside NOT_A_PASSWORD_RE's word
        # list: if the rest of this line is a QUESTION ("So Were is the Pass
        # for this One?", a real comment), it's someone ASKING about the
        # password, not the uploader stating it -- reject the whole line
        # rather than try to list every function word a question could use.
        line_end = message.find("\n", m.end())
        line_tail = message[m.end():line_end if line_end != -1 else len(message)]
        if "?" in line_tail or "？" in line_tail:
            continue
        return candidate
    # Second pass: a literal non-ASCII (username-shaped) password -- see
    # PASSWORD_LABEL_CJK_RE. Tried only after the ASCII pass finds nothing,
    # so a real ASCII literal always wins when (in principle) both could
    # match different label occurrences in the same message.
    for m in PASSWORD_LABEL_CJK_RE.finditer(message):
        candidate = m.group(1)
        if NOT_A_PASSWORD_CJK_RE.search(candidate):
            continue
        return candidate
    return None


def find_published_password(texts):
    """Try extract_public_password() against each text in turn, in order,
    returning the first hit. Each candidate is checked independently (never
    joined into one blob first) so that e.g. one unrelated comment
    mentioning "followers only" can't suppress a real password published
    elsewhere in the same file's description -- PRIVATE_HINT_RE only ever
    disqualifies the single text it actually appears in."""
    for text in texts:
        password = extract_public_password(text)
        if password:
            return password
    return None


# --------------------------------------------------------------------------
# outlinks: candidates for ArchiveTeam's URLs project (tracker `urls`, not
# the unrelated URLTeam project)
# --------------------------------------------------------------------------
# bowlroll.net's own domains, including its two CDN hosts: links to these
# resolve back onto bowlroll.net itself, which this archiver already covers
# directly, so they are not "outlinks" in the sense a human curating
# ArchiveTeam/urls-sources would care about.
_INTERNAL_DOMAINS = ("bowlroll.net", "storage-file-image.bowlroll.net",
                    "storage-user-icon.bowlroll.net")
_OUTLINK_RE = re.compile(r'https?://[^\s<>"\')\]]+')


def extract_outlinks(texts):
    """External links found in a file's description/comments, or a user's
    linked site -- a description that links to the real niconico video or
    seiga page a password lives on (see extract_public_password) is exactly
    the kind of candidate this exists for, same role it plays for the
    actual password in that other case: public information the uploader
    chose to put there, collected, not fetched further.

    `texts`: an iterable of plain-text strings to scan (the caller decides
    which fields are in scope -- see archive_file/archive_profile).

    This does NOT submit anywhere by itself: there is no API, only a manual
    process (compress a list, upload it via transfer.archivete.am with a
    token from a channel op, post the resulting link in the URLs project's
    own IRC channel -- see https://wiki.archiveteam.org/index.php/URLs "How
    to help if you have lists of URLs"). This project's deviantart.com
    sibling, da-archiver, collects outlinks the same way for the same
    reason and does not submit them either (confirmed by checking its code,
    not just its docs). This only collects candidates as a manifest/WARC
    sidecar an operator could use to do that manual submission themselves.
    """
    seen, out = set(), []
    for text in texts:
        if not text:
            continue
        for url in _OUTLINK_RE.findall(text):
            url = url.rstrip(").,;:!?’'\"")
            # A real, confirmed live crash found while adding this same
            # extract_outlinks convention to this warrior family's
            # newsmth-grab sibling: some real free text produces a
            # URL-shaped substring urlsplit() raises ValueError on
            # ("Invalid IPv6 URL") rather than just finding no hostname.
            # Never let failing to extract one outlink abort the whole
            # archive.
            try:
                host = (urllib.parse.urlsplit(url).hostname or "").lower()
            except ValueError:
                continue
            if not host or any(host == d or host.endswith("." + d)
                              for d in _INTERNAL_DOMAINS):
                continue
            if url not in seen:
                seen.add(url)
                out.append(url)
    return out


# --------------------------------------------------------------------------
# archiving one file
# --------------------------------------------------------------------------
def _record(warc, rtype, url, status, body, hdrs, ctype):
    if warc is None:
        return None
    head = hdrs.get("__raw_head__")
    return warc.write_record(rtype, url, body, ctype, http_head=head,
                             ip=hdrs.get("__ip__"),
                             request_line=hdrs.get("__request_line__"),
                             request_headers=hdrs.get("__request_headers__"))


def write_outlinks_sidecar(page_url, outlinks, out_dir, name_prefix, warc):
    """Local file + WARC `resource` record for a page's outlinks, same
    convention as the comments/tags/message sidecars -- see extract_outlinks
    for what this is (and is not) for."""
    if not outlinks:
        return None
    path = os.path.join(out_dir, name_prefix + ".outlinks.txt")
    os.makedirs(out_dir, exist_ok=True)
    text = "\n".join(outlinks) + "\n"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    if warc is not None:
        warc.write_record("resource", page_url + "#outlinks.txt",
                          text.encode("utf-8"), "text/plain")
    return path


def fetch_image(url, out_dir, out_name, warc, log, seen_images=None):
    """Fetch and archive one image (a file's thumbnail, a user's avatar).
    Avatars are frequently hosted off bowlroll.net entirely (Twitter/
    Facebook/GitHub profile-picture proxies) -- fetched and WARCed all the
    same, since losing the page without its own illustration is exactly the
    kind of incomplete capture this project exists to avoid. Returns the
    local path, or None if the fetch failed (never raises: a broken avatar
    link must not fail the whole item) or was deduped (see below).

    `seen_images`, when given, is a dict the caller owns across a whole
    batch (one multi-item WARC): the exact same image url turning up twice
    -- confirmed real and common, not hypothetical, by sampling real
    profiles: many accounts with no custom avatar share the literal same
    `storage-user-icon.bowlroll.net/icon_none.png` url, and plenty more
    share Twitter's own generic `default_profile_normal.png` -- is not
    re-fetched or re-stored; a `revisit` record is written instead (ISO
    28500: duplicate content, not a second download or a second copy in the
    WARC), the same rule this project's deviantart.com sibling (da-archiver)
    applies to a deviation image repeated across pages.
    """
    if not url:
        return None
    if seen_images is not None and url in seen_images:
        prior = seen_images[url]
        if warc is not None:
            warc.write_revisit(url, url, prior["date"], prior["digest"])
        log("  image already archived this batch (%s); wrote a revisit "
            "record instead of re-fetching" % url)
        return None
    try:
        status, body, hdrs = http_request(url)
    except BowlError as exc:
        log("  image fetch failed %s: %s" % (url, exc))
        return None
    ctype = hdrs.get("Content-Type", "application/octet-stream").split(";")[0]
    result = _record(warc, "response", url, status, body, hdrs, ctype)
    if status != 200:
        log("  image fetch %s -> HTTP %s" % (url, status))
        return None
    if seen_images is not None and result is not None:
        date, _record_id = result
        seen_images[url] = {"date": date, "digest": warcutil.sha1_digest(body)}
    ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
          "image/webp": ".webp"}.get(ctype, "")
    path = os.path.join(out_dir, out_name + ext)
    os.makedirs(out_dir, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(body)
    return path


def fetch_comments_all(file_id, warc, log, delay, max_pages=2000):
    """Paginate /api/file/<id>/comments until next_flag says stop.

    max_pages is a safety cap, not an expected real limit: nothing stops a
    buggy or adversarial response from setting next_flag forever, and
    without a cap that would hang this one sub-item indefinitely instead
    of just archiving what it fetched and moving on."""
    comments = []
    page = 1
    while page <= max_pages:
        url = "%s/api/file/%s/comments?page=%d" % (BASE, file_id, page)
        status, body, hdrs = http_request(url)
        _record(warc, "response", url, status, body, hdrs, "application/json")
        if status != 200:
            break
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            break
        comments.extend(data.get("comments") or [])
        if not data.get("next_flag"):
            break
        page += 1
        if delay:
            time.sleep(delay)
    else:
        log("  warning: comments for %s hit the %d-page safety cap"
           % (file_id, max_pages))
    return comments


def attempt_download(file_id, csrf_token, page_url, warc, log,
                     download_key=None, cookie=None):
    """POST download-check. `download_key` is only ever a password the
    uploader published themselves in the file's own description (see
    extract_public_password) -- never guessed. `cookie`, when given, is an
    operator-supplied bowlroll.net session, used ONLY for this request and
    the direct file fetch that follows a success -- never for the page or
    any other metadata fetch (see archive_file).

    Returns (ok, detail): `ok` True with a direct url, or False with a short
    machine-readable reason (`"login"`, `"permission"`, `"private"`,
    `"expired"`, `"limited"`, or `"unknown"`/the raw status otherwise).
    """
    url = "%s/api/file/%s/download-check" % (BASE, file_id)
    data = {"csrf_token": csrf_token}
    if download_key:
        data["download_key"] = download_key
    headers = {"X-Requested-With": "XMLHttpRequest",
              "Accept": "application/json, text/javascript, */*; q=0.01",
              "Referer": page_url, "Origin": BASE}
    if cookie:
        headers["Cookie"] = cookie
    status, body, hdrs = http_request(url, method="POST", data=data, headers=headers)
    _record(warc, "response", url, status, body, hdrs,
           "application/json" if status == 200 else "text/html")
    if status != 200:
        return False, "http_%d" % status
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return False, "bad_json"
    if data.get("status") == "success" and data.get("url"):
        return True, data["url"]
    return False, "no_url_in_response"


def mint_authenticated_csrf_token(file_id, cookie, log):
    """Fetch the file page WITH the session cookie attached, purely to read
    off a csrf_token that matches that authenticated session (bowlroll's
    csrf tokens are session-bound: confirmed by testing a token scraped from
    an anonymous fetch against an authenticated download-check -- 403,
    every time, only a token from a cookie-bearing fetch of the same page
    works). This fetch is deliberately NOT passed a `warc` and nothing it
    returns is kept beyond the token string: the authenticated view of the
    page itself must never become part of the archive, only the download
    transaction that follows it. Returns the token, or None.
    """
    url = "%s/file/%s" % (BASE, file_id)
    try:
        status, body, _ = http_request(url, headers={"Cookie": cookie})
    except BowlError as exc:
        log("  session token fetch failed: %s" % exc)
        return None
    if status != 200:
        return None
    init = parse_init(body.decode("utf-8", "replace"))
    return init.get("csrf_token") if init else None


def _save_download(file_id, out_dir, rec, status, body, hdrs, url, warc, log):
    _record(warc, "response", url, status, body, hdrs, "application/octet-stream")
    fname = (rec["details"] or {}).get("filename") or ("bowlroll_%s" % file_id)
    path = os.path.join(out_dir, fname)
    os.makedirs(out_dir, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(body)
    rec["file_path"] = path
    rec["bytes"] = len(body)
    log("  downloaded %d bytes -> %s" % (len(body), path))


def _try_one_download(file_id, out_dir, rec, csrf_token, page_url, warc, log,
                      download_key=None, cookie=None):
    """One download-check + (if successful) the byte fetch. Updates
    rec["download"]/rec["file_path"]/rec["bytes"] and returns True/False."""
    ok, detail = attempt_download(file_id, csrf_token, page_url, warc, log,
                                  download_key=download_key, cookie=cookie)
    if not ok:
        rec["download"] = {"ok": False, "reason": detail}
        return False
    dl_url = detail
    dl_headers = {"Cookie": cookie} if cookie else None
    s, b, h = http_request(dl_url, headers=dl_headers)
    if s != 200:
        rec["download"] = {"ok": False, "reason": "fetch_http_%d" % s}
        return False
    _save_download(file_id, out_dir, rec, s, b, h, dl_url, warc, log)
    rec["download"] = {"ok": True}
    return True


def archive_file(file_id, out_dir, warc=None, delay=0.0, log=print,
                 session_cookie=None, seen_images=None):
    """Archive everything public about one file, and its bytes if a
    download is let through. Returns a manifest dict.

    `seen_images`, when given, is a dict the caller owns across a whole
    batch (one multi-item WARC): passed straight through to fetch_image()
    for the thumbnail, so the exact same image url repeated across several
    files in one batch is deduped via a `revisit` record instead of
    re-fetched -- see fetch_image's docstring for why this is a real,
    measured case here, not a hypothetical one.

    `session_cookie` is entirely optional and off by default: an operator's
    own bowlroll.net session (e.g. `"brid=..."`), used ONLY as a fallback
    when the anonymous attempt is refused, and ONLY for the download-check
    request and the direct file fetch that follows a success -- never for
    the page fetch above, the thumbnail, or the message/tags/comments/
    into-files calls, which stay fully anonymous regardless. Getting a
    session-matched csrf_token for that fallback does require one
    authenticated page fetch (bowlroll's tokens are session-bound -- see
    mint_authenticated_csrf_token), but that fetch is never recorded to the
    WARC and nothing from it is kept beyond the token itself: the
    authenticated view of the page must never become part of the archive.
    The download-check and file-fetch transactions that DO use the session
    are recorded as actually sent, Cookie header included -- an explicit
    operator choice (see http_request): the WARC should show precisely what
    happened. Operators who configure this are choosing to publish that
    session value as part of the archive.
    """
    rec = {"id": file_id, "status": None, "page_url": None, "init": None,
          "details": None, "message": None, "tags": None, "comments": [],
          "into_files": None, "download": None, "password_extracted": False,
          "file_path": None, "outlinks": [],
          "bytes": None, "thumbnail_path": None}

    page_url = "%s/file/%s" % (BASE, file_id)
    rec["page_url"] = page_url
    status, body, hdrs = http_request(page_url)
    final_url = hdrs.get("__final_url__")
    if is_not_found(status, final_url):
        rec["status"] = "not_found"
        return rec
    if status != 200:
        rec["status"] = "http_%d" % status
        return rec
    html = body.decode("utf-8", "replace")
    _record(warc, "response", page_url, status, body, hdrs, "text/html")

    init = parse_init(html)
    if not init:
        rec["status"] = "unparseable"
        return rec
    rec["init"] = init
    rec["details"] = parse_details(html)
    log("file %s: %s (control=%s)" % (
        file_id, rec["details"].get("filename"), init.get("download_control")))

    thumb_url = parse_og_image(html)
    rec["thumbnail_path"] = fetch_image(
        thumb_url, out_dir, "file_%s_thumbnail" % file_id, warc, log,
        seen_images=seen_images)
    if delay:
        time.sleep(delay)

    for key, fn in (("message", "message"), ("tags", "tags"),
                    ("into-files", "into_files")):
        url = "%s/api/file/%s/%s" % (BASE, file_id, key)
        s, b, h = http_request(url)
        _record(warc, "response", url, s, b, h, "application/json")
        if s == 200:
            try:
                rec[fn] = json.loads(b.decode("utf-8", "replace"))
            except ValueError:
                pass
        if delay:
            time.sleep(delay)

    rec["comments"] = fetch_comments_all(file_id, warc, log, delay)

    texts = [(rec.get("message") or {}).get("message")]
    texts += [c.get("comment") for c in rec["comments"]]
    rec["outlinks"] = extract_outlinks(texts)
    write_outlinks_sidecar(page_url, rec["outlinks"], out_dir,
                          "file_%s" % file_id, warc)

    needs_key = init.get("download_key") == "true"
    password = None
    if needs_key:
        # ArchiveTeam's Uploader.jp precedent (the operator's own citation
        # for this feature) names three places a published password turns
        # up: the file's own description, a comment, or the uploader's
        # account description. The first two are already fetched above at
        # zero extra cost; the third costs one more request, so it's only
        # made when the first two came up empty -- live sampling (as part
        # of this session's corpus-size estimate) found only 1/34 randomly
        # sampled gated files had one in its own description, so this extra
        # place is worth the one conditional request.
        candidates = [(rec.get("message") or {}).get("message")]
        candidates += [c.get("comment") for c in rec["comments"]]
        password = find_published_password(candidates)
        if not password:
            uploader_id = init.get("user_id")
            if uploader_id:
                url = "%s/api/user/%s/message" % (BASE, uploader_id)
                s, b, h = http_request(url)
                _record(warc, "response", url, s, b, h, "application/json")
                if s == 200:
                    try:
                        uploader_msg = json.loads(
                            b.decode("utf-8", "replace")).get("message")
                    except ValueError:
                        uploader_msg = None
                    password = extract_public_password(uploader_msg)
        rec["password_extracted"] = bool(password)
        if password:
            log("  found a published password (description/comment/uploader "
                "bio); trying it")

    if needs_key and not password:
        # No key to supply -- recorded, not attempted (attempting with a
        # blank/guessed key would be exactly the kind of access-control
        # probing this project does not do; see extract_public_password for
        # what does and doesn't count as the uploader publishing one).
        rec["download"] = {"ok": False, "reason": "needs_key"}
    else:
        if delay:
            time.sleep(delay)
        ok = _try_one_download(file_id, out_dir, rec, init.get("csrf_token", ""),
                               page_url, warc, log, download_key=password)
        if not ok and password:
            rec["download"]["password_tried"] = password
        if not ok and session_cookie:
            log("  anonymous attempt failed (%s); retrying with the "
                "configured session" % rec["download"]["reason"])
            if delay:
                time.sleep(delay)
            fresh_csrf = mint_authenticated_csrf_token(file_id, session_cookie, log)
            if fresh_csrf:
                if delay:
                    time.sleep(delay)
                _try_one_download(file_id, out_dir, rec, fresh_csrf, page_url,
                                  warc, log, download_key=password,
                                  cookie=session_cookie)
                if password and not rec["download"]["ok"]:
                    rec["download"]["password_tried"] = password
            else:
                log("  could not get an authenticated csrf_token; "
                    "session not attempted")
        if not rec["download"]["ok"]:
            log("  gated: %s" % rec["download"]["reason"])

    rec["status"] = "archived"
    return rec


def fetch_displayed_files_all(user_id, r18, warc, log, delay, max_pages=2000):
    """Paginate /api/user/<id>/displayed-files until next_flag says stop.

    This -- not /api/user/<id>/latest-files, the home tab's small recent-
    activity widget -- is the real "ファイル一覧" (file list) tab's endpoint,
    and it genuinely does return the complete list: confirmed against a
    35-file uploader (page 1 alone returned all 35, next_flag 0) after an
    earlier version of this project wrongly concluded, from only testing
    `latest-files`, that no complete per-user listing existed at all.
    (Harmless duplication with file-id-based discovery either way: this is
    extra provenance of what the profile page itself showed, not the only
    way those files get found.)

    max_pages is a safety cap, not an expected real limit: nothing stops a
    buggy or adversarial response from setting next_flag forever, and
    without a cap that would hang this one sub-item indefinitely instead
    of just archiving what it fetched and moving on."""
    files = []
    page = 1
    prefix = "/r18" if r18 else ""
    while page <= max_pages:
        url = "%s/api%s/user/%s/displayed-files?page=%d" % (BASE, prefix, user_id, page)
        status, body, hdrs = http_request(url)
        _record(warc, "response", url, status, body, hdrs, "application/json")
        if status != 200:
            break
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            break
        files.extend(data.get("files") or [])
        if not data.get("next_flag"):
            break
        page += 1
        if delay:
            time.sleep(delay)
    else:
        log("  warning: displayed-files for %s hit the %d-page safety cap"
           % (user_id, max_pages))
    return files


def archive_profile(user_id, out_dir, warc=None, delay=0.0, log=print,
                    seen_images=None):
    """Archive a user's profile page: bio fields, avatar, self-introduction
    text (`/api/user/<id>/message` -- bowlroll's own label for this field is
    "説明文", "description text"; shown as "not entered" on a page with
    none), the profile page's own recent-uploads widget
    (`/api/user/<id>/latest-files`), and the complete file listing from its
    "ファイル一覧" tab (`/api/user/<id>/displayed-files`, paginated). Returns
    a manifest dict.

    `seen_images`, when given, is a dict the caller owns across a whole
    batch: passed straight through to fetch_image() for the avatar, so
    accounts sharing the literal same avatar url within one batch (very
    common -- see fetch_image's docstring) are deduped via a `revisit`
    record instead of re-fetched.
    """
    rec = {"id": user_id, "status": None, "page_url": None, "init": None,
          "title": None, "message": None, "avatar_path": None,
          "recent_files": None, "displayed_files": None, "outlinks": []}

    page_url = "%s/user/%s" % (BASE, user_id)
    rec["page_url"] = page_url
    status, body, hdrs = http_request(page_url)
    final_url = hdrs.get("__final_url__")
    if is_not_found(status, final_url):
        rec["status"] = "not_found"
        return rec
    if status != 200:
        rec["status"] = "http_%d" % status
        return rec
    html = body.decode("utf-8", "replace")
    _record(warc, "response", page_url, status, body, hdrs, "text/html")

    init = parse_init(html)
    if not init:
        rec["status"] = "unparseable"
        return rec
    rec["init"] = init
    rec["title"] = parse_title(html)
    log("user %s: %s (site=%s)" % (user_id, rec["title"], init.get("site")))

    avatar_url = parse_og_image(html)
    rec["avatar_path"] = fetch_image(
        avatar_url, out_dir, "user_%s_avatar" % user_id, warc, log,
        seen_images=seen_images)
    if delay:
        time.sleep(delay)

    msg_url = "%s/api/user/%s/message" % (BASE, user_id)
    s, b, h = http_request(msg_url)
    _record(warc, "response", msg_url, s, b, h, "application/json")
    if s == 200:
        try:
            rec["message"] = json.loads(b.decode("utf-8", "replace"))
        except ValueError:
            pass
    if delay:
        time.sleep(delay)

    r18 = init.get("r18_flag") == "true"
    url = "%s/api%s/user/%s/latest-files" % (BASE, "/r18" if r18 else "", user_id)
    s, b, h = http_request(url)
    _record(warc, "response", url, s, b, h, "application/json")
    if s == 200:
        try:
            rec["recent_files"] = json.loads(b.decode("utf-8", "replace"))
        except ValueError:
            pass
    if delay:
        time.sleep(delay)

    rec["displayed_files"] = fetch_displayed_files_all(user_id, r18, warc, log, delay)

    texts = [(rec.get("message") or {}).get("message")]
    site = init.get("site")
    if site:
        texts.append(site if site.startswith("http") else "https://" + site)
    rec["outlinks"] = extract_outlinks(texts)
    write_outlinks_sidecar(page_url, rec["outlinks"], out_dir,
                          "user_%s" % user_id, warc)

    rec["status"] = "archived"
    return rec
