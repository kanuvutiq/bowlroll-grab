#!/usr/bin/env python3
"""Unit tests for bowlcore.py (no network needed)."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))
import bowlcore
import warcutil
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
    # an id that never existed lands on /errors/404.html; an id that existed
    # but was deleted by its uploader lands on the distinct /file/deleted
    # tombstone instead -- both found live, by random-sampling the id space
    # for this session's corpus-size estimate (most "found" samples with no
    # parseable detail turned out to be this second case, not a 404)
    assert bowlcore.is_not_found(404, None)
    assert bowlcore.is_not_found(302, "https://bowlroll.net/errors/404.html")
    assert bowlcore.is_not_found(302, "https://bowlroll.net/file/deleted")
    assert not bowlcore.is_not_found(200, "https://bowlroll.net/file/1")
    print("test_core: is_not_found recognizes a bare 404, a never-existed "
          "id's redirect to /errors/404.html, and a deleted file's "
          "redirect to the distinct /file/deleted tombstone")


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
        # empty message/comments -> the fallback checks the uploader's own
        # account bio too; also empty, so still no password to find
        "https://bowlroll.net/api/user/771977/message":
            (200, {"status": "success", "message": ""}, "application/json"),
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


def test_extract_public_password():
    """Real patterns found sampling real bowlroll.net descriptions -- a
    targeted web search, plus live random and recently-uploaded
    download_key=true files pulled directly off the site (see bowlcore.py
    for the ArchiveTeam uploader.jp precedent). Literal passwords must be
    extracted in whatever real form they take; references elsewhere,
    computed values, ordinary prose and explicit followers-only language
    must not be mistaken for one."""
    cases = [
        # literal, colon-separated
        ("Password/パスワード: betaMiku4", "betaMiku4"),
        ("**Password/パスワード**: osmikuv4x see readme", "osmikuv4x"),
        ("最新版READMEDLキー： ar844775", "ar844775"),
        ("DEC741です。\n鍵:DEC741\n\n12.1 ファイルが...", "DEC741"),
        ("PW: xyz123", "xyz123"),
        # literal, NO separator at all -- real live samples
        ("Pass nyannyan", "nyannyan"),
        ("パスワード　「youmou」", "youmou"),  # full-width space + bracket-quoted
        # live sample, 2026-12 (bilingual Chinese description, English label)
        ("预览:https://bili2233.cn/TbX3b4F\nPass:PhainonSTAR", "PhainonSTAR"),
        # Chinese labels -- live sample (下载密码) + real file-id-specific
        # community reports of 解压密码 (see bowlcore.py); literal forms
        # exercised here since no live LITERAL Chinese sample was caught
        ("配布视频：https://www.bilibili.com/video/xyz\n下载密码：mikuLove3", "mikuLove3"),
        ("解压密码：hana2024", "hana2024"),
        ("密码:qwe789", "qwe789"),
        # literal, NON-ASCII (username-shaped) -- live samples, 2026-12, both
        # from the same uploader's own separate files (see
        # PASSWORD_LABEL_CJK_RE)
        ("original: はるまきごはん\r\nust: スガゼリ/KrmNami\r\n\r\n"
         "PW: スガゼリ/KrmNami", "スガゼリ/KrmNami"),
        ("original: はるまきごはん\r\nust: 浅蝕帯\r\n\r\nPW: 浅蝕帯", "浅蝕帯"),
        # literal, containing "/" -- live sample, 2026-12: two show-title
        # abbreviations joined with one, truncated to "KhaslanaD" without
        # "/" in the allowed charset (same real shape as "スガゼリ/KrmNami"
        # above, in plain ASCII this time)
        ("预览:https://b23.tv/nddQ4TU\nPass:KhaslanaD/N/A", "KhaslanaD/N/A"),
        # a large batch of real literal "Pass:"/"Password:"/"Password："
        # samples from one uploader's own catalog, live, 2026-12 -- plain
        # ASCII, confirming the existing form still works at scale
        ("预览:https://bili2233.cn/M491IlA\nPass:PhainonCityBlue",
         "PhainonCityBlue"),
        ("Pass:0305\n预览:https://bili2233.cn/4EKZb7M", "0305"),
        ("Password：Phainoncatchcatch", "Phainoncatchcatch"),
        # full-word "ダウンロード鍵" (not the "DL鍵" abbreviation) WITH a colon
        # -- live sample, 2026-12; a literal value in this exact label form
        ("ダウンロード鍵: abc123", "abc123"),
        # references elsewhere (must not extract)
        ("パスワードはこちらです http://www.nicovideo.jp/watch/sm29804223", None),
        ("DL鍵12桁の数字： 動画投稿日時", None),
        ("DL鍵：8桁数字＝動画番号sm以下8桁+動画投稿日の月日4桁（足し算）", None),
        ("パスワードは動画の主コメに。", None),
        ("DLパスは公開画像に記載しています", None),
        ("DLパスsm31738209参照", None),
        ("https://seiga.nicovideo.jp/seiga/im11906743", None),
        ("2023年配布動画\n→https://www.nicovideo.jp/watch/sm42772675\n(PWはこちら↑)", None),
        ("the password is https://www.youtube.com/watch?v=zHbSk81z7OI", None),
        # live sample, 2026-12: full-word "ダウンロード鍵" (not "DL鍵") pointing
        # elsewhere, and a computed-Chinese-name-formula password (also a
        # live sample) -- neither is extractable
        ("【鬼滅のMMD】\nダウンロード鍵は、以下動画の説明文にて\n"
         "https://youtu.be/QhYE9D7_QqE", None),
        ("配布视频：https://www.bilibili.com/video/BV1Jx14zgE1N\n\n"
         "使用规则参照文件内Readme\n\n"
         "下载密码：模型原作者名字（全名）加改模作者名字（两个汉字）中间没有符号", None),
        # live sample, 2026-12: the password is "noted in the terms of use"
        # (a separate section/file), not given inline
        ("合計16文字のパスワードは利用規約内に記載 \n2025/5/31　ver.1.00公開", None),
        # live sample, 2026-12: a RIDDLE, not a literal value -- "Who" alone
        # would otherwise satisfy the plain-ASCII literal capture
        ("please follow my rules!\npass:Who is the singer of this song？"
         "（Chinese）", None),
        # live sample, 2026-12: a Chinese riddle (figure out an alien's name
        # from the episode) -- the CJK pass's particle guard (在/这/的/里 all
        # appear) must reject this, not just the word-blacklist
        ("pw：在这首歌出现的集数里，拒绝了舞蹈特训的外星人的名字（日语四文字）", None),
        # live sample, 2026-12: bare "密码" pointing elsewhere, no colon
        ("video：https://www.bilibili.com/video/BV188be6QEEw/\n\n"
         "密码在视频简介。", None),
        # "p@ss" label (obfuscated "pass") + full-width arrow separator --
        # both real, repeated conventions from one uploader's own files,
        # sampled live, 2026-12; always riddles in that uploader's own
        # catalog, never a literal value
        ("p@ss：ミクさんの年齢（公式設定）\nhttps://www.nicovideo.jp/watch/"
         "sm45897823", None),
        ("https://www.nicovideo.jp/watch/sm45954048\np@ss→ "
         "リリアの想定年齢。ヒント約●●●歳", None),
        ("https://www.nicovideo.jp/watch/sm45833340\np@ss："
         "カラスバさんの英語名（すべて小文字）", None),
        ("https://www.nicovideo.jp/watch/sm45631786\n\n"
         "pass：カラスバさんの所属する組の名前。", None),
        ("https://www.nicovideo.jp/watch/sm45488086\n"
         "pass：フロイドの身長（数字3文字）", None),
        # a literal "p@ss" IS extracted when one actually occurs (synthetic,
        # since every live p@ss sample found was a riddle)
        ("p@ss: miku3939", "miku3939"),
        # regression test for a real leak this expansion found and fixed:
        # the CJK pass's particle guard stops a candidate from CONTINUING
        # past a particle, but without a trailing boundary check it would
        # still accept the TRUNCATED prefix before that particle as if it
        # were a complete, valid token ("ミクさん" out of "ミクさんの年齢") --
        # exercised directly against an already-recognized bare label so this
        # can't silently come back even if the "p@ss"-specific samples above
        # were ever removed
        ("鍵：ミクさんの年齢（公式設定）", None),
        # live sample, 2026-12: a real COMMENT (not the uploader's own
        # description) asking about the password, not stating it -- "for" is
        # an ordinary English word, not a pointer/riddle word already on the
        # list, so this is a genuinely distinct regression case from the
        # "Who is..." one above (that one slips in via the colon path;
        # this one is the bare-whitespace path "Pass nyannyan" legitimately
        # uses). This matters because find_published_password() checks every
        # comment on a file, not just the uploader's own text.
        ("So Were is the Pass for this One? It's NOT (sm39317209)!", None),
        # same root cause, constructed to exercise the function-word list
        # directly rather than only the question-mark guard
        ("Pass given below in the readme", None),
        ("Password found on his twitter", None),
        ("PW located in description", None),
        # more real riddle samples, 2026-12, from the same "DLキー:<riddle>"
        # convention as the ones above, all with "の" particles throughout
        ("DLキー:「自宅でナチュラルに女装する男子」と数々のコラボ商品を発表してきた"
         "ワンピース専門店さんの名前をアルファベット8文字(頭文字のみ大文字)で", None),
        ("DLキー:このキャラのお父さんの名前を漢字2字で\n"
         "https://seiga.nicovideo.jp/seiga/im7875827参照", None),
        # a HINT about the key, not the key itself, and with no separator at
        # all after "DLキー" (immediately followed by "ヒント", not a colon) --
        # correctly never even reaches a label match
        ("DLキーヒント\n\n・カタカナ4文字\n・「ボツ」\n・逆から書かないこと", None),
        # explicitly private (must not extract even with a link present)
        ("パスワードは相互フォロワー限定 http://privatter.net/p/4", None),
        # ordinary prose mentioning the word, no value at all
        ("Password: protected", None),
        ("No password needed for this file.", None),
        ("#魔法少女推活中\n本家 nogi\nust授权二次配布", None),
        ("キーボードセット です", None),  # "キー" is just part of "keyboard" here
        ("密码设置功能は未実装です", None),  # bare "密码", no colon -- ordinary prose
        # bilingual label written in reverse order must not capture the
        # second label word as if it were the value
        ("パスワード Password :\nhttps://www.youtube.com/shorts/x", None),
        (None, None),
        ("", None),
    ]
    for message, expected in cases:
        got = bowlcore.extract_public_password(message)
        assert got == expected, (message, got, expected)
    # Known, deliberate gap (see extract_public_password's docstring): a
    # live sample showed a real literal password can be a multi-word phrase.
    # This is NOT the right answer for archiving purposes (the full phrase
    # is needed to actually unlock the file), but it's a documented,
    # evidence-weighed tradeoff, not an oversight -- pin the current,
    # intentional behaviour so a future change here is a deliberate choice,
    # not an accident.
    assert bowlcore.extract_public_password("Pass:Keep it Always Forever") \
        == "Keep"
    print("test_core: extract_public_password finds a literal, "
          "uploader-published password in whatever real form it takes "
          "(colon-separated, bare whitespace, bracket-quoted, English/"
          "Japanese/Chinese labels) and nothing else -- not a reference "
          "elsewhere, a computed value, ordinary prose, or a followers-only "
          "one")


def test_extract_outlinks():
    texts = [
        "see https://www.nicovideo.jp/watch/sm29804223 for details.",
        "also https://bowlroll.net/file/1 (internal, must be excluded)",
        "and https://storage-file-image.bowlroll.net/x (internal CDN, excluded)",
        None,  # must not raise on a missing field
        "duplicate: https://www.nicovideo.jp/watch/sm29804223 again",
        "trailing punctuation: https://example.org/path), end.",
    ]
    got = bowlcore.extract_outlinks(texts)
    assert got == ["https://www.nicovideo.jp/watch/sm29804223",
                   "https://example.org/path"], got
    assert bowlcore.extract_outlinks([]) == []
    assert bowlcore.extract_outlinks([None, ""]) == []
    print("test_core: extract_outlinks collects external links, dedupes "
          "them, strips trailing punctuation, and excludes bowlroll's own "
          "domains (including its CDN hosts)")


def test_extract_outlinks_survives_an_unparseable_url_shaped_string():
    """A real, confirmed live crash found on this warrior family's
    newsmth-grab sibling: some real free text produces a URL-shaped
    substring urlsplit() raises ValueError on ('Invalid IPv6 URL')
    instead of just finding no hostname -- this must never abort
    extraction of the other, real outlinks in the same text."""
    outlinks = bowlcore.extract_outlinks(
        ["bad http://example.com·[FROM: 1.2.3.4] but good https://real.example/x"])
    assert outlinks == ["https://real.example/x"]
    print("test_core: extract_outlinks skips a URL-shaped string urlsplit "
          "can't parse, instead of crashing the whole extraction")


def test_fetch_comments_all_stops_at_page_cap():
    """A scaling safety net, not an expected real case: if a response ever
    kept claiming next_flag forever, this must still terminate and return
    what it has instead of hanging the whole sub-item indefinitely."""
    calls = []

    def fake_http_request(url, **kw):
        calls.append(url)
        page = int(url.rsplit("page=", 1)[1])
        return 200, json.dumps({
            "comments": [{"id": page}], "next_flag": 1}).encode("utf-8"), {}

    real = bowlcore.http_request
    bowlcore.http_request = fake_http_request
    try:
        comments = bowlcore.fetch_comments_all("1", None, print, 0, max_pages=3)
    finally:
        bowlcore.http_request = real
    assert len(calls) == 3
    assert len(comments) == 3
    print("test_core: fetch_comments_all stops at its page safety cap "
          "instead of looping forever on an always-next_flag response")


def test_fetch_displayed_files_all_stops_at_page_cap():
    calls = []

    def fake_http_request(url, **kw):
        calls.append(url)
        page = int(url.rsplit("page=", 1)[1])
        return 200, json.dumps({
            "files": [{"id": page}], "next_flag": 1}).encode("utf-8"), {}

    real = bowlcore.http_request
    bowlcore.http_request = fake_http_request
    try:
        files = bowlcore.fetch_displayed_files_all(
            "1", False, None, print, 0, max_pages=3)
    finally:
        bowlcore.http_request = real
    assert len(calls) == 3
    assert len(files) == 3
    print("test_core: fetch_displayed_files_all stops at its page safety "
          "cap instead of looping forever on an always-next_flag response")


def test_archive_file_uses_extracted_password():
    fid = "3"
    page = (FAKE_PAGE.replace('data-id="329670"', 'data-id="3"')
           .replace('data-download_key="false"', 'data-download_key="true"')
           ).encode("utf-8")
    table = {
        "https://bowlroll.net/file/3": (200, page, "text/html"),
        "https://storage-file-image.bowlroll.net/storage/TOKEN123":
            (200, b"\xff\xd8\xff\xe0FAKEJPEG", "image/jpeg"),
        "https://bowlroll.net/api/file/3/message":
            (200, {"status": "success", "message": "Password/パスワード: betaMiku4"},
             "application/json"),
        "https://bowlroll.net/api/file/3/tags":
            (200, {"status": "success", "tags": []}, "application/json"),
        "https://bowlroll.net/api/file/3/comments":
            (200, {"status": "success", "comments": [], "next_flag": 0},
             "application/json"),
        "https://bowlroll.net/api/file/3/into-files":
            (200, {"status": "success", "into_files": []}, "application/json"),
        "https://bowlroll.net/api/file/3/download-check":
            (200, {"status": "success",
                  "url": "https://bowlroll.net/file/3/download-execution/x"},
             "application/json"),
        "https://bowlroll.net/file/3/download-execution/x":
            (200, b"PK\x03\x04KEYEDZIP", "application/zip"),
    }
    posted = []
    real = bowlcore.http_request

    def fake(url, method="GET", data=None, headers=None, **kw):
        if url.endswith("/download-check") and method == "POST":
            posted.append(data)
        return _fake_request_table(table)(url, method=method, data=data,
                                          headers=headers, **kw)
    bowlcore.http_request = fake
    tmp = tempfile.mkdtemp()
    try:
        rec = bowlcore.archive_file(fid, tmp, warc=None, delay=0, log=lambda *_: None)
    finally:
        bowlcore.http_request = real

    assert rec["password_extracted"] is True
    assert rec["download"]["ok"] is True
    assert posted and posted[0].get("download_key") == "betaMiku4"
    print("test_core: archive_file uses an extracted password in the "
          "download-check POST and succeeds")


def _needs_key_table(fid, uploader_id, message, comments, uploader_message):
    page = (FAKE_PAGE.replace('data-id="329670"', 'data-id="%s"' % fid)
           .replace('data-download_key="false"', 'data-download_key="true"')
           .replace('data-user_id="771977"', 'data-user_id="%s"' % uploader_id)
           ).encode("utf-8")
    return {
        "https://bowlroll.net/file/%s" % fid: (200, page, "text/html"),
        "https://storage-file-image.bowlroll.net/storage/TOKEN123":
            (200, b"\xff\xd8\xff\xe0FAKEJPEG", "image/jpeg"),
        "https://bowlroll.net/api/file/%s/message" % fid:
            (200, {"status": "success", "message": message}, "application/json"),
        "https://bowlroll.net/api/file/%s/tags" % fid:
            (200, {"status": "success", "tags": []}, "application/json"),
        "https://bowlroll.net/api/file/%s/comments" % fid:
            (200, {"status": "success", "comments": comments, "next_flag": 0},
             "application/json"),
        "https://bowlroll.net/api/file/%s/into-files" % fid:
            (200, {"status": "success", "into_files": []}, "application/json"),
        "https://bowlroll.net/api/user/%s/message" % uploader_id:
            (200, {"status": "success", "message": uploader_message},
             "application/json"),
        "https://bowlroll.net/api/file/%s/download-check" % fid:
            (200, {"status": "success",
                  "url": "https://bowlroll.net/file/%s/download-execution/x" % fid},
             "application/json"),
        "https://bowlroll.net/file/%s/download-execution/x" % fid:
            (200, b"PK\x03\x04KEYEDZIP", "application/zip"),
    }


def test_archive_file_finds_password_in_comment():
    # ArchiveTeam's Uploader.jp precedent names a comment as one of the real
    # places a published password turns up -- the file's own empty
    # description must not stop the comments from being checked too
    table = _needs_key_table("4", "771977", "", [{"comment": "DLキー： ar844775"}], "")
    real = bowlcore.http_request
    bowlcore.http_request = _fake_request_table(table)
    try:
        rec = bowlcore.archive_file("4", tempfile.mkdtemp(), warc=None, delay=0,
                                    log=lambda *_: None)
    finally:
        bowlcore.http_request = real
    assert rec["password_extracted"] is True
    assert rec["download"]["ok"] is True
    print("test_core: archive_file finds a published password in a "
          "comment when the file's own description has none")


def test_archive_file_finds_password_in_uploader_bio():
    # the Uploader.jp precedent's third named place: the uploader's own
    # account description -- only checked (one extra request) once the
    # file's own description and comments have both come up empty
    table = _needs_key_table("5", "999", "", [], "Pass nyannyan")
    real = bowlcore.http_request
    bowlcore.http_request = _fake_request_table(table)
    try:
        rec = bowlcore.archive_file("5", tempfile.mkdtemp(), warc=None, delay=0,
                                    log=lambda *_: None)
    finally:
        bowlcore.http_request = real
    assert rec["password_extracted"] is True
    assert rec["download"]["ok"] is True
    print("test_core: archive_file falls back to the uploader's own "
          "account description when the file's description and comments "
          "have no published password")


def test_archive_file_session_fallback():
    """Anonymous download-check fails; a configured session retries it --
    getting a fresh, session-matched csrf_token first via a page fetch that
    is NOT recorded to the WARC -- and succeeds. (Whether the cookie itself
    ends up recorded is tested separately, at the real http_request level --
    see test_http_request_does_not_redact_cookie.)"""
    fid = "4"
    page = FAKE_PAGE.replace('data-id="329670"', 'data-id="4"').encode("utf-8")
    auth_page = page.replace(b"TESTTOKEN123", b"FRESHTOKEN456")
    table = {
        "https://bowlroll.net/file/4": (200, page, "text/html"),
        "https://storage-file-image.bowlroll.net/storage/TOKEN123":
            (200, b"\xff\xd8\xff\xe0FAKEJPEG", "image/jpeg"),
        "https://bowlroll.net/api/file/4/message":
            (200, {"status": "success", "message": ""}, "application/json"),
        "https://bowlroll.net/api/file/4/tags":
            (200, {"status": "success", "tags": []}, "application/json"),
        "https://bowlroll.net/api/file/4/comments":
            (200, {"status": "success", "comments": [], "next_flag": 0},
             "application/json"),
        "https://bowlroll.net/api/file/4/into-files":
            (200, {"status": "success", "into_files": []}, "application/json"),
        "https://bowlroll.net/file/4/download-execution/x":
            (200, b"PK\x03\x04SESSIONZIP", "application/zip"),
    }
    real = bowlcore.http_request
    base_fake = _fake_request_table(table)
    calls = []

    def fake(url, method="GET", data=None, headers=None, **kw):
        calls.append((method, url, dict(headers or {})))
        if url == "https://bowlroll.net/file/4" and (headers or {}).get("Cookie"):
            # the authenticated token-mint fetch
            return _one_off(auth_page, "text/html", url, method, headers)
        if url.endswith("/download-check") and method == "POST":
            if (headers or {}).get("Cookie"):
                return _one_off(
                    json.dumps({"status": "success",
                               "url": "https://bowlroll.net/file/4/download-execution/x"}
                              ).encode(), "application/json", url, method, headers)
            return _one_off(b"<html>", "text/html", url, method, headers, status=403)
        return base_fake(url, method=method, data=data, headers=headers, **kw)

    def _one_off(body, ctype, url, method, headers, status=200):
        head = b"HTTP/1.1 %d X\r\nContent-Type: %s\r\n\r\n" % (status, ctype.encode())
        hdrs = {"Content-Type": ctype, "__raw_head__": head,
               "__request_line__": "%s / HTTP/1.1" % method,
               "__request_headers__": [("Host", "bowlroll.net")]
                                      + list((headers or {}).items()),
               "__ip__": "127.0.0.1", "__final_url__": url}
        return status, body, hdrs

    bowlcore.http_request = fake
    tmp = tempfile.mkdtemp()
    warc_path = os.path.join(tmp, "t.warc.gz")
    w = WarcWriter(warc_path)
    try:
        rec = bowlcore.archive_file(fid, tmp, warc=w, delay=0, log=lambda *_: None,
                                    session_cookie="brid=SECRET_VALUE")
    finally:
        w.close()
        bowlcore.http_request = real

    assert rec["download"]["ok"] is True, rec["download"]

    # the token-mint fetch of the page must not have been written to the WARC
    # -- exactly one response+request PAIR (2 records) for the page, not two
    # pairs (4 records), proves the authenticated re-fetch was never recorded
    import warcutil
    recs = list(warcutil.read_records(warc_path))
    page_hits = [h for h, _ in recs if "WARC-Target-URI: https://bowlroll.net/file/4\r\n" in h]
    assert len(page_hits) == 2, "the authenticated page fetch must not be archived"
    print("test_core: a configured session is used only after the anonymous "
          "attempt fails, and its page-fetch-for-a-token is not archived")


def test_http_request_does_not_redact_cookie():
    """Per explicit operator instruction, Cookie is recorded as actually
    sent, not redacted -- the WARC should show precisely what happened,
    including which session was used. Authorization stays redacted (nothing
    in this codebase sends one today, but it defaults to the more
    conservative choice if one is ever added) -- so this also confirms the
    redaction mechanism itself still works, just scoped differently now.
    Mocks urllib.request.urlopen itself (not bowlcore.http_request) so
    http_request()'s own header-recording code actually runs, rather than
    being bypassed by a higher-level test double."""
    import urllib.request
    import urllib.error
    import io as _io

    sent_headers = {}

    class _FakeResp:
        def __init__(self, body):
            self.code = 200
            self.reason = "OK"
            self.version = 11
            self.headers = {"Content-Type": "text/plain"}
            self._body = body

        def read(self):
            return self._body

        def geturl(self):
            return "https://bowlroll.net/secret-page"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=60):
        sent_headers.update(req.headers)
        return _FakeResp(b"ok")

    real_urlopen = urllib.request.urlopen
    urllib.request.urlopen = fake_urlopen
    try:
        status, body, hdrs = bowlcore.http_request(
            "https://bowlroll.net/secret-page",
            headers={"Cookie": "brid=SECRET_VALUE", "Authorization": "Bearer xyz"})
    finally:
        urllib.request.urlopen = real_urlopen

    # the real transport really did carry both...
    assert sent_headers.get("Cookie") == "brid=SECRET_VALUE", sent_headers
    assert sent_headers.get("Authorization") == "Bearer xyz", sent_headers
    # ...and the recorded copy keeps Cookie as sent (explicit operator
    # choice), but still redacts Authorization
    recorded = dict(hdrs["__request_headers__"])
    assert recorded.get("Cookie") == "brid=SECRET_VALUE", recorded
    assert recorded.get("Authorization") == "[REDACTED]", recorded
    print("test_core: http_request() records Cookie as actually sent, but "
          "still redacts Authorization")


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


def test_fetch_image_dedup_via_seen_images():
    """The exact same image url recurring within one batch -- real and
    common for avatars specifically (many accounts share bowlroll's own
    default "no icon" url, or Twitter's default avatar, confirmed by
    sampling real profiles) -- must not be re-fetched: a `revisit` record,
    not a second real request."""
    calls = []

    def fake(url, **kw):
        calls.append(url)
        body = b"\xff\xd8\xff\xe0SHARED"
        head = b"HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\n\r\n"
        return 200, body, {"Content-Type": "image/jpeg", "__raw_head__": head,
                          "__request_line__": "GET / HTTP/1.1",
                          "__request_headers__": [("Host", "x")],
                          "__ip__": "127.0.0.1", "__final_url__": url}

    real = bowlcore.http_request
    bowlcore.http_request = fake
    tmp = tempfile.mkdtemp()
    warc_path = os.path.join(tmp, "t.warc.gz")
    w = WarcWriter(warc_path)
    seen = {}
    shared_url = "https://storage-user-icon.bowlroll.net/icon_none.png"
    try:
        p1 = bowlcore.fetch_image(shared_url, tmp, "user_1_avatar", w,
                                  lambda *_: None, seen_images=seen)
        p2 = bowlcore.fetch_image(shared_url, tmp, "user_2_avatar", w,
                                  lambda *_: None, seen_images=seen)
    finally:
        w.close()
        bowlcore.http_request = real

    assert p1 is not None, "the first occurrence must still be fetched and saved"
    assert p2 is None, "a deduped repeat has no local file of its own"
    assert calls == [shared_url], (
        "the second occurrence must not hit the network at all: %r" % calls)

    import warcutil
    recs = list(warcutil.read_records(warc_path))
    types_seen = [l.split(": ", 1)[1] for h, _ in recs for l in h.split("\r\n")
                 if l.startswith("WARC-Type:")]
    assert types_seen.count("response") == 1
    assert types_seen.count("revisit") == 1
    print("test_core: fetch_image dedupes a repeated image url within one "
          "batch via seen_images -- one real fetch, one revisit record, no "
          "second network request")


def test_archive_profile_success():
    table = {
        "https://bowlroll.net/user/771977":
            (200, FAKE_PROFILE_PAGE.encode("utf-8"), "text/html"),
        "https://pbs.twimg.com/profile_images/x/y.jpg":
            (200, b"\xff\xd8\xff\xe0FAKEJPEG", "image/jpeg"),
        "https://bowlroll.net/api/user/771977/message":
            (200, {"status": "success", "message": "hi, see https://example.org/me"},
             "application/json"),
        "https://bowlroll.net/api/user/771977/latest-files":
            (200, {"status": "success", "files": [{"id": 1, "title": "x"}]},
             "application/json"),
        "https://bowlroll.net/api/user/771977/displayed-files":
            (200, {"status": "success", "next_flag": 0,
                  "files": [{"id": 1, "title": "x"}, {"id": 2, "title": "y"}]},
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
    assert [f["id"] for f in rec["displayed_files"]] == [1, 2]
    assert rec["message"]["message"] == "hi, see https://example.org/me"
    # the self-intro message AND the structured "site" field both count
    assert set(rec["outlinks"]) == {"https://example.org/me",
                                    "https://twitter.com/WTHN_Ross"}, rec["outlinks"]

    import warcutil
    recs = list(warcutil.read_records(warc_path))
    types_seen = [l.split(": ", 1)[1] for h, _ in recs for l in h.split("\r\n")
                 if l.startswith("WARC-Type:")]
    # warcinfo + page + avatar + message + latest-files + displayed-files
    # (each paired with a request) + one outlinks sidecar (unpaired resource)
    assert types_seen.count("warcinfo") == 1
    assert types_seen.count("response") == 5, types_seen
    assert types_seen.count("request") == 5, types_seen
    assert types_seen.count("resource") == 1, types_seen
    print("test_core: archive_profile captures the page, avatar, "
          "self-introduction text, recent-uploads widget, complete "
          "displayed-files listing, and outlinks found in either")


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


def test_submit_backfeed_success():
    """Protocol match against the real official *-grab projects' lua hooks
    (see warcutil.submit_backfeed's docstring): NUL-joined body with a
    trailing NUL, POSTed to BACKFEED_HOST + key, success means HTTP 200 with
    a JSON {"status_code": 200} body."""
    sent = {}

    class FakeResponse:
        def __init__(self, body):
            self._body = body
        def getcode(self):
            return 200
        def read(self):
            return self._body
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=60):
        sent["url"] = req.full_url
        sent["body"] = req.data
        return FakeResponse(b'{"status_code": 200}')

    import urllib.request
    real = urllib.request.urlopen
    urllib.request.urlopen = fake_urlopen
    try:
        warcutil.submit_backfeed(["https://a.example/1", "https://b.example/2"],
                                 "urls-testkey123", log=lambda *_: None)
    finally:
        urllib.request.urlopen = real
    assert sent["url"] == warcutil.BACKFEED_HOST + "urls-testkey123"
    assert sent["body"] == b"https://a.example/1\x00https://b.example/2\x00"
    print("test_core: submit_backfeed POSTs a NUL-joined, NUL-terminated "
          "body to BACKFEED_HOST + key, matching the real *-grab projects")


def test_submit_backfeed_retries_then_raises():
    """A permanently-failing backfeed must retry with backoff, then raise --
    never silently drop a discovered outlink."""
    attempts = []

    class FakeResponse:
        def getcode(self):
            return 500
        def read(self):
            return b"error"
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=60):
        attempts.append(1)
        return FakeResponse()

    import urllib.request
    import time as time_module
    real_urlopen = urllib.request.urlopen
    real_sleep = time_module.sleep
    urllib.request.urlopen = fake_urlopen
    time_module.sleep = lambda *_: None
    try:
        raised = False
        try:
            warcutil.submit_backfeed(["https://a.example/1"], "urls-testkey123",
                                     log=lambda *_: None, max_tries=3)
        except Exception:
            raised = True
    finally:
        urllib.request.urlopen = real_urlopen
        time_module.sleep = real_sleep
    assert raised
    assert len(attempts) == 3
    print("test_core: submit_backfeed retries a failing submission with "
          "backoff, then raises rather than silently dropping it")


def main():
    test_parse_init()
    test_parse_details()
    test_parse_og_image_and_title()
    test_parse_init_on_profile_page()
    test_is_not_found()
    test_archive_file_public_success()
    test_archive_file_gated()
    test_archive_file_needs_key_is_not_attempted()
    test_extract_public_password()
    test_extract_outlinks()
    test_extract_outlinks_survives_an_unparseable_url_shaped_string()
    test_fetch_comments_all_stops_at_page_cap()
    test_fetch_displayed_files_all_stops_at_page_cap()
    test_archive_file_uses_extracted_password()
    test_archive_file_finds_password_in_comment()
    test_archive_file_finds_password_in_uploader_bio()
    test_archive_file_session_fallback()
    test_http_request_does_not_redact_cookie()
    test_archive_file_not_found()
    test_fetch_image_graceful_failure()
    test_fetch_image_dedup_via_seen_images()
    test_archive_profile_success()
    test_archive_profile_not_found()
    test_submit_backfeed_success()
    test_submit_backfeed_retries_then_raises()
    print("test_core: all assertions passed")


if __name__ == "__main__":
    main()
