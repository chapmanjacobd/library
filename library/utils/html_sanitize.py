"""Redact PII from HTML snippets while preserving markup and CSS."""

from __future__ import annotations

import html
import html.parser
import ipaddress
import re
from urllib.parse import quote, unquote, unquote_plus, urlsplit, urlunsplit

EMAIL = "[EMAIL]"
PHONE = "[PHONE]"
SSN = "[SSN]"
CREDIT_CARD = "[CREDIT_CARD]"
IP_ADDRESS = "[IP_ADDRESS]"
IBAN = "[IBAN]"
ADDRESS = "[ADDRESS]"
DATE_OF_BIRTH = "[DATE_OF_BIRTH]"
NAME = "[NAME]"
ID_NUMBER = "[ID_NUMBER]"
USERNAME = "[USERNAME]"
TOKEN = "[TOKEN]"

EMAIL_RE = re.compile(
    r"(?<![\w.%+-])"
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z]{2,63}\b"
)
OBFUSCATED_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+\s*"
    r"(?:\[\s*at\s*\]|\(\s*at\s*\))"
    r"\s*[A-Za-z0-9.-]+\s*"
    r"(?:\[\s*dot\s*\]|\(\s*dot\s*\))"
    r"\s*[A-Za-z]{2,63}\b",
    re.IGNORECASE,
)
CREDIT_CARD_RE = re.compile(r"(?<![\w-])(?:\d[ -]?){12,18}\d(?![\w-])")
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,4})?\b")
SSN_RE = re.compile(r"(?<![\d-])(\d{3})[ -](\d{2})[ -](\d{4})(?![\d-])")
IPV4_RE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
IPV6_RE = re.compile(
    r"(?<![\w:])(?:"
    r"(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}"
    r"|(?:[0-9A-Fa-f]{0,4}:){2,6}\d{1,3}(?:\.\d{1,3}){3}"
    r")(?![\w:])"
)
PHONE_RE = re.compile(
    r"""
    (?<![\w+])
    (?:
        \+\d{1,3}[\s.-]?(?:(?:\(\d{1,4}\)|\d{1,4})[\s.-]?){1,4}\d{2,4}
      | \(\d{2,4}\)[\s.-]?\d{3,4}[\s.-]\d{3,4}
      | \d{3}[\s.-]\d{3}[\s.-]\d{4}
      | \d{1,4}(?:[\s.-]\d{2,4}){2,3}
    )
    (?![\w])
    """,
    re.VERBOSE,
)
DATE_LIKE_RE = re.compile(
    r"^\s*(?:"
    r"(?:19|20)\d{2}[-/.]\d{1,2}[-/.]\d{1,2}"
    r"|\d{1,2}[-/.]\d{1,2}[-/.](?:\d{2}|\d{4})"
    r"|\d{1,2}[-/.]\d{1,2}"
    r")\s*$"
)
URL_RE = re.compile(r"\b(?:https?|ftp)://[^\s<>\"']+", re.IGNORECASE)

