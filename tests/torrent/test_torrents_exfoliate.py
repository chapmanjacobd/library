import sys
from datetime import datetime, timezone
from types import SimpleNamespace

from library.torrent import torrents_exfoliate


def test_exfoliate_defaults_to_stalled_tag(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["library torrent exfoliate"])

    assert torrents_exfoliate.parse_args().tag == "library-stalled"


def _state(**overrides):
    values = {
        "is_complete": False,
        "is_stopped": False,
        "is_errored": False,
        "is_checking": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _torrent(**overrides):
    values = {
        "state": "downloading",
        "state_enum": _state(),
        "progress": 0.0,
        "num_complete": 0,
        "num_incomplete": 0,
        "last_activity": datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp(),
        "time_active": 0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_exfoliate_marks_incomplete_torrent_without_peers_as_dead():
    torrent = _torrent()

    assert torrents_exfoliate.is_dead_torrent(torrent, now=datetime(2020, 3, 1, tzinfo=timezone.utc)) is True


def test_exfoliate_ignores_stopped_or_completed_torrents():
    stopped = _torrent(state="pausedUP", state_enum=_state(is_stopped=True))
    completed = _torrent(state="uploading", state_enum=_state(is_complete=True))

    assert torrents_exfoliate.is_dead_torrent(stopped, now=datetime(2020, 3, 1, tzinfo=timezone.utc)) is False
    assert torrents_exfoliate.is_dead_torrent(completed, now=datetime(2020, 3, 1, tzinfo=timezone.utc)) is False
