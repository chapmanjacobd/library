from types import SimpleNamespace

from library.torrent import torrents_prioritize


def test_collect_media_keeps_only_incomplete_library_torrents(monkeypatch):
    incomplete = SimpleNamespace(
        name="Example",
        hash="abc",
        progress=0.5,
        amount_left=1024,
        num_complete=3,
        num_leechs=1,
        private=False,
        state_enum=SimpleNamespace(is_complete=False),
    )
    complete = SimpleNamespace(state_enum=SimpleNamespace(is_complete=True))
    client = SimpleNamespace(torrents_info=lambda **_kwargs: [incomplete, complete])
    monkeypatch.setattr(torrents_prioritize.torrents_info, "torrent_files", lambda _torrent: [1, 2])
    monkeypatch.setattr(torrents_prioritize.torrents_info, "qbt_get_tracker", lambda _client, _torrent: "tracker.example")

    assert torrents_prioritize.collect_media(client) == [
        {
            "name": "Example",
            "hash": "abc",
            "progress": 0.5,
            "remaining": 1024,
            "num_complete": 3,
            "num_leechs": 1,
            "num_files": 2,
            "tracker": "tracker.example",
            "private": False,
        }
    ]