DOB_LABEL_RE = re.compile(
    r"(?i)\b(?P<label>date\s+of\s+birth|dob|birth\s*date|born)\b"
    r"(?P<sep>\s*[:=]?\s*(?:on\s+)?)"
    r"(?P<value>"
    r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}"
    r"|[A-Z][a-z]{2,8}\.?\s+\d{1,2},?\s+\d{4}"
    r"|\d{1,2}\s+[A-Z][a-z]{2,8}\.?\s+\d{4}"
    r")"
)
ADDRESS_LABEL_RE = re.compile(
    r"(?i)\b"
    r"(?<!email )(?<!e-mail )(?<!ip )(?<!mac )(?<!url )(?<!web )(?<!website )"
    r"(?P<label>(?:street\s+|mailing\s+|home\s+|billing\s+|shipping\s+|residential\s+)?address)\b"
    r"(?P<sep>\s*[:=]\s*)"
    r"(?!\[)(?P<value>\S[^\n;|]*)"
)
NAME_LABEL_RE = re.compile(
    r"(?i)\b"
    r"(?<!file )(?<!class )(?<!id )(?<!tag )(?<!element )(?<!attribute )"
    r"(?<!variable )(?<!function )(?<!product )(?<!company )(?<!brand )"
    r"(?<!domain )(?<!host )(?<!field )(?<!column )(?<!table )"
    r"(?P<label>"
    r"(?:(?:full|first|last|middle|given|customer|patient|user|display|maiden|legal|preferred)\s+)?name"
    r"|surname|given\s+names?"
    r")\b"
    r"(?P<sep>\s*[:=]\s*)"
    r"(?!\[)(?P<value>\S[^\n;|]*)"
)
PHONE_LABEL_RE = re.compile(
    r"(?i)\b(?P<label>phone(?:\s+number)?|telephone|tel|mobile|cell|fax|contact\s+number)\b"
    r"(?P<sep>\s*[:.]?\s*)"
    r"(?P<value>\+?[\d()][\d().\s-]{5,}\d)"
)
ID_LABEL_RE = re.compile(
    r"(?i)\b(?P<label>"
    r"account|acct\.?|routing|passport|driver'?s?\s+licen[cs]e|dl|policy"
    r"|member|patient|customer|employee|taxpayer|tax|national"
    r"|social\s+security|ssn|ein|mrn|card"
    r")(?:\s+(?:(?:number|no\.?)|id))?\s*"
    r"(?P<sep>[:#])\s*"
    r"(?P<value>(?=[A-Za-z0-9-]*\d)[A-Za-z0-9][A-Za-z0-9-]{3,})"
)
STREET_ADDRESS_RE = re.compile(
    r"\b\d{1,6}\s+(?:[A-Za-z0-9][A-Za-z0-9.'-]*\s+){0,5}"
    r"(?:Street|St\.?|Avenue|Ave\.?|Road|Rd\.?|Boulevard|Blvd\.?|Lane|Ln\.?"
    r"|Drive|Dr\.?|Court|Ct\.?|Way|Place|Pl\.?|Terrace|Ter\.?"
    r"|Circle|Cir\.?|Highway|Hwy\.?|Parkway|Pkwy\.?)(?![\w])"
    r"(?:\s*,?\s*(?:Apt|Apartment|Suite|Ste\.?|Unit|#)\s*[A-Za-z0-9-]+)?"
    r"(?:\s*,?\s*[A-Za-z .'-]+,?\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?)?",
    re.IGNORECASE,
)
HONORIFIC_NAME_RE = re.compile(
    r"\b(?:Mr|Mrs|Ms|Miss|Mx|Dr|Prof)\.?\s+"
    r"[A-Z][a-zA-Z'’-]+(?:\s+[A-Z][a-zA-Z'’-]+){0,2}"
)
INTRO_NAME_RE = re.compile(
    r"\b(?P<lead>(?i:my\s+name\s+is|i\s+am|i'm|contact|customer\s+is|patient\s+is))\s+"
    r"(?P<name>[A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2})"
)
USERNAME_RE = re.compile(r"(?<![\w.])@[A-Za-z0-9_]{2,30}\b")
JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
API_KEY_RE = re.compile(
    r"\b(?:sk|pk|rk|ghp|gho|ghu|ghs|github_pat|xox[baprs])[-_][A-Za-z0-9_-]{12,}\b"
)
TRAILING_LABEL_RE = re.compile(
    r"(?i)(?<![\w-])"
    r"(?<!file )(?<!class )(?<!tag )(?<!element )(?<!attribute )"
    r"(?<!product )(?<!company )(?<!brand )(?<!domain )(?<!host )"
    r"(?<!email )(?<!e-mail )(?<!ip )(?<!mac )"
    r"(?P<label>"
    r"full\s+name|first\s+name|last\s+name|middle\s+name|name|surname|given\s+names?"
    r"|street\s+address|mailing\s+address|home\s+address|billing\s+address|shipping\s+address|address"
    r"|date\s+of\s+birth|dob|birth\s*date|born"
    r"|phone|telephone|tel|mobile|cell|contact\s+number"
    r"|e-?mail"
    r"|account(?:\s+(?:number|no\.?))?|acct\.?|routing(?:\s+number)?"
    r"|passport(?:\s+(?:number|no\.?))?|ssn|social\s+security(?:\s+number)?"
    r"|member\s+id|patient\s+id|mrn"
    r")\s*[:=]\s*$"
)

