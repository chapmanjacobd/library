"""Clean partial downloads, empty files, and empty directories."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

PARTIAL_SUFFIXES = (".part",)


def is_partial_file(name: str) -> bool:
    return name.endswith(PARTIAL_SUFFIXES)


def iter_partial_files(root: str | os.PathLike) -> Iterator[Path]:
    root = Path(root)
    if not root.exists():
        return
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if is_partial_file(name):
                path = Path(dirpath, name)
                if path.is_file() and not path.is_symlink():
                    yield path


def iter_empty_files(root: str | os.PathLike) -> Iterator[Path]:
    root = Path(root)
    if not root.exists():
        return
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            path = Path(dirpath, name)
            try:
                if path.is_file() and not path.is_symlink() and path.stat().st_size == 0:
                    yield path
            except OSError:
                continue


def iter_empty_dirs(root: str | os.PathLike) -> Iterator[Path]:
    """Yield empty subdirectories bottom-up, without including ``root`` itself."""
    root = Path(root)
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        directory = Path(dirpath)
        if directory == root:
            continue
        try:
            if directory.is_symlink():
                continue
            if not any(directory.iterdir()):
                yield directory
            elif dirnames is not None:
                # walk yields parents after children; check again after potential removals by caller
                if not any(directory.iterdir()):
                    yield directory
        except OSError:
            continue


def remove_partial_files(root: str | os.PathLike, *, simulate: bool = False) -> list[Path]:
    removed = []
    for path in iter_partial_files(root):
        if not simulate:
            try:
                path.unlink()
            except OSError:
                continue
        removed.append(path)
    return removed


def remove_empty_files(root: str | os.PathLike, *, simulate: bool = False) -> list[Path]:
    removed = []
    for path in iter_empty_files(root):
        if not simulate:
            try:
                path.unlink()
            except OSError:
                continue
        removed.append(path)
    return removed


def remove_empty_dirs(root: str | os.PathLike, *, simulate: bool = False) -> list[Path]:
    root = Path(root)
    removed = []
    if not root.is_dir():
        return removed
    for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
        directory = Path(dirpath)
        if directory == root or directory.is_symlink():
            continue
        try:
            if not any(directory.iterdir()):
                if not simulate:
                    directory.rmdir()
                removed.append(directory)
        except OSError:
            continue
    return removed
