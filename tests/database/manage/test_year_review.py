import json
import sqlite3
from datetime import date, datetime, timezone

import pytest

from library.__main__ import library as lb
from library.database.manage import year_review


def _ts(year, month, day, hour=12):
    local_tz = datetime.now(tz=timezone.utc).astimezone().tzinfo
    return int(datetime(year, month, day, hour, tzinfo=local_tz).timestamp())


@pytest.fixture
def review_db(tmp_path):
    database = tmp_path / "audio.db"
    connection = sqlite3.connect(database)
    connection.executescript("""
        CREATE TABLE media (
            id INTEGER PRIMARY KEY,
            path TEXT,
            duration INTEGER,
            title TEXT,
            artist TEXT,
            album TEXT,
            genre TEXT,
            year TEXT
        );
        CREATE TABLE history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            media_id INTEGER,
            time_played INTEGER,
            playhead INTEGER,
            done INTEGER
        );
        """)
    connection.executemany(
        "INSERT INTO media VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, "/music/a.opus", 300, "Song A", "Alice", "First", "Rock", "2020"),
            (2, "/music/b.opus", 600, "Song B", "Bob", "Second", "Jazz", "2021"),
            (3, "/music/c.opus", 120, "Song C", "Carol", "Third", "Rock", "2022"),
            (4, "/audiobooks/Book One/ch1.mka", 3600, None, None, None, None, None),
            (5, "/podcasts/Show/ep1.mp3", 1800, "Episode 1", "Show", None, None, None),
            (6, "/music/old.opus", 120, "Old Song", "Legacy", "Old", None, None),
            (7, "/music/d.opus", 240, "Song D", "Alice", "First", "Rock", "2023"),
            (8, "/music/untitled.opus", 180, None, None, None, None, None),
        ],
    )
    history = [
        (1, _ts(2026, 1, 15, 10), 0, 1),
        (1, _ts(2026, 1, 15, 11), 0, 1),
        (1, _ts(2026, 1, 15, 12), 0, 1),
        (2, _ts(2026, 1, 16, 13), 0, 1),
        (3, _ts(2026, 2, 20, 14), 0, 1),
        (4, _ts(2026, 3, 10, 9), 0, 1),
        (5, _ts(2026, 4, 2, 20), 0, 1),
        (7, _ts(2026, 4, 3, 21), 0, 1),
        (8, _ts(2026, 4, 4, 22), 0, 1),
        (1, _ts(2026, 5, 2, 12), 0, 0),  # unfinished play
        (99, _ts(2026, 5, 1, 12), 0, 1),  # media row no longer exists
        (6, _ts(2025, 6, 1, 12), 0, 1),
        (6, _ts(2025, 6, 2, 12), 0, 1),
    ]
    connection.executemany("INSERT INTO history (media_id, time_played, playhead, done) VALUES (?, ?, ?, ?)", history)
    connection.commit()
    connection.close()
    return database


def test_year_review_summarizes_music_audiobooks_and_unmatched_history(review_db):
    report = year_review.build_report(review_db, 2026, today=date(2026, 12, 31), top_n=5)

    assert report["year"] == 2026
    assert report["period"] == {"start": "2026-01-01", "end": "2026-12-31"}

    assert report["overall"]["plays"] == 9
    assert report["overall"]["seconds"] == 7440
    assert report["overall"]["duration"] == "2h 04m"
    assert report["overall"]["active_days"] == 7
    assert report["overall"]["unmatched_plays"] == 1

    assert report["category_totals"]["music"]["plays"] == 7
    assert report["category_totals"]["music"]["seconds"] == 2040
    assert report["category_totals"]["music"]["tracks"] == 5
    assert report["category_totals"]["audiobooks"]["plays"] == 1
    assert report["category_totals"]["audiobooks"]["seconds"] == 3600
    assert report["category_totals"]["podcasts"]["plays"] == 1

    assert report["music"]["top_artists"][0] == {
        "artist": "Alice",
        "plays": 4,
        "seconds": 1140,
        "duration": "19m",
        "tracks": 2,
    }
    assert report["music"]["top_tracks"][0] == {
        "artist": "Alice",
        "title": "Song A",
        "plays": 3,
        "seconds": 900,
        "duration": "15m",
    }
    assert report["music"]["top_albums"][0]["album"] == "First"

    assert report["audiobooks"]["books"] == 1
    assert report["audiobooks"]["top_books"][0]["book"] == "Book One"
    assert report["audiobooks"]["top_books"][0]["seconds"] == 3600
    assert report["podcasts"]["top_tracks"][0]["title"] == "Episode 1"

    assert report["music"]["new_artists"]["count"] == 3
    assert report["music"]["new_artists"]["top"][0]["artist"] == "Alice"

    assert report["listening_rhythm"]["busiest_day"] == {
        "date": "2026-01-15",
        "plays": 3,
        "seconds": 900,
        "duration": "15m",
    }
    assert report["listening_rhythm"]["longest_streak"] == {"days": 3, "start": "2026-04-02", "end": "2026-04-04"}

    assert report["comparison"]["previous_year"] == 2025
    assert report["comparison"]["category_totals"]["music"]["plays"] == 2


def test_markdown_review_has_shareable_sections(review_db):
    report = year_review.build_report(review_db, 2026, today=date(2026, 12, 31), top_n=5)
    markdown = year_review.render_markdown(report)

    assert markdown.startswith("# 2026 Year in Review")
    assert "## Music" in markdown
    assert "## Audiobooks" in markdown
    assert "Alice" in markdown
    assert "Book One" in markdown
    assert "Song A" in markdown
    assert "could not be matched" in markdown
    assert "Seconds" not in markdown


def test_review_command_prints_json(review_db, capsys):
    lb(["database", "stats", "year-in-review", str(review_db), "2026", "--format", "json"])

    report = json.loads(capsys.readouterr().out)
    assert report["year"] == 2026
    assert report["category_totals"]["music"]["plays"] == 7


def test_parse_args_defaults_to_current_year():
    args = year_review.parse_args(["audio.db"])

    assert args.year == datetime.now(tz=timezone.utc).astimezone().year
    assert args.format == "text"
    assert args.top == 10
