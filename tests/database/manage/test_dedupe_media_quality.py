from types import SimpleNamespace

import pytest

from library.database.manage import dedupe_media_quality


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("Movie.720p.torrent", 2),
        ("Movie.1080p.torrent", 5),
        ("Movie.Unknown.torrent", len(dedupe_media_quality.QUALITIES)),
    ],
)
def test_prioritize_resolution_uses_quality_order(path, expected):
    assert dedupe_media_quality.prioritize_resolution(path) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Show.S01E02", "S1E2"),
        ("Show.2020.S01E02", "YNOYEAR.A2020.S1E2"),
        ("Show.2020.Part2", "YNOYEAR.A2020.Part2"),
        ("Show.Episode3", "Ep3"),
        ("Nothing", None),
    ],
)
def test_seep_parses_episode_markers(name, expected):
    assert dedupe_media_quality.seep(name) == expected


def test_cluster_paths_groups_exact_base_names():
    paths = [
        "a/Movie.2020.1080p.torrent",
        "b/Movie.2020.720p.torrent",
        "c/Other.1080p.torrent",
    ]

    assert dedupe_media_quality.cluster_paths(SimpleNamespace(similar=None), paths) == [
        ["a/Movie.2020.1080p.torrent", "b/Movie.2020.720p.torrent"]
    ]


def test_get_torrent_quality_duplicates_keeps_best_resolution():
    rows = [
        {"path": "a/Movie.2020.1080p.torrent", "size": 100},
        {"path": "b/Movie.2020.720p.torrent", "size": 50},
    ]
    args = SimpleNamespace(
        similar=None,
        db=SimpleNamespace(query=lambda _sql: rows),
    )

    assert dedupe_media_quality.get_torrent_quality_duplicates(args) == [
        {
            "keep_path": "b/Movie.2020.720p.torrent",
            "duplicate_path": "a/Movie.2020.1080p.torrent",
            "duplicate_size": 100,
        }
    ]


def test_torrent_quality_command_marks_duplicate_rows_deleted_only(tmp_path):
    import sqlite3

    from library.__main__ import library as lb

    database = tmp_path / "media.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE media (path TEXT, size INTEGER, time_deleted INTEGER DEFAULT 0)")
        connection.executemany(
            "INSERT INTO media (path, size) VALUES (?, ?)",
            [("a/Movie.2020.1080p.torrent", 100), ("b/Movie.2020.720p.torrent", 50)],
        )
        connection.commit()

    lb(["database", "dedupe", "media", "--torrent-quality", "--mark-deleted-only", str(database)])

    with sqlite3.connect(database) as connection:
        deleted = dict(connection.execute("SELECT path, time_deleted FROM media").fetchall())
    assert deleted["b/Movie.2020.720p.torrent"] == 0
    assert deleted["a/Movie.2020.1080p.torrent"] > 0
