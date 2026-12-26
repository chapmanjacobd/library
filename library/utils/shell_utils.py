import errno, os, shlex, shutil, tempfile
from collections import Counter
from collections.abc import Iterable
from fnmatch import fnmatch
from pathlib import Path
from shutil import which

from library.utils import consts, path_utils, printing, processes, strings
from library.utils.log_utils import log


def describe_os_error(excinfo: OSError) -> str:
    if excinfo.strerror:
        err_msg = excinfo.strerror
    elif excinfo.errno is not None:
        err_msg = os.strerror(excinfo.errno)
    elif isinstance(excinfo, PermissionError):
        err_msg = "Permission denied"
    else:
        err_msg = str(excinfo) or excinfo.__class__.__name__

    return err_msg


def unlink_partial_dst(src, dst):
    if os.path.isfile(src) and os.path.isfile(dst):
        os.unlink(dst)


def _handle_rename_os_error(src, dst, excinfo, simulate):
    if excinfo.errno == errno.ENOENT:
        parent = os.path.dirname(dst)
        if not parent or not os.path.lexists(src):
            log.error("FileNotFoundError. %s", src)
            return None
        os.makedirs(parent, exist_ok=True)
        return rename_move_file(src, dst, simulate)

    unlink_partial_dst(src, dst)
    if excinfo.errno == errno.ENOSPC:
        log.error("No space left on device. %s", dst)
        raise excinfo

    error_messages = {
        errno.EIO: ("Input/output error.", src),
        errno.EDQUOT: ("Disk quota exceeded.", dst),
        errno.EFBIG: ("File too large.", dst),
        errno.ENOMEM: ("Cannot allocate memory.", src),
    }
    message, path = error_messages.get(excinfo.errno, (describe_os_error(excinfo), src))
    log.error("%s %s", message, path)
    return None


def rename_move_file(src, dst, simulate=False):
    if simulate:
        print("mv", src, dst)
        return None
    else:
        try:
            parent = os.path.dirname(dst)
            if parent:
                os.makedirs(parent, exist_ok=True)
            if os.path.islink(src):
                return _move_symlink(src, dst)
            return shutil.move(src, dst)
        except PermissionError:  # errno.EACCES, errno.EPERM
            log.warning("PermissionError. %s", dst)
            return None
        except OSError as excinfo:
            return _handle_rename_os_error(src, dst, excinfo, simulate)
        except KeyboardInterrupt:
            unlink_partial_dst(src, dst)
            raise


def _move_symlink(src, dst):
    try:
        os.rename(src, dst)
        return dst
    except OSError as excinfo:
        if excinfo.errno != errno.EXDEV:
            raise

    shutil.copy2(src, dst, follow_symlinks=False)
    os.unlink(src)
    return dst


def rename_no_replace(src, dst):
    if os.path.exists(dst) and not os.path.isdir(dst):
        msg = f"The destination file {dst} already exists."
        raise FileExistsError(msg)
    os.rename(src, dst)


def scan_stats(files: int, filtered_files: int, folders: int, filtered_folders: int):
    return (
        f"""Files: {files}{f' [{filtered_files} ignored]' if filtered_files else ''}"""
        f""" Folders: {folders}{f' [{filtered_folders} ignored]' if filtered_folders else ''}"""
    )


def scandir_entries(current_dir: str | Path):
    try:
        with os.scandir(current_dir) as scanned_dir:
            yield from scanned_dir
    except (FileNotFoundError, PermissionError):
        return
    except OSError as excinfo:
        if excinfo.errno == errno.ENFILE:  # Too many open files
            raise
        if excinfo.errno == errno.EIO:  # Input/output error
            log.warning("Input/output error: check dmesg. Skipping folder %s", current_dir)
            return
        raise


def _skip_rglob_directory(entry, exclude_dir_patterns, include):
    if exclude_dir_patterns and any(
        entry.name == pattern or fnmatch(entry.path, pattern) for pattern in exclude_dir_patterns
    ):
        return True
    return bool(include and not any(entry.name == pattern or fnmatch(entry.path, pattern) for pattern in include))


