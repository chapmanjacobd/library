import json
import os
import pathlib
import sys
import types
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import MagicMock, Mock

import pytest
import requests
import urllib3
from bs4 import BeautifulSoup

from library.data.http_errors import RecoverableError, UnrecoverableError
from library.utils import web
from library.utils.path_utils import safe_unquote
from library.utils.web import (
    WebPath,
    construct_absolute_url,
    extract_nearby_text,
    filename_from_content_disposition,
    selenium_get_page,
    url_encode,
    url_to_local_path,
)
from tests.utils import p


def test_url_to_local_path():
    tests = [
        ("http://example.com/", "example.com/index.html"),
        ("http://example.com/path/to/resource.html", "example.com/path/to/resource.html"),
        ("https://another-example.com/a/b/c/d/e/f/g.txt", "another-example.com/a/b/c/d/e/f/g.txt"),
        ("http://example.com/space%20in%20path/to/resource.html", "example.com/space in path/to/resource.html"),
        (
            "https://another-example.com/path/to/special%20characters%21%40%23.txt",
            "another-example.com/path/to/special characters@23.txt",
        ),
        (
            "http://example.com/interesting%2Fpath%2Fwith%2Fslashes/resource.txt",
            "example.com/interesting/path/with/slashes/resource.txt",
        ),
        (
            "http://example.com/interesting%2F..%2F..%2F..%2F../../path/resource.txt",
            "example.com/path/resource.txt",
        ),
    ]

    for url, expected in tests:
        result = url_to_local_path(url)
        assert p(result) == p(expected)


def test_ensure_download_parent_migrates_existing_file(tmp_path):
    host_path = tmp_path / "example.com"
    host_path.write_text("root page")
    child_path = host_path / "nested" / "document.pdf"

    web.ensure_download_parent(child_path)

    assert child_path.parent.is_dir()
    assert (host_path / "index.html").read_text() == "root page"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://archive.org/details/example-item", "example-item"),
        ("https://www.archive.org/details/example%20item?foo=bar", "example item"),
        ("https://archive.org/download/example-item", None),
        ("https://example.com/details/example-item", None),
    ],
)
def test_internet_archive_identifier(url, expected):
    assert web.internet_archive_identifier(url) == expected


@pytest.mark.parametrize(
    ("url", "is_wayback", "timestamp", "original"),
    [
        (
            "https://web.archive.org/web/20200101000000id_/https://example.com/dir/page.html",
            True,
            "20200101000000",
            "https://example.com/dir/page.html",
        ),
        (
            "https://web.archive.org/web/20200101000000/https://example.com/dir/page.html",
            True,
            "20200101000000",
            "https://example.com/dir/page.html",
        ),
        (
            "http://web.archive.org/web/20200101000000/http:/example.com/dir/page.html",
            True,
            "20200101000000",
            "http://example.com/dir/page.html",
        ),
        (
            "https://web.archive.org/web/20200101000000id_/https:/example.com/dir/page.html",
            True,
            "20200101000000",
            "https://example.com/dir/page.html",
        ),
        ("https://example.com/dir/page.html", False, None, None),
    ],
)
def test_wayback_url_helpers(url, is_wayback, timestamp, original):
    assert web.is_wayback_url(url) is is_wayback
    assert web.wayback_timestamp(url) == timestamp
    assert web.wayback_original_url(url) == original
    assert web.wayback_normalize(url) == (original or url)


def test_wayback_snapshot_and_replay_url():
    snapshot = "https://web.archive.org/web/20200101000000id_/https://example.com/dir/page.html"
    replay = "https://web.archive.org/web/20200101000000/https://example.com/dir/page.html"

    assert web.wayback_snapshot_url("20200101000000", "https://example.com/dir/page.html") == snapshot
    assert web.wayback_replay_url(snapshot) == replay
    # a URL that is already a replay URL is left alone
    assert web.wayback_replay_url(replay) == replay
    # non-Wayback URLs are untouched
    assert web.wayback_replay_url("https://example.com/x") == "https://example.com/x"


def test_wayback_normalize_dedups_scheme_mangling():
    # https:/example.com and https://example.com are the same page for dedup purposes
    mangled = "https://web.archive.org/web/20200101000000id_/https:/example.com/dir/page.html"
    clean = "https://web.archive.org/web/20200101000000id_/https://example.com/dir/page.html"
    assert web.wayback_normalize(mangled) == web.wayback_normalize(clean) == "https://example.com/dir/page.html"

    # ...but the http page is a different original and must not dedup against the https page
    http_mangled = "https://web.archive.org/web/20200101000000id_/http:/example.com/dir/page.html"
    assert web.wayback_normalize(http_mangled) == "http://example.com/dir/page.html"


def test_download_link_uses_internet_archive(monkeypatch, tmp_path):
    item = SimpleNamespace(
        get_files=Mock(return_value=[SimpleNamespace(name="example.pdf", size=7, source="original")]),
        download=Mock(return_value=[]),
    )
    ia = SimpleNamespace(get_item=Mock(return_value=item))
    monkeypatch.setattr(web, "internetarchive", ia)

    args = SimpleNamespace(prefix=str(tmp_path), http_download_retries=3)
    result = web.download_link(args, "https://archive.org/details/example-item")

    ia.get_item.assert_called_once()
    assert ia.get_item.call_args.args == ("example-item",)
    archive_session = ia.get_item.call_args.kwargs["archive_session"]
    retry = archive_session.get_adapter("https://archive.org").max_retries
    assert retry.backoff_factor == 3
    assert retry.backoff_jitter == 2
    assert retry.backoff_max == 22 * 60
    archive_session.mount_http_adapter(max_retries=3)
    retry = archive_session.get_adapter("https://archive.org").max_retries
    assert retry.backoff_factor == 3
    assert retry.backoff_jitter == 2
    assert retry.backoff_max == 22 * 60
    item.download.assert_called_once_with(
        files=["example.pdf"],
        source="original",
        checksum=True,
        destdir=str(tmp_path),
        retries=web.INTERNET_ARCHIVE_NO_RETRIES,
    )
    assert result == str(tmp_path / "example-item")


