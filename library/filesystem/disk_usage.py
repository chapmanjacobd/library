import os
from collections import defaultdict
from fnmatch import fnmatch

from library import usage
from library.filesystem import folder_stats
from library.play import media_printer
from library.utils import (
    arggroups,
    argparse_utils,
    file_utils,
    filter_engine,
    iterables,
    objects,
    path_utils,
    processes,
    shell_utils,
    sqlgroups,
    strings,
)

MIN_PATH_PARTS = 2
MAX_DATA_SUBSET_SIZE = 2


def parse_args(defaults_override=None):
    parser = argparse_utils.ArgumentParser(usage=usage.disk_usage)
    arggroups.files(parser)
    arggroups.sql_fs(parser)
    parser.set_defaults(hide_deleted=True)
    arggroups.group_folders(parser)

    parser.add_argument("--folders-only", "-td", action="store_true", help="Only print folders")
    parser.add_argument("--files-only", "-tf", action="store_true", help="Only print files")
    parser.add_argument("--min-depth", type=int, metavar="DEPTH", help="Minimum folder depth")
    parser.add_argument(
        "--exclude-dir",
        "--exclude-dirs",
        dest="exclude_dirs",
        nargs="+",
        action="extend",
        default=[],
        help="Exclude matching directories and their contents while scanning recursively",
    )

    parser.add_argument("--group-by-extensions", action="store_true", help="Print statistics about file extensions")
    parser.add_argument(
        "--group-by-mimetypes", "--group-by-type", action="store_true", help="Print statistics about file types"
    )
    parser.add_argument("--group-by-size", action="store_true", help="Print statistics about file size")

    arggroups.debug(parser)

    arggroups.database_optional(parser)
    arggroups.paths_or_stdin(parser, required=False)
    parser.set_defaults(**(defaults_override or {}))
    args = parser.parse_intermixed_args()
    arggroups.database_paths_post(args, default_paths=None if args.from_json else ["."])
    arggroups.args_post(args, parser)

    arggroups.files_post(args)
    arggroups.sql_fs_post(args)
    arggroups.group_folders_post(args)

    return args


def sort_by(args, default_sort="priority"):
    sort_groups_by = args.sort_groups_by or default_sort
    if sort_groups_by:
        keys = [key.replace(" desc", "") for key in sort_groups_by.split(",")]
        if keys != ["priority"]:
            return lambda x: (*[x.get(key) or 0 for key in keys], objects.Reverser(x.get("path")))

    # priority sort
    return lambda x: (
        (x.get("size") or 0) / (x.get("count") or 1),
        x.get("size") or 0,
        x.get("count") or 1,
        x.get("folders") or 1,
        objects.Reverser(x.get("path")),
    )


def check_depth(args, n):
    if args.max_depth is not None:
        return args.min_depth <= n <= args.max_depth
    else:
        return args.min_depth <= n


def path_separator(p) -> str:
    # Media paths are not always in the OS-native style (eg. posix paths on Windows)
    p = str(p)
    if os.sep in p:
        return os.sep
    if os.altsep and os.altsep in p:
        return os.altsep
    return os.sep


def split_path(p) -> tuple[list[str], str]:
    p = str(p)
    sep = path_separator(p)
    if p != sep:
        p = p.rstrip(sep)
    return p.split(sep), sep


def format_folder(p):
    p = str(p)
    sep = path_separator(p)
    if p != sep:
        return p + sep
    else:
        return p


def count_folders(parents):
    subdirectory_count = defaultdict(int)
    for parent_path in parents:
        parts, sep = split_path(parent_path)
        while len(parts) >= MIN_PATH_PARTS:
            parts.pop()
            parent = sep.join(parts)
            subdirectory_count[parent] += 1

    return subdirectory_count


def dirnames(paths):
    parents = set()
    for path in paths:
        if path.startswith(("http://", "https://")) and path.endswith("/"):
            parents.add(path)
        else:
            parents.add(os.path.dirname(path))

    return parents