def _skip_rglob_file(entry, extensions, include, exclude):
    if extensions and not entry.path.lower().endswith(extensions):
        return True
    if include and not any(entry.name == pattern or fnmatch(entry.path, pattern) for pattern in include):
        return True
    return bool(exclude and any(entry.name == pattern or fnmatch(entry.path, pattern) for pattern in exclude))


def rglob(
    base_dir: str | Path,
    extensions: Iterable[str] | None = None,
    exclude: Iterable[str] | None = None,
    include: Iterable[str] | None = None,
    quiet=False,
    exclude_dirs: Iterable[str] | None = None,
) -> tuple[set[str], set[str], set[str]]:
    base_dir_print = str(base_dir).encode("utf-8", errors="replace").decode("utf-8")
    if extensions is not None:
        extensions = tuple(f".{ext.lstrip('.')}" for ext in extensions)
    exclude_dir_patterns = [*(exclude or ()), *(exclude_dirs or ())]

    files = set()
    filtered_files = set()
    filtered_folders = set()
    folders = set()
    stack = [base_dir]
    while stack:
        current_dir = stack.pop()
        for entry in scandir_entries(current_dir):
            if entry.is_dir(follow_symlinks=False):
                if _skip_rglob_directory(entry, exclude_dir_patterns, include):
                    filtered_folders.add(entry.path)
                    continue
                folders.add(entry.path)
                stack.append(entry.path)
            elif entry.is_symlink():
                continue
            else:  # file or close enough
                if _skip_rglob_file(entry, extensions, include, exclude):
                    filtered_files.add(entry.path)
                    continue
                files.add(entry.path)

        if not quiet:
            printing.print_overwrite(
                f"[{base_dir_print}] {scan_stats(len(files), len(filtered_files), len(folders), len(filtered_folders))}"
            )

    if not quiet:
        printing.print_overwrite(
            f"[{base_dir_print}] {scan_stats(len(files), len(filtered_files), len(folders), len(filtered_folders))}"
        )
        printing.print_overwrite_end()

    filtered_extensions = Counter(Path(s).suffix for s in filtered_files)
    log.info("Filtered extensions: %s", filtered_extensions)

    return files, filtered_files, folders


def rglob_gen(
    base_dir: str | Path,
    extensions: Iterable[str] | None = None,
    exclude: Iterable[str] | None = None,
    include: Iterable[str] | None = None,
    exclude_dirs: Iterable[str] | None = None,
    *,
    include_symlinks: bool = False,
):
    if extensions is not None:
        extensions = tuple(f".{ext.lstrip('.')}" for ext in extensions)
    exclude_dir_patterns = [*(exclude or ()), *(exclude_dirs or ())]

    folders = set()
    stack = [base_dir]
    while stack:
        current_dir = stack.pop()
        for entry in scandir_entries(current_dir):
            if entry.is_dir(follow_symlinks=False):
                if exclude_dir_patterns and any(
                    entry.name == pattern or fnmatch(entry.path, pattern) for pattern in exclude_dir_patterns
                ):
                    continue
                if include and not any(entry.name == pattern or fnmatch(entry.path, pattern) for pattern in include):
                    continue
                folders.add(entry.path)
                stack.append(entry.path)
            elif entry.is_symlink() and not include_symlinks:
                continue
            else:  # file, symlink, or close enough
                if extensions and not entry.path.lower().endswith(extensions):
                    continue
                if include and not any(entry.name == pattern or fnmatch(entry.path, pattern) for pattern in include):
                    continue
                if exclude and any(entry.name == pattern or fnmatch(entry.path, pattern) for pattern in exclude):
                    continue
                yield entry.path


def fast_glob(path_dir, limit=100):
    files = []
    with os.scandir(path_dir) as entries:
        for entry in entries:
            if entry.is_file():
                files.append(entry.path)
                if len(files) == limit:
                    break
    return sorted(files)


def _iter_json_paths(paths):
    for raw_path in paths:
        json_data = strings.safe_json_loads(raw_path)
        if isinstance(json_data, list):
            yield from (json_item["path"] for json_item in json_data)
        elif isinstance(json_data, dict):
            yield json_data["path"]
        else:
            raise TypeError


