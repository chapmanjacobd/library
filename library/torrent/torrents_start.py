import getpass, os, shutil, time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from time import sleep

from library import usage
from library.database.add.torrents_add import get_tracker_domain, torrent_decode
from library.utils import arggroups, argparse_utils, processes
from library.utils.log_utils import log
from library.utils.path_utils import tld_from_url
from library.utils.shell_utils import trash

REPORT_ADDED_ENV = "LIBRARY_TORRENTS_START_REPORT_ADDED"
ADDED_PREFIX = "TORRENTS_START_ADDED "
SKIPPED_PREFIX = "TORRENTS_START_SKIPPED "
FAILED_PREFIX = "TORRENTS_START_FAILED "


class TorrentStartError(RuntimeError):
    pass


@dataclass
class TorrentStartResult:
    info_hash: str | None = None
    skipped_reason: str | None = None


@dataclass
class PreparedTorrent:
    path: Path
    torrent: object
    download_path: Path
    temp_path: Path
    existing_location: Path | None
    match_existing_files: bool


BATCH_SIZE = 128


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_start)
    arggroups.qBittorrent(parser)
    arggroups.qBittorrent_paths(parser)
    arggroups.torrents_start(parser)

    arggroups.capability_delete(parser)
    arggroups.debug(parser)

    arggroups.paths_or_stdin(parser)
    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def _torrent_info_hashes(torrent):
    hashes = []
    info_hashes_method = getattr(torrent, "info_hashes", None)
    if callable(info_hashes_method):
        try:
            info_hashes_obj = info_hashes_method()
            if info_hashes_obj.has_v1():
                hashes.append(str(info_hashes_obj.v1))
            if info_hashes_obj.has_v2():
                hashes.append(str(info_hashes_obj.v2))
        except Exception as exc:
            log.debug("Unable to read info hashes: %s", exc)
    info_hash_method = getattr(torrent, "info_hash", None)
    if callable(info_hash_method):
        try:
            legacy_hash = str(info_hash_method())
        except Exception as exc:
            log.debug("Unable to read legacy info hash: %s", exc)
        else:
            if legacy_hash and set(legacy_hash) != {"0"} and legacy_hash not in hashes:
                hashes.append(legacy_hash)
    return hashes


torrent_hashes = _torrent_info_hashes


def _torrent_hashes_for_lookup(torrent):
    try:
        return _torrent_info_hashes(torrent)
    except Exception:
        try:
            return [str(torrent.info_hash())]
        except Exception as exc:
            log.debug("Unable to determine torrent hashes: %s", exc)
            return []


def wait_torrents_loaded(qbt_client, torrents):
    import qbittorrentapi

    hashes_by_index = [_torrent_hashes_for_lookup(torrent) for torrent in torrents]
    resolved = [None] * len(torrents)
    unresolved = {index for index, hashes in enumerate(hashes_by_index) if hashes}
    all_hashes = [info_hash for hashes in hashes_by_index for info_hash in hashes]
    if not all_hashes:
        return resolved

    attempts = 10
    attempt = 0
    while attempt < attempts and unresolved:
        try:
            torrents_info = qbt_client.torrents_info(torrent_hashes=all_hashes)
        except (qbittorrentapi.APIConnectionError, ConnectionRefusedError):
            sleep(20)
            attempt += 1
            continue
        present_hashes = {str(getattr(info, "hash", "")) for info in torrents_info}
        for index in list(unresolved):
            for info_hash in hashes_by_index[index]:
                if info_hash in present_hashes:
                    resolved[index] = info_hash
                    unresolved.remove(index)
                    break
        if unresolved:
            attempt += 1
            log.info("Waiting for torrents to load in qBittorrent")
            sleep(1)
    return resolved


def wait_torrent_loaded(qbt_client, torrent):
    import qbittorrentapi

    info_hashes = _torrent_info_hashes(torrent)

    attempts = 10
    attempt = 0
    while attempt < attempts:
        for info_hash in info_hashes:
            try:
                qbt_client.torrents_properties(info_hash)
                return info_hash
            except qbittorrentapi.NotFound404Error:
                sleep(0.2)
            except (qbittorrentapi.APIConnectionError, ConnectionRefusedError):
                sleep(20)

        attempt += 1
        log.info("Waiting for torrent to load in qBittorrent")
        sleep(1)
    return None


