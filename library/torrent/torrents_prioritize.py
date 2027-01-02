from library import usage
from library.text import regex_sort
from library.torrent import torrents_info, torrents_start
from library.utils import arggroups, argparse_utils, iterables
from library.utils.pd_utils import rank_dataframe

PROGRESS_THRESHOLD = 0.03
REMAINING_STEP_BYTES = 3_719_453_952
UNKNOWN_ETA_SECONDS = 8_640_000
MIN_DOWNLOADABLE_AVAILABILITY = 1


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_prioritize)
    arggroups.qBittorrent(parser)
    arggroups.text_filtering(parser)
    arggroups.regex_sort(parser)
    arggroups.debug(parser)

    args = parser.parse_args()
    arggroups.regex_sort_post(args)
    arggroups.args_post(args, parser)
    return args


def collect_media(qbt_client):
    torrents = qbt_client.torrents_info(tag="library")
    print(len(torrents), "total")
    torrents = [t for t in torrents if not t.state_enum.is_complete]
    print(len(torrents), "downloading")

    return [
        {
            "name": torrent.name,
            "hash": torrent.hash,
            "progress": torrent.progress,
            "remaining": torrent.amount_left,
            "availability": torrent.availability,
            "download_speed": torrent.dlspeed,
            "eta": torrent.eta if torrent.eta < UNKNOWN_ETA_SECONDS else None,
            "num_complete": torrent.num_complete,
            "num_leechs": torrent.num_leechs,
            "num_files": len(torrents_info.torrent_files(torrent)),
            "tracker": torrents_info.qbt_get_tracker(qbt_client, torrent),
            "private": torrent.private,
        }
        for torrent in torrents
    ]


def sort_media(args, media):
    import pandas as pd

    media = list(regex_sort.sort_dicts(args, media, search_columns=["name", "tracker"]))
    media = iterables.list_dict_value_counts(media, "tracker")
    df = pd.DataFrame(media)
    df = rank_dataframe(
        df,
        column_weights={
            "download_speed": {"weight": 3, "direction": "desc"},
            "eta": {"weight": 2},
            "num_complete": {"weight": 3},
            "num_leechs": {"weight": 4, "direction": "desc"},
            "remaining": {"bin": 4, "weight": 3},
            "num_files": {"weight": 2, "direction": "desc"},
            "tracker_count": {"bin": 6, "weight": 2},
            "progress": {"bin": 8, "weight": 1, "direction": "desc"},
        },
    )
    media = df.to_dict("records")
    return sorted(
        media,
        key=lambda d: (
            d["progress"] > 0,
            d["progress"] > PROGRESS_THRESHOLD,
            d["private"],
            d["remaining"] < REMAINING_STEP_BYTES // 16,
            d["remaining"] < REMAINING_STEP_BYTES // 4,
            d["remaining"] < REMAINING_STEP_BYTES,
            d["remaining"] < REMAINING_STEP_BYTES * 4,
            d["remaining"] < REMAINING_STEP_BYTES * 16,
            d["availability"] >= MIN_DOWNLOADABLE_AVAILABILITY,
        ),
        reverse=True,
    )


def torrents_prioritize() -> None:
    args = parse_args()

    qbt_client = torrents_start.start_qBittorrent(args)
    media = collect_media(qbt_client)
    for d in sort_media(args, media):
        qbt_client.torrents_bottom_priority(torrent_hashes=[d["hash"]])
