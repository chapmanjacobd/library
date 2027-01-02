from types import SimpleNamespace

import pytest

from library.torrent import torrents_prioritize


def test_sort_media_uses_downloadability_after_small_remaining_torrents(monkeypatch):
    monkeypatch.setattr(torrents_prioritize.regex_sort, "sort_dicts", lambda _args, media, **_kwargs: media)
    args = SimpleNamespace()
    common = {
        "progress": 0.0,
        "num_leechs": 0,
        "num_files": 1,
        "tracker": "tracker.example",
        "private": False,
        "download_speed": 0,
        "eta": 8640000,
    }
    media = [
        {
            "name": "Small partial swarm",
            "hash": "small",
            "num_complete": 0,
            "availability": 0.998,
            "remaining": 100 * 1024**2,
            **common,
        },
        {
            "name": "Large unavailable",
            "hash": "none",
            "num_complete": 0,
            "availability": 0,
            "remaining": 1024**3,
            **common,
        },
        {
            "name": "Large available",
            "hash": "available",
            "num_complete": 1,
            "availability": 1.5,
            "remaining": 1024**3,
            **common,
        },
    ]

    assert [torrent["hash"] for torrent in torrents_prioritize.sort_media(args, media)] == [
        "small",
        "available",
        "none",
    ]


@pytest.mark.parametrize("torrent_count", [100, 1000])
def test_sort_media_does_not_rank_downloadable_torrents_by_availability(monkeypatch, torrent_count):
    monkeypatch.setattr(torrents_prioritize.regex_sort, "sort_dicts", lambda _args, media, **_kwargs: media)
    common = {
        "progress": 0.0,
        "remaining": 1024**3,
        "num_complete": 0,
        "num_leechs": 0,
        "num_files": 1,
        "tracker": "tracker.example",
        "private": False,
        "download_speed": 0,
        "eta": 8640000,
    }
    media = [
        {
            "name": f"Torrent {index}",
            "hash": str(index),
            "availability": 1 + index / torrent_count,
            **common,
        }
        for index in range(torrent_count)
    ]

    assert [torrent["hash"] for torrent in torrents_prioritize.sort_media(SimpleNamespace(), media)] == [
        str(index) for index in range(torrent_count)
    ]


def test_collect_media_keeps_only_incomplete_library_torrents(monkeypatch):
    incomplete = SimpleNamespace(
        name="Example",
        hash="abc",
        progress=0.5,
        amount_left=1024,
        availability=1.5,
        dlspeed=2048,
        eta=60,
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
            "availability": 1.5,
            "download_speed": 2048,
            "eta": 60,
            "num_complete": 3,
            "num_leechs": 1,
            "num_files": 2,
            "tracker": "tracker.example",
            "private": False,
        }
    ]


def test_collect_media_omits_unknown_eta(monkeypatch):
    incomplete = SimpleNamespace(
        name="Example",
        hash="abc",
        progress=0.5,
        amount_left=1024,
        availability=0,
        dlspeed=0,
        eta=torrents_prioritize.UNKNOWN_ETA_SECONDS,
        num_complete=0,
        num_leechs=0,
        private=False,
        state_enum=SimpleNamespace(is_complete=False),
    )
    client = SimpleNamespace(torrents_info=lambda **_kwargs: [incomplete])
    monkeypatch.setattr(torrents_prioritize.torrents_info, "torrent_files", lambda _torrent: [])
    monkeypatch.setattr(
        torrents_prioritize.torrents_info,
        "qbt_get_tracker",
        lambda _client, _torrent: "tracker.example",
    )

    assert torrents_prioritize.collect_media(client)[0]["eta"] is None
