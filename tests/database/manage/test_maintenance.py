import sqlite3

import pytest

from library.__main__ import library as lb
from library.utils import db_utils


def _make_db(path, *, rows=10):
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE media (id INTEGER PRIMARY KEY, path TEXT)")
        conn.executemany("INSERT INTO media (path) VALUES (?)", [(f"/m/{i}",) for i in range(rows)])
        conn.commit()
    return path


def test_backup_database_copies_rows_and_is_independent(tmp_path):
    source = _make_db(tmp_path / "video.db")
    destination = tmp_path / "backup.db"

    result = db_utils.backup_database(source, destination)

    assert result == destination
    with sqlite3.connect(source) as conn:
        conn.execute("INSERT INTO media (path) VALUES ('/after')")
    with sqlite3.connect(destination) as conn:
        paths = [row[0] for row in conn.execute("SELECT path FROM media ORDER BY id")]
    assert paths == [f"/m/{i}" for i in range(10)]
    assert not (tmp_path / "backup.db.part").exists()


def test_backup_database_default_name_and_overwrite(tmp_path):
    source = _make_db(tmp_path / "video.db")

    backup = db_utils.backup_database(source)

    assert backup.parent == tmp_path
    assert backup.name.startswith("video_")
    assert backup.name.endswith(".backup.db")
    assert backup.exists()

    destination = tmp_path / "existing.db"
    destination.write_text("x")
    with pytest.raises(FileExistsError):
        db_utils.backup_database(source, destination)
    assert destination.read_text() == "x"

    db_utils.backup_database(source, destination, overwrite=True)
    with sqlite3.connect(destination) as conn:
        assert conn.execute("SELECT count(*) FROM media").fetchone()[0] == 10


def test_backup_command_prints_path(tmp_path, capsys):
    source = _make_db(tmp_path / "video.db")
    destination = tmp_path / "out" / "copy.db"

    lb(["database", "backup", str(source), "--output", str(destination)])

    assert capsys.readouterr().out.strip() == str(destination)
    assert destination.exists()


def test_check_database_ok(tmp_path):
    source = _make_db(tmp_path / "clean.db")

    result = db_utils.check_database(source)

    assert result == {"ok": True, "integrity": ["ok"], "foreign_keys": [], "fixed_foreign_keys": 0}


def _make_fk_violation_db(path):
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES parent(id))")
        conn.execute("INSERT INTO parent (id) VALUES (1)")
        conn.execute("INSERT INTO child (id, parent_id) VALUES (1, 1)")
        conn.execute("INSERT INTO child (id, parent_id) VALUES (2, 999)")
        conn.commit()
    return path


def test_check_database_reports_and_fixes_foreign_keys(tmp_path):
    source = _make_fk_violation_db(tmp_path / "fk.db")

    result = db_utils.check_database(source)
    assert result["ok"] is False
    assert result["foreign_keys"] == [{"table": "child", "rowid": 2, "parent": "parent", "fkid": 0}]

    fixed = db_utils.check_database(source, fix_foreign_keys=True)
    assert fixed["fixed_foreign_keys"] == 1
    assert db_utils.check_database(source)["ok"] is True

    with sqlite3.connect(source) as conn:
        ids = [row[0] for row in conn.execute("SELECT id FROM child")]
    assert ids == [1]


def test_check_command_exit_code_and_fix(tmp_path, capsys):
    source = _make_fk_violation_db(tmp_path / "fk.db")

    with pytest.raises(SystemExit) as excinfo:
        lb(["database", "check", str(source)])
    assert excinfo.value.code == 1
    output = capsys.readouterr().out
    assert "foreign_keys: 1 violation" in output

    lb(["database", "check", str(source), "--fix-foreign-keys"])
    assert "deleted: 1 row" in capsys.readouterr().out
    lb(["database", "check", str(source)])
    assert capsys.readouterr().out.splitlines() == [
        f"database: {source}",
        "integrity: ok",
        "foreign_keys: ok",
    ]


def test_check_command_accepts_multiple_databases(tmp_path, capsys):
    first = _make_db(tmp_path / "first.db")
    second = _make_db(tmp_path / "second.db")

    lb(["database", "check", str(first), str(second)])

    assert capsys.readouterr().out.splitlines() == [
        f"database: {first}",
        "integrity: ok",
        "foreign_keys: ok",
        f"database: {second}",
        "integrity: ok",
        "foreign_keys: ok",
    ]


def test_check_command_continues_after_invalid_and_missing_databases(tmp_path, capsys, caplog):
    first = _make_db(tmp_path / "first.db")
    second = _make_db(tmp_path / "second.db")
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_text("not a sqlite database")
    missing = tmp_path / "missing.db"

    with pytest.raises(SystemExit) as excinfo:
        lb(["database", "check", str(first), str(corrupt), str(missing), str(second)])
    assert excinfo.value.code == 1

    captured = capsys.readouterr()
    assert f"database: {first}" in captured.out
    assert f"database: {second}" in captured.out
    assert f"Error: Database does not exist: {missing.resolve()}" in caplog.text
    assert "Error: file is not a database" in caplog.text
