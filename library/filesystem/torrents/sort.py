import shutil
from pathlib import Path

from library import usage
from library.filesystem.torrents._common import load_torrent
from library.utils import arggroups, argparse_utils


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_sort)
    parser.add_argument("torrent_folder", help="Folder containing torrent files")
    parser.add_argument("files_folder", help="Folder containing downloaded files")
    arggroups.debug(parser)
    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def check_torrents(torrent_folder: Path, files_folder: Path) -> None:
    for torrent_file in torrent_folder.glob("*.torrent"):
        torrent = load_torrent(torrent_file)
        storage = torrent.files()

        no_files_exist = True
        all_files_exist = True
        for index in range(storage.num_files()):
            path = files_folder / storage.file_path(index)
            if path.exists() and path.stat().st_size > 0:
                no_files_exist = False
            else:
                all_files_exist = False

        if all_files_exist:
            state = "complete"
        elif no_files_exist:
            state = "new"
        else:
            state = "partial"
        destination = torrent_folder / ".." / state
        destination.mkdir(exist_ok=True)
        shutil.move(torrent_file, destination / torrent_file.name)


def torrents_sort() -> None:
    args = parse_args()
    check_torrents(Path(args.torrent_folder), Path(args.files_folder))
