import gzip
import sqlite3

import pytest

from library.database.manage import enrich_imdb


def _write_tsv(path, header: list[str], rows: list[list[str]]) -> None:
    with gzip.open(path, "wt", encoding="utf-8", newline="") as file:
        file.write("\t".join(header) + "\n")
        for row in rows:
            file.write("\t".join(row) + "\n")


def _write_index_datasets(
    tmp_path,
    basics_rows: list[list[str]],
    aka_rows: list[list[str]],
    ratings_rows: list[list[str]],
) -> dict:
    paths = {
        "basics": tmp_path / "title.basics.tsv.gz",
        "akas": tmp_path / "title.akas.tsv.gz",
        "ratings": tmp_path / "title.ratings.tsv.gz",
    }
    _write_tsv(
        paths["basics"],
        ["tconst", "titleType", "primaryTitle", "originalTitle", "startYear", "genres"],
        basics_rows,
    )
    _write_tsv(paths["akas"], ["titleId", "title"], aka_rows)
    _write_tsv(paths["ratings"], ["tconst", "averageRating", "numVotes"], ratings_rows)
    return paths


def _create_media_database(path, rows: list[tuple[str, str | None]]) -> None:
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE media (id INTEGER PRIMARY KEY, path TEXT, title TEXT)")
    connection.executemany("INSERT INTO media(path, title) VALUES (?, ?)", rows)
    connection.commit()
    connection.close()


def _title_row(
    tconst: str,
    *,
    title_type: str = "movie",
    norm_title: str = "",
    norm_original: str = "",
    start_year: int | None = None,
    votes: int = 0,
) -> tuple:
    return (tconst, title_type, tconst, tconst, norm_title, norm_original, start_year, None, None, None, votes)


