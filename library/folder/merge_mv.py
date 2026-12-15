import concurrent.futures, os, shutil
from pathlib import Path
from collections.abc import Iterable

from library import usage
from library.folder import filter_src
from library.folder.filter_src import process_time_filters, track_moved
from library.utils import arggroups, argparse_utils, devices, path_utils, printing, processes, shell_utils
from library.utils.consts import SC
from library.utils.log_utils import log
from library.utils.shell_utils import rglob_gen


def parse_args(defaults_override=None):
    operation = "copy" if (defaults_override or {}).get("copy") else "move"
    parser = argparse_utils.ArgumentParser(usage=usage.merge_mv(operation))
    arggroups.mmv_folders(parser)
    parser.add_argument(
        "--sizes",
        "--move-sizes",
        "--size",
        "-S",
        dest="move_sizes",
        action="append",
        help="""Constrain files moved by file size (uses the same syntax as fd-find)
-S 6           # 6 MB exactly (not likely)
-S-6           # less than 6 MB
-S+6           # more than 6 MB
-S 6%%10       # 6 MB ±10 percent (between 5 and 7 MB)
-S+5GB -S-7GB  # between 5 and 7 GB""",
    )
    filter_src.add_time_filters(parser, prefix="move")
    parser.add_argument(
        "--limit",
        "--move-limit",
        "-n",
        "-l",
        "-L",
        dest="move_limit",
        type=int,
        help="Limit number of files transferred",
    )
    parser.add_argument(
        "--exclude",
        "--move-exclude",
        "-E",
        dest="move_exclude",
        nargs="+",
        action="extend",
        default=[],
        help="""Exclude files via fnmatch
-E '*/.tmp/*' -E '*sad*'  # path must not match neither /.tmp/ nor sad """,
    )
    parser.add_argument(
        "--include",
        "--move-include",
        "-I",
        dest="move_include",
        nargs="+",
        action="extend",
        default=[],
        help="""Include files via fnmatch
-I '*/.tmp/*' -I '*sad*'  # path must match either /.tmp/ or sad """,
    )
    parser.add_argument(
        "--no-clobber", action="store_true", help="Shortcut for --file-over-file skip"
    )
    parser.add_argument(
        "--clobber", "--overwrite", action="store_true", help="Shortcut for --file-over-file delete-dest"
    )
    parser.add_argument(
        "--clobber-larger",
        "--larger",
        action="store_true",
        help="Shortcut for --file-over-file 'delete-src-smaller delete-dest'",
    )
    parser.add_argument(
        "--clobber-smaller",
        "--smaller",
        action="store_true",
        help="Shortcut for --file-over-file 'delete-src-larger delete-dest'",
    )
    arggroups.clobber(parser)

    arggroups.db_profiles(parser, title="File Extension Profiles", kind="files")
    arggroups.debug(parser)

    arggroups.paths_or_stdin(parser, destination=True)
    parser.add_argument("destination", help="Destination directory")

    parser.set_defaults(**(defaults_override or {}))
    args = parser.parse_args()
    arggroups.args_post(args, parser)

    arggroups.mmv_folders_post(args)
    process_time_filters(args, prefix="move")

    if args.clobber:
        if args.file_over_file[-1] == "rename-dest":
            args.file_over_file[-1] = "delete-dest"
        else:
            args.file_over_file = arggroups.file_over_file("delete-dest")

    if args.clobber_larger:
        if args.file_over_file[0] == "skip-hash":
            args.file_over_file = arggroups.file_over_file("skip-smaller delete-dest")
        else:
            args.file_over_file = arggroups.file_over_file("delete-src-smaller delete-dest")

    if args.clobber_smaller:
        if args.file_over_file[0] == "skip-hash":
            args.file_over_file = arggroups.file_over_file("skip-larger delete-dest")
        else:
            args.file_over_file = arggroups.file_over_file("delete-src-larger delete-dest")

    if args.no_clobber:
        args.file_over_file = arggroups.file_over_file("skip")

    args.profiles = arggroups.resolve_profiles(SC.merge_mv, args.profiles, require_deps=False)

    if args.profiles:
        args.ext = tuple(set(args.ext or []) | arggroups.profile_extensions(args.profiles))

    return args


