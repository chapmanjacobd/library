#!/usr/bin/env pytest

"""Tests for ``qbt.file.sizes`` automated duplicate decisions."""

from io import StringIO
from types import SimpleNamespace

import pytest

from library.torrent import torrents_dedupe


@pytest.fixture
def qbt_sizes():
    return torrents_dedupe


def make_args(**overrides):
    defaults = {
        "min_age_days": 60.0,
        "cross_seed": False,
        "size_ratio": 0.8,
        "file_similarity": 0.8,
        "name_similarity": 0.8,
        "simulate": False,
    }
    return SimpleNamespace(**{**defaults, **overrides})


def make_torrent(
    qbt_sizes,
    *,
    name="sample-release.mkv",
    host="127.0.0.1:8080",
    torrent_hash="a" * 40,
    progress=1.0,
    added_on=1000.0,
    tracker="https://tracker-a.example/announce",
    save_path="/mnt/original",
    file_names=("sample-release.mkv",),
    file_sizes=(1000,),
):
    return qbt_sizes.TorrentRecord(
        host=host,
        hash=torrent_hash,
        name=name,
        total_size=sum(file_sizes),
        progress=progress,
        added_on=added_on,
        tracker=tracker,
        save_path=save_path,
        download_path=save_path,
        content_path=f"{save_path}/{file_names[0]}",
        files=tuple(
            qbt_sizes.TorrentFile(
                index=index, name=file_name, size=file_size, progress=progress
            )
            for index, (file_name, file_size) in enumerate(
                zip(file_names, file_sizes, strict=True)
            )
        ),
    )


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("item-2179900-HD", "item-2160811-HD"),
        ("item-1000001-HD", "item-1000002-HD"),
    ],
)
def test_similar_prefix_names_with_different_ids_are_not_similar_enough(
    qbt_sizes, first, second
):
    assert qbt_sizes.name_similarity(first, second) < 0.8


def test_identical_names_are_very_similar(qbt_sizes):
    name = "sample-release.mkv"

    assert qbt_sizes.name_similarity(name, name) == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("sample title", "sample title (2020) (extended)"),
        ("sample title (2020) (extended)", "sample title"),
        ("Sample Title", "sample title (2020)"),
    ],
)
def test_name_prefix_is_very_similar(qbt_sizes, first, second):
    assert qbt_sizes.name_similarity(first, second) >= 0.8


def test_prefix_name_pair_is_not_skipped(qbt_sizes):
    complete = make_torrent(
        qbt_sizes,
        name="sample title",
        torrent_hash="a" * 40,
        progress=1.0,
    )
    empty = make_torrent(
        qbt_sizes,
        name="sample title (2020) (extended)",
        torrent_hash="b" * 40,
        progress=0.0,
        tracker="https://tracker-b.example/announce",
    )

    decision = qbt_sizes.compare_torrents(complete, empty, make_args(), now=10_000.0)

    assert decision is not None
    assert decision.action == "delete_no_progress"


def test_dissimilar_names_are_skipped_even_when_files_match(qbt_sizes):
    first = make_torrent(qbt_sizes, name="item-2179900-HD", torrent_hash="a" * 40)
    second = make_torrent(qbt_sizes, name="item-2160811-HD", torrent_hash="b" * 40)

    decision = qbt_sizes.compare_torrents(first, second, make_args(), now=10_000.0)

    assert decision is not None
    assert decision.action == "skip"
    assert decision.reason == "names differ"


def test_complete_torrent_removes_zero_progress_duplicate(qbt_sizes):
    complete = make_torrent(
        qbt_sizes, torrent_hash="a" * 40, progress=1.0, added_on=3000.0
    )
    empty = make_torrent(
        qbt_sizes,
        torrent_hash="b" * 40,
        progress=0.0,
        added_on=1000.0,
        tracker="https://tracker-b.example/announce",
    )

    decision = qbt_sizes.compare_torrents(complete, empty, make_args(), now=10_000.0)

    assert decision is not None
    assert decision.action == "delete_no_progress"
    assert decision.original.hash == "a" * 40
    assert decision.duplicate.hash == "b" * 40


