import argparse
import hashlib
import operator
import os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from pathlib import PurePosixPath

from library import usage
from library.database.add import torrents_add
from library.utils import arggroups, argparse_utils, printing, strings

PERCENT = 100
SHA1_HASH_BYTES = 20
SHA256_HASH_BYTES = 32


@dataclass(frozen=True)
class TorrentFile:
    torrent: object
    torrent_name: str
    path: str
    size: int
    offset: int
    index: int
    torrent_path: Path | None = None


@dataclass
class _TorrentFileState:
    size: int
    candidate: Path | None = None
    matched_bytes: int = 0
    checked_bytes: int = 0
    pieces: set[int] = field(default_factory=set)


def parse_args() -> argparse.Namespace:
    parser = argparse_utils.ArgumentParser(usage=usage.torrent_match, conflict_handler="resolve")
    arggroups.qBittorrent(parser)
    arggroups.debug(parser)
    parser.add_argument(
        "--threads",
        type=int,
        default=os.cpu_count() or 1,
        help="Number of hashing threads (default: CPU count)",
    )
    parser.add_argument(
        "--min-pieces",
        type=int,
        default=1,
        help="Minimum number of matching pieces (default: 1)",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=float(PERCENT),
        help="Minimum percentage of each torrent's bytes that must match (default: 100)",
    )
    parser.add_argument(
        "--path-match",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Require candidate basename and path suffix to match the torrent file path "
        "(default: enabled; use --no-path-match to disable)",
    )
    parser.add_argument(
        "--add",
        "--add-to-qbittorrent",
        dest="add_to_qbittorrent",
        action="store_true",
        help="After matching, explicitly confirm and add matched torrents to qBittorrent",
    )
    parser.add_argument(
        "--start",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Start torrents added with --add (default: started; use --no-start to pause)",
    )
    parser.add_argument(
        "--skip-checking",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Ask qBittorrent to skip its hash check when adding matched torrents "
        "(default: enabled; use --no-skip-checking to hash-check)",
    )
    parser.add_argument("torrent_directory", type=Path, help="Directory containing .torrent files")
    parser.add_argument("search_directories", type=Path, nargs="+", help="Directories or files to scan")
    args = parser.parse_args()
    if args.threads < 1:
        parser.error("--threads must be at least 1")
    if args.min_pieces < 1:
        parser.error("--min-pieces must be at least 1")
    if not 0 <= args.threshold <= PERCENT:
        parser.error(f"--threshold must be between 0 and {PERCENT}")
    arggroups.args_post(args, parser)
    return args


def iter_torrent_paths(path: Path):
    if path.is_file() and path.suffix == ".torrent":
        yield path
    elif path.is_dir():
        yield from (p for p in path.rglob("*.torrent") if p.is_file())
    else:
        message = f"Torrent directory or file not found: {path}"
        raise FileNotFoundError(message)


def iter_search_files(paths: list[Path]):
    for path in paths:
        if path.is_file():
            yield path
        elif path.is_dir():
            yield from (p for p in path.rglob("*") if p.is_file())
        else:
            print(f"[WARNING] Missing search path: {path}")


def _safe_torrent_relative_path(torrent_file: str | Path) -> PurePosixPath | None:
    relative_path = PurePosixPath(str(torrent_file).replace("\\", "/"))
    if (
        relative_path.is_absolute()
        or not relative_path.parts
        or any(part in {"", ".", ".."} for part in relative_path.parts)
    ):
        return None
    return relative_path


def _candidate_save_root(candidate: Path | str, torrent_file: str | Path) -> Path | None:
    relative_path = _safe_torrent_relative_path(torrent_file)
    if relative_path is None:
        return None
    candidate_path = Path(candidate)
    candidate_parts = PurePosixPath(candidate_path.as_posix()).parts
    if (
        len(candidate_parts) < len(relative_path.parts)
        or candidate_parts[-len(relative_path.parts) :] != relative_path.parts
    ):
        return None
    return candidate_path.parents[len(relative_path.parts) - 1]


def path_matches_torrent_file(candidate: Path | str, torrent_file: str | Path) -> bool:
    relative_path = _safe_torrent_relative_path(torrent_file)
    if relative_path is None:
        return False
    return _candidate_save_root(candidate, torrent_file) is not None