def test_download_link_skips_same_size_internet_archive_file(monkeypatch, tmp_path):
    local_file = tmp_path / "example-item" / "example.pdf"
    local_file.parent.mkdir()
    local_file.write_bytes(b"1234567")

    item = SimpleNamespace(
        get_files=Mock(return_value=[SimpleNamespace(name="example.pdf", size=7, source="original")]),
        download=Mock(),
    )
    ia = SimpleNamespace(get_item=Mock(return_value=item))
    monkeypatch.setattr(web, "internetarchive", ia)

    args = SimpleNamespace(prefix=str(tmp_path), http_download_retries=3)
    result = web.download_link(args, "https://archive.org/details/example-item")

    item.download.assert_not_called()
    assert result == str(tmp_path / "example-item")


def test_download_link_skips_private_internet_archive_files(monkeypatch, tmp_path):
    private_file = SimpleNamespace(name="example_events.json", source="original", private="true")
    files_metadata = SimpleNamespace(name="example-item_files.xml", source="original", format="Metadata")
    thumbnail = SimpleNamespace(name="__ia_thumb.jpg", source="original", format="Item Tile")
    public_file = SimpleNamespace(name="example.pdf", size=7, source="original")
    item = SimpleNamespace(
        get_files=Mock(return_value=[private_file, files_metadata, thumbnail, public_file]),
        download=Mock(return_value=[]),
    )
    ia = SimpleNamespace(get_item=Mock(return_value=item))
    monkeypatch.setattr(web, "internetarchive", ia)

    args = SimpleNamespace(prefix=str(tmp_path), http_download_retries=3)
    result = web.download_link(args, "https://archive.org/details/example-item")

    item.download.assert_called_once_with(
        files=["example.pdf"],
        source="original",
        checksum=True,
        destdir=str(tmp_path),
        retries=web.INTERNET_ARCHIVE_NO_RETRIES,
    )
    assert result == str(tmp_path / "example-item")


@pytest.mark.parametrize(
    ("flag", "exception_type", "message"),
    [
        ("servers_unavailable", RecoverableError, "servers unavailable"),
        ("nodownload", RecoverableError, "marked nodownload"),
        ("is_dark", UnrecoverableError, "is dark"),
    ],
)
def test_download_link_handles_internet_archive_item_flags(
    monkeypatch, tmp_path, flag, exception_type, message
):
    item = SimpleNamespace(
        item_metadata={flag: "true", "metadata": {}},
        get_files=Mock(),
        download=Mock(),
    )
    ia = SimpleNamespace(get_item=Mock(return_value=item))
    monkeypatch.setattr(web, "internetarchive", ia)

    args = SimpleNamespace(prefix=str(tmp_path), http_download_retries=3)
    with pytest.raises(exception_type, match=message):
        web.download_link(args, "https://archive.org/details/example-item")

    item.get_files.assert_not_called()
    item.download.assert_not_called()


def test_download_link_explains_access_restricted_item_errors(monkeypatch, tmp_path):
    item = SimpleNamespace(
        item_metadata={"metadata": {"access-restricted-item": "true"}},
        get_files=Mock(return_value=[SimpleNamespace(name="example.pdf", source="original")]),
        download=Mock(side_effect=requests.exceptions.HTTPError("403 Forbidden")),
    )
    ia = SimpleNamespace(get_item=Mock(return_value=item))
    monkeypatch.setattr(web, "internetarchive", ia)

    args = SimpleNamespace(prefix=str(tmp_path), http_download_retries=3)
    with pytest.raises(RuntimeError, match="access-restricted-item=true"):
        web.download_link(args, "https://archive.org/details/example-item")


def test_download_url_handles_exhausted_http_retries(monkeypatch, tmp_path):
    session = Mock()
    session.get.side_effect = requests.exceptions.RetryError("too many 429 error responses")
    monkeypatch.setattr(web, "session", session)

    args = SimpleNamespace(
        allow_insecure=False,
        download_chunk_size=1024,
        http_download_retries=3,
        prefix=str(tmp_path),
    )

    assert web.download_url(args, "https://example.com/file.pdf") is None


def test_retry_fails_fast_on_name_resolution_error(monkeypatch):
    monkeypatch.setattr(web, "session", None)
    args = SimpleNamespace(http_retries=8, http_max_redirects=4)
    retry = web.requests_session(args).get_adapter("https://example.com").max_retries
    error = urllib3.exceptions.NameResolutionError("example.com", None, OSError("Name or service not known"))

    with pytest.raises(urllib3.exceptions.MaxRetryError) as exc_info:
        retry.increment(method="GET", url="/", error=error)

    assert exc_info.value.reason is error


class _ShortStreamResponse:
    status_code = 200
    headers: ClassVar = {"Content-Type": "text/plain", "Content-Length": "100"}

    def iter_content(self, chunk_size=1):  # ruff: ignore[unused-method-argument] - mirrors requests' iter_content signature
        yield b"short"  # 5 bytes, less than the advertised Content-Length

    def close(self):
        pass


