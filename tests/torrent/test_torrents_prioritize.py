from types import SimpleNamespace

from library.torrent import torrents_prioritize


def test_sort_media_prioritizes_seeders_after_small_remaining_torrents(monkeypatch):
    monkeypatch.setattr(torrents_prioritize.regex_sort, "sort_dicts", lambda _args, media, **_kwargs: media)
    args = SimpleNamespace()
    common = {
        "progress": 0.0,
        "num_leechs": 0,
        "num_files": 1,
        "tracker": "tracker.example",
        "private": False,
    }
    media = [
        {"name": "Small no seeders", "hash": "small", "num_complete": 0, "remaining": 100 * 1024**2, **common},
        {"name": "Large no seeders", "hash": "none", "num_complete": 0, "remaining": 1024**3, **common},
        {"name": "Large has seeders", "hash": "seeded", "num_complete": 1, "remaining": 1024**3, **common},
    ]

    assert [torrent["hash"] for torrent in torrents_prioritize.sort_media(args, media)] == ["small", "seeded", "none"]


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
