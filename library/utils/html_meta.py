"""Extract structured metadata embedded in HTML pages."""

from __future__ import annotations

import json
import re
from typing import Any

from bs4 import BeautifulSoup, Tag

_NEXT_FLIGHT_CALL = "self.__next_f.push("
_JSON_DECODER = json.JSONDecoder()


def _soup(html_or_soup: str | bytes | BeautifulSoup | Tag) -> BeautifulSoup:
    if isinstance(html_or_soup, BeautifulSoup):
        return html_or_soup
    if isinstance(html_or_soup, Tag):
        return html_or_soup.find_parent() or BeautifulSoup(str(html_or_soup), "lxml")
    return BeautifulSoup(html_or_soup, "lxml")


def extract_open_graph(html_or_soup: str | bytes | BeautifulSoup) -> dict[str, str]:
    soup = _soup(html_or_soup)
    props: dict[str, str] = {}
    for meta in soup.select('meta[property^="og:"][content], meta[name^="og:"][content]'):
        name = meta.get("property") or meta.get("name")
        content = meta.get("content")
        if not isinstance(name, str) or not isinstance(content, str):
            continue
        key = name.casefold().removeprefix("og:").replace(":", "_").strip()
        value = content.strip()
        if key and value:
            props[key] = value
    if not props.get("title"):
        title = soup.select_one("title, h1")
        if title is not None:
            text = title.get_text(strip=True)
            if text:
                props["title"] = text
    return props


def meta_content(html_or_soup: str | bytes | BeautifulSoup, *names: str) -> str | None:
    soup = _soup(html_or_soup)
    wanted = {name.casefold() for name in names}
    for meta in soup.find_all("meta"):
        key = meta.get("property") or meta.get("name") or meta.get("itemprop")
        content = meta.get("content")
        if isinstance(key, str) and key.casefold() in wanted and isinstance(content, str) and content.strip():
            return content.strip()
    return None


def _load_json_text(text: str) -> Any | None:
    text = text.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def extract_json_ld(html_or_soup: str | bytes | BeautifulSoup) -> list[Any]:
    soup = _soup(html_or_soup)
    objects: list[Any] = []
    for script in soup.select('script[type="application/ld+json"]'):
        parsed = _load_json_text(script.get_text() or "")
        if parsed is None:
            continue
        if isinstance(parsed, list):
            objects.extend(parsed)
        else:
            objects.append(parsed)
    return objects


def _iter_json_objects(value: Any):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _iter_json_objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_json_objects(child)


def find_json_ld(objects: list[Any], *, type_name: str | None = None, keys: tuple[str, ...] = ()) -> dict[str, Any] | None:
    for obj in _iter_json_objects(objects):
        if type_name is not None:
            types = obj.get("@type")
            type_list = types if isinstance(types, list) else [types]
            if not any(isinstance(item, str) and item.casefold() == type_name.casefold() for item in type_list):
                continue
        if keys and not all(key in obj for key in keys):
            continue
        return obj
    return None


def json_ld_values(objects: list[Any], *keys: str) -> list[Any]:
    values = []
    for obj in _iter_json_objects(objects):
        for key in keys:
            value = obj.get(key)
            if isinstance(value, (str, int, float)):
                values.append(value)
            elif isinstance(value, list):
                values.extend(item for item in value if isinstance(item, (str, int, float)))
    return values


def extract_dates(html_or_soup: str | bytes | BeautifulSoup) -> list[str]:
    soup = _soup(html_or_soup)
    candidates: list[str] = []
    for meta_name in (
        "article:published_time",
        "article:modified_time",
        "og:updated_time",
        "video:release_date",
        "datePublished",
        "dateModified",
        "uploadDate",
        "date",
    ):
        value = meta_content(soup, meta_name)
        if value:
            candidates.append(value)
    ld_objects = extract_json_ld(soup)
    for key in ("uploadDate", "datePublished", "dateCreated", "dateModified"):
        candidates.extend(str(value) for value in json_ld_values(ld_objects, key))
    return list(dict.fromkeys(candidates))


def extract_next_data(html_or_soup: str | bytes | BeautifulSoup) -> Any | None:
    soup = _soup(html_or_soup)
    script = soup.select_one("script#__NEXT_DATA__")
    if script is not None:
        parsed = _load_json_text(script.get_text() or "")
        if parsed is not None:
            return parsed
    flight = extract_next_flight(html_or_soup)
    return flight or None


def extract_next_flight(html_or_soup: str | bytes | BeautifulSoup) -> dict[str, Any]:
    """Parse the text payloads pushed to self.__next_f and return decoded JSON chunks by id."""
    soup = _soup(html_or_soup)
    payload_parts: list[str] = []
    for script in soup.find_all("script"):
        text = script.get_text() or ""
        if _NEXT_FLIGHT_CALL not in text:
            continue
        search_from = 0
        while True:
            index = text.find(_NEXT_FLIGHT_CALL, search_from)
            if index < 0:
                break
            start = index + len(_NEXT_FLIGHT_CALL)
            try:
                value, end = _JSON_DECODER.raw_decode(text[start:])
            except ValueError:
                search_from = start + 1
                continue
            search_from = start + end
            if isinstance(value, list) and len(value) >= 2 and value[0] == 1 and isinstance(value[1], str):
                payload_parts.append(value[1])
    payload = "".join(payload_parts)
    chunks: dict[str, Any] = {}
    for line in payload.splitlines():
        match = re.match(r"^([0-9a-fA-F]+):(.*)$", line)
        if not match:
            continue
        chunk_id, raw = match.groups()
        if raw.startswith("T"):
            comma = raw.find(",")
            if comma < 0:
                continue
            raw = raw[comma + 1 :]
        chunks[chunk_id] = _load_json_text(raw) or raw
    return chunks


def extract_nuxt_data(html_or_soup: str | bytes | BeautifulSoup) -> Any | None:
    soup = _soup(html_or_soup)
    script = soup.select_one("script#__NUXT_DATA__")
    if script is not None:
        parsed = _load_json_text(script.get_text() or "")
        if parsed is not None:
            return parsed
    for script in soup.find_all("script"):
        text = script.get_text() or ""
        marker = "window.__NUXT__"
        if marker not in text:
            continue
        index = text.find(marker)
        equals = text.find("=", index)
        if equals < 0:
            continue
        try:
            value, _ = _JSON_DECODER.raw_decode(text[equals + 1 :].lstrip())
        except ValueError:
            continue
        return value
    return None