def torrent_files(torrent, torrent_path: Path | None = None) -> list[TorrentFile]:
    storage = torrent.files()
    torrent_name = str(torrent.name())
    return [
        TorrentFile(
            torrent=torrent,
            torrent_name=torrent_name,
            path=str(storage.file_path(index)),
            size=int(storage.file_size(index)),
            offset=int(storage.file_offset(index)),
            index=index,
            torrent_path=torrent_path,
        )
        for index in range(torrent.num_files())
    ]


def _piece_hash_bytes(piece_hash) -> bytes:
    if isinstance(piece_hash, bytes):
        return piece_hash
    if hasattr(piece_hash, "to_bytes"):
        return piece_hash.to_bytes()
    return bytes(piece_hash)


def _piece_hash_matches(data: bytes, expected_hash: bytes) -> bool:
    if len(expected_hash) == SHA1_HASH_BYTES:
        return hashlib.sha1(data).digest() == expected_hash
    if len(expected_hash) == SHA256_HASH_BYTES:
        return hashlib.sha256(data).digest() == expected_hash
    return False


def contained_piece_spans(file: TorrentFile, piece_length: int, total_size: int):
    file_end = file.offset + file.size
    first_piece = (file.offset + piece_length - 1) // piece_length
    last_piece = (file_end + piece_length - 1) // piece_length

    for piece_index in range(first_piece, last_piece):
        piece_start = piece_index * piece_length
        piece_end = min(piece_start + piece_length, total_size)
        if piece_start >= file.offset and piece_end <= file_end:
            yield piece_index, piece_start - file.offset, piece_end - piece_start


def _match_file_details(path: Path, file: TorrentFile, min_pieces: int) -> tuple[dict | None, set[int]]:
    torrent = file.torrent
    piece_length = int(torrent.piece_length())
    total_size = int(torrent.total_size())
    spans = list(contained_piece_spans(file, piece_length, total_size))
    if len(spans) < min_pieces:
        return None, set()

    matches = 0
    matched_bytes = 0
    checked_bytes = 0
    matched_piece_indices = set()
    with path.open("rb") as candidate:
        for piece_index, offset, length in spans:
            candidate.seek(offset)
            data = candidate.read(length)
            checked_bytes += length
            if len(data) == length and _piece_hash_matches(
                data, _piece_hash_bytes(torrent.hash_for_piece(piece_index))
            ):
                matches += 1
                matched_bytes += length
                matched_piece_indices.add(piece_index)

    if matches < min_pieces:
        return None, set()

    result = {
        "candidate": str(path),
        "torrent": file.torrent_name,
        "torrent_file": file.path,
        "matches": matches,
        "pieces": len(spans),
        "percent": matches / len(spans) * 100,
        "matched_bytes": matched_bytes,
        "checked_bytes": checked_bytes,
        "unchecked_bytes": file.size - matched_bytes,
        "torrent_size": total_size,
        **({"torrent_path": str(file.torrent_path)} if file.torrent_path is not None else {}),
    }
    return result, matched_piece_indices


def match_file(path: Path, file: TorrentFile, min_pieces: int) -> dict | None:
    result, _matched_piece_indices = _match_file_details(path, file, min_pieces)
    return result


def _torrent_infohash(torrent) -> str | None:
    for attribute in ("info_hash", "infohash"):
        value = getattr(torrent, attribute, None)
        if callable(value):
            try:
                value = value()
            except Exception:
                value = None
        if not value:
            continue
        if isinstance(value, bytes):
            return value.hex()
        return str(value)
    return None