def test_request_delay_sleeps_fixed_delay(monkeypatch):
    sleeps = []
    monkeypatch.setattr(web, "_sleep", sleeps.append)

    web.request_delay(SimpleNamespace(request_delay=2, request_delay_max=2))

    assert sleeps == [2]


def test_request_delay_sleeps_random_delay_within_range(monkeypatch):
    uniform_calls = []
    sleeps = []
    monkeypatch.setattr(web.random, "uniform", lambda low, high: uniform_calls.append((low, high)) or 3.5)
    monkeypatch.setattr(web, "_sleep", sleeps.append)

    web.request_delay(SimpleNamespace(request_delay=2, request_delay_max=5))

    assert uniform_calls == [(2, 5)]
    assert sleeps == [3.5]


def test_request_delay_default_max_uses_half_second_offset(monkeypatch):
    uniform_calls = []
    sleeps = []
    monkeypatch.setattr(web.random, "uniform", lambda low, high: uniform_calls.append((low, high)) or 0.3)
    monkeypatch.setattr(web, "_sleep", sleeps.append)

    web.request_delay(SimpleNamespace(request_delay=0.05))

    assert uniform_calls == [(0.05, 0.55)]
    assert sleeps == [0.3]


def test_request_delay_without_positive_delay_does_not_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(web, "_sleep", sleeps.append)

    web.request_delay(SimpleNamespace())

    assert sleeps == []


def test_download_url_ignores_size_but_honors_request_delay(monkeypatch, tmp_path):
    session = Mock()
    session.get.return_value = _ShortStreamResponse()
    monkeypatch.setattr(web, "session", session)

    sleeps = []
    monkeypatch.setattr(web, "_sleep", sleeps.append)
    args = SimpleNamespace(
        allow_insecure=False,
        download_chunk_size=1024,
        http_download_retries=0,
        prefix=str(tmp_path),
        ignore_size=True,
        request_delay=2,
        request_delay_max=2,
    )

    path = web.download_url(args, "https://example.com/file.txt")

    assert path is not None
    assert pathlib.Path(path).read_bytes() == b"short"
    assert sleeps == [2]


def test_download_url_writes_file_destination_inside_existing_directory(monkeypatch, tmp_path):
    session = Mock()
    session.get.return_value = _ShortStreamResponse()
    monkeypatch.setattr(web, "session", session)

    directory = tmp_path / "example.com" / "Artwork"
    directory.mkdir(parents=True)
    args = SimpleNamespace(
        allow_insecure=False,
        download_chunk_size=1024,
        http_download_retries=0,
        prefix=str(tmp_path),
        ignore_size=True,
    )

    path = web.download_url(args, "https://example.com/Artwork")

    assert path == str(directory / "index.html")
    assert (directory / "index.html").read_bytes() == b"short"


class MockResponse:
    def __init__(self, headers):
        self.headers = headers


@pytest.mark.parametrize(
    ("url", "output_prefix", "response_headers", "expected"),
    [
        # Content-Disposition header provides the filename
        (
            "http://example.com/path/to/resource",
            None,
            {"Content-Disposition": 'attachment; filename="downloaded_file.txt"'},
            "example.com/path/to/downloaded_file.txt",
        ),
        (
            "http://example.com/path/to/resource/",
            None,
            {"Content-Disposition": 'attachment; filename="downloaded_file.txt"'},
            "example.com/path/to/resource/downloaded_file.txt",
        ),
        (
            "http://example.com/",
            None,
            {"Content-Type": "text/html; charset=utf-8"},
            "example.com/index.html",
        ),
        (
            "http://example.com/",
            None,
            {"Content-Type": "application/xml"},
            "example.com/index.xml",
        ),
        (
            "http://example.com/",
            None,
            {"Content-Type": "application/pdf"},
            "example.com",
        ),
        # No Content-Disposition, filename derived from URL
        ("http://example.com/path/to/resource.html", None, {}, "example.com/path/to/resource.html"),
        ("http://example.com/t/test.txt", "", {}, "example.com/t/test.txt"),
        # output_prefix provided, appended to generated output path
        ("http://example.com/some/resource", "/prefix/path", {}, "/prefix/path/example.com/some/resource"),
        # Illegal characters in filename from Content-Disposition are replaced
        (
            "http://example.com/test/",
            None,
            {"Content-Disposition": 'attachment; filename="../../me.txt"'},
            "example.com/test/me.txt",
        ),
        (
            "http://example.com/test/",
            None,
            {"Content-Disposition": 'attachment; filename="./%2F..%2F..%2F..%2F../../me.txt"'},
            "example.com/test/me.txt",
        ),
        (
            "http://example.com",
            None,
            {"Content-Disposition": 'attachment; filename="na/me.txt"'},
            "example.com/na/me.txt",
        ),
        (
            "http://example.com/no-name.txt",
            None,
            {"Content-Disposition": "attachment"},
            "example.com/no-name.txt",
        ),
        (
            "http://example.com/no-name.txt",
            None,
            {"Content-Disposition": 'attachment; filename=""'},
            "example.com/no-name.txt",
        ),
        (
            "http://example.com/test/get",
            None,
            {
                "Content-Disposition": 'Content-Disposition: form-data; name="file"; filename="你好.xlsx"; filename*=UTF-8'
                "%E4%BD%A0%E5%A5%BD.xlsx"
            },
            "example.com/test/你好.xlsx",
        ),
    ],
)
def test_url_to_local_path_with_response(url, output_prefix, response_headers, expected):
    response = MockResponse(response_headers)
    result = url_to_local_path(url, response, output_prefix)
    assert p(result) == p(expected), f"Failed for URL: {url}"


