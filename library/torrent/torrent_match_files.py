import argparse
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from library import usage
from library.torrent import torrents_start
from library.utils import arggroups, argparse_utils, strings


@dataclass(frozen=True)
class TorrentFile:
    index: int
    name: str
    size: int


@dataclass(frozen=True)
class DiskFile:
    path: Path
    size: int


@dataclass(frozen=True)
class RenameOperation:
    index: int
    old_path: str
    new_path: str
    size: int


@dataclass(frozen=True)
class AmbiguousMatch:
    torrent_file: TorrentFile
    candidates: tuple[DiskFile, ...]


@dataclass
class MatchResult:
    renames: list[RenameOperation]
    unmatched: list[TorrentFile]
    ambiguous: list[AmbiguousMatch]
    matched_count: int


def parse_args() -> argparse.Namespace:
    parser = argparse_utils.ArgumentParser(usage=usage.torrent_match_files)
    parser.add_argument("search_directory", type=Path, help="Directory containing the existing files")
    parser.add_argument(
        "torrent_search",
        nargs="*",
        help="Substring to match against torrent hashes, names, and paths",
    )
    parser.add_argument("--all", action="store_true", help="Match all torrents; requires no search terms")
    parser.add_argument(
        "--same-extension",
        "--same-ext",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Only match files with the same extension (default: enabled)",
    )
    parser.add_argument("--check", "--recheck", action="store_true", help="Recheck torrents after matching files")
    arggroups.qBittorrent(parser)
    arggroups.debug(parser)
    args = parser.parse_args()
    if not args.all and not args.torrent_search:
        parser.error("provide a torrent search term or --all")
    if args.all and args.torrent_search:
        parser.error("do not combine --all with torrent search terms")
    arggroups.args_post(args, parser)
    return args


def scan_files(root: Path) -> list[DiskFile]:
    root = root.expanduser()
    if not root.is_dir():
        message = f"Search directory not found: {root}"
        raise FileNotFoundError(message)
    root = root.resolve()
    disk_files = []
    for path in root.rglob("*"):
        try:
            if not path.is_file():
                continue
            resolved = path.resolve()
            resolved.relative_to(root)
            size = resolved.stat().st_size
        except (OSError, ValueError):
            continue
        disk_files.append(DiskFile(path=path, size=size))
    return sorted(disk_files, key=lambda file: file.path)


def _torrent_path(path: str) -> PurePosixPath:
    normalized = str(path).replace("\\", "/")
    relative = PurePosixPath(normalized)
    if (
        not normalized
        or relative.is_absolute()
        or any(part in {"", ".", ".."} for part in relative.parts)
    ):
        message = f"Unsafe qBittorrent file path: {path}"
        raise ValueError(message)
    return relative


def _relative_disk_path(root: Path, path: Path) -> str:
    try:
        relative = path.resolve().relative_to(root.resolve())
    except ValueError as exc:
        message = f"Disk file is outside the search directory: {path}"
        raise ValueError(message) from exc
    return relative.as_posix()


def _same_extension(torrent_name: str, disk_path: Path) -> bool:
    return PurePosixPath(torrent_name).suffix.casefold() == disk_path.suffix.casefold()


def _eligible_candidates(
    torrent_file: TorrentFile,
    candidates_by_size: dict[int, list[DiskFile]],
    used_files: set[DiskFile],
    *,
    same_extension: bool,
) -> list[DiskFile]:
    candidates = [
        disk_file for disk_file in candidates_by_size.get(torrent_file.size, []) if disk_file not in used_files
    ]
    if not same_extension:
        return candidates
    return [disk_file for disk_file in candidates if _same_extension(torrent_file.name, disk_file.path)]


def _is_exact_relative_match(search_root: Path, torrent_path: PurePosixPath, disk_file: DiskFile) -> bool:
    return _relative_disk_path(search_root, disk_file.path) == torrent_path.as_posix()


def _is_parent_relative_match(search_root: Path, torrent_path: PurePosixPath, disk_file: DiskFile) -> bool:
    return PurePosixPath(_relative_disk_path(search_root, disk_file.path)).parent == torrent_path.parent


def _is_basename_match(_search_root: Path, torrent_path: PurePosixPath, disk_file: DiskFile) -> bool:
    return disk_file.path.name.casefold() == torrent_path.name.casefold()


def _select_matching_files(
    torrent_paths: list[PurePosixPath],
    selected_files: list[DiskFile | None],
    used_files: set[DiskFile],
    *,
    candidates_for,
    search_root: Path,
    matcher,
) -> None:
    for index in range(len(torrent_paths)):
        if selected_files[index] is not None:
            continue
        matches = [
            disk_file
            for disk_file in candidates_for(index)
            if matcher(search_root, torrent_paths[index], disk_file)
        ]
        if len(matches) == 1:
            selected_files[index] = matches[0]
            used_files.add(matches[0])


def _select_unique_by_size(
    torrent_files: list[TorrentFile],
    selected_files: list[DiskFile | None],
    used_files: set[DiskFile],
    candidates_for,
) -> None:
    for index in range(len(torrent_files)):
        if selected_files[index] is not None:
            continue
        candidates = candidates_for(index)
        if len(candidates) == 1:
            selected_files[index] = candidates[0]
            used_files.add(candidates[0])