def _load_torrent_records(torrent_paths: list[Path]):
    torrent_files_by_size: dict[int, list[TorrentFile]] = {}
    torrent_records: dict[str, dict] = {}
    record_by_file: dict[int, dict] = {}

    for torrent_path in torrent_paths:
        try:
            torrent = torrents_add.torrent_decode(torrent_path)
            files = torrent_files(torrent, torrent_path=torrent_path)
            torrent_name = files[0].torrent_name if files else str(torrent.name())
            total_size = int(torrent.total_size())
        except Exception as exc:
            print(f"[ERROR] Failed to read torrent {torrent_path}: {exc}")
            continue

        infohash = _torrent_infohash(torrent)
        torrent_id = infohash or (str(torrent_path) if torrent_path is not None else torrent_name)
        label = torrent_path.name if torrent_path is not None else torrent_name
        record = torrent_records.setdefault(
            torrent_id,
            {
                "id": torrent_id,
                "name": torrent_name,
                "label": label,
                "total_size": 0,
                "files": set(),
                "matched_files": set(),
                "file_entries": [],
                "torrent": torrent,
                "torrent_path": torrent_path,
            },
        )
        record["total_size"] = max(record["total_size"], total_size)
        record["files"].update(file.path for file in files)
        existing_paths = {existing.path for existing in record["file_entries"]}
        for file in files:
            if file.path not in existing_paths:
                record["file_entries"].append(file)
                existing_paths.add(file.path)
            record_by_file[id(file)] = record
            torrent_files_by_size.setdefault(file.size, []).append(file)

    return torrent_files_by_size, torrent_records, record_by_file


def _collect_search_files(search_paths: list[Path]) -> dict[int, list[Path]]:
    candidates_by_size: dict[int, list[Path]] = {}
    for path in iter_search_files(search_paths):
        candidates_by_size.setdefault(path.stat().st_size, []).append(path)
    return candidates_by_size


def _build_match_jobs(
    candidates_by_size: dict[int, list[Path]],
    torrent_files_by_size: dict[int, list[TorrentFile]],
    *,
    path_match: bool = True,
):
    return [
        (candidate, torrent_file)
        for size, candidates in candidates_by_size.items()
        for candidate in candidates
        for torrent_file in torrent_files_by_size.get(size, [])
        if _safe_torrent_relative_path(torrent_file.path) is not None
        and (not path_match or path_matches_torrent_file(candidate, torrent_file.path))
    ]


def _candidate_root_files(
    record: dict,
    candidates_by_size: dict[int, list[Path]],
) -> dict[Path, dict[str, Path]]:
    roots: dict[Path, dict[str, Path]] = {}
    for file_entry in record.get("file_entries", []):
        relative_path = _safe_torrent_relative_path(file_entry.path)
        if relative_path is None:
            continue
        for candidate in candidates_by_size.get(file_entry.size, []):
            candidate_path = Path(candidate)
            root = _candidate_save_root(candidate_path, relative_path)
            if root is None:
                continue
            roots.setdefault(root, {})[file_entry.path] = candidate_path
    return roots


def _piece_overlaps(file_entries: list[TorrentFile], piece_start: int, piece_end: int) -> list[tuple]:
    overlaps = []
    for torrent_file in file_entries:
        file_start = max(torrent_file.offset, piece_start)
        file_end = min(torrent_file.offset + torrent_file.size, piece_end)
        if file_start < file_end:
            overlaps.append((torrent_file, file_start, file_end))
    return overlaps


def _read_piece_data(
    overlaps,
    handles: dict[str, tuple[object, Path]],
) -> tuple[bytes | None, dict[str, Path]]:
    piece_data = bytearray()
    candidates = {}
    for torrent_file, file_start, file_end in sorted(overlaps, key=lambda item: item[0].offset):
        handle_entry = handles.get(torrent_file.path)
        if handle_entry is None:
            return None, {}
        file_handle, candidate = handle_entry
        try:
            file_handle.seek(file_start - torrent_file.offset)
            chunk = file_handle.read(file_end - file_start)
        except OSError:
            return None, {}
        if len(chunk) != file_end - file_start:
            return None, {}
        piece_data.extend(chunk)
        candidates[torrent_file.path] = candidate
    return bytes(piece_data), candidates


def _record_piece_coverage(states: dict[str, _TorrentFileState], overlaps, piece_index: int) -> None:
    for torrent_file, file_start, file_end in overlaps:
        state = states[torrent_file.path]
        state.checked_bytes += file_end - file_start
        state.pieces.add(piece_index)


def _apply_matched_piece(states: dict[str, _TorrentFileState], overlaps, candidates: dict[str, Path]) -> None:
    for torrent_file, file_start, file_end in overlaps:
        state = states[torrent_file.path]
        state.matched_bytes += file_end - file_start
        candidate = candidates.get(torrent_file.path)
        if candidate is not None:
            state.candidate = candidate


