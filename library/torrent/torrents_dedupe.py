from __future__ import annotations

import operator
import os
import re
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path, PurePosixPath

try:
    import qbittorrentapi
except ModuleNotFoundError:
    qbittorrentapi = None
from library import usage
from library.torrent import torrent_match_files, torrents_info
from library.utils import arggroups, argparse_utils, iterables, printing
from library.utils.log_utils import log

MIN_RECHECK_POLLS = 20

CROSS_SEED_ERRORS = (
    *((qbittorrentapi.APIError,) if qbittorrentapi else ()),
    OSError,
    RuntimeError,
    TimeoutError,
    ValueError,
)


@dataclass(frozen=True)
class TorrentFile:
    index: int
    name: str
    size: int
    progress: float = 1.0


@dataclass(frozen=True)
class TorrentRecord:
    host: str
    hash: str
    name: str
    total_size: int
    progress: float
    added_on: float
    tracker: str | None
    save_path: str
    download_path: str
    content_path: str
    tags: str = ""
    category: str = ""
    files: tuple[TorrentFile, ...] = ()

    @property
    def file_sizes(self) -> list[int]:
        return [f.size for f in self.files]


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str
    original: TorrentRecord
    duplicate: TorrentRecord
    similarity: float
    name_similarity: float


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_dedupe)
    arggroups.qBittorrent(parser)
    arggroups.debug(parser)

    parser.add_argument("hosts", nargs="+", help="qBittorrent WebUI host:port(s)")
    parser.add_argument(
        "--hashes",
        action="store_true",
        help="Delete duplicate torrents sharing the same info hash across hosts",
    )
    parser.add_argument(
        "--min-age-days",
        type=float,
        default=60.0,
        help="Delete duplicate torrents and files when both are at least this old",
    )
    parser.add_argument(
        "--cross-seed",
        action="store_true",
        help=(
            "For duplicates younger than --min-age-days, attempt to cross-seed the duplicate "
            "on the original's files and remove the duplicate copy"
        ),
    )
    parser.add_argument(
        "--size-ratio",
        type=float,
        default=0.8,
        help="Minimum total-size ratio for a candidate pair",
    )
    parser.add_argument(
        "--file-similarity",
        type=float,
        default=0.8,
        help="Minimum file-size similarity for a candidate pair",
    )
    parser.add_argument(
        "--name-similarity",
        type=float,
        default=0.8,
        help="Minimum torrent-name similarity for a duplicate pair",
    )

    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def name_similarity(first: str, second: str) -> float:
    first_folded = first.casefold().strip()
    second_folded = second.casefold().strip()
    if not first_folded or not second_folded:
        return 0.0
    if first_folded == second_folded:
        return 1.0
    prefix_pairs = ((first_folded, second_folded), (second_folded, first_folded))
    for shorter, longer in prefix_pairs:
        if longer.startswith(shorter) and not longer[len(shorter)].isalnum():
            return 1.0
    first_numbers = tuple(sorted(re.findall(r"\d+", first_folded)))
    second_numbers = tuple(sorted(re.findall(r"\d+", second_folded)))
    if first_numbers != second_numbers:
        return 0.0
    return SequenceMatcher(None, first_folded, second_folded).ratio()


def absolute_torrent_files(torrent: TorrentRecord) -> set[str]:
    paths = set()
    for file in torrent.files:
        relative = PurePosixPath(file.name.replace("\\", "/"))
        if relative.is_absolute() or ".." in relative.parts:
            continue
        paths.add(os.path.normpath(os.path.join(torrent.save_path, *relative.parts)))
    return paths


def shares_files(first: TorrentRecord, second: TorrentRecord) -> bool:
    first_files = absolute_torrent_files(first)
    second_files = absolute_torrent_files(second)
    if first_files and second_files and first_files.intersection(second_files):
        return True
    return bool(first.content_path and first.content_path == second.content_path)


def torrent_age_days(torrent: TorrentRecord, now: float) -> float | None:
    if not torrent.added_on or torrent.added_on <= 0:
        return None
    return max(0.0, (now - torrent.added_on) / 86400)


