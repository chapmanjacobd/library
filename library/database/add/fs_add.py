import argparse, json, math, os, sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from functools import partial
from pathlib import Path
from shutil import which

from library import usage
from library.database.add.fs_add_metadata import extract_image_metadata_chunk, extract_metadata
from library.database.add.subtitle import clean_up_temp_dirs
from library.database.manage import db_media, db_playlists, playlists
from library.utils import (
    arg_utils,
    arggroups,
    argparse_utils,
    consts,
    db_utils,
    iterables,
    objects,
    printing,
    shell_utils,
)
from library.utils.consts import SC, DBType
from library.utils.log_utils import log

MIN_FILES_FOR_FTS = 2_000
CHUNK_ETA_START_INDEX = 2
MAX_FILES_BEFORE_OPTIMIZE = 100_000


def parse_args(action, usage):
    parser = argparse_utils.ArgumentParser(usage=usage)
    arggroups.db_profiles(parser)

    parser.add_argument("--exclude", "-E", nargs="+", action="extend", default=[])

    arggroups.media_scan(parser)
    parser.add_argument("--process", action="store_true")

    arggroups.clobber(parser)
    arggroups.process_ffmpeg(parser)

    parser.add_argument("--check-corrupt", "--check-corruption", action="store_true")
    arggroups.media_check(parser)
    parser.set_defaults(gap="10%")

    parser.add_argument(
        "--force", "-f", action="store_true", help="Mark all subpath files as deleted if no files found"
    )
    parser.add_argument("--copy")
    parser.add_argument("--move")

    arggroups.debug(parser)

    arggroups.database(parser)
    if action == SC.fs_add:
        arggroups.paths_or_stdin(parser)
    args = parser.parse_intermixed_args()
    arggroups.args_post(args, parser, create_db=action == SC.fs_add)

    args.profiles = arggroups.resolve_profiles(action, args.profiles)
    arggroups.warn_missing_profile_deps(args.profiles)

    if args.copy:
        args.copy = Path(args.copy).expanduser().resolve()
    if args.move:
        args.move = Path(args.move).expanduser().resolve()

    if hasattr(args, "paths"):
        args.paths = iterables.conform(args.paths)

    if not which("ffprobe") and (DBType.audio in args.profiles or DBType.video in args.profiles):
        log.error("ffmpeg is not installed. Install it with your package manager.")
        raise SystemExit(3)

    arggroups.process_ffmpeg_post(args)

    return args


def extract_chunk(args, media) -> None:
    is_scan_all_files = getattr(args, "scan_all_files", False)

    if objects.is_profile(args, DBType.image) and arggroups.image_profile_available():
        image_media, other_media = _split_image_media(media, is_scan_all_files)
        if image_media:
            image_media = extract_image_metadata_chunk(image_media)
            media = image_media + other_media

    if args.scan_subtitles:
        clean_up_temp_dirs()

    captions = _extract_captions(media)
    media = iterables.list_dict_filter_bool(media)
    media = [{"playlists_id": args.playlists_id, **d} for d in media]
    args.db["media"].insert_all(media, pk=["playlists_id", "path"], alter=True, replace=True)
    _insert_captions(args, captions)


def _split_image_media(media, is_scan_all_files):
    if is_scan_all_files:
        return list(media), []

    image_media, other_media = [], []
    for entry in media:
        target = image_media if entry["path"].rsplit(".", 1)[-1].lower() in consts.IMAGE_EXTENSIONS else other_media
        target.append(entry)
    return image_media, other_media


def _extract_captions(media):
    captions = []
    for d in media:
        caption = {}
        caption["path"] = d["path"]

        caption["chapters"] = d.pop("chapters", None) or []
        caption["subtitles"] = d.pop("subtitles", None) or []

        tags = d.pop("tags", None) or ""
        description = d.pop("description", None) or ""
        if description:
            tags += "\n" + description
        if tags:
            caption["caption_t0"] = {"time": 0, "text": tags}
        captions.append(caption)
    return captions


def _insert_captions(args, captions):
    for d in captions:
        media_id = args.db.pop("select id from media where path = ?", [d["path"]])
        if len(d["chapters"]) > 0:
            args.db["captions"].insert_all([{**d, "media_id": media_id} for d in d["chapters"]], alter=True)
        if len(d["subtitles"]) > 0:
            args.db["captions"].insert_all([{**d, "media_id": media_id} for d in d["subtitles"]], alter=True)
        if d.get("caption_t0"):
            args.db["captions"].insert({**d["caption_t0"], "media_id": media_id}, alter=True)


