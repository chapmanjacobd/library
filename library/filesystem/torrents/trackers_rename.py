from pathlib import Path

from library import usage
from library.filesystem.torrents.dump import gen_torrents
from library.utils import arggroups, argparse_utils


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_trackers_rename)
    parser.add_argument(
        "--replace",
        "--rename",
        default=[],
        action=argparse_utils.ArgparseList,
        help="Substring replacements in the form OLD=NEW",
    )
    arggroups.debug(parser)
    parser.add_argument("paths", nargs="+", help="Path(s) to torrent files")
    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def parse_replacements(items) -> list[tuple[bytes, bytes]]:
    replacements = []
    for item in items:
        if "=" not in item:
            message = f"Invalid --replace value: {item} (expected OLD=NEW)"
            raise ValueError(message)
        old, new = item.split("=", 1)
        replacements.append((old.encode("utf-8"), new.encode("utf-8")))
    return replacements


def rewrite_url(url: bytes, replacements: list[tuple[bytes, bytes]]) -> tuple[bytes, bytes]:
    original = url
    for old, new in replacements:
        if old in url:
            url = url.replace(old, new)
    return original, url


def _rewrite_announce_list(torrent_data, replacements):
    changes = []
    if b"announce-list" in torrent_data:
        new_announce_list = []
        for tier in torrent_data[b"announce-list"]:
            new_tier = []
            for tracker_url in tier:
                old_url, new_url = rewrite_url(tracker_url, replacements)
                if old_url != new_url:
                    changes.append(
                        (
                            old_url.decode("utf-8", "replace"),
                            new_url.decode("utf-8", "replace"),
                        )
                    )
                new_tier.append(new_url)
            new_announce_list.append(new_tier)
        torrent_data[b"announce-list"] = new_announce_list
    return changes


def _rewrite_announce(torrent_data, replacements):
    if b"announce" not in torrent_data:
        return []
    old_url, new_url = rewrite_url(torrent_data[b"announce"], replacements)
    torrent_data[b"announce"] = new_url
    if old_url == new_url:
        return []
    return [(old_url.decode("utf-8", "replace"), new_url.decode("utf-8", "replace"))]


def rewrite_trackers(path, replacements, *, simulate: bool = False) -> list[tuple[str, str]]:
    import libtorrent as lt

    torrent_data = lt.bdecode(Path(path).read_bytes())

    changes = _rewrite_announce_list(torrent_data, replacements)
    changes.extend(_rewrite_announce(torrent_data, replacements))
    if not changes:
        return changes

    print(f"\n{path}")
    for old, new in changes:
        print(f"  {old}")
        print(f"    -> {new}")

    if not simulate:
        Path(path).write_bytes(lt.bencode(torrent_data))
    return changes


def torrents_trackers_rename() -> None:
    args = parse_args()
    replacements = parse_replacements(args.replace)
    for torrent_file in gen_torrents(args.paths):
        rewrite_trackers(torrent_file, replacements, simulate=args.simulate)
