import operator
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import humanize

from library import usage
from library.database.add import torrents_add
from library.filesystem.torrents._common import load_torrent
from library.text import cluster_sort
from library.utils import arggroups, argparse_utils, devices, nums, printing, shell_utils, strings

DEFAULT_MIN_SIZE = 2 * 1024 * 1024
MIN_FILES = 2
DATE_PATTERN = re.compile(r"(\d{4}-\d{2}-\d{2})")


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_fs_dedupe)
    arggroups.capability_delete(parser)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--by-date", action="store_true", help="Group torrent files by YYYY-MM-DD filename date")
    mode.add_argument("--suffix-pairs", action="store_true", help="Compare _2.torrent files with their base file")
    mode.add_argument("--similar", action="store_true", help="Cluster torrent files by filename similarity")
    parser.add_argument("--small", action="store_true", help="Similar mode: print smallest files first")
    parser.add_argument("--size", action="store_true", help="Similar mode: print total size")
    parser.add_argument("--only-duplicates", action="store_true", help="Similar mode: print only duplicates")
    parser.add_argument("--only-originals", action="store_true", help="Similar mode: print only originals")
    parser.add_argument("--min-size", type=nums.human_to_bytes, default="2MiB", help="Minimum file size for overlap checks")
    parser.add_argument("-r", "--remove", dest="delete_files", action="store_true", help="Delete selected files")
    arggroups.debug(parser)
    arggroups.paths_or_stdin(parser)
    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def _torrent_paths(paths) -> list[Path]:
    torrent_files = []
    for value in paths:
        path = Path(value)
        if path.is_dir():
            torrent_files.extend(p for p in path.glob("*.torrent") if p.is_file())
        else:
            torrent_files.append(path)
    return torrent_files


def _overlap_duplicate(first_files, second_files, min_size) -> bool:
    if not first_files or not second_files:
        return False
    if first_files == second_files:
        return True
    if (
        len(first_files) >= MIN_FILES
        and len(first_files) == len(second_files)
        and sorted(f["size"] for f in first_files) == sorted(f["size"] for f in second_files)
    ):
        return True

    if not (
        (len(first_files) >= MIN_FILES and len(second_files) > MIN_FILES)
        or (len(first_files) > MIN_FILES and len(second_files) >= MIN_FILES)
    ):
        return False
    lengths_set1 = {f["size"] for f in first_files if f["size"] > min_size}
    lengths_set2 = {f["size"] for f in second_files if f["size"] > min_size}
    if not lengths_set1 or not lengths_set2:
        return False
    return lengths_set1.issubset(lengths_set2) or lengths_set1.issuperset(lengths_set2)


def find_duplicate_groups(torrents, min_size=DEFAULT_MIN_SIZE):
    duplicate_groups = []
    used = set()
    for index, (path1, torrent1) in enumerate(torrents):
        if path1 in used:
            continue
        group = [(path1, torrent1)]
        for path2, torrent2 in torrents[index + 1 :]:
            if path2 in used:
                continue
            if _overlap_duplicate(torrent1["files"], torrent2["files"], min_size):
                group.append((path2, torrent2))
                used.add(path2)
        if len(group) > 1:
            used.add(path1)
            duplicate_groups.append(group)
    return duplicate_groups


def _detail_row(metadata) -> dict:
    detail = {
        key: value
        for key, value in metadata.items()
        if key in {"author", "tracker", "comment", "title", "file_count", "path"}
    }
    return detail | {
        "size": strings.file_size(metadata["size"]),
        "time_uploaded": strings.relative_datetime(metadata["time_uploaded"]),
    }


def _comparison_table(first, second) -> None:
    printing.table([_detail_row(first), _detail_row(second)])


def choose_duplicate(group):
    sorted_group = sorted(
        (metadata for _path, metadata in group),
        key=lambda d: d["time_uploaded"] or d["time_modified"] or d["time_created"] or 0,
    )
    first = sorted_group[0]
    second = sorted_group[1]
    first_files = first["files"]
    second_files = second["files"]
    if len(first_files) != len(second_files):
        lengths_set1 = {f["size"] for f in first_files}
        lengths_set2 = {f["size"] for f in second_files}
        if lengths_set1.issubset(lengths_set2):
            return sorted_group[0]
        if lengths_set1.issuperset(lengths_set2):
            return sorted_group[1]
        return sorted_group[0]
    return sorted_group[0]