def _find_single_file(args, path):
    path = str(path)
    if db_media.exists(args, path):
        try:
            time_deleted = args.db.pop(
                """select time_deleted from media where path = ?""",
                [path],
            )
        except Exception as excinfo:
            log.debug(excinfo)
        else:
            if time_deleted > 0:
                undeleted_count = db_media.mark_media_undeleted(args, [path])
                if undeleted_count > 0:
                    print(f"[{path}] Marking as undeleted")
    return [path]


def _scan_extensions(args):
    exts = args.ext
    if not exts:
        if args.scan_all_files or DBType.filesystem in args.profiles:
            exts = None
        else:
            exts = tuple(
                arggroups.profile_extensions(
                    args.profiles, ocr=args.ocr, speech_recognition=args.speech_recognition
                )
            )
    return exts


def _find_directory_files(args, path, scanned_set):
    m_columns = db_utils.columns(args, "media")

    try:
        deleted_set = {
            d["path"]
            for d in args.db.query(
                f"""select path from media
                where 1=1
                    and time_deleted > 0
                    and path like ?
                    {'AND time_downloaded > 0' if 'time_downloaded' in m_columns else ''}
                """,
                [str(path) + os.sep + "%"],
            )
        }
    except Exception as excinfo:
        log.debug(excinfo)
    else:
        undeleted_files = list(deleted_set.intersection(scanned_set))
        undeleted_count = db_media.mark_media_undeleted(args, undeleted_files)
        if undeleted_count > 0:
            print(f"[{path}] Marking", undeleted_count, "metadata records as undeleted")

    try:
        existing_set = {
            d["path"]
            for d in args.db.query(
                f"""select path from media
                where 1=1
                    and path like ?
                    and coalesce(time_deleted, 0) = 0
                    {'AND time_downloaded > 0' if 'time_downloaded' in m_columns else ''}
                """,
                [str(path) + os.sep + "%"],
            )
        }
    except Exception as excinfo:
        log.debug(excinfo)
        new_files = list(scanned_set)
    else:
        new_files = list(scanned_set - existing_set)

        deleted_files = list(existing_set - scanned_set)
        if not scanned_set and len(deleted_files) >= len(existing_set) and not args.force:
            print(f"[{path}] Path empty or device not mounted. Rerun with -f to mark all subpaths as deleted.")
            return []  # if path not mounted or all files deleted
        deleted_count = db_media.mark_media_deleted(args, deleted_files)
        if deleted_count > 0:
            print(f"[{path}] Marking", deleted_count, "orphaned metadata records as deleted")

    new_files.sort(key=len, reverse=True)
    return new_files


def find_new_files(args, path) -> list[str]:
    if path.is_file():
        return _find_single_file(args, path)
    exts = _scan_extensions(args)
    scanned_set = shell_utils.rglob(path, exts or None, args.exclude)[0]
    return _find_directory_files(args, path, scanned_set)


def needs_process_pool(args, path: str) -> bool:
    """Text extraction is not thread-safe (textract starts its own multiprocessing pool),
    so those files are processed with a ProcessPoolExecutor. Everything else -- including
    images, whose exiftool enrichment runs in the main process (see `extract_chunk`) -- stays
    in the ThreadPoolExecutor.

    When textract is missing the text extraction is skipped entirely, so no pool is needed.
    """
    if not arggroups.text_profile_available():
        return False

    ext = path.rsplit(".", 1)[-1].lower()
    is_scan_all_files = getattr(args, "scan_all_files", False)
    if objects.is_profile(args, DBType.text) and (ext in arggroups.text_extensions(args) or is_scan_all_files):
        return True

    return False


