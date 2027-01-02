import sys
from types import SimpleNamespace

from library.filesystem.torrents import sort


class FakeStorage:
    def __init__(self, names):
        self.names = names

    def num_files(self):
        return len(self.names)

    def file_path(self, index):
        return self.names[index]


def test_check_torrents_moves_complete_partial_and_new(tmp_path, monkeypatch):
    torrent_dir = tmp_path / "torrents"
    files_dir = tmp_path / "files"
    torrent_dir.mkdir()
    files_dir.mkdir()
    (files_dir / "present.mkv").write_bytes(b"ready")
    torrents = {
        "complete.torrent": ["present.mkv"],
        "new.torrent": ["missing.mkv"],
        "partial.torrent": ["present.mkv", "missing.mkv"],
    }
    for name in torrents:
        (torrent_dir / name).write_bytes(b"x")
    monkeypatch.setattr(
        sort,
        "load_torrent",
        lambda path: SimpleNamespace(files=lambda: FakeStorage(torrents[path.name])),
    )

    sort.check_torrents(torrent_dir, files_dir)

    assert sorted(p.name for p in (tmp_path / "complete").glob("*.torrent")) == ["complete.torrent"]
    assert sorted(p.name for p in (tmp_path / "partial").glob("*.torrent")) == ["partial.torrent"]
    assert sorted(p.name for p in (tmp_path / "new").glob("*.torrent")) == ["new.torrent"]


def test_parse_args_accepts_global_debug_options(monkeypatch, tmp_path):
    torrents_dir = tmp_path / "torrents"
    files_dir = tmp_path / "files"
    monkeypatch.setattr(
        sys,
        "argv",
        ["library", str(torrents_dir), str(files_dir), "--verbose"],
    )

    args = sort.parse_args()

    assert args.torrent_folder == str(torrents_dir)
    assert args.files_folder == str(files_dir)
    assert args.verbose == 1
