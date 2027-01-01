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
