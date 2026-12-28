from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest

from library.torrent import torrents_start


def test_start_qbittorrent_allows_unauthenticated_api(monkeypatch):
    class LoginFailedError(Exception):
        pass

    class Client:
        def __init__(self, **_kwargs):
            pass

        @staticmethod
        def auth_log_in():
            raise LoginFailedError

    qbittorrentapi = ModuleType("qbittorrentapi")
    qbittorrentapi.Client = Client
    qbittorrentapi.LoginFailed = LoginFailedError
    qbittorrentapi.APIConnectionError = RuntimeError
    monkeypatch.setitem(sys.modules, "qbittorrentapi", qbittorrentapi)
    monkeypatch.setattr(
        torrents_start.shutil,
        "which",
        lambda _command: (_ for _ in ()).throw(AssertionError("qBittorrent should not be restarted")),
    )

    args = SimpleNamespace(host="localhost", port=8080, username=None, password=None)

    assert isinstance(torrents_start.start_qBittorrent(args), Client)


def test_match_torrent_location_finds_renamed_files_by_size(tmp_path: Path):
    root = tmp_path / "downloading"
    location = root / "actual"
    location.mkdir(parents=True)
    (location / "renamed.mkv").write_bytes(b"abc")

    torrent = SimpleNamespace(
        num_files=lambda: 1,
        files=lambda: [SimpleNamespace(path="video.mkv", size=3)],
    )

    assert torrents_start.match_torrent_location(torrent, [root], match_size=True) == (root, location)


def test_match_torrent_location_requires_both_path_and_size_when_requested(tmp_path: Path):
    root = tmp_path / "downloading"
    location = root / "actual"
    location.mkdir(parents=True)
    (location / "video.mkv").write_bytes(b"wrong")

    torrent = SimpleNamespace(
        num_files=lambda: 1,
        files=lambda: [SimpleNamespace(path="video.mkv", size=3)],
    )

    assert torrents_start.match_torrent_location(torrent, [root], match_path=True) == (root, location)
    assert torrents_start.match_torrent_location(torrent, [root], match_path=True, match_size=True) == (None, None)


def test_match_torrent_location_preserves_nested_torrent_path(tmp_path: Path):
    root = tmp_path / "downloading"
    location = root / "Show" / "S01"
    location.mkdir(parents=True)
    (location / "renamed.mkv").write_bytes(b"abc")

    torrent = SimpleNamespace(
        num_files=lambda: 1,
        files=lambda: [SimpleNamespace(path="Show/S01/episode.mkv", size=3)],
    )

    assert torrents_start.match_torrent_location(torrent, [root], match_size=True) == (root, root)


def test_match_torrent_location_ignores_same_size_file_outside_torrent_directory(tmp_path: Path):
    root = tmp_path / "downloading"
    location = root / "Show" / "S01"
    location.mkdir(parents=True)
    (location / "renamed.mkv").write_bytes(b"abc")
    (root / "other.mkv").write_bytes(b"xyz")

    torrent = SimpleNamespace(
        num_files=lambda: 1,
        files=lambda: [SimpleNamespace(path="Show/S01/episode.mkv", size=3)],
    )

    assert torrents_start.match_torrent_location(torrent, [root], match_size=True) == (root, root)


def test_match_torrent_location_ignores_only_same_size_file_outside_torrent_directory(tmp_path: Path):
    root = tmp_path / "downloading"
    location = root / "Show" / "S01"
    location.mkdir(parents=True)
    (root / "other.mkv").write_bytes(b"xyz")

    torrent = SimpleNamespace(
        num_files=lambda: 1,
        files=lambda: [SimpleNamespace(path="Show/S01/episode.mkv", size=3)],
    )

    assert torrents_start.match_torrent_location(torrent, [root], match_size=True) == (None, None)


def test_match_torrent_location_prefers_complete_match_in_later_root(tmp_path: Path):
    temp_root = tmp_path / "downloading"
    download_root = tmp_path / "seeding"
    for root in (temp_root, download_root):
        (root / "Show" / "S01").mkdir(parents=True)
        (root / "Show" / "S02").mkdir(parents=True)

    (temp_root / "Show" / "S01" / "noise.mkv").write_bytes(b"abc")

    (download_root / "Show" / "S01" / "renamed1.mkv").write_bytes(b"abc")
    (download_root / "Show" / "S02" / "renamed2.mkv").write_bytes(b"defg")

    torrent = SimpleNamespace(
        num_files=lambda: 2,
        files=lambda: [
            SimpleNamespace(path="Show/S01/episode1.mkv", size=3),
            SimpleNamespace(path="Show/S02/episode2.mkv", size=4),
        ],
    )

    assert torrents_start.match_torrent_location(torrent, [temp_root, download_root], match_size=True) == (
        download_root,
        download_root,
    )