unquote_results = [
    (
        "http://example.com/some%20path;param%3Dvalue?query=value%23with%23hashes#fragment%2Fpart",
        "http://example.com/some path;param=value?query=value%23with%23hashes#fragment/part",
    ),
    ("http://example.com/some%20path", "http://example.com/some path"),
    (
        "http://example.com/test?query%3Dvalue%26=another%3Dtest",
        "http://example.com/test?query%3Dvalue%26=another%3Dtest",
    ),
    ("http://example.com/test?query=value&another=test", "http://example.com/test?query=value&another=test"),
    ("http://example.com/test#fragment%2Fpart", "http://example.com/test#fragment/part"),
    ("http://example.com/?q=a%26b", "http://example.com/?q=a%26b"),
    (
        "http://example.com/path%2Fto%2Fresource?search=foo%20bar%26baz%3Dqux#sec%2Ftion",
        "http://example.com/path/to/resource?search=foo bar%26baz%3Dqux#sec/tion",
    ),
    (
        "https://example.com/products?name=Widget%20Pro&details=color%3DBlue%26size%3DLarge&discount_code=SPRING20",
        "https://example.com/products?name=Widget Pro&details=color%3DBlue%26size%3DLarge&discount_code=SPRING20",
    ),
]


@pytest.mark.parametrize(("test_input", "expected"), unquote_results)
def test_safe_unquote(test_input, expected):
    assert safe_unquote(test_input) == expected


quote_results = [
    (
        "http://example.com/some path",
        "http://example.com/some%20path",
    ),
    (
        "http://example.com/test?query%3Dvalue%26=another%3Dtest",
        "http://example.com/test?query%3Dvalue%26=another%3Dtest",
    ),
    (
        "http://example.com/test?query=value&another=test",
        "http://example.com/test?query=value&another=test",
    ),
    (
        "http://example.com/?q=a%26b",
        "http://example.com/?q=a%26b",
    ),
    (
        "http://example.com/path/to/resource?search=foo bar%26baz%3Dqux",
        "http://example.com/path/to/resource?search=foo%20bar%26baz%3Dqux",
    ),
    (
        "http://example.com/some path;param=value?query=value%23with%23hashes#fragment/part",
        "http://example.com/some%20path;param%3Dvalue?query=value%23with%23hashes#fragment/part",
    ),
    (
        "https://example.com/products?name=Widget Pro&details=color%3DBlue%26size%3DLarge&discount_code=SPRING20",
        "https://example.com/products?name=Widget%20Pro&details=color%3DBlue%26size%3DLarge&discount_code=SPRING20",
    ),
]


@pytest.mark.parametrize(("test_input", "expected"), quote_results)
def test_safe_quote(test_input, expected):
    assert url_encode(test_input) == expected


html = """
<html>
  <body>
    <a href="link1">Text 1</a>
    Some text between the links.
    <a href="link2">Text 2</a>
    <a href="link3">Text 3</a>
  </body>
</html>
"""

soup = BeautifulSoup(html, "lxml")


def test_extract_nearby_text():
    before, after = extract_nearby_text(soup.find("a", href="link1"), "a")
    assert (before, after) == ("", "Some text between the links.")

    before, after = extract_nearby_text(soup.find("a", href="link2"), "a")
    assert (before, after) == ("Some text between the links.", "")

    before, after = extract_nearby_text(soup.find("a", href="link3"), "a")
    assert (before, after) == ("", "")


def test_extract_nearby_text2():
    html = """
    <ul class="dotul twocolul"><li><a href="https://fourble.co.uk/podcast/systemau">#systemau</a> - Archive of the Australian Linux-leaning tech podcast</li><li><a href="https://fourble.co.uk/podcast/24cast">24cast</a>
    """

    soup = BeautifulSoup(html, "lxml")

    before, after = extract_nearby_text(soup.find("a", href="https://fourble.co.uk/podcast/systemau"), "a")
    assert (before, after) == ("", "- Archive of the Australian Linux-leaning tech podcast")


def test_parent_property():
    local_path = WebPath("some/local/path")
    assert isinstance(local_path, pathlib.Path)

    root_path = WebPath("/")
    assert isinstance(root_path, pathlib.Path)

    web_path = WebPath("http://example.com/some/path")
    assert isinstance(web_path, WebPath)
    assert str(web_path.parent) == "http://example.com/some"

    web_path = WebPath("http://example.com/some/")
    assert isinstance(web_path, WebPath)
    assert str(web_path.parent) == "http://example.com"

    web_path = WebPath("https://<netloc>/<path1>/<path2>;<params>?<query1>&<query2>#<fragment1>&<fragment2>")
    assert isinstance(web_path, WebPath)
    assert str(web_path.parent) == "https://<netloc>/<path1>/<path2>;<params>?<query1>&<query2>#<fragment1>"
    assert str(web_path.parent.parent) == "https://<netloc>/<path1>/<path2>;<params>?<query1>&<query2>"
    assert str(web_path.parent.parent.parent) == "https://<netloc>/<path1>/<path2>;<params>?<query1>"
    assert str(web_path.parent.parent.parent.parent) == "https://<netloc>/<path1>/<path2>;<params>"
    assert str(web_path.parent.parent.parent.parent.parent) == "https://<netloc>/<path1>/<path2>"
    assert str(web_path.parent.parent.parent.parent.parent.parent) == "https://<netloc>/<path1>"
    assert str(web_path.parent.parent.parent.parent.parent.parent.parent) == "https://<netloc>"
    assert str(web_path.parent.parent.parent.parent.parent.parent.parent.parent) == "https://<netloc>"