def _matched_file_records(
    file_entries: list[TorrentFile],
    states: dict[str, _TorrentFileState],
    matched_piece_indices: set[int],
) -> dict[str, dict]:
    matched_files = {}
    for torrent_file in file_entries:
        state = states[torrent_file.path]
        if not state.matched_bytes:
            continue
        matched_files[torrent_file.path] = {
            "candidate": state.candidate,
            "size": state.size,
            "matched_bytes": state.matched_bytes,
            "checked_bytes": state.checked_bytes,
            "matches": len(state.pieces & matched_piece_indices),
            "pieces": len(state.pieces),
        }
    return matched_files


def _verify_torrent_pieces(record, root_files: dict[str, Path]) -> dict:
    torrent = record["torrent"]
    total_size = int(torrent.total_size())
    piece_length = int(torrent.piece_length())
    if total_size <= 0 or piece_length <= 0 or not root_files:
        return {"matched_pieces": 0, "total_pieces": 0, "matched_files": {}}

    file_entries = record["file_entries"]
    total_pieces = (total_size + piece_length - 1) // piece_length
    matched_piece_indices = set()
    states = {file_entry.path: _TorrentFileState(size=file_entry.size) for file_entry in file_entries}

    with ExitStack() as stack:
        handles: dict[str, tuple[object, Path]] = {}
        for relative_path, candidate in root_files.items():
            try:
                handles[relative_path] = (stack.enter_context(candidate.open("rb")), candidate)
            except OSError:
                continue

        for piece_index in range(total_pieces):
            piece_start = piece_index * piece_length
            overlaps = _piece_overlaps(file_entries, piece_start, min(piece_start + piece_length, total_size))
            _record_piece_coverage(states, overlaps, piece_index)
            piece_data, candidates = _read_piece_data(overlaps, handles)
            if piece_data is None:
                continue
            if not _piece_hash_matches(
                piece_data, _piece_hash_bytes(torrent.hash_for_piece(piece_index))
            ):
                continue
            matched_piece_indices.add(piece_index)
            _apply_matched_piece(states, overlaps, candidates)

    return {
        "matched_pieces": len(matched_piece_indices),
        "total_pieces": total_pieces,
        "matched_files": _matched_file_records(file_entries, states, matched_piece_indices),
    }


def _run_match_jobs(
    jobs,
    threads: int,
    record_by_file: dict[int, dict],
) -> tuple[list[dict], dict[str, set[int]]]:
    matches = []
    matched_pieces_by_record: dict[str, set[int]] = defaultdict(set)
    with ThreadPoolExecutor(max_workers=threads) as executor:
        futures = {executor.submit(_match_file_details, candidate, file, 1): (candidate, file) for candidate, file in jobs}
        for future in as_completed(futures):
            candidate, file = futures[future]
            try:
                match, matched_piece_indices = future.result()
            except Exception as exc:
                print(f"[ERROR] Error reading {candidate}: {exc}")
                continue
            if match:
                record = record_by_file[id(file)]
                record["matched_files"].add(file.path)
                matched_pieces_by_record[record["id"]].update(matched_piece_indices)
                match["torrent_id"] = record["id"]
                match["torrent_name"] = record["name"]
                match["torrent_label"] = record["label"]
                match["torrent_size"] = record["total_size"]
                matches.append(match)
    return matches, matched_pieces_by_record