@track_moved
def mmv_file(args, source, destination, follow_source=False):
    if args.simulate:
        print(source)
        print("-->", destination)
        return True
    else:
        try:
            if follow_source and os.path.islink(source):
                moved = shell_utils.rename_move_file(os.path.realpath(source), destination)
                if moved:
                    if not _symlink_target_has_content(source):
                        devices.unlink(args, source)
                    log.debug("moved %s\t%s", source, destination)
                    return True
                return False

            moved = shell_utils.rename_move_file(source, destination)
        except Exception:
            log.exception("Could not move %s", source)
            return False
        if moved:
            log.debug("moved %s\t%s", source, destination)
            return True
        return False


@track_moved
def mcp_file(args, source, destination, follow_source=False):
    if args.simulate:
        print(source)
        print("==>", destination)
        return True
    else:
        try:
            out = shutil.copy2(source, destination, follow_symlinks=follow_source)
        except Exception:
            log.exception("Could not copy %s", source)
            return False
        log.debug("copied %s\t%s", source, out)
        return True


def _symlink_target_has_content(path):
    target = os.path.realpath(path)
    if not os.path.isdir(target):
        return os.path.lexists(target)
    for _, _, files in os.walk(target):
        if files:
            return True
    return False


def _source_destination(args, source, destination):
    if args.relative_to:
        return path_utils.gen_rel_path(source, destination, args.relative_to)
    return destination


def _try_folder_shortcut(args, source, folder_dest, shortcut_allowed):
    if not all(
        [
            shortcut_allowed,
            not args.ext,
            not args.simulate,
            not args.timeout_size,
            not args.move_limit,
            not args.move_sizes,
            not args.move_exclude,
            not args.move_include,
            not args.modify_depth,
            not os.path.exists(folder_dest),
            getattr(args, "source_file_symlinks", arggroups.SourceSymlink.PRESERVE)
            == arggroups.SourceSymlink.PRESERVE,
            getattr(args, "source_folder_symlinks", arggroups.SourceSymlink.PRESERVE)
            == arggroups.SourceSymlink.PRESERVE,
        ]
    ):
        return False

    log.debug("taking shortcut")
    try:
        parent = os.path.dirname(folder_dest)
        if not os.path.exists(parent):
            log.debug("taking shortcut: making dirs")
            os.makedirs(parent)
        os.rename(source, folder_dest)
    except OSError:
        log.debug("taking shortcut: failed")
    else:
        log.debug("taking shortcut: success")
        return True
    return False


def _source_symlink_policy(args, path):
    if not os.path.islink(path):
        return None
    if os.path.isdir(path):
        return getattr(args, "source_folder_symlinks", arggroups.SourceSymlink.PRESERVE)
    return getattr(args, "source_file_symlinks", arggroups.SourceSymlink.PRESERVE)


def _follow_source_dir(path, visited_dirs, followed_dir_links, stack):
    try:
        stat = os.stat(path)
    except OSError:
        return

    dir_key = (stat.st_dev, stat.st_ino)
    if dir_key in visited_dirs:
        log.warning("Skipping symlink loop\t%s", path)
        return

    visited_dirs.add(dir_key)
    followed_dir_links.append(path)
    stack.append(path)


def _classify_source_path(args, path, visited_dirs, followed_dir_links, stack):
    if not os.path.islink(path):
        return True, False

    policy = _source_symlink_policy(args, path)
    if policy == arggroups.SourceSymlink.SKIP:
        log.debug("source symlink skipped %s", path)
        return False, False
    if policy != arggroups.SourceSymlink.FOLLOW:
        return True, False

    if os.path.isdir(path):
        _follow_source_dir(path, visited_dirs, followed_dir_links, stack)
        return False, False

    return True, True


def _gen_source_paths(args, source):
    followed_dir_links = getattr(args, "followed_source_symlinks", None)
    if followed_dir_links is None:
        followed_dir_links = []
        args.followed_source_symlinks = followed_dir_links

    visited_dirs = set()
    try:
        stat = os.stat(source)
        visited_dirs.add((stat.st_dev, stat.st_ino))
    except OSError:
        pass

    stack = [source]
    while stack:
        current = stack.pop()
        for path in rglob_gen(current, args.ext or None, include_symlinks=True):
            include, follow = _classify_source_path(args, path, visited_dirs, followed_dir_links, stack)
            if include:
                yield path, follow