@pytest.mark.parametrize(
    ("base_url", "href", "expected"),
    [
        ("https://unli.xyz/diskprices/index.html", "./ch/", "https://unli.xyz/diskprices/ch/"),
        ("https://unli.xyz/diskprices/index.html", "ch/", "https://unli.xyz/diskprices/ch/"),
        ("https://unli.xyz/diskprices/index.html", "/ch/", "https://unli.xyz/ch/"),
        ("https://unli.xyz/diskprices/", "ch/", "https://unli.xyz/diskprices/ch/"),
        ("https://unli.xyz/diskprices/", "/ch/", "https://unli.xyz/ch/"),
        ("https://unli.xyz/diskprices", "ch/", "https://unli.xyz/ch/"),
        ("https://unli.xyz/diskprices", "/ch/", "https://unli.xyz/ch/"),
        ("https://unli.xyz/", "ch/", "https://unli.xyz/ch/"),
        ("https://unli.xyz", "/ch/", "https://unli.xyz/ch/"),
        ("https://unli.xyz", "diskprices/ch/", "https://unli.xyz/diskprices/ch/"),
        ("https://unli.xyz/", "//example.com/ch/", "https://example.com/ch/"),
        ("https://unli.xyz/diskprices", "ftp://example.com/ch/", "ftp://example.com/ch/"),
        ("https://unli.xyz/diskprices", "ssh://example.com/ch/", "ssh://example.com/ch/"),
        ("https://example.com/", "?q=url+query+string", "https://example.com/?q=url+query+string"),
        ("https://example.com/", "#absolute-urls", "https://example.com/#absolute-urls"),
        ("https://archive.org/download/test/", "test1.pdf", "https://archive.org/download/test/test1.pdf"),
        (
            "https://archive.org/download/test",
            "test1.pdf",
            "https://archive.org/download/test1.pdf",
        ),  # broken, not RFC 3986 compliant
    ],
)
def test_construct_absolute_url(base_url, href, expected):
    result = construct_absolute_url(base_url, href)
    assert result == expected


@pytest.mark.parametrize(
    ("parent_url", "child_url", "expected"),
    [
        ("http://example.com", "http://example.com", False),
        ("http://example.com/", "http://example.com", False),
        ("http://example.com", "http://example.com/anypath", True),
        ("http://example.com/", "http://example.com/anypath", True),
        ("http://example.com/a", "http://example.com/a/b", True),
        ("http://example.com/a", "http://example.com/other/b", True),
        ("http://example.com/a/", "http://example.com/a/b", True),
        ("http://example.com/a/b.html", "http://example.com/a/b/c", True),
        ("http://example.com/a/b.html", "http://example.com/a/other/c", True),
        ("http://example.com/a/b", "http://example.com/a/b/c", True),
        ("http://example.com/a/b", "http://example.com/a/other/c", True),
        ("http://example.com/a/b/", "http://example.com/a/b/c", True),
        ("http://example.com/a/b/", "http://example.com/a/other/c", False),
        ("http://example.com/fcdex.htm", "http://example.com/ff1300/fc01277.htm", True),
        ("http://example.com/ff1300", "http://example.com/ff1300/fc01277.htm", True),
        ("http://example.com/ff1300/", "http://example.com/ff1300/fc01277.htm", True),
        ("http://example.com/ff1300/", "http://example.com/ff1301/fc01277.htm", False),
    ],
)
def test_is_subpath(parent_url, child_url, expected):
    result = web.is_subpath(parent_url, child_url)
    assert result is expected


@pytest.mark.parametrize(
    ("content_disposition", "expected_filename"),
    [
        ("", None),
        ("attachment; filename=test.txt", "test.txt"),
        ('attachment; filename="test.txt"', "test.txt"),
        ("attachment; filename=test.txt;", "test.txt"),
        ('attachment; filename="test with spaces.txt"', "test with spaces.txt"),
        ('attachment; filename="test\\"with\\"quotes.txt"', 'test"with"quotes.txt'),
        ("attachment; filename*=UTF-8''test%C3%A4.txt", "testä.txt"),
        ("attachment; filename=test.pdf; filename*=utf-8''test%C3%A4.txt", "testä.txt"),
        ("attachment; filename=test.pdf; other=stuff", "test.pdf"),
        ("inline; filename=image.jpg", "image.jpg"),
    ],
)
def test_filename_from_content_disposition(content_disposition, expected_filename):
    mock_response = Mock()
    mock_response.headers = {"Content-Disposition": content_disposition}
    assert filename_from_content_disposition(mock_response) == expected_filename


def test_selenium_get_page_without_cookies():
    mock_driver = MagicMock()
    args = MagicMock(driver=mock_driver, cookies=None, cookies_from_browser=None)
    url = "https://www.example.com/path/to/page"
    selenium_get_page(args, url)
    mock_driver.get.assert_called_once_with(url)