def start_qBittorrent(args):
    import qbittorrentapi

    qbt_client = qbittorrentapi.Client(
        host=args.host,
        port=args.port,
        username=args.username,
        password=args.password,
        REQUESTS_ARGS={"timeout": (5, 45)},
        HTTPADAPTER_ARGS={"pool_connections": 32, "pool_maxsize": 32},
    )

    try:
        qbt_client.auth_log_in()
        return qbt_client
    except qbittorrentapi.LoginFailed:
        # qBittorrent may allow API access with WebUI authentication disabled.
        if args.username is None and args.password is None:
            return qbt_client
    except (qbittorrentapi.APIConnectionError, ConnectionRefusedError):
        pass

    if shutil.which("qbittorrent-nox"):
        username = getpass.getuser()
        processes.cmd("sudo", "systemctl", "enable", "--now", f"qbittorrent-nox@{username}.service")
    else:
        processes.cmd("setsid", "-f", "qbittorrent")

    log.info("Waiting for qBittorrent web UI to load")

    max_attempts = 500  # ~15 minutes
    attempt = 0
    while attempt < max_attempts:
        try:
            qbt_client.auth_log_in()
            log.debug("qBittorrent web UI ready")
            break
        except qbittorrentapi.LoginFailed as excinfo:
            log.warning("Authentication failed. Check your qBit settings, --username, and --password: %s", excinfo)
            break  # stop if authentication failing
        except (qbittorrentapi.APIConnectionError, ConnectionRefusedError):
            time.sleep(2)
            attempt += 1
    else:
        log.error("Failed to connect to qBittorrent web UI")
        raise ConnectionError("qBittorrent web UI not available")

    return qbt_client


def _scan_root_disk_files(root: Path, expected_sizes: set[int]):
    from library.torrent import torrent_match_files

    resolved_root = root.resolve()
    disk_files = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for filename in filenames:
            path = Path(dirpath) / filename
            try:
                if not path.is_file():
                    continue
                resolved = path.resolve()
                resolved.relative_to(resolved_root)
                size = resolved.stat().st_size
            except (OSError, ValueError):
                continue
            if size in expected_sizes:
                disk_files.append(torrent_match_files.DiskFile(path=path, size=size))
    return disk_files


def _candidate_location_for_file(path: Path, parent_depth: int, root: Path) -> Path:
    candidate = path.parent
    for _ in range(parent_depth):
        if candidate == root:
            break
        candidate = candidate.parent
    return candidate


def _candidate_locations(disk_files, specs_by_size, root: Path, max_depth: int) -> set[Path]:
    locations = set()
    for disk_file in disk_files:
        suffix = disk_file.path.suffix.casefold()
        for parent_depth, torrent_suffix in specs_by_size[disk_file.size]:
            if suffix != torrent_suffix:
                continue
            candidate = _candidate_location_for_file(disk_file.path, parent_depth, root)
            if len(candidate.relative_to(root).parts) <= max_depth:
                locations.add(candidate)
    return locations


def _score_location(root: Path, candidate: Path, disk_files, match_files):
    from library.torrent import torrent_match_files

    expected_parents = {
        PurePosixPath(match_file.name.replace("\\", "/")).parent
        for match_file in match_files
    }
    candidate_files = [
        disk_file
        for disk_file in disk_files
        if disk_file.path.is_relative_to(candidate)
        and PurePosixPath(disk_file.path.relative_to(candidate).as_posix()).parent in expected_parents
    ]
    result = torrent_match_files.match_torrent_files(
        match_files,
        candidate_files,
        candidate,
        same_extension=True,
    )
    if result.matched_count == 0:
        return None
    aligned = sum(
        1
        for rename in result.renames
        if PurePosixPath(rename.old_path).parent == PurePosixPath(rename.new_path).parent
    )
    return (result.matched_count, aligned, len(candidate.relative_to(root).parts))


