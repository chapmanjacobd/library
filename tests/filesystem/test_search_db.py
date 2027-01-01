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
