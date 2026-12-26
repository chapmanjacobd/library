from types import SimpleNamespace

import pytest

from library.links import extract_links
from library.utils import http_cache, web


def test_http_cache_round_trip_and_conditional_headers(tmp_path):
    cache = http_cache.HttpCache(tmp_path / "cache.db")

    assert cache.get("https://example.com/a") is None
    assert cache.headers_for("https://example.com/a") == {}

    assert cache.put(
        "https://example.com/a",
        body=b"<html>a</html>",
        etag='"abc"',
        last_modified="Wed, 21 Oct 2015 07:28:00 GMT",
        content_type="text/html",
    )
    entry = cache.get("https://example.com/a")
    assert entry["body"] == b"<html>a</html>"
    assert entry["etag"] == '"abc"'
    assert cache.headers_for("https://example.com/a") == {
        "If-None-Match": '"abc"',
        "If-Modified-Since": "Wed, 21 Oct 2015 07:28:00 GMT",
    }

    cache.put("https://example.com/a", body=b"new")
    assert cache.get("https://example.com/a")["body"] == b"new"
    cache.delete("https://example.com/a")
    assert cache.get("https://example.com/a") is None


def test_http_cache_skips_bodies_over_limit(tmp_path):
    cache = http_cache.HttpCache(tmp_path / "cache.db", max_body_bytes=4)
    assert cache.put("https://example.com/a", body=b"12345") is False
    assert cache.get("https://example.com/a") is None


class _Response:
    def __init__(self, status_code, headers, content):
        self.status_code = status_code
        self.headers = headers
        self.content = content

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def test_load_remote_markup_uses_etag_cache(monkeypatch, tmp_path):
    monkeypatch.setenv(http_cache.CACHE_ENV, str(tmp_path / "cache.db"))
    requests = []

    def fake_get(url, **kwargs):
        requests.append((url, kwargs))
        if len(requests) == 1:
            return _Response(200, {"ETag": '"v1"', "Content-Type": "text/html"}, b"<a href='/one'>1</a>")
        return _Response(304, {}, b"")

    session = SimpleNamespace(get=fake_get)
    monkeypatch.setattr(web, "session", session)
    monkeypatch.setattr(extract_links.web, "request_delay", lambda _args: None)
    args = SimpleNamespace(request_delay=None, no_http_cache=False)

    first, is_error = extract_links._load_remote_markup(args, "https://example.com/page.html")  # ruff: ignore[private-member-access]
    second, second_error = extract_links._load_remote_markup(args, "https://example.com/page.html")  # ruff: ignore[private-member-access]

    assert first == second == b"<a href='/one'>1</a>"
    assert is_error is False and second_error is False
    assert "headers" not in requests[0][1]
    assert requests[1][1]["headers"] == {"If-None-Match": '"v1"'}


def test_load_remote_markup_no_http_cache_disables_cache(monkeypatch, tmp_path):
    monkeypatch.setenv(http_cache.CACHE_ENV, str(tmp_path / "cache.db"))
    calls = []

    def fake_get(url, **kwargs):
        calls.append(kwargs)
        return _Response(200, {"ETag": '"v1"', "Content-Type": "text/html"}, b"<p>new</p>")

    session = SimpleNamespace(get=fake_get)
    monkeypatch.setattr(web, "session", session)
    monkeypatch.setattr(extract_links.web, "request_delay", lambda _args: None)
    args = SimpleNamespace(request_delay=None, no_http_cache=True)

    extract_links._load_remote_markup(args, "https://example.com/page.html")  # ruff: ignore[private-member-access]
    extract_links._load_remote_markup(args, "https://example.com/page.html")  # ruff: ignore[private-member-access]

    assert "headers" not in calls[0]
    assert "headers" not in calls[1]