def _match_torrent_location_by_size(torrent_files, roots, max_depth):
    from library.torrent import torrent_match_files

    match_files = [
        torrent_match_files.TorrentFile(index=index, name=str(file.path), size=int(file.size))
        for index, file in enumerate(torrent_files)
    ]
    if not match_files:
        return None, None

    specs_by_size: dict[int, list[tuple[int, str]]] = {}
    for file in match_files:
        torrent_path = PurePosixPath(file.name.replace("\\", "/"))
        specs_by_size.setdefault(file.size, []).append(
            (len(torrent_path.parent.parts), torrent_path.suffix.casefold())
        )
    expected_sizes = set(specs_by_size)

    best_root = None
    best_location = None
    best_score = None
    for raw_root in roots:
        root = Path(raw_root)
        if not root.is_dir():
            continue
        disk_files = _scan_root_disk_files(root, expected_sizes)
        locations = _candidate_locations(disk_files, specs_by_size, root, max_depth)
        for candidate in sorted(locations, key=str):
            score = _score_location(root, candidate, disk_files, match_files)
            if score is not None and (best_score is None or score > best_score):
                best_score = score
                best_root = root
                best_location = candidate

    return best_root, best_location


def _match_torrent_location_by_path(torrent_files, roots, max_depth):
    first_file = _torrent_relative_path(torrent_files[0].path)
    for raw_root in roots:
        root = Path(raw_root)
        if not root.is_dir():
            continue
        for dirpath, dirnames, _filenames in os.walk(root):
            depth = len(Path(dirpath).relative_to(root).parts)
            if depth > max_depth:
                dirnames[:] = []
                continue
            if (Path(dirpath) / first_file).exists():
                return root, Path(dirpath)
    return None, None


def _torrent_relative_path(path) -> Path:
    return Path(*PurePosixPath(str(path).replace("\\", "/")).parts)


def _location_matches_paths_and_sizes(torrent_files, location):
    for torrent_file in torrent_files:
        path = location / _torrent_relative_path(torrent_file.path)
        try:
            if not path.is_file() or path.stat().st_size != int(torrent_file.size):
                return False
        except OSError:
            return False
    return True


def match_torrent_location(torrent, roots, max_depth=3, *, match_path=False, match_size=False):
    if torrent.num_files() == 0:
        return None, None
    torrent_files = list(torrent.files())
    if match_path:
        path_match = _match_torrent_location_by_path(torrent_files, roots, max_depth)
        if not match_size:
            return path_match
        if path_match[1] is not None and _location_matches_paths_and_sizes(torrent_files, path_match[1]):
            return path_match
        return None, None
    if match_size:
        return _match_torrent_location_by_size(torrent_files, roots, max_depth)
    return None, None


def torrent_paths_with_location(args, torrent, temp_prefix, download_prefix):
    if args.match_path or args.match_size:
        roots = [temp_prefix, download_prefix]
        if args.tracker_dirnames:
            tracker = get_tracker_domain(torrent)
            if tracker:
                roots += [temp_prefix / tracker, download_prefix / tracker]
        root, location = match_torrent_location(
            torrent,
            roots,
            match_path=args.match_path,
            match_size=args.match_size,
        )
        if location:
            log.debug("Found files for %s at %s (root %s)", torrent.name(), location, root)

        if location:
            if root == temp_prefix or temp_prefix in root.parents:
                # files live under the temp/downloading prefix: keep them as the temp path,
                # and let the download prefix be the final save path
                return download_prefix, location, location
            # files live under the download/seeding prefix: use them as the final save path,
            # and the temp prefix as where any incomplete data would go
            return location, temp_prefix, location

    download_path = download_prefix
    temp_path = temp_prefix
    if args.tracker_dirnames:
        tracker = get_tracker_domain(torrent)
        if tracker:
            download_path /= tracker
            temp_path /= tracker
    return download_path, temp_path, None


def torrent_paths(args, torrent, temp_prefix, download_prefix):
    download_path, temp_path, _location = torrent_paths_with_location(
        args, torrent, temp_prefix, download_prefix
    )
    return download_path, temp_path