def _merge_whole_torrent_match(
    matches: list[dict],
    matches_by_record: dict[str, list[dict]],
    record: dict,
    relative_path: str,
    data: dict,
) -> None:
    candidate = data["candidate"]
    if candidate is None:
        return
    candidate_path = str(candidate)
    existing = [
        match
        for match in matches_by_record[record["id"]]
        if match.get("torrent_file") == relative_path and match.get("candidate") == candidate_path
    ]
    if existing:
        best = max(existing, key=lambda match: match.get("matched_bytes", 0))
        if data["matched_bytes"] > best.get("matched_bytes", 0):
            best["matched_bytes"] = data["matched_bytes"]
            best["checked_bytes"] = max(best.get("checked_bytes", 0), data["checked_bytes"])
            best["matches"] = max(best.get("matches", 0), data["matches"])
            best["pieces"] = max(best.get("pieces", 0), data["pieces"])
            best["percent"] = best["matches"] / best["pieces"] * 100 if best["pieces"] else 0.0
            best["unchecked_bytes"] = data["size"] - data["matched_bytes"]
        return

    match = {
        "candidate": candidate_path,
        "torrent": record["name"],
        "torrent_file": relative_path,
        "matches": data["matches"],
        "pieces": data["pieces"],
        "percent": data["matches"] / data["pieces"] * 100 if data["pieces"] else 0.0,
        "matched_bytes": data["matched_bytes"],
        "checked_bytes": data["checked_bytes"],
        "unchecked_bytes": data["size"] - data["matched_bytes"],
        "torrent_size": record["total_size"],
        "torrent_id": record["id"],
        "torrent_name": record["name"],
        "torrent_label": record["label"],
    }
    if record.get("torrent_path") is not None:
        match["torrent_path"] = str(record["torrent_path"])
    matches.append(match)
    matches_by_record[record["id"]].append(match)


def _verify_torrent_records(
    matches: list[dict],
    matches_by_record: dict[str, list[dict]],
    torrent_records: dict[str, dict],
    candidates_by_size: dict[int, list[Path]],
    matched_pieces_by_record: dict[str, set[int]],
) -> None:
    for record in torrent_records.values():
        record["per_file_matched_pieces"] = len(matched_pieces_by_record.get(record["id"], set()))
        record["whole_matched_pieces"] = 0
        torrent = record.get("torrent")
        if torrent is None:
            continue
        if not all(hasattr(torrent, attribute) for attribute in ("piece_length", "total_size", "hash_for_piece")):
            continue
        for root_files in _candidate_root_files(record, candidates_by_size).values():
            verification = _verify_torrent_pieces(record, root_files)
            record["whole_matched_pieces"] = max(
                record["whole_matched_pieces"], verification["matched_pieces"]
            )
            for relative_path, data in verification["matched_files"].items():
                if data["candidate"] is None:
                    continue
                record["matched_files"].add(relative_path)
                _merge_whole_torrent_match(matches, matches_by_record, record, relative_path, data)


def match_torrents(
    torrent_paths: list[Path],
    search_paths: list[Path],
    min_pieces: int,
    threads: int,
    *,
    path_match: bool = True,
) -> list[dict]:
    torrent_files_by_size, torrent_records, record_by_file = _load_torrent_records(torrent_paths)
    candidates_by_size = _collect_search_files(search_paths)
    jobs = _build_match_jobs(candidates_by_size, torrent_files_by_size, path_match=path_match)
    matches, matched_pieces_by_record = _run_match_jobs(jobs, threads, record_by_file)
    matches_by_record = defaultdict(list)
    for match in matches:
        matches_by_record[match["torrent_id"]].append(match)

    _verify_torrent_records(
        matches,
        matches_by_record,
        torrent_records,
        candidates_by_size,
        matched_pieces_by_record,
    )

    for record in torrent_records.values():
        record["matched_piece_count"] = max(record["whole_matched_pieces"], record["per_file_matched_pieces"])
    matches = [match for match in matches if torrent_records[match["torrent_id"]]["matched_piece_count"] >= min_pieces]
    for match in matches:
        record = torrent_records[match["torrent_id"]]
        match["missing_files"] = tuple(sorted(record["files"] - record["matched_files"]))

    return sorted(matches, key=operator.itemgetter("torrent", "torrent_file", "candidate"))


def _format_missing_files(missing) -> str:
    missing = sorted(missing)
    if not missing:
        return ""
    if len(missing) == 1:
        return missing[0]
    return f"{len(missing)} files"


def _group_save_paths(matches: list[dict], *, warn: bool = False) -> dict[str, dict[Path, int]]:
    grouped: dict[str, dict[Path, int]] = {}
    for match in matches:
        torrent_path = match.get("torrent_path")
        if not torrent_path:
            continue
        try:
            save_path = derive_save_path(match["candidate"], match["torrent_file"])
        except (KeyError, ValueError) as exc:
            if warn:
                print(f"[WARNING] Skipping {torrent_path}: {exc}")
            continue
        matched_bytes = int(match.get("matched_bytes") or 0)
        save_path_scores = grouped.setdefault(str(torrent_path), {})
        save_path_scores[save_path] = save_path_scores.get(save_path, 0) + matched_bytes
    return grouped


