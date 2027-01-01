from library import usage
from library.torrent import torrents_start
from library.utils import arggroups, argparse_utils, strings


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_xfer)
    arggroups.qBittorrent(parser)
    arggroups.debug(parser)

    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def transfer_lines(transfer) -> list[str]:
    dl_speed = strings.file_size(transfer.dl_info_speed)
    dl_limit = f"[{strings.file_size(transfer.dl_rate_limit)}/s]" if transfer.dl_rate_limit > 0 else ""
    dl_d = strings.file_size(transfer.dl_info_data)

    up_speed = strings.file_size(transfer.up_info_speed)
    up_limit = f"[{strings.file_size(transfer.up_rate_limit)}/s]" if transfer.up_rate_limit > 0 else ""
    up_d = strings.file_size(transfer.up_info_data)

    return [
        transfer.connection_status.upper(),
        f"DL {dl_speed}/s {dl_limit} ({dl_d})",
        f"UP {up_speed}/s {up_limit} ({up_d})",
    ]


def torrents_xfer() -> None:
    args = parse_args()
    qbt_client = torrents_start.start_qBittorrent(args)
    print("\n".join(transfer_lines(qbt_client.transfer_info())))