def test_zero_progress_older_torrent_still_removed_when_other_is_complete(qbt_sizes):
    empty = make_torrent(
        qbt_sizes, torrent_hash="a" * 40, progress=0.0, added_on=1000.0
    )
    complete = make_torrent(
        qbt_sizes, torrent_hash="b" * 40, progress=1.0, added_on=3000.0
    )

    decision = qbt_sizes.compare_torrents(empty, complete, make_args(), now=10_000.0)

    assert decision is not None
    assert decision.action == "delete_no_progress"
    assert decision.original.hash == "b" * 40
    assert decision.duplicate.hash == "a" * 40


def test_old_duplicates_delete_duplicate_with_separate_files(qbt_sizes):
    old = 1_000_000.0
    now = old + 61 * 86400
    original = make_torrent(
        qbt_sizes, torrent_hash="a" * 40, added_on=old, save_path="/mnt/a"
    )
    duplicate = make_torrent(
        qbt_sizes,
        torrent_hash="b" * 40,
        added_on=old + 1 * 86400,
        save_path="/mnt/b",
    )

    decision = qbt_sizes.compare_torrents(original, duplicate, make_args(), now=now)

    assert decision is not None
    assert decision.action == "delete_duplicate_with_files"
    assert decision.original.hash == "a" * 40
    assert decision.duplicate.hash == "b" * 40


def test_old_duplicates_with_shared_files_keep_files(qbt_sizes):
    old = 1_000_000.0
    now = old + 61 * 86400
    original = make_torrent(
        qbt_sizes, torrent_hash="a" * 40, added_on=old, save_path="/mnt/shared"
    )
    duplicate = make_torrent(
        qbt_sizes, torrent_hash="b" * 40, added_on=old, save_path="/mnt/shared"
    )

    decision = qbt_sizes.compare_torrents(original, duplicate, make_args(), now=now)

    assert decision is not None
    assert decision.action == "delete_duplicate_torrent_only"


def test_young_duplicates_are_skipped_without_cross_seed(qbt_sizes):
    now = 1_000_000.0
    original = make_torrent(
        qbt_sizes, torrent_hash="a" * 40, added_on=now - 10 * 86400, save_path="/mnt/a"
    )
    duplicate = make_torrent(
        qbt_sizes, torrent_hash="b" * 40, added_on=now - 10 * 86400, save_path="/mnt/b"
    )

    decision = qbt_sizes.compare_torrents(original, duplicate, make_args(), now=now)

    assert decision is not None
    assert decision.action == "skip"
    assert "not at least 60" in decision.reason


def test_young_duplicates_cross_seed_when_flag_enabled(qbt_sizes):
    now = 1_000_000.0
    original = make_torrent(
        qbt_sizes, torrent_hash="a" * 40, added_on=now - 10 * 86400, save_path="/mnt/a"
    )
    duplicate = make_torrent(
        qbt_sizes, torrent_hash="b" * 40, added_on=now - 10 * 86400, save_path="/mnt/b"
    )

    decision = qbt_sizes.compare_torrents(
        original, duplicate, make_args(cross_seed=True), now=now
    )

    assert decision is not None
    assert decision.action == "cross_seed_dedupe"


def test_cross_seed_skips_when_files_already_shared(qbt_sizes):
    now = 1_000_000.0
    original = make_torrent(
        qbt_sizes, torrent_hash="a" * 40, added_on=now, save_path="/mnt/shared"
    )
    duplicate = make_torrent(
        qbt_sizes, torrent_hash="b" * 40, added_on=now, save_path="/mnt/shared"
    )

    decision = qbt_sizes.compare_torrents(
        original, duplicate, make_args(cross_seed=True), now=now
    )

    assert decision is not None
    assert decision.action == "skip"
    assert "already cross-seeded" in decision.reason


