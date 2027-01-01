import sys
from datetime import datetime, timezone
from types import SimpleNamespace

from library.torrent import torrents_trumped


def test_trumped_defaults_to_tracker_deleted_tag(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["library torrent trumped"])

    assert torrents_trumped.parse_args().tag == "library-tracker-deleted"


def _state(**overrides):
    values = {
        "is_complete": True,
        "is_stopped": False,
        "is_errored": False,
        "is_checking": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _torrent(**overrides):
    values = {
        "state": "uploading",
        "state_enum": _state(),
        "progress": 1.0,
        "name": "Example release",
        "comment": "",
        "last_activity": datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp(),
        "time_active": 0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_trumped_detects_explicit_deletion_error(monkeypatch, capsys):
    torrent = _torrent()
    monkeypatch.setattr(
        torrents_trumped.torrents_info,
        "get_error_messages",
        lambda _torrent: [({"url": "https://tracker.example/announce"}, "unregistered torrent")],
    )

    assert torrents_trumped.is_trumped_torrent(torrent) is True
    assert "unregistered torrent" in capsys.readouterr().out


def test_trumped_ignores_not_in_history_error(monkeypatch):
    torrent = _torrent()
    monkeypatch.setattr(
        torrents_trumped.torrents_info,
        "get_error_messages",
        lambda _torrent: [({"url": "https://tracker.example/announce"}, "torrent not found in your history")],
    )

    assert torrents_trumped.is_trumped_torrent(torrent) is False