def _torrent_prefixes(args):
    if args.temp_drive and Path(args.temp_drive).is_absolute():
        temp_drive = Path(args.temp_drive)
    else:
        temp_drive = Path(args.download_drive)
    if "download_drive" in args.defaults and args.temp_drive:
        download_drive = temp_drive
    else:
        download_drive = Path(args.download_drive)
    return temp_drive / args.temp_prefix, download_drive / args.download_prefix


def _expand_torrent_paths(paths):
    expanded_paths = []
    for raw_path in paths:
        path = Path(raw_path)
        if path.is_dir():
            expanded_paths.extend(path.glob("*.torrent"))
        else:
            expanded_paths.append(path)
    return expanded_paths


def _format_error(exc):
    message = str(exc).strip()
    if isinstance(exc, TorrentStartError):
        return message
    if message:
        return f"{type(exc).__name__}: {message}"
    return type(exc).__name__


def _single_line(value):
    return " ".join(str(value).split())


def _find_existing_torrent(qbt_client, torrent):
    try:
        info_hashes = _torrent_info_hashes(torrent)
    except Exception:
        try:
            info_hashes = [str(torrent.info_hash())]
        except Exception:
            return None
    if not info_hashes:
        return None
    try:
        torrents = qbt_client.torrents_info(torrent_hashes=info_hashes)
    except Exception:
        torrents = []
    if torrents:
        return torrents[0]
    if len(info_hashes) > 1:
        for info_hash in info_hashes:
            try:
                torrents = qbt_client.torrents_info(torrent_hashes=info_hash)
            except Exception as exc:
                log.debug("Unable to look up torrent %s: %s", info_hash, exc)
                continue
            if torrents:
                return torrents[0]
    return None


def _torrent_tracker_urls(torrent):
    urls = []
    try:
        trackers = torrent.trackers()
    except Exception:
        return urls
    for tracker in trackers:
        try:
            url = tracker.url
        except Exception as exc:
            log.debug("Unable to read tracker URL: %s", exc)
            continue
        if url and url not in urls:
            urls.append(url)
    return urls


def _merge_torrent_trackers(qbt_client, existing, torrent):
    torrent_urls = _torrent_tracker_urls(torrent)
    if not torrent_urls:
        return []
    try:
        existing_urls = {
            str(tracker.url) for tracker in qbt_client.torrents_trackers(torrent_hash=existing.hash)
        }
    except Exception:
        log.debug("Unable to read trackers for existing torrent %s", existing.hash, exc_info=True)
        return []
    if getattr(torrent, "private", False):
        existing_domains = {tld_from_url(url) for url in existing_urls}
        torrent_urls = [url for url in torrent_urls if tld_from_url(url) in existing_domains]
    missing = [url for url in torrent_urls if url not in existing_urls]
    if not missing:
        return []
    qbt_client.torrents_add_trackers(torrent_hash=existing.hash, urls=missing)
    return missing


def _existing_torrent_details(existing, torrent):
    info_hash = str(getattr(existing, "hash", None) or "")
    if not info_hash:
        try:
            info_hash = _torrent_info_hashes(torrent)[0]
        except Exception as exc:
            log.debug("Unable to determine existing torrent hash: %s", exc)
    name = getattr(existing, "name", None) or "unknown name"
    details = f"{name} ({info_hash})" if info_hash else str(name)
    return info_hash, details


def _skip_existing_torrent(args, qbt_client, path, torrent, existing):
    info_hash, details = _existing_torrent_details(existing, torrent)
    message = f"already in qBittorrent: {details}"
    try:
        added_trackers = _merge_torrent_trackers(qbt_client, existing, torrent)
    except Exception as exc:
        log.warning(
            "Unable to add trackers to existing torrent %s (%s): %s",
            path,
            details,
            _format_error(exc),
        )
        added_trackers = []
    if added_trackers:
        message += f"; added trackers: {', '.join(added_trackers)}"
    log.warning("Skipping torrent %s: %s", path, message)
    if args.delete_torrent:
        trash(args, path)
    return TorrentStartResult(info_hash=info_hash or None, skipped_reason=message)


