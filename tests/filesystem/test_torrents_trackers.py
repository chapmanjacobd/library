import pytest

from library.filesystem.torrents import trackers_rename


def test_parse_replacements_splits_on_first_equals():
    assert trackers_rename.parse_replacements(["tracker.example=tracker2.example", "a=b=c"]) == [
        (b"tracker.example", b"tracker2.example"),
        (b"a", b"b=c"),
    ]


def test_parse_replacements_rejects_missing_equals():
    with pytest.raises(ValueError, match="expected OLD=NEW"):
        trackers_rename.parse_replacements(["tracker.example"])


def test_rewrite_url_reports_original_and_replaces_all_matches():
    assert trackers_rename.rewrite_url(
        b"https://tracker.example/announce",
        [(b"tracker.example", b"tracker2.example"), (b"announce", b"a")],
    ) == (b"https://tracker.example/announce", b"https://tracker2.example/a")
