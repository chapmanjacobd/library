import argparse
import os
import sys
from collections import defaultdict
from pathlib import Path

from library import usage
from library.torrent import torrents_info, torrents_start
from library.utils import arggroups, argparse_utils, shell_utils


def parse_args() -> argparse.Namespace:
    parser = argparse_utils.ArgumentParser(usage=usage.torrent_audit)
    arggroups.qBittorrent(parser)
    parser.add_argument(
        "--exclude",
        "-E",
        action=argparse_utils.ArgparseList,
        default=(),
        help="Exclude torrent roots from the audit (comma-separated or repeated)",
    )
    parser.add_argument(
        "--dirs",
        action="store_true",
        help="Print existing torrent root directories instead of auditing files",
    )
    arggroups.debug(parser)
    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def filesystem_files(root: Path) -> set[Path]:
    if root.is_file():
        return {root.resolve()}
    if root.is_dir():
        folder_files, _, _ = shell_utils.rglob(root, quiet=True)
        return {Path(path).resolve() for path in folder_files}
    return set()


def torrent_roots(torrent) -> list[Path]:
    roots = []
    for value in (torrent.save_path, torrent.download_path, torrent.content_path):
        if value:
            root = Path(os.path.realpath(value))
            if root not in roots:
                roots.append(root)
    return roots


def _format_path_value(value) -> str:
    return "" if value is None else str(value)


def _split_torrent_roots(torrent, excluded):
    torrent_name = str(getattr(torrent, "name", "torrent"))
    torrent_key = str(getattr(torrent, "hash", "") or id(torrent))
    roots = []
    excluded_entries = []
    for root in torrent_roots(torrent):
        if root in excluded:
            excluded_entries.append({
                "torrent": torrent_name,
                "torrent_key": torrent_key,
                "excluded_root": root,
                "save_path": getattr(torrent, "save_path", None),
                "download_path": getattr(torrent, "download_path", None),
                "content_path": getattr(torrent, "content_path", None),
            })
        else:
            roots.append(root)
    return torrent_name, torrent_key, roots, excluded_entries


def _record_torrent_matches(root, torrent_files, *, torrent_name, torrent_key, known_by_path, matched_by_root):
    for torrent_file in torrent_files:
        name = getattr(torrent_file, "name", None)
        if not name:
            continue
        relative = Path(str(name))
        if relative.is_absolute():
            continue
        candidate = root if root.is_file() else root / relative
        if candidate.is_file():
            known_by_path[candidate.resolve()][torrent_key] = torrent_name
            matched_by_root[torrent_key][root] += 1


def _torrent_directories(torrents, excluded):
    directories = []
    for torrent in torrents:
        _torrent_name, _torrent_key, roots, _excluded_entries = _split_torrent_roots(torrent, excluded)
        directories.extend(root for root in roots if root.exists())
    return directories


def _scan_torrent_files(torrents, file_getter, excluded):
    filesystem_paths = set()
    known_by_path = defaultdict(dict)
    scanned_roots = set()
    scanned_files_by_root: dict[Path, set[Path]] = {}
    matched_by_root = defaultdict(lambda: defaultdict(int))
    excluded_entries = []

    for torrent in torrents:
        torrent_name, torrent_key, roots, torrent_excluded_entries = _split_torrent_roots(torrent, excluded)
        excluded_entries.extend(torrent_excluded_entries)
        torrent_files = file_getter(torrent)
        for root in roots:
            scanned_roots.add(root)
            if root not in scanned_files_by_root:
                scanned_files_by_root[root] = filesystem_files(root)
            filesystem_paths.update(scanned_files_by_root[root])
            _record_torrent_matches(
                root,
                torrent_files,
                torrent_name=torrent_name,
                torrent_key=torrent_key,
                known_by_path=known_by_path,
                matched_by_root=matched_by_root,
            )

    return filesystem_paths, known_by_path, scanned_roots, matched_by_root, excluded_entries


def audit_torrents(torrents, excluded=(), file_getter=None, *, dirs_only: bool = False):
    if file_getter is None:
        file_getter = torrents_info.torrent_files
    excluded = {Path(os.path.realpath(path)) for path in excluded}
    if dirs_only:
        directories = _torrent_directories(torrents, excluded)
        return {
            "directories": directories,
            "scanned_roots": sorted(set(directories)),
            "duplicates": {},
            "orphans": [],
            "multi_root": {},
            "excluded": [],
        }

    filesystem_paths, known_by_path, scanned_roots, matched_by_root, excluded_entries = _scan_torrent_files(
        torrents, file_getter, excluded
    )
    duplicates = {
        path: set(torrent_names.values()) for path, torrent_names in known_by_path.items() if len(torrent_names) > 1
    }
    orphans = sorted(filesystem_paths - set(known_by_path))
    multi_root = {
        torrent_key: dict(root_counts) for torrent_key, root_counts in matched_by_root.items() if len(root_counts) > 1
    }
    return {
        "scanned_roots": sorted(scanned_roots),
        "duplicates": duplicates,
        "orphans": orphans,
        "multi_root": multi_root,
        "excluded": sorted(excluded_entries, key=lambda entry: (entry["torrent"], str(entry["excluded_root"]))),
    }


def torrent_audit() -> None:
    args = parse_args()
    qbt_client = torrents_start.start_qBittorrent(args)
    result = audit_torrents(qbt_client.torrents_info(), args.exclude, dirs_only=args.dirs)

    if args.dirs:
        for path in result["directories"]:
            print(path)
        return

    for entry in result["excluded"]:
        print(
            "EXCLUDED",
            entry["torrent"],
            entry["excluded_root"],
            f"save_path={_format_path_value(entry['save_path'])}",
            f"download_path={_format_path_value(entry['download_path'])}",
            f"content_path={_format_path_value(entry['content_path'])}",
            sep="\t",
        )

    for torrent_key, root_counts in result["multi_root"].items():
        print(
            "MULTI_ROOT",
            torrent_key,
            ", ".join(f"{root}={count}" for root, count in sorted(root_counts.items())),
            sep="\t",
        )

    duplicates = result["duplicates"]
    print(f"DUPLICATES\t{len(duplicates)}")
    for path, names in sorted(duplicates.items()):
        print("DUPLICATE", path, ", ".join(sorted(names)), sep="\t")

    orphans = result["orphans"]
    print(f"ORPHANS\t{len(orphans)}")
    for path in orphans:
        print("ORPHAN", path, sep="\t", file=sys.stderr)
