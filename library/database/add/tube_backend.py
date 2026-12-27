import functools
import json, re, subprocess
from copy import deepcopy
from pathlib import Path
from subprocess import CalledProcessError
from types import ModuleType
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from library.database.add import subtitle
from library.data.yt_dlp_errors import (
    environment_errors,
    yt_filtered,
    yt_meaningless_errors,
    yt_recoverable_errors,
    yt_unrecoverable_errors,
)
from library.database.manage import db_media, db_playlists
from library.file import media_check
from library.utils import consts, db_utils, iterables, objects, path_utils, printing, shell_utils, sql_utils, strings, web
from library.utils.consts import DBType, DLStatus, VideoArchiveError
from library.utils.log_utils import Timer, log
from library.utils.processes import FFProbe

MAX_CORRUPTION_SCORE = 7
YOUTUBE_MUSIC_REDIRECT = re.compile(r"YouTube Music is not directly supported\. Redirecting to (https?://\S+)")

yt_archive = set()


@functools.cache
def load_module_level_yt_dlp() -> ModuleType:
    import yt_dlp

    return yt_dlp


ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{10}[AEIMQUYcgkosw048]$")
PATTERNS = [
    re.compile(
        r"(?:https?://)?(?:\w+\.)?youtube\.com/watch/?\?v=([A-Za-z0-9_-]{10}[AEIMQUYcgkosw048])(?:[\/&].*)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:https?://)?(?:\w+\.)?youtube.com/(?:v|embed|shorts|video)/([A-Za-z0-9_-]{10}[AEIMQUYcgkosw048])(?:[\/&].*)?",
        re.IGNORECASE,
    ),
    re.compile(r"(?:https?://)?youtu.be/([A-Za-z0-9_-]{10}[AEIMQUYcgkosw048])(?:\?.*)?", re.IGNORECASE),
]


def coerce_to_yt_id(s):
    if not s:
        return None

    if re.match(ID_PATTERN, s):
        return s

    for pattern in PATTERNS:
        vid = re.sub(pattern, lambda match: match.group(1), s)
        if re.match(ID_PATTERN, vid):
            return vid

    return None


def _is_youtube_url(url: str) -> bool:
    candidate = url if "://" in url else f"https://{url}"
    try:
        host = urlsplit(candidate).hostname or ""
    except ValueError:
        return False
    return host in {"youtu.be", "youtube.com"} or host.endswith(".youtube.com")


def _with_youtube_approximate_dates(ydl_opts: dict) -> dict:
    opts = dict(ydl_opts)
    extractor_args = {
        ie_key: dict(ie_opts or {})
        for ie_key, ie_opts in (ydl_opts.get("extractor_args") or {}).items()
    }
    youtubetab_args = extractor_args.setdefault("youtubetab", {})
    youtubetab_args.setdefault("approximate_date", [""])
    opts["extractor_args"] = extractor_args
    return opts


def _youtube_approximate_dates_enabled(ydl_opts: dict) -> bool:
    youtubetab_args = (ydl_opts.get("extractor_args") or {}).get("youtubetab") or {}
    return bool(youtubetab_args.get("approximate_date"))


def tube_opts(args, func_opts=None, playlist_opts: str | None = None) -> dict:
    if playlist_opts is None or playlist_opts == "":
        playlist_opts = "{}"
    if func_opts is None:
        func_opts = {}
    cli_opts = {}
    if hasattr(args, "extractor_config"):
        cli_opts = args.extractor_config

    default_opts = {
        "ignoreerrors": False,
        "no_warnings": False,
        "quiet": True,
        "noprogress": True,
        "skip_download": True,
        "lazy_playlist": True,
        "noplaylist": False,
        "extract_flat": True,
        "dynamic_mpd": False,
        "no_check_certificate": True,
        "skip_playlist_after_errors": 21,
        "clean_infojson": False,
        "playlistend": consts.DEFAULT_PLAYLIST_LIMIT,
        "compat_opts": ["no-live-chat"],
    }

    all_opts = {
        **default_opts,
        **func_opts,
        "cookiesfrombrowser": getattr(args, "cookies_from_browser", None),
        **json.loads(playlist_opts),
        **cli_opts,
    }
    request_headers = web.browser_headers(args)
    if request_headers:
        all_opts["http_headers"] = {
            **request_headers,
            **all_opts.get("http_headers", {}),
        }

    if args.verbose == 0 and not consts.PYTEST_RUNNING:
        all_opts.update(ignoreerrors="only_download")
    if args.verbose >= consts.LOG_DEBUG:
        all_opts.update(ignoreerrors=False, quiet=False)
    if args.ignore_errors:
        all_opts.update(ignoreerrors=True)

    log.debug(objects.dict_filter_bool(all_opts))

    return all_opts


def is_supported(url) -> bool:  # thank you @dbr
    if consts.REGEX_V_REDD_IT.match(url):
        return True

    if getattr(is_supported, "yt_ies", None) is None:
        yt_dlp = load_module_level_yt_dlp()
        is_supported.yt_ies = yt_dlp.extractor.gen_extractors()

    return _is_supported_cached(url)


@functools.lru_cache(maxsize=8192)
def _is_supported_cached(url) -> bool:
    return any(ie.suitable(url) and ie.IE_NAME != "generic" for ie in is_supported.yt_ies)


class _PlaylistState:
    def __init__(self):
        self.playlists_of_playlists = set()
        self.added_media_count = 0


_playlist_state = _PlaylistState()