def is_old_enough(torrent: TorrentRecord, now: float, min_age_days: float) -> bool:
    age = torrent_age_days(torrent, now)
    return age is not None and age >= min_age_days


def preference_key(torrent: TorrentRecord):
    added_on = (
        torrent.added_on if torrent.added_on and torrent.added_on > 0 else float("inf")
    )
    return (torrent.progress, -added_on, torrent.hash, torrent.name)


def order_pair(
    first: TorrentRecord, second: TorrentRecord
) -> tuple[TorrentRecord, TorrentRecord]:
    if preference_key(first) >= preference_key(second):
        return first, second
    return second, first


def _decision(
    action: str,
    reason: str,
    original: TorrentRecord,
    duplicate: TorrentRecord,
    similarity: float,
    *,
    name_similarity: float,
) -> Decision:
    return Decision(
        action=action,
        reason=reason,
        original=original,
        duplicate=duplicate,
        similarity=similarity,
        name_similarity=name_similarity,
    )


def _similarity_values(first: TorrentRecord, second: TorrentRecord, args):
    if not first.files or not second.files:
        return None
    if first.total_size <= 0 or second.total_size <= 0:
        return None

    size_ratio = min(first.total_size, second.total_size) / max(
        first.total_size, second.total_size
    )
    if size_ratio < args.size_ratio:
        return None

    similarity = iterables.similarity(first.file_sizes, second.file_sizes)
    if similarity <= args.file_similarity:
        return None

    return similarity, name_similarity(first.name, second.name)


def _no_progress_decision(
    first: TorrentRecord,
    second: TorrentRecord,
    similarity: float,
    name_similarity_value: float,
) -> Decision | None:
    first_complete = first.progress >= 1.0
    second_complete = second.progress >= 1.0
    first_zero = first.progress <= 0.0
    second_zero = second.progress <= 0.0

    if first_complete and second_zero:
        original, duplicate = first, second
    elif second_complete and first_zero:
        original, duplicate = second, first
    else:
        return None
    return _decision(
        "delete_no_progress",
        "names and files match; original is complete and duplicate has 0% progress",
        original,
        duplicate,
        similarity,
        name_similarity=name_similarity_value,
    )


def _old_duplicate_decision(
    original: TorrentRecord,
    duplicate: TorrentRecord,
    args,
    similarity: float,
    name_similarity_value: float,
) -> Decision:
    if shares_files(original, duplicate):
        return _decision(
            "delete_duplicate_torrent_only",
            (
                f"both torrents are at least {args.min_age_days:g} days old; "
                "files are shared with original so keeping files"
            ),
            original,
            duplicate,
            similarity,
            name_similarity=name_similarity_value,
        )
    return _decision(
        "delete_duplicate_with_files",
        f"both torrents are at least {args.min_age_days:g} days old",
        original,
        duplicate,
        similarity,
        name_similarity=name_similarity_value,
    )


def _cross_seed_decision(
    original: TorrentRecord,
    duplicate: TorrentRecord,
    args,
    similarity: float,
    name_similarity_value: float,
) -> Decision:
    if original.host != duplicate.host:
        reason = "cross-seed requires both torrents on the same qBittorrent host"
    elif shares_files(original, duplicate):
        reason = "already cross-seeded; files are shared with original"
    elif original.progress < 1.0 or duplicate.progress < 1.0:
        reason = "cross-seed requires both torrents to be complete"
    else:
        return _decision(
            "cross_seed_dedupe",
            (
                f"younger than {args.min_age_days:g} days; "
                "--cross-seed requested immediate cross-seed and file dedupe"
            ),
            original,
            duplicate,
            similarity,
            name_similarity=name_similarity_value,
        )
    return _decision(
        "skip",
        reason,
        original,
        duplicate,
        similarity,
        name_similarity=name_similarity_value,
    )


