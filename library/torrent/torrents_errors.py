from library import usage
from library.torrent import torrents_info, torrents_start
from library.utils import arggroups, argparse_utils, consts, iterables, printing, strings

MAX_ETA_SECONDS = 8_640_000


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_errors)
    arggroups.qBittorrent(parser)
    arggroups.qBittorrent_torrents(parser)
    arggroups.debug(parser)

    args = parser.parse_args()
    arggroups.args_post(args, parser)
    arggroups.qBittorrent_torrents_post(args)
    return args


def error_rows(error_torrents, *, file_counts: bool = False, verbose: int = 0):
    def shorten(value, width):
        return value if verbose >= consts.LOG_INFO else strings.shorten(value, width)

    rows = [
        {
            "state": torrent.state,
            "name": shorten(torrent.name, width=40),
            "progress": strings.percent(torrent.progress),
            "eta": strings.duration_short(torrent.eta) if torrent.eta < MAX_ETA_SECONDS else None,
            "remaining": strings.file_size(torrent.amount_left) if torrent.amount_left > 0 else None,
            "files": len(torrents_info.torrent_files(torrent)) if file_counts else None,
            "tracker_msg": "; ".join(msg for _tr, msg in torrents_info.get_error_messages(torrent)),
            "path": torrent.content_path if verbose >= consts.LOG_INFO else None,
        }
        for torrent in error_torrents
    ]
    return list(iterables.list_dict_filter_bool(rows))


def torrents_errors() -> None:
    args = parse_args()
    qbt_client = torrents_start.start_qBittorrent(args)
    torrents = qbt_client.torrents_info()
    torrents_info.qbt_enhance_torrents(qbt_client, torrents)
    torrents = torrents_info.filter_torrents(args, torrents)

    error_torrents = [t for t in torrents if t.state_enum.is_errored]
    error_torrents = sorted(
        error_torrents, key=lambda t: (t.amount_left == t.total_size, t.eta, t.amount_left), reverse=True
    )
    if error_torrents:
        print("Error Torrents")
        printing.table(error_rows(error_torrents, file_counts=args.file_counts, verbose=args.verbose))
        print()
