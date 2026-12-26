"""Tests for ``library.utils.html_sanitize``."""

from __future__ import annotations

import io

import pytest
from bs4 import BeautifulSoup

from library.text.sanitize_html import sanitize_html as sanitize_html_command
from library.utils.html_sanitize import sanitize_html


def test_redacts_structured_pii_and_labeled_fields():
    dirty = """
    <article class="profile" style="color: red">
      <h1>Name: Jane Doe</h1>
      <p>Email: jane.doe@example.com</p>
      <p>Phone: +1 (415) 555-2671</p>
      <p>SSN: 123-45-6789</p>
      <p>Card: 4111 1111 1111 1111</p>
      <p>IP: 203.0.113.42</p>
      <p>Address: 123 Main Street, Springfield, IL 62704</p>
      <p>Date of birth: 04/12/1988</p>
    </article>
    """

    cleaned = sanitize_html(dirty)

    for value in (
        "Jane Doe",
        "jane.doe@example.com",
        "415",
        "123-45-6789",
        "4111 1111 1111 1111",
        "203.0.113.42",
        "123 Main Street",
        "04/12/1988",
    ):
        assert value not in cleaned
    for placeholder in (
        "[NAME]",
        "[EMAIL]",
        "[PHONE]",
        "[SSN]",
        "[CREDIT_CARD]",
        "[IP_ADDRESS]",
        "[ADDRESS]",
        "[DATE_OF_BIRTH]",
    ):
        assert placeholder in cleaned

    soup = BeautifulSoup(cleaned, "html.parser")
    article = soup.find("article")
    assert article is not None
    assert article["class"] == ["profile"]
    assert article["style"] == "color: red"
    assert [tag.name for tag in article.find_all(recursive=False)] == [
        "h1",
        "p",
        "p",
        "p",
        "p",
        "p",
        "p",
        "p",
    ]


def test_structure_only_removes_all_text_but_keeps_tags_and_css():
    dirty = (
        "<style>.card { color: red; }</style>"
        '<div class="card" style="padding: 1rem">'
        "<h1>Jane Doe</h1>"
        "<p>Call +1 (415) 555-2671 or email jane.doe@example.com</p>"
        '<script>alert("secret")</script>'
        "<!-- private note -->"
        "</div>"
    )

    cleaned = sanitize_html(dirty, structure_only=True)

    assert ".card { color: red; }" in cleaned
    assert 'class="card"' in cleaned
    assert 'style="padding: 1rem"' in cleaned
    assert "<h1></h1>" in cleaned
    assert "<p></p>" in cleaned

    soup = BeautifulSoup(cleaned, "html.parser")
    for tag in soup.find_all(["style", "script"]):
        tag.decompose()
    assert soup.get_text(strip=True) == ""
    for leaked in (
        "Jane",
        "555-2671",
        "jane.doe@example.com",
        "secret",
        "private note",
    ):
        assert leaked not in cleaned


def test_redacts_pii_in_attributes_and_urls_but_preserves_style_attribute():
    dirty = (
        '<a href="mailto:jane.doe@example.com" '
        'title="Call (415) 555-2671" '
        'style="background: url(https://example.com/a.png)">Contact</a>'
        '<img src="https://user:pass@example.com/avatar.png?email=jane.doe%40example.com&amp;size=large" alt="jane.doe@example.com">'
    )

    cleaned = sanitize_html(dirty)

    assert "jane.doe@example.com" not in cleaned
    assert "jane.doe%40example.com" not in cleaned
    assert "415" not in cleaned
    assert "user:pass@" not in cleaned
    assert "mailto:[EMAIL]" in cleaned
    assert "https://example.com/avatar.png?email=" in cleaned
    assert "size=large" in cleaned
    assert 'style="background: url(https://example.com/a.png)"' in cleaned


def test_redacts_entity_encoded_pii_in_text():
    dirty = "<p>Reach jane&#46;doe&#64;example.com about order 12345.</p>"

    cleaned = sanitize_html(dirty)

    assert "jane" not in cleaned.lower()
    assert "[EMAIL]" in cleaned
    assert "order 12345" in cleaned


def test_leaves_non_pii_text_and_structure_untouched():
    dirty = '<p class="note">Order 12345 shipped on 2024-01-02. Product A1234.</p>'

    assert sanitize_html(dirty) == dirty


def test_date_followed_by_word_is_not_mistaken_for_street_address():
    dirty = "<p>Published 01/02/2024 stay tuned.</p>"

    assert sanitize_html(dirty) == dirty


def test_plain_ampersand_in_url_is_preserved():
    dirty = "<p>https://example.com/path?email=jane%40example.com&size=large</p>"

    cleaned = sanitize_html(dirty)

    assert "jane%40example.com" not in cleaned
    assert "[REDACTED]" in cleaned
    assert "&amp;size=large" in cleaned
    assert "&amp;size;" not in cleaned


def test_name_label_split_across_inline_tag():
    dirty = "<p>Name: <strong>Jane Doe</strong></p>"

    cleaned = sanitize_html(dirty)

    assert "Jane Doe" not in cleaned
    assert "<p>Name: <strong>[NAME]</strong></p>" == cleaned


def test_label_without_value_does_not_redact_later_block():
    dirty = "<p>Name:</p><p>Other text</p>"

    assert sanitize_html(dirty) == dirty


def test_luhn_invalid_digits_are_not_called_a_credit_card():
    dirty = "<p>Reference 4111 1111 1111 1112</p>"

    assert sanitize_html(dirty) == dirty


def test_redacts_honorific_name_and_street_address_without_label():
    dirty = "<p>Please contact Mr. John Smith at 742 Evergreen Terrace.</p>"

    cleaned = sanitize_html(dirty)

    assert "John Smith" not in cleaned
    assert "742 Evergreen Terrace" not in cleaned
    assert "[NAME]" in cleaned
    assert "[ADDRESS]" in cleaned


def test_cli_reads_stdin_and_files(tmp_path, monkeypatch, capsys):
    one = tmp_path / "one.html"
    two = tmp_path / "two.html"
    one.write_text("<p>jane.doe@example.com</p>", encoding="utf-8")
    two.write_text("<div><span>Call (415) 555-2671</span></div>", encoding="utf-8")

    monkeypatch.setattr("sys.stdin", io.StringIO("<p>Reach jane@example.com</p>"))
    sanitize_html_command([])
    captured = capsys.readouterr().out
    assert "[EMAIL]" in captured
    assert "jane@example.com" not in captured

    sanitize_html_command([str(one), str(two)])
    captured = capsys.readouterr().out
    assert "[EMAIL]" in captured
    assert "[PHONE]" in captured
    assert "jane.doe@example.com" not in captured

    sanitize_html_command(["--structure-only", str(one)])
    assert capsys.readouterr().out == "<p></p>"


def test_cli_structure_only_preserves_style_tag(tmp_path, capsys):
    source = tmp_path / "page.html"
    source.write_text(
        '<style>.x{color:#123}</style><div class="x">Hidden text</div>',
        encoding="utf-8",
    )

    sanitize_html_command(["-s", str(source)])

    assert capsys.readouterr().out == '<style>.x{color:#123}</style><div class="x"></div>'
