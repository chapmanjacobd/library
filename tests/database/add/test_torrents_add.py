import sys
from types import SimpleNamespace

import pytest

from library.database.add import torrents_add


class FakeMedia:
    @staticmethod
    def detect_fts():
        return True


class FakeDB:
    def __getitem__(self, key):
        assert key == "media"
        return FakeMedia()


def test_parse_args_accepts_delete_unplayable(monkeypatch, tmp_path):
    monkeypatch.setattr(
        sys,
        "argv",
        ["database add torrents", "--simulate", "--delete-unplayable", ":memory:", str(tmp_path)],
    )

    args = torrents_add.parse_args()

    assert args.delete_unplayable is True


def test_torrent_decode_rejects_missing_and_empty_files(tmp_path):
    missing = tmp_path / "missing.torrent"
    empty = tmp_path / "empty.torrent"
    empty.touch()

    with pytest.raises(FileNotFoundError, match="Torrent file not found"):
        torrents_add.torrent_decode(missing)
    with pytest.raises(ValueError, match="Torrent file is empty"):
        torrents_add.torrent_decode(empty)
    with pytest.raises(ValueError, match="Torrent path is not a file"):
        torrents_add.torrent_decode(tmp_path)


@pytest.mark.parametrize("delete_unplayable", [False, True])
def test_torrents_add_deletes_corrupt_or_empty_torrents(monkeypatch, tmp_path, delete_unplayable):
    path = tmp_path / "bad.torrent"
    path.touch()
    args = SimpleNamespace(delete_unplayable=delete_unplayable, db=FakeDB(), verbose=0)
    deleted = []

    monkeypatch.setattr(torrents_add, "parse_args", lambda: args)
    monkeypatch.setattr(torrents_add.db_playlists, "create", lambda _args: None)
    monkeypatch.setattr(torrents_add.db_media, "create", lambda _args: None)
    monkeypatch.setattr(torrents_add.shell_utils, "gen_paths", lambda _args, **_kwargs: {str(path)})
    monkeypatch.setattr(torrents_add, "_scan_torrent_paths", lambda _args, _paths: ([str(path)], set()))
    monkeypatch.setattr(torrents_add, "extract_metadata", lambda _path: (_ for _ in ()).throw(ValueError("invalid")))
    monkeypatch.setattr(
        torrents_add,
        "trash",
        lambda _args, deleted_path, **_kwargs: deleted.append(deleted_path),
    )

    torrents_add.torrents_add()

    assert deleted == ([str(path)] if delete_unplayable else [])