SENSITIVE_QUERY_KEYS = frozenset(
    {
        "access_token",
        "account",
        "account_number",
        "acct",
        "address",
        "api_key",
        "apikey",
        "auth",
        "authorization",
        "birth_date",
        "birthdate",
        "card",
        "cc",
        "cell",
        "city",
        "credit_card",
        "cvc",
        "cvv",
        "date_of_birth",
        "dob",
        "e-mail",
        "email",
        "fax",
        "first_name",
        "fname",
        "full_name",
        "fullname",
        "iban",
        "id_token",
        "key",
        "last_name",
        "lname",
        "mail",
        "member_id",
        "mobile",
        "mrn",
        "name",
        "passwd",
        "password",
        "patient",
        "patient_id",
        "phone",
        "postal_code",
        "postcode",
        "pwd",
        "refresh_token",
        "routing",
        "secret",
        "session",
        "sessionid",
        "sid",
        "social_security",
        "social_security_number",
        "ssn",
        "street",
        "street_address",
        "tel",
        "telephone",
        "token",
        "user",
        "user_id",
        "userid",
        "username",
        "zip",
    }
)

URL_ATTRIBUTES = frozenset(
    {
        "action",
        "background",
        "cite",
        "data",
        "formaction",
        "href",
        "longdesc",
        "manifest",
        "poster",
        "profile",
        "src",
        "usemap",
        "xlink:href",
    }
)
RAW_TEXT_TAGS = frozenset({"script", "style"})
BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "body",
        "dd",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "label",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "section",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "ul",
    }
)


def _luhn_valid(digits: str) -> bool:
    total = 0
    for index, character in enumerate(reversed(digits)):
        value = ord(character) - ord("0")
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def _iban_valid(value: str) -> bool:
    compact = re.sub(r"\s+", "", value).upper()
    if not 15 <= len(compact) <= 34:
        return False
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]+", compact):
        return False
    rearranged = compact[4:] + compact[:4]
    digits = "".join(
        str(ord(char) - ord("A") + 10) if char.isalpha() else char
        for char in rearranged
    )
    try:
        return int(digits) % 97 == 1
    except ValueError:
        return False


def _replace_credit_card(match: re.Match[str]) -> str:
    candidate = match.group(0)
    digits = re.sub(r"\D", "", candidate)
    if 13 <= len(digits) <= 19 and _luhn_valid(digits):
        return CREDIT_CARD
    return candidate


def _replace_iban(match: re.Match[str]) -> str:
    candidate = match.group(0)
    return IBAN if _iban_valid(candidate) else candidate


def _replace_ssn(match: re.Match[str]) -> str:
    area, group, serial = match.group(1), match.group(2), match.group(3)
    if (
        area in {"000", "666"}
        or area.startswith("9")
        or group == "00"
        or serial == "0000"
    ):
        return match.group(0)
    return SSN


def _replace_ipv4(match: re.Match[str]) -> str:
    candidate = match.group(0)
    parts = candidate.split(".")
    if all(part.isdigit() and 0 <= int(part) <= 255 for part in parts):
        return IP_ADDRESS
    return candidate


def _replace_ipv6(match: re.Match[str]) -> str:
    candidate = match.group(0)
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return candidate
    return IP_ADDRESS


def _replace_phone(match: re.Match[str]) -> str:
    candidate = match.group(0)
    if DATE_LIKE_RE.fullmatch(candidate):
        return candidate
    digits = re.sub(r"\D", "", candidate)
    if not 7 <= len(digits) <= 15:
        return candidate
    if len(set(digits)) == 1:
        return candidate
    return PHONE


def _replace_dob_label(match: re.Match[str]) -> str:
    return f"{match.group('label')}{match.group('sep')}{DATE_OF_BIRTH}"


def _replace_address_label(match: re.Match[str]) -> str:
    return f"{match.group('label')}{match.group('sep')}{ADDRESS}"


def _replace_name_label(match: re.Match[str]) -> str:
    return f"{match.group('label')}{match.group('sep')}{NAME}"


def _replace_phone_label(match: re.Match[str]) -> str:
    candidate = match.group("value")
    digits = re.sub(r"\D", "", candidate)
    if not 7 <= len(digits) <= 15 or len(set(digits)) == 1:
        return match.group(0)
    return f"{match.group('label')}{match.group('sep')}{PHONE}"


def _replace_id_label(match: re.Match[str]) -> str:
    return f"{match.group('label')}{match.group('sep')}{ID_NUMBER}"


