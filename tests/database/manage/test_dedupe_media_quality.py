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

    lb(["database", "dedupe", "media", "--torrent-quality", "--mark-deleted-only", "--no-confirm", str(database)])

    with sqlite3.connect(database) as connection:
        deleted = dict(connection.execute("SELECT path, time_deleted FROM media").fetchall())
    assert deleted["b/Movie.2020.720p.torrent"] == 0
    assert deleted["a/Movie.2020.1080p.torrent"] > 0


def test_torrent_quality_default_marks_database_without_deleting_files(tmp_path, capsys):
    import sqlite3

    from library.__main__ import library as lb

    keep = tmp_path / "Movie.2020.720p.torrent"
    duplicate = tmp_path / "Movie.2020.1080p.torrent"
    keep.write_bytes(b"keep")
    duplicate.write_bytes(b"duplicate")
    database = tmp_path / "media.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE media (path TEXT, time_deleted INTEGER DEFAULT 0)")
        connection.executemany(
            "INSERT INTO media (path) VALUES (?)",
            [(str(duplicate),), (str(keep),)],
        )
        connection.commit()

    lb(["database", "dedupe", "media", "--torrent-quality", "--no-confirm", str(database)])

    output = capsys.readouterr().out
    assert f"ORIGINAL: {keep}" in output
    assert f"MATCHING: {duplicate}" in output
    assert keep.exists()
    assert duplicate.exists()
    with sqlite3.connect(database) as connection:
        deleted = dict(connection.execute("SELECT path, time_deleted FROM media").fetchall())
    assert deleted[str(keep)] == 0
    assert deleted[str(duplicate)] > 0


def test_torrent_quality_requires_confirmation(tmp_path, monkeypatch):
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

    prompts = []
    monkeypatch.setattr(
        "library.database.manage.dedupe_media.devices.confirm",
        lambda prompt: prompts.append(prompt) or False,
    )

    lb(["database", "dedupe", "media", "--torrent-quality", "--mark-deleted-only", str(database)])

    assert prompts == ["Mark 1 as deleted?"]
    with sqlite3.connect(database) as connection:
        deleted = dict(connection.execute("SELECT path, time_deleted FROM media").fetchall())
    assert deleted["a/Movie.2020.1080p.torrent"] == 0


def test_torrent_quality_no_duplicates_exits_zero(tmp_path, capsys):
    import sqlite3

    from library.__main__ import library as lb

    database = tmp_path / "media.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE media (path TEXT, time_deleted INTEGER)")
        connection.execute("INSERT INTO media (path, time_deleted) VALUES ('a/Only.720p.torrent', 0)")
        connection.commit()

    lb(["database", "dedupe", "media", "--torrent-quality", str(database)])

    assert capsys.readouterr().out == "No duplicates found\n"


def test_torrent_quality_overlapping_clusters_mark_all_non_best_paths(tmp_path, monkeypatch, capsys):
    import sqlite3

    from library.__main__ import library as lb

    paths = {
        "a": "a/Movie.2020.720p.torrent",
        "b": "b/Movie.2020.1080p.torrent",
        "c": "c/Movie.2020.2160p.torrent",
    }
    database = tmp_path / "media.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE media (path TEXT, size INTEGER, time_deleted INTEGER DEFAULT 0)")
        connection.executemany(
            "INSERT INTO media (path, size) VALUES (?, ?)",
            [(paths["a"], 50), (paths["b"], 100), (paths["c"], 200)],
        )
        connection.commit()

    overlapping_duplicates = [
        {"keep_path": paths["a"], "duplicate_path": paths["b"], "duplicate_size": 100},
        {"keep_path": paths["b"], "duplicate_path": paths["c"], "duplicate_size": 200},
    ]
    monkeypatch.setattr(
        dedupe_media_quality,
        "get_torrent_quality_duplicates",
        lambda _args: overlapping_duplicates,
    )

    lb(["database", "dedupe", "media", "--torrent-quality", "--mark-deleted-only", "--no-confirm", str(database)])

    output = capsys.readouterr().out
    assert f"ORIGINAL: {paths['a']}" in output
    assert f"MATCHING: {paths['b']}" in output
    assert f"ORIGINAL: {paths['b']}" in output
    assert f"MATCHING: {paths['c']}" in output
    with sqlite3.connect(database) as connection:
        deleted = dict(connection.execute("SELECT path, time_deleted FROM media").fetchall())
    assert deleted[paths["a"]] == 0
    assert deleted[paths["b"]] > 0
    assert deleted[paths["c"]] > 0


def test_torrent_quality_filter_marks_repeated_duplicate_once():
    from library.database.manage import dedupe_media

    args = SimpleNamespace(
        strategy="torrent_quality",
        dirname=False,
        basename=False,
        min_similarity_ratio=0.9,
    )
    duplicates = [
        {"keep_path": "a/One.720p.torrent", "duplicate_path": "b/One.1080p.torrent", "duplicate_size": 1},
        {"keep_path": "a/One.720p.torrent", "duplicate_path": "b/One.1080p.torrent", "duplicate_size": 2},
        {"keep_path": "b/One.1080p.torrent", "duplicate_path": "c/One.2160p.torrent", "duplicate_size": 3},
    ]

    assert dedupe_media._filter_duplicate_candidates(args, duplicates) == [duplicates[0], duplicates[2]]  # ruff: ignore[private-member-access]
