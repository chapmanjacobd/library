import sys
from pathlib import Path
from types import SimpleNamespace

from library.filesystem.torrents import trackers_remove


def test_remove_trackers_keeps_allowed_announce_urls(tmp_path, monkeypatch):
    torrent_file = tmp_path / "sample.torrent"
    torrent_file.write_bytes(b"encoded")
    data = {
        b"announce": b"https://remove.example/announce",
        b"announce-list": [
            [b"https://keep.example/announce", b"https://remove.example/announce"],
        ],
    }
    written = []
    fake_lt = SimpleNamespace(
        bdecode=lambda _raw: data,
        bencode=lambda _value: b"encoded",
    )
    monkeypatch.setitem(sys.modules, "libtorrent", fake_lt)
    monkeypatch.setattr(Path, "write_bytes", lambda self, value: written.append((self, value)))

    trackers_remove.remove_trackers(torrent_file, {b"https://keep.example/announce"})

    assert b"announce" not in data
    assert data[b"announce-list"] == [[b"https://keep.example/announce"]]
    assert written == [(torrent_file, b"encoded")]
