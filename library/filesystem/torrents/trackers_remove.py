from pathlib import Path

from library import usage
from library.filesystem.torrents.dump import gen_torrents
from library.utils import arggroups, argparse_utils


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_trackers_remove)
    parser.add_argument("--allowed", default=[], action=argparse_utils.ArgparseList)
    arggroups.debug(parser)
    parser.add_argument("paths", nargs="+", help="Path(s) to torrent files")
    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def remove_trackers(path, allowed: set[bytes], *, simulate: bool = False) -> None:
    import libtorrent as lt

    torrent_data = lt.bdecode(Path(path).read_bytes())

    if b"announce-list" in torrent_data:
        filtered_announce_list = []
        for tier in torrent_data[b"announce-list"]:
            new_tier = [tracker_url for tracker_url in tier if tracker_url in allowed]
            if new_tier:
                filtered_announce_list.append(new_tier)
        torrent_data[b"announce-list"] = filtered_announce_list

    if b"announce" in torrent_data and torrent_data[b"announce"] not in allowed:
        del torrent_data[b"announce"]

    if simulate:
        return
    Path(path).write_bytes(lt.bencode(torrent_data))


def torrents_trackers_remove() -> None:
    args = parse_args()
    allowed = {tracker.encode("utf-8") for tracker in args.allowed}
    for torrent_file in gen_torrents(args.paths):
        remove_trackers(torrent_file, allowed, simulate=args.simulate)
