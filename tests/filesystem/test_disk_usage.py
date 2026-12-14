import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from library.__main__ import library as lb
from library.filesystem import disk_usage, folder_stats
from library.utils import consts
from tests.utils import connect_db_args, v_db

pytestmark = pytest.mark.skipif(consts.IS_WINDOWS, reason="Windows GitHub environment sometimes C:\\ sometimes D:\\")

platform = "linux"
if consts.IS_WINDOWS:
    platform = "windows"
elif consts.IS_MAC:
    platform = "mac"


def test_disk_usage(assert_unchanged, capsys):
    lb(["du", "--db", v_db, "-td", "--parents", "--depth=2", "--to-json"])
    captured = capsys.readouterr().out
    assert_unchanged(
        [json.loads(line) for line in captured.strip().split("\n")], basename=f"test_disk_usage.{platform}"
    )


def test_disk_usage_min_depth(capsys):
    from pathlib import Path

    lb(["du", "--db", v_db, "-td", "--parents", "--min-depth=3", "--to-json"])
    paths = {json.loads(line)["path"] for line in capsys.readouterr().out.strip().split("\n")}

    cwd = Path.cwd()
    depth_2 = Path(*cwd.parts[:2]).as_posix() + "/"
    depth_3 = Path(*cwd.parts[:3]).as_posix() + "/"

    assert depth_2 not in paths
    assert depth_3 in paths


def test_disk_usage_exclude_dirs_parses(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.argv", ["du", str(tmp_path), "--exclude-dir", "cache", "build"])

    args = disk_usage.parse_args()

    assert args.exclude_dirs == ["cache", "build"]


def test_disk_usage_excludes_directories_recursively(tmp_path, capsys):
    excluded = tmp_path / "excluded"
    excluded.mkdir()
    (excluded / "nested.txt").write_text("excluded")
    (tmp_path / "excluded.txt").write_text("included")
    included = tmp_path / "included"
    included.mkdir()
    (included / "excluded.txt").write_text("included")

    lb(["du", str(tmp_path), "--exclude-dir", "excluded", "--files-only", "--to-json"])

    paths = {json.loads(line)["path"] for line in capsys.readouterr().out.strip().splitlines()}
    assert paths == {str(tmp_path / "excluded.txt"), str(included / "excluded.txt")}


def test_folder_stats_refreshes_after_media_change(temp_db):
    args = connect_db_args(temp_db())
    args.db.execute(
        """
        CREATE TABLE media (
            path TEXT NOT NULL,
            size INTEGER,
            duration INTEGER,
            time_deleted INTEGER
        )
        """
    )
    args.db.conn.executemany(
        "INSERT INTO media (path, size, duration, time_deleted) VALUES (?, ?, ?, ?)",
        [
            ("/root/a/file1.mp4", 1, 2, 0),
            ("/root/a/file1.mp4", 1, 2, 0),  # same path in another playlist
            ("/root/a/deep/file2.mp4", 2, 3, 0),
            ("/root/a/deleted.mp4", 100, 100, 1),
        ],
    )

    assert folder_stats.ensure(args.db)
    folder_stats.refresh_if_needed(args.db)
    stats = args.db.pop_dict("SELECT * FROM folder_stats WHERE parent = ?", ["/root/a"])
    assert stats["file_count"] == 2
    assert stats["direct_file_count"] == 1
    assert stats["total_size"] == 3
    assert stats["folder_count"] == 1

    args.db.execute("UPDATE media SET size = 7 WHERE path = ?", ["/root/a/file1.mp4"])
    assert args.db.pop("SELECT dirty FROM folder_stats_meta WHERE id = 1") == 1

    folder_stats.refresh_if_needed(args.db)
    assert args.db.pop("SELECT total_size FROM folder_stats WHERE parent = ?", ["/root/a"]) == 9


def test_disk_usage_scans_relative_path_without_db(tmp_path, monkeypatch, capsys):
    data = tmp_path / "data"
    data.mkdir()
    (data / "f1.txt").write_bytes(b"x" * 5)
    (data / "f2.bin").write_bytes(b"x" * 7)
    monkeypatch.chdir(tmp_path)

    lb(["fs", "usage", "data", "--to-json"])

    rows = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert {Path(row["path"]) for row in rows} == {Path("data/f1.txt"), Path("data/f2.bin")}


def test_disk_usage_defaults_to_current_directory(tmp_path, monkeypatch, capsys, mock_stdin):
    data = tmp_path / "data"
    data.mkdir()
    (data / "f1.txt").write_bytes(b"x" * 5)
    monkeypatch.chdir(tmp_path)

    with mock_stdin(""):
        lb(["fs", "usage", "--to-json"])

    rows = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert {Path(row["path"]) for row in rows} == {Path("data/f1.txt")}


def test_disk_usage_reads_json_rows_without_db(tmp_path, capsys, mock_stdin):
    path = tmp_path / "a.txt"
    path.write_bytes(b"123")

    with mock_stdin(json.dumps({"path": str(path), "size": 3}) + "\n"):
        lb(["fs", "usage", "--from-json", "--to-json"])

    rows = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert [row["path"] for row in rows] == [str(path)]


def test_disk_usage_groups_json_rows_by_extension(tmp_path, capsys, mock_stdin):
    path = tmp_path / "a.txt"
    path.write_text("abc")

    with mock_stdin(json.dumps({"path": str(path), "size": 3}) + "\n"):
        lb(["fs", "usage", "--from-json", "--group-by-extensions", "--to-json"])

    rows = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert [row["path"] for row in rows] == ["txt"]


def test_extensions_sort_by_size_then_count():
    args = SimpleNamespace(
        data=[
            {"path": "/root/a.mp4", "size": 100},
            {"path": "/root/b.mp4", "size": 100},
            {"path": "/root/a.gif", "size": 50},
            {"path": "/root/b.gif", "size": 50},
            {"path": "/root/c.gif", "size": 100},
            {"path": "/root/a.jpg", "size": 300},
        ],
        cwd=None,
        sort_groups_by=None,
    )

    result = disk_usage.get_subset_group_by_extensions(args)

    assert [item["path"] for item in result] == ["jpg", "gif", "mp4"]