def _in_memory_index(title_rows: list[tuple], aka_rows: list[tuple[str, str]] | None = None) -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE TABLE titles (
            tconst TEXT PRIMARY KEY,
            title_type TEXT,
            primary_title TEXT,
            original_title TEXT,
            norm_title TEXT,
            norm_original TEXT,
            start_year INTEGER,
            runtime_minutes INTEGER,
            genres TEXT,
            rating REAL,
            votes INTEGER
        )
        """
    )
    connection.execute("CREATE TABLE akas (tconst TEXT, norm_title TEXT)")
    connection.executemany("INSERT INTO titles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", title_rows)
    connection.executemany("INSERT INTO akas VALUES (?, ?)", aka_rows or [])
    return connection


def _best_title_id(
    title_rows: list[tuple],
    aka_rows: list[tuple[str, str]],
    title: str,
    year: int | None,
    *,
    is_episode: bool,
) -> str | None:
    connection = _in_memory_index(title_rows, aka_rows)
    try:
        match = enrich_imdb._best_title(connection, title, year, is_episode=is_episode)  # ruff: ignore[private-member-access]
    finally:
        connection.close()
    return match["tconst"] if match else None


def test_imdb_enrichment_uses_cached_data_and_dry_run(tmp_path, monkeypatch):
    paths = _write_index_datasets(
        tmp_path,
        [["tt0133093", "movie", "The Matrix", "The Matrix", "1999", "Action,Sci-Fi"]],
        [["tt0133093", "The Matrix"]],
        [["tt0133093", "8.7", "2000000"]],
    )
    database = tmp_path / "media.db"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE media (id INTEGER PRIMARY KEY, path TEXT)")
    connection.execute("INSERT INTO media(path) VALUES (?)", ("The.Matrix.1999.mkv",))
    connection.commit()
    connection.close()
    monkeypatch.setattr(enrich_imdb, "dataset_paths", lambda **_kwargs: paths)

    counts = enrich_imdb.enrich_database(str(database), dry_run=True, rebuild_index=True)
    assert counts["title"] == 1
    connection = sqlite3.connect(database)
    assert connection.execute("PRAGMA table_info(media)").fetchall() == [
        (0, "id", "INTEGER", 0, None, 1),
        (1, "path", "TEXT", 0, None, 0),
    ]
    assert connection.execute("SELECT path FROM media").fetchone()[0] == "The.Matrix.1999.mkv"
    connection.close()

    enrich_imdb.enrich_database(str(database), rebuild_index=False)
    connection = sqlite3.connect(database)
    row = connection.execute("SELECT title, genre, imdb_rating, imdb_votes, year FROM media").fetchone()
    connection.close()
    assert row == ("The Matrix", "Action,Sci-Fi", 8.7, 2000000, 1999)


def test_build_index_inserts_rows_in_batches(tmp_path, monkeypatch):
    paths = _write_index_datasets(
        tmp_path,
        [[f"tt{index}", "movie", f"Title {index}", f"Title {index}", "2020", "Drama"] for index in range(5)],
        [[f"tt{index}", f"Alias {index}"] for index in range(5)],
        [[f"tt{index}", "7.0", "10"] for index in range(5)],
    )
    monkeypatch.setattr(enrich_imdb, "INSERT_BATCH_SIZE", 2)

    index_path = enrich_imdb.build_index(paths, rebuild=True)
    connection = sqlite3.connect(index_path)
    assert connection.execute("SELECT count(*) FROM titles").fetchone()[0] == 5
    assert connection.execute("SELECT count(*) FROM akas").fetchone()[0] == 5
    connection.close()


@pytest.mark.parametrize(
    ("is_episode", "rows", "year", "expected"),
    [
        pytest.param(
            False,
            (
                _title_row("tt_series", title_type="tvSeries", norm_title="alpha"),
                _title_row("tt_other", title_type="tvEpisode", norm_title="alpha"),
            ),
            None,
            "tt_other",
            id="non-episode-tv-series-penalty",
        ),
        pytest.param(
            False,
            (
                _title_row("tt_episode", title_type="tvEpisode", norm_title="alpha"),
                _title_row("tt_movie", title_type="movie", norm_title="alpha"),
            ),
            None,
            "tt_movie",
            id="non-episode-movie-bonus",
        ),
        pytest.param(
            True,
            (
                _title_row("tt_movie", title_type="movie", norm_title="alpha"),
                _title_row("tt_short", title_type="short", norm_title="alpha"),
            ),
            None,
            "tt_short",
            id="episode-movie-penalty",
        ),
        pytest.param(
            True,
            (
                _title_row("tt_short", title_type="short", norm_title="alpha"),
                _title_row("tt_episode", title_type="tvEpisode", norm_title="alpha"),
            ),
            None,
            "tt_episode",
            id="episode-tv-episode-bonus",
        ),
        pytest.param(
            False,
            (
                _title_row("tt_diff1", title_type="movie", norm_title="alpha", start_year=2021),
                _title_row("tt_exact", title_type="movie", norm_title="alpha", start_year=2020),
            ),
            2020,
            "tt_exact",
            id="year-exact-beats-off-by-one",
        ),
        pytest.param(
            False,
            (
                _title_row("tt_diff3", title_type="movie", norm_title="alpha", start_year=2017),
                _title_row("tt_diff1", title_type="movie", norm_title="alpha", start_year=2021),
            ),
            2020,
            "tt_diff1",
            id="year-off-by-one-beats-off-by-three",
        ),
        pytest.param(
            False,
            (
                _title_row("tt_far", title_type="movie", norm_title="alpha", start_year=2015),
                _title_row("tt_none", title_type="movie", norm_title="alpha", start_year=None),
            ),
            2020,
            "tt_none",
            id="year-far-penalty",
        ),
        pytest.param(
            False,
            (
                _title_row("tt_low", title_type="movie", norm_title="alpha", votes=0),
                _title_row("tt_high", title_type="movie", norm_title="alpha", votes=50000),
            ),
            None,
            "tt_high",
            id="votes-break-tie",
        ),
    ],
)
def test_best_title_scores_title_type_year_and_votes(is_episode, rows, year, expected):
    assert _best_title_id(list(rows), [], "Alpha", year, is_episode=is_episode) == expected


def test_best_title_does_not_double_count_primary_and_original_match():
    rows = [
        _title_row("tt_other", title_type="tvEpisode", norm_title="alpha", norm_original="other"),
        _title_row("tt_both", title_type="tvSeries", norm_title="alpha", norm_original="alpha"),
    ]
    assert _best_title_id(rows, [], "Alpha", None, is_episode=False) == "tt_other"


def test_best_title_adds_bonus_for_aka_matches():
    # Aka bonus flips the result toward the aka-only candidate.
    rows = [
        _title_row(
            "tt_primary",
            title_type="tvSeries",
            norm_title="other",
            norm_original="alias",
            start_year=2010,
        ),
        _title_row("tt_aka", title_type="movie", norm_title="different", norm_original="different"),
    ]
    assert _best_title_id(rows, [("tt_aka", "alias")], "Alias", 2020, is_episode=False) == "tt_aka"

    # Aka-only candidates do not receive the norm_title/norm_original base score.
    rows = [
        _title_row("tt_aka", title_type="movie", norm_title="different", norm_original="different"),
        _title_row("tt_primary", title_type="tvSeries", norm_title="other", norm_original="alias"),
    ]
    assert _best_title_id(rows, [("tt_aka", "alias")], "Alias", None, is_episode=False) == "tt_primary"

    # A row matched by both primary title and aka queries gets the aka bonus on top of its primary score.
    rows = [
        _title_row("tt_movie", title_type="movie", norm_title="alpha"),
        _title_row("tt_both", title_type="tvEpisode", norm_title="alpha"),
    ]
    assert _best_title_id(rows, [("tt_both", "alpha")], "Alpha", None, is_episode=False) == "tt_both"


def test_enrich_uses_existing_title_when_filename_title_is_short(tmp_path, monkeypatch):
    paths = _write_index_datasets(
        tmp_path,
        [["tt0133093", "movie", "The Matrix", "The Matrix", "1999", "Action,Sci-Fi"]],
        [],
        [["tt0133093", "8.7", "2000000"]],
    )
    database = tmp_path / "media.db"
    _create_media_database(database, [("M.mkv", "The Matrix")])
    monkeypatch.setattr(enrich_imdb, "dataset_paths", lambda **_kwargs: paths)

    enrich_imdb.enrich_database(str(database), rebuild_index=True)

    connection = sqlite3.connect(database)
    row = connection.execute("SELECT title, genre, year FROM media").fetchone()
    connection.close()
    assert row == ("The Matrix", "Action,Sci-Fi", 1999)


def test_enrich_series_fallback_uses_series_metadata_without_filling_title(tmp_path, monkeypatch):
    paths = _write_index_datasets(
        tmp_path,
        [["tt100", "tvSeries", "Show", "Show", "2019", "Drama"]],
        [],
        [["tt100", "8.2", "500"]],
    )
    database = tmp_path / "media.db"
    _create_media_database(database, [("Show.2019.S01E01.mkv", None)])
    monkeypatch.setattr(enrich_imdb, "dataset_paths", lambda **_kwargs: paths)

    enrich_imdb.enrich_database(str(database), rebuild_index=True)

    connection = sqlite3.connect(database)
    row = connection.execute("SELECT title, genre, imdb_rating, imdb_votes, year FROM media").fetchone()
    connection.close()
    assert row == (None, "Drama", 8.2, 500, 2019)


def test_enrich_episode_title_uses_series_genre_fallback(tmp_path, monkeypatch):
    paths = _write_index_datasets(
        tmp_path,
        [
            ["tt100", "tvSeries", "Show", "Show", "2019", "Drama"],
            ["tt101", "tvEpisode", "The Pilot", "The Pilot", "2019", r"\N"],
        ],
        [],
        [["tt100", "8.2", "500"], ["tt101", "7.5", "50"]],
    )
    database = tmp_path / "media.db"
    _create_media_database(database, [("Show.2019.S01E01.The.Pilot.mkv", None)])
    monkeypatch.setattr(enrich_imdb, "dataset_paths", lambda **_kwargs: paths)

    enrich_imdb.enrich_database(str(database), rebuild_index=True)

    connection = sqlite3.connect(database)
    row = connection.execute("SELECT title, genre, imdb_rating, imdb_votes, year FROM media").fetchone()
    connection.close()
    assert row == ("The Pilot", "Drama", 7.5, 50, 2019)


def test_enrich_episode_does_not_use_norm_short_fallback(tmp_path, monkeypatch):
    paths = _write_index_datasets(
        tmp_path,
        [
            ["tt100", "tvSeries", "Show", "Show", "2019", "Drama"],
            ["tt101", "tvEpisode", "Pilot", "Pilot", "2019", r"\N"],
        ],
        [],
        [["tt100", "8.2", "500"], ["tt101", "7.5", "50"]],
    )
    database = tmp_path / "media.db"
    _create_media_database(database, [("Show.2019.S01E01.The.Pilot.mkv", None)])
    monkeypatch.setattr(enrich_imdb, "dataset_paths", lambda **_kwargs: paths)

    enrich_imdb.enrich_database(str(database), rebuild_index=True)

    connection = sqlite3.connect(database)
    row = connection.execute("SELECT title, genre, imdb_rating, imdb_votes, year FROM media").fetchone()
    connection.close()
    assert row == (None, "Drama", 8.2, 500, 2019)


def test_enrich_non_episode_uses_norm_short_fallback(tmp_path, monkeypatch):
    paths = _write_index_datasets(
        tmp_path,
        [["tt101", "movie", "Pilot", "Pilot", "2019", "Drama"]],
        [],
        [["tt101", "7.5", "50"]],
    )
    database = tmp_path / "media.db"
    _create_media_database(database, [("The.Pilot.2019.mkv", None)])
    monkeypatch.setattr(enrich_imdb, "dataset_paths", lambda **_kwargs: paths)

    enrich_imdb.enrich_database(str(database), rebuild_index=True)

    connection = sqlite3.connect(database)
    row = connection.execute("SELECT title, genre, imdb_rating, imdb_votes, year FROM media").fetchone()
    connection.close()
    assert row == ("Pilot", "Drama", 7.5, 50, 2019)


def test_enrich_missing_database_fails_without_creating_file(tmp_path):
    database = tmp_path / "missing.db"

    with pytest.raises(SystemExit) as exc_info:
        enrich_imdb.enrich_database(str(database))

    assert exc_info.value.code != 0
    assert not database.exists()
    assert list(tmp_path.iterdir()) == []


def test_imdb_helpers_are_lazy_and_validate_identifiers():
    assert enrich_imdb.parse_filename("The.Matrix.S01E02.1080p.mkv") == (
        "",
        None,
        True,
        "The Matrix",
    )
    assert enrich_imdb.parse_filename("Show.2019.S01E01.mkv") == ("", 2019, True, "Show")
    with pytest.raises(ValueError, match="invalid table name"):
        enrich_imdb.parse_args(["media.db", "--table", "media;drop"])


def test_build_index_stores_runtime_minutes(tmp_path):
    paths = {
        "basics": tmp_path / "title.basics.tsv.gz",
        "akas": tmp_path / "title.akas.tsv.gz",
        "ratings": tmp_path / "title.ratings.tsv.gz",
    }
    _write_tsv(
        paths["basics"],
        [
            "tconst",
            "titleType",
            "primaryTitle",
            "originalTitle",
            "startYear",
            "runtimeMinutes",
            "genres",
        ],
        [["tt0133093", "movie", "The Matrix", "The Matrix", "1999", "136", "Action,Sci-Fi"]],
    )
    _write_tsv(paths["akas"], ["titleId", "title"], [])
    _write_tsv(paths["ratings"], ["tconst", "averageRating", "numVotes"], [])

    index_path = enrich_imdb.build_index(paths, rebuild=True)
    connection = sqlite3.connect(index_path)
    runtime_minutes = connection.execute("SELECT runtime_minutes FROM titles WHERE tconst = 'tt0133093'").fetchone()[0]
    connection.close()

    assert runtime_minutes == 136


def test_enrich_missing_table_fails_with_clean_exit(tmp_path, caplog):
    database = tmp_path / "media.db"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE other (id INTEGER PRIMARY KEY, path TEXT)")
    connection.commit()
    connection.close()

    with pytest.raises(SystemExit) as excinfo:
        enrich_imdb.enrich_database(str(database))

    assert excinfo.value.code == 1
    assert "table not found" in caplog.text


def test_enrich_reports_when_no_rows_need_enrichment(tmp_path, capsys):
    database = tmp_path / "media.db"
    connection = sqlite3.connect(database)
    connection.execute(
        "CREATE TABLE media (id INTEGER PRIMARY KEY, path TEXT, genre TEXT, title TEXT, "
        "imdb_rating REAL, imdb_votes INTEGER, year INTEGER)"
    )
    connection.execute(
        "INSERT INTO media(path, genre, title, imdb_rating, imdb_votes, year) "
        "VALUES ('/m/a.mkv', 'Drama', 'Title', 7.0, 10, 2020)"
    )
    connection.commit()
    connection.close()

    counts = enrich_imdb.enrich_database(str(database))

    assert set(counts.values()) == {0}
    assert "No rows need enrichment." in capsys.readouterr().err
