import json
import logging
import sqlite3
import struct
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlite_utils import Database

from library.utils import consts, db_utils, sql_utils


def _connect_args(database):
    return SimpleNamespace(database=str(database), verbose=0)


def _create_db(path):
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE media (id INTEGER PRIMARY KEY, value TEXT)")
        conn.executemany("INSERT INTO media (value) VALUES (?)", [(f"row{i}",) for i in range(1000)])
    return path


def _page_count(path):
    with open(path, "rb") as f:
        header = f.read(100)
    return struct.unpack(">I", header[28:32])[0], struct.unpack(">H", header[16:18])[0]


def test_connect_valid_database(tmp_path):
    db_path = _create_db(tmp_path / "valid.db")

    db = db_utils.connect(_connect_args(db_path))

    assert db["media"].count == 1000
    db.conn.close()


@pytest.mark.parametrize(
    ("mutation", "expected_message"),
    [
        ("truncated", "truncated"),
        ("not_a_database", "corrupt"),
    ],
)
def test_connect_corrupt_database(tmp_path, caplog, mutation, expected_message):
    db_path = _create_db(tmp_path / "corrupt.db")

    if mutation == "truncated":
        page_count, page_size = _page_count(db_path)
        assert page_count > 2
        with open(db_path, "r+b") as f:
            f.truncate(page_size * 2)
    else:
        db_path.write_bytes(json.dumps({"not": "sqlite"}).encode())

    with pytest.raises(SystemExit) as excinfo:
        db_utils.connect(_connect_args(db_path))

    assert excinfo.value.code == 1
    assert str(db_path) in caplog.text
    assert expected_message in caplog.text
    assert ".recover" in caplog.text


def test_includes():
    with patch.object(consts, "random_string", return_value=""):
        search_sql, search_bindings = sql_utils.construct_search_bindings(
            include=["test"],
            exclude=[],
            columns=["col1", "col2"],
        )

    assert "col1 LIKE :S_include0 OR col2 LIKE :S_include0" in search_sql[0]
    assert search_bindings["S_include0"] == "%test%"


def test_exact_match():
    with patch.object(consts, "random_string", return_value=""):
        search_sql, search_bindings = sql_utils.construct_search_bindings(
            include=["test"], exclude=[], columns=["col1"], exact=True
        )

    assert "col1 LIKE :S_include0" in search_sql[0]
    assert search_bindings["S_include0"] == "test"


def test_excludes():
    with patch.object(consts, "random_string", return_value=""):
        search_sql, search_bindings = sql_utils.construct_search_bindings(
            include=[],
            exclude=["test"],
            columns=["col1", "col2"],
        )

    assert "AND (COALESCE(col1,'') NOT LIKE :S_exclude0 AND COALESCE(col2,'') NOT LIKE :S_exclude0)" in search_sql[0]
    assert search_bindings["S_exclude0"] == "%test%"


def test_exact_exclude():
    with patch.object(consts, "random_string", return_value=""):
        search_sql, search_bindings = sql_utils.construct_search_bindings(
            include=[], exclude=["test"], columns=["col1"], exact=True
        )

    assert "AND (COALESCE(col1,'') NOT LIKE :S_exclude0)" in search_sql[0]
    assert search_bindings["S_exclude0"] == "test"


class TestMostSimilarSchema(unittest.TestCase):
    def test_exact_match(self):
        existing_tables = {
            "table1": {"id": "INT", "name": "VARCHAR", "age": "INT"},
            "table2": {"id": "INT", "email": "VARCHAR", "phone": "VARCHAR"},
        }
        keys = ["id", "name", "age"]
        result = db_utils.most_similar_schema(keys, existing_tables)
        assert result == "table1"

    def test_partial_match(self):
        existing_tables = {
            "table1": {"id": "INT", "name": "VARCHAR", "age": "INT"},
            "table2": {"id": "INT", "email": "VARCHAR", "phone": "VARCHAR"},
        }
        keys = ["id", "name", "address", "age"]
        result = db_utils.most_similar_schema(keys, existing_tables)
        assert result == "table1"

    def test_no_match(self):
        existing_tables = {
            "table1": {"id": "INT", "name": "VARCHAR", "age": "INT"},
            "table2": {"id": "INT", "email": "VARCHAR", "phone": "VARCHAR"},
        }
        keys = ["salary", "position", "department"]
        result = db_utils.most_similar_schema(keys, existing_tables)
        assert result is None

    def test_empty_input(self):
        existing_tables = {
            "table1": {"id": "INT", "name": "VARCHAR", "age": "INT"},
            "table2": {"id": "INT", "email": "VARCHAR", "phone": "VARCHAR"},
        }
        keys = []
        result = db_utils.most_similar_schema(keys, existing_tables)
        assert result is None


