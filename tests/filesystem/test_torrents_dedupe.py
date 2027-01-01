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