def dedupe_exact(args) -> None:
    torrent_files = recursive_torrents(args.paths)
    with ThreadPoolExecutor() as executor:
        metadata_results = executor.map(torrents_add.extract_metadata, torrent_files)
    torrents = list(zip(torrent_files, metadata_results, strict=True))
    groups = find_duplicate_groups(torrents, min_size=args.min_size)

    print()
    print(f"Exact duplicate groups ({len(groups)}):")
    for group in sorted(groups, key=len, reverse=True):
        sorted_group = sorted(
            group,
            key=lambda item: item[1]["time_uploaded"]
            or item[1]["time_modified"]
            or item[1]["time_created"]
            or 0,
        )
        for index in range(len(sorted_group) - 1):
            _comparison_table(sorted_group[index][1], sorted_group[index + 1][1])
        print()
        duplicate = choose_duplicate(group)
        if args.simulate:
            print("Would trash", duplicate["path"])
            continue
        if args.no_confirm or devices.confirm("Delete?"):
            shell_utils.trash(args, duplicate["path"])


def recursive_torrents(paths) -> list[Path]:
    torrent_files = []
    for value in paths:
        path = Path(value)
        if path.is_dir():
            torrent_files.extend(p for p in path.rglob("*.torrent") if p.is_file())
        else:
            torrent_files.append(path)
    return torrent_files


def extract_date(filename: str) -> str | None:
    match = DATE_PATTERN.search(filename)
    return match.group(1) if match else None


def group_by_date(paths) -> dict[str, list[Path]]:
    clusters = defaultdict(list)
    for path in paths:
        date = extract_date(Path(path).stem)
        if date:
            clusters[date].append(Path(path))
    return dict(clusters)


def dedupe_by_date(args) -> None:
    paths = list(args.paths)
    clusters = group_by_date(paths)
    originals = 0
    for date, files in clusters.items():
        if len(files) <= 1:
            continue
        print(len(files), date, sep="\t")
        sizes = {}
        for file in files:
            torrent = load_torrent(file)
            sizes[file] = sum(f.length for f in torrent.files)
        file_to_remove = max(files, key=lambda f: sizes[f])
        if args.delete_files and not args.simulate:
            shell_utils.trash(args, file_to_remove)
        else:
            for path, size in sizes.items():
                print("\t", strings.file_size(size), path)
            print("\t", "would remove", file_to_remove)
        originals += 1
    print()
    print("Files:", len(paths), "Originals:", originals, "Unique:", len(clusters) - originals)


def find_suffix_pairs(paths):
    pairs = []
    for torrent_file in _torrent_paths(paths):
        if not torrent_file.stem.endswith("_2"):
            continue
        original_file = torrent_file.with_name(torrent_file.name.replace("_2", ""))
        if original_file.exists():
            pairs.append((original_file, torrent_file))
    return pairs


def _torrent_total_size(path: Path) -> int:
    return sum(f.length for f in load_torrent(path).files)


def dedupe_suffix_pairs(args) -> None:
    for original_file, duplicate_file in find_suffix_pairs(args.paths):
        original_size = _torrent_total_size(original_file)
        duplicate_size = _torrent_total_size(duplicate_file)
        file_to_remove = duplicate_file if original_size < duplicate_size else original_file
        if args.delete_files and not args.simulate:
            shell_utils.trash(args, file_to_remove)
        else:
            print(file_to_remove)


def show_similar_torrents(args) -> None:
    paths = [str(path) for path in _torrent_paths(args.paths)]
    if not paths:
        return
    groups = cluster_sort.cluster_paths(paths, n_clusters=max(1, int(len(paths) / 2.5)))
    groups = sorted(groups, key=lambda d: (-len(d["grouped_paths"]), -len(d["common_prefix"])))

    if not args.only_originals and not args.only_duplicates:
        print("Duplicate groups:")

    for group in groups:
        torrents = [(path, load_torrent(Path(path)).total_size) for path in group["grouped_paths"]]
        torrents = sorted(torrents, key=operator.itemgetter(1), reverse=not args.small)

        if args.only_originals:
            torrents = torrents[:1]
        if args.only_duplicates:
            torrents = torrents[1:]

        for path, size in torrents:
            if args.size:
                print(path, "# ", humanize.naturalsize(size, binary=True))
            else:
                print(path)

        if not args.only_originals and not args.only_duplicates:
            print()


def torrents_fs_dedupe() -> None:
    args = parse_args()
    if args.by_date:
        dedupe_by_date(args)
    elif args.suffix_pairs:
        dedupe_suffix_pairs(args)
    elif args.similar:
        show_similar_torrents(args)
    else:
        dedupe_exact(args)