def get_subset(args) -> list[dict]:
    parents = dirnames(d["path"] for d in args.data)
    subdirectory_count = count_folders(parents)

    d = {}
    for m in args.data:
        file_path = m["path"]
        if args.cwd is not None and not file_path.startswith(args.cwd):
            continue

        p = file_path.split(os.sep)

        is_depth = check_depth(args, len(p))
        if is_depth:
            d[file_path] = {"size": 0, "duration": 0, "count": 0, **m}  # add file

        # add folder
        if args.parents:
            while len(p) >= MIN_PATH_PARTS:  # recursive folder statistics
                p.pop()  # dirname

                if not check_depth(args, len(p)):
                    continue

                parent = os.sep.join(p)
                if parent not in d:
                    d[parent] = {"size": 0, "duration": 0, "count": 0}
                    d[parent]["folders"] = subdirectory_count[parent]
                d[parent]["size"] += m.get("size") or 0
                d[parent]["duration"] += m.get("duration") or 0
                d[parent]["count"] += 1
        elif p and len(p) >= MIN_PATH_PARTS and check_depth(args, len(p)):
            p.pop()  # dirname
            if p != [""]:
                parent = os.sep.join(p)
                if parent not in d:
                    d[parent] = {"size": 0, "duration": 0, "count": 0}
                    d[parent]["folders"] = subdirectory_count[parent]
                d[parent]["size"] += m.get("size") or 0
                d[parent]["duration"] += m.get("duration") or 0
                d[parent]["count"] += 1

    reverse = True
    if args.sort_groups_by and " desc" in args.sort_groups_by:
        reverse = False

    return sorted([{"path": format_folder(k), **v} for k, v in d.items()], key=sort_by(args), reverse=reverse)


def get_subset_group_by_extensions(args) -> list[dict]:
    d = {}
    for m in args.data:
        if args.cwd is not None and not m["path"].startswith(args.cwd):
            continue

        ext = path_utils.ext(m["path"])
        if ext not in d:
            d[ext] = {"size": 0, "duration": 0, "count": 0}
        d[ext]["size"] += m.get("size") or 0
        d[ext]["duration"] += m.get("duration") or 0
        d[ext]["count"] += 1

    reverse = True
    if args.sort_groups_by and " desc" in args.sort_groups_by:
        reverse = False

    return sorted(
        [{"path": k, **v} for k, v in d.items()],
        key=sort_by(args, default_sort="size,count"),
        reverse=reverse,
    )


def get_subset_group_by_mimetypes(args) -> list[dict]:
    d = {}
    for m in args.data:
        if args.cwd is not None and not m["path"].startswith(args.cwd):
            continue

        mimetype = file_utils.get_file_type(m)["type"]
        if mimetype not in d:
            d[mimetype] = {"size": 0, "duration": 0, "count": 0}
        d[mimetype]["size"] += m.get("size") or 0
        d[mimetype]["duration"] += m.get("duration") or 0
        d[mimetype]["count"] += 1

    reverse = True
    if args.sort_groups_by and " desc" in args.sort_groups_by:
        reverse = False

    return sorted([{"path": k, **v} for k, v in d.items()], key=sort_by(args), reverse=reverse)


def get_subset_group_by_size(args) -> list[dict]:
    d = {}
    for m in args.data:
        if args.cwd is not None and not m["path"].startswith(args.cwd):
            continue

        base_edges = [2, 5, 10]
        multipliers = base_edges + [n * 10 for n in base_edges] + [n * 100 for n in base_edges]

        unit_multiplier = 1024
        units = [
            1,
            unit_multiplier,
            unit_multiplier**2,
            unit_multiplier**3,
            unit_multiplier**4,
        ]
        bin_edges = [0.0]
        bin_edges.extend(float(m_mult * unit) for unit in units for m_mult in multipliers)
        bin_edges.append(float("inf"))

        file_size = m.get("size") or 0
        for i in range(len(bin_edges) - 1):
            lower_bound = bin_edges[i]
            upper_bound = bin_edges[i + 1]
            bin_label = f"{strings.file_size(lower_bound)}-{strings.file_size(upper_bound)}"
            if bin_label not in d:
                d[bin_label] = {"size": 0, "duration": 0, "count": 0}

            if lower_bound <= file_size < upper_bound:
                d[bin_label]["size"] += file_size
                d[bin_label]["duration"] += m.get("duration") or 0
                d[bin_label]["count"] += 1
                break

    return list(reversed([{"path": k, **v} for k, v in d.items() if v["count"] > 0]))


def filter_criteria(args, media):
    if args.folders_only:
        media = [d for d in media if d.get("count")]
    elif args.files_only:
        media = [d for d in media if not d.get("count")]

    if args.folder_sizes:
        media = [d for d in media if args.folder_sizes(d.get("size"))]
    if args.file_counts:
        media = [d for d in media if args.file_counts(d.get("count"))]
    if args.folder_counts:
        media = [d for d in media if args.folder_counts(d.get("folders"))]

    return media


