import sqlite3

import pytest

from library.database.manage.stats_words import word_stats


def test_word_stats_aggregates_unique_path_words_and_ignores_deleted(tmp_path):
    database = tmp_path / "media.db"
    conn = sqlite3.connect(database)
    conn.execute("CREATE TABLE media (path TEXT, size INTEGER, time_deleted INTEGER)")
    conn.executemany(
        "INSERT INTO media VALUES (?, ?, ?)",
        [
            ("/library/Science/Fiction/book.mkv", 100, 0),
            ("/library/Science/Fiction/book.mkv", 100, 0),  # same path in another playlist
            ("/library/Science/fiction/film.mkv", 300, 0),
            ("/library/Science/deleted.mkv", 900, 123),
        ],
    )
    conn.commit()
    conn.close()

    assert {row["name"]: row for row in word_stats(str(database))} == {
        "book": {"name": "book", "total": "100Bytes", "median": "100Bytes", "count": 1},
        "film": {"name": "film", "total": "300Bytes", "median": "300Bytes", "count": 1},
        "Fiction": {"name": "Fiction", "total": "100Bytes", "median": "100Bytes", "count": 1},
        "fiction": {"name": "fiction", "total": "300Bytes", "median": "300Bytes", "count": 1},
        "Science": {"name": "Science", "total": "400Bytes", "median": "200Bytes", "count": 2},
        "library": {"name": "library", "total": "400Bytes", "median": "200Bytes", "count": 2},
        "mkv": {"name": "mkv", "total": "400Bytes", "median": "200Bytes", "count": 2},
    }


def test_word_stats_can_include_duplicate_rows(tmp_path):
    database = tmp_path / "media.db"
    conn = sqlite3.connect(database)
    conn.execute("CREATE TABLE media (path TEXT, size INTEGER, time_deleted INTEGER)")
    conn.executemany(
        "INSERT INTO media VALUES (?, ?, ?)",
        [
            ("/library/Science/Fiction/book.mkv", 100, 0),
            ("/library/Science/Fiction/book.mkv", 100, 0),
        ],
    )
    conn.commit()
    conn.close()

    rows = {row["name"]: row for row in word_stats(str(database), all_rows=True)}

    assert rows["book"] == {"name": "book", "total": "200Bytes", "median": "100Bytes", "count": 2}


def test_word_stats_reads_duckdb(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    database = tmp_path / "media.duckdb"
    connection = duckdb.connect(str(database))
    connection.execute("CREATE TABLE media (path VARCHAR, size BIGINT, time_deleted BIGINT)")
    connection.executemany(
        "INSERT INTO media VALUES (?, ?, ?)",
        [
            ("/library/Science/Fiction/book.mkv", 100, 0),
            ("/library/Science/fiction/film.mkv", 300, 0),
            ("/library/Science/deleted.mkv", 900, 123),
        ],
    )
    connection.close()

    assert {row["name"]: row for row in word_stats(str(database))} == {
        "book": {"name": "book", "total": "100Bytes", "median": "100Bytes", "count": 1},
        "film": {"name": "film", "total": "300Bytes", "median": "300Bytes", "count": 1},
        "Fiction": {"name": "Fiction", "total": "100Bytes", "median": "100Bytes", "count": 1},
        "fiction": {"name": "fiction", "total": "300Bytes", "median": "300Bytes", "count": 1},
        "Science": {"name": "Science", "total": "400Bytes", "median": "200Bytes", "count": 2},
        "library": {"name": "library", "total": "400Bytes", "median": "200Bytes", "count": 2},
        "mkv": {"name": "mkv", "total": "400Bytes", "median": "200Bytes", "count": 2},
    }


def test_stats_words_missing_table_prints_error_and_exits_nonzero(tmp_path, capsys):
    from library.__main__ import library as lb

    database = tmp_path / "media.db"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE media (path TEXT, size INTEGER)")
    connection.commit()
    connection.close()

    with pytest.raises(SystemExit) as excinfo:
        lb(["database", "stats", "words", str(database), "missing"])

    assert excinfo.value.code == 1
    output = capsys.readouterr().out
    assert output.startswith("Error:")
    assert "missing" in output


def test_stats_words_missing_duckdb_table_prints_error_and_exits_nonzero(tmp_path, capsys):
    from library.__main__ import library as lb

    duckdb = pytest.importorskip("duckdb")
    database = tmp_path / "media.duckdb"
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE TABLE media (path VARCHAR, size BIGINT)")

    with pytest.raises(SystemExit) as excinfo:
        lb(["database", "stats", "words", str(database), "missing"])

    assert excinfo.value.code == 1
    output = capsys.readouterr().out
    assert output.startswith("Error:")
    assert "missing" in output
