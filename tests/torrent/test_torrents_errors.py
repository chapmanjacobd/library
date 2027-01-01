from types import SimpleNamespace

from library.torrent import torrents_errors


def test_error_rows_include_state_progress_and_tracker_message(monkeypatch):
    torrent = SimpleNamespace(
        state="error",
        name="Example release",
        progress=0.5,
        eta=60,
        amount_left=1024,
        content_path="/downloads/Example",
    )
    monkeypatch.setattr(
        torrents_errors.torrents_info,
        "get_error_messages",
        lambda _torrent: [("tracker.example", "unregistered torrent")],
    )

    rows = torrents_errors.error_rows([torrent], file_counts=False, verbose=0)

    assert rows == [
        {
            "state": "error",
            "name": "Example release",
            "progress": "50.00%",
            "eta": "1 minute",
            "remaining": "1.0KiB",
            "tracker_msg": "unregistered torrent",
        }
    ]