def _replace_intro_name(match: re.Match[str]) -> str:
    return f"{match.group('lead')} {NAME}"


def _sanitize_query(query: str) -> str:
    if not query:
        return query
    parts: list[str] = []
    for part in query.split("&"):
        if "=" in part:
            key, value = part.split("=", 1)
            decoded_value = unquote_plus(value)
            key_name = unquote_plus(key).strip().lower()
            if key_name in SENSITIVE_QUERY_KEYS:
                sanitized_value = "[REDACTED]"
            else:
                sanitized_value = _scrub_pii(decoded_value)
            if sanitized_value != decoded_value:
                part = f"{key}={quote(sanitized_value, safe='[]')}"
        else:
            decoded_part = unquote_plus(part)
            sanitized_part = _scrub_pii(decoded_part)
            if sanitized_part != decoded_part:
                part = quote(sanitized_part, safe="[]")
        parts.append(part)
    return "&".join(parts)


def sanitize_url(value: str) -> str:
    """Remove credentials and PII-bearing parts from a URL-like attribute value."""
    if not value.strip():
        return value

    leading_match = re.match(r"^(\s*)(.*?)(\s*)$", value, re.DOTALL)
    if leading_match is None:
        return value
    leading, stripped, trailing = leading_match.groups()
    if not stripped:
        return value

    scheme_match = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*):(.*)$", stripped, re.DOTALL)
    scheme = scheme_match.group(1).lower() if scheme_match else ""
    if scheme_match is not None and scheme in {"mailto", "tel", "sms", "callto"}:
        if scheme == "mailto":
            target, question, query = scheme_match.group(2).partition("?")
            if question:
                query = _sanitize_query(query)
            sanitized_target = _scrub_pii(target)
            sanitized = f"{scheme}:{sanitized_target}"
            if question:
                sanitized += f"?{query}"
            return f"{leading}{sanitized}{trailing}"
        target = _scrub_pii(scheme_match.group(2))
        if scheme in {"tel", "sms", "callto"} and re.search(r"\d", target):
            target = PHONE
        return f"{leading}{scheme}:{target}{trailing}"
    if scheme == "javascript":
        return f"{leading}{_scrub_pii(stripped)}{trailing}"

    try:
        parts = urlsplit(stripped)
    except ValueError:
        return f"{leading}{_scrub_pii(stripped)}{trailing}"

    netloc = parts.netloc
    changed = False
    if "@" in netloc:
        netloc = netloc.rsplit("@", 1)[1]
        changed = True

    path = parts.path
    decoded_path = unquote(path)
    sanitized_path = _scrub_pii(decoded_path)
    if sanitized_path != decoded_path:
        path = quote(sanitized_path, safe="/:@-._~!$&'()*+,;=[]")
        changed = True

    query = _sanitize_query(parts.query)
    if query != parts.query:
        changed = True

    fragment = parts.fragment
    decoded_fragment = unquote(fragment)
    sanitized_fragment = _scrub_pii(decoded_fragment)
    if sanitized_fragment != decoded_fragment:
        fragment = quote(sanitized_fragment, safe="[]")
        changed = True

    if not changed:
        return value
    return f"{leading}{urlunsplit((parts.scheme, netloc, path, query, fragment))}{trailing}"


def _sanitize_visible_url(match: re.Match[str]) -> str:
    candidate = match.group(0)
    tail = ""
    while candidate and candidate[-1] in ".,;:!?)]}":
        tail = candidate[-1] + tail
        candidate = candidate[:-1]
    return sanitize_url(candidate) + tail