def _build_match_result(
    torrent_files: list[TorrentFile],
    torrent_paths: list[PurePosixPath],
    selected_files: list[DiskFile | None],
    candidates_for,
    search_root: Path,
) -> MatchResult:
    renames = []
    unmatched = []
    ambiguous = []
    matched_count = 0
    for index, torrent_file in enumerate(torrent_files):
        torrent_path = torrent_paths[index]
        selected = selected_files[index]
        if selected is None:
            candidates = candidates_for(index)
            if candidates:
                ambiguous.append(AmbiguousMatch(torrent_file=torrent_file, candidates=tuple(candidates)))
            else:
                unmatched.append(torrent_file)
            continue

        matched_count += 1
        new_path = _relative_disk_path(search_root, selected.path)
        if torrent_path.as_posix() != new_path:
            renames.append(
                RenameOperation(
                    index=torrent_file.index,
                    old_path=torrent_path.as_posix(),
                    new_path=new_path,
                    size=torrent_file.size,
                )
            )
    return MatchResult(
        renames=renames,
        unmatched=unmatched,
        ambiguous=ambiguous,
        matched_count=matched_count,
    )


def match_torrent_files(
    torrent_files: list[TorrentFile],
    disk_files: list[DiskFile],
    search_root: Path,
    *,
    same_extension: bool,
) -> MatchResult:
    search_root = search_root.expanduser().resolve()
    candidates_by_size: dict[int, list[DiskFile]] = {}
    for disk_file in disk_files:
        candidates_by_size.setdefault(disk_file.size, []).append(disk_file)

    used_files: set[DiskFile] = set()
    torrent_paths = [_torrent_path(torrent_file.name) for torrent_file in torrent_files]
    selected_files: list[DiskFile | None] = [None] * len(torrent_files)

    def candidates_for(index: int) -> list[DiskFile]:
        return _eligible_candidates(
            torrent_files[index],
            candidates_by_size,
            used_files,
            same_extension=same_extension,
        )

    for matcher in (_is_exact_relative_match, _is_parent_relative_match, _is_basename_match):
        _select_matching_files(
            torrent_paths,
            selected_files,
            used_files,
            candidates_for=candidates_for,
            search_root=search_root,
            matcher=matcher,
        )
    _select_unique_by_size(torrent_files, selected_files, used_files, candidates_for)
    return _build_match_result(torrent_files, torrent_paths, selected_files, candidates_for, search_root)


def select_torrents(torrents, queries: list[str], *, select_all: bool):
    if select_all:
        return list(torrents)
    normalized_queries = [query.casefold() for query in queries]
    selected = []
    for torrent in torrents:
        searchable = [
            str(getattr(torrent, attribute, "")).casefold()
            for attribute in ("hash", "name", "save_path", "download_path", "content_path")
        ]
        if all(any(query in value for value in searchable) for query in normalized_queries):
            selected.append(torrent)
    return selected


def _torrent_files(qbt_client, torrent) -> list[TorrentFile]:
    return [
        TorrentFile(index=int(file.index), name=str(file.name), size=int(file.size))
        for file in qbt_client.torrents_files(torrent_hash=torrent.hash)
    ]


def _print_result(torrent, result: MatchResult, search_root: Path) -> None:
    print(f"\n{torrent.name} ({torrent.hash})")
    print(f"  Search root: {search_root}")
    print(f"  Matched: {result.matched_count}")
    for rename in result.renames:
        print(f"  [RENAME] {rename.old_path} -> {rename.new_path} ({strings.file_size(rename.size)})")
    for match in result.ambiguous:
        candidates = ", ".join(_relative_disk_path(search_root, candidate.path) for candidate in match.candidates)
        print(f"  [AMBIGUOUS] {match.torrent_file.name} ({strings.file_size(match.torrent_file.size)}): {candidates}")
    for torrent_file in result.unmatched:
        print(f"  [UNMATCHED] {torrent_file.name} ({strings.file_size(torrent_file.size)})")


def apply_matches(qbt_client, plans) -> list[str]:
    changed_hashes = []
    for torrent, result in plans:
        for rename in result.renames:
            print(f"Renaming {torrent.name}: {rename.old_path} -> {rename.new_path}")
            qbt_client.torrents_rename_file(
                torrent_hash=torrent.hash,
                old_path=rename.old_path,
                new_path=rename.new_path,
            )
            if torrent.hash not in changed_hashes:
                changed_hashes.append(torrent.hash)
    return changed_hashes


def torrent_match_files() -> None:
    args = parse_args()
    search_root = args.search_directory.expanduser().resolve()
    disk_files = scan_files(search_root)
    qbt_client = torrents_start.start_qBittorrent(args)
    torrents = select_torrents(qbt_client.torrents_info(), args.torrent_search, select_all=args.all)
    if not torrents:
        raise ValueError("No torrents matched the requested search")

    plans = []
    for torrent in torrents:
        result = match_torrent_files(
            _torrent_files(qbt_client, torrent),
            disk_files,
            search_root,
            same_extension=args.same_extension,
        )
        plans.append((torrent, result))
        _print_result(torrent, result, search_root)

    operations = [(torrent, rename) for torrent, result in plans for rename in result.renames]
    if not operations:
        print("\nNo renames needed.")
        return
    if args.simulate:
        print(f"\nSimulation: {len(operations)} rename(s) not applied.")
        return

    from library.utils import devices

    if not args.no_confirm and not devices.confirm(f"Apply {len(operations)} qBittorrent file rename(s)?"):
        print("No changes made.")
        return

    changed_hashes = apply_matches(qbt_client, plans)

    if args.check:
        print(f"Rechecking {len(changed_hashes)} torrent(s)")
        qbt_client.torrents_recheck(torrent_hashes=changed_hashes)
