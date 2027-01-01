import os
from collections import defaultdict

from library import usage
from library.torrent import torrents_info, torrents_start
from library.utils import arggroups, argparse_utils


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_file_counts)
    parser.add_argument("--folders", action="store_true", help="Group by dirname")
    arggroups.qBittorrent(parser)
    arggroups.debug(parser)

    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def file_count_lines(torrents, *, folders: bool = False):
    if folders:
        for torrent in torrents:
            folder_groups = defaultdict(list)
            for file in torrents_info.torrent_files(torrent):
                folder_name = os.path.dirname(file.name)
                folder_groups[folder_name].append(file.size)

            for files_size in folder_groups.values():
                yield f"{sum(files_size)}\t{len(files_size)}"
    else:
        for torrent in torrents:
            yield f"{torrent.total_size}\t{len(torrents_info.torrent_files(torrent))}"


def torrents_file_counts() -> None:
    args = parse_args()
    qbt_client = torrents_start.start_qBittorrent(args)
    torrents = qbt_client.torrents_info()
    for line in file_count_lines(torrents, folders=args.folders):
        print(line)