def _scrub_pii(text: str) -> str:
    text = URL_RE.sub(_sanitize_visible_url, text)
    text = EMAIL_RE.sub(EMAIL, text)
    text = OBFUSCATED_EMAIL_RE.sub(EMAIL, text)
    text = CREDIT_CARD_RE.sub(_replace_credit_card, text)
    text = IBAN_RE.sub(_replace_iban, text)
    text = SSN_RE.sub(_replace_ssn, text)
    text = IPV4_RE.sub(_replace_ipv4, text)
    text = IPV6_RE.sub(_replace_ipv6, text)
    text = PHONE_RE.sub(_replace_phone, text)
    text = DOB_LABEL_RE.sub(_replace_dob_label, text)
    text = ADDRESS_LABEL_RE.sub(_replace_address_label, text)
    text = NAME_LABEL_RE.sub(_replace_name_label, text)
    text = PHONE_LABEL_RE.sub(_replace_phone_label, text)
    text = ID_LABEL_RE.sub(_replace_id_label, text)
    text = STREET_ADDRESS_RE.sub(ADDRESS, text)
    text = HONORIFIC_NAME_RE.sub(NAME, text)
    text = INTRO_NAME_RE.sub(_replace_intro_name, text)
    text = USERNAME_RE.sub(USERNAME, text)
    text = JWT_RE.sub(TOKEN, text)
    text = API_KEY_RE.sub(TOKEN, text)
    return text


def _placeholder_for_label(label: str) -> str:
    normalized = " ".join(label.lower().split())
    if "name" in normalized or normalized == "surname":
        return NAME
    if "address" in normalized:
        return ADDRESS
    if normalized in {"dob", "date of birth", "birth date", "birthdate", "born"}:
        return DATE_OF_BIRTH
    if any(
        word in normalized
        for word in ("phone", "telephone", "tel", "mobile", "cell", "contact number")
    ):
        return PHONE
    if "mail" in normalized:
        return EMAIL
    return ID_NUMBER


def _serialize_starttag(
    tag: str, attrs: list[tuple[str, str | None]], *, self_closing: bool
) -> str:
    parts = [tag]
    for name, value in attrs:
        if value is None:
            parts.append(name)
        else:
            parts.append(f'{name}="{html.escape(value, quote=True)}"')
    suffix = " /" if self_closing else ""
    return f"<{' '.join(parts)}{suffix}>"


class HtmlSanitizer:
    def __init__(self, *, structure_only: bool) -> None:
        self.structure_only = structure_only
        self.parts: list[str] = []
        self._text_buffer: list[str] = []
        self._raw_tag: str | None = None
        self._raw_buffer: list[str] = []
        self._pending_placeholder: str | None = None
        self._parser = self._make_parser()

    def _make_parser(self) -> _HtmlParser:
        return _HtmlParser(self)

    def feed(self, text: str) -> None:
        self._parser.set_source(text)
        self._parser.feed(text)

    def finish(self) -> None:
        self._parser.close()
        self._flush_text()
        if self._raw_tag is not None:
            self._flush_raw()

    def _flush_text(self) -> None:
        if not self._text_buffer:
            return
        raw = "".join(self._text_buffer)
        self._text_buffer.clear()
        if self.structure_only:
            return

        decoded = html.unescape(raw)
        if self._pending_placeholder is not None:
            if decoded.strip():
                placeholder = self._pending_placeholder
                self._pending_placeholder = None
                leading = decoded[: len(decoded) - len(decoded.lstrip())]
                trailing = decoded[len(decoded.rstrip()) :]
                self.parts.append(
                    html.escape(f"{leading}{placeholder}{trailing}", quote=False)
                )
            else:
                self.parts.append(raw)
            return

        cleaned = _scrub_pii(decoded)
        trailing_label = TRAILING_LABEL_RE.search(cleaned)
        if trailing_label is not None:
            self._pending_placeholder = _placeholder_for_label(
                trailing_label.group("label")
            )

        if cleaned == decoded:
            self.parts.append(raw)
        else:
            self.parts.append(html.escape(cleaned, quote=False))

    def _flush_raw(self) -> None:
        if self._raw_tag is None:
            return
        data = "".join(self._raw_buffer)
        self._raw_buffer.clear()
        tag = self._raw_tag
        self._raw_tag = None
        if tag == "style":
            self.parts.append(data)
        elif not self.structure_only:
            self.parts.append(_scrub_pii(data))

    def _emit_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
        raw: str | None,
        *,
        self_closing: bool,
    ) -> None:
        changed = False
        sanitized_attrs: list[tuple[str, str | None]] = []
        for name, value in attrs:
            if value is None:
                sanitized_attrs.append((name, value))
                continue
            lowered_name = name.lower()
            if lowered_name == "style":
                sanitized = value
            elif lowered_name == "srcdoc":
                sanitized = sanitize_html(value, structure_only=self.structure_only)
            elif lowered_name in URL_ATTRIBUTES:
                sanitized = sanitize_url(value)
            elif lowered_name == "srcset":
                sanitized = re.sub(
                    r"[^\s,]+", lambda m: sanitize_url(m.group(0)), value
                )
            elif lowered_name == "ping":
                sanitized = re.sub(r"\S+", lambda m: sanitize_url(m.group(0)), value)
            else:
                sanitized = _scrub_pii(value)
            if sanitized != value:
                changed = True
            sanitized_attrs.append((name, sanitized))

        if changed or raw is None:
            self.parts.append(
                _serialize_starttag(tag, sanitized_attrs, self_closing=self_closing)
            )
        else:
            self.parts.append(raw)

    def _handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
        raw: str | None,
        *,
        self_closing: bool,
    ) -> None:
        self._flush_text()
        self._emit_starttag(tag, attrs, raw, self_closing=self_closing)
        if not self_closing and tag in RAW_TEXT_TAGS:
            self._raw_tag = tag
            self._raw_buffer.clear()

    def _handle_endtag(self, tag: str) -> None:
        self._flush_text()
        if self._raw_tag == tag:
            self._flush_raw()
        if tag in BLOCK_TAGS:
            self._pending_placeholder = None
        self.parts.append(f"</{tag}>")


