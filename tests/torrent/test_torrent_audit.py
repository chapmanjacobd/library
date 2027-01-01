from types import SimpleNamespace

from library.torrent.torrent_audit import audit_torrents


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
