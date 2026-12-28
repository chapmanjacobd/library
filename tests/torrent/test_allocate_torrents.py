from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest

from library.torrent import allocate_torrents, torrents_start
from library.utils import db_utils


@pytest.mark.parametrize("allocated_column", [False, True])
def test_get_disks_uses_latest_host_snapshot(allocated_column):
    args = SimpleNamespace(
        database=":memory:",
        verbose=0,
        min_free_space=50,
        max_io_rate=100,
        hosts=None,
        include_disks=None,
        exclude_disks=None,
    )
    db = db_utils.connect(args)
    db["playlists"].insert_all(
        [
            {"id": 1, "path": "host", "time_modified": 100, "time_created": 10},
            {"id": 2, "path": "host", "time_modified": 200, "time_created": 20},
            {"id": 3, "path": "other", "time_modified": 100, "time_created": 10},
        ],
        pk="id",
    )
    disks = [
        {"playlists_id": 1, "path": "/mnt/d7", "free": 1000},
        {"playlists_id": 1, "path": "/mnt/removed", "free": 1000},
        {"playlists_id": 2, "path": "/mnt/d7", "free": 60 if allocated_column else 40},
        {"playlists_id": 2, "path": "/mnt/d9", "free": 500},
        {"playlists_id": 3, "path": "/mnt/d7", "free": 200},
    ]
    db["media"].insert_all(
        [
            d
            | {"total": 2000, "device_read_5s": 0, "device_write_5s": 0}
            | ({"allocated": 100 if d["playlists_id"] == 2 else 0} if allocated_column else {})
            for d in disks
        ]
    )

    assert allocate_torrents.get_disks(args, db) == [
        {"host": "other", "mountpoint": "/mnt/d7", "free": 200, "total": 2000},
        {"host": "host", "mountpoint": "/mnt/d9", "free": 400 if allocated_column else 500, "total": 2000},
    ]


def test_get_disks_ignores_deleted_snapshots_and_disks():
    args = SimpleNamespace(
        database=":memory:",
        verbose=0,
        min_free_space=50,
        max_io_rate=100,
        hosts=None,
        include_disks=None,
        exclude_disks=None,
    )
    db = db_utils.connect(args)
    db["playlists"].insert_all(
        [
            {"id": 1, "path": "host", "time_modified": 100, "time_created": 10, "time_deleted": 0},
            {"id": 2, "path": "host", "time_modified": 200, "time_created": 20, "time_deleted": 1},
        ],
        pk="id",
    )
    db["media"].insert_all(
        [
            {
                "playlists_id": 1,
                "path": "/mnt/active",
                "free": 1000,
                "total": 2000,
                "device_read_5s": 0,
                "device_write_5s": 0,
                "time_deleted": 0,
            },
            {
                "playlists_id": 1,
                "path": "/mnt/deleted-disk",
                "free": 1000,
                "total": 2000,
                "device_read_5s": 0,
                "device_write_5s": 0,
                "time_deleted": 1,
            },
            {
                "playlists_id": 2,
                "path": "/mnt/deleted-snapshot",
                "free": 1000,
                "total": 2000,
                "device_read_5s": 0,
                "device_write_5s": 0,
                "time_deleted": 0,
            },
        ]
    )

    assert allocate_torrents.get_disks(args, db) == [
        {"host": "host", "mountpoint": "/mnt/active", "free": 1000, "total": 2000},
    ]


@pytest.mark.parametrize(
    ("first_modified", "second_modified", "expected_free"),
    [(300, 200, 100), (100, None, 200), (200, 200, 200)],
)
def test_get_disks_snapshot_order(first_modified, second_modified, expected_free):
    args = SimpleNamespace(
        database=":memory:",
        verbose=0,
        min_free_space=50,
        max_io_rate=100,
        hosts=None,
        include_disks=None,
        exclude_disks=None,
    )
    db = db_utils.connect(args)
    db["playlists"].insert_all(
        [
            {"id": 1, "path": "host", "time_modified": first_modified, "time_created": 10},
            {"id": 2, "path": "host", "time_modified": second_modified, "time_created": 200},
        ],
        pk="id",
    )
    db["media"].insert_all(
        [
            {
                "playlists_id": i,
                "path": "/mnt/d7",
                "free": i * 100,
                "total": 1000,
                "device_read_5s": 0,
                "device_write_5s": 0,
            }
            for i in (1, 2)
        ]
    )

    assert allocate_torrents.get_disks(args, db) == [
        {"host": "host", "mountpoint": "/mnt/d7", "free": expected_free, "total": 1000},
    ]


