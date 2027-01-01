import sqlite3

from library.database.manage import update_rows


def test_update_database_updates_matching_primary_keys(tmp_path):
    database = tmp_path / "media.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE media (path TEXT PRIMARY KEY, watched INTEGER DEFAULT 0)")
        connection.executemany(
            "INSERT INTO media (path) VALUES (?)",
            [("/m/one",), ("/m/two",), ("/m/three",)],
        )
        connection.commit()

    updated = update_rows.update_database(
        database,
        "media",
        "path",
        ["/m/one", "/m/three"],
        "watched=1",
    )

    assert updated == 2
    with sqlite3.connect(database) as connection:
        rows = connection.execute("SELECT path, watched FROM media ORDER BY path").fetchall()
    assert rows == [("/m/one", 1), ("/m/three", 1), ("/m/two", 0)]
