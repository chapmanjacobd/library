import json

import pytest

from library.__main__ import library as lb


def test_convert_db_copies_media_and_playlists(tmp_path):
    duckdb = pytest.importorskip("duckdb")

    media = tmp_path / "media"
    media.mkdir()
    first = media / "first.txt"
    second = media / "second.txt"
    first.write_text("first")
    second.write_text("second")

    source = tmp_path / "library.sqlite.db"
    lb(["fsadd", "--fs", str(source), str(media)])
    target = source.with_suffix(".duckdb")

    lb(["database", "convert", str(source)])

    assert source.is_file()
    assert target.is_file()

    with duckdb.connect(str(target), read_only=True) as connection:
        media_paths = [row[0] for row in connection.execute("SELECT path FROM media ORDER BY path").fetchall()]
        playlists = connection.execute("SELECT path, extractor_config FROM playlists").fetchall()

    assert media_paths == [str(first), str(second)]
    assert len(playlists) == 1
    assert playlists[0][0] == str(media)
    assert json.loads(playlists[0][1])["profiles"] == ["filesystem"]