def load_subset(args):
    if args.group_by_size:
        args.subset = get_subset_group_by_size(args)
    elif args.group_by_extensions:
        args.subset = get_subset_group_by_extensions(args)
    elif args.group_by_mimetypes:
        args.subset = get_subset_group_by_mimetypes(args)
    elif len(args.data) <= MAX_DATA_SUBSET_SIZE:
        args.subset = args.data
    elif not args.depth:
        tries = 50
        while len(args.subset) < MAX_DATA_SUBSET_SIZE:
            args.min_depth += 1
            args.subset = get_subset(args)
            args.subset = filter_criteria(args, args.subset)  # check within loop to avoid "no media"

            tries -= 1
            if not tries:
                processes.exit_error("all files filtered out")
    else:
        args.subset = get_subset(args)

    args.subset = filter_criteria(args, args.subset)

    if not args.subset:
        processes.no_media_found()

    args.cwd = os.sep.join(args.subset[0]["path"].split(os.sep)[: args.min_depth - 1]) + os.sep
    return args.cwd, args.subset


def get_data(args) -> list[dict]:
    if args.database:
        media = list(args.db.query(*sqlgroups.fs_sql(args, limit=None)))
        if args.exclude_dirs:
            media = [m for m in media if not is_in_excluded_dir(m["path"], args.exclude_dirs)]
    else:
        # `--from-json` paths are JSON documents, not filesystem entries to resolve or existence-check
        if any([args.group_by_size, args.group_by_extensions, args.group_by_mimetypes]) and not args.from_json:
            args.paths = [os.path.realpath(s) for s in args.paths or []]

        if args.hide_deleted and not args.from_json:
            args.paths = file_utils.filter_deleted(args.paths or [])

        media = shell_utils.gen_d(args)
        media = filter_engine.filter_items_by_criteria(args, media)
        media = [d if "size" in d else file_utils.get_file_stats(d) for d in media]

    if not media:
        processes.no_media_found()
    return media


def is_in_excluded_dir(path, exclude_dirs) -> bool:
    parent = os.path.dirname(path)
    while parent:
        if any(os.path.basename(parent) == pattern or fnmatch(parent, pattern) for pattern in exclude_dirs):
            return True
        next_parent = os.path.dirname(parent)
        if next_parent == parent:
            break
        parent = next_parent
    return False


def _prepare_subset(args):
    args.subset = folder_stats.get_subset(args)
    if args.subset is None:
        args.data = get_data(args)
        args.subset = []
        load_subset(args)
        return

    args.data = []
    args.subset = filter_criteria(args, args.subset)
    if not args.subset:
        processes.no_media_found()


def _get_units(args, num_folders, num_files):
    if args.group_by_extensions:
        return "file extensions"
    if args.group_by_mimetypes:
        return "file types"
    if args.group_by_size:
        return "file sizes"
    if args.parents:
        return None
    return f"paths at depth {args.min_depth} ({num_folders} folders, {num_files} files)"


def _print_summary(args, summary):
    if args.to_json:
        return
    for d in summary:
        print(d["path"], end=" ")
        parts = []
        if d.get("size"):
            parts.append(f"size={strings.file_size(d['size'])}")
        if d.get("count"):
            parts.append(f"count={d['count']}")
        if d.get("duration"):
            parts.append(f"duration={strings.duration(d['duration'])}")
        if parts:
            print(" ".join(parts))


def disk_usage(defaults_override=None):
    args = parse_args(defaults_override)
    args.cwd = None
    _prepare_subset(args)
    files = [d for d in args.subset if not d.get("count")]
    num_folders = sum(1 for d in args.subset if d.get("count"))
    num_files = len(files)

    summary = iterables.list_dict_summary(files)
    if args.limit and "a" not in arggroups.get_compact_print_args(args):
        args.subset = args.subset[: args.limit]

    media_printer.media_printer(args, args.subset, units=_get_units(args, num_folders, num_files))
    _print_summary(args, summary)


def extensions():
    disk_usage({"group_by_extensions": True})


def mimetypes():
    disk_usage({"group_by_mimetypes": True})


def sizes():
    disk_usage({"group_by_size": True})