def _archive_postprocessor(yt_dlp, args, playlist_path, ydl_opts, playlist_root, retrieved_paths, t, state):
    approximate_upload_time = _youtube_approximate_dates_enabled(ydl_opts)

    class ExistingPlaylistVideoReached(yt_dlp.DownloadCancelled):
        pass

    class AddToArchivePP(yt_dlp.postprocessor.PostProcessor):
        def run(self, info) -> tuple[list, dict]:  # pylint: disable=arguments-renamed
            if info:
                webpath = iterables.safe_unpack(info.get("webpage_url"), info.get("url"), info.get("original_url"))
                extractor_key = "ydl_" + (
                    iterables.safe_unpack(info.get("ie_key"), info.get("extractor_key"), info.get("extractor")) or ""
                )

                if webpath != playlist_path and info.get("webpage_url_basename") == "playlist":
                    if playlist_root:
                        if not info.get("playlist_id") or webpath == playlist_path:
                            log.warning("Importing playlist-less media %s", playlist_path)
                        db_playlists.add(args, playlist_path, info, extractor_key=extractor_key)
                        log.debug("playlists.add %s", t.elapsed())

                    if args.ignore_errors:
                        if webpath in state.playlists_of_playlists and not playlist_root:
                            raise ExistingPlaylistVideoReached
                    elif webpath in state.playlists_of_playlists:
                        raise ExistingPlaylistVideoReached

                    get_playlist_metadata(
                        args,
                        webpath,
                        ydl_opts,
                        playlist_root=False,
                        retrieved_paths=retrieved_paths,
                        _state=state,
                    )
                    log.debug("get_playlist_metadata %s", t.elapsed())
                    state.playlists_of_playlists.add(webpath)
                    return [], info

                entry = objects.dumbcopy(info)
                if entry:
                    if db_playlists.media_exists(args, webpath, playlist_path) and not args.ignore_errors:
                        raise ExistingPlaylistVideoReached

                    if not info.get("playlist_id") or webpath == playlist_path:
                        log.warning("Importing playlist-less media %s", playlist_path)
                    else:
                        entry["playlists_id"] = db_playlists.add(args, playlist_path, info, extractor_key=extractor_key)
                        log.debug("playlists.add2 %s", t.elapsed())

                    db_media.playlist_media_add(
                        args,
                        webpath,
                        entry,
                        approximate_time_uploaded=approximate_upload_time,
                    )
                    log.debug("media.playlist_media_add %s", t.elapsed())

                    state.added_media_count += 1
                    if state.added_media_count > 1:
                        printing.print_overwrite(f"[{playlist_path}] Added {state.added_media_count} media")

            return [], info

    return AddToArchivePP, ExistingPlaylistVideoReached


def _extract_playlist_info(ydl, yt_dlp, args, playlist_path, count_before_extract, error_type, t, state):
    try:
        playlist = ydl.extract_info(playlist_path, download=False, process=True)
        log.debug("ydl.extract_info done %s", t.elapsed())
    except yt_dlp.DownloadError:
        if args.safe:
            log.error("DownloadError skipping %s", playlist_path)
        else:
            log.warning(
                "Could not scrape playlist metadata successfully (will try again [in a few days] during tubeupdate)"
            )
            db_playlists.save_undownloadable(args, playlist_path)
        return False
    except error_type:
        if state.added_media_count > count_before_extract:
            printing.print_overwrite_end()
        db_playlists.log_problem(args, playlist_path)
    else:
        if state.added_media_count > count_before_extract:
            printing.print_overwrite_end()
        if not playlist:
            if args.safe:
                log.error("DownloadError skipping %s", playlist_path)
            else:
                log.warning(
                    "Could not scrape playlist metadata successfully (will try again [in a few days] during tubeupdate)"
                )
                db_playlists.save_undownloadable(args, playlist_path)
    return True


def _update_playlist_frequency(args, playlist_path, count_before_extract, state):
    if args.action != consts.SC.tube_update:
        return
    if state.added_media_count > count_before_extract:
        db_playlists.update_more_frequently(args, playlist_path)
    else:
        db_playlists.update_less_frequently(args, playlist_path)


def _youtube_collection_url(base_url, link):
    if not isinstance(link, str) or not link.startswith(("/", "http://", "https://")):
        return None
    try:
        url = urlsplit(urljoin(base_url, link))
    except ValueError:
        return None
    if url.scheme not in ("http", "https") or url.netloc not in (
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
    ):
        return None

    channel = re.fullmatch(r"/channel/([A-Za-z0-9_-]+)(?:/[^/]*)?/?", url.path)
    if channel:
        return f"https://www.youtube.com/channel/{channel.group(1)}"
    if url.path.rstrip("/") == "/playlist":
        playlist_id = parse_qs(url.query).get("list", [""])[0]
        if re.fullmatch(r"[A-Za-z0-9_-]+", playlist_id):
            return "https://www.youtube.com/playlist?" + urlencode({"list": playlist_id})
    return None


def _youtube_music_path(url):
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.netloc != "music.youtube.com":
        return None
    return parsed.path.rstrip("/")


def _is_youtube_music_discography(url) -> bool:
    path = _youtube_music_path(url)
    return bool(path and re.fullmatch(r"/browse/MPAD[A-Za-z0-9_-]+", path))


def _is_youtube_music_channel(url) -> bool:
    path = _youtube_music_path(url)
    return bool(path and re.fullmatch(r"/(?:@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)", path))