def test_cross_seed_skips_incomplete_duplicates(qbt_sizes):
    now = 1_000_000.0
    original = make_torrent(
        qbt_sizes, torrent_hash="a" * 40, progress=1.0, added_on=now, save_path="/mnt/a"
    )
    duplicate = make_torrent(
        qbt_sizes, torrent_hash="b" * 40, progress=0.5, added_on=now, save_path="/mnt/b"
    )

    decision = qbt_sizes.compare_torrents(
        original, duplicate, make_args(cross_seed=True), now=now
    )

    assert decision is not None
    assert decision.action == "skip"
    assert "both torrents to be complete" in decision.reason


def test_age_threshold_boundary_counts_as_old(qbt_sizes):
    now = 10_000_000.0
    added_on = now - 60 * 86400
    original = make_torrent(
        qbt_sizes, torrent_hash="a" * 40, added_on=added_on, save_path="/mnt/a"
    )
    duplicate = make_torrent(
        qbt_sizes, torrent_hash="b" * 40, added_on=added_on, save_path="/mnt/b"
    )

    decision = qbt_sizes.compare_torrents(original, duplicate, make_args(), now=now)

    assert decision is not None
    assert decision.action == "delete_duplicate_with_files"


class FakeDeleteClient:
    def __init__(self):
        self.delete_calls = []

    def torrents_delete(self, delete_files=False, torrent_hashes=None):
        self.delete_calls.append((delete_files, list(torrent_hashes or [])))


@pytest.mark.parametrize(
    ("action", "delete_files"),
    [
        ("delete_no_progress", False),
        ("delete_duplicate_torrent_only", False),
        ("delete_duplicate_with_files", True),
    ],
)
def test_execute_delete_decision_uses_correct_delete_files_flag(
    qbt_sizes, action, delete_files
):
    original = make_torrent(qbt_sizes, torrent_hash="a" * 40, save_path="/mnt/a")
    duplicate = make_torrent(qbt_sizes, torrent_hash="b" * 40, save_path="/mnt/b")
    decision = qbt_sizes.Decision(action, "test", original, duplicate, 1.0, 1.0)
    client = FakeDeleteClient()

    ok = qbt_sizes.execute_decision(decision, make_args(), {duplicate.host: client})

    assert ok is True
    assert client.delete_calls == [(delete_files, ["b" * 40])]


def test_execute_skip_does_not_touch_qbittorrent(qbt_sizes):
    original = make_torrent(qbt_sizes, torrent_hash="a" * 40)
    duplicate = make_torrent(qbt_sizes, torrent_hash="b" * 40)
    decision = qbt_sizes.Decision("skip", "names differ", original, duplicate, 1.0, 0.1)
    client = FakeDeleteClient()

    ok = qbt_sizes.execute_decision(decision, make_args(), {duplicate.host: client})

    assert ok is True
    assert client.delete_calls == []


def test_simulate_does_not_delete(qbt_sizes):
    original = make_torrent(qbt_sizes, torrent_hash="a" * 40, save_path="/mnt/a")
    duplicate = make_torrent(qbt_sizes, torrent_hash="b" * 40, save_path="/mnt/b")
    decision = qbt_sizes.Decision(
        "delete_duplicate_with_files", "test", original, duplicate, 1.0, 1.0
    )
    client = FakeDeleteClient()

    ok = qbt_sizes.execute_decision(
        decision, make_args(simulate=True), {duplicate.host: client}
    )

    assert ok is True
    assert client.delete_calls == []


