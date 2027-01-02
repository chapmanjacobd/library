from types import SimpleNamespace

import pytest

from library.torrent import torrents_prioritize


def _sort_hashes(items):
    return [
        torrent["hash"]
        for torrent in torrents_prioritize.sort_media(SimpleNamespace(), [dict(item) for item in items])
    ]


def _advance_downloads(items, active_hashes, hour):
    for index, torrent in enumerate(items):
        if torrent["hash"] in active_hashes:
            speed = 2_000 + (index % 10) * 100
            torrent["download_speed"] = speed
            torrent["remaining"] -= speed * 3_600
            torrent["progress"] = min(0.99, torrent["progress"] + speed / 10**7)
            torrent["eta"] = torrent["remaining"] / speed
        else:
            torrent["download_speed"] = 0
            torrent["eta"] = torrents_prioritize.UNKNOWN_ETA_SECONDS
        torrent["num_complete"] += (hour + index) % 7 == 0
        torrent["num_leechs"] = max(0, torrent["num_leechs"] + ((hour + index) % 5 == 0) - 1)


def _simulate_availability_updates(control, changing_availability):
    previous_control_order = None
    previous_changing_order = None
    control_position_changes = 0
    changing_position_changes = 0
    for hour in range(24):
        control_order = _sort_hashes(control)
        changing_order = _sort_hashes(changing_availability)
        assert changing_order == control_order

        if previous_control_order is not None:
            control_positions = {torrent_hash: index for index, torrent_hash in enumerate(control_order)}
            previous_positions = {
                torrent_hash: index for index, torrent_hash in enumerate(previous_control_order)
            }
            control_position_changes += sum(
                previous_positions[torrent_hash] != control_positions[torrent_hash] for torrent_hash in control_positions
            )
            changing_positions = {torrent_hash: index for index, torrent_hash in enumerate(changing_order)}
            previous_changing_positions = {
                torrent_hash: index for index, torrent_hash in enumerate(previous_changing_order)
            }
            changing_position_changes += sum(
                previous_changing_positions[torrent_hash] != changing_positions[torrent_hash]
                for torrent_hash in changing_positions
            )
        previous_control_order = control_order
        previous_changing_order = changing_order

        active_hashes = set(control_order[:5])
        _advance_downloads(control, active_hashes, hour)
        _advance_downloads(changing_availability, active_hashes, hour)
        for index, torrent in enumerate(changing_availability):
            if index % 2 == 0:
                torrent["availability"] = 0.1 + ((hour * 17 + index * 3) % 80) / 100
            else:
                torrent["availability"] = 1.1 + ((hour * 17 + index * 3) % 80) / 100

    return _sort_hashes(control), control_position_changes, changing_position_changes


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


def test_sort_media_works_when_all_eta_is_none(monkeypatch):
    monkeypatch.setattr(torrents_prioritize.regex_sort, "sort_dicts", lambda _args, media, **_kwargs: media)
    args = SimpleNamespace()
    common = {
        "progress": 0.0,
        "num_leechs": 0,
        "num_files": 1,
        "tracker": "tracker.example",
        "private": False,
        "download_speed": 0,
        "eta": None,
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
def test_sort_media_is_stable_when_availability_changes_within_tier(monkeypatch, torrent_count):
    monkeypatch.setattr(torrents_prioritize.regex_sort, "sort_dicts", lambda _args, media, **_kwargs: media)
    common = {
        "progress": 0.0,
        "remaining": 10**11,
        "download_speed": 0,
        "eta": 8640000,
    }
    media = [
        {
            "name": f"Torrent {index}",
            "hash": str(index),
            "availability": 0.5 if index % 2 == 0 else 1.5,
            "num_complete": index % 12,
            "num_leechs": index % 40,
            "num_files": 1 + index % 80,
            "tracker": f"tracker-{index % 4}",
            "private": index % 10 == 0,
            **common,
        }
        for index in range(torrent_count)
    ]
    control = [dict(item) for item in media]
    changing_availability = [dict(item) for item in media]

    final_order, control_changes, changing_changes = _simulate_availability_updates(control, changing_availability)
    assert changing_changes == control_changes
    improved_availability = [
        {**torrent, "availability": max(torrent["availability"], 1)} for torrent in control
    ]
    improved_order = _sort_hashes(improved_availability)
    final_positions = {torrent_hash: index for index, torrent_hash in enumerate(final_order)}
    improved_positions = {torrent_hash: index for index, torrent_hash in enumerate(improved_order)}
    unavailable_hashes = [torrent["hash"] for torrent in control if float(torrent["availability"]) < 1]
    assert all(improved_positions[torrent_hash] <= final_positions[torrent_hash] for torrent_hash in unavailable_hashes)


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
