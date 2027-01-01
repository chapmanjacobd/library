from pathlib import Path

from library.filesystem.torrents import dedupe


def _metadata(path, sizes, *, time_uploaded=0):
    return {
        "path": path,
        "time_uploaded": time_uploaded,
        "time_modified": 0,
        "time_created": 0,
        "size": sum(sizes),
        "files": [{"path": f"file-{index}", "size": size} for index, size in enumerate(sizes)],
    }


def test_find_duplicate_groups_groups_matching_file_lists():
    torrents = [
        ("one.torrent", _metadata("one.torrent", [10, 20])),
        ("two.torrent", _metadata("two.torrent", [20, 10])),
        ("three.torrent", _metadata("three.torrent", [10, 30])),
    ]

    groups = dedupe.find_duplicate_groups(torrents, min_size=1)

    assert [[path for path, _ in group] for group in groups] == [["one.torrent", "two.torrent"]]


def test_choose_duplicate_prefers_older_torrent():
    group = [
        ("one.torrent", _metadata("one.torrent", [10], time_uploaded=100)),
        ("two.torrent", _metadata("two.torrent", [10], time_uploaded=50)),
    ]

    assert dedupe.choose_duplicate(group)["path"] == "two.torrent"


def test_group_by_date_extracts_iso_dates(tmp_path):
    paths = [
        tmp_path / "Release.2020-01-02.torrent",
        tmp_path / "Other.2020-01-02.torrent",
        tmp_path / "Undated.torrent",
    ]

    groups = dedupe.group_by_date(paths)

    assert list(groups) == ["2020-01-02"]
    assert [path.name for path in groups["2020-01-02"]] == [
        "Release.2020-01-02.torrent",
        "Other.2020-01-02.torrent",
    ]


def test_find_suffix_pairs_matches_existing_base_file(tmp_path):
    base = tmp_path / "Release.torrent"
    duplicate = tmp_path / "Release_2.torrent"
    base.write_bytes(b"x")
    duplicate.write_bytes(b"x")

    assert dedupe.find_suffix_pairs([tmp_path]) == [(base, duplicate)]
    assert Path(base).exists()


def test_find_duplicate_groups_reports_all_overlapping_pairs():
    torrents = [
        ("a.torrent", _metadata("a.torrent", [11, 22])),
        ("b.torrent", _metadata("b.torrent", [11, 22, 33])),
        ("c.torrent", _metadata("c.torrent", [11, 22, 33, 44])),
    ]

    groups = dedupe.find_duplicate_groups(torrents, min_size=1)

    grouped_paths = [sorted(path for path, _ in group) for group in groups]
    assert ["a.torrent", "b.torrent", "c.torrent"] in grouped_paths
    assert ["b.torrent", "c.torrent"] in grouped_paths


def test_equal_file_counts_with_different_sizes_are_not_duplicates():
    torrents = [
        ("one.torrent", _metadata("one.torrent", [10 * 1024 * 1024, 10 * 1024 * 1024, 1])),
        ("two.torrent", _metadata("two.torrent", [10 * 1024 * 1024, 20 * 1024 * 1024, 1])),
    ]

    groups = dedupe.find_duplicate_groups(torrents, min_size=1)

    assert groups == []


def test_show_similar_torrents_calls_cluster_paths_with_args(monkeypatch, capsys):
    from types import SimpleNamespace

    seen = {}

    def fake_cluster_paths(args, paths):
        seen["args"] = args
        seen["paths"] = paths
        return [{"grouped_paths": paths, "common_path": "/tmp"}]

    monkeypatch.setattr(dedupe.cluster_sort, "cluster_paths", fake_cluster_paths)
    monkeypatch.setattr(dedupe, "load_torrent", lambda _path: SimpleNamespace(total_size=100))

    args = SimpleNamespace(
        paths=["a.torrent", "b.torrent"],
        only_originals=False,
        only_duplicates=False,
        small=False,
        size=False,
        verbose=0,
        tfidf=True,
        clusters=None,
        stop_words=None,
        wordllama={},
    )

    dedupe.show_similar_torrents(args)

    assert seen == {"args": args, "paths": ["a.torrent", "b.torrent"]}
    assert capsys.readouterr().out == "Duplicate groups:\na.torrent\nb.torrent\n\n"


def test_dedupe_by_date_expands_directories_recursively(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace

    nested = tmp_path / "nested"
    nested.mkdir()
    first = nested / "Release.2020-01-02.torrent"
    second = tmp_path / "Other.2020-01-02.torrent"
    first.write_bytes(b"x")
    second.write_bytes(b"x")

    monkeypatch.setattr(
        dedupe,
        "load_torrent",
        lambda path: SimpleNamespace(files=[SimpleNamespace(length=len(path.name))]),
    )
    args = SimpleNamespace(
        paths=[str(tmp_path)],
        delete_files=False,
        simulate=False,
        ext=(),
        from_json=False,
        exclude=None,
        exclude_dirs=None,
    )

    dedupe.dedupe_by_date(args)

    output = capsys.readouterr().out
    assert "Files: 2 Originals: 1 Unique: 0" in output
    assert str(first) in output
    assert str(second) in output


def test_dedupe_exact_prints_similarity_rationale_and_time_fallback(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace

    first = tmp_path / "old.torrent"
    second = tmp_path / "new.torrent"
    first.write_bytes(b"x")
    second.write_bytes(b"x")

    def metadata(path):
        if path == first:
            return _metadata(
                "old.torrent",
                [10 * 1024 * 1024, 10 * 1024 * 1024],
                time_uploaded=0,
            ) | {"time_modified": 100}
        return _metadata(
            "new.torrent",
            [10 * 1024 * 1024, 10 * 1024 * 1024, 20 * 1024 * 1024],
            time_uploaded=200,
        )

    monkeypatch.setattr(dedupe, "recursive_torrents", lambda _paths: [first, second])
    monkeypatch.setattr(dedupe.torrents_add, "extract_metadata", metadata)

    monkeypatch.setattr(dedupe.strings, "relative_datetime", lambda value: f"timestamp-{value}")
    args = SimpleNamespace(
        paths=[str(tmp_path)],
        min_size=1,
        simulate=True,
        no_confirm=True,
    )

    dedupe.dedupe_exact(args)

    output = capsys.readouterr().out
    assert "50.00% similar:" in output
    assert "Delete left (Older, fewer files)" in output
    assert "timestamp-100" in output
