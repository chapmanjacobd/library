import operator
import shutil
import statistics
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

import humanize

from library import usage
from library.filesystem.torrents._common import load_torrent
from library.utils import arggroups, argparse_utils
from library.utils.log_utils import log


def get_tracker_dirname(torrent) -> str | None:
    trackers = list(torrent.trackers())
    if not trackers:
        return torrent.source

    log.debug(trackers)

    for tracker in sorted(trackers, key=lambda tracker: (tracker.source, tracker.tier)):
        try:
            tracker_url = tracker.url
        except UnicodeDecodeError:
            continue
        if not tracker_url:
            continue
        url = urlparse(tracker_url)
        host = url.hostname or ""
        domain = ".".join(host.rsplit(".", 2)[-2:]).lower()
        return f"seed/{domain}"

    return torrent.source


def _size_value(args, file_sizes: list[int]):
    if args.average:
        return statistics.mean(file_sizes)
    if args.median:
        return statistics.median(file_sizes)
    if args.file_count:
        return len(file_sizes)
    return sum(file_sizes)


def _extract_torrent_file(args, torrent_file: Path):
    torrent = load_torrent(torrent_file)
    storage = torrent.files()
    file_paths = [storage.file_path(index) for index in range(storage.num_files())]
    file_sizes = [storage.file_size(index) for index in range(storage.num_files())]

    if args.ext and not set(args.ext).intersection(Path(file_path).suffix[1:] for file_path in file_paths):
        return None

    torrent_size = _size_value(args, file_sizes)

    dir_name = Path(args.out) if args.out else torrent_file.parent / ".." / "start"

    if args.tracker_dirnames:
        tracker = get_tracker_dirname(torrent)
        if tracker:
            dir_name /= tracker
    destination_path = dir_name / torrent_file.name

    return (torrent_file, destination_path.resolve(), torrent_size)


def extract_torrent_file(args, torrent_file: Path):
    try:
        return _extract_torrent_file(args, torrent_file)
    except Exception:
        log.exception("Failed reading %s", torrent_file)
        return None


def _collect_torrent_paths(paths: list[str]) -> list[Path]:
    torrent_paths = []
    for value in paths:
        path = Path(value)
        if path.is_dir():
            torrent_paths.extend(path.glob("*.torrent"))
        else:
            torrent_paths.append(path)
    return torrent_paths


def sort_and_move_torrents(args) -> None:
    torrent_paths = _collect_torrent_paths(args.paths)

    with ThreadPoolExecutor() as executor:
        futures = [executor.submit(extract_torrent_file, args, torrent_file) for torrent_file in torrent_paths]
    torrent_data = [future.result() for future in futures]
    torrent_data = [data for data in torrent_data if data]

    sorted_torrents = sorted(torrent_data, key=operator.itemgetter(1), reverse=args.reverse)

    for torrent_file, destination_path, size in sorted_torrents[: args.n]:
        if args.simulate or args.print:
            print(
                "mv",
                str(torrent_file).replace("#", ""),
                " ",
                str(destination_path).replace("#", ""),
                "# ",
                size if args.file_count else humanize.naturalsize(size, binary=True),
            )
        else:
            Path(destination_path).parent.mkdir(exist_ok=True, parents=True)
            shutil.move(torrent_file, destination_path)
            print(destination_path)


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.torrents_promote)
    parser.add_argument("--out", "-o")
    parser.add_argument("-n", type=int, default=20, help="Number of torrents to move")

    parser.add_argument("--tracker-dirnames", "--trackers", action="store_true")
    parser.add_argument("--reverse", "-r", action="store_true")
    parser.add_argument("--file-count", "--count", action="store_true")
    parser.add_argument(
        "--average", "--avg", "--priority", action="store_true", help="Priority mode: sort by average file size"
    )
    parser.add_argument("--median", "--mid", action="store_true", help="Sort by median file size instead of total size")
    arggroups.debug(parser)

    arggroups.paths_or_stdin(parser)
    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def torrents_promote() -> None:
    args = parse_args()
    sort_and_move_torrents(args)