def test_selenium_get_page_skips_injection_with_native_profile(monkeypatch):
    mock_driver = MagicMock()
    mock_driver.current_url = "data:,"
    args = MagicMock(
        driver=mock_driver,
        cookies="dummy",
        cookies_from_browser="firefox",
        user_data_dir="/home/user/.mozilla/firefox/abc123.default",
    )
    url = "https://example.com/page"

    cookie_jar = MagicMock()
    cookie = MagicMock(name="session", value="xyz", domain="example.com", secure=True, expires=None, path_specified=False)
    cookie_jar.get_cookies_for_url.return_value = [cookie]

    monkeypatch.setattr("library.utils.web.cookie_jar", cookie_jar)
    monkeypatch.setattr("library.utils.web.load_cookie_jar", lambda _a: None)
    monkeypatch.setattr("library.utils.web.path_utils.fqdn_from_url", lambda _u: "https://example.com")
    monkeypatch.setattr("library.utils.web.re_trigger_input", lambda _d: None)

    selenium_get_page(args, url)

    mock_driver.add_cookie.assert_not_called()
    mock_driver.get.assert_called_once_with(url)


def test_selenium_get_page_injects_cookies_without_native_profile(monkeypatch):
    mock_driver = MagicMock()
    mock_driver.current_url = "data:,"
    args = MagicMock(
        driver=mock_driver,
        cookies="dummy",
        cookies_from_browser="firefox",
        user_data_dir=None,
    )
    url = "https://example.com/page"

    cookie_jar = MagicMock()
    cookie = MagicMock(name="session", value="xyz", domain="example.com", secure=True, expires=None, path_specified=False)
    cookie_jar.get_cookies_for_url.return_value = [cookie]

    monkeypatch.setattr("library.utils.web.cookie_jar", cookie_jar)
    monkeypatch.setattr("library.utils.web.load_cookie_jar", lambda _a: None)
    monkeypatch.setattr("library.utils.web.path_utils.fqdn_from_url", lambda _u: "https://example.com")
    monkeypatch.setattr("library.utils.web.re_trigger_input", lambda _d: None)

    selenium_get_page(args, url)

    mock_driver.add_cookie.assert_called_once()


def test_parse_cookies_from_browser():
    assert web.parse_cookies_from_browser("chrome") == ("chrome", None, None, None)
    assert web.parse_cookies_from_browser("firefox+gnomekeyring") == ("firefox", None, "GNOMEKEYRING", None)
    assert web.parse_cookies_from_browser("chrome:profile") == ("chrome", "profile", None, None)
    assert web.parse_cookies_from_browser("brave::container") == ("brave", None, None, "container")
    assert web.parse_cookies_from_browser("chromium+basictext:profile::container") == (
        "chromium",
        "profile",
        "BASICTEXT",
        "container",
    )

    with pytest.raises(ValueError, match="unsupported browser"):
        web.parse_cookies_from_browser("invalid_browser")

    with pytest.raises(ValueError, match="unsupported keyring"):
        web.parse_cookies_from_browser("chrome+invalid_keyring")


@pytest.mark.parametrize(
    ("platform", "expected_platform"),
    [("linux", "Linux"), ("darwin", "macOS"), ("win32", "Windows")],
)
def test_browser_headers_from_chromium_profile(monkeypatch, tmp_path, platform, expected_platform):
    profile = tmp_path / "Default"
    profile.mkdir()
    (profile / "Preferences").write_text(
        '{"intl": {"accept_languages": "fr-FR,fr"}, "enable_do_not_track": true}',
        encoding="utf-8",
    )

    monkeypatch.setattr(web, "get_browser_profile_path", lambda _browser, _profile: tmp_path)
    monkeypatch.setattr(web, "_chromium_last_used_profile", lambda _root: "Default")
    monkeypatch.setattr(web, "_browser_version", lambda _browser: "156.0.8078.47")
    monkeypatch.setattr(web, "sys", SimpleNamespace(platform=platform))

    headers = web.browser_headers(SimpleNamespace(cookies_from_browser="chromium"))

    assert headers["User-Agent"].endswith("Chrome/156.0.8078.47 Safari/537.36")
    assert headers["Accept-Language"] == "fr-FR,fr"
    assert headers["DNT"] == "1"
    assert headers["Sec-CH-UA-Platform"] == f'"{expected_platform}"'


