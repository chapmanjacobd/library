import sys
from types import SimpleNamespace

from library.torrent import torrent_audit
from library.torrent.torrent_audit import audit_torrents


def test_parse_args_accepts_short_exclude_alias(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["library", "-E", "/excluded/root", "--dirs"])

    args = torrent_audit.parse_args()

    assert args.exclude == ["/excluded/root"]
    assert args.dirs is True


def test_parse_args_splits_comma_separated_exclude_paths(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["library", "-E", "/first,/second", "-E", "/third"])

    args = torrent_audit.parse_args()

    assert args.exclude == ["/first", "/second", "/third"]


def test_audit_torrents_reports_duplicate_and_orphan_files(tmp_path):
    root = tmp_path / "seeding"
    root.mkdir()
    (root / "shared.mkv").write_text("shared")
    (root / "orphan.mkv").write_text("orphan")

    torrents = [
        SimpleNamespace(name="one", save_path=str(root), download_path=None, content_path=None),
        SimpleNamespace(name="two", save_path=str(root), download_path=None, content_path=None),
    ]
    files = {
        "one": [SimpleNamespace(name="shared.mkv")],
        "two": [SimpleNamespace(name="shared.mkv")],
    }

    result = audit_torrents(torrents, file_getter=lambda torrent: files[torrent.name])

    assert list(result["duplicates"]) == [root / "shared.mkv"]
    assert result["duplicates"][root / "shared.mkv"] == {"one", "two"}
    assert result["orphans"] == [root / "orphan.mkv"]


def test_audit_torrents_reports_files_matched_across_multiple_roots(tmp_path):
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    first_root.mkdir()
    second_root.mkdir()
    (first_root / "one.mkv").write_text("one")
    (second_root / "two.mkv").write_text("two")

    torrent = SimpleNamespace(
        name="split",
        hash="split-hash",
        save_path=str(first_root),
        download_path=str(second_root),
        content_path=None,
    )
    files = [
        SimpleNamespace(name="one.mkv"),
        SimpleNamespace(name="two.mkv"),
    ]

    result = audit_torrents([torrent], file_getter=lambda _torrent: files)

    assert result["multi_root"] == {
        "split-hash": {first_root.resolve(): 1, second_root.resolve(): 1},
    }


def test_audit_torrents_reports_excluded_root_details(tmp_path):
    excluded_root = tmp_path / "seeding"
    included_root = tmp_path / "other"
    excluded_root.mkdir()
    included_root.mkdir()
    (included_root / "file.mkv").write_text("file")
    torrent = SimpleNamespace(
        name="Excluded torrent",
        hash="excluded-hash",
        save_path=str(excluded_root),
        download_path=str(included_root),
        content_path=None,
    )

    result = audit_torrents(
        [torrent],
        excluded=[str(excluded_root)],
        file_getter=lambda _torrent: [SimpleNamespace(name="file.mkv")],
    )

    assert result["excluded"] == [
        {
            "torrent": "Excluded torrent",
            "torrent_key": "excluded-hash",
            "excluded_root": excluded_root.resolve(),
            "save_path": str(excluded_root),
            "download_path": str(included_root),
            "content_path": None,
        }
    ]
    assert result["scanned_roots"] == [included_root.resolve()]
    assert result["orphans"] == []


def test_torrent_audit_cli_prints_excluded_root_diagnostics(monkeypatch, tmp_path, capsys):
    excluded_root = tmp_path / "seeding"
    included_root = tmp_path / "other"
    excluded_root.mkdir()
    included_root.mkdir()
    (included_root / "file.mkv").write_text("file")
    torrent = SimpleNamespace(
        name="Excluded torrent",
        hash="excluded-hash",
        save_path=str(excluded_root),
        download_path=str(included_root),
        content_path=None,
    )
    monkeypatch.setattr(torrent_audit, "parse_args", lambda: SimpleNamespace(exclude=[str(excluded_root)], dirs=False))
    monkeypatch.setattr(
        torrent_audit.torrents_start,
        "start_qBittorrent",
        lambda _args: SimpleNamespace(torrents_info=lambda: [torrent]),
    )
    monkeypatch.setattr(
        torrent_audit.torrents_info,
        "torrent_files",
        lambda _torrent: [SimpleNamespace(name="file.mkv")],
    )

    torrent_audit.torrent_audit()

    output = capsys.readouterr().out
    assert "EXCLUDED" in output
    assert "Excluded torrent" in output
    assert str(excluded_root.resolve()) in output
    assert f"save_path={excluded_root}" in output
    assert f"download_path={included_root}" in output