def test_simulate_table_lists_decisions_with_names_trackers_and_reasons(qbt_sizes):
    now = 10_000.0
    skip_decision = qbt_sizes.Decision(
        "skip",
        "names differ",
        make_torrent(
            qbt_sizes,
            name="sample-a.mkv",
            torrent_hash="a" * 40,
            tracker="https://tracker-a.example/announce",
        ),
        make_torrent(
            qbt_sizes,
            name="sample-b.mkv",
            torrent_hash="b" * 40,
            tracker="https://tracker-b.example/announce",
        ),
        1.0,
        0.1,
    )
    delete_decision = qbt_sizes.Decision(
        "delete_no_progress",
        "duplicate has 0% progress",
        make_torrent(qbt_sizes, name="sample-c.mkv", torrent_hash="c" * 40),
        make_torrent(
            qbt_sizes,
            name="sample-c.mkv",
            torrent_hash="d" * 40,
            progress=0.0,
            tracker="tracker-b.example",
        ),
        1.0,
        1.0,
    )
    output = StringIO()

    qbt_sizes.print_decision_table([skip_decision, delete_decision], now, file=output)

    text = output.getvalue()
    assert "Simulation: 2 decision(s)" in text
    assert "action" in text
    assert "trackers" in text
    assert "skip" in text
    assert "delete no-progress" in text
    assert "sample-a.mkv" in text
    assert "sample-c.mkv" in text
    assert "duplicate has 0% progress" in text
    assert "1.00" in text


def test_iter_decisions_skips_beyond_size_ratio_window(qbt_sizes):
    small = make_torrent(
        qbt_sizes,
        torrent_hash="a" * 40,
        file_sizes=(1000,),
        save_path="/mnt/a",
    )
    too_large = make_torrent(
        qbt_sizes,
        torrent_hash="b" * 40,
        file_sizes=(2000,),
        save_path="/mnt/b",
    )

    decisions = list(
        qbt_sizes.iter_decisions([small, too_large], make_args(), now=10_000.0)
    )

    assert decisions == []


def test_iter_decisions_stops_after_torrent_handled(qbt_sizes):
    old = 1_000_000.0
    now = old + 100 * 86400
    first = make_torrent(
        qbt_sizes, torrent_hash="a" * 40, added_on=old, save_path="/mnt/a"
    )
    second = make_torrent(
        qbt_sizes, torrent_hash="b" * 40, added_on=old, save_path="/mnt/b"
    )
    third = make_torrent(
        qbt_sizes, torrent_hash="c" * 40, added_on=old, save_path="/mnt/c"
    )
    handled = {("127.0.0.1:8080", "b" * 40)}

    decisions = list(
        qbt_sizes.iter_decisions(
            [first, second, third], make_args(), now=now, handled=handled
        )
    )

    pair_hashes = {frozenset((d.original.hash, d.duplicate.hash)) for d in decisions}
    assert frozenset(("b" * 40, "c" * 40)) not in pair_hashes


class FakeCrossSeedClient:
    def __init__(self, duplicate_hash, *, recheck_progress=1.0, original_save_path=""):
        self.duplicate_hash = duplicate_hash
        self.recheck_progress = recheck_progress
        self.original_save_path = original_save_path
        self.torrents = {
            duplicate_hash: SimpleNamespace(state="uploading", progress=1.0)
        }
        self.deleted = []
        self.added = []
        self.renamed = []
        self.rechecked = []
        self.started = []

    @staticmethod
    def torrents_export(torrent_hash):
        _ = torrent_hash
        return b"torrent-bytes"

    def torrents_delete(self, delete_files=False, torrent_hashes=None):
        self.deleted.append((delete_files, list(torrent_hashes or [])))
        for torrent_hash in torrent_hashes or []:
            self.torrents.pop(torrent_hash, None)

    def torrents_add(self, **kwargs):
        save_path = kwargs["save_path"]
        self.added.append(save_path)
        progress = (
            self.recheck_progress if save_path == self.original_save_path else 1.0
        )
        self.torrents[self.duplicate_hash] = SimpleNamespace(
            state="checking", progress=progress, save_path=save_path
        )

    def torrents_rename_file(self, **kwargs):
        self.renamed.append(kwargs)

    def torrents_recheck(self, torrent_hashes=None):
        self.rechecked.extend(torrent_hashes or [])
        for torrent_hash in torrent_hashes or []:
            if torrent_hash in self.torrents:
                self.torrents[torrent_hash].state = "uploading"

    def torrents_start(self, torrent_hashes=None):
        self.started.extend(torrent_hashes or [])

    def torrents_info(self, torrent_hashes=None):
        hashes = torrent_hashes or []
        return [self.torrents[h] for h in hashes if h in self.torrents]


