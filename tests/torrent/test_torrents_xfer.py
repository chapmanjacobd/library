from types import SimpleNamespace

from library.torrent.torrents_xfer import transfer_lines


def test_transfer_lines_formats_speeds_limits_and_totals():
    transfer = SimpleNamespace(
        connection_status="connected",
        dl_info_speed=1024,
        dl_rate_limit=2048,
        dl_info_data=1024 * 1024,
        up_info_speed=512,
        up_rate_limit=0,
        up_info_data=2048,
    )

    assert transfer_lines(transfer) == [
        "CONNECTED",
        "DL 1.0KiB/s [2.0KiB/s] (1.0MiB)",
        "UP 512Bytes/s  (2.0KiB)",
    ]