def test_match_torrent_location_matches_multi_directory_torrent(tmp_path: Path):
    root = tmp_path / "downloading"
    first = root / "Show" / "S01"
    second = root / "Show" / "S02"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    (first / "renamed1.mkv").write_bytes(b"abc")
    (second / "renamed2.mkv").write_bytes(b"defg")

    torrent = SimpleNamespace(
        num_files=lambda: 2,
        files=lambda: [
            SimpleNamespace(path="Show/S01/episode1.mkv", size=3),
            SimpleNamespace(path="Show/S02/episode2.mkv", size=4),
        ],
    )

    assert torrents_start.match_torrent_location(torrent, [root], match_size=True) == (root, root)


def test_match_options_are_independent(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(
        "sys.argv",
        ["torrent-start", "--match-path", "--match-size", str(tmp_path / "example.torrent")],
    )

    args = torrents_start.parse_args()

    assert args.match_path is True
    assert args.match_size is True


def test_torrent_paths_with_location_falls_back_without_size_match(tmp_path: Path, monkeypatch):
    args = SimpleNamespace(match_path=False, match_size=True, tracker_dirnames=False)
    torrent = SimpleNamespace(
        num_files=lambda: 1,
        files=lambda: [SimpleNamespace(path="video.mkv", size=3)],
    )
    monkeypatch.setattr(torrents_start, "match_torrent_location", lambda *_args, **_kwargs: (None, None))

    assert torrents_start.torrent_paths_with_location(
        args, torrent, tmp_path / "downloading", tmp_path / "seeding"
    ) == (tmp_path / "seeding", tmp_path / "downloading", None)


def test_torrent_paths_with_location_falls_back_without_path_match(tmp_path: Path, monkeypatch):
    args = SimpleNamespace(match_path=True, match_size=False, tracker_dirnames=False)
    torrent = SimpleNamespace(
        num_files=lambda: 1,
        files=lambda: [SimpleNamespace(path="video.mkv", size=3)],
    )
    monkeypatch.setattr(torrents_start, "match_torrent_location", lambda *_args, **_kwargs: (None, None))

    assert torrents_start.torrent_paths_with_location(
        args, torrent, tmp_path / "downloading", tmp_path / "seeding"
    ) == (tmp_path / "seeding", tmp_path / "downloading", None)


def test_match_files_and_check_waits_for_recheck_to_start(monkeypatch, tmp_path: Path):
    candidate = tmp_path / "renamed.mkv"
    candidate.write_bytes(b"abc")

    class FakeQBit:
        def __init__(self):
            self.file = SimpleNamespace(index=0, name="video.mkv", size=3, progress=0)
            self.states = iter(["stoppedDL", "checkingDL", "downloading"])
            self.calls = []

        def torrents_files(self, *, torrent_hash):
            assert torrent_hash == "hash"
            return [self.file]

        def torrents_rename_file(self, **kwargs):
            self.calls.append(("rename", kwargs))
            self.file.name = kwargs["new_path"]

        def torrents_recheck(self, **kwargs):
            self.calls.append(("recheck", kwargs))

        def torrents_info(self, **kwargs):
            self.calls.append(("info", kwargs))
            state = next(self.states)
            if state == "downloading":
                self.file.progress = 1
            return [SimpleNamespace(state=state)]

    monkeypatch.setattr(torrents_start, "sleep", lambda _seconds: None)
    qbt_client = FakeQBit()

    torrents_start.match_files_and_check(qbt_client, "hash", tmp_path)

    assert [kind for kind, _kwargs in qbt_client.calls if kind == "rename"] == ["rename"]
    assert [kind for kind, _kwargs in qbt_client.calls if kind == "recheck"] == ["recheck"]


def test_match_files_and_check_waits_through_delayed_recheck_start(monkeypatch, tmp_path: Path):
    candidate = tmp_path / "renamed.mkv"
    candidate.write_bytes(b"abc")

    class FakeQBit:
        def __init__(self):
            self.file = SimpleNamespace(index=0, name="video.mkv", size=3, progress=0)
            self.states = iter(["stoppedDL"] * 25 + ["checkingDL", "downloading"])
            self.calls = []

        def torrents_files(self, *, torrent_hash):
            assert torrent_hash == "hash"
            return [self.file]

        def torrents_rename_file(self, **kwargs):
            self.calls.append(("rename", kwargs))
            self.file.name = kwargs["new_path"]

        def torrents_recheck(self, **kwargs):
            self.calls.append(("recheck", kwargs))

        def torrents_info(self, **kwargs):
            self.calls.append(("info", kwargs))
            state = next(self.states)
            if state == "downloading":
                self.file.progress = 1
            return [SimpleNamespace(state=state)]

    monkeypatch.setattr(torrents_start, "sleep", lambda _seconds: None)
    qbt_client = FakeQBit()

    torrents_start.match_files_and_check(qbt_client, "hash", tmp_path)

    assert [kind for kind, _kwargs in qbt_client.calls if kind == "rename"] == ["rename"]
    assert [kind for kind, _kwargs in qbt_client.calls if kind == "recheck"] == ["recheck"]


def test_match_files_and_check_reverts_same_size_file_with_wrong_content(monkeypatch, tmp_path: Path):
    candidate = tmp_path / "renamed.mkv"
    candidate.write_bytes(b"abc")

    class FakeQBit:
        def __init__(self):
            self.file = SimpleNamespace(index=0, name="video.mkv", size=3, progress=0)
            self.states = iter(["checkingDL", "downloading", "checkingDL", "missingFiles"])
            self.calls = []

        def torrents_files(self, *, torrent_hash):
            assert torrent_hash == "hash"
            return [self.file]

        def torrents_rename_file(self, **kwargs):
            self.calls.append(("rename", kwargs))
            self.file.name = kwargs["new_path"]

        def torrents_recheck(self, **kwargs):
            self.calls.append(("recheck", kwargs))

        def torrents_info(self, **kwargs):
            self.calls.append(("info", kwargs))
            return [SimpleNamespace(state=next(self.states))]

    monkeypatch.setattr(torrents_start, "sleep", lambda _seconds: None)
    qbt_client = FakeQBit()

    torrents_start.match_files_and_check(qbt_client, "hash", tmp_path)

    assert [kind for kind, _kwargs in qbt_client.calls if kind in {"rename", "recheck"}] == [
        "rename",
        "recheck",
        "rename",
        "recheck",
    ]
    assert qbt_client.calls[0][1]["new_path"] == "renamed.mkv"
    reverted = [kwargs for kind, kwargs in qbt_client.calls if kind == "rename"][1]
    assert reverted["old_path"] == "renamed.mkv"
    assert reverted["new_path"] == "video.mkv"


def test_start_torrent_matches_files_before_starting(monkeypatch, tmp_path: Path):
    torrent = SimpleNamespace(name=lambda: "Example")
    events = []

    class FakeQBit:
        @staticmethod
        def torrents_add(**kwargs):
            events.append(("add", kwargs))

        @staticmethod
        def torrents_start(info_hash):
            events.append(("start", info_hash))

        @staticmethod
        def torrents_set_force_start(force_start, **kwargs):
            events.append(("force-start", force_start, kwargs))

    monkeypatch.setattr(torrents_start, "torrent_decode", lambda _path: torrent)
    monkeypatch.setattr(
        torrents_start,
        "torrent_paths_with_location",
        lambda *_args: (Path("/save"), Path("/temp"), tmp_path),
    )
    monkeypatch.setattr(torrents_start, "wait_torrent_loaded", lambda *_args: "hash")
    monkeypatch.setattr(torrents_start, "match_files_and_check", lambda *_args: events.append(("match-files",)))

    args = SimpleNamespace(
        match_path=True,
        match_size=True,
        stop=False,
        force_start=None,
        delete_torrent=False,
        tracker_dirnames=False,
    )

    torrents_start._start_torrent(  # ruff: ignore[private-member-access]
        args, FakeQBit(), tmp_path / "example.torrent", Path("/temp"), Path("/save")
    )

    assert [event[0] for event in events] == ["add", "match-files", "start"]
    assert events[0][1]["is_stopped"] is True


def test_start_torrent_does_not_trash_when_torrent_not_loaded(monkeypatch, tmp_path: Path):
    torrent = SimpleNamespace(name=lambda: "Example")

    class FakeQBit:
        @staticmethod
        def torrents_add(**_kwargs):
            pass

    trashed = []
    monkeypatch.setattr(torrents_start, "torrent_decode", lambda _path: torrent)
    monkeypatch.setattr(
        torrents_start,
        "torrent_paths_with_location",
        lambda *_args: (Path("/save"), Path("/temp"), None),
    )
    monkeypatch.setattr(torrents_start, "wait_torrent_loaded", lambda *_args: None)
    monkeypatch.setattr(torrents_start, "trash", lambda _args, path: trashed.append(path))

    args = SimpleNamespace(
        match_path=False,
        match_size=True,
        stop=False,
        force_start=None,
        delete_torrent=True,
        tracker_dirnames=False,
    )

    result = torrents_start._start_torrent(  # ruff: ignore[private-member-access]
        args, FakeQBit(), tmp_path / "example.torrent", Path("/temp"), Path("/save")
    )

    assert result.info_hash is None
    assert trashed == []


def test_start_torrent_trashes_after_loaded(monkeypatch, tmp_path: Path):
    torrent = SimpleNamespace(name=lambda: "Example")

    class FakeQBit:
        @staticmethod
        def torrents_add(**_kwargs):
            pass

        @staticmethod
        def torrents_start(_info_hash):
            pass

    trashed = []
    monkeypatch.setattr(torrents_start, "torrent_decode", lambda _path: torrent)
    monkeypatch.setattr(
        torrents_start,
        "torrent_paths_with_location",
        lambda *_args: (Path("/save"), Path("/temp"), None),
    )
    monkeypatch.setattr(torrents_start, "wait_torrent_loaded", lambda *_args: "hash")
    monkeypatch.setattr(torrents_start, "trash", lambda _args, path: trashed.append(path))

    args = SimpleNamespace(
        match_path=False,
        match_size=True,
        stop=False,
        force_start=None,
        delete_torrent=True,
        tracker_dirnames=False,
    )
    path = tmp_path / "example.torrent"

    result = torrents_start._start_torrent(  # ruff: ignore[private-member-access]
        args, FakeQBit(), path, Path("/temp"), Path("/save")
    )

    assert result.info_hash == "hash"
    assert trashed == [path]


def test_start_torrent_adds_normally_without_size_match(monkeypatch, tmp_path: Path):
    torrent = SimpleNamespace(name=lambda: "Example")
    events = []

    class FakeQBit:
        @staticmethod
        def torrents_add(**kwargs):
            events.append(("add", kwargs))

        @staticmethod
        def torrents_start(info_hash):
            events.append(("start", info_hash))

    monkeypatch.setattr(torrents_start, "torrent_decode", lambda _path: torrent)
    monkeypatch.setattr(
        torrents_start,
        "torrent_paths_with_location",
        lambda *_args: (Path("/save"), Path("/temp"), None),
    )
    monkeypatch.setattr(torrents_start, "wait_torrent_loaded", lambda *_args: "hash")
    monkeypatch.setattr(
        torrents_start,
        "match_files_and_check",
        lambda *_args: (_ for _ in ()).throw(AssertionError("no files should be matched")),
    )

    args = SimpleNamespace(
        match_path=False,
        match_size=True,
        stop=False,
        force_start=None,
        delete_torrent=False,
        tracker_dirnames=False,
    )

    torrents_start._start_torrent(  # ruff: ignore[private-member-access]
        args, FakeQBit(), tmp_path / "example.torrent", Path("/temp"), Path("/save")
    )

    assert [event[0] for event in events] == ["add", "start"]
    assert events[0][1]["is_stopped"] is False


def test_start_torrent_reports_invalid_torrent(monkeypatch, tmp_path: Path):
    class FakeQBit:
        @staticmethod
        def torrents_add(**_kwargs):
            raise AssertionError("invalid torrent should not be sent to qBittorrent")

    monkeypatch.setattr(
        torrents_start,
        "torrent_decode",
        lambda _path: (_ for _ in ()).throw(RuntimeError("expected value in bencoded string")),
    )
    args = SimpleNamespace(
        match_path=False,
        match_size=False,
        stop=False,
        force_start=None,
        delete_torrent=False,
        tracker_dirnames=False,
    )

    with pytest.raises(torrents_start.TorrentStartError, match=r"^invalid torrent file: RuntimeError: expected value"):
        torrents_start._start_torrent(  # ruff: ignore[private-member-access]
            args, FakeQBit(), tmp_path / "example.torrent", Path("/temp"), Path("/save")
        )


def test_start_torrent_skips_already_added_and_merges_trackers(monkeypatch, tmp_path: Path):
    class Conflict409Error(Exception):
        pass

    class UnsupportedMediaType415Error(Exception):
        pass

    qbittorrentapi = ModuleType("qbittorrentapi")
    qbittorrentapi.Conflict409Error = Conflict409Error
    qbittorrentapi.UnsupportedMediaType415Error = UnsupportedMediaType415Error
    monkeypatch.setitem(sys.modules, "qbittorrentapi", qbittorrentapi)

    torrent = SimpleNamespace(
        name=lambda: "Example",
        num_files=lambda: 1,
        info_hashes=lambda: SimpleNamespace(
            has_v1=lambda: True,
            v1="hash1",
            has_v2=lambda: False,
        ),
        trackers=lambda: [
            SimpleNamespace(url="https://example.com/announce"),
            SimpleNamespace(url="https://tracker.example.net/announce"),
        ],
    )
    added_trackers = []

    class FakeQBit:
        @staticmethod
        def torrents_add(**_kwargs):
            raise Conflict409Error("Conflict")

        @staticmethod
        def torrents_info(*, torrent_hashes):
            assert torrent_hashes == ["hash1"]
            return [SimpleNamespace(name="Example", hash="hash1")]

        @staticmethod
        def torrents_trackers(*, torrent_hash):
            assert torrent_hash == "hash1"
            return [SimpleNamespace(url="https://example.com/announce")]

        @staticmethod
        def torrents_add_trackers(torrent_hash, *, urls):
            added_trackers.append((torrent_hash, urls))

    trashed = []
    monkeypatch.setattr(torrents_start, "torrent_decode", lambda _path: torrent)
    monkeypatch.setattr(
        torrents_start,
        "torrent_paths_with_location",
        lambda *_args: (Path("/save"), Path("/temp"), None),
    )
    monkeypatch.setattr(torrents_start, "trash", lambda _args, path: trashed.append(path))
    path = tmp_path / "example.torrent"
    args = SimpleNamespace(
        match_path=False,
        match_size=False,
        stop=False,
        force_start=None,
        delete_torrent=True,
        tracker_dirnames=False,
    )

    result = torrents_start._start_torrent(  # ruff: ignore[private-member-access]
        args, FakeQBit(), path, Path("/temp"), Path("/save")
    )

    assert result.info_hash == "hash1"
    assert result.skipped_reason == (
        "already in qBittorrent: Example (hash1); added trackers: https://tracker.example.net/announce"
    )
    assert added_trackers == [("hash1", ["https://tracker.example.net/announce"])]
    assert trashed == [path]


def test_start_torrent_skips_private_already_added_and_only_merges_same_domain_trackers(
    monkeypatch, tmp_path: Path
):
    class Conflict409Error(Exception):
        pass

    class UnsupportedMediaType415Error(Exception):
        pass

    qbittorrentapi = ModuleType("qbittorrentapi")
    qbittorrentapi.Conflict409Error = Conflict409Error
    qbittorrentapi.UnsupportedMediaType415Error = UnsupportedMediaType415Error
    monkeypatch.setitem(sys.modules, "qbittorrentapi", qbittorrentapi)

    torrent = SimpleNamespace(
        name=lambda: "Private Example",
        num_files=lambda: 1,
        private=True,
        info_hashes=lambda: SimpleNamespace(
            has_v1=lambda: True,
            v1="hash1",
            has_v2=lambda: False,
        ),
        trackers=lambda: [
            SimpleNamespace(url="https://tracker.example.net/new-announce"),
            SimpleNamespace(url="https://other.example.org/announce"),
        ],
    )
    added_trackers = []

    class FakeQBit:
        @staticmethod
        def torrents_add(**_kwargs):
            raise Conflict409Error("Conflict")

        @staticmethod
        def torrents_info(*, torrent_hashes):
            assert torrent_hashes == ["hash1"]
            return [SimpleNamespace(name="Private Example", hash="hash1")]

        @staticmethod
        def torrents_trackers(*, torrent_hash):
            assert torrent_hash == "hash1"
            return [SimpleNamespace(url="https://tracker.example.net/old-announce")]

        @staticmethod
        def torrents_add_trackers(torrent_hash, *, urls):
            added_trackers.append((torrent_hash, urls))

    monkeypatch.setattr(torrents_start, "torrent_decode", lambda _path: torrent)
    monkeypatch.setattr(
        torrents_start,
        "torrent_paths_with_location",
        lambda *_args: (Path("/save"), Path("/temp"), None),
    )
    args = SimpleNamespace(
        match_path=False,
        match_size=False,
        stop=False,
        force_start=None,
        delete_torrent=False,
        tracker_dirnames=False,
    )

    result = torrents_start._start_torrent(  # ruff: ignore[private-member-access]
        args, FakeQBit(), tmp_path / "example.torrent", Path("/temp"), Path("/save")
    )

    assert result.info_hash == "hash1"
    assert result.skipped_reason == (
        "already in qBittorrent: Private Example (hash1); "
        "added trackers: https://tracker.example.net/new-announce"
    )
    assert added_trackers == [("hash1", ["https://tracker.example.net/new-announce"])]


def test_merge_private_torrent_trackers_ignores_new_domains():
    admin_trackers = []

    class FakeQBit:
        @staticmethod
        def torrents_trackers(*, torrent_hash):
            assert torrent_hash == "hash1"
            return [SimpleNamespace(url="https://tracker.example.net/old-announce")]

        @staticmethod
        def torrents_add_trackers(torrent_hash, *, urls):
            admin_trackers.append((torrent_hash, urls))

    torrent = SimpleNamespace(
        private=True,
        trackers=lambda: [SimpleNamespace(url="https://other.example.org/announce")],
    )

    assert (
        torrents_start._merge_torrent_trackers(  # ruff: ignore[private-member-access]
            FakeQBit(), SimpleNamespace(hash="hash1"), torrent
        )
        == []
    )
    assert admin_trackers == []


def test_start_torrent_skips_conflict_without_matching_existing_torrent(monkeypatch, tmp_path: Path):
    class Conflict409Error(Exception):
        pass

    class UnsupportedMediaType415Error(Exception):
        pass

    qbittorrentapi = ModuleType("qbittorrentapi")
    qbittorrentapi.Conflict409Error = Conflict409Error
    qbittorrentapi.UnsupportedMediaType415Error = UnsupportedMediaType415Error
    monkeypatch.setitem(sys.modules, "qbittorrentapi", qbittorrentapi)

    torrent = SimpleNamespace(
        name=lambda: "Example",
        num_files=lambda: 1,
        private=False,
        info_hashes=lambda: SimpleNamespace(
            has_v1=lambda: True,
            v1="hash1",
            has_v2=lambda: False,
        ),
    )

    class FakeQBit:
        @staticmethod
        def torrents_add(**_kwargs):
            raise Conflict409Error("Conflict")

        @staticmethod
        def torrents_info(*, torrent_hashes):
            assert torrent_hashes == ["hash1"]
            return []

    trashed = []
    monkeypatch.setattr(torrents_start, "torrent_decode", lambda _path: torrent)
    monkeypatch.setattr(
        torrents_start,
        "torrent_paths_with_location",
        lambda *_args: (Path("/save"), Path("/temp"), None),
    )
    monkeypatch.setattr(torrents_start, "trash", lambda _args, path: trashed.append(path))
    path = tmp_path / "example.torrent"
    args = SimpleNamespace(
        match_path=False,
        match_size=False,
        stop=False,
        force_start=None,
        delete_torrent=True,
        tracker_dirnames=False,
    )

    result = torrents_start._start_torrent(  # ruff: ignore[private-member-access]
        args, FakeQBit(), path, Path("/temp"), Path("/save")
    )

    assert result.info_hash == "hash1"
    assert result.skipped_reason == "qBittorrent conflict: Conflict409Error: Conflict"
    assert trashed == [path]


def test_start_torrents_reports_failed_path_and_continues(monkeypatch, tmp_path: Path, capsys):
    monkeypatch.setenv(torrents_start.REPORT_ADDED_ENV, "1")
    bad = tmp_path / "bad.torrent"
    good = tmp_path / "good.torrent"
    skipped = tmp_path / "skipped.torrent"

    def fake_prepare(_args, path, _temp_prefix, _download_prefix):
        if path == bad:
            raise torrents_start.TorrentStartError("invalid torrent file: empty")
        return SimpleNamespace(
            path=path,
            temp_path=Path("/temp"),
            download_path=Path("/save"),
            match_existing_files=False,
        )

    def fake_add(_args, _qbt_client, item):
        path = item.path
        if path == skipped:
            return torrents_start.TorrentStartResult(
                info_hash="existinghash",
                skipped_reason="already in qBittorrent: Example (existinghash)",
            )
        return None

    def fake_finish(_args, _qbt_client, items):
        return [torrents_start.TorrentStartResult(info_hash="goodhash") for _ in items]

    monkeypatch.setattr(torrents_start, "_prepare_torrent", fake_prepare)
    monkeypatch.setattr(torrents_start, "_add_prepared_torrent", fake_add)
    monkeypatch.setattr(torrents_start, "_finish_prepared_torrents", fake_finish)

    failures = torrents_start._start_torrents(  # ruff: ignore[private-member-access]
        SimpleNamespace(), object(), [bad, good, skipped], Path("/temp"), Path("/save")
    )

    assert failures == [(bad, "invalid torrent file: empty")]
    stdout = capsys.readouterr().out
    assert f"{torrents_start.FAILED_PREFIX}{bad}\tinvalid torrent file: empty" in stdout
    assert f"{torrents_start.ADDED_PREFIX}goodhash" in stdout
    assert (
        f"{torrents_start.SKIPPED_PREFIX}existinghash\t{skipped}\talready in qBittorrent: Example (existinghash)"
        in stdout
    )


def _make_torrent(name):
    return SimpleNamespace(
        name=lambda: name,
        num_files=lambda: 1,
        info_hashes=lambda: SimpleNamespace(
            has_v1=lambda: True,
            v1=f"hash-{name}",
            has_v2=lambda: False,
        ),
    )


def test_start_torrents_batches_shared_options(monkeypatch, tmp_path: Path, capsys):
    monkeypatch.setenv(torrents_start.REPORT_ADDED_ENV, "1")
    first = tmp_path / "first.torrent"
    second = tmp_path / "second.torrent"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    torrents = {
        first: _make_torrent("First"),
        second: _make_torrent("Second"),
    }

    add_calls = []
    started = []

    class FakeQBit:
        @staticmethod
        def torrents_add(**kwargs):
            add_calls.append(kwargs)
            return "Ok."

        @staticmethod
        def torrents_info(*, torrent_hashes):
            return [SimpleNamespace(hash=info_hash, state="downloading") for info_hash in torrent_hashes]

        @staticmethod
        def torrents_start(*, torrent_hashes):
            started.append(list(torrent_hashes))

    monkeypatch.setattr(torrents_start, "torrent_decode", lambda path: torrents[path])
    monkeypatch.setattr(
        torrents_start,
        "torrent_paths_with_location",
        lambda *_args: (Path("/save"), Path("/temp"), None),
    )
    args = SimpleNamespace(
        match_path=False,
        match_size=False,
        stop=False,
        force_start=None,
        delete_torrent=False,
        tracker_dirnames=False,
    )

    failures = torrents_start._start_torrents(  # ruff: ignore[private-member-access]
        args, FakeQBit(), [first, second], Path("/temp"), Path("/save")
    )

    assert failures == []
    assert len(add_calls) == 1
    assert sorted(add_calls[0]["torrent_files"].values()) == [b"first", b"second"]
    assert add_calls[0]["save_path"] == Path("/save")
    assert add_calls[0]["download_path"] == Path("/temp")
    assert started == [["hash-First", "hash-Second"]]
    stdout = capsys.readouterr().out
    assert f"{torrents_start.ADDED_PREFIX}hash-First" in stdout
    assert f"{torrents_start.ADDED_PREFIX}hash-Second" in stdout


def test_start_torrents_falls_back_to_individual_when_batch_fails(monkeypatch, tmp_path: Path):
    first = tmp_path / "first.torrent"
    second = tmp_path / "second.torrent"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    torrents = {
        first: _make_torrent("First"),
        second: _make_torrent("Second"),
    }

    add_calls = []
    started = []

    class BatchAddError(Exception):
        pass

    class FakeQBit:
        @staticmethod
        def torrents_add(**kwargs):
            add_calls.append(kwargs)
            if isinstance(kwargs["torrent_files"], dict):
                raise BatchAddError("batch rejected")
            return "Ok."

        @staticmethod
        def torrents_info(*, torrent_hashes):
            return [SimpleNamespace(hash=info_hash, state="downloading") for info_hash in torrent_hashes]

        @staticmethod
        def torrents_start(*, torrent_hashes):
            started.append(list(torrent_hashes))

    monkeypatch.setattr(torrents_start, "torrent_decode", lambda path: torrents[path])
    monkeypatch.setattr(
        torrents_start,
        "torrent_paths_with_location",
        lambda *_args: (Path("/save"), Path("/temp"), None),
    )
    args = SimpleNamespace(
        match_path=False,
        match_size=False,
        stop=False,
        force_start=None,
        delete_torrent=False,
        tracker_dirnames=False,
    )

    failures = torrents_start._start_torrents(  # ruff: ignore[private-member-access]
        args, FakeQBit(), [first, second], Path("/temp"), Path("/save")
    )

    assert failures == []
    assert len(add_calls) == 3
    assert isinstance(add_calls[0]["torrent_files"], dict)
    assert add_calls[1]["torrent_files"] == first
    assert add_calls[2]["torrent_files"] == second
    assert started == [["hash-First", "hash-Second"]]


def test_start_torrents_batches_match_size_post_add_work(monkeypatch, tmp_path: Path):
    first = tmp_path / "first.torrent"
    second = tmp_path / "second.torrent"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    first_dir = tmp_path / "first-files"
    second_dir = tmp_path / "second-files"
    first_dir.mkdir()
    second_dir.mkdir()
    (first_dir / "renamed1.mkv").write_bytes(b"abc")
    (second_dir / "renamed2.mkv").write_bytes(b"def")

    first_torrent = _make_torrent("First")
    second_torrent = _make_torrent("Second")
    torrents = {first: first_torrent, second: second_torrent}
    locations = {
        id(first_torrent): (Path("/save1"), Path("/temp1"), first_dir),
        id(second_torrent): (Path("/save2"), Path("/temp2"), second_dir),
    }

    add_calls = []
    rename_calls = []
    recheck_calls = []
    start_calls = []

    class FakeQBit:
        def __init__(self):
            self.pending_check = set()
            self.saw_check = set()

        @staticmethod
        def torrents_add(**kwargs):
            add_calls.append(kwargs)
            return "Ok."

        @staticmethod
        def torrents_files(**_kwargs):
            return [SimpleNamespace(index=0, name="video.mkv", size=3, progress=1)]

        @staticmethod
        def torrents_rename_file(*, torrent_hash, old_path, new_path):
            rename_calls.append((torrent_hash, old_path, new_path))

        def torrents_recheck(self, *, torrent_hashes):
            recheck_calls.append(list(torrent_hashes))
            self.pending_check.update(torrent_hashes)

        def torrents_info(self, *, torrent_hashes):
            infos = []
            for info_hash in torrent_hashes:
                if info_hash in self.pending_check:
                    state = "checkingDL"
                elif info_hash in self.saw_check:
                    state = "downloading"
                else:
                    state = "stoppedDL"
                infos.append(SimpleNamespace(hash=info_hash, state=state))
            self.saw_check.update(self.pending_check & set(torrent_hashes))
            self.pending_check.difference_update(torrent_hashes)
            return infos

        @staticmethod
        def torrents_start(*, torrent_hashes):
            start_calls.append(list(torrent_hashes))

    monkeypatch.setattr(torrents_start, "torrent_decode", lambda path: torrents[path])
    monkeypatch.setattr(
        torrents_start,
        "torrent_paths_with_location",
        lambda _args, torrent, _temp, _download: locations[id(torrent)],
    )
    monkeypatch.setattr(torrents_start, "sleep", lambda _seconds: None)
    args = SimpleNamespace(
        match_path=False,
        match_size=True,
        stop=False,
        force_start=None,
        delete_torrent=False,
        tracker_dirnames=False,
    )

    failures = torrents_start._start_torrents(  # ruff: ignore[private-member-access]
        args, FakeQBit(), [first, second], Path("/temp"), Path("/save")
    )

    assert failures == []
    assert len(add_calls) == 2
    assert sorted(rename_calls) == [
        ("hash-First", "video.mkv", "renamed1.mkv"),
        ("hash-Second", "video.mkv", "renamed2.mkv"),
    ]
    assert recheck_calls == [["hash-First", "hash-Second"]]
    assert start_calls == [["hash-First", "hash-Second"]]


def test_match_files_and_check_batch_reverts_failed_renames(monkeypatch, tmp_path: Path):
    (tmp_path / "renamed.mkv").write_bytes(b"abc")
    rename_calls = []
    recheck_calls = []
    wait_calls = []

    class FakeQBit:
        @staticmethod
        def torrents_files(**_kwargs):
            return [SimpleNamespace(index=0, name="video.mkv", size=3, progress=0)]

        @staticmethod
        def torrents_rename_file(*, torrent_hash, old_path, new_path):
            rename_calls.append((torrent_hash, old_path, new_path))

        @staticmethod
        def torrents_recheck(*, torrent_hashes):
            recheck_calls.append(list(torrent_hashes))

    monkeypatch.setattr(
        torrents_start,
        "wait_for_rechecks",
        lambda _qbt, info_hashes: wait_calls.append(list(info_hashes)),
    )

    outcomes = torrents_start.match_files_and_check_batch(
        FakeQBit(),
        [("hash1", tmp_path)],
    )

    assert outcomes == {"hash1": None}
    assert rename_calls == [
        ("hash1", "video.mkv", "renamed.mkv"),
        ("hash1", "renamed.mkv", "video.mkv"),
    ]
    assert recheck_calls == [["hash1"], ["hash1"]]
    assert wait_calls == [["hash1"], ["hash1"]]