def compare_torrents(
    first: TorrentRecord,
    second: TorrentRecord,
    args,
    now: float,
) -> Decision | None:
    values = _similarity_values(first, second, args)
    if values is None:
        return None
    similarity, name_similarity_value = values

    if name_similarity_value < args.name_similarity:
        return _decision(
            "skip",
            "names differ",
            first,
            second,
            similarity,
            name_similarity=name_similarity_value,
        )

    no_progress = _no_progress_decision(
        first, second, similarity, name_similarity_value
    )
    if no_progress is not None:
        return no_progress

    original, duplicate = order_pair(first, second)
    both_old = is_old_enough(first, now, args.min_age_days) and is_old_enough(
        second, now, args.min_age_days
    )
    if both_old:
        return _old_duplicate_decision(
            original, duplicate, args, similarity, name_similarity_value
        )

    if args.cross_seed:
        return _cross_seed_decision(
            original, duplicate, args, similarity, name_similarity_value
        )

    return _decision(
        "skip",
        f"both torrents are not at least {args.min_age_days:g} days old",
        original,
        duplicate,
        similarity,
        name_similarity=name_similarity_value,
    )


def _age_text(torrent: TorrentRecord, now: float) -> str:
    age = torrent_age_days(torrent, now)
    return "unknown" if age is None else f"{age:.1f}"


ACTION_LABELS = {
    "skip": "skip",
    "delete_no_progress": "delete no-progress",
    "delete_duplicate_with_files": "delete dup+files",
    "delete_duplicate_torrent_only": "delete dup torrent",
    "cross_seed_dedupe": "cross-seed+dedupe",
}


def print_decision_table(decisions: list[Decision], now: float, file=None) -> None:
    if not decisions:
        return
    if file is None:
        file = sys.stderr

    rows = [
        {
            "action": ACTION_LABELS.get(
                decision.action, decision.action.replace("_", " ")
            ),
            "file_sim": f"{decision.similarity:.2f}",
            "name_sim": f"{decision.name_similarity:.2f}",
            "progress": (
                f"{decision.original.progress:.0%} -> "
                f"{decision.duplicate.progress:.0%}"
            ),
            "age_days": (
                f"{_age_text(decision.original, now)} -> "
                f"{_age_text(decision.duplicate, now)}"
            ),
            "original": decision.original.name,
            "duplicate": decision.duplicate.name,
            "trackers": (
                f"{decision.original.tracker or '-'} -> "
                f"{decision.duplicate.tracker or '-'}"
            ),
            "reason": decision.reason,
        }
        for decision in decisions
    ]

    print(f"Simulation: {len(decisions)} decision(s)", file=file)
    printing.table(
        rows,
        file=file,
        disable_numparse=True,
        maxcolwidths=[20, 7, 7, 12, 12, 20, 20, 18, 28],
    )


def log_decision(decision: Decision, args, now: float) -> None:
    action = (
        f"would_{decision.action}"
        if decision.action != "skip" and args.simulate
        else decision.action
    )
    log.info(
        "action=%s reason=%s similarity=%.3f name_similarity=%.3f "
        "original=%s duplicate=%s original_tracker=%s duplicate_tracker=%s "
        "original_progress=%.2f duplicate_progress=%.2f "
        "original_age_days=%s duplicate_age_days=%s "
        "original_host=%s duplicate_host=%s",
        action,
        decision.reason,
        decision.similarity,
        decision.name_similarity,
        decision.original.name,
        decision.duplicate.name,
        decision.original.tracker,
        decision.duplicate.tracker,
        decision.original.progress,
        decision.duplicate.progress,
        _age_text(decision.original, now),
        _age_text(decision.duplicate, now),
        decision.original.host,
        decision.duplicate.host,
    )


def _parse_host_argument(host_argument: str, args):
    if ":" in host_argument:
        host, port_text = host_argument.rsplit(":", 1)
        return host, int(port_text)
    return host_argument, args.port


def _client_for_host(host_argument: str, args):
    if qbittorrentapi is None:
        message = "qbittorrentapi is not installed"
        raise ModuleNotFoundError(message)
    host, port = _parse_host_argument(host_argument, args)
    return qbittorrentapi.Client(
        host=host,
        port=port,
        username=args.username,
        password=args.password,
    )