def _skip_conflicting_torrent(args, path, torrent, exc):
    try:
        info_hash = _torrent_info_hashes(torrent)[0]
    except Exception as hash_exc:
        log.debug("Unable to determine hash for conflicting torrent %s: %s", path, hash_exc)
        info_hash = None
    message = f"qBittorrent conflict: {_format_error(exc)}"
    log.warning("Skipping torrent %s: %s", path, message)
    if args.delete_torrent:
        trash(args, path)
    return TorrentStartResult(info_hash=info_hash, skipped_reason=message)


def _prepare_torrent(args, path, temp_prefix, download_prefix):
    try:
        torrent = torrent_decode(path)
    except Exception as exc:
        message = f"invalid torrent file: {_format_error(exc)}"
        raise TorrentStartError(message) from exc

    num_files = getattr(torrent, "num_files", None)
    if callable(num_files) and num_files() == 0:
        message = "torrent has no files"
        raise TorrentStartError(message)

    download_path, temp_path, existing_location = torrent_paths_with_location(
        args, torrent, temp_prefix, download_prefix
    )
    match_existing_files = args.match_size and existing_location is not None
    return PreparedTorrent(
        path=path,
        torrent=torrent,
        download_path=download_path,
        temp_path=temp_path,
        existing_location=existing_location,
        match_existing_files=match_existing_files,
    )


def _torrent_add_kwargs(args, item):
    return {
        "download_path": item.temp_path,
        "save_path": item.download_path,
        "tags": ["library"],
        "use_auto_torrent_management": False,
        "is_stopped": args.stop or item.match_existing_files,
        "add_to_top_of_queue": False,
    }


def _add_prepared_torrent(args, qbt_client, item):
    try:
        qbt_client.torrents_add(
            torrent_files=item.path,
            **_torrent_add_kwargs(args, item),
        )
    except Exception as exc:
        import qbittorrentapi

        if isinstance(exc, qbittorrentapi.Conflict409Error):
            existing = _find_existing_torrent(qbt_client, item.torrent)
            if existing is not None:
                return _skip_existing_torrent(args, qbt_client, item.path, item.torrent, existing)
            return _skip_conflicting_torrent(args, item.path, item.torrent, exc)
        if isinstance(exc, qbittorrentapi.UnsupportedMediaType415Error):
            message = f"qBittorrent rejected invalid torrent: {_format_error(exc)}"
            raise TorrentStartError(message) from exc
        raise
    return None


def _add_prepared_torrent_batch(args, qbt_client, items):
    torrent_files = {
        f"{index}_{item.path.name}": item.path.read_bytes()
        for index, item in enumerate(items)
    }
    response = qbt_client.torrents_add(
        torrent_files=torrent_files,
        **_torrent_add_kwargs(args, items[0]),
    )
    if isinstance(response, str) and response.strip() not in {"", "Ok."}:
        message = f"qBittorrent rejected batch add: {response.strip()}"
        raise TorrentStartError(message)


def _finish_prepared_torrent(args, qbt_client, item):
    info_hash = wait_torrent_loaded(qbt_client, item.torrent)
    if not info_hash:
        return TorrentStartResult()
    if item.match_existing_files:
        match_files_and_check(qbt_client, info_hash, item.existing_location)
    if not args.stop:
        qbt_client.torrents_start(info_hash)
    if args.force_start is not None:
        qbt_client.torrents_set_force_start(args.force_start, torrent_hashes=info_hash)
    if args.delete_torrent:
        trash(args, item.path)
    return TorrentStartResult(info_hash=info_hash)


def _start_prepared_torrent(args, qbt_client, item):
    result = _add_prepared_torrent(args, qbt_client, item)
    if result is not None:
        return result
    return _finish_prepared_torrent(args, qbt_client, item)


def _start_torrent(args, qbt_client, path, temp_prefix, download_prefix):
    item = _prepare_torrent(args, path, temp_prefix, download_prefix)
    return _start_prepared_torrent(args, qbt_client, item)


