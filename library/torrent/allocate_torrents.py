# ruff: file-ignore[hardcoded-sql-expression]
import os, sqlite3

import humanize

from library import usage
from library.database.add.torrents_add import torrent_decode
from library.torrent import torrents_start
from library.utils import (
    arggroups,
    argparse_utils,
    consts,
    db_utils,
    devices,
    iterables,
    nums,
    pd_utils,
    printing,
    processes,
    remote_processes,
    sqlgroups,
    strings,
)
from library.utils.log_utils import log
from library.utils.shell_utils import trash


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.allocate_torrents)
    arggroups.sql_fs(parser)
    parser.set_defaults(fts=False)

    parser.add_argument("--hosts", action=argparse_utils.ArgparseList, help="Limit to specific computers")
    parser.add_argument(
        "--exclude-disks",
        metavar="host:/mount",
        action=argparse_utils.ArgparseList,
        help="Exclude specific mountpoints",
    )
    parser.add_argument(
        "--include-disks",
        metavar="host:/mount",
        action=argparse_utils.ArgparseList,
        help="Include only specific mountpoints",
    )
    parser.add_argument(
        "--min-free-space",
        type=nums.human_to_bytes,
        default="50GiB",
        help="Exclude disks that do not have enough space",
    )
    parser.add_argument("--max-io-rate", type=nums.human_to_bytes, default="100MiB", help="Exclude disks that are busy")
    parser.add_argument("--hide-unallocated", action="store_true", help="Hide unallocated disks")
    parser.add_argument("--hide-unallocatable", action="store_true", help="Hide unallocatable torrents")

    arggroups.qBittorrent(parser)
    arggroups.qBittorrent_paths(parser)
    arggroups.torrents_start(parser)

    arggroups.debug(parser)

    parser.add_argument("computer_database")
    arggroups.database(parser)
    args = parser.parse_args()
    arggroups.args_post(args, parser)

    arggroups.sql_fs_post(args)
    return args


def get_disks(args, computer_db):
    pl_columns = computer_db["playlists"].columns_dict
    m_columns = computer_db["media"].columns_dict
    active_computers = "\nAND COALESCE(computers.time_deleted, 0)=0" if "time_deleted" in pl_columns else ""
    active_disks = "\nAND COALESCE(disks.time_deleted, 0)=0" if "time_deleted" in m_columns else ""
    active_snapshot = "\nAND COALESCE(time_deleted, 0)=0" if "time_deleted" in pl_columns else ""

    # The concatenated fragments are fixed SQL conditions, not user input.
    query = (
        """
        SELECT
            computers.path host
            , disks.*
        FROM media AS disks
        JOIN playlists AS computers ON computers.id = disks.playlists_id
        WHERE 1=1
        """
        + active_computers
        + active_disks
        + """
            AND computers.id = (
                SELECT id FROM playlists
                WHERE path = computers.path
        """
        + active_snapshot
        + """
                ORDER BY coalesce(time_modified, time_created, 0) DESC, id DESC
                LIMIT 1
            )
            AND (device_read_5s + device_write_5s) /(30) /2 <= :max_io_rate
        """
    )

    disks = []
    for disk in computer_db.query(query, {"max_io_rate": args.max_io_rate}):
        free = disk["free"] - (disk.get("allocated") or 0)
        if free >= args.min_free_space:
            disks.append({"host": disk["host"], "mountpoint": disk["path"], "free": free, "total": disk["total"]})
    disks.sort(key=lambda d: d["free"])
    if args.hosts:
        disks = [d for d in disks if d["host"] in args.hosts]
    if args.include_disks:
        disks = [
            d
            for d in disks
            if any(s == d["mountpoint"] or s == f"{d['host']}:{d['mountpoint']}" for s in args.include_disks)
        ]
    if args.exclude_disks:
        disks = [
            d
            for d in disks
            if not any(s == d["mountpoint"] or s == f"{d['host']}:{d['mountpoint']}" for s in args.exclude_disks)
        ]

    return disks


def print_torrent_info(disks):
    for d in disks:
        if d["downloads"]:
            print(d["host"], d["mountpoint"])
            printing.table(
                [
                    {
                        "title": t["title"],
                        "time_uploaded": strings.relative_datetime(t["time_uploaded"]),
                        "time_created": strings.relative_datetime(t["time_created"]),
                        "size": strings.file_size(t["size"]),
                        "file_count": t["file_count"],
                        "comment": t["comment"],
                        "tracker": t["tracker"],
                    }
                    for t in d["downloads"]
                ]
            )
            print()