def test_browser_headers_use_firefox_override(monkeypatch, tmp_path):
    (tmp_path / "prefs.js").write_text(
        'user_pref("general.useragent.override", "Mozilla/5.0 custom");\n'
        'user_pref("intl.accept_languages", "de-DE,de");\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(web, "get_browser_profile_path", lambda _browser, _profile: tmp_path)

    headers = web.browser_headers(SimpleNamespace(cookies_from_browser="firefox"))

    assert headers == {"User-Agent": "Mozilla/5.0 custom", "Accept-Language": "de-DE,de"}


def test_requests_session_uses_browser_headers(monkeypatch, tmp_path):
    monkeypatch.setattr(web, "session", requests.Session())
    monkeypatch.setattr(web, "load_cookie_jar", lambda _args: None)
    monkeypatch.setattr(web, "get_browser_profile_path", lambda _browser, _profile: tmp_path)
    monkeypatch.setattr(web, "_browser_version", lambda _browser: "156.0.8078.47")

    args = SimpleNamespace(cookies_from_browser="chromium")
    session = web.requests_session(args)

    assert session.headers["User-Agent"].endswith("Chrome/156.0.8078.47 Safari/537.36")


def test_browser_headers_prefer_selenium_user_agent():
    headers = web.browser_headers(
        SimpleNamespace(selenium_user_agent="Mozilla/5.0 custom", cookies_from_browser="firefox")
    )

    assert headers == {"User-Agent": "Mozilla/5.0 custom"}


def test_browser_headers_ignore_selenium_without_cookies():
    headers = web.browser_headers(SimpleNamespace(selenium_user_agent="Mozilla/5.0 custom"))

    assert headers == {}


def test_request_headers_default_user_agent():
    headers = web.request_headers(SimpleNamespace())

    assert headers == {"User-Agent": web.DEFAULT_USER_AGENT}


def test_requests_session_uses_default_user_agent(monkeypatch):
    monkeypatch.setattr(web, "session", requests.Session())
    monkeypatch.setattr(web, "load_cookie_jar", lambda _args: None)

    session = web.requests_session(SimpleNamespace())

    assert session.headers["User-Agent"] == web.DEFAULT_USER_AGENT


def test_sync_selenium_user_agent_updates_session(monkeypatch):
    monkeypatch.setattr(web, "session", requests.Session())
    driver = SimpleNamespace(execute_script=lambda _script: "Mozilla/5.0 custom")
    args = SimpleNamespace(driver=driver, cookies_from_browser="firefox")

    web._sync_selenium_user_agent(args)  # ruff: ignore[private-member-access]

    assert args.selenium_user_agent == "Mozilla/5.0 custom"
    assert web.session.headers["User-Agent"] == "Mozilla/5.0 custom"


def test_sync_selenium_user_agent_without_cookies_is_ignored(monkeypatch):
    monkeypatch.setattr(web, "session", requests.Session())
    driver = SimpleNamespace(execute_script=lambda _script: "Mozilla/5.0 custom")
    args = SimpleNamespace(driver=driver)

    web._sync_selenium_user_agent(args)  # ruff: ignore[private-member-access]

    assert not hasattr(args, "selenium_user_agent")
    assert web.session.headers.get("User-Agent") != "Mozilla/5.0 custom"


def test_chromium_last_used_profile(tmp_path):
    (tmp_path / "Profile 1").mkdir()
    (tmp_path / "Local State").write_text(
        '{"profile": {"last_used": "Profile 1"}}',
        encoding="utf-8",
    )

    assert web._chromium_last_used_profile(tmp_path) == "Profile 1"  # ruff: ignore[private-member-access]


def test_chromium_profile_falls_back_to_existing_profile(tmp_path):
    (tmp_path / "Profile 1").mkdir()

    assert web._chromium_last_used_profile(tmp_path) == "Profile 1"  # ruff: ignore[private-member-access]


def test_is_index():
    assert web.is_index("http://example.com/")
    assert web.is_index("http://example.com/dir/")
    assert web.is_index("http://example.com/index.html")
    assert web.is_index("http://example.com/index.php")
    assert web.is_index("http://example.com/index.php?dir=somedir")
    assert not web.is_index("http://example.com/file.txt")
    assert not web.is_index("http://example.com/image.jpg")


def test_remove_apache_sorting_params():
    url = "http://example.com/?C=N&O=D"
    expected = "http://example.com/"
    assert web.remove_apache_sorting_params(url) == expected

    url = "http://example.com/?C=M&O=A&other=param"
    expected = "http://example.com/?other=param"
    assert web.remove_apache_sorting_params(url) == expected

    url = "http://example.com/dir/?C=S;O=A"
    expected = "http://example.com/dir/"
    assert web.remove_apache_sorting_params(url) == expected


def test_fake_title():
    url = "https://www.example.com/path/to/page?query=string#fragment"
    expected = "example.com  path to page  query=string: fragment"
    assert web.fake_title(url) == expected

    url = "http://example.com"
    expected = "example.com   :"
    assert web.fake_title(url) == expected


def mock_requests_session_head(url, timeout=None):  # ruff: ignore[unused-function-argument] - mirrors requests' head signature
    mock_response = Mock()
    if url.endswith(".html"):
        mock_response.headers = {"Content-Type": "text/html"}
    elif url.endswith(".xml"):
        mock_response.headers = {"Content-Type": "application/xml"}
    elif url.endswith(".txt"):
        mock_response.headers = {"Content-Type": "text/plain"}
    elif url.endswith(".jpg"):
        mock_response.headers = {"Content-Type": "image/jpeg"}
    else:
        mock_response.headers = {}
    return mock_response


def test_is_html():
    args = Mock()
    args.request_delay = 0
    args.request_delay_max = 0

    # We need to mock requests_session
    original_session = web.requests_session
    web.requests_session = Mock(return_value=Mock(head=mock_requests_session_head))

    try:
        assert web.is_html(args, "http://example.com/page.html")
        # .xml extension is in media_extensions, so it returns False immediately.
        # To test content-type check for xml, use a URL without extension.
        # We need to update mock_requests_session_head to handle this case if we want to test it.
        # For now, let's just assert that .xml returns False due to extension check.
        assert not web.is_html(args, "http://example.com/data.xml")

        assert not web.is_html(args, "http://example.com/image.jpg")
        assert not web.is_html(args, "http://example.com/text.txt")
        # fast path extension check
        assert not web.is_html(args, "http://example.com/video.mp4")
    finally:
        web.requests_session = original_session


def test_webpath_parts():
    # 4.1: WebPath.parts splits the literal "/" and "&" instead of the path/query,
    # so path and query components are lost.
    wp = WebPath("https://example.com/a/b?x=1&y=2")
    assert wp.parts == ("https", "example.com", "a", "b", "x=1", "y=2")


def test_webpath_head_initialized():
    # 4.1: WebPath.head() reads self._head before it is initialized (only set in
    # head()), raising AttributeError on the first stat()/exists() call.
    wp = WebPath("http://example.com/resource")
    assert hasattr(wp, "_head")


class FakeDisplay:
    def __init__(self, visible, size):
        self.visible = visible
        self.size = size
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class BrokenDisplay(FakeDisplay):
    def start(self):  # ruff: ignore[no-self-use]
        raise OSError("Xvfb is not installed")


def install_fake_display(monkeypatch, display_class):
    module = types.ModuleType("pyvirtualdisplay.display")
    module.Display = display_class
    monkeypatch.setitem(sys.modules, "pyvirtualdisplay.display", module)


def display_args(**overrides):
    values = {"manual": False, "host_display": False, "headless": False}
    values.update(overrides)
    return SimpleNamespace(**values)


def test_load_selenium_reuses_existing_driver(monkeypatch):
    start_display = Mock()
    monkeypatch.setattr(web, "_start_selenium_display", start_display)
    args = SimpleNamespace(driver=Mock())

    web.load_selenium(args)

    start_display.assert_not_called()


def test_chrome_headless_screen_emulation():
    calls = []

    def execute_cdp_cmd(command, params):
        calls.append((command, params))
        return {"windowId": 7}

    driver = Mock()
    driver.execute_cdp_cmd.side_effect = execute_cdp_cmd

    web._emulate_chrome_headless_screen(driver)  # ruff: ignore[private-member-access]

    metrics = next(params for command, params in calls if command == "Emulation.setDeviceMetricsOverride")
    bounds = next(params for command, params in calls if command == "Browser.setWindowBounds")
    assert (metrics["screenWidth"], metrics["screenHeight"]) == (1280, 720)
    assert (metrics["width"], metrics["height"]) == (1280, 720)
    assert bounds == {"windowId": 7, "bounds": {"width": 1280, "height": 720}}


def test_chrome_headless_user_agent_hides_headless_token():
    driver = Mock()
    driver.execute_script.return_value = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "HeadlessChrome/158.0.0.0 Safari/537.36"
    )

    web._hide_chrome_headless_user_agent(driver)  # ruff: ignore[private-member-access]

    command, params = driver.execute_cdp_cmd.call_args.args
    assert command == "Network.setUserAgentOverride"
    assert "HeadlessChrome" not in params["userAgent"]
    assert "Chrome/158.0.0.0" in params["userAgent"]