class _HtmlParser(html.parser.HTMLParser):
    def __init__(self, owner: HtmlSanitizer) -> None:
        super().__init__(convert_charrefs=False)
        self.owner = owner
        self._source = ""
        self._line_starts = [0]

    def set_source(self, source: str) -> None:
        self._source = source
        self._line_starts = [0]
        for match in re.finditer(r"\n", source):
            self._line_starts.append(match.end())

    def _slice_at_position(self, length: int) -> str | None:
        line, column = self.getpos()
        if not 1 <= line <= len(self._line_starts):
            return None
        index = self._line_starts[line - 1] + column
        return self._source[index : index + length]

    def _entity_source_text(self, expected: str) -> str:
        actual = self._slice_at_position(len(expected) + 1)
        if actual is not None and actual.startswith(expected):
            return actual if actual.endswith(";") else expected
        return f"{expected};"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.owner._handle_starttag(
            tag,
            attrs,
            self.get_starttag_text(),
            self_closing=False,
        )

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.owner._handle_starttag(
            tag,
            attrs,
            self.get_starttag_text(),
            self_closing=True,
        )

    def handle_endtag(self, tag: str) -> None:
        self.owner._handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self.owner._raw_tag is not None:
            self.owner._raw_buffer.append(data)
        else:
            self.owner._text_buffer.append(data)

    def handle_entityref(self, name: str) -> None:
        raw = self._entity_source_text(f"&{name}")
        if self.owner._raw_tag is not None:
            self.owner._raw_buffer.append(raw)
        else:
            self.owner._text_buffer.append(raw)

    def handle_charref(self, name: str) -> None:
        raw = self._entity_source_text(f"&#{name}")
        if self.owner._raw_tag is not None:
            self.owner._raw_buffer.append(raw)
        else:
            self.owner._text_buffer.append(raw)

    def handle_comment(self, data: str) -> None:
        self.owner._flush_text()
        if self.owner.structure_only:
            return
        cleaned = _scrub_pii(data)
        self.owner.parts.append(f"<!--{cleaned}-->")

    def handle_decl(self, decl: str) -> None:
        self.owner._flush_text()
        self.owner.parts.append(f"<!{decl}>")

    def handle_pi(self, data: str) -> None:
        self.owner._flush_text()
        cleaned = data if self.owner.structure_only else _scrub_pii(data)
        self.owner.parts.append(f"<?{cleaned}>")

    def unknown_decl(self, data: str) -> None:
        self.owner._flush_text()
        cleaned = data if self.owner.structure_only else _scrub_pii(data)
        self.owner.parts.append(f"<!{cleaned}>")


def sanitize_html(html_text: str, *, structure_only: bool = False) -> str:
    """Sanitize an HTML snippet.

    With ``structure_only`` enabled, all text content is removed while tags,
    attributes, and CSS (``<style>`` blocks and ``style`` attributes) remain.
    """
    sanitizer = HtmlSanitizer(structure_only=structure_only)
    sanitizer.feed(html_text)
    sanitizer.finish()
    return "".join(sanitizer.parts)
