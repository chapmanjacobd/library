import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from library.filesystem.torrents import match as torrent_match
from library.filesystem.torrents.match import TorrentFile, contained_piece_spans, match_file
from library.torrent import torrents_start


class FakeStorage:
    def __init__(self, path, size, offset):
        self.path = path
        self.size = size
        self.offset = offset

    def file_path(self, _index):
        return self.path

    def file_size(self, _index):
        return self.size

    def file_offset(self, _index):
        return self.offset


class FakeTorrent:
    def __init__(self, data, piece_length):
        self.data = data
        self._piece_length = piece_length
        self.storage = FakeStorage("video.mkv", len(data), 0)

    @staticmethod
    def name():
        return "video"

    def files(self):
        return self.storage

    @staticmethod
    def num_files():
        return 1

    def piece_length(self):
        return self._piece_length

    def total_size(self):
        return len(self.data)

    def hash_for_piece(self, index):
        start = index * self._piece_length
        return hashlib.sha1(self.data[start : start + self._piece_length]).digest()


def test_contained_piece_spans_skip_partial_boundary_pieces():
    file = TorrentFile(object(), "torrent", "part", 4, 3, 0)

    assert list(contained_piece_spans(file, piece_length=4, total_size=10)) == []


def test_match_file_checks_each_wholly_contained_piece(tmp_path: Path):
    data = b"abcdefgh"
    path = tmp_path / "video.mkv"
    path.write_bytes(data)
    torrent = FakeTorrent(data, piece_length=4)
    file = TorrentFile(torrent, "video", "video.mkv", len(data), 0, 0)

    assert match_file(path, file, min_pieces=2) == {
        "candidate": str(path),
        "torrent": "video",
        "torrent_file": "video.mkv",
        "matches": 2,
        "pieces": 2,
        "percent": 100.0,
        "matched_bytes": 8,
        "checked_bytes": 8,
        "unchecked_bytes": 0,
        "torrent_size": 8,
    }


def test_match_file_reports_unmatched_bytes_as_unchecked(tmp_path: Path):
    original = b"aaaabbbb"
    path = tmp_path / "video.mkv"
    path.write_bytes(b"aaaacccc")
    torrent = FakeTorrent(original, piece_length=4)
    file = TorrentFile(torrent, "video", "video.mkv", len(original), 0, 0)

    result = match_file(path, file, min_pieces=1)

    assert result is not None
    assert result["matches"] == 1
    assert result["matched_bytes"] == 4
    assert result["unchecked_bytes"] == 4


def test_match_file_with_min_pieces_one_rejects_differing_piece_hash(tmp_path: Path):
    path = tmp_path / "video.mkv"
    path.write_bytes(b"xxxxxxxx")
    torrent = FakeTorrent(b"abcdefgh", piece_length=4)
    file = TorrentFile(torrent, "video", "video.mkv", 8, 0, 0)

    assert match_file(path, file, min_pieces=1) is None


def test_match_torrents_skips_corrupt_torrent_and_continues(tmp_path: Path, monkeypatch, capsys):
    corrupt_torrent = tmp_path / "corrupt.torrent"
    corrupt_torrent.write_bytes(b"not a torrent")
    valid_torrent = tmp_path / "valid.torrent"
    valid_torrent.write_bytes(b"x")
    search_dir = tmp_path / "search"
    search_dir.mkdir()
    data = b"abcdefgh"
    (search_dir / "video.mkv").write_bytes(data)

    def decode(path):
        if Path(path).name == "corrupt.torrent":
            raise ValueError("corrupt torrent")
        return FakeTorrent(data, piece_length=4)

    monkeypatch.setattr(torrent_match.torrents_add, "torrent_decode", decode)

    matches = torrent_match.match_torrents(
        [corrupt_torrent, valid_torrent],
        [search_dir],
        min_pieces=1,
        threads=1,
    )

    assert [match["torrent"] for match in matches] == ["video"]
    assert "[ERROR]" in capsys.readouterr().out


def test_match_torrents_progress_uses_torrent_size_and_reports_missing_files(tmp_path: Path, monkeypatch):
    torrent_file = tmp_path / "video.torrent"
    torrent_file.write_bytes(b"x")
    search_dir = tmp_path / "search"
    search_dir.mkdir()
    first_file_data = b"a" * 600
    (search_dir / "a.mkv").write_bytes(first_file_data)
    first_piece_hash = hashlib.sha1(first_file_data).digest()

    specs = [("a.mkv", 600, 0), ("b.mkv", 400, 600)]
    storage = SimpleNamespace(
        num_files=lambda: len(specs),
        file_path=lambda index: specs[index][0],
        file_size=lambda index: specs[index][1],
        file_offset=lambda index: specs[index][2],
    )
    torrent = SimpleNamespace(
        name=lambda: "video",
        num_files=lambda: len(specs),
        files=lambda: storage,
        piece_length=lambda: 600,
        total_size=lambda: 1000,
        hash_for_piece=lambda index: first_piece_hash if index == 0 else b"x" * 20,
        info_hash=lambda: "abc123",
    )
    monkeypatch.setattr(torrent_match.torrents_add, "torrent_decode", lambda _path: torrent)

    matches = torrent_match.match_torrents([torrent_file], [search_dir], min_pieces=1, threads=1)

    assert len(matches) == 1
    assert matches[0]["torrent_size"] == 1000
    assert matches[0]["missing_files"] == ("b.mkv",)

    captured = {}
    monkeypatch.setattr(torrent_match.printing, "table", lambda rows, **_kwargs: captured.setdefault("rows", rows))
    torrent_match.print_matches(matches)

    rows = captured["rows"]
    assert rows[0]["torrent_file"] == "video.torrent"
    assert rows[0]["percent"] == "60.0%"
    assert rows[0]["missing"] == "b.mkv"


