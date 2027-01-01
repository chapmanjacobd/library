import os

from library import usage
from library.torrent import torrents_info, torrents_start
from library.utils import arggroups, argparse_utils


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_file_priority)
    arggroups.qBittorrent(parser)
    parser.add_argument("--priority", type=int, default=0, help="File priority to assign (default: 0)")
    arggroups.debug(parser)

    arggroups.paths_or_stdin(parser)
    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def normalize(path: str) -> str:
    return os.path.normpath(os.path.realpath(path))


def matching_file_indexes(torrent, input_paths: set[str]) -> list[int]:
    t_folders = {normalize(p) for p in (torrent.save_path, torrent.download_path, torrent.content_path) if p}

    matched_indexes = []
    for file in torrents_info.torrent_files(torrent):
        for base in t_folders:
            full_path = os.path.join(base, file.name)
            if full_path in input_paths:
                matched_indexes.append(file.index)
                break
    return matched_indexes


def torrents_file_priority() -> None:
    args = parse_args()
    input_paths = {normalize(p) for p in args.paths}

    qbt_client = torrents_start.start_qBittorrent(args)
    torrents = [t for t in qbt_client.torrents_info() if not t.state_enum.is_complete]

    for torrent in torrents:
        matched_indexes = matching_file_indexes(torrent, input_paths)
        if matched_indexes:
            print(torrent.name, "matched", len(matched_indexes), "files")
            qbt_client.torrents_file_priority(
                torrent_hash=torrent.hash, file_ids=matched_indexes, priority=args.priority
            )
