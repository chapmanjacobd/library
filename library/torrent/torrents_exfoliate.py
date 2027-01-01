from datetime import datetime, timedelta, timezone

from library import usage
from library.torrent import torrents_start
from library.utils import arggroups, argparse_utils, strings

LOW_PROGRESS_THRESHOLD = 0.1


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_exfoliate)
    arggroups.qBittorrent(parser)
    parser.add_argument("--tag", default="library-stalled", help="Tag to apply to matching torrents")
    arggroups.debug(parser)

    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def is_dead_torrent(t, now: datetime | None = None) -> bool:
    if (
        t.state_enum.is_complete
        or t.state_enum.is_stopped
        or t.state_enum.is_errored
        or t.state_enum.is_checking
        or "queued" in t.state
    ):
        return False

    current_time = now or datetime.now(timezone.utc)

    last_activity = (
        datetime.fromtimestamp(t.last_activity, tz=timezone.utc) if t.last_activity is not None else None
    )
    time_active = timedelta(seconds=t.time_active)

    no_peers = (
        t.progress == 0
        and (t.num_complete == 0 and t.num_incomplete == 0)
        and (last_activity is None or current_time - last_activity > timedelta(days=31))
    )
    low_progress = (t.progress < LOW_PROGRESS_THRESHOLD) and (time_active > timedelta(days=46))
    stuck = (t.progress >= LOW_PROGRESS_THRESHOLD) and (time_active > timedelta(days=61))

    return no_peers or low_progress or stuck


def torrents_exfoliate() -> None:
    args = parse_args()

    qbt_client = torrents_start.start_qBittorrent(args)
    torrents = [t for t in qbt_client.torrents_info() if is_dead_torrent(t)]
    for torrent in torrents:
        print(strings.percent(torrent.progress), torrent.name, torrent.comment)
        qbt_client.torrents_add_tags([args.tag], torrent_hashes=[torrent.hash])