def test_start_allocated_downloads_only_trashes_added_torrents(monkeypatch, tmp_path: Path):
    added = tmp_path / "added.torrent"
    skipped = tmp_path / "skipped.torrent"
    added.write_bytes(b"added")
    skipped.write_bytes(b"skipped")

    paramiko = ModuleType("paramiko")
    ssh_exception = ModuleType("paramiko.ssh_exception")

    class NoValidConnectionsError(Exception):
        pass

    class FakeSSH:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def load_system_host_keys(self):
            pass

        def set_missing_host_key_policy(self, _policy):
            pass

        def connect(self, _host):
            pass

    ssh_exception.NoValidConnectionsError = NoValidConnectionsError
    paramiko.ssh_exception = ssh_exception
    paramiko.SSHClient = FakeSSH
    paramiko.WarningPolicy = lambda: None
    monkeypatch.setitem(sys.modules, "paramiko", paramiko)
    monkeypatch.setitem(sys.modules, "paramiko.ssh_exception", ssh_exception)
    monkeypatch.setattr(allocate_torrents.argparse_utils, "forward_arggroups", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(
        allocate_torrents,
        "torrent_decode",
        lambda path: SimpleNamespace(
            info_hash=lambda: "hash_added" if path == str(added) else "hash_skipped"
        ),
    )

    def fake_cmd(_ssh, *_command, **_kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout=f"{torrents_start.ADDED_PREFIX}hash_added\n",
            stderr="",
        )

    monkeypatch.setattr(allocate_torrents.remote_processes, "cmd", fake_cmd)
    trashed = []
    monkeypatch.setattr(allocate_torrents, "trash", lambda _args, path, **_kwargs: trashed.append(path))

    args = SimpleNamespace(delete_torrent=True)
    disks = [
        {
            "host": "host",
            "mountpoint": "/mnt/d7",
            "downloads": [{"path": str(added)}, {"path": str(skipped)}],
        }
    ]

    allocate_torrents._start_allocated_downloads(args, disks)  # ruff: ignore[private-member-access]

    assert trashed == [str(added)]


def test_trash_added_torrents_matches_any_torrent_hash_version(monkeypatch, tmp_path: Path):
    path = tmp_path / "example.torrent"
    path.write_bytes(b"example")
    torrent = SimpleNamespace(
        info_hashes=lambda: SimpleNamespace(
            has_v1=lambda: True,
            v1="v1hash",
            has_v2=lambda: True,
            v2="v2fullhash",
        ),
        info_hash=lambda: "v2truncatedhash",
    )
    monkeypatch.setattr(allocate_torrents, "torrent_decode", lambda _path: torrent)
    file_hashes = allocate_torrents._decode_torrent_hashes([str(path)])  # ruff: ignore[private-member-access]
    trashed = []
    monkeypatch.setattr(allocate_torrents, "trash", lambda _args, path, **_kwargs: trashed.append(path))

    allocate_torrents._trash_added_torrents(  # ruff: ignore[private-member-access]
        SimpleNamespace(delete_torrent=True),
        [str(path)],
        file_hashes,
        {"v1hash"},
    )

    assert file_hashes[str(path)] == {"v1hash", "v2fullhash", "v2truncatedhash"}
    assert trashed == [str(path)]


def test_start_torrents_chunk_logs_skipped_torrent(monkeypatch, caplog):
    monkeypatch.setattr(allocate_torrents.argparse_utils, "forward_arggroups", lambda *_args, **_kwargs: [])
    stdout = (
        f"{torrents_start.SKIPPED_PREFIX}hash1\t/tmp/example.torrent\t"
        "already in qBittorrent: Example (hash1)\n"
    )
    monkeypatch.setattr(
        allocate_torrents.remote_processes,
        "cmd",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout=stdout, stderr=""),
    )

    handled = allocate_torrents._start_torrents_chunk(  # ruff: ignore[private-member-access]
        SimpleNamespace(),
        object(),
        {"host": "example.com", "mountpoint": "/mnt/example"},
        ["/tmp/example.torrent"],
    )

    assert handled == {"hash1"}
    assert "Skipped torrent /tmp/example.torrent on example.com: already in qBittorrent" in caplog.text


def test_skipped_torrents_parses_remote_skips():
    stdout = f"{torrents_start.SKIPPED_PREFIX}hash1\t/tmp/example.torrent\talready in qBittorrent: Example (hash1)"

    assert allocate_torrents._skipped_torrents(stdout) == [  # ruff: ignore[private-member-access]
        ("hash1", "/tmp/example.torrent", "already in qBittorrent: Example (hash1)")
    ]


def test_failed_torrents_parses_remote_failures():
    stdout = "\n".join(
        [
            f"{torrents_start.ADDED_PREFIX}hash_added",
            f"{torrents_start.FAILED_PREFIX}/tmp/example.torrent\talready in qBittorrent: Example (hash1)",
            f"{torrents_start.FAILED_PREFIX}/tmp/other.torrent\tinvalid torrent file: Torrent file is empty",
        ]
    )

    assert allocate_torrents._failed_torrents(stdout) == [  # ruff: ignore[private-member-access]
        ("/tmp/example.torrent", "already in qBittorrent: Example (hash1)"),
        ("/tmp/other.torrent", "invalid torrent file: Torrent file is empty"),
    ]