def _gen_folder_dest(args, source, source_destination, shortcut_allowed):
    folder_dest = source_destination
    if not args.relative_to and (args.parent or (args.bsd and not source.endswith(os.sep))):
        folder_dest = os.path.join(folder_dest, path_utils.basename(source))
        log.debug("folder parent %s", folder_dest)

    if _try_folder_shortcut(args, source, folder_dest, shortcut_allowed):
        return

    for path, follow in _gen_source_paths(args, source):
        if filter_src.filter_src(args, path, follow_symlinks=follow) is False:
            log.debug("rglob-file skipped %s", path)
            continue
        relpath = os.path.relpath(path, source)
        log.debug("rglob-file relpath %s", relpath)
        if args.modify_depth:
            rel_path = Path(relpath)
            parts = rel_path.parent.parts
            parts = parts[args.modify_depth]
            relpath = os.path.join(*parts, rel_path.name)
            log.debug("rglob-file modify_depth %s %s", parts, relpath)
        file_dest = os.path.join(folder_dest, relpath)
        log.debug("rglob-file file_dest %s", file_dest)
        src, dest = devices.prepare_destination_folder_symlinks(args, folder_dest, path, file_dest)
        if src is None:
            log.debug("destination symlink skipped %s", path)
            continue
        src, dest = devices.clobber(args, src, dest)
        if src:
            yield src, dest, follow


def _file_destination(args, source, destination, source_destination):
    file_dest = source_destination
    if args.relative_to:
        return file_dest
    if args.parent:
        file_dest = os.path.join(file_dest, path_utils.parent(source))
        log.debug("file parent %s", file_dest)

    if args.dest_file:
        append_basename = False
    elif args.dest_folder or destination.endswith(os.sep) or os.path.isdir(destination):
        append_basename = True
    else:
        same_basename = path_utils.basename(source) == path_utils.basename(destination)
        append_basename = not same_basename and not os.path.exists(destination)

    if append_basename:
        file_dest = os.path.join(file_dest, path_utils.basename(source))
        log.debug("file append basename %s", file_dest)
    return file_dest


def _gen_file_dest(args, source, destination, source_destination):
    follow = os.path.islink(source)
    if filter_src.filter_src(args, source, follow_symlinks=follow) is False:
        log.debug("rglob-file skipped %s", source)
        return
    file_dest = _file_destination(args, source, destination, source_destination)
    src, dest = devices.clobber(args, source, file_dest)
    if src:
        yield src, dest, follow


def gen_src_dest(args, sources: Iterable[str], destination: str, shortcut_allowed=False):
    for source in sources:
        source_destination = _source_destination(args, source, destination)
        if os.path.isdir(source):
            yield from _gen_folder_dest(
                args,
                source,
                source_destination,
                shortcut_allowed and not os.path.islink(source),
            )
        else:
            yield from _gen_file_dest(args, source, destination, source_destination)


def mmv_folders(args, mv_fn, sources, destination, shortcut_allowed=False):
    if sources is None:
        processes.exit_error("No paths passed in")

    destination = os.path.realpath(destination) + (os.sep if destination.endswith(os.sep) else "")

    sources = (
        os.path.abspath(s) + (os.sep if str(s).endswith(os.sep) else "")  # preserve trailing slash for --bsd
        for s in sources
    )

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.threads) as ex:
        for f in (
            ex.submit(mv_fn, args, src, dest, follow_source)
            for src, dest, follow_source in gen_src_dest(
                args, sources, destination, shortcut_allowed=shortcut_allowed
            )
        ):
            f.result()
    if args.verbose > 0 and not args.simulate:
        printing.print_overwrite_end()


def merge_mv(defaults_override=None):
    args = parse_args(defaults_override)

    if args.copy:
        mmv_folders(args, mcp_file, args.paths, args.destination)
    else:
        mmv_folders(args, mmv_file, args.paths, args.destination, shortcut_allowed=True)
        if not args.simulate:
            for p in getattr(args, "followed_source_symlinks", []):
                if not _symlink_target_has_content(p):
                    devices.unlink(args, p)

            for p in args.paths:
                if os.path.islink(p):
                    if os.path.isdir(p) and not _symlink_target_has_content(p):
                        devices.unlink(args, p)
                elif os.path.isdir(p):
                    path_utils.bfs_removedirs(p)


def move(args, srcs: list, dest: str):
    if getattr(args, "clean_path", True):
        dest = path_utils.clean_path(os.fsencode(dest))
    else:
        dest = str(dest)

    mmv_folders(args, mmv_file, srcs, dest)
    return dest


def merge_cp():
    merge_mv({"copy": True, "file_over_file": "skip-hash rename-dest"})


def rel_mv():
    merge_mv({"relative": True})


def rel_cp():
    merge_mv({"relative": True, "copy": True, "file_over_file": "skip-hash rename-dest"})
