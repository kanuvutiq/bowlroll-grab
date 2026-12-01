#!/usr/bin/env python3
"""Unit tests for bowlcore.py (no network needed)."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))
import bowlcore
from warcutil import WarcWriter

# A trimmed but structurally real file page: the #initialize div, the
# file-information <dl>, the checksum <input>s and the og:image tag exactly
# as bowlroll.net renders them (see bowlcore.py module docstring for where
# each piece was confirmed against the live site).
FAKE_PAGE = (
    '<html><head><title>MMD Motion data pack 01 - BowlRoll</title>'
    '<meta property="og:image" '
    'content="https://storage-file-image.bowlroll.net/storage/TOKEN123">'
    '</head><body><div class="file" id="initialize" data-r18_flag="false" '
    'data-myself="false" data-view="public" data-id="329670" '
    'data-download_control="permission" data-download_key="false" '
    'data-user_id="771977" data-client_id="0" '
    'data-csrf_token="TESTTOKEN123"><dl id="file-show-detail-menu">'
    '<dt>ファイル名</dt><dd>MMD Motion data pack 01.zip</dd>'
    '<dt>ファイルサイズ</dt><dd>884.30 KB</dd></dl>'
    '<input id="file-show-input-copy-md5" value="94f0245f13fed4d8b4e711b27ec20ea5" readonly>'
    '<input id="file-show-input-copy-sha1" '
    'value="0aaec0537efcc429e90316b54f8dd79c94d938ad" readonly>'
    '</body></html>'
)

# A trimmed but structurally real user profile page.
FAKE_PROFILE_PAGE = (
    '<html><head><title>WTHN_Ross - BowlRoll</title>'
    '<meta property="og:image" '
    'content="https://pbs.twimg.com/profile_images/x/y.jpg"></head>'
    '<body><div class="user" id="initialize" data-r18_flag="false" '
    'data-myself="false" data-view="public" data-id="771977" '
    'data-icon_url="https://pbs.twimg.com/profile_images/x/y.jpg" '
    'data-site="https://twitter.com/WTHN_Ross" data-country="대한민국" '
    'data-location="" data-common_count="25" data-sns="twitter" '
    'data-sns_link="1491693174955274240"></div></body></html>'
)


def test_parse_init():
    init = bowlcore.parse_init(FAKE_PAGE)
    assert init["id"] == "329670"
    assert init["download_control"] == "permission"
    assert init["download_key"] == "false"
    assert init["csrf_token"] == "TESTTOKEN123"
    assert bowlcore.parse_init("<html>no init div</html>") is None
    print("test_core: parse_init reads the #initialize div's data-* attributes")


def test_parse_details():
    details = bowlcore.parse_details(FAKE_PAGE)
    assert details["filename"] == "MMD Motion data pack 01.zip"
    assert details["filesize_display"] == "884.30 KB"
    # md5/sha1 sit in a readonly <input>, not the <dt>/<dd> pairs -- a
    # previous version of this parser wrongly assumed they were JS-rendered
    # and skipped them entirely
    assert details["md5"] == "94f0245f13fed4d8b4e711b27ec20ea5"
    assert details["sha1"] == "0aaec0537efcc429e90316b54f8dd79c94d938ad"
    print("test_core: parse_details reads filename/filesize/md5/sha1")


def test_parse_og_image_and_title():
    assert bowlcore.parse_og_image(FAKE_PAGE) == (
        "https://storage-file-image.bowlroll.net/storage/TOKEN123")
    assert bowlcore.parse_title(FAKE_PAGE) == "MMD Motion data pack 01 - BowlRoll"
    assert bowlcore.parse_og_image("<html></html>") is None
    assert bowlcore.parse_title("<html></html>") is None
    print("test_core: parse_og_image/parse_title read the thumbnail/avatar "
          "url and page title")


def test_parse_init_on_profile_page():
    # the SAME #initialize-div parser must work on a user page too
    # (class="user", not class="file")
    init = bowlcore.parse_init(FAKE_PROFILE_PAGE)
    assert init["id"] == "771977"
    assert init["site"] == "https://twitter.com/WTHN_Ross"
    assert init["sns"] == "twitter"
    print("test_core: parse_init also reads a user profile page's "
          "#initialize div")


def test_is_not_found():
    assert bowlcore.is_not_found(404, None)
    assert bowlcore.is_not_found(302, "https://bowlroll.net/errors/404.html")
    assert not bowlcore.is_not_found(200, "https://bowlroll.net/file/1")
    print("test_core: is_not_found recognizes both a bare 404 and the "
          "302-to-/errors/404.html a deleted file actually returns")


def _fake_request_table(table):
    """table: url (without query) -> (status, body_bytes_or_dict, content_type)"""
    def fake(url, method="GET", data=None, headers=None, **kw):
        base = url.split("?")[0]
        if base not in table:
            raise AssertionError("unexpected request: %s %s" % (method, url))
        status, body, ctype = table[base]
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode("utf-8")
        head = (b"HTTP/1.1 %d X\r\nContent-Type: %s\r\n\r\n"
               % (status, ctype.encode()))
        hdrs = {"Content-Type": ctype, "__raw_head__": head,
               "__request_line__": "%s %s HTTP/1.1" % (method, url),
               "__request_headers__": [("Host", "bowlroll.net")],
               "__ip__": "127.0.0.1", "__final_url__": url}
        return status, body, hdrs
    return fake


def test_archive_file_public_success():
    """The full happy path: page + message/tags/comments/into-files + an
    anonymous download-check that actually succeeds -- the rare "public"
    case -- and every one of those six HTTP transactions lands in the WARC
    as a real, HTTP-framed response record."""
    fid = "329670"
    table = {
        "https://bowlroll.net/file/329670": (200, FAKE_PAGE.encode("utf-8"), "text/html"),
        "https://storage-file-image.bowlroll.net/storage/TOKEN123":
            (200, b"\xff\xd8\xff\xe0FAKEJPEG", "image/jpeg"),
        "https://bowlroll.net/api/file/329670/message":
            (200, {"status": "success", "message": "hello"}, "application/json"),
        "https://bowlroll.net/api/file/329670/tags":
            (200, {"status": "success", "tags": [{"id": 1, "name": "MikuMikuDance"}]},
             "application/json"),
        "https://bowlroll.net/api/file/329670/comments":
            (200, {"status": "success", "comments": [], "next_flag": 0},
             "application/json"),
        "https://bowlroll.net/api/file/329670/into-files":
            (200, {"status": "success", "into_files": []}, "application/json"),
        "https://bowlroll.net/api/file/329670/download-check":
            (200, {"status": "success",
                  "url": "https://bowlroll.net/file/329670/download-execution/x"},
             "application/json"),
        "https://bowlroll.net/file/329670/download-execution/x":
            (200, b"PK\x03\x04FAKEZIPBYTES", "application/zip"),
    }
    real = bowlcore.http_request
    bowlcore.http_request = _fake_request_table(table)
    tmp = tempfile.mkdtemp()
    warc_path = os.path.join(tmp, "t.warc.gz")
    w = WarcWriter(warc_path)
    try:
        rec = bowlcore.archive_file(fid, tmp, warc=w, delay=0, log=lambda *_: None)
    finally:
        w.close()
        bowlcore.http_request = real

    assert rec["status"] == "archived", rec
    assert rec["message"]["message"] == "hello"
    assert rec["tags"]["tags"][0]["name"] == "MikuMikuDance"
    assert rec["download"]["ok"] is True
    assert rec["bytes"] == len(b"PK\x03\x04FAKEZIPBYTES")
    assert open(rec["file_path"], "rb").read() == b"PK\x03\x04FAKEZIPBYTES"
    assert rec["thumbnail_path"].endswith(".jpg")
    assert open(rec["thumbnail_path"], "rb").read() == b"\xff\xd8\xff\xe0FAKEJPEG"

    import warcutil
    recs = list(warcutil.read_records(warc_path))
    types_seen = []
    for h, _ in recs:
        for line in h.split("\r\n"):
            if line.startswith("WARC-Type:"):
                types_seen.append(line.split(": ", 1)[1])
    # warcinfo + 8 fetches (page, thumbnail, message, tags, comments,
    # into-files, download-check, the actual file bytes), each paired with a
    # request
    assert types_seen.count("warcinfo") == 1
    assert types_seen.count("response") == 8, types_seen
    assert types_seen.count("request") == 8, types_seen
    print("test_core: archive_file on a public file captures all eight "
          "transactions (page, thumbnail, message, tags, comments, "
          "into-files, download-check, file bytes) as real response/request "
          "pairs")


def test_archive_file_gated():
    """The common case: metadata archived in full, download-check correctly
    refused (403), bytes NOT fabricated or retried with a guessed key."""
    fid = "1"
    page = FAKE_PAGE.replace('data-id="329670"', 'data-id="1"').encode("utf-8")
    table = {
        "https://bowlroll.net/file/1": (200, page, "text/html"),
        "https://storage-file-image.bowlroll.net/storage/TOKEN123":
            (200, b"\xff\xd8\xff\xe0FAKEJPEG", "image/jpeg"),
        "https://bowlroll.net/api/file/1/message":
            (200, {"status": "success", "message": ""}, "application/json"),
        "https://bowlroll.net/api/file/1/tags":
            (200, {"status": "success", "tags": []}, "application/json"),
        "https://bowlroll.net/api/file/1/comments":
            (200, {"status": "success", "comments": [], "next_flag": 0},
             "application/json"),
        "https://bowlroll.net/api/file/1/into-files":
            (200, {"status": "success", "into_files": []}, "application/json"),
        "https://bowlroll.net/api/file/1/download-check": (403, b"<html>", "text/html"),
    }
    real = bowlcore.http_request
    bowlcore.http_request = _fake_request_table(table)
    tmp = tempfile.mkdtemp()
    try:
        rec = bowlcore.archive_file(fid, tmp, warc=None, delay=0, log=lambda *_: None)
    finally:
        bowlcore.http_request = real

    assert rec["status"] == "archived"
    assert rec["download"] == {"ok": False, "reason": "http_403"}
    assert rec["file_path"] is None
    assert rec["bytes"] is None
    print("test_core: archive_file on a gated file keeps full metadata, "
          "records the refusal, and does not fabricate or guess bytes")


def test_archive_file_needs_key_is_not_attempted():
    fid = "2"
    page = (FAKE_PAGE.replace('data-id="329670"', 'data-id="2"')
           .replace('data-download_key="false"', 'data-download_key="true"')
           ).encode("utf-8")
    table = {
        "https://bowlroll.net/file/2": (200, page, "text/html"),
        "https://storage-file-image.bowlroll.net/storage/TOKEN123":
            (200, b"\xff\xd8\xff\xe0FAKEJPEG", "image/jpeg"),
        "https://bowlroll.net/api/file/2/message":
            (200, {"status": "success", "message": ""}, "application/json"),
        "https://bowlroll.net/api/file/2/tags":
            (200, {"status": "success", "tags": []}, "application/json"),
        "https://bowlroll.net/api/file/2/comments":
            (200, {"status": "success", "comments": [], "next_flag": 0},
             "application/json"),
        "https://bowlroll.net/api/file/2/into-files":
            (200, {"status": "success", "into_files": []}, "application/json"),
        # deliberately NOT stubbing download-check: if archive_file tried it
        # anyway, the request table lookup would raise and fail this test
    }
    real = bowlcore.http_request
    bowlcore.http_request = _fake_request_table(table)
    tmp = tempfile.mkdtemp()
    try:
        rec = bowlcore.archive_file(fid, tmp, warc=None, delay=0, log=lambda *_: None)
    finally:
        bowlcore.http_request = real
    assert rec["download"] == {"ok": False, "reason": "needs_key"}
    print("test_core: a download-key-protected file is recorded as needing "
          "one, and download-check is never even called (no key to guess)")


def test_archive_file_not_found():
    # a deleted/nonexistent file 302s to /errors/404.html, landing at HTTP 200
    # on that final page -- is_not_found() must key off __final_url__, not
    # the terminal status code
    def fake(url, **kw):
        return 200, b"<html>not found</html>", {
            "__final_url__": "https://bowlroll.net/errors/404.html",
            "__raw_head__": b"HTTP/1.1 200 OK\r\n\r\n"}

    real = bowlcore.http_request
    bowlcore.http_request = fake
    try:
        rec = bowlcore.archive_file("999999999", tempfile.mkdtemp(), warc=None,
                                    delay=0, log=lambda *_: None)
    finally:
        bowlcore.http_request = real
    assert rec["status"] == "not_found"
    print("test_core: a deleted/nonexistent id is recognized via the "
          "redirect-to-/errors/404.html the site actually does")


def test_fetch_image_graceful_failure():
    """A broken avatar/thumbnail link must not raise -- it must not fail the
    whole item either."""
    def fake(url, **kw):
        return 404, b"not found", {"__raw_head__": b"HTTP/1.1 404 X\r\n\r\n"}

    real = bowlcore.http_request
    bowlcore.http_request = fake
    try:
        path = bowlcore.fetch_image("https://example.org/broken.jpg",
                                    tempfile.mkdtemp(), "x", None, lambda *_: None)
    finally:
        bowlcore.http_request = real
    assert path is None
    assert bowlcore.fetch_image(None, tempfile.mkdtemp(), "x", None,
                                lambda *_: None) is None
    print("test_core: fetch_image returns None (does not raise) for a "
          "missing url or a failed fetch")


def test_archive_profile_success():
    table = {
        "https://bowlroll.net/user/771977":
            (200, FAKE_PROFILE_PAGE.encode("utf-8"), "text/html"),
        "https://pbs.twimg.com/profile_images/x/y.jpg":
            (200, b"\xff\xd8\xff\xe0FAKEJPEG", "image/jpeg"),
        "https://bowlroll.net/api/user/771977/latest-files":
            (200, {"status": "success", "files": [{"id": 1, "title": "x"}]},
             "application/json"),
    }
    real = bowlcore.http_request
    bowlcore.http_request = _fake_request_table(table)
    tmp = tempfile.mkdtemp()
    warc_path = os.path.join(tmp, "t.warc.gz")
    w = WarcWriter(warc_path)
    try:
        rec = bowlcore.archive_profile("771977", tmp, warc=w, delay=0,
                                       log=lambda *_: None)
    finally:
        w.close()
        bowlcore.http_request = real

    assert rec["status"] == "archived", rec
    assert rec["title"] == "WTHN_Ross - BowlRoll"
    assert rec["init"]["site"] == "https://twitter.com/WTHN_Ross"
    assert rec["avatar_path"].endswith(".jpg")
    assert open(rec["avatar_path"], "rb").read() == b"\xff\xd8\xff\xe0FAKEJPEG"
    assert rec["recent_files"]["files"][0]["title"] == "x"

    import warcutil
    recs = list(warcutil.read_records(warc_path))
    types_seen = [l.split(": ", 1)[1] for h, _ in recs for l in h.split("\r\n")
                 if l.startswith("WARC-Type:")]
    # warcinfo + page + avatar + latest-files, each paired with a request
    assert types_seen.count("warcinfo") == 1
    assert types_seen.count("response") == 3, types_seen
    assert types_seen.count("request") == 3, types_seen
    print("test_core: archive_profile captures the page, avatar and "
          "recent-uploads widget as real response/request pairs")


def test_archive_profile_not_found():
    def fake(url, **kw):
        return 200, b"<html></html>", {
            "__final_url__": "https://bowlroll.net/errors/404.html",
            "__raw_head__": b"HTTP/1.1 200 OK\r\n\r\n"}

    real = bowlcore.http_request
    bowlcore.http_request = fake
    try:
        rec = bowlcore.archive_profile("999999999", tempfile.mkdtemp(),
                                       warc=None, delay=0, log=lambda *_: None)
    finally:
        bowlcore.http_request = real
    assert rec["status"] == "not_found"
    print("test_core: archive_profile recognizes a deleted/nonexistent "
          "user the same way archive_file does")


def main():
    test_parse_init()
    test_parse_details()
    test_parse_og_image_and_title()
    test_parse_init_on_profile_page()
    test_is_not_found()
    test_archive_file_public_success()
    test_archive_file_gated()
    test_archive_file_needs_key_is_not_attempted()
    test_archive_file_not_found()
    test_fetch_image_graceful_failure()
    test_archive_profile_success()
    test_archive_profile_not_found()
    print("test_core: all assertions passed")


if __name__ == "__main__":
    main()