def _wait_for_recheck(qbt_client, info_hash, max_attempts=900, start_grace_attempts=600):
    # qBittorrent may not enter a checking state immediately after torrents_recheck.
    # Poll at 0.1s for up to ~60s before assuming a fast recheck already finished.
    saw_checking = False
    for attempt in range(max_attempts):
        torrents = qbt_client.torrents_info(torrent_hashes=info_hash)
        if not torrents:
            message = f"Torrent disappeared during recheck: {info_hash}"
            raise ValueError(message)
        state = str(getattr(torrents[0], "state", "")).casefold()
        if "checking" in state:
            saw_checking = True
        elif saw_checking or attempt >= start_grace_attempts:
            return
        sleep(1 if saw_checking else 0.1)
    message = f"Timed out waiting for torrent recheck: {info_hash}"
    raise TimeoutError(message)


def wait_for_rechecks(qbt_client, info_hashes, max_attempts=900, start_grace_attempts=600):
    pending = set(info_hashes)
    if not pending:
        return
    saw_checking = dict.fromkeys(pending, False)
    for attempt in range(max_attempts):
        torrents = qbt_client.torrents_info(torrent_hashes=list(pending))
        by_hash = {str(getattr(info, "hash", "")): info for info in torrents}
        missing = pending - by_hash.keys()
        if missing:
            message = f"Torrents disappeared during recheck: {', '.join(sorted(missing))}"
            raise ValueError(message)
        for info_hash in list(pending):
            state = str(getattr(by_hash[info_hash], "state", "")).casefold()
            if "checking" in state:
                saw_checking[info_hash] = True
            elif saw_checking[info_hash] or attempt >= start_grace_attempts:
                pending.remove(info_hash)
        if not pending:
            return
        sleep(1 if any(saw_checking[info_hash] for info_hash in pending) else 0.1)
    message = f"Timed out waiting for torrent recheck: {', '.join(sorted(pending))}"
    raise TimeoutError(message)


def _match_and_rename_files(qbt_client, info_hash, search_path):
    from library.torrent import torrent_match_files

    torrent_files = [
        torrent_match_files.TorrentFile(index=int(file.index), name=str(file.name), size=int(file.size))
        for file in qbt_client.torrents_files(torrent_hash=info_hash)
    ]
    result = torrent_match_files.match_torrent_files(
        torrent_files,
        torrent_match_files.scan_files(search_path),
        search_path,
        same_extension=True,
    )

    for match in result.ambiguous:
        log.warning("Not matching ambiguous file %s", match.torrent_file.name)
    for torrent_file in result.unmatched:
        log.warning("No same-size file found for %s", torrent_file.name)

    for rename in result.renames:
        print(f"Matching {rename.old_path} -> {rename.new_path}")
        qbt_client.torrents_rename_file(
            torrent_hash=info_hash,
            old_path=rename.old_path,
            new_path=rename.new_path,
        )
    return result


def _failed_file_renames(qbt_client, info_hash, result):
    files_by_index = {
        int(file.index): file for file in qbt_client.torrents_files(torrent_hash=info_hash)
    }
    return [
        rename
        for rename in result.renames
        if float(getattr(files_by_index.get(rename.index), "progress", 0)) < 1
    ]


def _revert_failed_file_renames(qbt_client, info_hash, failed):
    for rename in failed:
        print(f"Reverting failed file match {rename.new_path} -> {rename.old_path}")
        qbt_client.torrents_rename_file(
            torrent_hash=info_hash,
            old_path=rename.new_path,
            new_path=rename.old_path,
        )


def match_files_and_check(qbt_client, info_hash, search_path):
    result = _match_and_rename_files(qbt_client, info_hash, search_path)

    print("Checking torrent before starting")
    qbt_client.torrents_recheck(torrent_hashes=[info_hash])
    _wait_for_recheck(qbt_client, info_hash)

    failed = _failed_file_renames(qbt_client, info_hash, result)
    if not failed:
        return

    _revert_failed_file_renames(qbt_client, info_hash, failed)

    print("Checking torrent after reverting failed remaps")
    qbt_client.torrents_recheck(torrent_hashes=[info_hash])
    _wait_for_recheck(qbt_client, info_hash)


