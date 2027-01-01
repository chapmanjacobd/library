import sqlite3

from library.__main__ import library as lb


def test_random_time_prints_rows_from_sampled_group(tmp_path, capsys):
    database = tmp_path / "media.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE media (path TEXT, time_created INTEGER)")
        connection.execute("INSERT INTO media VALUES ('/m/one', 1700000000)")
        connection.commit()

    lb(["database", "random-time", str(database), "media", "time_created", "day"])

    assert "/m/one" in capsys.readouterr().out
