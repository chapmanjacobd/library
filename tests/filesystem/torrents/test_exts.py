from types import SimpleNamespace

from library.filesystem.torrents import exts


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
