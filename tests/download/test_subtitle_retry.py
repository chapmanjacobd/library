import sqlite3
from types import SimpleNamespace

import pytest

from library.database.add import tube_backend
from library.database.manage import db_media
from library.download import download as download_mod
from library.utils import consts, sqlgroups
from library.utils.consts import DBType, DLStatus
from tests.utils import connect_db_args

URL = "https://www.youtube.com/watch?v=5DqJwmzG6Fk"


def _create_media_table(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE media (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                playlists_id INTEGER,
                path TEXT NOT NULL,
                webpath TEXT,
                time_created INTEGER,
                time_modified INTEGER,
                time_deleted INTEGER,
                time_downloaded INTEGER,
                download_attempts INTEGER,
                error TEXT,
                time_subtitle_downloaded INTEGER,
                time_subtitle_modified INTEGER,
                subtitle_count INTEGER
            )
            """
        )


def _media_args(db_path):
    args = connect_db_args(db_path)
    args.simulate = False
    args.profile = DBType.video
    args.verbose = 0
    return args


def test_download_query_orders_missing_videos_before_pending_subtitles(temp_db, monkeypatch):
    db1 = temp_db()
    _create_media_table(db1)
    with sqlite3.connect(db1) as conn:
        conn.executemany(
            """
            INSERT INTO media (
                path, webpath, time_created, time_modified, time_deleted, time_downloaded,
                download_attempts, time_subtitle_downloaded, time_subtitle_modified
            ) VALUES (?, ?, 1, ?, 0, ?, 0, ?, ?)
            """,
            [
                ("https://example.com/missing", "https://example.com/missing", 0, 0, None, None),
                ("/tmp/example/video.mp4", "https://example.com/video", 100, 100, 0, 1),
                (
                    "/tmp/example/recent.mp4",
                    "https://example.com/recent",
                    consts.now(),
                    100,
                    0,
                    consts.now(),
                ),
                ("/tmp/example/done.mp4", "https://example.com/done", 100, 100, 100, 100),
                ("/tmp/example/no-subs.mp4", "https://example.com/no-subs", 100, 100, None, None),
            ],
        )

    monkeypatch.setattr("sys.argv", ["download", "--db", db1, "--print"])
    args = download_mod.parse_args()
    args.limit = 1
    query, bindings = sqlgroups.construct_download_query(args)
    assert [row["path"] for row in args.db.query(query, bindings)] == ["https://example.com/missing"]

    args.limit = 10
    query, bindings = sqlgroups.construct_download_query(args)
    paths = [row["path"] for row in args.db.query(query, bindings)]
    assert paths[0] == "https://example.com/missing"
    assert "/tmp/example/video.mp4" in paths
    assert "/tmp/example/recent.mp4" not in paths
    assert "/tmp/example/done.mp4" not in paths
    assert "/tmp/example/no-subs.mp4" not in paths


def test_download_media_dispatches_pending_subtitle_retry_without_video_download(tmp_path, monkeypatch):
    local = tmp_path / "video.mp4"
    local.write_bytes(b"video")
    calls = []
    args = SimpleNamespace(direct=False, profile=DBType.video)
    m_columns = {"path", "webpath", "time_downloaded", "time_subtitle_downloaded", "time_subtitle_modified"}
    media = {
        "path": str(local),
        "webpath": URL,
        "time_downloaded": 100,
        "time_subtitle_downloaded": 0,
        "time_subtitle_modified": 1,
    }

    monkeypatch.setattr(tube_backend, "download_subtitles", lambda _args, row: calls.append(row["path"]))
    monkeypatch.setattr(
        download_mod,
        "route_links",
        lambda *_args, **_kwargs: pytest.fail("pending subtitle rows must not download the video"),
    )

    download_mod._download_media(args, media, m_columns, {})  # ruff: ignore[private-member-access]

    assert calls == [str(local)]


def test_download_subtitles_skips_video_that_never_downloaded_successfully(tmp_path, monkeypatch):
    local = tmp_path / "video.mp4"
    local.write_bytes(b"video")
    called = []
    monkeypatch.setattr(
        tube_backend,
        "_download_subtitles",
        lambda *_args, **_kwargs: called.append(True) or (True, None),
    )
    args = SimpleNamespace(db=None, simulate=False, subs=True, auto_subs=False, profile=DBType.video)

    m = {"path": str(local), "webpath": URL, "time_downloaded": 0, "time_subtitle_downloaded": 0}
    assert tube_backend.download_subtitles(args, m) is False
    assert called == []

    m["time_downloaded"] = 100
    m["path"] = str(tmp_path / "missing.mp4")
    assert tube_backend.download_subtitles(args, m) is False
    assert called == []


def test_video_success_marks_subtitles_pending_and_runs_first_subtitle_attempt_immediately(tmp_path, monkeypatch):
    local = tmp_path / "video.mp4"
    local.write_bytes(b"video")
    args = SimpleNamespace(
        subs=True,
        auto_subs=False,
        profile=DBType.video,
        verbose=0,
        unk=[],
        ignore_errors=False,
    )
    m = {"path": URL, "webpath": URL}
    download_add_calls = []
    subtitle_calls = []

    monkeypatch.setattr(tube_backend, "load_module_level_yt_dlp", SimpleNamespace)
    monkeypatch.setattr(tube_backend, "_build_download_options", lambda *_args, **_kwargs: ({}, {}))
    monkeypatch.setattr(tube_backend, "_set_download_filters", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(tube_backend, "_configure_download_archive", lambda *_args, **_kwargs: "archive")
    monkeypatch.setattr(
        tube_backend,
        "_extract_download_info",
        lambda *_args, **_kwargs: ({"id": "x"}, str(local), SimpleNamespace()),
    )
    monkeypatch.setattr(tube_backend, "_check_download", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        tube_backend,
        "_handle_failed_download",
        lambda *_args, **_kwargs: (DLStatus.SUCCESS, "", False),
    )
    monkeypatch.setattr(tube_backend, "_save_download_archive", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        tube_backend.db_media,
        "download_add",
        lambda _args, webpath, _info, local_path, **kwargs: download_add_calls.append((webpath, local_path, kwargs)),
    )
    monkeypatch.setattr(
        tube_backend,
        "_run_subtitle_phase",
        lambda _args, row, path: subtitle_calls.append((row["path"], path)) or False,
    )

    assert tube_backend.download(args, m) is True
    assert download_add_calls[0][0] == URL
    assert download_add_calls[0][1] == str(local)
    assert download_add_calls[0][2]["subtitles_pending"] is True
    assert subtitle_calls == [(URL, str(local))]


def test_video_failure_does_not_try_subtitles_or_mark_them_pending(monkeypatch):
    args = SimpleNamespace(
        subs=True,
        auto_subs=False,
        profile=DBType.video,
        verbose=0,
        unk=[],
        ignore_errors=False,
    )
    m = {"path": URL, "webpath": URL}
    download_add_calls = []
    monkeypatch.setattr(tube_backend, "load_module_level_yt_dlp", SimpleNamespace)
    monkeypatch.setattr(tube_backend, "_build_download_options", lambda *_args, **_kwargs: ({}, {}))
    monkeypatch.setattr(tube_backend, "_set_download_filters", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(tube_backend, "_configure_download_archive", lambda *_args, **_kwargs: "archive")
    monkeypatch.setattr(
        tube_backend,
        "_extract_download_info",
        lambda *_args, **_kwargs: (None, None, SimpleNamespace()),
    )
    monkeypatch.setattr(tube_backend, "_check_download", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        tube_backend,
        "_handle_failed_download",
        lambda *_args, **_kwargs: (DLStatus.RECOVERABLE_ERROR, "temporary error", False),
    )
    monkeypatch.setattr(
        tube_backend.db_media,
        "download_add",
        lambda _args, webpath, _info, local_path, **kwargs: download_add_calls.append((webpath, local_path, kwargs)),
    )
    monkeypatch.setattr(
        tube_backend,
        "_run_subtitle_phase",
        lambda *_args, **_kwargs: pytest.fail("subtitles must not be attempted when the video failed"),
    )

    assert tube_backend.download(args, m) is False
    assert download_add_calls[0][1] is None
    assert download_add_calls[0][2].get("subtitles_pending", False) is False


def test_download_add_records_pending_subtitles_and_refresh_updates_metadata(tmp_path, monkeypatch):
    db1 = tmp_path / "test.db"
    db1.touch()
    _create_media_table(str(db1))
    local = tmp_path / "video.mp4"
    local.write_bytes(b"video")
    args = _media_args(str(db1))
    with args.db.conn:
        args.db.conn.execute("INSERT INTO media (path, webpath, time_downloaded) VALUES (?, ?, 0)", [URL, URL])

    monkeypatch.setattr(
        db_media.fs_add_metadata,
        "extract_metadata",
        lambda _args, path: {
            "path": path,
            "time_downloaded": 100,
            "size": 5,
            "subtitle_count": 0,
            "subtitles": [],
        },
    )

    db_media.download_add(args, URL, {"path": URL}, local_path=str(local), subtitles_pending=True)

    row = args.db.pop_dict("SELECT * FROM media WHERE path = ?", [str(local)])
    assert row is not None
    assert row["time_subtitle_downloaded"] == 0
    assert row["time_subtitle_modified"] == 0
    assert args.db.pop("SELECT COUNT(*) FROM media") == 1

    monkeypatch.setattr(
        db_media.fs_add_metadata,
        "extract_metadata",
        lambda _args, path: {
            "path": path,
            "subtitle_count": 1,
            "subtitle_codecs": "subrip",
            "subtitles": [{"time": 1, "text": "hello"}],
        },
    )
    db_media.refresh_subtitle_metadata(args, str(local))
    row = args.db.pop_dict("SELECT * FROM media WHERE path = ?", [str(local)])
    assert row["subtitle_count"] == 1
    assert args.db.pop("SELECT text FROM captions WHERE media_id = ?", [row["id"]]) == "hello"


def test_download_add_resets_download_attempts_when_subtitles_pending(tmp_path, monkeypatch):
    db1 = tmp_path / "test.db"
    db1.touch()
    _create_media_table(str(db1))
    local = tmp_path / "video.mp4"
    local.write_bytes(b"video")
    args = _media_args(str(db1))
    monkeypatch.setattr(
        db_media.fs_add_metadata,
        "extract_metadata",
        lambda _args, path: {"path": path, "time_downloaded": 100, "size": 5},
    )

    db_media.download_add(
        args, URL, {"path": URL, "download_attempts": 2}, local_path=str(local), subtitles_pending=True
    )

    assert args.db.pop("SELECT download_attempts FROM media WHERE path = ?", [str(local)]) == 0


def test_subtitle_retry_updates_pending_attempt_state_and_clears_on_success(tmp_path, monkeypatch):
    db1 = tmp_path / "test.db"
    db1.touch()
    _create_media_table(str(db1))
    local = tmp_path / "video.mp4"
    local.write_bytes(b"video")
    args = _media_args(str(db1))
    with args.db.conn:
        args.db.conn.execute(
            """INSERT INTO media (path, webpath, time_downloaded, time_subtitle_downloaded, time_subtitle_modified)
            VALUES (?, ?, 100, 0, 0)""",
            [str(local), URL],
        )
    row = args.db.pop_dict("SELECT * FROM media WHERE path = ?", [str(local)])
    refreshed = []
    monkeypatch.setattr(db_media, "refresh_subtitle_metadata", lambda _args, path: refreshed.append(path))

    monkeypatch.setattr(tube_backend, "_download_subtitles", lambda *_args, **_kwargs: (False, "HTTP Error 429"))
    assert tube_backend.download_subtitles(args, row) is False
    failed_row = args.db.pop_dict("SELECT * FROM media WHERE path = ?", [str(local)])
    assert failed_row["time_downloaded"] == 100
    assert failed_row["time_subtitle_downloaded"] == 0
    assert failed_row["time_subtitle_modified"] > 0
    assert failed_row["error"] is None
    assert refreshed == []

    monkeypatch.setattr(tube_backend, "_download_subtitles", lambda *_args, **_kwargs: (True, None))
    assert tube_backend.download_subtitles(args, row) is True
    done_row = args.db.pop_dict("SELECT * FROM media WHERE path = ?", [str(local)])
    assert done_row["time_downloaded"] == 100
    assert done_row["time_subtitle_downloaded"] > 0
    assert done_row["time_subtitle_modified"] > 0
    assert done_row["error"] is None
    assert refreshed == [str(local)]


def test_failed_subtitle_attempts_share_download_attempts_and_stop_at_retry_limit(temp_db, monkeypatch):
    db1 = temp_db()
    _create_media_table(db1)
    local = "/tmp/example/capped.mp4"
    with sqlite3.connect(db1) as conn:
        conn.execute(
            """INSERT INTO media (path, webpath, time_created, time_modified, time_deleted, time_downloaded,
            download_attempts, time_subtitle_downloaded, time_subtitle_modified)
            VALUES (?, ?, 1, 100, 0, 100, 0, 0, 0)""",
            [local, URL],
        )

    monkeypatch.setattr("sys.argv", ["download", "--db", db1, "--print"])
    args = download_mod.parse_args()
    args.download_retries = 2

    def selected_paths():
        query, bindings = sqlgroups.construct_download_query(args)
        return [row["path"] for row in args.db.query(query, bindings)]

    assert local in selected_paths()
    db_media.update_subtitle_state(args, local, succeeded=False, now=1)
    assert args.db.pop("SELECT download_attempts FROM media WHERE path = ?", [local]) == 1
    assert local in selected_paths()

    db_media.update_subtitle_state(args, local, succeeded=False, now=2)
    assert args.db.pop("SELECT download_attempts FROM media WHERE path = ?", [local]) == 2
    assert local not in selected_paths()


def test_download_subtitles_counts_missing_video_as_failed_attempt_without_network(tmp_path, monkeypatch):
    db1 = tmp_path / "test.db"
    db1.touch()
    _create_media_table(str(db1))
    missing = str(tmp_path / "gone.mp4")
    args = _media_args(str(db1))
    with args.db.conn:
        args.db.conn.execute(
            """INSERT INTO media (path, webpath, time_downloaded, download_attempts,
            time_subtitle_downloaded, time_subtitle_modified)
            VALUES (?, ?, 100, 0, 0, 0)""",
            [missing, URL],
        )
    row = args.db.pop_dict("SELECT * FROM media WHERE path = ?", [missing])
    monkeypatch.setattr(
        tube_backend,
        "_download_subtitles",
        lambda *_args, **_kwargs: pytest.fail("missing video must not start a subtitle download"),
    )

    assert tube_backend.download_subtitles(args, row) is False
    assert args.db.pop("SELECT download_attempts FROM media WHERE path = ?", [missing]) == 1


def test_build_download_options_keeps_video_phase_independent_of_subtitles(monkeypatch):
    monkeypatch.setattr(tube_backend.web, "browser_headers", lambda _args: {})
    args = SimpleNamespace(
        verbose=0,
        ignore_errors=False,
        cookies_from_browser=None,
        extractor_config={},
        profile=DBType.video,
        subs=True,
        auto_subs=False,
        subtitle_languages=None,
        unk=[],
        prefix="",
    )
    monkeypatch.setattr(tube_backend, "yt_cli_to_api", lambda *_args: {})

    video_opts, _ = tube_backend._build_download_options(  # ruff: ignore[private-member-access]
        args, {}, SimpleNamespace(), {}, include_subtitles=False
    )
    assert "writesubtitles" not in video_opts
    assert "writeautomaticsub" not in video_opts
    assert [pp["key"] for pp in video_opts["postprocessors"]] == ["FFmpegMetadata"]

    subtitle_opts = tube_backend._build_subtitle_fetch_options(  # ruff: ignore[private-member-access]
        args, {}, SimpleNamespace(), {}, retry=True
    )
    assert subtitle_opts["writesubtitles"] is True
    assert subtitle_opts["writeautomaticsub"] is True
    assert subtitle_opts["skip_download"] is True
    assert subtitle_opts["postprocessors"] == []
    assert subtitle_opts["ignoreerrors"] is False

    args.subs = False
    retry_opts = tube_backend._build_subtitle_fetch_options(  # ruff: ignore[private-member-access]
        args, {}, SimpleNamespace(), {}, retry=True
    )
    assert retry_opts["writesubtitles"] is True
    assert retry_opts["writeautomaticsub"] is True


def test_download_add_adds_subtitle_columns_to_existing_media_table(tmp_path, monkeypatch):
    db1 = tmp_path / "legacy.db"
    db1.touch()
    with sqlite3.connect(db1) as conn:
        conn.execute(
            """CREATE TABLE media (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                playlists_id INTEGER,
                path TEXT NOT NULL,
                webpath TEXT,
                time_created INTEGER,
                time_modified INTEGER,
                time_deleted INTEGER,
                time_downloaded INTEGER,
                download_attempts INTEGER,
                error TEXT
            )"""
        )
        conn.execute("INSERT INTO media (path, webpath, time_created, time_modified) VALUES (?, ?, 1, 0)", [URL, URL])
    local = tmp_path / "video.mp4"
    local.write_bytes(b"video")
    args = _media_args(str(db1))
    monkeypatch.setattr(
        db_media.fs_add_metadata,
        "extract_metadata",
        lambda _args, path: {"path": path, "time_downloaded": 100},
    )

    db_media.download_add(args, URL, {"path": URL}, local_path=str(local), subtitles_pending=True)

    row = args.db.pop_dict("SELECT * FROM media WHERE path = ?", [str(local)])
    assert row["time_subtitle_downloaded"] == 0
    assert row["time_subtitle_modified"] == 0


def test_run_subtitle_phase_records_failure_when_phase_raises(tmp_path, monkeypatch):
    args = SimpleNamespace(db=None, simulate=False)
    called = []

    def fail(*_args):
        raise RuntimeError("boom")

    monkeypatch.setattr(tube_backend, "_download_subtitles", fail)
    monkeypatch.setattr(
        tube_backend.db_media,
        "update_subtitle_state",
        lambda _args, path, succeeded: called.append((path, succeeded)),
    )

    assert tube_backend._run_subtitle_phase(args, {}, "/tmp/video.mp4") is False  # ruff: ignore[private-member-access]
    assert called == [("/tmp/video.mp4", False)]