def test_chrome_headless_profile_drops_saved_window_placement(tmp_path):
    preferences_path = tmp_path / "Preferences"
    preferences_path.write_text(
        json.dumps({"browser": {"window_placement": {"width": 1384, "height": 864}, "other": 1}}),
        encoding="utf-8",
    )

    web._strip_chromium_window_placement(tmp_path)  # ruff: ignore[private-member-access]

    preferences = json.loads(preferences_path.read_text(encoding="utf-8"))
    assert "window_placement" not in preferences["browser"]
    assert preferences["browser"]["other"] == 1


def test_chrome_ignores_firefox_cookies_profile(monkeypatch, tmp_path):
    get_profile = Mock(return_value=tmp_path)
    monkeypatch.setattr(web, "get_browser_profile_path", get_profile)
    args = SimpleNamespace(user_data_dir=None, cookies_from_browser="firefox", chrome=True, firefox=False)

    assert web._configure_selenium_profile(args) is None  # ruff: ignore[private-member-access]

    get_profile.assert_not_called()
    assert args.user_data_dir is None


def test_virtual_display_hides_wayland(monkeypatch):
    install_fake_display(monkeypatch, FakeDisplay)
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    monkeypatch.delenv("WAYLAND_SOCKET", raising=False)
    monkeypatch.delenv("MOZ_ENABLE_WAYLAND", raising=False)
    args = display_args()

    mode = web._start_selenium_display(args)  # ruff: ignore[private-member-access]

    assert mode == "virtual"
    display = args.driver_display
    assert display.size == (1280, 720)
    assert "WAYLAND_DISPLAY" not in os.environ
    web._stop_selenium_display(args)  # ruff: ignore[private-member-access]
    assert os.environ["WAYLAND_DISPLAY"] == "wayland-1"
    assert display.stopped


@pytest.mark.parametrize("platform_name", ["darwin", "win32"])
def test_virtual_display_uses_host_outside_linux(monkeypatch, platform_name):
    monkeypatch.setattr("sys.platform", platform_name)
    args = display_args()

    assert web._start_selenium_display(args) == "host"  # ruff: ignore[private-member-access]
    assert not hasattr(args, "driver_display")


@pytest.mark.parametrize("platform_name", ["linux", "darwin", "win32"])
def test_headless_is_forced_on_every_platform(monkeypatch, platform_name):
    monkeypatch.setattr("sys.platform", platform_name)
    args = display_args(headless=True)

    assert web._start_selenium_display(args) == "headless"  # ruff: ignore[private-member-access]
    assert not hasattr(args, "driver_display")


def test_virtual_display_uses_host_when_xvfb_fails(monkeypatch):
    install_fake_display(monkeypatch, BrokenDisplay)
    monkeypatch.setattr("sys.platform", "linux")
    args = display_args()

    assert web._start_selenium_display(args) == "host"  # ruff: ignore[private-member-access]
    assert not hasattr(args, "driver_display")


@pytest.mark.parametrize(("manual", "host_display"), [(True, False), (False, True)])
def test_virtual_display_can_be_disabled(monkeypatch, manual, host_display):
    monkeypatch.setattr("sys.platform", "linux")
    args = display_args(manual=manual, host_display=host_display)

    assert web._start_selenium_display(args) == "host"  # ruff: ignore[private-member-access]
    assert not hasattr(args, "driver_display")