def _media_db(path):
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE media (
                id INTEGER PRIMARY KEY,
                path TEXT,
                size INTEGER,
                duration INTEGER,
                time_deleted INTEGER,
                type TEXT,
                orientation TEXT
            )
            """
        )
        connection.executemany(
            "INSERT INTO media (id, path, size, duration, time_deleted, type, orientation) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (i, f"/media/{i}.txt", i, i, 123 if i % 3 == 0 else 0, "text/plain", "landscape")
                for i in range(1000)
            ],
        )
        connection.execute(
            "INSERT INTO media (id, path, size, duration, time_deleted, type, orientation) "
            "VALUES (9999, '/media/deleted.txt', 99999, 1, 123, 'text/plain', 'landscape')"
        )
        connection.execute("CREATE INDEX idx_media_id ON media(id)")
        connection.execute("CREATE INDEX idx_media_type ON media(type)")
        connection.execute("CREATE INDEX idx_media_orientation ON media(orientation)")
    return Database(path)


def test_tune_table_indexes_logs_active_index_only_when_missing(tmp_path, caplog):
    db = _media_db(tmp_path / "media.db")
    caplog.set_level(logging.INFO, logger="library")
    message = "Creating partial index: idx_media_active_size"

    db_utils.tune_table_indexes(db, "media")
    assert message in caplog.text

    caplog.clear()
    db_utils.tune_table_indexes(db, "media")
    assert message not in caplog.text


def test_optimize_adds_active_cover_index_and_drops_weak_media_indexes(tmp_path):
    db = _media_db(tmp_path / "media.db")
    args = SimpleNamespace(db=db, database=str(tmp_path / "media.db"), force=True, fts=False)

    db_utils.optimize(args)

    indexes = {row[1] for row in db.execute("PRAGMA index_list(media)")}
    assert "idx_media_active_size" in indexes
    assert {"idx_media_id", "idx_media_type", "idx_media_orientation"}.isdisjoint(indexes)

    query = (
        "SELECT path FROM media WHERE COALESCE(time_deleted, 0) = 0 "
        "ORDER BY size DESC LIMIT 10"
    )
    paths = [row[0] for row in db.execute(query)]
    assert len(paths) == 10
    assert "/media/deleted.txt" not in paths
    assert paths[0] == "/media/998.txt"


def test_connect_sets_write_concurrency_pragmas(tmp_path):
    db_path = _create_db(tmp_path / "pragmas.db")

    db = db_utils.connect(_connect_args(db_path))
    try:
        assert db.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30_000
        assert db.conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
    finally:
        db.conn.close()


def test_write_transaction_begins_immediately(tmp_path):
    db_path = _create_db(tmp_path / "immediate.db")
    db = db_utils.connect(_connect_args(db_path))
    statements = []
    db.conn.set_trace_callback(statements.append)
    try:
        with db_utils.write_transaction(db):
            db.conn.execute("UPDATE media SET value = 'updated' WHERE id = 1")
    finally:
        db.conn.close()

    assert any(statement.strip().upper().startswith("BEGIN IMMEDIATE") for statement in statements)


def test_write_transaction_waits_instead_of_failing_on_concurrent_write(tmp_path):
    db_path = _create_db(tmp_path / "concurrent.db")
    first_ready = threading.Event()
    second_selected = threading.Event()
    errors = []

    def first_writer():
        db = db_utils.connect(_connect_args(db_path))
        try:
            with db_utils.write_transaction(db):
                first_ready.set()
                # A deferred transaction lets the second writer read this row
                # before the commit below and then fails its own update.
                second_selected.wait(0.5)
                db.conn.execute("UPDATE media SET value = 'first' WHERE id = 1")
        except Exception as exc:  # surfaced by the assertion below
            errors.append(exc)
        finally:
            db.conn.close()

    def second_writer():
        db = db_utils.connect(_connect_args(db_path))
        try:
            first_ready.wait(5)
            with db_utils.write_transaction(db):
                db.conn.execute("SELECT value FROM media WHERE id = 1").fetchone()
                second_selected.set()
                db.conn.execute("UPDATE media SET value = 'second' WHERE id = 2")
        except Exception as exc:  # surfaced by the assertion below
            errors.append(exc)
        finally:
            db.conn.close()

    threads = [threading.Thread(target=first_writer), threading.Thread(target=second_writer)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    db = db_utils.connect(_connect_args(db_path))
    try:
        assert errors == []
        assert not any(thread.is_alive() for thread in threads)
        values = dict(db.conn.execute("SELECT id, value FROM media WHERE id IN (1, 2)"))
        assert values == {1: "first", 2: "second"}
    finally:
        db.conn.close()


def test_use_duckdb_attach_only_for_large_stats_databases(tmp_path, monkeypatch):
    large = tmp_path / "large.db"
    with open(large, "wb") as f:
        f.truncate(600 * 1024 * 1024)
    small = tmp_path / "small.db"
    small.write_bytes(b"x")
    monkeypatch.setattr(db_utils.duck_utils, "is_available", lambda: True)
    monkeypatch.delenv("LIBRARY_DUCKDB_ATTACH", raising=False)

    assert db_utils.use_duckdb_attach(SimpleNamespace(action="stats", database=str(large)))
    assert not db_utils.use_duckdb_attach(SimpleNamespace(action="stats", database=str(small)))
    assert not db_utils.use_duckdb_attach(SimpleNamespace(action="play", database=str(large)))
    assert not db_utils.use_duckdb_attach(SimpleNamespace(action="stats", database=str(large)), allow=False)

    monkeypatch.setenv("LIBRARY_DUCKDB_ATTACH", "off")
    assert not db_utils.use_duckdb_attach(SimpleNamespace(action="stats", database=str(large)))

    monkeypatch.setenv("LIBRARY_DUCKDB_ATTACH", "on")
    assert db_utils.use_duckdb_attach(SimpleNamespace(action="stats", database=str(small)))
    assert db_utils.use_duckdb_attach(SimpleNamespace(action="stats", database=str(large)), allow=False)


def test_use_duckdb_attach_requires_duckdb(tmp_path, monkeypatch):
    database = tmp_path / "large.db"
    with open(database, "wb") as f:
        f.truncate(600 * 1024 * 1024)
    monkeypatch.setattr(db_utils.duck_utils, "is_available", lambda: False)
    monkeypatch.delenv("LIBRARY_DUCKDB_ATTACH", raising=False)

    assert not db_utils.use_duckdb_attach(SimpleNamespace(action="stats", database=str(database)))


def test_connect_missing_duckdb_errors_without_creating_file(tmp_path, caplog):
    pytest.importorskip("duckdb")
    missing = tmp_path / "missing.duckdb"

    with pytest.raises(SystemExit) as excinfo:
        db_utils.connect(_connect_args(missing))

    assert excinfo.value.code == 1
    assert not missing.exists()
    assert "does not exist" in caplog.text


def test_connect_create_duckdb_creates_file(tmp_path):
    pytest.importorskip("duckdb")
    database = tmp_path / "created.duckdb"

    db = db_utils.connect(_connect_args(database), create=True)
    try:
        db.execute("CREATE TABLE media (path VARCHAR)")
        assert database.exists()
    finally:
        db.close()
