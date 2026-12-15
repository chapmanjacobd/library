import functools, importlib.util, os
from pathlib import Path
from types import ModuleType

from library.database.manage import db_media, db_playlists
from library.utils import consts, printing, strings, web
from library.utils.log_utils import log


@functools.lru_cache(maxsize=1)
def gallery_dl_available() -> bool:
    """Whether gallery-dl (pip install gallery-dl) is importable.

    Callers that only *may* use gallery-dl (eg. `auto` download routing) check this
    before loading it so that a minimal install still works with yt-dlp/builtin only.
    """
    return importlib.util.find_spec("gallery_dl") is not None


@functools.lru_cache(maxsize=1)
def _load_gallery_dl() -> ModuleType:
    import gallery_dl

    gallery_dl.config.load()

    parent_directory_enabled = False
    gallery_dl.config.set(("extractor",), "parent-directory", parent_directory_enabled)
    gallery_dl.config.set(
        ("extractor",),
        "directory",
        [
            "{user[account]|username|account[username]|user[id]|account[id]|subcategory}",
            "{category}",
            "{original_title[0]|title[0]|filename[0]}",
            "{original_title[1]|title[1]|filename[1]}",
        ],
    )
    gallery_dl.config.set(
        ("extractor",),
        "filename",
        "{filename[:100]|title[:100]|original_title[:100]|id[:100]}.{extension}",
    )
    gallery_dl.config.set(("extractor",), "browser", "firefox")

    if consts.PYTEST_RUNNING:
        download_enabled = False
        gallery_dl.config.set(("extractor",), "download", download_enabled)

    is_supported.extractors = gallery_dl.extractor.extractors()
    return gallery_dl


def load_module_level_gallery_dl(args=None) -> ModuleType:
    gallery_dl = _load_gallery_dl()

    if args is not None:
        is_supported.configured = True
        download_archive = Path(args.download_archive or "~/.local/share/gallerydl.sqlite3").expanduser().resolve()
        if download_archive.exists():
            gallery_dl.config.set(("extractor",), "archive", str(download_archive))

        if hasattr(args, "prefix"):
            gallery_dl.config.set(("extractor",), "base-directory", args.prefix)

        user_agent = web.browser_headers(args).get("User-Agent")
        if user_agent:
            gallery_dl.config.set(("extractor",), "user-agent", user_agent)

    return gallery_dl


def is_supported(url) -> bool:
    if not getattr(is_supported, "configured", False):
        raise RuntimeError("gallery_backend.is_supported() requires load_module_level_gallery_dl(args) to be called first")

    return _is_supported_cached(url)


def ensure_configured(args) -> bool:
    """Lazily import and configure gallery-dl (an optional dependency).

    Returns False when gallery-dl is not installed so callers that only *may* use it
    (eg. `auto` download routing) can fall back to yt-dlp/built-in instead of failing.
    """
    if not gallery_dl_available():
        return False
    if not getattr(is_supported, "configured", False):
        load_module_level_gallery_dl(args)
    return True


# gallery-dl ships catch-all extractors that match (almost) any URL. They are never a
# useful signal: `generic` is the `generic:<url>` escape hatch, `directlink` matches any
# URL ending in a media extension (the built-in downloader handles those), and `ytdl`
# delegates literally every URL to yt-dlp. Exclude them so `is_supported` (used for
# `auto` routing and every `--safe` check) only reports real site extractors.
GALLERY_CATCH_ALL_CATEGORIES = frozenset({"generic", "directlink", "ytdl"})


@functools.lru_cache(maxsize=8192)
def _is_supported_cached(url) -> bool:
    return any(
        ie.pattern.match(url) and ie.category not in GALLERY_CATCH_ALL_CATEGORIES for ie in is_supported.extractors
    )


def parse_gdl_job_status(job_status, path, ignore_errors=False):
    errors = []

    if job_status & 1:
        errors.append("UnspecifiedError")
        log.error("gallery_dl gave an UnspecifiedError %s", path)

    if job_status & 64:  # no extractor
        errors.append("NoExtractorError")
        log.info("NoExtractorError %s", path)

    if job_status & 16 or job_status & 32:
        if job_status & 16:
            errors.append("AuthorizationError")
        if job_status & 32:
            errors.append("FilterError")
        log.info("Recoverable error(s) matched (will try again later) %s", path)

    if job_status & 4 or job_status & 8:  # HTTPError; not found / 404
        # TODO: distinguish between 429 and other errors
        # depending on extractor this can be fixed upstream
        # or by reading gallery_dl log stream
        error = "HTTPError"
        if job_status & 8:
            error = "HTTPNotFound"
        errors.append(error)
        log.debug("Unrecoverable error %s %s", strings.combine(errors), path)

    if job_status & 128 and not ignore_errors:
        raise OSError
    if job_status & 2:
        raise ValueError("gallery_dl configuration error")

    return errors