def print_matches(matches: list[dict]) -> None:
    for match in matches:
        print(
            f"[MATCH] {match['candidate']} <-> {match['torrent']}/{match['torrent_file']} "
            f"{match['matches']}/{match['pieces']} pieces ({match['percent']:.1f}%) "
            f"{strings.file_size(match['unchecked_bytes'])} unchecked"
        )

    progress = {}
    for match in matches:
        identity = match.get("torrent_id") or match.get("torrent_path") or match.get("torrent") or ""
        label = match.get("torrent_label")
        if not label:
            label = Path(match["torrent_path"]).name if match.get("torrent_path") else match.get("torrent", "")
        torrent = progress.setdefault(
            identity,
            {
                "name": match.get("torrent") or match.get("torrent_name") or label,
                "label": label,
                "matched": 0,
                "total": 0,
                "file_bytes": 0,
                "files": set(),
                "missing": set(),
                "torrent_path": None,
            },
        )
        if match.get("torrent_path"):
            torrent["torrent_path"] = match["torrent_path"]
        matched_bytes = int(match.get("matched_bytes") or 0)
        torrent["matched"] += matched_bytes
        torrent["total"] = max(torrent["total"], int(match.get("torrent_size") or 0))
        torrent["file_bytes"] += matched_bytes + int(match.get("unchecked_bytes") or 0)
        if match.get("torrent_file"):
            torrent["files"].add(match["torrent_file"])
        missing = match.get("missing_files")
        if isinstance(missing, str):
            torrent["missing"].add(missing)
        elif missing:
            torrent["missing"].update(missing)

    save_paths = _group_save_paths(matches)
    selected_save_paths = {}
    for torrent_path, save_path_scores in save_paths.items():
        ranked = sorted(
            save_path_scores.items(),
            key=lambda item: (-item[1], len(item[0].parts), str(item[0])),
        )
        if ranked:
            selected_save_paths[torrent_path] = ranked[0][0]

    print("\n=== Torrent Progress ===")
    rows = []
    for data in progress.values():
        total = data["total"] or data["file_bytes"]
        percent = data["matched"] / total * 100 if total else 0
        torrent_path = data.get("torrent_path")
        save_path = selected_save_paths.get(str(torrent_path), "") if torrent_path else ""
        rows.append({
            "torrent": data["name"],
            "torrent_file": data["label"],
            "percent": f"{percent:.1f}%",
            "matched": strings.file_size(data["matched"]),
            "total": strings.file_size(total),
            "files": len(data["files"]),
            "missing": _format_missing_files(data["missing"]),
            "save_path": str(save_path),
        })
    printing.table(
        sorted(
            rows,
            key=lambda row: (-float(row["percent"].rstrip("%")), row["torrent"], row["torrent_file"]),
        )
    )
    print(f"\n{len(progress)} torrents with at least one matching file.")


def derive_save_path(candidate: str | Path, torrent_file: str | Path) -> Path:
    """Derive a qBittorrent save root without allowing torrent path traversal.

    Returns:
        The derived qBittorrent save root.

    Raises:
        ValueError: If the torrent path is unsafe or no save root can be derived.

    """
    candidate_path = Path(candidate).expanduser()
    if not candidate_path.is_absolute():
        candidate_path = candidate_path.absolute()

    relative_path = _safe_torrent_relative_path(torrent_file)
    if relative_path is None:
        message = f"Unsafe torrent file path: {torrent_file}"
        raise ValueError(message)

    save_path = candidate_path
    for _ in relative_path.parts:
        save_path = save_path.parent

    if save_path == Path(save_path.anchor):
        message = f"Could not safely derive a save path from {candidate} and {torrent_file}"
        raise ValueError(message)
    return save_path


