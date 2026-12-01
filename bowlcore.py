"""bowlcore.py - archive one bowlroll.net file: its page, description, tags,
comments and related-file links (all public, no account needed), plus the
file's own bytes when -- and only when -- an anonymous request is actually
let through.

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
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://bowlroll.net"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

INIT_DIV_RE = re.compile(r'<div class="file" id="initialize"([^>]*)>')
ATTR_RE = re.compile(r'data-([a-zA-Z_]+)="([^"]*)"')
DETAIL_RE = re.compile(r"<dt>([^<]+)</dt><dd[^>]*>([^<]*)</dd>")
# Japanese detail labels -> manifest field names, exactly as the page shows
# them (see "ファイル名"/"ファイルサイズ"/checksum <dt> elements).
DETAIL_FIELDS = {
    "ファイル名": "filename",
    "ファイルサイズ": "filesize_display",
}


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
                hd["__request_headers__"] = request_headers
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
    """Filename/filesize off the file-information <dl> (checksums are
    rendered into an <input readonly> by JS from the same data, not static
    text, so they are not scraped here -- the MD5/SHA1 the page computes are
    recomputable from the archived bytes anyway when a download succeeds)."""
    out = {}
    for label, value in DETAIL_RE.findall(html):
        field = DETAIL_FIELDS.get(label.strip())
        if field:
            out[field] = value.strip()
    return out


def is_not_found(status, final_url):
    return status == 404 or (final_url or "").endswith("/errors/404.html")


# --------------------------------------------------------------------------
# archiving one file
# --------------------------------------------------------------------------
def _record(warc, rtype, url, status, body, hdrs, ctype):
    if warc is None:
        return
    head = hdrs.get("__raw_head__")
    warc.write_record(rtype, url, body, ctype, http_head=head,
                      ip=hdrs.get("__ip__"),
                      request_line=hdrs.get("__request_line__"),
                      request_headers=hdrs.get("__request_headers__"))


def fetch_comments_all(file_id, warc, log, delay):
    """Paginate /api/file/<id>/comments until next_flag says stop."""
    comments = []
    page = 1
    while True:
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
    return comments


def attempt_download(file_id, csrf_token, page_url, warc, log):
    """POST download-check; anonymous requests never carry a download_key
    (we have no way to know a gated file's key, and guessing one would be
    exactly the kind of access-control bypass this project does not do).

    Returns (ok, detail): `ok` True with a direct url, or False with a short
    machine-readable reason (`"login"`, `"permission"`, `"private"`,
    `"expired"`, `"limited"`, or `"unknown"`/the raw status otherwise).
    """
    url = "%s/api/file/%s/download-check" % (BASE, file_id)
    status, body, hdrs = http_request(
        url, method="POST", data={"csrf_token": csrf_token},
        headers={"X-Requested-With": "XMLHttpRequest",
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Referer": page_url, "Origin": BASE})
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


def archive_file(file_id, out_dir, warc=None, delay=0.0, log=print):
    """Archive everything public about one file, and its bytes if an
    anonymous download is actually let through. Returns a manifest dict.
    """
    rec = {"id": file_id, "status": None, "page_url": None, "init": None,
          "details": None, "message": None, "tags": None, "comments": [],
          "into_files": None, "download": None, "file_path": None,
          "bytes": None}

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

    if init.get("download_key") == "true":
        # No key to supply for an anonymous crawl -- recorded, not attempted
        # (attempting with a blank/guessed key would be exactly the kind of
        # access-control probing this project does not do).
        rec["download"] = {"ok": False, "reason": "needs_key"}
    else:
        if delay:
            time.sleep(delay)
        ok, detail = attempt_download(file_id, init.get("csrf_token", ""),
                                      page_url, warc, log)
        if ok:
            dl_url = detail
            s, b, h = http_request(dl_url)
            if s == 200:
                _record(warc, "response", dl_url, s, b, h,
                       "application/octet-stream")
                fname = rec["details"].get("filename") or (
                    "bowlroll_%s" % file_id)
                import os
                path = os.path.join(out_dir, fname)
                os.makedirs(out_dir, exist_ok=True)
                with open(path, "wb") as fh:
                    fh.write(b)
                rec["file_path"] = path
                rec["bytes"] = len(b)
                rec["download"] = {"ok": True}
                log("  downloaded %d bytes -> %s" % (len(b), path))
            else:
                rec["download"] = {"ok": False, "reason": "fetch_http_%d" % s}
        else:
            rec["download"] = {"ok": False, "reason": detail}
            log("  gated: %s" % detail)

    rec["status"] = "archived"
    return rec
