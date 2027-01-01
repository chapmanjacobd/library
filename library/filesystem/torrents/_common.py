from pathlib import Path


def load_torrent(path: Path):
    from torrentool.api import Torrent

    return Torrent.from_file(path)


def torrent_files(path: Path) -> list[object]:
    return list(load_torrent(path).files)
