import sys
from types import SimpleNamespace

import pytest

from library.torrent import torrents_setting


class FakeClient:
    def __init__(self, preferences):
        self.preferences = preferences
        self.updated = {}

    def app_preferences(self):
        return dict(self.preferences)

    def app_set_preferences(self, new_pref):
        self.updated.update(new_pref)
        self.preferences.update(new_pref)


def test_setting_parser_accepts_display_only_value(monkeypatch):
    argv = ["library", "save_path"]
    monkeypatch.setattr(sys, "argv", argv)

    args = torrents_setting.parse_args()

    assert args.key == "save_path"
    assert args.value is None
    assert args.value_provided is False


@pytest.mark.parametrize("raw_value", ["null", "None"])
def test_setting_parser_marks_explicit_null_as_provided(monkeypatch, raw_value):
    monkeypatch.setattr(sys, "argv", ["library", "save_path", raw_value])

    args = torrents_setting.parse_args()

    assert args.key == "save_path"
    assert args.value is None
    assert args.value_provided is True


def test_setting_parser_accepts_clear(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["library", "announce_ip", "--clear"])

    args = torrents_setting.parse_args()

    assert args.key == "announce_ip"
    assert args.value is None
    assert args.clear is True


def test_setting_updates_one_matching_preference(monkeypatch, capsys):
    client = FakeClient({"save_path": "/old", "other": 1})
    monkeypatch.setattr(
        torrents_setting,
        "parse_args",
        lambda: SimpleNamespace(key="save_path", value="/new", clear=False, verbose=0),
    )
    monkeypatch.setattr(torrents_setting.torrents_start, "start_qBittorrent", lambda _args: client)

    torrents_setting.torrents_setting()

    assert client.updated == {"save_path": "/new"}
    assert "save_path" in capsys.readouterr().out


def test_setting_without_value_only_shows_preference(monkeypatch, capsys):
    client = FakeClient({"save_path": "/old"})
    monkeypatch.setattr(
        torrents_setting,
        "parse_args",
        lambda: SimpleNamespace(key="save_path", value=None, clear=False, verbose=0),
    )
    monkeypatch.setattr(torrents_setting.torrents_start, "start_qBittorrent", lambda _args: client)

    torrents_setting.torrents_setting()

    assert client.updated == {}
    assert "save_path" in capsys.readouterr().out


def test_setting_updates_preference_to_none(monkeypatch, capsys):
    client = FakeClient({"save_path": "/old"})
    monkeypatch.setattr(
        torrents_setting,
        "parse_args",
        lambda: SimpleNamespace(key="save_path", value=None, clear=False, verbose=0, value_provided=True),
    )
    monkeypatch.setattr(torrents_setting.torrents_start, "start_qBittorrent", lambda _args: client)

    torrents_setting.torrents_setting()

    assert client.updated == {"save_path": None}
    assert "save_path" in capsys.readouterr().out


def test_setting_clear_clears_preference(monkeypatch, capsys):
    client = FakeClient({"announce_ip": "192.0.2.1"})
    monkeypatch.setattr(
        torrents_setting,
        "parse_args",
        lambda: SimpleNamespace(key="announce_ip", value=None, clear=True, verbose=0),
    )
    monkeypatch.setattr(torrents_setting.torrents_start, "start_qBittorrent", lambda _args: client)

    torrents_setting.torrents_setting()

    assert client.updated == {"announce_ip": ""}
    assert "announce_ip" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        ("false", False),
        ("0", 0),
        ("[]", []),
        ("{}", {}),
    ],
)
def test_setting_parser_accepts_falsy_values(monkeypatch, raw_value, expected):
    monkeypatch.setattr(sys, "argv", ["library", "scheduler_enabled", raw_value])

    args = torrents_setting.parse_args()

    assert args.value == expected


def test_setting_updates_falsy_value(monkeypatch, capsys):
    client = FakeClient({"scheduler_enabled": True})
    monkeypatch.setattr(
        torrents_setting,
        "parse_args",
        lambda: SimpleNamespace(key="scheduler_enabled", value=False, clear=False, verbose=0),
    )
    monkeypatch.setattr(torrents_setting.torrents_start, "start_qBittorrent", lambda _args: client)

    torrents_setting.torrents_setting()

    assert client.updated == {"scheduler_enabled": False}
    capsys.readouterr()


def test_setting_rejects_empty_value(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["library", "announce_ip", ""])

    with pytest.raises(SystemExit):
        torrents_setting.parse_args()


def test_setting_rejects_clear_for_non_clearable_preference(monkeypatch, caplog, capsys):
    client = FakeClient({"save_path": "/old"})
    monkeypatch.setattr(
        torrents_setting,
        "parse_args",
        lambda: SimpleNamespace(key="save_path", value=None, clear=True, verbose=0),
    )
    monkeypatch.setattr(torrents_setting.torrents_start, "start_qBittorrent", lambda _args: client)

    with pytest.raises(SystemExit):
        torrents_setting.torrents_setting()

    assert client.updated == {}
    capsys.readouterr()
    assert "save_path does not support --clear" in caplog.text


def test_setting_rejects_unknown_preference(monkeypatch):
    client = FakeClient({"save_path": "/old"})
    monkeypatch.setattr(
        torrents_setting,
        "parse_args",
        lambda: SimpleNamespace(key="missing", value="/new", clear=False, verbose=0),
    )
    monkeypatch.setattr(torrents_setting.torrents_start, "start_qBittorrent", lambda _args: client)

    with pytest.raises(SystemExit):
        torrents_setting.torrents_setting()
