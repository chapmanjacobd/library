import sqlite3
import unittest

import pytest

from library.utils import duck_utils, sql_utils


class TestStringComparison(unittest.TestCase):
    def test_compare_block_strings_starts_with(self):
        assert sql_utils.compare_block_strings("hello", "hello world")
        assert not sql_utils.compare_block_strings("world", "hello world")
        assert not sql_utils.compare_block_strings("abc", "hello world")

    def test_compare_block_strings_ends_with(self):
        assert sql_utils.compare_block_strings("%world", "hello world")
        assert sql_utils.compare_block_strings("hello", "hello world")
        assert not sql_utils.compare_block_strings("abc", "hello world")

    def test_compare_block_strings_contains(self):
        assert sql_utils.compare_block_strings("hello", "hello world")
        assert sql_utils.compare_block_strings("%world%", "hello world ok")
        assert sql_utils.compare_block_strings("hello world", "hello world")
        assert not sql_utils.compare_block_strings("abc", "hello world")

    def test_compare_block_strings_regex(self):
        assert sql_utils.compare_block_strings("he%o%", "hello world")
        assert sql_utils.compare_block_strings("%he%o%", " hello world")
        assert not sql_utils.compare_block_strings("%abc%", "hello world")
        assert sql_utils.compare_block_strings("h%o w%ld", "hello world")
        assert not sql_utils.compare_block_strings("abc", "hello world")
        assert sql_utils.compare_block_strings(None, None)
        assert not sql_utils.compare_block_strings(None, "hello world")
        assert not sql_utils.compare_block_strings("abc", None)


class TestBlocklist(unittest.TestCase):
    def setUp(self):
        self.media = [
            {"title": "Movie 1", "genre": "Action"},
            {"title": "Movie 2", "genre": "Comedy"},
            {"title": "Movie 3", "genre": "Drama"},
            {"title": "Movie 4", "genre": "Thriller"},
        ]

        self.blocklist = [{"genre": "Comedy"}, {"genre": "Thriller"}]

    def test_filter_dicts_genre(self):
        filtered_media = sql_utils.block_dicts_like_sql(self.media, self.blocklist)
        assert len(filtered_media) == 2
        assert {"title": "Movie 1", "genre": "Action"} in filtered_media
        assert {"title": "Movie 3", "genre": "Drama"} in filtered_media

    def test_filter_dicts_title(self):
        filtered_media = sql_utils.block_dicts_like_sql(self.media, [{"title": "Movie 1"}, {"title": "Movie 33"}])
        assert len(filtered_media) == 3
        assert {"title": "Movie 3", "genre": "Drama"} in filtered_media

    def test_filter_rows_with_substrings_contains(self):
        self.media.append({"title": "Movie 5", "genre": "Action Comedy"})
        filtered_media = sql_utils.block_dicts_like_sql(self.media, self.blocklist)
        assert len(filtered_media) == 3
        assert {"title": "Movie 5", "genre": "Action Comedy"} in filtered_media


class TestAllowlist(unittest.TestCase):
    def setUp(self):
        self.media = [
            {"title": "Movie 1", "genre": "Action"},
            {"title": "Movie 2", "genre": "Comedy"},
            {"title": "Movie 3", "genre": "Drama"},
            {"title": "Movie 4", "genre": "Thriller"},
        ]

        self.allowlist = [{"genre": "Comedy"}, {"genre": "Thriller"}]

    def test_filter_dicts_genre(self):
        filtered_media = sql_utils.allow_dicts_like_sql(self.media, self.allowlist)
        assert len(filtered_media) == 2

    def test_filter_dicts_title(self):
        filtered_media = sql_utils.allow_dicts_like_sql(self.media, [{"title": "Movie 1"}, {"title": "Movie 33"}])
        assert len(filtered_media) == 1

    def test_filter_rows_with_substrings_contains(self):
        self.media.append({"title": "Movie 5", "genre": "Action Comedy"})
        filtered_media = sql_utils.allow_dicts_like_sql(self.media, self.allowlist)
        assert len(filtered_media) == 2
        assert {"title": "Movie 5", "genre": "Action Comedy"} not in filtered_media


def test_duckdb_attach_query_matches_sqlite(tmp_path):
    pytest.importorskip("duckdb")
    database = tmp_path / "media.db"
    connection = sqlite3.connect(database)
    connection.execute(
        "CREATE TABLE media (path TEXT, size INTEGER, time_deleted INTEGER, time_modified INTEGER)"
    )
    connection.executemany(
        "INSERT INTO media VALUES (?, ?, ?, ?)",
        [
            ("/a.mkv", 10, 0, 1609459200),  # 2021
            ("/b.mkv", 20, 0, 1609459200),  # 2021
            ("/c.mkv", 30, 0, 1640995200),  # 2022
            ("/deleted.mkv", 99, 123, 1609459200),
        ],
    )
    connection.commit()
    connection.close()

    query = """
        SELECT strftime('%Y', datetime(time_modified, 'unixepoch')) AS year
            , SUM(size) AS total_size
            , COUNT(*) AS count
        FROM media m
        WHERE time_modified > 0 AND COALESCE(time_deleted, 0) = 0
        GROUP BY 1
        ORDER BY 1 desc
    """
    assert duck_utils.attach_query(str(database), query) == [
        {"year": "2022", "total_size": 30, "count": 1},
        {"year": "2021", "total_size": 30, "count": 2},
    ]