def test_cross_seed_torrent_retargets_duplicate_and_trashes_old_copy(
    qbt_sizes, tmp_path, monkeypatch
):
    original_dir = tmp_path / "original"
    duplicate_dir = tmp_path / "duplicate"
    original_dir.mkdir()
    duplicate_dir.mkdir()
    (original_dir / "sample-file.mkv").write_bytes(b"same-content")
    duplicate_file = duplicate_dir / "sample-file.mkv"
    duplicate_file.write_bytes(b"same-content")

    original = make_torrent(
        qbt_sizes,
        torrent_hash="a" * 40,
        save_path=str(original_dir),
        file_names=("sample-file.mkv",),
        file_sizes=(12,),
    )
    duplicate = make_torrent(
        qbt_sizes,
        torrent_hash="b" * 40,
        save_path=str(duplicate_dir),
        file_names=("sample-file.mkv",),
        file_sizes=(12,),
    )

    client = FakeCrossSeedClient(duplicate.hash, original_save_path=str(original_dir))
    trashed = []
    monkeypatch.setattr(
        qbt_sizes, "trash_file", lambda _args, path: trashed.append(path)
    )

    ok, message = qbt_sizes.cross_seed_torrent(
        make_args(), client, original, duplicate, sleep_fn=lambda _seconds: None
    )

    assert ok is True
    assert client.added == [str(original_dir)]
    assert client.rechecked == [duplicate.hash]
    assert client.started == [duplicate.hash]
    assert trashed == [duplicate_file]
    assert "removed 1 duplicate file" in message


def test_cross_seed_torrent_restores_duplicate_when_check_fails(
    qbt_sizes, tmp_path, monkeypatch
):
    original_dir = tmp_path / "original"
    duplicate_dir = tmp_path / "duplicate"
    original_dir.mkdir()
    duplicate_dir.mkdir()
    (original_dir / "sample-file.mkv").write_bytes(b"same-content")
    (duplicate_dir / "sample-file.mkv").write_bytes(b"same-content")

    original = make_torrent(
        qbt_sizes,
        torrent_hash="a" * 40,
        save_path=str(original_dir),
        file_names=("sample-file.mkv",),
        file_sizes=(12,),
    )
    duplicate = make_torrent(
        qbt_sizes,
        torrent_hash="b" * 40,
        save_path=str(duplicate_dir),
        file_names=("sample-file.mkv",),
        file_sizes=(12,),
    )

    client = FakeCrossSeedClient(
        duplicate.hash,
        recheck_progress=0.5,
        original_save_path=str(original_dir),
    )
    trashed = []
    monkeypatch.setattr(
        qbt_sizes, "trash_file", lambda _args, path: trashed.append(path)
    )
    monkeypatch.setattr(qbt_sizes, "wait_for_recheck", lambda *_args, **_kwargs: True)

    ok, message = qbt_sizes.cross_seed_torrent(
        make_args(), client, original, duplicate, sleep_fn=lambda _seconds: None
    )

    assert ok is False
    assert "cross-seed failed" in message
    assert client.added == [str(original_dir), str(duplicate_dir)]
    assert trashed == []


def test_trash_file_invokes_trash_command_without_capturing_output(tmp_path, monkeypatch):
    import subprocess  # ruff: ignore[suspicious-subprocess-import]

    from library.torrent import torrents_dedupe

    path = tmp_path / "duplicate.torrent"
    path.write_bytes(b"x")
    calls = []
    monkeypatch.setattr(torrents_dedupe.shutil, "which", lambda command: command)
    monkeypatch.setattr(
        torrents_dedupe.subprocess,
        "run",
        lambda command, **kwargs: calls.append((command, kwargs)) or subprocess.CompletedProcess(command, 0),
    )

    torrents_dedupe.trash_file(SimpleNamespace(trash_cmd="trash", simulate=False), path)

    assert calls == [(["trash", str(path)], {"check": False})]
