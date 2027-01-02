import json

import pytest

from library.__main__ import library as lb


def test_convert_db_copies_media_and_playlists(tmp_path):
    duckdb = pytest.importorskip("duckdb")

    media = tmp_path / "media"
    media.mkdir()
    first = media / "first.txt"
    second = media / "second.txt"
    first.write_text("first")
    second.write_text("second")

    source = tmp_path / "library.sqlite.db"
    lb(["fsadd", "--fs", str(source), str(media)])
    target = source.with_suffix(".duckdb")

    lb(["database", "convert", str(source)])

    assert source.is_file()
    assert target.is_file()

    with duckdb.connect(str(target), read_only=True) as connection:
        media_paths = [row[0] for row in connection.execute("SELECT path FROM media ORDER BY path").fetchall()]
        playlists = connection.execute("SELECT path, extractor_config FROM playlists").fetchall()

    assert media_paths == [str(first), str(second)]
    assert len(playlists) == 1
    assert playlists[0][0] == str(media)
    assert json.loads(playlists[0][1])["profiles"] == ["filesystem"]


def test_convert_db_copies_views_and_formerly_skipped_tables(tmp_path):
    import sqlite3

    duckdb = pytest.importorskip("duckdb")

    source = tmp_path / "source.db"
    with sqlite3.connect(source) as connection:
        connection.execute("CREATE TABLE media (id INTEGER PRIMARY KEY, path TEXT)")
        connection.execute("INSERT INTO media VALUES (1, '/m/a.mkv')")
        connection.execute("CREATE TABLE folder_stats (path TEXT, size INTEGER)")
        connection.execute("INSERT INTO folder_stats VALUES ('/m', 10)")
        connection.execute("CREATE TABLE folder_stats_meta (key TEXT, value TEXT)")
        connection.execute("INSERT INTO folder_stats_meta VALUES ('version', '1')")
        connection.execute("CREATE TABLE media_fts (path TEXT)")
        connection.execute("INSERT INTO media_fts VALUES ('/m/a.mkv')")
        connection.execute("CREATE TABLE media_fts_data (id INTEGER, block BLOB)")
        connection.execute("INSERT INTO media_fts_data VALUES (1, x'0102')")
        connection.execute("CREATE VIEW media_view AS SELECT path FROM media WHERE path LIKE '%a.mkv'")
        connection.commit()

    lb(["database", "convert", str(source)])

    target = source.with_suffix(".duckdb")
    with duckdb.connect(str(target), read_only=True) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'main' AND table_type = 'BASE TABLE'"
            ).fetchall()
        }
        views = {
            row[0]
            for row in connection.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main' AND table_type = 'VIEW'"
            ).fetchall()
        }
        view_rows = connection.execute("SELECT path FROM media_view").fetchall()
        folder_rows = connection.execute("SELECT path, size FROM folder_stats").fetchall()
        meta_rows = connection.execute("SELECT key, value FROM folder_stats_meta").fetchall()
        fts_rows = connection.execute("SELECT path FROM media_fts").fetchall()

    assert {"media", "folder_stats", "folder_stats_meta", "media_fts", "media_fts_data"}.issubset(tables)
    assert "media_view" in views
    assert view_rows == [("/m/a.mkv",)]
    assert folder_rows == [("/m", "10")]
    assert meta_rows == [("version", "1")]
    assert fts_rows == [("/m/a.mkv",)]


def test_convert_db_preserves_tables_with_virtual_fts(tmp_path):
    import sqlite3

    duckdb = pytest.importorskip("duckdb")

    source = tmp_path / "fts.db"
    with sqlite3.connect(source) as connection:
        connection.execute("CREATE TABLE media (id INTEGER PRIMARY KEY, path TEXT)")
        connection.execute("INSERT INTO media VALUES (1, '/m/a.mkv')")
        connection.execute("CREATE VIRTUAL TABLE media_fts USING fts5(path, content='media', content_rowid='id')")
        connection.commit()

    lb(["database", "convert", str(source)])

    with duckdb.connect(str(source.with_suffix(".duckdb")), read_only=True) as connection:
        assert connection.execute("SELECT path FROM media").fetchall() == [("/m/a.mkv",)]
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
    assert "media" in tables
    assert "media_fts" in tables


def _make_dynamic_typed_db(path):
    import sqlite3

    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE values_table (id INTEGER PRIMARY KEY, val INTEGER)")
        connection.execute("INSERT INTO values_table VALUES (1, 42)")
        connection.execute("INSERT INTO values_table VALUES (2, 'abc')")
        connection.commit()
    return path


def test_convert_db_default_preserves_dynamic_values_as_varchar(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    source = _make_dynamic_typed_db(tmp_path / "source.db")
    target = tmp_path / "default.duckdb"

    lb(["database", "convert", str(source), "--output", str(target)])

    with duckdb.connect(str(target), read_only=True) as connection:
        column_type = connection.execute(
            "SELECT data_type FROM duckdb_columns() WHERE table_name = 'values_table' AND column_name = 'val'"
        ).fetchone()[0]
        rows = connection.execute("SELECT id, val FROM values_table ORDER BY id").fetchall()

    assert column_type == "VARCHAR"
    assert rows == [("1", "42"), ("2", "abc")]


def test_convert_db_strict_casts_declared_types_and_nulls_invalid_values(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    source = _make_dynamic_typed_db(tmp_path / "source.db")
    target = tmp_path / "strict.duckdb"

    lb(["database", "convert", str(source), "--output", str(target), "--strict"])

    with duckdb.connect(str(target), read_only=True) as connection:
        column_types = dict(
            connection.execute(
                "SELECT column_name, data_type FROM duckdb_columns() WHERE table_name = 'values_table'"
            ).fetchall()
        )
        rows = connection.execute("SELECT id, val FROM values_table ORDER BY id").fetchall()

    assert column_types["id"] == "BIGINT"
    assert column_types["val"] == "BIGINT"
    assert rows == [(1, 42), (2, None)]


def test_convert_db_preserves_column_defaults_and_explicit_indexes(tmp_path):
    import sqlite3

    duckdb = pytest.importorskip("duckdb")
    source = tmp_path / "source.db"
    with sqlite3.connect(source) as connection:
        connection.execute("CREATE TABLE media (id INTEGER PRIMARY KEY, path TEXT, quality TEXT DEFAULT '5')")
        connection.execute("CREATE INDEX idx_media_quality ON media(quality)")
        connection.execute("CREATE UNIQUE INDEX idx_media_quality_id ON media(quality, id)")
        connection.execute("INSERT INTO media(path) VALUES ('/m/a.mkv')")
        connection.commit()

    lb(["database", "convert", str(source)])
    target = source.with_suffix(".duckdb")
    with duckdb.connect(str(target)) as connection:
        default = connection.execute(
            "SELECT column_default FROM duckdb_columns() WHERE table_name = 'media' AND column_name = 'quality'"
        ).fetchone()[0]
        indexes = {
            row[0]
            for row in connection.execute(
                "SELECT index_name FROM duckdb_indexes() WHERE table_name = 'media'"
            ).fetchall()
        }
        connection.execute("INSERT INTO media(id, path) VALUES (2, '/m/b.mkv')")
        rows = connection.execute("SELECT path, quality FROM media ORDER BY id").fetchall()

    assert default == "'5'"
    assert {"idx_media_quality", "idx_media_quality_id"}.issubset(indexes)
    assert rows == [("/m/a.mkv", "5"), ("/m/b.mkv", "5")]