def _iter_json(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _iter_json(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_json(child)


def _youtube_music_page_type(endpoint) -> str | None:
    if not isinstance(endpoint, dict):
        return None
    supported_configs = endpoint.get("browseEndpointContextSupportedConfigs", {})
    music_config = supported_configs.get("browseEndpointContextMusicConfig", {})
    return music_config.get("pageType")


def _youtube_music_page_data(ydl, yt_dlp, url):
    # yt-dlp can extract albums and playlists, but not artist/discography index pages.
    # Read the innertube browse data directly to find the collections they list.
    try:
        extractor = ydl.get_info_extractor("YoutubeTab")
        item_id = extractor._match_id(url)  # ruff: ignore[private-member-access]
        return extractor._extract_tab_endpoint(  # ruff: ignore[private-member-access]
            url, item_id, default_client="web_music"
        )
    except (yt_dlp.utils.ExtractorError, yt_dlp.networking.exceptions.RequestError, OSError, ValueError) as exc:
        log.warning("Could not discover YouTube Music links from %s: %s", url, exc)
        return None


def _youtube_playlist_id_pattern(ydl):
    extractor = ydl.get_info_extractor("YoutubeTab")
    return re.compile(rf"^(?:{extractor._PLAYLIST_ID_RE})$")  # ruff: ignore[private-member-access]


def _youtube_music_playlist_id(value, playlist_id_pattern):
    for node in _iter_json(value):
        play_endpoint = node.get("playNavigationEndpoint")
        if not isinstance(play_endpoint, dict):
            continue
        playlist_id = play_endpoint.get("watchPlaylistEndpoint", {}).get("playlistId")
        if isinstance(playlist_id, str) and playlist_id_pattern.fullmatch(playlist_id):
            return playlist_id
    return None


def _youtube_music_album_urls(ydl, data):
    playlist_id_pattern = _youtube_playlist_id_pattern(ydl)
    urls = []
    for node in _iter_json(data):
        renderer = node.get("musicTwoRowItemRenderer") or node.get("musicResponsiveListItemRenderer")
        if not isinstance(renderer, dict):
            continue

        album_id = None
        for child in _iter_json(renderer):
            endpoint = child.get("browseEndpoint")
            if _youtube_music_page_type(endpoint) == "MUSIC_PAGE_TYPE_ALBUM":
                album_id = endpoint.get("browseId")
                break
        if not isinstance(album_id, str) or not album_id.startswith("MPREb_"):
            continue

        playlist_id = _youtube_music_playlist_id(renderer, playlist_id_pattern)
        urls.append(
            f"https://music.youtube.com/playlist?list={playlist_id}"
            if playlist_id
            else f"https://music.youtube.com/browse/{album_id}"
        )
    return list(iterables.ordered_set(urls))


def _youtube_music_discography_url(data):
    for node in _iter_json(data):
        endpoint = node.get("browseEndpoint")
        browse_id = endpoint.get("browseId") if isinstance(endpoint, dict) else None
        if (
            isinstance(browse_id, str)
            and browse_id.startswith("MPAD")
            and _youtube_music_page_type(endpoint) == "MUSIC_PAGE_TYPE_ARTIST_DISCOGRAPHY"
        ):
            return f"https://music.youtube.com/browse/{browse_id}"
    return None


def _youtube_music_channel_collections(ydl, yt_dlp, url):
    if not _is_youtube_music_channel(url):
        return []
    data = _youtube_music_page_data(ydl, yt_dlp, url)
    if not data:
        return []
    discography_url = _youtube_music_discography_url(data)
    if discography_url:
        return [discography_url]
    return _youtube_music_album_urls(ydl, data)


def _youtube_music_discography_albums(ydl, yt_dlp, url):
    data = _youtube_music_page_data(ydl, yt_dlp, url)
    return _youtube_music_album_urls(ydl, data) if data else []


def _youtube_music_links(ydl, yt_dlp, redirect_url):
    from bs4 import BeautifulSoup

    try:
        redirect = urlsplit(redirect_url)
    except ValueError:
        return []
    current = _youtube_collection_url(redirect_url, redirect_url)
    if (
        redirect.scheme != "https"
        or redirect.netloc not in {"youtube.com", "www.youtube.com", "m.youtube.com"}
        or not current
        or "/channel/" not in current
    ):
        return []

    try:
        with ydl.urlopen(redirect_url) as response:
            markup = response.read().decode("utf-8", errors="replace")
    except (OSError, yt_dlp.networking.exceptions.RequestError) as excinfo:
        log.warning("Could not discover YouTube Music links from %s: %s", redirect_url, excinfo)
        return []

    links = []
    soup = BeautifulSoup(markup, "lxml")
    for tag in soup.find_all():
        links.extend(
            tag[attr] for attr in ("href", "url", "src", "data-src", "data-url", "data-original") if tag.has_attr(attr)
        )

    if "ytInitialData" in markup or "yt-initial-data" in markup:
        data = ydl.get_info_extractor("YoutubeTab").extract_yt_initial_data("channel", markup, fatal=False)
        pending = [data]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                pending.extend(value.values())
            elif isinstance(value, list):
                pending.extend(value)
            elif isinstance(value, str):
                links.append(value)

    return list(
        iterables.ordered_set(
            url for link in links if (url := _youtube_collection_url(redirect_url, link)) and url != current
        )
    )


def get_playlist_metadata(
    args, playlist_path, ydl_opts, playlist_root=True, retrieved_paths=None, _state=None
) -> list[str]:
    if retrieved_paths is None:
        retrieved_paths = set()
    if playlist_path in retrieved_paths:
        return []
    retrieved_paths.add(playlist_path)

    state = _playlist_state if _state is None else _state
    yt_dlp = load_module_level_yt_dlp()
    t = Timer()
    if _is_youtube_url(playlist_path):
        ydl_opts = _with_youtube_approximate_dates(ydl_opts)

    AddToArchivePP, ExistingPlaylistVideoReached = _archive_postprocessor(
        yt_dlp, args, playlist_path, ydl_opts, playlist_root, retrieved_paths, t, state
    )

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        if args.action == consts.SC.tube_add and _is_youtube_music_discography(playlist_path):
            return _youtube_music_discography_albums(ydl, yt_dlp, playlist_path)

        ydl.add_post_processor(AddToArchivePP(), when="pre_process")

        redirects = []
        if args.action == consts.SC.tube_add:
            report_warning = ydl.report_warning

            def capture_warning(message, *warning_args, **warning_kwargs):
                if match := YOUTUBE_MUSIC_REDIRECT.search(message):
                    redirects.append(match.group(1))
                return report_warning(message, *warning_args, **warning_kwargs)

            ydl.report_warning = capture_warning

        log.debug("yt-dlp initialized %s", t.elapsed())
        count_before_extract = state.added_media_count
        if _extract_playlist_info(
            ydl, yt_dlp, args, playlist_path, count_before_extract, ExistingPlaylistVideoReached, t, state
        ):
            _update_playlist_frequency(args, playlist_path, count_before_extract, state)

        if args.action == consts.SC.tube_add:
            channel_collections = _youtube_music_channel_collections(ydl, yt_dlp, playlist_path)
            if channel_collections:
                return channel_collections

        return [
            link
            for redirect_url in iterables.ordered_set(redirects)
            for link in _youtube_music_links(ydl, yt_dlp, redirect_url)
        ]


def yt_subs_config(args, *, retry=False):
    if getattr(args, "subs", False):
        return {"writesubtitles": True, "writeautomaticsub": True}
    elif getattr(args, "auto_subs", False):
        return {"writesubtitles": False, "writeautomaticsub": True}
    if retry:
        return {"writesubtitles": True, "writeautomaticsub": True}
    return {}


def get_extra_metadata(args, playlist_path, playlist_dl_opts=None) -> list[dict] | None:
    yt_dlp = load_module_level_yt_dlp()
    playlist_id = db_playlists.get_id(args, playlist_path, playlist_dl_opts)

    tables = args.db.table_names()
    m_columns = db_utils.columns(args, "media")

    with yt_dlp.YoutubeDL(
        tube_opts(
            args,
            func_opts={
                "subtitlesformat": "srt/best",
                **yt_subs_config(args),
                "subtitleslangs": args.subtitle_languages,
                "extract_flat": False,
                "lazy_playlist": False,
                "check_formats": False,
                "skip_download": True,
                "outtmpl": {
                    "default": str(
                        Path(f"{consts.SUB_TEMP_DIR}/%(id).60B.%(ext)s"),
                    ),
                },
                "ignoreerrors": True,
            },
            playlist_opts=playlist_dl_opts,
        )
    ) as ydl:
        videos = set(
            args.db.execute(
                f"""SELECT
                    id
                    , path
                    , null as playlists_id
                FROM media
                WHERE COALESCE(time_deleted, 0)=0
                    AND path = ?
                    {'and width is null' if 'width' in m_columns else ''}
                """,
                [playlist_path],
            ).fetchall()
        )

        if "playlists" in tables:
            videos |= set(
                args.db.execute(
                    f"""SELECT
                        id
                        , path
                        , playlists_id
                    FROM media
                    WHERE COALESCE(time_deleted, 0)=0
                        AND playlists_id = ?
                        {'AND width is null' if 'width' in m_columns else ''}
                    """,
                        [playlist_id],
                ).fetchall()
            )

        current_video_count = 0
        for media_id, path, playlists_id in videos:
            entry = ydl.extract_info(path)
            if entry is None:
                continue

            chapters = getattr(entry, "chapters", [])
            chapter_count = len(chapters)
            if chapter_count > 0:
                chapters = [
                    {"media_id": media_id, "time": int(float(d["start_time"])), "text": d.get("title")}
                    for d in chapters
                    if d.get("title") and not strings.is_generic_title(d)
                ]
                if len(chapters) > 0:
                    args.db["captions"].insert_all(chapters, alter=True)

            if entry["requested_subtitles"]:
                downloaded_subtitles = [d["filepath"] for d in entry["requested_subtitles"].values()]

                captions = []
                for subtitle_path in downloaded_subtitles:
                    try:
                        file_captions = subtitle.read_sub(subtitle_path)
                    except UnicodeDecodeError:
                        log.warning(f"[{path}] Could not decode subtitle {subtitle_path}")
                    else:
                        captions.extend([{"media_id": media_id, **d} for d in file_captions])
                if len(captions) > 0:
                    args.db["captions"].insert_all(captions, alter=True)

            entry["playlists_id"] = playlists_id
            entry["chapter_count"] = chapter_count

            db_media.playlist_media_add(args, path, entry)

            current_video_count += 1
            printing.print_overwrite(f"[{playlist_path}] {current_video_count} of {len(videos)} extra metadata fetched")
        printing.print_overwrite_end()


def get_video_metadata(args, playlist_path) -> dict | None:
    yt_dlp = load_module_level_yt_dlp()

    with yt_dlp.YoutubeDL(
        tube_opts(
            args,
            func_opts={
                "skip_download": True,
                "extract_flat": True,
                "lazy_playlist": True,
                "check_formats": False,
                "ignoreerrors": False,
                "playlistend": ":1",
                "noplaylist": True,
            },
        ),
    ) as ydl:
        entry = ydl.extract_info(playlist_path, download=False)
        if entry and "entries" in entry:
            entries = entry.pop("entries")[0]
            entry = {**entry, **entries}
        return entry


def log_error(ydl_log, webpath):
    ydl_full_log = ydl_log["error"] + ydl_log["warning"] + ydl_log["info"]

    ydl_errors = []
    for log_entry in ydl_full_log:
        for line in log_entry.splitlines():
            match = yt_meaningless_errors.match(line)
            if match:
                log.debug("Removed line: '%s' | Match: '%s'", line, match.group(0))
            else:
                ydl_errors.append(line)
    ydl_errors_txt = "\n".join(ydl_errors)

    matched_error = strings.combine([line for line in ydl_errors if environment_errors.match(line)])
    if matched_error:
        log.warning("Environment error %s %s", matched_error, webpath)
        raise SystemExit(28)

    matched_error = strings.combine([line for line in ydl_errors if yt_filtered.match(line)])
    if matched_error:
        log.info("Blocked %s %s", matched_error, webpath)
        return DLStatus.BLOCKED, matched_error

    matched_error = strings.combine([line for line in ydl_errors if yt_recoverable_errors.match(line)])
    if matched_error:
        log.info("Recoverable error matched (will try again later) %s %s", matched_error, webpath)
        return DLStatus.RECOVERABLE_ERROR, matched_error

    matched_error = strings.combine([line for line in ydl_errors if yt_unrecoverable_errors.match(line)])
    if matched_error:
        log.info("Unrecoverable error matched %s %s", matched_error, webpath)
        return DLStatus.UNRECOVERABLE_ERROR, matched_error

    log.error("Unknown error. %s %s", ydl_errors_txt, webpath)
    return DLStatus.UNKNOWN_ERROR, ydl_errors_txt


class _DownloadLogger:
    def __init__(self, ydl_log):
        self.ydl_log = ydl_log

    def debug(self, msg):
        if not msg.startswith("[debug] "):
            self.info(msg)

    def info(self, msg):
        self.ydl_log["info"].append(msg)

    def warning(self, msg):
        self.ydl_log["warning"].append(msg)

    def error(self, msg):
        self.ydl_log["error"].append(msg)


def _download_output_dir(args, path):
    return str(
        Path(
            args.prefix,
            "%(extractor_key,extractor,ie_key).220B",
            "%(uploader,uploader_id,channel,channel_id,creator,artist,author,playlist_uploader,playlist_uploader_id,playlist_channel,playlist_channel_id,webpage_url_basename).220B",
            "%(album,playlist_title,playlist,playlist_id).220B",
            path,
        )
    )


# CLI defaults that are meaningless (or misleading) as YoutubeDL params, adapted
# from yt-dlp's devscripts/cli_to_api.py. devscripts only ships in the sdist, so
# it cannot be imported from the PyPI package.
# Neutralizing them also keeps user values equal to a CLI default visible in the
# diff: our own `retries: 12` would otherwise override an explicit `--retries 10`.
# `ignoreerrors` is deliberately not neutralized: it is non-None by this point, so
# patching it would mask an explicit `--abort-on-error`/`--no-ignore-errors` in the diff.
YT_CLI_ONLY_DEFAULTS = {
    "retries": 0,
    "fragment_retries": 0,
    "extract_flat": False,
    "concat_playlist": "never",
    "update_self": False,
}


def _yt_parse_options(yt_dlp, opts):
    create_parser = yt_dlp.options.create_parser

    def patched_create_parser():
        parser = create_parser()
        parser.defaults.update(YT_CLI_ONLY_DEFAULTS)
        return parser

    yt_dlp.options.create_parser = patched_create_parser
    try:
        return yt_dlp.parse_options(opts)
    finally:
        yt_dlp.options.create_parser = create_parser


@functools.cache
def _yt_cli_api_defaults(yt_dlp) -> dict:
    return _yt_parse_options(yt_dlp, []).ydl_opts


def yt_cli_to_api(yt_dlp, opts) -> dict:
    """Translate yt-dlp CLI arguments into YoutubeDL params, as the CLI would.

    Returns only the params that differ from yt-dlp's defaults.
    """
    default_opts = _yt_cli_api_defaults(yt_dlp)
    supplied_opts = _yt_parse_options(yt_dlp, opts).ydl_opts
    diff = {key: value for key, value in supplied_opts.items() if default_opts[key] != value}
    if "postprocessors" in diff:
        diff["postprocessors"] = [pp for pp in diff["postprocessors"] if pp not in default_opts["postprocessors"]]
    return diff


def _base_download_func_opts(args, ydl_log, outtmpl, *, skip_download=False):
    func_opts = {
        "extractor_args": {"youtubetab": {"skip": ["authcheck"]}, "youtube": {"skip": ["hls", "dash"]}},
        "check_formats": "selected",
        "logger": _DownloadLogger(ydl_log),
        "skip_download": skip_download,
        "postprocessors": [{"key": "FFmpegMetadata"}],
        "extract_flat": False,
        "lazy_playlist": True,
        "noplaylist": True,
        "playlist_items": "1",
        "playlist_end": None,
        "extractor_retries": 3,
        "retries": 12,
        "retry_sleep_functions": {
            "extractor": lambda n: 0.2 * n,
            "http": lambda n: 0.08 * (2**n),
            "fragment": lambda n: 0.04 * (2**n),
        },
        "outtmpl": outtmpl,
        "outtmpl_na_placeholder": "",
    }
    if args.verbose >= consts.LOG_DEBUG:
        func_opts["progress_hooks"] = [
            lambda d: log.debug(
                f"downloading {d.get('_percent_str')} {d.get('_speed_str')} {d.get('downloaded_bytes')} bytes"
            )
        ]
    return func_opts


_SUBTITLE_EXTRA_ARG_KEYS = {
    "writesubtitles",
    "writeautomaticsub",
    "allsubtitles",
    "subtitleslangs",
    "subtitlesformat",
    "convertsubtitles",
    "embedsubtitles",
    "listsubtitles",
}


def _build_download_options(args, m, yt_dlp, ydl_log, *, include_subtitles=False):
    ignoreerrors = bool(m.get("time_modified") and m.get("time_modified") > 0)
    func_opts = _base_download_func_opts(
        args,
        ydl_log,
        {
            "default": _download_output_dir(args, "%(id).220B.%(ext)s"),
            "chapter": _download_output_dir(args, "%(id).220B.%(section_number)03d.%(ext)s"),
        },
    )
    func_opts["ignoreerrors"] = ignoreerrors
    if include_subtitles and args.profile != DBType.audio:
        func_opts["subtitlesformat"] = "srt/best"
        func_opts["subtitleslangs"] = getattr(args, "subtitle_languages", None)
        func_opts |= yt_subs_config(args)
        func_opts["postprocessors"].append({"key": "FFmpegEmbedSubtitle"})

    extra_args = yt_cli_to_api(yt_dlp, getattr(args, "unk", []))
    if not include_subtitles:
        extra_args = {k: v for k, v in extra_args.items() if k not in _SUBTITLE_EXTRA_ARG_KEYS}
        if "postprocessors" in extra_args:
            extra_args["postprocessors"] = [
                pp for pp in extra_args["postprocessors"] if pp.get("key") != "FFmpegEmbedSubtitle"
            ]
    ydl_opts = tube_opts(
        args,
        func_opts=func_opts | extra_args,
        playlist_opts=m.get("extractor_config", "{}"),
    )
    return ydl_opts, extra_args


_SUBTITLE_FETCH_IGNORED_EXTRA_ARGS = {
    "outtmpl",
    "paths",
    "postprocessors",
    "skip_download",
    "ignoreerrors",
    "download_archive",
    "writesubtitles",
    "writeautomaticsub",
    "subtitleslangs",
    "subtitlesformat",
    "convertsubtitles",
    "writethumbnail",
    "write_all_thumbnails",
    "writedescription",
    "writeinfojson",
    "writeannotations",
    "writelink",
    "writeurllink",
    "keepvideo",
}


def _build_subtitle_fetch_options(args, m, yt_dlp, ydl_log, *, retry=False):
    subtitle_dir = Path(consts.SUB_TEMP_DIR)
    subtitle_dir.mkdir(parents=True, exist_ok=True)
    outtmpl = str(subtitle_dir / "%(id).60B.%(ext)s")
    func_opts = _base_download_func_opts(args, ydl_log, {"default": outtmpl}, skip_download=True)
    func_opts["ignoreerrors"] = False
    func_opts["postprocessors"] = []
    if args.profile != DBType.audio:
        func_opts["subtitlesformat"] = "srt/best"
        func_opts["subtitleslangs"] = getattr(args, "subtitle_languages", None)
        func_opts |= yt_subs_config(args, retry=retry)

    extra_args = yt_cli_to_api(yt_dlp, getattr(args, "unk", []))
    extra_args = {k: v for k, v in extra_args.items() if k not in _SUBTITLE_FETCH_IGNORED_EXTRA_ARGS}
    ydl_opts = tube_opts(
        args,
        func_opts=func_opts | extra_args,
        playlist_opts=m.get("extractor_config", "{}"),
    )
    ydl_opts["ignoreerrors"] = False
    ydl_opts["skip_download"] = True
    ydl_opts["postprocessors"] = []
    ydl_opts["outtmpl"] = {"default": outtmpl}
    ydl_opts.pop("download_archive", None)
    if args.profile != DBType.audio:
        ydl_opts["subtitlesformat"] = "srt/best"
        ydl_opts["subtitleslangs"] = getattr(args, "subtitle_languages", None)
        ydl_opts.update(yt_subs_config(args, retry=retry))
    return ydl_opts


def _set_download_filters(args, yt_dlp, ydl_opts):
    match_filters = []
    user_filter = ydl_opts.get("match_filter")
    if user_filter is not None:
        match_filters.append(user_filter)
    if not args.live:
        match_filters.append("live_status=?not_live")
    if args.small:
        if user_filter is None:
            match_filters.append("duration >? 59 & duration <? 14399")
        ydl_opts["format_sort"] = ["res:576", "channels:2"]
        ydl_opts["format"] = (
            "(bestvideo[filesize<2G]+bestaudio/best[filesize<2G]/bestvideo*+bestaudio/best)[format_id!$=-drc][dynamic_range!^=HDR]/bestvideo[filesize<2G]+bestaudio/best[filesize<2G]/bestvideo*+bestaudio/best"
        )
    if args.profile == DBType.audio:
        ydl_opts["format"] = (
            "(bestaudio[ext=opus]/bestaudio[ext=mka]/bestaudio[ext=webm]/bestaudio[ext=ogg]/bestaudio[ext=oga]/bestaudio/best)[format_id!$=-drc]/bestaudio/best"
        )
        ydl_opts["postprocessors"].append({"key": "FFmpegExtractAudio", "preferredcodec": args.extract_audio_ext})

    def blocklist_check(info, *pargs, incomplete):
        if getattr(args, "blocklist_rules", False):
            media_entry = db_media.consolidate(deepcopy(info))
            if sql_utils.is_blocked_dict_like_sql(media_entry or {}, args.blocklist_rules):
                raise yt_dlp.utils.RejectedVideoReached("Video matched library blocklist")
        if match_filters:
            ytdlp_match_filter = yt_dlp.utils.match_filter_func(" & ".join(match_filters).split(" | "))
            return ytdlp_match_filter(info, *pargs, incomplete)
        return None

    ydl_opts["match_filter"] = blocklist_check


def _configure_download_archive(args, yt_dlp, ydl_opts):
    download_archive = Path(args.download_archive or "~/.local/share/yt_archive.txt").expanduser().resolve()
    if download_archive.exists() and not consts.PYTEST_RUNNING:
        if len(yt_archive) == 0:
            with yt_dlp.utils.locked_file(str(download_archive), "r", encoding="utf-8") as archive_file:
                yt_archive.update(line.strip() for line in archive_file)
        if len(yt_archive) > 0:
            ydl_opts["download_archive"] = yt_archive
        else:
            ydl_opts["download_archive"] = str(download_archive)
    return download_archive


def _extract_download_info(args, m, yt_dlp, ydl_opts, extra_args, ydl_log):
    webpath = m["path"]
    local_path = None
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        log.debug("[yt-dlp]: Downloading %s", webpath)
        try:
            info = ydl.extract_info(webpath, download=True)
        except (
            yt_dlp.DownloadError,
            ConnectionResetError,
            FileNotFoundError,
            yt_dlp.utils.YoutubeDLError,
            yt_dlp.compat.compat_HTMLParseError,
            IndexError,
            RecursionError,
            TypeError,
            ValueError,
        ) as excinfo:
            error = consts.REGEX_ANSI_ESCAPE.sub("", str(excinfo))
            ydl_log["error"].append(error)
            info = None
            log.debug("yt-dlp %s %s", error, webpath)
        except Exception as excinfo:
            if args.ignore_errors:
                error = consts.REGEX_ANSI_ESCAPE.sub("", str(excinfo))
                ydl_log["error"].append(error)
                info = None
                log.debug("yt-dlp %s %s", error, webpath)
            else:
                log.warning(webpath)
                raise

        if info is None:
            log.debug("yt-dlp returned no info %s", webpath)
            return m, local_path, ydl

        info = {**m, **info}
        if args.profile == DBType.audio:
            info = {**info, "ext": args.extract_audio_ext}
        temp_path = ydl.prepare_filename(info)
        if "outtmpl" in extra_args:
            local_path = temp_path
        else:
            local_path = ydl.prepare_filename(
                info,
                outtmpl=_download_output_dir(
                    args,
                    "%(title).170B_%(section_number)03d_%(section_title).80B_%(view_count)3.2D_[%(id).64B].%(ext)s"
                    if "section_number" in info
                    else "%(title).170B_%(view_count)3.2D_[%(id).64B].%(ext)s",
                ),
            )
            local_path = path_utils.clean_path(local_path.encode())
            if Path(temp_path).exists():
                shell_utils.rename_move_file(temp_path, local_path)
            elif Path(local_path).exists():
                local_path = temp_path
    return info, local_path, ydl


def _check_download(args, info, local_path):
    media_check_failed = False
    if info and local_path and Path(local_path).exists():
        log.info("Downloaded to %s %s", local_path, info["path"])
        if getattr(args, "check_corrupt", False) and path_utils.ext(local_path) not in consts.SKIP_MEDIA_CHECK:
            try:
                if args.profile == DBType.audio:
                    dl_probe = FFProbe(local_path)
                    if not dl_probe.has_audio:
                        raise RuntimeError
                corruption = media_check.calculate_corruption(
                    local_path,
                    chunk_size=args.chunk_size,
                    gap=args.gap,
                    full_scan=args.full_scan,
                    full_scan_if_corrupt=args.full_scan_if_corrupt,
                    audio_scan=args.audio_scan,
                    threads=args.same_file_threads,
                )
                info["corruption"] = int(corruption * 100)
            except (RuntimeError, CalledProcessError, TimeoutError, subprocess.TimeoutExpired):
                info["corruption"] = 50
            if info["corruption"] > MAX_CORRUPTION_SCORE:
                media_check_failed = True
    return media_check_failed


def _handle_failed_download(args, m, info, local_path, media_check_failed, ydl_log):
    download_status = DLStatus.SUCCESS
    ydl_errors_txt = ""
    webpath = m["path"]
    if (info and local_path and Path(local_path).exists()) and not media_check_failed:
        return download_status, ydl_errors_txt, media_check_failed

    archives = (
        "https://web.archive.org/web/0id_/http://wayback-fakeurl.archive.org/yt/",
        "https://ghostarchive.org/varchive/",
        "https://preservetube.com/watch?v=",
    )
    if webpath.startswith(archives):
        raise VideoArchiveError
    log.debug(ydl_log)
    download_status, ydl_errors_txt = log_error(ydl_log, webpath)

    if download_status != DLStatus.BLOCKED:
        vid = coerce_to_yt_id(webpath)
        if vid:
            for prefix in archives:
                try:
                    archive_succeeded = download(args, m | {"path": prefix + vid})
                except VideoArchiveError:
                    continue
                if archive_succeeded:
                    download_status = DLStatus.SUCCESS
                    media_check_failed = False
                    break
    return download_status, ydl_errors_txt, media_check_failed


def _save_download_archive(ydl, yt_dlp, m, info, download_archive):
    if len(yt_archive) == 0 or info is None:
        return
    archive_id = ydl._make_archive_id(info)  # ruff: ignore[private-member-access]
    if archive_id is None:
        vid = coerce_to_yt_id(m["path"])
        if vid:
            archive_id = f"youtube {vid}"
        else:
            log.info("archive_id not found %s", info)
    else:
        yt_archive.add(archive_id)
        with yt_dlp.utils.locked_file(str(download_archive), "a", encoding="utf-8") as archive_file:
            archive_file.write(archive_id + "\n")


def _subtitle_source_url(m) -> str | None:
    for value in (m.get("path"), m.get("webpath")):
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            return re.sub(r"&timestamp=\d+$", "", value)
    return None


def _download_subtitles(args, m, local_path) -> tuple[bool, str | None]:
    yt_dlp = load_module_level_yt_dlp()
    ydl_log = {"error": [], "warning": [], "info": []}
    webpath = _subtitle_source_url(m)
    if not webpath:
        return False, "No source URL found for subtitle retry"

    local_path = str(Path(local_path).resolve())
    ydl_opts = _build_subtitle_fetch_options(args, m, yt_dlp, ydl_log, retry=True)
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            log.debug("[yt-dlp]: Downloading subtitles %s for %s", webpath, local_path)
            try:
                info = ydl.extract_info(webpath, download=True)
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception as excinfo:
                error = consts.REGEX_ANSI_ESCAPE.sub("", str(excinfo))
                log.warning("Subtitle download failed for %s: %s", local_path, error)
                return False, error

            if not info:
                error = "yt-dlp returned no info for subtitles"
                log.warning("Subtitle download failed for %s: %s", local_path, error)
                return False, error

            requested_subtitles = info.get("requested_subtitles") or {}
            if not requested_subtitles:
                return True, None

            for lang, sub_info in requested_subtitles.items():
                subtitle_path = sub_info.get("filepath")
                if not subtitle_path or not Path(subtitle_path).exists():
                    error = f"Subtitle file was not written for language {lang!r}"
                    log.warning("Subtitle download failed for %s: %s", local_path, error)
                    return False, error

            try:
                from yt_dlp.postprocessor.ffmpeg import FFmpegEmbedSubtitlePP

                embed_pp = FFmpegEmbedSubtitlePP(ydl)
                embedded_files, _ = embed_pp.run(
                    {
                        "ext": path_utils.ext(local_path),
                        "filepath": local_path,
                        "requested_subtitles": requested_subtitles,
                    }
                )
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception as excinfo:
                error = consts.REGEX_ANSI_ESCAPE.sub("", str(excinfo))
                log.warning("Could not embed subtitles for %s: %s", local_path, error)
                return False, error

            embedded_paths = {str(Path(path).resolve()) for path in embedded_files if path}
            for lang, sub_info in requested_subtitles.items():
                subtitle_path = Path(sub_info["filepath"])
                if str(subtitle_path.resolve()) in embedded_paths:
                    subtitle_path.unlink(missing_ok=True)
                else:
                    subtitle_ext = sub_info.get("ext") or path_utils.ext(subtitle_path)
                    sidecar_path = Path(local_path).with_name(
                        f"{Path(local_path).stem}.{lang}.{subtitle_ext}"
                    )
                    shell_utils.rename_move_file(str(subtitle_path), str(sidecar_path))

            return True, None
    finally:
        subtitle.clean_up_temp_dirs()


def _run_subtitle_phase(args, m, local_path) -> bool:
    try:
        succeeded, error = _download_subtitles(args, m, local_path)
    except Exception as excinfo:
        succeeded, error = False, str(excinfo)
        log.exception("Subtitle phase failed for %s", local_path)
    if succeeded:
        db_media.update_subtitle_state(args, local_path, succeeded=True)
        try:
            db_media.refresh_subtitle_metadata(args, local_path)
        except Exception:
            log.exception("Could not refresh subtitle metadata for %s", local_path)
    else:
        log.warning("Will retry subtitles later for %s: %s", local_path, error)
        db_media.update_subtitle_state(args, local_path, succeeded=False)
    return succeeded


def download_subtitles(args, m) -> bool:
    local_path = m.get("path")
    if not local_path or str(local_path).startswith(("http://", "https://")):
        log.info("Skipping subtitle retry without a local video path: %s", m.get("webpath") or local_path)
        return False
    if not Path(local_path).exists():
        log.info("Subtitle retry failed because the video file is missing: %s", local_path)
        db_media.update_subtitle_state(args, local_path, succeeded=False)
        return False
    if (m.get("time_downloaded") or 0) <= 0:
        log.info("Skipping subtitle retry because the video never downloaded successfully: %s", local_path)
        return False
    return _run_subtitle_phase(args, m, local_path)


def _subtitles_requested(args) -> bool:
    return (
        getattr(args, "profile", None) != DBType.audio
        and bool(getattr(args, "subs", False) or getattr(args, "auto_subs", False))
    )


def download(args, m) -> bool:
    yt_dlp = load_module_level_yt_dlp()
    ydl_log = {"error": [], "warning": [], "info": []}

    ydl_opts, extra_args = _build_download_options(args, m, yt_dlp, ydl_log)
    _set_download_filters(args, yt_dlp, ydl_opts)
    download_archive = _configure_download_archive(args, yt_dlp, ydl_opts)

    info, local_path, ydl = _extract_download_info(args, m, yt_dlp, ydl_opts, extra_args, ydl_log)
    media_check_failed = _check_download(args, info, local_path)
    download_status, ydl_errors_txt, media_check_failed = _handle_failed_download(
        args, m, info, local_path, media_check_failed, ydl_log
    )

    if media_check_failed:
        log.info("Media check failed %s", local_path)
        download_status = DLStatus.RECOVERABLE_ERROR
        ydl_errors_txt = "Media check failed\n" + ydl_errors_txt

    if download_status == DLStatus.SUCCESS and len(yt_archive) > 0 and info is not None:
        _save_download_archive(ydl, yt_dlp, m, info, download_archive)

    video_downloaded = (
        download_status == DLStatus.SUCCESS and bool(local_path) and Path(local_path).exists()
    )
    subtitles_pending = _subtitles_requested(args) and video_downloaded
    download_kwargs = {"subtitles_pending": True} if subtitles_pending else {}
    db_media.download_add(
        args,
        m["path"],
        info,
        local_path,
        error=None if download_status == DLStatus.SUCCESS else ydl_errors_txt,
        mark_deleted=download_status == DLStatus.UNRECOVERABLE_ERROR,
        **download_kwargs,
    )
    if subtitles_pending:
        _run_subtitle_phase(args, m, local_path)
    return download_status in (DLStatus.SUCCESS, DLStatus.UNRECOVERABLE_ERROR)