def test_torrent_audit_cli_prints_orphans_to_stderr_without_creating_files(monkeypatch, tmp_path, capsys):
    root = tmp_path / "seeding"
    root.mkdir()
    orphan = root / "orphan.mkv"
    orphan.write_text("orphan")
    torrent = SimpleNamespace(
        name="one",
        hash="one-hash",
        save_path=str(root),
        download_path=None,
        content_path=None,
    )
    monkeypatch.setattr(torrent_audit, "parse_args", lambda: SimpleNamespace(exclude=[], dirs=False))
    monkeypatch.setattr(
        torrent_audit.torrents_start,
        "start_qBittorrent",
        lambda _args: SimpleNamespace(torrents_info=lambda: [torrent]),
    )
    monkeypatch.setattr(torrent_audit.torrents_info, "torrent_files", lambda _torrent: [])
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    monkeypatch.chdir(workdir)

    torrent_audit.torrent_audit()

    captured = capsys.readouterr()
    assert "ORPHANS\t1" in captured.out
    assert "ORPHAN\t" not in captured.out
    assert "ORPHAN\t" in captured.err
    assert str(orphan.resolve()) in captured.err
    assert list(workdir.iterdir()) == []


def test_audit_torrents_scans_shared_roots_once(tmp_path, monkeypatch):
    root = tmp_path / "seeding"
    root.mkdir()
    (root / "shared.mkv").write_text("shared")
    torrents = [
        SimpleNamespace(name="one", save_path=str(root), download_path=None, content_path=None),
        SimpleNamespace(name="two", save_path=str(root), download_path=None, content_path=None),
    ]
    files = {
        "one": [SimpleNamespace(name="shared.mkv")],
        "two": [SimpleNamespace(name="shared.mkv")],
    }
    calls = []
    original = torrent_audit.filesystem_files

    def tracked(root_path):
        calls.append(root_path)
        return original(root_path)

    monkeypatch.setattr(torrent_audit, "filesystem_files", tracked)

    result = audit_torrents(torrents, file_getter=lambda torrent: files[torrent.name])

    assert calls == [root.resolve()]
    assert result["orphans"] == []


def test_audit_torrents_skips_symlinked_files(tmp_path):
    root = tmp_path / "seeding"
    root.mkdir()
    outside = tmp_path / "outside.mkv"
    outside.write_text("outside")
    (root / "shared.mkv").write_text("shared")
    (root / "link.mkv").symlink_to(outside)
    torrent = SimpleNamespace(name="one", save_path=str(root), download_path=None, content_path=None)

    result = audit_torrents([torrent], file_getter=lambda _torrent: [SimpleNamespace(name="shared.mkv")])

    assert result["orphans"] == []


def test_dirs_only_prints_existing_roots_without_scanning(monkeypatch, tmp_path, capsys):
    existing = tmp_path / "existing"
    existing.mkdir()
    missing = tmp_path / "missing"
    torrent = SimpleNamespace(name="one", save_path=str(existing), download_path=str(missing), content_path=None)
    monkeypatch.setattr(
        torrent_audit,
        "parse_args",
        lambda: SimpleNamespace(exclude=[], dirs=True),
    )
    monkeypatch.setattr(
        torrent_audit.torrents_start,
        "start_qBittorrent",
        lambda _args: SimpleNamespace(torrents_info=lambda: [torrent]),
    )

    def fail_scan(_root):
        raise AssertionError("--dirs should not scan filesystem")

    monkeypatch.setattr(torrent_audit, "filesystem_files", fail_scan)

    torrent_audit.torrent_audit()

    assert capsys.readouterr().out.splitlines() == [str(existing.resolve())]
