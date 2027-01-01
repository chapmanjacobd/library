from types import SimpleNamespace

from library.torrent import torrents_file_counts


def test_file_count_lines_prints_total_size_and_file_count(monkeypatch):
    monkeypatch.setattr(
        torrents_file_counts.torrents_info,
        "torrent_files",
        lambda _torrent: [SimpleNamespace(name="a.mkv", size=10), SimpleNamespace(name="b.mkv", size=20)],
    )

    assert list(torrents_file_counts.file_count_lines([SimpleNamespace(total_size=30)], folders=False)) == ["30\t2"]


def test_file_count_lines_groups_by_folder(monkeypatch):
    files = [
        SimpleNamespace(name="one/a.mkv", size=10),
        SimpleNamespace(name="one/b.mkv", size=20),
        SimpleNamespace(name="two/c.mkv", size=5),
    ]
    monkeypatch.setattr(torrents_file_counts.torrents_info, "torrent_files", lambda _torrent: files)

    assert list(torrents_file_counts.file_count_lines([SimpleNamespace(total_size=35)], folders=True)) == [
        "30\t2",
        "5\t1",
    ]
