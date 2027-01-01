from library.__main__ import library as lb
from tests.utils import v_db


def test_search_db(capsys):
    lb(["sdb", v_db, "media", "test.gif"])
    captured = capsys.readouterr().out
    assert "image/gif" in captured.replace("\n", "")
    assert len(captured) > 150


def test_search_db_reads_duckdb(tmp_path, capsys):
    duckdb = __import__("pytest").importorskip("duckdb")
    database = tmp_path / "media.duckdb"
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE TABLE media (path VARCHAR, title VARCHAR)")
        connection.execute("INSERT INTO media VALUES ('/tmp/Example.mkv', 'Example'), ('/tmp/Other.mkv', 'Other')")

    lb(["database", "search", str(database), "media", "Example"])

    output = capsys.readouterr().out
    assert "/tmp/Example.mkv" in output
    assert "/tmp/Other.mkv" not in output


def _make_duckdb(tmp_path, name="media.duckdb"):
    duckdb = __import__("pytest").importorskip("duckdb")
    database = tmp_path / name
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE TABLE media (id INTEGER, path VARCHAR, title VARCHAR)")
        connection.execute(
            "INSERT INTO media VALUES (1, '/tmp/Example.mkv', 'Example'), "
            "(2, '/tmp/Other.mkv', 'Other'), (3, '/tmp/Another.mkv', 'Third')"
        )
    return database


def test_search_db_duckdb_handles_numeric_columns(tmp_path, capsys):
    from library.__main__ import library as lb

    database = _make_duckdb(tmp_path)

    lb(["database", "search", str(database), "media", "Example"])

    output = capsys.readouterr().out
    assert "Generated Query:" in output
    assert "/tmp/Example.mkv" in output
    assert "1 matches" in output


def test_search_db_duckdb_supports_legacy_columns_positional(tmp_path, capsys):
    from library.__main__ import library as lb

    database = _make_duckdb(tmp_path)

    lb(["database", "search", str(database), "media", "title", "-s", "/tmp/Other.mkv"])

    output = capsys.readouterr().out
    assert "0 matches" in output


def test_search_db_duckdb_or_matches_multiple_include_terms(tmp_path, capsys):
    from library.__main__ import library as lb

    database = _make_duckdb(tmp_path)

    lb(["database", "search", str(database), "media", "-s", "Example", "Third"])

    output = capsys.readouterr().out
    assert "/tmp/Example.mkv" in output
    assert "/tmp/Another.mkv" in output
    assert "2 matches" in output


def test_search_db_duckdb_allows_exclude_only_and_limit(tmp_path, capsys):
    from library.__main__ import library as lb

    database = _make_duckdb(tmp_path)

    lb(["database", "search", str(database), "media", "-E", "Other", "--limit", "1"])

    output = capsys.readouterr().out
    assert "1 matches" in output
    assert "/tmp/Other.mkv" not in output


def test_search_db_detects_non_duckdb_suffix_and_parquet(tmp_path, capsys):
    duckdb = __import__("pytest").importorskip("duckdb")
    from library.__main__ import library as lb

    database = _make_duckdb(tmp_path, "media.custom")
    lb(["database", "search", str(database), "media", "Example"])
    assert "/tmp/Example.mkv" in capsys.readouterr().out

    parquet = tmp_path / "media.parquet"
    with duckdb.connect() as connection:
        connection.execute("COPY (SELECT 1 AS id, '/tmp/Example.mkv' AS path) TO ? (FORMAT PARQUET)", [str(parquet)])

    lb(["database", "search", ":memory:", str(parquet), "path", "-s", "Example"])
    output = capsys.readouterr().out
    assert "/tmp/Example.mkv" in output
    assert "1 matches" in output


def test_search_db_can_delete_rows_in_duckdb(tmp_path, capsys):
    duckdb = __import__("pytest").importorskip("duckdb")
    from library.__main__ import library as lb

    database = _make_duckdb(tmp_path)
    lb(["database", "search", str(database), "media", "Example", "--delete-rows"])

    assert "Deleted 1 rows" in capsys.readouterr().out
    with duckdb.connect(str(database)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM media").fetchone()[0] == 2


def test_search_db_sqlite_honors_limit(tmp_path, capsys):
    import sqlite3

    from library.__main__ import library as lb

    database = tmp_path / "media.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE media (path TEXT)")
        connection.executemany("INSERT INTO media VALUES (?)", [("/tmp/Example1.mkv",), ("/tmp/Example2.mkv",)])
        connection.commit()

    lb(["database", "search", str(database), "media", "Example", "--limit", "1"])

    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