def test_print_matches_reports_multiple_missing_files_as_count(monkeypatch):
    matches = [
        {
            "candidate": "candidate.mkv",
            "torrent": "video",
            "torrent_file": "a.mkv",
            "torrent_id": "hash",
            "torrent_label": "video.torrent",
            "torrent_size": 100,
            "matches": 1,
            "pieces": 1,
            "percent": 100.0,
            "matched_bytes": 10,
            "checked_bytes": 10,
            "unchecked_bytes": 90,
            "missing_files": ("b.mkv", "c.mkv"),
        }
    ]
    captured = {}
    monkeypatch.setattr(torrent_match.printing, "table", lambda rows, **_kwargs: captured.setdefault("rows", rows))

    torrent_match.print_matches(matches)

    assert captured["rows"][0]["missing"] == "2 files"


def test_derive_save_path_rejects_unsafe_torrent_paths(tmp_path: Path):
    candidate = tmp_path / "library" / "video.mkv"

    assert torrent_match.derive_save_path(candidate, "video.mkv") == tmp_path / "library"
    with pytest.raises(ValueError, match="Unsafe"):
        torrent_match.derive_save_path(candidate, "../video.mkv")


def test_threshold_filters_torrents_by_matched_bytes(tmp_path: Path):
    matches = [
        {
            "torrent": "video",
            "torrent_path": str(tmp_path / "video.torrent"),
            "torrent_file": "video.mkv",
            "candidate": str(tmp_path / "library" / "video.mkv"),
            "matched_bytes": 95,
            "torrent_size": 100,
        },
        {
            "torrent": "other",
            "torrent_path": str(tmp_path / "other.torrent"),
            "torrent_file": "other.mkv",
            "candidate": str(tmp_path / "library" / "other.mkv"),
            "matched_bytes": 94,
            "torrent_size": 100,
        },
    ]

    filtered = torrent_match.filter_matches_by_threshold(matches, 95)

    assert [match["torrent"] for match in filtered] == ["video"]


def test_addable_matches_chooses_highest_matched_bytes_save_path(monkeypatch, tmp_path: Path, capsys):
    torrent_path = tmp_path / "video.torrent"
    shallow_candidate = tmp_path / "shallow" / "video.mkv"
    deep_candidate = tmp_path / "deep" / "nested" / "video.mkv"
    matches = [
        {
            "torrent_path": str(torrent_path),
            "candidate": str(shallow_candidate),
            "torrent_file": "video.mkv",
            "matched_bytes": 100,
        },
        {
            "torrent_path": str(torrent_path),
            "candidate": str(deep_candidate),
            "torrent_file": "video.mkv",
            "matched_bytes": 300,
        },
    ]
    calls = []

    class FakeQBit:
        @staticmethod
        def torrents_add(**kwargs):
            calls.append(kwargs)

    monkeypatch.setattr(torrents_start, "start_qBittorrent", lambda _args: FakeQBit())

    torrent_match.add_matches_to_qbittorrent(
        matches,
        SimpleNamespace(start=True, skip_checking=True, no_confirm=True),
    )

    assert calls[0]["save_path"] == str(tmp_path / "deep" / "nested")
    assert "competing save paths:" in capsys.readouterr().out


def test_addable_matches_tie_breaks_shallowest_and_handles_missing_matched_bytes(monkeypatch, tmp_path: Path):
    torrent_path = tmp_path / "video.torrent"
    matches = [
        {
            "torrent_path": str(torrent_path),
            "candidate": str(tmp_path / "movies" / "nested" / "video.mkv"),
            "torrent_file": "video.mkv",
        },
        {
            "torrent_path": str(torrent_path),
            "candidate": str(tmp_path / "movies" / "video.mkv"),
            "torrent_file": "video.mkv",
            "matched_bytes": 0,
        },
    ]
    calls = []

    class FakeQBit:
        @staticmethod
        def torrents_add(**kwargs):
            calls.append(kwargs)

    monkeypatch.setattr(torrents_start, "start_qBittorrent", lambda _args: FakeQBit())

    torrent_match.add_matches_to_qbittorrent(
        matches,
        SimpleNamespace(start=True, skip_checking=True, no_confirm=True),
    )

    assert calls[0]["save_path"] == str(tmp_path / "movies")


