from collections import Counter
from pathlib import Path

from library import usage
from library.filesystem.torrents._common import torrent_files
from library.utils import arggroups, argparse_utils


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_exts)
    arggroups.debug(parser)
    arggroups.paths_or_stdin(parser)
    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def count_extensions(paths) -> Counter:
    torrent_paths: list[Path] = []
    for value in paths:
        path = Path(value)
        if path.is_dir():
            torrent_paths.extend(path.glob("*.torrent"))
        else:
            torrent_paths.append(path)

    exts = Counter()
    for torrent_file in torrent_paths:
        for file in torrent_files(torrent_file):
            exts[Path(file.name).suffix] += 1
    return exts


def torrents_exts() -> None:
    args = parse_args()
    print(count_extensions(args.paths))
