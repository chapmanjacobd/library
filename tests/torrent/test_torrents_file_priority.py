from pathlib import Path
from types import SimpleNamespace

from library.torrent import torrents_file_priority


def test_matching_file_indexes_matches_paths_under_save_path(tmp_path, monkeypatch):
    save_path = tmp_path / "downloads"
    save_path.mkdir()
    target = save_path / "one.mkv"
    target.write_bytes(b"x")
    other = save_path / "two.mkv"
    other.write_bytes(b"x")

    torrent = SimpleNamespace(save_path=str(save_path), download_path=None, content_path=str(target))
    monkeypatch.setattr(
        torrents_file_priority.torrents_info,
        "torrent_files",
        lambda _torrent: [
            SimpleNamespace(index=0, name="one.mkv"),
            SimpleNamespace(index=1, name="two.mkv"),
        ],
    )

    matches = torrents_file_priority.matching_file_indexes(
        torrent, {torrents_file_priority.normalize(str(target))}
    )

    assert matches == [0]
    assert Path(torrent.content_path).exists()
