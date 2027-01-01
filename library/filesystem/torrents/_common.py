import os
from pathlib import Path


def load_torrent(path: Path):
    import libtorrent as lt

    torrent = lt.torrent_info(str(path))
    metadata = lt.bdecode(torrent.info_section())
    source = metadata.get(b"source")
    torrent.source = os.fsdecode(source) if source else None
    return torrent


def torrent_files(path: Path) -> list[str]:
    storage = load_torrent(path).files()
    return [storage.file_path(index) for index in range(storage.num_files())]