def _addable_matches(matches: list[dict]) -> list[dict]:
    grouped: dict[str, dict[Path, int]] = {}
    for match in matches:
        torrent_path = match.get("torrent_path")
        if not torrent_path:
            continue
        candidate = match.get("candidate")
        torrent_file = match.get("torrent_file")
        if not candidate or not torrent_file or not path_matches_torrent_file(candidate, torrent_file):
            print(f"[WARNING] Skipping {torrent_path}: candidate path does not match torrent file {torrent_file}")
            continue
        try:
            save_path = derive_save_path(candidate, torrent_file)
        except (KeyError, ValueError) as exc:
            print(f"[WARNING] Skipping {torrent_path}: {exc}")
            continue
        matched_bytes = int(match.get("matched_bytes") or 0)
        save_path_scores = grouped.setdefault(str(torrent_path), {})
        save_path_scores[save_path] = save_path_scores.get(save_path, 0) + matched_bytes

    additions = []
    for torrent_path, save_path_scores in sorted(grouped.items()):
        ranked = sorted(
            save_path_scores.items(),
            key=lambda item: (-item[1], len(item[0].parts), str(item[0])),
        )
        if len(ranked) > 1:
            print(f"competing save paths: {torrent_path}")
            for save_path, matched_bytes in ranked:
                print(f"  {save_path}: {matched_bytes} matched bytes")
        best_save_path, _best_matched_bytes = ranked[0]
        additions.append({"torrent_path": Path(torrent_path), "save_path": best_save_path})
    return additions


def add_matches_to_qbittorrent(matches: list[dict], args: argparse.Namespace) -> None:
    additions = _addable_matches(matches)
    if not additions:
        return

    for addition in additions:
        print(f"{addition['torrent_path'].name} ({addition['save_path']})")

    if getattr(args, "simulate", False):
        for addition in additions:
            print(f"[SIMULATE] Add {addition['torrent_path']} with save path {addition['save_path']}")
        return

    from library.utils import devices

    if not getattr(args, "no_confirm", False) and not devices.confirm(
        f"Add {len(additions)} matched torrent(s) to qBittorrent?"
    ):
        return

    from library.torrent import torrents_start

    qbt_client = torrents_start.start_qBittorrent(args)
    start = getattr(args, "start", True)
    skip_checking = getattr(args, "skip_checking", True)
    if skip_checking and getattr(args, "threshold", float(PERCENT)) < PERCENT:
        print("[WARNING] Hash checking is required when --threshold is below 100")
        skip_checking = False
    for addition in additions:
        add_kwargs = {
            "torrent_files": addition["torrent_path"],
            "download_path": str(addition["save_path"]),
            "save_path": str(addition["save_path"]),
            "use_auto_torrent_management": False,
            "is_paused": not start,
            "is_stopped": not start,
            "add_to_top_of_queue": False,
        }
        if skip_checking:
            add_kwargs["is_skip_checking"] = True
        qbt_client.torrents_add(**add_kwargs)
        print(f"[ADDED] {addition['torrent_path']}")


def filter_matches_by_threshold(matches: list[dict], threshold: float | None) -> list[dict]:
    if threshold is None:
        return matches

    grouped: dict[tuple[str, str | None], list[dict]] = defaultdict(list)
    match_keys = []
    for match in matches:
        torrent_key = str(match.get("torrent_path") or match["torrent"])
        save_path = None
        if match.get("torrent_path"):
            try:
                save_path = str(derive_save_path(match["candidate"], match["torrent_file"]))
            except (KeyError, ValueError):
                continue
        key = (torrent_key, save_path)
        grouped[key].append(match)
        match_keys.append((match, key))

    eligible = set()
    for key, grouped_matches in grouped.items():
        matched_bytes = sum(match["matched_bytes"] for match in grouped_matches)
        torrent_size = max(match["torrent_size"] for match in grouped_matches)
        percent = matched_bytes / torrent_size * 100 if torrent_size else 0
        if percent >= threshold:
            eligible.add(key)

    return [match for match, key in match_keys if key in eligible]


def torrent_match() -> None:
    args = parse_args()
    torrent_paths_list = sorted(iter_torrent_paths(args.torrent_directory))
    matches = match_torrents(
        torrent_paths_list,
        args.search_directories,
        args.min_pieces,
        args.threads,
        path_match=args.path_match,
    )
    matches = filter_matches_by_threshold(matches, args.threshold)
    print_matches(matches)
    if args.add_to_qbittorrent:
        add_matches_to_qbittorrent(matches, args)