def connect_hosts(
    host_arguments: list[str], args
) -> tuple[dict[str, qbittorrentapi.Client], list[TorrentRecord]]:
    clients = {}
    torrents = []
    for host_argument in host_arguments:
        qbt_client = _client_for_host(host_argument, args)
        clients[host_argument] = qbt_client

        for torrent in qbt_client.torrents_info():
            files = tuple(
                TorrentFile(
                    index=int(getattr(file, "index", index)),
                    name=str(file.name),
                    size=int(file.size),
                    progress=float(getattr(file, "progress", 0) or 0),
                )
                for index, file in enumerate(torrents_info.torrent_files(torrent))
            )
            torrents.append(
                TorrentRecord(
                    host=host_argument,
                    hash=str(torrent.hash),
                    name=str(torrent.name),
                    total_size=int(torrent.total_size),
                    progress=float(torrent.progress or 0),
                    added_on=float(getattr(torrent, "added_on", 0) or 0),
                    tracker=torrents_info.qbt_get_tracker(qbt_client, torrent),
                    save_path=str(torrent.save_path or ""),
                    download_path=str(getattr(torrent, "download_path", "") or ""),
                    content_path=str(getattr(torrent, "content_path", "") or ""),
                    tags=str(getattr(torrent, "tags", "") or ""),
                    category=str(getattr(torrent, "category", "") or ""),
                    files=files,
                )
            )
    return clients, torrents