def _iter_json_data(paths):
    for raw_path in paths:
        json_data = strings.safe_json_loads(raw_path)
        if isinstance(json_data, list):
            yield from json_data
        elif isinstance(json_data, dict):
            yield json_data
        else:
            raise TypeError


def _iter_path_values(paths, default_exts, args, *, as_dict):
    for raw_path in paths:
        if not raw_path.strip():
            continue
        try:
            is_dir = os.path.isdir(raw_path)
        except OSError:
            yield {"path": raw_path} if as_dict else raw_path
            continue
        if is_dir:
            found_paths = rglob(
                str(raw_path),
                args.ext or default_exts,
                getattr(args, "exclude", None),
                exclude_dirs=getattr(args, "exclude_dirs", None),
            )[0]
            if as_dict:
                yield from ({"path": found_path} for found_path in found_paths)
            else:
                yield from found_paths
        else:
            yield {"path": raw_path} if as_dict else raw_path


def gen_paths(args, default_exts=None):
    if args.paths is None:
        processes.exit_error("No paths passed in")

    if args.from_json:
        yield from _iter_json_paths(args.paths)
    else:
        yield from _iter_path_values(args.paths, default_exts, args, as_dict=False)


def gen_d(args, default_exts=None):
    if args.paths is None:
        processes.exit_error("No data passed in")

    if args.from_json:
        yield from _iter_json_data(args.paths)
    else:
        yield from _iter_path_values(args.paths, default_exts, args, as_dict=True)


def file_temp_copy(src) -> str:
    with tempfile.NamedTemporaryFile(delete=False) as fo_dest:
        with open(src, "r+b") as fo_src:
            shutil.copyfileobj(fo_src, fo_dest)
        return fo_dest.name


def copy_file(source_file, destination_file, simulate=False):
    if simulate:
        print("cp", source_file, destination_file)
    else:
        try:
            shutil.copy2(source_file, destination_file)
        except OSError as excinfo:
            if excinfo.errno in (errno.ENOENT, errno.EXDEV):
                os.makedirs(os.path.dirname(destination_file), exist_ok=True)
                try:
                    shutil.copy2(source_file, destination_file)  # try again
                except (OSError, KeyboardInterrupt):
                    unlink_partial_dst(source_file, destination_file)
                    raise
            else:
                unlink_partial_dst(source_file, destination_file)
                raise
        except KeyboardInterrupt:
            unlink_partial_dst(source_file, destination_file)
            raise


def copy(args, src: str, dest: str):
    dest = path_utils.gen_rel_path(src, dest, ":")
    if getattr(args, "clean_path", True):
        dest = path_utils.clean_path(os.fsencode(dest))
    else:
        dest = str(dest)

    if src == dest:
        return src

    copy_file(src, dest, simulate=args.simulate)
    return dest


def resolve_absolute_path(s):
    p = Path(s).expanduser()
    if p.is_absolute():
        p = p.resolve()
        if p.exists():
            return str(p)
    return s  # relative path


def resolve_existing_path(s):
    p = Path(s).expanduser().resolve()
    if p.exists():
        return str(p)
    return s


def resolve_absolute_paths(paths):
    if paths is None:
        return paths
    return [resolve_absolute_path(s) for s in paths]


def filter_file(path, sieve) -> None:
    with open(path, encoding="utf-8") as fr:
        lines = fr.readlines()
        with tempfile.NamedTemporaryFile(encoding="utf-8", mode="w", delete=False) as temp:
            temp.writelines(line for line in lines if line.rstrip() not in sieve)
            temp.flush()
            os.fsync(temp.fileno())
    shutil.copy(temp.name, path)
    Path(temp.name).unlink()


def trash(args, path: Path | str, detach=True) -> None:
    if path and Path(path).exists():
        if getattr(args, "simulate", False):
            print("trash", path)
            return

        if str(path).startswith("/net/"):
            Path(path).unlink(missing_ok=True)
            return

        trash_put = which(args.override_trash)
        if trash_put is not None:
            if not detach:
                processes.cmd(trash_put, path, strict=False)
                return
            try:
                processes.cmd_detach(trash_put, path)
            except Exception:
                processes.cmd(trash_put, path, strict=False)
        else:
            Path(path).unlink(missing_ok=True)


