from pathlib import Path

from library.__main__ import library as lb


def test_clean_files_removes_partials_empty_files_and_dirs(tmp_path):
    (tmp_path / "dir" / "nested").mkdir(parents=True)
    partial = tmp_path / "dir" / "nested" / "video.mp4.part"
    partial.write_bytes(b"partial")
    empty_file = tmp_path / "dir" / "empty.txt"
    empty_file.write_bytes(b"")
    keep = tmp_path / "dir" / "keep.txt"
    keep.write_text("keep")
    empty_dir = tmp_path / "dir" / "empty-dir"
    empty_dir.mkdir()

    lb(["file", "clean", str(tmp_path), "--empty-files"])

    assert not partial.exists()
    assert not empty_file.exists()
    assert not empty_dir.exists()
    assert keep.read_text() == "keep"
    assert (tmp_path / "dir").exists()


def test_clean_files_simulate_changes_nothing(tmp_path, capsys):
    partial = tmp_path / "video.mp4.part"
    partial.write_bytes(b"partial")
    empty_dir = tmp_path / "empty-dir"
    empty_dir.mkdir()

    lb(["file", "clean", str(tmp_path), "--simulate"])

    assert partial.exists()
    assert empty_dir.exists()
    output = capsys.readouterr().out
    assert str(partial) in output
    assert str(empty_dir) in output
    assert "Would delete 2 item(s)" in output


def test_clean_files_can_disable_partials_and_empty_dirs(tmp_path):
    partial = tmp_path / "video.mp4.part"
    partial.write_bytes(b"partial")
    empty_dir = tmp_path / "empty-dir"
    empty_dir.mkdir()

    lb(["file", "clean", str(tmp_path), "--no-partials", "--no-empty-dirs"])

    assert partial.exists()
    assert empty_dir.exists()