def test_parse_args_accepts_global_and_debug_options(monkeypatch, tmp_path: Path):
    torrent_directory = tmp_path / "torrents"
    search_directory = tmp_path / "search"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "library",
            "--verbose",
            "--simulate",
            "--no-confirm",
            "--timeout",
            "0",
            "--ext",
            "mkv",
            str(torrent_directory),
            str(search_directory),
        ],
    )

    args = torrent_match.parse_args()

    assert args.verbose == 1
    assert args.simulate is True
    assert args.no_confirm is True
    assert args.ext == ("mkv",)
    assert args.torrent_directory == torrent_directory
    assert args.search_directories == [search_directory]


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ([], (True, True)),
        (["--no-start", "--no-skip-checking"], (False, False)),
    ],
)
def test_parse_args_start_and_skip_checking_defaults(monkeypatch, tmp_path: Path, flags, expected):
    monkeypatch.setattr(
        sys,
        "argv",
        ["library", *flags, str(tmp_path / "torrents"), str(tmp_path / "search")],
    )

    args = torrent_match.parse_args()

    assert (args.start, args.skip_checking) == expected


def test_add_matches_to_qbittorrent_is_confirmed_paused_and_hash_checks(monkeypatch, tmp_path: Path):
    torrent_path = tmp_path / "video.torrent"
    candidate = tmp_path / "library" / "video.mkv"
    matches = [
        {
            "torrent_path": str(torrent_path),
            "candidate": str(candidate),
            "torrent_file": "video.mkv",
        }
    ]
    calls = []

    class FakeQBit:
        @staticmethod
        def torrents_add(**kwargs):
            calls.append(kwargs)

    monkeypatch.setattr("library.utils.devices.confirm", lambda _message: True)
    monkeypatch.setattr(torrents_start, "start_qBittorrent", lambda _args: FakeQBit())
    args = SimpleNamespace(start=False, skip_checking=False)

    torrent_match.add_matches_to_qbittorrent(matches, args)

    assert calls == [
        {
            "torrent_files": torrent_path,
            "download_path": str(tmp_path / "library"),
            "save_path": str(tmp_path / "library"),
            "use_auto_torrent_management": False,
            "is_paused": True,
            "is_stopped": True,
            "add_to_top_of_queue": False,
        }
    ]


def test_add_matches_to_qbittorrent_defaults_to_started_with_skip_checking(monkeypatch, tmp_path: Path):
    torrent_path = tmp_path / "video.torrent"
    candidate = tmp_path / "library" / "video.mkv"
    matches = [
        {
            "torrent_path": str(torrent_path),
            "candidate": str(candidate),
            "torrent_file": "video.mkv",
        }
    ]
    calls = []

    class FakeQBit:
        @staticmethod
        def torrents_add(**kwargs):
            calls.append(kwargs)

    monkeypatch.setattr("library.utils.devices.confirm", lambda _message: True)
    monkeypatch.setattr(torrents_start, "start_qBittorrent", lambda _args: FakeQBit())
    args = SimpleNamespace(start=True, skip_checking=True)

    torrent_match.add_matches_to_qbittorrent(matches, args)

    assert calls == [
        {
            "torrent_files": torrent_path,
            "download_path": str(tmp_path / "library"),
            "save_path": str(tmp_path / "library"),
            "use_auto_torrent_management": False,
            "is_paused": False,
            "is_stopped": False,
            "add_to_top_of_queue": False,
            "is_skip_checking": True,
        }
    ]


def test_add_matches_to_qbittorrent_honors_simulate_and_no_confirm(monkeypatch, tmp_path: Path, capsys):
    torrent_path = tmp_path / "video.torrent"
    candidate = tmp_path / "library" / "video.mkv"
    matches = [
        {
            "torrent_path": str(torrent_path),
            "candidate": str(candidate),
            "torrent_file": "video.mkv",
        }
    ]
    confirm_calls = []
    add_calls = []

    class FakeQBit:
        @staticmethod
        def torrents_add(**kwargs):
            add_calls.append(kwargs)

    monkeypatch.setattr("library.utils.devices.confirm", lambda message: confirm_calls.append(message) or True)
    monkeypatch.setattr(torrents_start, "start_qBittorrent", lambda _args: FakeQBit())

    torrent_match.add_matches_to_qbittorrent(matches, SimpleNamespace(start=True, skip_checking=True, simulate=True))
    assert confirm_calls == []
    assert add_calls == []
    assert "[SIMULATE]" in capsys.readouterr().out

    torrent_match.add_matches_to_qbittorrent(
        matches,
        SimpleNamespace(start=True, skip_checking=True, simulate=False, no_confirm=True),
    )
    assert confirm_calls == []
    assert len(add_calls) == 1
