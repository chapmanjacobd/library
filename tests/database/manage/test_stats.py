import sys
from pathlib import Path
from unittest import mock

import pytest

from library.__main__ import library as lb
from library.database.manage import stats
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
