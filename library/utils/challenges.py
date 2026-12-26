"""Detect common anti-bot challenge pages before treating them as content."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from bs4 import BeautifulSoup

__all__ = [
    "KNOWN_BAD_URLS",
    "AnubisChallenge",
    "ChallengeError",
    "check_response",
    "detect_challenge",
    "parse_anubis_challenge",
    "solve_anubis_challenge",
]

KNOWN_BAD_URLS = {
    "https://i.imgur.com/removed.png": 404,
    "https://saint2.su/assets/notfound.gif": 404,
    "https://bnkr.b-cdn.net/maintenance-vid.mp4": 503,
    "https://bnkr.b-cdn.net/maintenance.mp4": 503,
    "https://c.bunkr-cache.se/maintenance-vid.mp4": 503,
    "https://c.bunkr-cache.se/maintenance.jpg": 503,
}

_ANUBIS_SCRIPT_RE = re.compile(
    r'<script[^>]*\bid=["\']anubis_challenge["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)


class ChallengeError(RuntimeError):
    def __init__(self, protection: str, url: str | None = None):
        self.protection = protection
        self.url = url
        location = f" for {url}" if url else ""
        msg = f"{protection} anti-bot challenge detected{location}; retry with --selenium"
        super().__init__(msg)


@dataclass(slots=True, frozen=True)
class AnubisChallenge:
    id: str
    data: str
    difficulty: int


def _header(headers: Mapping[str, str] | Any, name: str) -> str:
    try:
        value = headers.get(name)
    except AttributeError:
        value = None
    if value is None:
        try:
            items = headers.items()
        except AttributeError:
            return ""
        for key, item in items:
            if str(key).lower() == name.lower():
                return str(item or "")
        return ""
    return str(value)


def _cookie_header(headers: Mapping[str, str] | Any) -> str:
    try:
        value = headers.get_all("Set-Cookie")
        if value:
            return "; ".join(str(item) for item in value)
    except AttributeError:
        pass
    return _header(headers, "Set-Cookie")


def _body_text(body: str | bytes | None) -> str:
    if body is None:
        return ""
    if isinstance(body, bytes):
        return body[:500_000].decode("utf-8", errors="ignore")
    return body[:500_000]


def _soup(html: str) -> BeautifulSoup | None:
    if not html or "<" not in html:
        return None
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:
        return None


def _title(soup: BeautifulSoup | None) -> str:
    if soup is None or soup.title is None or soup.title.string is None:
        return ""
    return soup.title.string.strip().casefold()


def detect_challenge(headers: Mapping[str, str] | Any, body: str | bytes | None = None, url: str | None = None) -> str | None:
    """Return the name of a detected anti-bot protection, or None for normal content.

    Header-only checks run when ``body`` is None or empty. Pass the response body
    for HTML-based challenge detection.
    """
    del url  # reserved for future site-specific rules
    server = _header(headers, "Server").casefold()
    cf_mitigated = _header(headers, "CF-Mitigated").casefold()
    if cf_mitigated == "challenge":
        return "Cloudflare"

    html = _body_text(body)
    if not html:
        return None

    soup = _soup(html)
    title = _title(soup)
    html_cf = html.casefold()

    if server.startswith("ddos-guard") and (
        title in {"just a moment...", "ddos-guard"}
        or any(marker in html for marker in ("#ddg-captcha", "ddg-captcha", "challenge-spinner", "trk_jschal_js", "turnstile-wrapper"))
    ):
        return "DDoS-Guard"

    if ("cloudflare" in server or _header(headers, "cf-ray")) and (
        title in {"just a moment...", "attention required! | cloudflare", "sentinel captcha"}
        or any(
            marker in html_cf
            for marker in ("cf-turnstile", "cf_challenge", "challenge-platform", "cf-challenge-running", "challenges.cloudflare.com/turnstile")
        )
    ):
        return "Cloudflare"

    if title == "hold on..." and (
        "performance & security by basedflare" in html_cf
        or ('data-pow' in html_cf and 'data-mode' in html_cf)
    ):
        return "BasedFlare"

    if title == "gandalf" or "/.gandalf/confirm" in html_cf or "gandalf is checking your connection" in html_cf:
        return "Gandalf"

    if (
        "anubis" in html_cf
        or "anubis" in _cookie_header(headers).casefold()
    ) and (
        title == "making sure you're not a bot!"
        or _ANUBIS_SCRIPT_RE.search(html)
        or "-anubis-cookie-verification" in _cookie_header(headers).casefold()
        or "-anubis-auth" in _cookie_header(headers).casefold()
        or "the administrator of this website has set up anubis" in html_cf
    ):
        return "Anubis"

    return None


def check_response(headers: Mapping[str, str] | Any, body: str | bytes | None = None, url: str | None = None) -> None:
    protection = detect_challenge(headers, body, url)
    if protection:
        raise ChallengeError(protection, url)


def parse_anubis_challenge(body: str | bytes) -> AnubisChallenge | None:
    html = _body_text(body)
    match = _ANUBIS_SCRIPT_RE.search(html)
    if not match:
        return None
    try:
        payload = json.loads(match.group(1))
        return AnubisChallenge(
            id=str(payload["challenge"]["id"]),
            data=str(payload["challenge"]["randomData"]),
            difficulty=int(payload["rules"]["difficulty"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


def solve_anubis_challenge(challenge: AnubisChallenge, *, max_iterations: int | None = None) -> tuple[int, str]:
    """Brute-force the Anubis proof-of-work challenge and return ``(nonce, checksum)``."""
    target = "0" * challenge.difficulty
    limit = max_iterations if max_iterations is not None else 10_000_000
    for nonce in range(limit):
        checksum = hashlib.sha256(f"{challenge.data}{nonce}".encode()).hexdigest()
        if checksum.startswith(target):
            return nonce, checksum
    raise TimeoutError(f"Unable to solve Anubis challenge after {limit} iterations")
