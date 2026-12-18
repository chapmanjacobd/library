from pathlib import Path
from types import SimpleNamespace

from library.torrent import torrent_match_files


def test_match_torrent_files_prefers_exact_relative_path(tmp_path: Path):
    root = tmp_path / "library"
    expected = root / "Series" / "episode.mkv"
    other = root / "Other" / "episode.mkv"
    expected.parent.mkdir(parents=True)
    other.parent.mkdir(parents=True)
    expected.write_bytes(b"x" * 10)
    other.write_bytes(b"x" * 10)

    result = torrent_match_files.match_torrent_files(
        [torrent_match_files.TorrentFile(index=0, name="Series/episode.mkv", size=10)],
        torrent_match_files.scan_files(root),
        root,
        same_extension=True,
    )

    assert result.matched_count == 1
    assert result.renames == []
    assert result.unmatched == []
    assert result.ambiguous == []


def test_match_torrent_files_prefers_same_parent_directory(tmp_path: Path):
    root = tmp_path / "library"
    expected = root / "Show" / "S01" / "renamed.mkv"
    other = root / "Other" / "renamed.mkv"
    expected.parent.mkdir(parents=True)
    other.parent.mkdir(parents=True)
    expected.write_bytes(b"x" * 10)
    other.write_bytes(b"x" * 10)

    result = torrent_match_files.match_torrent_files(
        [torrent_match_files.TorrentFile(index=0, name="Show/S01/episode.mkv", size=10)],
        torrent_match_files.scan_files(root),
        root,
        same_extension=True,
    )

    assert result.matched_count == 1
    assert result.ambiguous == []
    assert [(rename.old_path, rename.new_path) for rename in result.renames] == [
        ("Show/S01/episode.mkv", "Show/S01/renamed.mkv")
    ]


def test_match_torrent_files_creates_relative_rename_for_unique_size(tmp_path: Path):
    root = tmp_path / "library"
    candidate = root / "renamed.mkv"
    candidate.parent.mkdir(parents=True)
    candidate.write_bytes(b"x" * 10)

    result = torrent_match_files.match_torrent_files(
        [torrent_match_files.TorrentFile(index=3, name="episode.mkv", size=10)],
        torrent_match_files.scan_files(root),
        root,
        same_extension=True,
    )

    assert result.matched_count == 1
    assert [(rename.old_path, rename.new_path, rename.index) for rename in result.renames] == [
        ("episode.mkv", "renamed.mkv", 3)
    ]


def test_match_torrent_files_leaves_ambiguous_candidates_unselected(tmp_path: Path):
    root = tmp_path / "library"
    for name in ("one.mkv", "two.mkv"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 10)

    result = torrent_match_files.match_torrent_files(
        [torrent_match_files.TorrentFile(index=0, name="episode.mkv", size=10)],
        torrent_match_files.scan_files(root),
        root,
        same_extension=True,
    )

    assert result.matched_count == 0
    assert result.renames == []
    assert result.unmatched == []
    assert len(result.ambiguous) == 1


def test_match_torrent_files_resolves_exact_matches_before_unique_sizes(tmp_path: Path):
    root = tmp_path / "library"
    for name in ("a.mkv", "c.mkv"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 10)

    result = torrent_match_files.match_torrent_files(
        [
            torrent_match_files.TorrentFile(index=0, name="b.mkv", size=10),
            torrent_match_files.TorrentFile(index=1, name="a.mkv", size=10),
        ],
        torrent_match_files.scan_files(root),
        root,
        same_extension=True,
    )

    assert result.matched_count == 2
    assert result.ambiguous == []
    assert result.unmatched == []
    assert [(rename.index, rename.old_path, rename.new_path) for rename in result.renames] == [
        (0, "b.mkv", "c.mkv")
    ]


def test_scan_files_skips_symlinks_outside_search_root(tmp_path: Path):
    root = tmp_path / "library"
    root.mkdir()
    inside = root / "inside.mkv"
    inside.write_bytes(b"x" * 10)
    outside = tmp_path / "outside.mkv"
    outside.write_bytes(b"x" * 5)
    (root / "link.mkv").symlink_to(outside)

    disk_files = torrent_match_files.scan_files(root)

    assert [disk_file.path.name for disk_file in disk_files] == ["inside.mkv"]


def test_match_torrent_files_does_not_reuse_disk_file(tmp_path: Path):
    root = tmp_path / "library"
    candidate = root / "renamed.mkv"
    candidate.parent.mkdir(parents=True)
    candidate.write_bytes(b"x" * 10)

    result = torrent_match_files.match_torrent_files(
        [
            torrent_match_files.TorrentFile(index=0, name="one.mkv", size=10),
            torrent_match_files.TorrentFile(index=1, name="two.mkv", size=10),
        ],
        torrent_match_files.scan_files(root),
        root,
        same_extension=True,
    )

    assert result.matched_count == 1
    assert len(result.renames) == 1
    assert len(result.unmatched) == 1


def test_match_torrent_files_can_ignore_extensions(tmp_path: Path):
    root = tmp_path / "library"
    candidate = root / "episode.avi"
    candidate.parent.mkdir(parents=True)
    candidate.write_bytes(b"x" * 10)
    torrent_file = torrent_match_files.TorrentFile(index=0, name="episode.mkv", size=10)

    same_extension = torrent_match_files.match_torrent_files(
        [torrent_file], torrent_match_files.scan_files(root), root, same_extension=True
    )
    any_extension = torrent_match_files.match_torrent_files(
        [torrent_file], torrent_match_files.scan_files(root), root, same_extension=False
    )

    assert len(same_extension.unmatched) == 1
    assert any_extension.matched_count == 1


def test_select_torrents_requires_explicit_scope():
    torrents = [SimpleNamespace(hash="abc", name="Example", save_path="/downloads", content_path="/downloads/Example")]

    assert torrent_match_files.select_torrents(torrents, ["abc"], select_all=False) == torrents
    assert torrent_match_files.select_torrents(torrents, [], select_all=True) == torrents


def test_torrent_match_files_can_process_all_torrents(monkeypatch, tmp_path: Path, capsys):
    torrent = SimpleNamespace(hash="abc", name="Example")
    args = SimpleNamespace(
        search_directory=tmp_path,
        torrent_search=[],
        all=True,
        same_extension=True,
    )
    qbt_client = SimpleNamespace(
        torrents_info=lambda: [torrent],
        torrents_files=lambda **_kwargs: [],
    )
    monkeypatch.setattr(torrent_match_files, "parse_args", lambda: args)
    monkeypatch.setattr(torrent_match_files, "scan_files", lambda _root: [])
    monkeypatch.setattr(torrent_match_files.torrents_start, "start_qBittorrent", lambda _args: qbt_client)

    torrent_match_files.torrent_match_files()

    assert "No renames needed." in capsys.readouterr().out


def test_apply_matches_uses_qbittorrent_api_argument_names():
    calls = []

    class FakeQBit:
        @staticmethod
        def torrents_rename_file(**kwargs):
            calls.append(kwargs)

    torrent = SimpleNamespace(hash="abc", name="Example")
    result = torrent_match_files.MatchResult(
        renames=[torrent_match_files.RenameOperation(index=0, old_path="old.mkv", new_path="new.mkv", size=10)],
        unmatched=[],
        ambiguous=[],
        matched_count=1,
    )

    assert torrent_match_files.apply_matches(FakeQBit(), [(torrent, result)]) == ["abc"]
    assert calls == [
        {
            "torrent_hash": "abc",
            "old_path": "old.mkv",
            "new_path": "new.mkv",
        }
    ]
