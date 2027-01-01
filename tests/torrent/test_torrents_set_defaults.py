from types import SimpleNamespace

from library.torrent.torrents_set_defaults import preferences_for


def test_preferences_for_applies_limits_and_queue_defaults():
    args = SimpleNamespace(download_limit=100_000, upload_limit=None)

    preferences = preferences_for(args, current_count=5)

    assert preferences["dl_limit"] == 100_000
    assert preferences["up_limit"] == 100_000
    assert preferences["alt_dl_limit"] == 33_333
    assert preferences["max_active_downloads"] == 1
    assert preferences["max_active_uploads"] == 10_005
    assert preferences["max_active_torrents"] == 10_006