def print_disks(args, disks):
    printing.table(
        [
            {
                "host": d["host"],
                "path": d["mountpoint"],
                "disk_size": humanize.naturalsize(d["total"], format="%.0f"),
                "download_count": len(d["downloads"]),
                "unique_trackers": len(set(t["tracker"] for t in d["downloads"])),
                "before_free": strings.file_size(d["free"]),
                "download_size": strings.file_size(sum(t["size"] for t in d["downloads"])),
                "after_free": strings.file_size(d["free"] - sum(t["size"] for t in d["downloads"])),
            }
            for d in disks
            if not args.hide_unallocated or (args.hide_unallocated and d["downloads"])
        ]
    )
    print()


def print_torrents_by_tracker(torrents):
    torrents_by_tracker = {}
    for t in torrents:
        torrents_by_tracker.setdefault(t["tracker"], []).append(t)

    trackers = []
    for tracker, tracker_torrents in torrents_by_tracker.items():
        trackers.append(
            {
                "tracker": tracker,
                "count": len(tracker_torrents),
                "size": sum(d["size"] for d in tracker_torrents),
                "files": sum(d["file_count"] for d in tracker_torrents),
            }
        )

    trackers = sorted(trackers, key=lambda d: (d["count"] // 10, d["tracker"] or ""))
    printing.table(
        iterables.list_dict_filter_bool(
            [
                {
                    **d,
                    "size": strings.file_size(d["size"]),
                }
                for d in trackers
            ]
        )
    )
    print()


def _select_torrents(args, disks):
    if args.hide_unallocatable:
        args.filter_sql.append("and size < :download_size")
        args.filter_bindings["download_size"] = disks[-1]["free"] - args.min_free_space

    torrents = list(args.db.query(*sqlgroups.playlists_fs_sql(args, limit=None)))
    total_size = sum(d["size"] for d in torrents)
    print(f"{len(torrents)} undownloaded torrents. {strings.file_size(total_size)} total space")
    iterables.list_dict_value_counts(torrents, "tracker")
    torrents = [
        d
        | {
            "is_recent_and_small": (
                d["size"] < nums.human_to_bytes("20Gi")
                and 0
                < consts.APPLICATION_START - (d["time_modified"] or d["time_created"])
                < nums.human_to_seconds("4days")
            )
        }
        for d in torrents
    ]
    if not torrents:
        processes.no_media_found()
    if "sort" in args.defaults:
        import pandas as pd

        torrents = pd_utils.rank_dataframe(
            pd.DataFrame(torrents),
            {
                "size": {"direction": "desc"},
                "file_count": {},
                "is_recent_and_small": {"direction": "desc", "weight": 2},
                "time_created": {},
                "time_modified": {},
                "tracker_count": {"weight": 4},
            },
        ).to_dict(orient="records")
    return torrents[: args.limit]


def _allocate_to_disks(args, disks, torrents):
    downloaded_torrents = set()
    for disk in disks:
        available_space = disk["free"] - args.min_free_space
        disk["downloads"] = []
        for torrent in torrents:
            if torrent["size"] < available_space and torrent["path"] not in downloaded_torrents:
                downloaded_torrents.add(torrent["path"])
                available_space -= torrent["size"]
                disk["downloads"].append(torrent)


def _decode_torrent_hashes(torrent_files):
    file_hashes = {}
    for torrent_file in torrent_files:
        try:
            torrent = torrent_decode(torrent_file)
            hashes = set(torrents_start.torrent_hashes(torrent))
            if not hashes:
                hashes.add(str(torrent.info_hash()))
            file_hashes[torrent_file] = hashes
        except Exception:
            log.exception("Unable to read torrent %s; leaving it in the queue", torrent_file)
    return file_hashes


def _added_torrent_hashes(stdout):
    return {
        line[len(torrents_start.ADDED_PREFIX) :].strip()
        for line in stdout.splitlines()
        if line.startswith(torrents_start.ADDED_PREFIX)
    }


def _skipped_torrents(stdout):
    skipped = []
    for line in stdout.splitlines():
        if not line.startswith(torrents_start.SKIPPED_PREFIX):
            continue
        payload = line[len(torrents_start.SKIPPED_PREFIX) :]
        info_hash, sep, rest = payload.partition("\t")
        if not sep:
            continue
        path, _sep, reason = rest.partition("\t")
        skipped.append((info_hash.strip(), path.strip(), reason.strip() or "already present"))
    return skipped


def _failed_torrents(stdout):
    failures = []
    for line in stdout.splitlines():
        if not line.startswith(torrents_start.FAILED_PREFIX):
            continue
        path, _sep, reason = line[len(torrents_start.FAILED_PREFIX) :].partition("\t")
        failures.append((path.strip(), reason.strip() or "unknown error"))
    return failures


def _trash_added_torrents(args, torrent_files_chunk, file_hashes, added_hashes):
    if not args.delete_torrent:
        return
    for torrent_file in torrent_files_chunk:
        if file_hashes.get(torrent_file, set()) & added_hashes:
            log.debug("Trashed %s", torrent_file)
            trash(args, torrent_file, detach=False)


def _start_torrents_chunk(args, ssh, disk, torrent_files_chunk):
    result = remote_processes.cmd(
        ssh,
        "env",
        f"{torrents_start.REPORT_ADDED_ENV}=1",
        "python3",
        "-m",
        "library",
        "torrents-start",
        *argparse_utils.forward_arggroups(args, arggroups.torrents_start),
        *argparse_utils.forward_arggroups(args, arggroups.qBittorrent),
        *argparse_utils.forward_arggroups(
            args,
            arggroups.qBittorrent_paths,
            download_drive=disk["mountpoint"],
        ),
        *torrent_files_chunk,
        local_files=torrent_files_chunk,
        strict=False,
    )
    if result.returncode != 0:
        log.error(
            "torrents-start exited %s on %s; leaving unadded torrent files in place",
            result.returncode,
            disk["host"],
        )
    failed_torrents = _failed_torrents(result.stdout)
    for torrent_path, reason in failed_torrents:
        log.warning(
            "Failed to add torrent %s on %s: %s",
            torrent_path,
            disk["host"],
            reason,
        )
    skipped_torrents = _skipped_torrents(result.stdout)
    for _info_hash, torrent_path, reason in skipped_torrents:
        log.warning(
            "Skipped torrent %s on %s: %s",
            torrent_path,
            disk["host"],
            reason,
        )
    added_hashes = _added_torrent_hashes(result.stdout)
    handled_hashes = added_hashes | {info_hash for info_hash, _path, _reason in skipped_torrents}
    if not handled_hashes:
        log.warning(
            "torrents-start reported no added or skipped torrents for %s files on %s",
            len(torrent_files_chunk),
            disk["host"],
        )
    return handled_hashes


def _start_disk_downloads(args, disk, paramiko, torrent_files):
    file_hashes = _decode_torrent_hashes(torrent_files)
    with paramiko.SSHClient() as ssh:
        ssh.load_system_host_keys()
        ssh.set_missing_host_key_policy(paramiko.WarningPolicy())
        ssh.connect(disk["host"])
        ssh.host = disk["host"]
        for torrent_files_chunk in iterables.chunks(torrent_files, 128):
            added_hashes = _start_torrents_chunk(args, ssh, disk, torrent_files_chunk)
            _trash_added_torrents(args, torrent_files_chunk, file_hashes, added_hashes)


def _start_allocated_downloads(args, disks):
    import paramiko
    import paramiko.ssh_exception

    for disk in disks:
        torrent_files = [torrent["path"] for torrent in disk["downloads"] if os.path.exists(torrent["path"])]
        if not torrent_files:
            continue
        try:
            _start_disk_downloads(args, disk, paramiko, torrent_files)
        except (TimeoutError, paramiko.ssh_exception.NoValidConnectionsError):
            log.error("Unable to connect to %s", disk["host"])


def allocate_torrents():
    args = parse_args()
    computer_db = db_utils.connect(args, conn=sqlite3.connect(args.computer_database))
    disks = get_disks(args, computer_db)
    total_available = sum(d["free"] - args.min_free_space for d in disks if d["free"] - args.min_free_space > 0)
    print(f"{len(disks)} disks matched. {strings.file_size(total_available)} available space")
    if not disks:
        raise SystemExit(28)

    torrents = _select_torrents(args, disks)
    _allocate_to_disks(args, disks, torrents)
    if args.verbose >= consts.LOG_INFO:
        print_torrent_info(disks)
    allocated_torrents = [torrent for disk in disks for torrent in disk["downloads"]]
    print_torrents_by_tracker(allocated_torrents)
    print_disks(args, disks)
    if not allocated_torrents:
        processes.exit_error("No torrents could be allocated")
    total_size = sum(torrent["size"] for torrent in allocated_torrents)
    print(f"{len(allocated_torrents)} torrents allocated ({strings.file_size(total_size)})")
    if args.simulate:
        print("Would allocate and start downloads")
        return
    if not args.print and (args.no_confirm or devices.confirm("Allocate and start downloads?")):
        _start_allocated_downloads(args, disks)
