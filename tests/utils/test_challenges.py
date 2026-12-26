import hashlib

import pytest

from library.utils import challenges
from library.links import extract_links
from library.utils import web


@pytest.mark.parametrize(
    ("headers", "body", "expected"),
    [
        ({}, "<html><title>Normal</title><body>ok</body></html>", None),
        ({"CF-Mitigated": "challenge"}, "", "Cloudflare"),
        (
            {"Server": "cloudflare"},
            "<html><title>Just a moment...</title><div class='cf-turnstile'></div></html>",
            "Cloudflare",
        ),
        (
            {"Server": "cloudflare"},
            "<html><title>Just a moment...</title><body>hello</body></html>",
            "Cloudflare",
        ),
        (
            {"Server": "cloudflare"},
            "<html><title>Normal Site</title><body>hello</body></html>",
            None,
        ),
        (
            {"Server": "ddos-guard"},
            "<html><title>DDoS-Guard</title><div id='ddg-captcha'></div></html>",
            "DDoS-Guard",
        ),
        (
            {},
            "<html><title>Hold on...</title><head data-langjson='Performance & security by BasedFlare'></head></html>",
            "BasedFlare",
        ),
        (
            {},
            "<html><title>Gandalf</title><form action='/.gandalf/confirm'></form></html>",
            "Gandalf",
        ),
        (
            {"Set-Cookie": "-anubis-cookie-verification=abc"},
            "<html><title>Normal</title><body>x</body></html>",
            "Anubis",
        ),
        (
            {},
            '<html><title>Making sure you\'re not a bot!</title>'
            '<script id="anubis_challenge">{"rules":{"difficulty":2},"challenge":{"id":"x","randomData":"abc"}}</script></html>',
            "Anubis",
        ),
    ],
)
def test_detect_challenge(headers, body, expected):
    assert challenges.detect_challenge(headers, body, "https://example.com") == expected


def test_header_only_detection():
    assert challenges.detect_challenge({"cf-mitigated": "challenge"}, None) == "Cloudflare"
    assert challenges.detect_challenge({"Server": "cloudflare"}, None) is None


def test_check_response_raises_with_helpful_message():
    with pytest.raises(challenges.ChallengeError) as excinfo:
        challenges.check_response({"CF-Mitigated": "challenge"}, "", "https://example.com/a")

    message = str(excinfo.value)
    assert "Cloudflare" in message
    assert "https://example.com/a" in message
    assert "--selenium" in message


def test_parse_and_solve_anubis_challenge():
    body = (
        '<script id="anubis_challenge">'
        '{"rules":{"difficulty":2},"challenge":{"id":"abc","randomData":"seed"}}'
        "</script>"
    )
    parsed = challenges.parse_anubis_challenge(body)
    assert parsed == challenges.AnubisChallenge(id="abc", data="seed", difficulty=2)

    nonce, checksum = challenges.solve_anubis_challenge(parsed)
    assert hashlib.sha256(f"seed{nonce}".encode()).hexdigest() == checksum
    assert checksum.startswith("00")


def test_unknown_anubis_challenge_times_out():
    parsed = challenges.AnubisChallenge(id="abc", data="seed", difficulty=64)
    with pytest.raises(TimeoutError):
        challenges.solve_anubis_challenge(parsed, max_iterations=1)


def test_download_url_rejects_known_bad_url(monkeypatch, tmp_path):
    args = type("Args", (), {"http_download_retries": 0, "prefix": str(tmp_path)})()
    with pytest.raises(RuntimeError, match="known bad URL"):
        web.download_url(args, "https://i.imgur.com/removed.png")


def test_extract_links_detects_challenge_without_body_read(monkeypatch, tmp_path, caplog):
    from types import SimpleNamespace

    response = SimpleNamespace(
        status_code=200,
        headers={"CF-Mitigated": "challenge"},
        content=b"<html></html>",
        raise_for_status=lambda: None,
    )
    session = SimpleNamespace(get=lambda *_args, **_kwargs: response)
    monkeypatch.setattr(web, "session", session)
    monkeypatch.setattr(extract_links.web, "request_delay", lambda _args: None)

    args = SimpleNamespace(request_delay=None, selenium=False)
    with pytest.raises(challenges.ChallengeError):
        extract_links._load_remote_markup(args, "https://example.com/a")  # ruff: ignore[private-member-access]
