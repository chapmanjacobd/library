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


@pytest.mark.parametrize("value", [None, ""])
def test_setting_parser_accepts_display_only_value(monkeypatch, value):
    argv = ["library", "save_path"]
    if value is not None:
        argv.append(value)
    monkeypatch.setattr(sys, "argv", argv)

    args = torrents_setting.parse_args()

    assert args.key == "save_path"
    assert args.value == value


def test_setting_updates_one_matching_preference(monkeypatch, capsys):
    client = FakeClient({"save_path": "/old", "other": 1})
    monkeypatch.setattr(
        torrents_setting,
        "parse_args",
        lambda: SimpleNamespace(key="save_path", value="/new", verbose=0),
    )
    monkeypatch.setattr(torrents_setting.torrents_start, "start_qBittorrent", lambda _args: client)

    torrents_setting.torrents_setting()

    assert client.updated == {"save_path": "/new"}
    assert "save_path" in capsys.readouterr().out


@pytest.mark.parametrize("value", [None, ""])
def test_setting_without_value_only_shows_preference(monkeypatch, capsys, value):
    client = FakeClient({"save_path": "/old"})
    monkeypatch.setattr(
        torrents_setting,
        "parse_args",
        lambda: SimpleNamespace(key="save_path", value=value, verbose=0),
    )
    monkeypatch.setattr(torrents_setting.torrents_start, "start_qBittorrent", lambda _args: client)

    torrents_setting.torrents_setting()

    assert client.updated == {}
    assert "save_path" in capsys.readouterr().out


def test_setting_allows_empty_value_for_clearable_preference(monkeypatch, capsys):
    client = FakeClient({"announce_ip": "192.0.2.1"})
    monkeypatch.setattr(
        torrents_setting,
        "parse_args",
        lambda: SimpleNamespace(key="announce_ip", value="", verbose=0),
    )
    monkeypatch.setattr(torrents_setting.torrents_start, "start_qBittorrent", lambda _args: client)

    torrents_setting.torrents_setting()

    assert client.updated == {"announce_ip": ""}
    assert "announce_ip" in capsys.readouterr().out


def test_setting_rejects_unknown_preference(monkeypatch):
    client = FakeClient({"save_path": "/old"})
    monkeypatch.setattr(
        torrents_setting,
        "parse_args",
        lambda: SimpleNamespace(key="missing", value="/new", verbose=0),
    )
    monkeypatch.setattr(torrents_setting.torrents_start, "start_qBittorrent", lambda _args: client)

    with pytest.raises(SystemExit):
        torrents_setting.torrents_setting()
