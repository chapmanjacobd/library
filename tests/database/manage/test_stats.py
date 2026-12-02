import sqlite3
import sys
from pathlib import Path
from unittest import mock

import pytest

from library.__main__ import library as lb
from library.database.manage import stats
from library.utils import db_utils, duck_utils
from tests.utils import v_db


def test_stats(capsys):
    lb(["history-add", v_db, str(Path("tests/data/test.gif"))])
    lb(["stats", v_db])
    captured = capsys.readouterr().out
    assert "total_size" in captured.replace("\n", "")
    assert len(captured) > 100


def test_deleted_stats_include_deleted_media_by_default():
    with mock.patch.object(sys, "argv", ["stats", v_db, "time_deleted"]):
        args = stats.parse_args()

    assert args.hide_deleted is False
    assert not any("COALESCE(m.time_deleted,0) = 0" in condition for condition in args.filter_sql)


def test_stats_reads_duckdb(tmp_path, capsys):
    duckdb = pytest.importorskip("duckdb")
    database = tmp_path / "stats.duckdb"
    connection = duckdb.connect(str(database))
    connection.execute(
        "CREATE TABLE media (id BIGINT, path VARCHAR, size BIGINT, time_deleted BIGINT, time_modified BIGINT)"
    )
    connection.executemany(
        "INSERT INTO media VALUES (?, ?, ?, ?, ?)",
        [
            (1, "/a.mkv", 10, 0, 1609459200),
            (2, "/b.mkv", 20, 0, 1609459200),
            (3, "/c.mkv", 30, 0, 1640995200),
        ],
    )
    connection.close()

    lb(["database", "stats", str(database), "time_modified", "-f", "year"])

    output = capsys.readouterr().out
    assert "Time_Modified media:" in output
    assert "2021" in output
    assert "2022" in output


def _stats_db(tmp_path):
    database = tmp_path / "media.db"
    connection = sqlite3.connect(database)
    connection.execute(
        "CREATE TABLE media (id INTEGER PRIMARY KEY, path TEXT, size INTEGER, time_deleted INTEGER, time_modified INTEGER)"
    )
    connection.executemany(
        "INSERT INTO media VALUES (?, ?, ?, ?, ?)",
        [
            (1, "/a.mkv", 10, 0, 1609459200),
            (2, "/b.mkv", 20, 0, 1609459200),
            (3, "/c.mkv", 30, 0, 1640995200),
        ],
    )
    connection.execute(
        "CREATE TABLE history (id INTEGER PRIMARY KEY AUTOINCREMENT, media_id INTEGER, time_played INTEGER, playhead INTEGER, done INTEGER)"
    )
    connection.execute("INSERT INTO history (media_id, time_played, playhead, done) VALUES (1, 1609459200, 0, 1)")
    connection.commit()
    connection.close()
    return database


def test_stats_uses_duckdb_attach_for_media_time_aggregates(tmp_path, monkeypatch, capsys):
    database = _stats_db(tmp_path)
    monkeypatch.setenv("LIBRARY_DUCKDB_ATTACH", "on")
    monkeypatch.setattr(duck_utils, "is_available", lambda: True)
    monkeypatch.setattr(
        duck_utils,
        "attach_query",
        lambda *_, **__: [{"year": "1999", "total_size": 10, "avg_size": 10, "count": 1}],
    )

    lb(["database", "stats", str(database), "time_modified", "-f", "year"])

    assert "1999" in capsys.readouterr().out


def test_stats_falls_back_when_duckdb_attach_fails(tmp_path, monkeypatch, capsys):
    database = _stats_db(tmp_path)
    monkeypatch.setenv("LIBRARY_DUCKDB_ATTACH", "on")
    monkeypatch.setattr(duck_utils, "is_available", lambda: True)

    def fail(*_, **__):
        message = "sqlite extension unavailable"
        raise RuntimeError(message)

    monkeypatch.setattr(duck_utils, "attach_query", fail)

    lb(["database", "stats", str(database), "time_modified", "-f", "year"])

    output = capsys.readouterr().out
    assert "2021" in output
    assert "2022" in output


def test_stats_keeps_time_played_on_sqlite_by_default(tmp_path, monkeypatch, capsys):
    database = _stats_db(tmp_path)
    monkeypatch.delenv("LIBRARY_DUCKDB_ATTACH", raising=False)
    monkeypatch.setattr(db_utils, "DUCKDB_ATTACH_MIN_BYTES", 0)
    monkeypatch.setattr(duck_utils, "is_available", lambda: True)
    monkeypatch.setattr(
        duck_utils,
        "attach_query",
        lambda *_, **__: [{"year": "1999", "total_size": 10, "avg_size": 10, "count": 1}],
    )

    lb(["database", "stats", str(database), "time_played", "-f", "year"])

    assert "1999" not in capsys.readouterr().out
