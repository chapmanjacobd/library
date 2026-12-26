import argparse
import shlex
from pathlib import Path
from shutil import which

import pytest

from library.__main__ import library as lb
from library.shrink.process_text import _package_epub
from library.utils import nums, path_utils


def test_package_epub_passes_output_profile_as_two_arguments(capsys):
    args = argparse.Namespace(simulate=True)

    _package_epub(args, Path("book.opf"), Path("book.epub"), Path("style.css"))

    command = shlex.split(capsys.readouterr().out)
    assert command[command.index("--output-profile") + 1] == "tablet"


@pytest.mark.skipif(not which("calibre"), reason="requires calibre")
def test_process_text_too_small(tmp_path):
    source_path = tmp_path / "small.txt"
    source_path.write_text("Small local input.\n", encoding="utf-8")

    lb(["process-text", f"--prefix={tmp_path}", str(source_path)])

    assert path_utils.folder_size(tmp_path) < nums.human_to_bytes("163Ki")
    # TODO: add test for large enough source file