def _revert_failed_batch_renames(qbt_client, pending, outcomes):
    failed_hashes = []
    for info_hash, result in pending:
        try:
            failed = _failed_file_renames(qbt_client, info_hash, result)
            if failed:
                _revert_failed_file_renames(qbt_client, info_hash, failed)
                failed_hashes.append(info_hash)
        except Exception as exc:
            outcomes[info_hash] = exc
        else:
            outcomes[info_hash] = None

    if not failed_hashes:
        return
    print("Checking torrents after reverting failed remaps")
    try:
        qbt_client.torrents_recheck(torrent_hashes=failed_hashes)
        wait_for_rechecks(qbt_client, failed_hashes)
    except Exception as exc:
        for info_hash in failed_hashes:
            outcomes[info_hash] = exc
    else:
        for info_hash in failed_hashes:
            outcomes[info_hash] = None


def match_files_and_check_batch(qbt_client, entries):
    outcomes = {}
    pending = []
    for info_hash, search_path in entries:
        try:
            result = _match_and_rename_files(qbt_client, info_hash, search_path)
        except Exception as exc:
            outcomes[info_hash] = exc
        else:
            pending.append((info_hash, result))
    if not pending:
        return outcomes

    info_hashes = [info_hash for info_hash, _result in pending]
    print("Checking torrents before starting")
    try:
        qbt_client.torrents_recheck(torrent_hashes=info_hashes)
        wait_for_rechecks(qbt_client, info_hashes)
    except Exception as exc:
        for info_hash in info_hashes:
            outcomes[info_hash] = exc
        return outcomes

    _revert_failed_batch_renames(qbt_client, pending, outcomes)
    return outcomes


def _report_failed_torrent(path, reason, report_output):
    reason = _single_line(reason)
    log.error("Failed to start torrent %s: %s", path, reason)
    if report_output:
        print(f"{FAILED_PREFIX}{_single_line(path)}\t{reason}", flush=True)


def _call_torrent_hashes(info_hashes, call):
    if not info_hashes:
        return {}
    try:
        call(info_hashes)
    except Exception as exc:
        log.debug("Batch qBittorrent operation failed; retrying individually: %s", exc)
        errors = {}
        for info_hash in info_hashes:
            try:
                call([info_hash])
            except Exception as item_exc:
                errors[info_hash] = item_exc
        return errors
    return {}


def _match_placed_torrents(qbt_client, placed):
    matching = [
        (index, item, info_hash)
        for index, item, info_hash in placed
        if item.match_existing_files
    ]
    if not matching:
        return {}
    try:
        return match_files_and_check_batch(
            qbt_client,
            [(info_hash, item.existing_location) for _index, item, info_hash in matching],
        )
    except Exception as exc:
        return {info_hash: exc for _index, _item, info_hash in matching}


def _split_ready_torrents(placed, match_outcomes, outcomes):
    ready = []
    for index, item, info_hash in placed:
        if item.match_existing_files and match_outcomes.get(info_hash) is not None:
            outcomes[index] = match_outcomes[info_hash]
        else:
            ready.append((index, item, info_hash))
    return ready


def _finish_ready_torrents(args, qbt_client, ready, outcomes):
    ready_hashes = [info_hash for _index, _item, info_hash in ready]
    start_errors = {}
    if not args.stop and ready_hashes:
        start_errors = _call_torrent_hashes(
            ready_hashes,
            lambda hashes: qbt_client.torrents_start(torrent_hashes=hashes),
        )
    force_errors = {}
    if args.force_start is not None and ready_hashes:
        force_errors = _call_torrent_hashes(
            ready_hashes,
            lambda hashes: qbt_client.torrents_set_force_start(
                args.force_start,
                torrent_hashes=hashes,
            ),
        )

    for index, item, info_hash in ready:
        error = start_errors.get(info_hash) or force_errors.get(info_hash)
        if error is not None:
            outcomes[index] = error
            continue
        if args.delete_torrent:
            trash(args, item.path)
        outcomes[index] = TorrentStartResult(info_hash=info_hash)


