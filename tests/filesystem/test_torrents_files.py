from types import SimpleNamespace

from library.filesystem.torrents import exts, sort


def test_count_extensions_counts_suffixes_across_torrent_files(tmp_path, monkeypatch):
    first = tmp_path / "one.torrent"
    second = tmp_path / "two.torrent"
    first.write_bytes(b"x")
    second.write_bytes(b"x")
    files = {
        first: [SimpleNamespace(name="a.mkv"), SimpleNamespace(name="b.srt")],
        second: [SimpleNamespace(name="c.mkv")],
    }
    monkeypatch.setattr(exts, "torrent_files", lambda path: files[path])

    counts = exts.count_extensions([tmp_path])

    assert counts == {".mkv": 2, ".srt": 1}


def test_check_torrents_moves_complete_partial_and_new(tmp_path, monkeypatch):
    torrent_dir = tmp_path / "torrents"
    files_dir = tmp_path / "files"
    torrent_dir.mkdir()
    files_dir.mkdir()
    (files_dir / "present.mkv").write_bytes(b"ready")
    torrents = {
        "complete.torrent": ["present.mkv"],
        "new.torrent": ["missing.mkv"],
        "partial.torrent": ["present.mkv", "missing.mkv"],
    }
    for name in torrents:
        (torrent_dir / name).write_bytes(b"x")
    monkeypatch.setattr(
        sort,
        "load_torrent",
        lambda path: SimpleNamespace(
            files=[SimpleNamespace(name=name) for name in torrents[path.name]]
        ),
    )

    sort.check_torrents(torrent_dir, files_dir)

    assert sorted(p.name for p in (tmp_path / "complete").glob("*.torrent")) == ["complete.torrent"]
    assert sorted(p.name for p in (tmp_path / "partial").glob("*.torrent")) == ["partial.torrent"]
    assert sorted(p.name for p in (tmp_path / "new").glob("*.torrent")) == ["new.torrent"]
