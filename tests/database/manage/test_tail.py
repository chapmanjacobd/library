import sqlite3
from types import SimpleNamespace

from library.database.manage import tail


def test_tail_polls_rowid_and_without_rowid_tables():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute("CREATE TABLE ordinary (value TEXT)")
    connection.execute("CREATE TABLE keyed (id INTEGER PRIMARY KEY, value TEXT) WITHOUT ROWID")
    connection.execute("CREATE TABLE composite (left TEXT, right TEXT, PRIMARY KEY(left, right)) WITHOUT ROWID")
    connection.execute("INSERT INTO ordinary VALUES ('old')")
    connection.execute("INSERT INTO keyed VALUES (1, 'old')")
    connection.commit()

    cursors = tail.get_initial_cursors(connection)
    assert set(cursors) == {"ordinary", "keyed"}
    connection.execute("INSERT INTO ordinary VALUES ('new')")
    connection.execute("INSERT INTO keyed VALUES (2, 'new')")
    connection.commit()
    updated, events = tail.tail_once(connection, cursors)

    assert {(event["table"], event["key"], event["row"]["value"]) for event in events} == {
        ("ordinary", 2, "new"),
        ("keyed", 2, "new"),
    }
    assert updated["keyed"]["value"] == 2
    connection.close()


def test_tail_skips_fts_tables():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute("CREATE TABLE media (value TEXT)")
    connection.execute("CREATE TABLE media_fts (value TEXT)")
    connection.execute("CREATE TABLE media_fts_data (id INTEGER, block BLOB)")
    connection.execute("CREATE TABLE media_fts_idx (segid INTEGER, term TEXT)")
    connection.execute("CREATE TABLE custom_fts_extra (value TEXT)")
    connection.commit()

    cursors = tail.get_initial_cursors(connection)

    assert set(cursors) == {"media"}
    connection.close()


def test_tail_default_limit_drains_more_than_100_rows(tmp_path):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute("CREATE TABLE events (value TEXT)")
    connection.execute("INSERT INTO events VALUES ('old')")
    connection.commit()
    cursors = tail.get_initial_cursors(connection)

    connection.executemany("INSERT INTO events VALUES (?)", [(f"new{i}",) for i in range(150)])
    connection.commit()
    updated, events = tail.tail_once(connection, cursors)
    assert len(events) == 150
    assert updated["events"]["value"] == 151

    connection.execute("INSERT INTO events VALUES ('later')")
    connection.commit()
    _updated, limited_events = tail.tail_once(connection, updated, limit=1)
    assert len(limited_events) == 1
    assert limited_events[0]["row"]["value"] == "later"

    assert tail.parse_args([str(tmp_path / "events.db")]).limit is None
    assert tail.parse_args([str(tmp_path / "events.db"), "--limit", "5"]).limit == 5
    connection.close()


def test_tail_prints_one_table_per_table_per_poll(capsys):
    events = [
        {"table": "first", "key": 1, "row": {"id": 1, "value": "alpha"}},
        {"table": "first", "key": 2, "row": {"id": 2, "value": "beta"}},
        {"table": "second", "key": 1, "row": {"id": 3, "value": "gamma"}},
    ]

    tail._print_events(events)  # ruff: ignore[private-member-access]

    output = capsys.readouterr().out
    assert output.count("first:") == 1
    assert output.count("second:") == 1
    assert "alpha" in output
    assert "beta" in output
    assert "gamma" in output


def test_tail_prints_exiting_on_keyboard_interrupt(monkeypatch, capsys):
    class FakeConnection:
        def close(self):
            pass

    monkeypatch.setattr(
        tail,
        "parse_args",
        lambda: SimpleNamespace(
            database="events.db",
            table=None,
            interval=1.0,
            limit=None,
            once=False,
            iterations=None,
        ),
    )
    monkeypatch.setattr(tail, "connect_readonly", lambda _database: FakeConnection())
    monkeypatch.setattr(tail, "get_initial_cursors", lambda _connection, _table: {})
    monkeypatch.setattr(tail, "tail_once", lambda *_args, **_kwargs: (_ for _ in ()).throw(KeyboardInterrupt()))

    tail.tail()

    assert capsys.readouterr().out == "Exiting...\n"