def _finish_prepared_torrents(args, qbt_client, items):
    outcomes = [None] * len(items)
    if not items:
        return outcomes
    try:
        loaded_hashes = wait_torrents_loaded(qbt_client, [item.torrent for item in items])
    except Exception as exc:
        return [exc] * len(items)

    placed = []
    for index, (item, info_hash) in enumerate(zip(items, loaded_hashes, strict=True)):
        if info_hash:
            placed.append((index, item, info_hash))
        else:
            outcomes[index] = TorrentStartResult()

    match_outcomes = _match_placed_torrents(qbt_client, placed)
    ready = _split_ready_torrents(placed, match_outcomes, outcomes)
    _finish_ready_torrents(args, qbt_client, ready, outcomes)
    return outcomes


def _batch_groups(items):
    group = []
    group_key = None
    for item in items:
        item_key = (item.temp_path, item.download_path, item.match_existing_files)
        if group and (item_key != group_key or len(group) >= BATCH_SIZE):
            yield group
            group = []
        if not group:
            group_key = item_key
        group.append(item)
    if group:
        yield group


def _record_exception(path, exc, report_output, failures):
    reason = _format_error(exc)
    if not isinstance(exc, TorrentStartError):
        log.debug("Unexpected error starting torrent %s", path, exc_info=True)
    _report_failed_torrent(path, reason, report_output)
    failures.append((path, reason))


def _record_result(path, result, report_output, failures):
    if result.skipped_reason is not None:
        if report_output and result.info_hash:
            print(
                f"{SKIPPED_PREFIX}{result.info_hash}\t{_single_line(path)}\t{_single_line(result.skipped_reason)}",
                flush=True,
            )
    elif result.info_hash:
        if report_output:
            print(f"{ADDED_PREFIX}{result.info_hash}", flush=True)
    else:
        reason = "qBittorrent did not load torrent after adding"
        _report_failed_torrent(path, reason, report_output)
        failures.append((path, reason))


def _add_single_item(args, qbt_client, item, report_output, failures):
    try:
        result = _add_prepared_torrent(args, qbt_client, item)
    except Exception as exc:
        _record_exception(item.path, exc, report_output, failures)
        return False
    if result is not None:
        _record_result(item.path, result, report_output, failures)
        return False
    return True


def _add_prepared_group(args, qbt_client, group, report_output, failures):
    if len(group) == 1:
        return [group[0]] if _add_single_item(args, qbt_client, group[0], report_output, failures) else []

    try:
        _add_prepared_torrent_batch(args, qbt_client, group)
    except Exception as batch_exc:
        log.info(
            "Batch add failed for %s torrents; retrying individually: %s",
            len(group),
            _format_error(batch_exc),
        )
        placed = [
            item
            for item in group
            if _add_single_item(args, qbt_client, item, report_output, failures)
        ]
        return placed
    return list(group)


def _start_torrents(args, qbt_client, paths, temp_prefix, download_prefix):
    report_output = bool(os.environ.get(REPORT_ADDED_ENV))
    failures = []
    prepared_items = []

    for path in paths:
        try:
            prepared_items.append(_prepare_torrent(args, path, temp_prefix, download_prefix))
        except Exception as exc:
            _record_exception(path, exc, report_output, failures)

    placed_items = []
    for group in _batch_groups(prepared_items):
        placed_items.extend(_add_prepared_group(args, qbt_client, group, report_output, failures))

    outcomes = _finish_prepared_torrents(args, qbt_client, placed_items)
    for item, outcome in zip(placed_items, outcomes, strict=True):
        if isinstance(outcome, Exception):
            _record_exception(item.path, outcome, report_output, failures)
        else:
            _record_result(item.path, outcome, report_output, failures)

    if failures:
        log.error("%s of %s torrents failed to start", len(failures), len(paths))
    return failures


def torrents_start():
    args = parse_args()

    if args.simulate:
        for path in args.paths:
            print("Would start torrent", path)
        return

    qbt_client = start_qBittorrent(args)

    temp_prefix, download_prefix = _torrent_prefixes(args)
    failures = _start_torrents(
        args,
        qbt_client,
        _expand_torrent_paths(args.paths),
        temp_prefix,
        download_prefix,
    )

    if shutil.which("qbt_prioritize.py"):
        processes.cmd("qbt_prioritize.py", strict=False)
    if failures:
        raise SystemExit(1)
