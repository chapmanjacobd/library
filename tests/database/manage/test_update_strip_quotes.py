import sqlite3

from library.__main__ import library as lb


def test_update_strip_quotes_removes_matching_enclosing_quotes(tmp_path):
    database = tmp_path / "media.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE media (id INTEGER PRIMARY KEY, path TEXT)")
        connection.executemany(
            "INSERT INTO media (id, path) VALUES (?, ?)",
            [(1, '"/m/quoted"'), (2, "'/m/single'"), (3, "/m/plain")],
        )
        connection.commit()

    lb(["database", "update", "strip-quotes", str(database), "path"])

    with sqlite3.connect(database) as connection:
        paths = [row[0] for row in connection.execute("SELECT path FROM media ORDER BY id")]
    assert paths == ["/m/quoted", "/m/single", "/m/plain"]
