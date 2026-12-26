"""Print environment and dependency versions for bug reports."""

from __future__ import annotations

import importlib.metadata
import platform
import shutil
import sqlite3
import subprocess
import sys

from library import usage as usage_mod
from library._version import __version__
from library.utils import arggroups, argparse_utils, config


def _command_version(command: str) -> str:
    path = shutil.which(command)
    if not path:
        return "not found"
    try:
        result = subprocess.run([command, "-version" if command in {"ffmpeg", "ffprobe"} else "--version"], capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return path
    text = (result.stdout or result.stderr or "").splitlines()
    version = text[0].strip() if text else ""
    return f"{path} ({version})" if version else path


def _package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "not installed"


def parse_args(argv: list[str] | None = None):
    parser = argparse_utils.ArgumentParser(usage=usage_mod.report)
    arggroups.debug(parser)
    args = parser.parse_args(argv)
    return args


def report(argv: list[str] | None = None) -> None:
    parse_args(argv)
    config_path = config.default_config_path()
    rows = [
        ("library", __version__),
        ("python", sys.version.split()[0]),
        ("platform", platform.platform()),
        ("sqlite", sqlite3.sqlite_version),
        ("ffmpeg", _command_version("ffmpeg")),
        ("ffprobe", _command_version("ffprobe")),
        ("yt-dlp", _package_version("yt-dlp")),
        ("gallery-dl", _package_version("gallery-dl")),
        ("config", f"{config_path} ({'exists' if config_path.exists() else 'missing'})"),
    ]
    width = max(len(name) for name, _ in rows)
    for name, value in rows:
        print(f"{name.ljust(width)}  {value}")