def rel_move(args, src: str, dest: str, relative_from: str | Path | None = None):
    if relative_from is not None:
        rel = path_utils.relative_to_root(src, relative_from)
        if rel is None:
            log.warning("Skipping move for %s: not under %s", src, relative_from)
            return src
        dest_root = Path(dest).expanduser()
        if getattr(args, "clean_path", True):
            rel = Path(path_utils.clean_path(os.fsencode(str(rel)), dedupe_parts=False))
        dest = str(dest_root / rel)
    else:
        dest_path = Path(dest).expanduser()
        if dest_path.is_absolute() and path_utils.is_within_dir(src, dest_path):
            return src
        dest = path_utils.gen_rel_path(src, dest, ":")
        if getattr(args, "clean_path", True):
            dest = path_utils.clean_path(os.fsencode(dest), dedupe_parts=False)
        else:
            dest = str(dest)

    if path_utils.same_path(src, dest):
        return src

    moved_dest = rename_move_file(src, dest, simulate=args.simulate)
    return dest if args.simulate or moved_dest else src


def move_files(file_list):
    for existing_path, new_path in file_list:
        try:
            os.rename(existing_path, new_path)
        except Exception:
            try:
                parent_dir = os.path.dirname(new_path)
                os.makedirs(parent_dir, exist_ok=True)

                shutil.move(existing_path, new_path)
            except Exception:
                log.exception("Could not move %s", existing_path)


def move_files_bash(file_list):
    move_sh = """#!/bin/sh
existing_path=$1
new_path=$2

# Attempt to rename the file/directory
mv -Tn "$existing_path" "$new_path" 2>/dev/null

if [ $? -ne 0 ]; then
    mkdir -p $(dirname "$new_path")
    mv -Tn "$existing_path" "$new_path"
fi
"""
    move_sh_path = Path(tempfile.mktemp(dir=consts.TEMP_SCRIPT_DIR, prefix="move_", suffix=".sh"))
    move_sh_path.write_text(move_sh, encoding="utf-8")
    move_sh_path.chmod(move_sh_path.stat().st_mode | 0o100)

    with tempfile.NamedTemporaryFile(encoding="utf-8", mode="w", delete=False, suffix=".tsv") as temp:
        temp.writelines(
            f"{shlex.quote(existing_path)}\t{shlex.quote(new_path)}\n" for existing_path, new_path in file_list
        )
        temp.flush()
        os.fsync(temp.fileno())

        print(f"""### Move {len(file_list)} files to new folders: ###""")
        print(rf"PARALLEL_SHELL=sh parallel --colsep '\t' -a {temp.name} -j 20 {move_sh_path}")


def flatten_wrapper_folder(output_path):
    path_updates = []
    entries = [e for e in os.listdir(output_path) if not e.startswith(".")]
    if len(entries) == 1:
        entry_path = os.path.join(output_path, entries[0])
        if os.path.isdir(entry_path):
            log.warning("Flattening wrapper folder: %s", entries[0])

            items = os.listdir(entry_path)

            conflict_item = None
            # Move items that don't conflict
            for item in items:
                if os.path.join(output_path, item) == entry_path:
                    conflict_item = item
                    continue
                src = os.path.join(entry_path, item)
                dst = os.path.join(output_path, item)
                if rename_move_file(src, dst) is not None:
                    path_updates.append({"path": src, "new_path": dst})

            # Handle conflict item if it exists
            if conflict_item:
                src = os.path.join(entry_path, conflict_item)
                temp_dst = os.path.join(output_path, conflict_item + ".tmp")
                dst = os.path.join(output_path, conflict_item)
                if rename_move_file(src, temp_dst) is not None:
                    os.rmdir(entry_path)
                    if rename_move_file(temp_dst, dst) is not None:
                        path_updates.append({"path": src, "new_path": dst})
                    else:
                        os.makedirs(entry_path, exist_ok=True)
                        rename_move_file(temp_dst, src)
            else:
                os.rmdir(entry_path)
    return path_updates
