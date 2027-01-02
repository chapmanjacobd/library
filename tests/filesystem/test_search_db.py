import pytest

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


def test_search_db_db_flag_uses_sqlite_backend(tmp_path, capsys):
    import sqlite3

    database = tmp_path / "media.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE media (path TEXT)")
        connection.execute("INSERT INTO media VALUES ('/tmp/Example.mkv')")
        connection.commit()

    lb(["database", "search", "--db", str(database), "media", "Example"])

    output = capsys.readouterr().out
    assert "/tmp/Example.mkv" in output
    assert "Generated Query:" not in output


def test_search_db_db_flag_uses_duckdb_backend(tmp_path, capsys):
    database = _make_duckdb(tmp_path)

    lb(["database", "search", "--db", str(database), "media", "Example"])

    output = capsys.readouterr().out
    assert "Generated Query:" in output
    assert "/tmp/Example.mkv" in output
    assert "1 matches" in output


def test_search_db_memory_database_positional_and_db_flag(tmp_path, capsys):
    duckdb = pytest.importorskip("duckdb")
    parquet = tmp_path / "media.parquet"
    with duckdb.connect() as connection:
        connection.execute("COPY (SELECT '/tmp/Example.mkv' AS path) TO ? (FORMAT PARQUET)", [str(parquet)])

    lb(["database", "search", ":memory:", str(parquet), "path", "-s", "Example"])
    assert "/tmp/Example.mkv" in capsys.readouterr().out

    lb(["database", "search", "--db", ":memory:", str(parquet), "path", "-s", "Example"])
    output = capsys.readouterr().out
    assert "/tmp/Example.mkv" in output
    assert "1 matches" in output


@pytest.mark.parametrize("suffix", [".db", ".duckdb"])
@pytest.mark.parametrize("use_db_flag", [False, True])
def test_search_db_missing_database_errors_without_creating_file(tmp_path, caplog, suffix, use_db_flag):
    missing = tmp_path / f"missing{suffix}"
    command = ["database", "search"]
    if use_db_flag:
        command.extend(["--db", str(missing), "media", "missing"])
    else:
        command.extend([str(missing), "media", "missing"])

    with pytest.raises(SystemExit) as excinfo:
        lb(command)

    assert excinfo.value.code == 1
    assert not missing.exists()
    assert "does not exist" in caplog.text


def test_search_db_duckdb_resolves_views_schemas_and_quoted_tables(tmp_path, capsys):
    duckdb = pytest.importorskip("duckdb")
    database = tmp_path / "media.duckdb"
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE TABLE media (path VARCHAR, title VARCHAR)")
        connection.execute("INSERT INTO media VALUES ('/tmp/Example.mkv', 'Example')")
        connection.execute("CREATE VIEW media_view AS SELECT path, title FROM media")
        connection.execute("CREATE SCHEMA analytics")
        connection.execute("CREATE TABLE analytics.events (path VARCHAR, title VARCHAR)")
        connection.execute("INSERT INTO analytics.events VALUES ('/tmp/Event.mkv', 'Event')")
        connection.execute('CREATE TABLE "MixedCase" (path VARCHAR, title VARCHAR)')
        connection.execute('INSERT INTO "MixedCase" VALUES (\'/tmp/Mixed.mkv\', \'Mixed\')')
        connection.execute('CREATE TABLE "Odd Name" (path VARCHAR, title VARCHAR)')
        connection.execute('INSERT INTO "Odd Name" VALUES (\'/tmp/Odd.mkv\', \'Odd\')')

    lb(["database", "search", str(database), "media_view", "Example"])
    output = capsys.readouterr().out
    assert "/tmp/Example.mkv" in output
    assert "1 matches" in output

    lb(["database", "search", str(database), "analytics.events", "Event"])
    output = capsys.readouterr().out
    assert "/tmp/Event.mkv" in output
    assert "1 matches" in output

    lb(["database", "search", str(database), "MixedCase", "Mixed"])
    output = capsys.readouterr().out
    assert "/tmp/Mixed.mkv" in output
    assert "1 matches" in output

    lb(["database", "search", str(database), '"Odd Name"', "Odd"])
    output = capsys.readouterr().out
    assert "/tmp/Odd.mkv" in output
    assert "1 matches" in output


def test_search_db_duckdb_resolves_temp_table():
    from types import SimpleNamespace

    pytest.importorskip("duckdb")
    from library.filesystem import search_db

    db = search_db.duck_utils.connect(":memory:")
    try:
        db.execute("CREATE TEMP TABLE temp_media (path VARCHAR, title VARCHAR)")
        args = SimpleNamespace(
            use_duckdb=True,
            db=db,
            search_table="temp_media",
            database=":memory:",
        )
        relation, columns = search_db._resolve_table(args)  # ruff: ignore[private-member-access]
        assert relation == '"temp_media"'
        assert columns == ["path", "title"]
    finally:
        db.close()


def test_search_db_preserves_spaces_in_search_terms_sqlite(tmp_path, capsys):
    import sqlite3

    database = tmp_path / "media.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE media (path TEXT)")
        connection.executemany(
            "INSERT INTO media VALUES (?)",
            [("/library/toy story.mkv",), ("/library/toy/story.mkv",)],
        )
        connection.commit()

    lb(["database", "search", str(database), "media", "toy story"])

    output = capsys.readouterr().out
    assert "/library/toy story.mkv" in output
    assert "/library/toy/story.mkv" not in output


def test_search_db_preserves_spaces_in_search_terms_duckdb(tmp_path, capsys):
    duckdb = pytest.importorskip("duckdb")
    database = tmp_path / "media.duckdb"
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE TABLE media (path VARCHAR)")
        connection.execute("INSERT INTO media VALUES ('/library/toy story.mkv'), ('/library/toy/story.mkv')")

    lb(["database", "search", str(database), "media", "toy story"])

    output = capsys.readouterr().out
    assert "/library/toy story.mkv" in output
    assert "/library/toy/story.mkv" not in output
    assert "1 matches" in output


def test_search_db_does_not_resolve_existing_path_terms(tmp_path, capsys):
    import sqlite3

    real_file = tmp_path / "real.txt"
    real_file.write_text("content")
    link = tmp_path / "link.txt"
    link.symlink_to(real_file)

    database = tmp_path / "media.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE media (path TEXT)")
        connection.execute("INSERT INTO media VALUES (?)", (str(link),))
        connection.commit()

    lb(["database", "search", str(database), "media", str(link)])

    output = capsys.readouterr().out
    assert str(link) in output


def test_search_db_generated_query_prints_rendered_terms(tmp_path, capsys):
    database = _make_duckdb(tmp_path)

    lb(["database", "search", str(database), "media", "Example"])

    output = capsys.readouterr().out
    generated = next(line for line in output.splitlines() if line.startswith("Generated Query:"))
    assert "Example" in generated
    assert ":S_" not in generated


def test_search_db_generated_query_escapes_quote_literals(tmp_path, capsys):
    duckdb = pytest.importorskip("duckdb")
    database = tmp_path / "media.duckdb"
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE TABLE media (path VARCHAR, title VARCHAR)")
        connection.execute("INSERT INTO media VALUES ('/tmp/O''Reilly.mkv', 'O''Reilly')")

    lb(["database", "search", str(database), "media", "O'Reilly"])

    output = capsys.readouterr().out
    generated = next(line for line in output.splitlines() if line.startswith("Generated Query:"))
    assert "%O''Reilly%" in generated
    assert "/tmp/O'Reilly.mkv" in output
    assert "1 matches" in output
