from pathlib import Path
from types import SimpleNamespace

from library.filesystem.torrents import promote as torrents_promote


def test_get_tracker_dirname_uses_tld_from_announce_url():
    torrent = SimpleNamespace(
        trackers=lambda: [
            SimpleNamespace(url="https://tracker.example/announce?passkey=1", source=0, tier=0),
        ],
        source=None,
    )

    assert torrents_promote.get_tracker_dirname(torrent) == "seed/tracker.example"


def test_extract_torrent_file_uses_average_size_and_tracker_subdir(tmp_path, monkeypatch):
    torrent_file = tmp_path / "sample.torrent"
    torrent_file.write_bytes(b"data")
    fake_torrent = SimpleNamespace(
        trackers=lambda: [SimpleNamespace(url="https://tracker.example/announce", source=0, tier=0)],
        source=None,
        files=lambda: SimpleNamespace(
            num_files=lambda: 2,
            file_path=lambda index: ("a.mkv", "b.mkv")[index],
            file_size=lambda index: (10, 30)[index],
        ),
    )
    monkeypatch.setattr(torrents_promote, "load_torrent", lambda _path: fake_torrent)
    args = SimpleNamespace(
        ext=[],
        average=True,
        median=False,
        file_count=False,
        out=str(tmp_path / "out"),
        tracker_dirnames=True,
    )

    result = torrents_promote.extract_torrent_file(args, torrent_file)

    assert result == (
        torrent_file,
        (Path(tmp_path / "out") / "seed" / "tracker.example" / "sample.torrent").resolve(),
        20,
    )


def test_get_tracker_dirname_handles_ipv6_tracker():
    torrent = SimpleNamespace(
        trackers=lambda: [
            SimpleNamespace(url="https://[2001:db8::1]:8443/announce", source=0, tier=0),
        ],
        source=None,
    )

    assert torrents_promote.get_tracker_dirname(torrent) == "seed/2001:db8::1"