def _get_worker_count(args):
    n_jobs = None
    if args.verbose >= consts.LOG_DEBUG:
        n_jobs = 1
    elif args.threads and args.threads != -1:
        n_jobs = args.threads
    elif getattr(args, "process", False):
        n_jobs = max(1, int(os.cpu_count() or 4) // 2)
    return n_jobs


def _prepare_playlist(args, path):
    if path.is_dir():
        info = {
            "extractor_key": "Local",
            "extractor_config": args.extractor_config,
            "time_deleted": 0,
        }
        args.playlists_id = db_playlists.add(args, str(path), info, check_subpath=True)
    else:
        args.playlists_id = 0


def _get_batch_count(args, n_jobs):
    if getattr(args, "process", False) and n_jobs:
        return n_jobs
    if DBType.video in args.profiles:
        return 500
    if DBType.audio in args.profiles:
        return 1000
    if DBType.image in args.profiles:
        return 1500
    if DBType.text in args.profiles:
        return int(os.cpu_count() or 4)
    return 15000


def _extract_large_first(args, path, new_files):
    if len(new_files) > MIN_FILES_FOR_FTS and not args.db["media"].detect_fts():
        args.playlist_path = path
        m = extract_metadata(args, new_files.pop())
        while m is None:
            m = extract_metadata(args, new_files.pop())

        extract_chunk(args, iterables.conform(m))
        db_utils.optimize(args)
        del args.playlist_path


def _process_chunks(args, path, new_files, n_jobs):
    batch_count = _get_batch_count(args, n_jobs)
    chunks_count = math.ceil(len(new_files) / batch_count)
    files_chunked = iterables.chunks(new_files, batch_count)

    start_time = consts.now()
    thread_pool = None
    process_pool = None
    try:
        for idx, chunk_paths in enumerate(files_chunked):
            percent = (idx + 1) / chunks_count * 100
            eta = printing.eta(idx + 1, chunks_count, start_time=start_time) if idx > CHUNK_ETA_START_INDEX else ""
            printing.print_overwrite(
                f"[{path}] Extracting metadata chunk {idx + 1} of {chunks_count} ({percent:3.1f}%) {eta}"
            )

            mp_args = argparse.Namespace(
                playlist_path=path, **{k: v for k, v in args.__dict__.items() if k != "db"}
            )
            thread_paths = []
            process_paths = []
            for file_path in chunk_paths:
                (process_paths if needs_process_pool(mp_args, file_path) else thread_paths).append(file_path)

            results = {}
            if thread_paths:
                if thread_pool is None:
                    thread_pool = ThreadPoolExecutor(n_jobs)
                results.update(
                    dict(zip(thread_paths, thread_pool.map(partial(extract_metadata, mp_args), thread_paths), strict=False))
                )
            if process_paths:
                if process_pool is None:
                    process_pool = ProcessPoolExecutor(n_jobs)
                results.update(
                    dict(
                        zip(
                            process_paths,
                            process_pool.map(partial(extract_metadata, mp_args), process_paths),
                            strict=False,
                        )
                    )
                )

            extract_chunk(args, iterables.conform([results.get(file_path) for file_path in chunk_paths]))
        printing.print_overwrite_end()
    finally:
        if thread_pool is not None:
            thread_pool.shutdown()
        if process_pool is not None:
            process_pool.shutdown()


def scan_path(args, path_str: str) -> int:
    path = Path(path_str).expanduser().resolve()
    if not path.exists():
        print(f"[{path}] Path does not exist")
        if args.force:
            playlists.delete_playlists(args, [str(path)])
        return 0

    n_jobs = _get_worker_count(args)
    _prepare_playlist(args, path)

    print(f"[{path}] Building file list...")
    new_files = find_new_files(args, path)
    if args.simulate:
        print(f"[{path}] Would add {len(new_files)} media files")
        return len(new_files)

    if new_files:
        print(f"[{path}] Adding {len(new_files)} new media")
        _extract_large_first(args, path, new_files)
        _process_chunks(args, path, new_files, n_jobs)

    return len(new_files)


def extractor(args, paths) -> None:
    new_files = 0
    for path in paths:
        new_files += scan_path(args, path)

    log.info("Imported %s paths", new_files)

    if not args.db["media"].detect_fts() or new_files > MAX_FILES_BEFORE_OPTIMIZE:
        db_utils.optimize(args)


def fs_add(args=None) -> None:
    if args:
        sys.argv = ["lb", *args]

    args = parse_args(SC.fs_add, usage.fs_add)

    try:
        db_playlists.create(args)
        db_media.create(args)

        extractor(args, args.paths)
    finally:
        if getattr(args, "db", None):
            args.db.close()


def fs_update(args=None) -> None:
    if args:
        sys.argv = ["lb", *args]

    args = parse_args(SC.fs_update, usage.fs_update)

    try:
        fs_playlists = list(
            args.db.query(
                f"""
                SELECT *
                FROM playlists
                WHERE extractor_key = 'Local'
                ORDER BY
                    length(path)-length(REPLACE(path, '{os.sep}', '')) desc
                    , path
                """,
            ),
        )

        for playlist in fs_playlists:
            extractor_config = json.loads(playlist.get("extractor_config") or "{}")
            args_env = arg_utils.override_config(args, extractor_config)

            extractor(args_env, [playlist["path"]])
    finally:
        if getattr(args, "db", None):
            args.db.close()
