from library import usage
from library.torrent import torrents_info, torrents_start
from library.utils import arggroups, argparse_utils, strings
from library.utils.log_utils import log

EXPLICIT_DELETION_ERRORS = [
    "has been deleted",
    "torrent deleted",
    "unregistered torrent",
    "torrent not registered",
    "infohash not found",
    "torrent not found",
    "invalid torrent",
]

NOT_IN_HISTORY_ERRORS = [
    "not found in your history",
    "not authorized for use with this tracker",
    "not registered or allowed on this tracker",
]


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_trumped)
    arggroups.qBittorrent(parser)
    parser.add_argument("--tag", default="library-tracker-deleted", help="Tag to apply to matching torrents")
    arggroups.debug(parser)

    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def has_explicit_deletion_error(t) -> bool:
    for tracker, msg in torrents_info.get_error_messages(t):
        if any(s in msg.lower() for s in NOT_IN_HISTORY_ERRORS):
            return False

        if any(s in msg.lower() for s in EXPLICIT_DELETION_ERRORS):
            print(strings.percent(t.progress), t.name)
            print("     ", msg, tracker["url"])
            print("     ", t.comment)
            return True

    return False


def is_trumped_torrent(t) -> bool:
    if not t.state_enum.is_complete and (
        t.state_enum.is_stopped or t.state_enum.is_errored or t.state_enum.is_checking or "queued" in t.state
    ):
        return False

    return has_explicit_deletion_error(t)


def torrents_trumped() -> None:
    args = parse_args()

    import qbittorrentapi

    qbt_client = torrents_start.start_qBittorrent(args)
    torrents = qbt_client.torrents_info()

    for torrent in torrents:
        try:
            if is_trumped_torrent(torrent):
                qbt_client.torrents_add_tags([args.tag], torrent_hashes=[torrent.hash])
        except (qbittorrentapi.APIConnectionError, ConnectionRefusedError):
            log.error("ConnectionError: skipping %s", torrent.name)