def download(args, m) -> bool:
    gallery_dl = load_module_level_gallery_dl(args)

    extensions = []
    if args.photos:
        extensions.extend(["jpg", "jpeg", "webp"])
    if args.drawings:
        extensions.extend(["png", "svg", "webp"])
    if args.gifs:
        extensions.extend(["gif", "mp4", "m4v", "webm"])

    if extensions:
        quoted_extensions = ",".join(f"'{ext}'" for ext in extensions)
        gallery_dl.config.set(("extractor",), "image-filter", f"extension in ({quoted_extensions})")

    webpath = m["path"]

    log.debug("[gallery-dl]: Downloading %s", webpath)
    try:
        job = gallery_dl.job.DownloadJob(webpath)
    except gallery_dl.exception.NoExtractorError:
        log.info("NoExtractorError %s", webpath)  # RecoverableError
        db_media.download_add(args, webpath, m, error="NoExtractorError")
        return False

    job_status = job.run()
    errors = parse_gdl_job_status(job_status, webpath, ignore_errors=args.ignore_errors)

    info = getattr(job.pathfmt, "kwdict", None)
    if info:
        info = {**m, **info}
        info["path"] = webpath

    local_path = getattr(job.pathfmt, "path", "") or None
    if local_path and args.verbose >= consts.LOG_INFO:
        print(local_path)
    db_media.download_add(
        args,
        webpath,
        info,
        local_path=local_path,
        error=strings.combine(errors),
        mark_deleted="HTTPNotFound" in errors,
    )
    return not errors or errors == ["HTTPNotFound"]


def url_job_class(gallery_dl):
    # gallery_dl is an optional (deluxe) dependency, so the Job base class
    # can only be resolved once gallery_dl has been imported
    class UrlJob(gallery_dl.job.Job):
        resolve = 1  # depth of queue resolution

        def __init__(self, url, parent=None, resolve=None):
            super().__init__(url, parent)
            self.results = []
            self.visited = set()
            if resolve is not None:
                self.resolve = resolve

            if self.resolve > 0:
                self.handle_queue = self.handle_queue_resolve

        def handle_url(self, url, kwdict):
            self.results.append((url, kwdict, self))

        def handle_queue(self, url, kwdict):
            # unresolved queue entry
            self.results.append((url, kwdict, self))

        def handle_queue_resolve(self, url, kwdict):
            if url in self.visited:
                return
            self.visited.add(url)

            cls = kwdict.get("_extractor")
            if cls:
                extr = cls.from_url(url)
            else:
                extr = self.extractor.find(url)

            if not extr:
                self.results.append((url, kwdict, self))
                return

            job = self.__class__(extr, self, self.resolve - 1)
            job.results = self.results  # shared accumulator
            job.visited = self.visited  # shared visited set
            self.status |= job.run()

    return UrlJob


def get_playlist_metadata(args, playlist_path):
    gallery_dl = load_module_level_gallery_dl(args)

    added_media_count = 0
    job = url_job_class(gallery_dl)(playlist_path)
    job.run()

    is_playlist = len(job.results) > 1

    for webpath, info_data, result_job in job.results:
        errors = parse_gdl_job_status(result_job.status, webpath, ignore_errors=args.ignore_errors)
        extractor_key = "gdl_" + result_job.extractor.category

        if not info_data:
            log.error("No info returned from image extractor %s", extractor_key)
            message = f"No info returned from image extractor {extractor_key}"
            raise RuntimeError(message)

        assert webpath
        info_data["extractor_key"] = extractor_key

        log.debug("webpath == playlist_path" if webpath == playlist_path else "webpath != playlist_path")

        playlists_id = None
        if is_playlist:
            playlists_id = db_playlists.add(args, playlist_path, info_data)
        else:
            log.warning("Importing playlist-less media %s", playlist_path)

        if db_media.exists(args, webpath):
            log.warning("Media already exists")

        info = {**info_data, "playlists_id": playlists_id, "webpath": webpath}
        db_media.playlist_media_add(
            args,
            playlist_path,
            info,
            error=strings.combine(errors),
            unrecoverable_error="HTTPNotFound" in errors,
        )

        added_media_count += 1
        if added_media_count > 1:
            printing.print_overwrite(f"[{playlist_path}] Added {added_media_count} media")

    if added_media_count > 1:
        printing.print_overwrite_end()

    if added_media_count == 0:
        from rich import inspect

        with open(os.devnull, "w", encoding="utf-8") as output:
            job = gallery_dl.job.DataJob(playlist_path, file=output, ensure_ascii=False)
            job.run()
        inspect(job.data)
        raise RuntimeError("No data found")

    return added_media_count