def wait_for_torrent(
    qbt_client, torrent_hash: str, sleep_fn, timeout: float = 30.0
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        torrents = qbt_client.torrents_info(torrent_hashes=[torrent_hash])
        if torrents:
            return True
        sleep_fn(0.1)
    return False


def wait_for_recheck(
    qbt_client, torrent_hash: str, sleep_fn, timeout: float = 300.0
) -> bool:
    deadline = time.monotonic() + timeout
    saw_checking = False
    polls = 0
    while time.monotonic() < deadline:
        torrents = qbt_client.torrents_info(torrent_hashes=[torrent_hash])
        if not torrents:
            return False
        state = str(getattr(torrents[0], "state", "")).casefold()
        if "checking" in state:
            saw_checking = True
        elif saw_checking or polls >= MIN_RECHECK_POLLS:
            return True
        polls += 1
        sleep_fn(0.1)
    return False


def trash_file(args, path: Path) -> None:
    if not path.exists():
        return
    if getattr(args, "simulate", False):
        log.info("Would trash duplicate file %s", path)
        return
    trash_command = (
        getattr(args, "trash_cmd", None)
        or getattr(args, "override_trash", None)
        or "trash"
    )
    if shutil.which(trash_command):
        subprocess.run([trash_command, str(path)], check=False)
    else:
        path.unlink(missing_ok=True)


def _cross_seed_precondition(original: TorrentRecord, duplicate: TorrentRecord) -> str | None:
    if original.host != duplicate.host:
        return "different qBittorrent hosts"
    if shares_files(original, duplicate):
        return "already shares files with original"
    if original.progress < 1.0 or duplicate.progress < 1.0:
        return "not both complete"
    return None


def _collect_original_files(original: TorrentRecord):
    original_files = []
    for file in original.files:
        relative = PurePosixPath(file.name.replace("\\", "/"))
        if relative.is_absolute() or ".." in relative.parts:
            return None, f"unsafe original torrent path: {file.name}"
        path = Path(os.path.normpath(os.path.join(original.save_path, *relative.parts)))
        if path.is_file():
            original_files.append(
                torrent_match_files.DiskFile(path=path, size=int(file.size))
            )

    if len(original_files) != len(original.files):
        return None, "original files are missing on disk"
    return original_files, None


def _cross_seed_add_kwargs(
    duplicate: TorrentRecord,
    torrent_data: bytes,
    save_path: str,
    download_path: str,
) -> dict:
    properties = {
        "torrent_files": torrent_data,
        "save_path": save_path,
        "download_path": download_path,
        "is_stopped": True,
        "is_paused": True,
        "use_auto_torrent_management": False,
        "add_to_top_of_queue": False,
    }
    if duplicate.tags:
        properties["tags"] = [
            tag.strip() for tag in duplicate.tags.split(",") if tag.strip()
        ]
    if duplicate.category:
        properties["category"] = duplicate.category
    return properties


def _retarget_cross_seed(
    qbt_client,
    original: TorrentRecord,
    duplicate: TorrentRecord,
    match_result,
    torrent_data: bytes,
    *,
    sleep_fn,
) -> None:
    qbt_client.torrents_delete(delete_files=False, torrent_hashes=[duplicate.hash])
    qbt_client.torrents_add(
        **_cross_seed_add_kwargs(
            duplicate, torrent_data, original.save_path, original.save_path
        )
    )
    if not wait_for_torrent(qbt_client, duplicate.hash, sleep_fn):
        raise TimeoutError("cross-seed torrent did not load in qBittorrent")

    for rename in match_result.renames:
        qbt_client.torrents_rename_file(
            torrent_hash=duplicate.hash,
            old_path=rename.old_path,
            new_path=rename.new_path,
        )

    qbt_client.torrents_recheck(torrent_hashes=[duplicate.hash])
    if not wait_for_recheck(qbt_client, duplicate.hash, sleep_fn):
        raise TimeoutError("cross-seed torrent recheck did not finish")

    refreshed = qbt_client.torrents_info(torrent_hashes=[duplicate.hash])
    if not refreshed or float(getattr(refreshed[0], "progress", 0) or 0) < 1.0:
        progress = getattr(refreshed[0], "progress", 0) if refreshed else 0
        message = f"cross-seed check incomplete ({progress:.2%})"
        raise ValueError(message)

    qbt_client.torrents_start(torrent_hashes=[duplicate.hash])


def _restore_duplicate(
    qbt_client,
    duplicate: TorrentRecord,
    torrent_data: bytes,
    sleep_fn,
) -> None:
    qbt_client.torrents_delete(delete_files=False, torrent_hashes=[duplicate.hash])
    qbt_client.torrents_add(
        **_cross_seed_add_kwargs(
            duplicate,
            torrent_data,
            duplicate.save_path,
            duplicate.download_path or duplicate.save_path,
        )
    )
    wait_for_torrent(qbt_client, duplicate.hash, sleep_fn)


def cross_seed_torrent(
    args,
    qbt_client,
    original: TorrentRecord,
    duplicate: TorrentRecord,
    sleep_fn=time.sleep,
) -> tuple[bool, str]:
    error = _cross_seed_precondition(original, duplicate)
    if error is not None:
        return False, error

    original_files, error = _collect_original_files(original)
    if error is not None:
        return False, error

    duplicate_torrent_files = [
        torrent_match_files.TorrentFile(
            index=file.index, name=file.name, size=file.size
        )
        for file in duplicate.files
    ]
    match_result = torrent_match_files.match_torrent_files(
        duplicate_torrent_files,
        original_files,
        Path(original.save_path),
        same_extension=True,
    )
    if match_result.unmatched or match_result.ambiguous:
        return (
            False,
            (
                f"could not match all duplicate files to original files "
                f"({len(match_result.unmatched)} unmatched, {len(match_result.ambiguous)} ambiguous)"
            ),
        )

    duplicate_paths = sorted(absolute_torrent_files(duplicate))
    try:
        torrent_data = qbt_client.torrents_export(torrent_hash=duplicate.hash)
    except CROSS_SEED_ERRORS as exc:
        return False, f"could not export duplicate torrent: {exc}"

    try:
        _retarget_cross_seed(
            qbt_client,
            original,
            duplicate,
            match_result,
            torrent_data,
            sleep_fn=sleep_fn,
        )
    except CROSS_SEED_ERRORS as exc:
        log.warning(
            "Cross-seed failed for original=%s duplicate=%s: %s; restoring duplicate",
            original.name,
            duplicate.name,
            exc,
        )
        try:
            _restore_duplicate(qbt_client, duplicate, torrent_data, sleep_fn)
        except CROSS_SEED_ERRORS as restore_exc:
            log.error(
                "Failed to restore duplicate torrent %s (%s): %s",
                duplicate.name,
                duplicate.hash,
                restore_exc,
            )
        return False, f"cross-seed failed: {exc}"

    removed = 0
    for path_text in duplicate_paths:
        path = Path(path_text)
        if path.exists() or args.simulate:
            trash_file(args, path)
            removed += 1
    return (
        True,
        f"cross-seeded on original files and removed {removed} duplicate file(s)",
    )


def execute_decision(
    decision: Decision,
    args,
    clients: dict[str, qbittorrentapi.Client],
    sleep_fn=time.sleep,
) -> bool:
    if decision.action == "skip" or args.simulate:
        return True

    duplicate = decision.duplicate
    qbt_client = clients[duplicate.host]

    if decision.action in {"delete_no_progress", "delete_duplicate_torrent_only"}:
        qbt_client.torrents_delete(delete_files=False, torrent_hashes=[duplicate.hash])
        return True

    if decision.action == "delete_duplicate_with_files":
        if shares_files(decision.original, duplicate):
            log.warning(
                "Refusing to delete shared files for duplicate=%s original=%s",
                duplicate.name,
                decision.original.name,
            )
            return False
        qbt_client.torrents_delete(delete_files=True, torrent_hashes=[duplicate.hash])
        return True

    if decision.action == "cross_seed_dedupe":
        ok, message = cross_seed_torrent(
            args, qbt_client, decision.original, duplicate, sleep_fn=sleep_fn
        )
        if ok:
            log.info(
                "cross_seed_result=success original=%s duplicate=%s detail=%s",
                decision.original.name,
                duplicate.name,
                message,
            )
        else:
            log.warning(
                "cross_seed_result=failure original=%s duplicate=%s detail=%s",
                decision.original.name,
                duplicate.name,
                message,
            )
        return ok

    log.error("Unknown decision action: %s", decision.action)
    return False


def iter_decisions(
    torrents: list[TorrentRecord],
    args,
    now: float | None = None,
    handled: set[tuple[str, str]] | None = None,
):
    if now is None:
        now = time.time()
    if handled is None:
        handled = set()

    active = sorted(
        (torrent for torrent in torrents if torrent.files and torrent.total_size > 0),
        key=lambda torrent: (torrent.total_size, torrent.host, torrent.hash),
    )

    for index, first in enumerate(active):
        first_key = (first.host, first.hash)
        if first_key in handled:
            continue
        if args.size_ratio > 0:
            max_second_size = first.total_size / args.size_ratio
        else:
            max_second_size = float("inf")

        for second in active[index + 1 :]:
            if second.total_size > max_second_size:
                break
            second_key = (second.host, second.hash)
            if second_key in handled:
                continue

            decision = compare_torrents(first, second, args, now)
            if decision is None:
                continue
            yield decision
            if first_key in handled:
                break


def delete_duplicate_hashes(host_arguments: list[str], args) -> None:
    torrents_by_hash = defaultdict(list)
    for host_argument in host_arguments:
        client = _client_for_host(host_argument, args)
        host, port = _parse_host_argument(host_argument, args)
        for torrent in client.torrents_info():
            torrents_by_hash[torrent.hash].append((torrent.progress, host, port))

    for torrent_hash, group in torrents_by_hash.items():
        if len(group) == 1:
            continue
        group = sorted(group, key=operator.itemgetter(0), reverse=True)
        for _progress, host, port in group[1:]:
            print("Deleting from", host)
            if args.simulate:
                continue
            client = _client_for_host(f"{host}:{port}", args)
            client.torrents_delete(delete_files=True, torrent_hashes=[torrent_hash])


def main() -> None:
    args = parse_args()
    if args.hashes:
        delete_duplicate_hashes(args.hosts, args)
        return
    clients, torrents = connect_hosts(args.hosts, args)
    now = time.time()
    handled: set[tuple[str, str]] = set()
    simulated_decisions: list[Decision] = []

    for decision in iter_decisions(torrents, args, now, handled):
        if args.simulate:
            simulated_decisions.append(decision)
        else:
            log_decision(decision, args, now)
        ok = execute_decision(decision, args, clients)
        if ok and decision.action in {
            "delete_no_progress",
            "delete_duplicate_torrent_only",
            "delete_duplicate_with_files",
            "cross_seed_dedupe",
        }:
            handled.add((decision.duplicate.host, decision.duplicate.hash))

    if args.simulate:
        print_decision_table(simulated_decisions, now)


def torrents_dedupe() -> None:
    main()
