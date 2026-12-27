from types import SimpleNamespace

import pytest

from library.database.add import tube_backend
from library.database.manage import db_media
from library.utils import db_utils
from library.utils.consts import DLStatus
from library.utils.objects import NoneSpace

mock_webpath = "https://test/"


def test_get_video_download_environment_error():
    ydl_log = {"error": ["No space left on device"], "warning": [], "info": []}
    with pytest.raises(SystemExit) as excinfo:
        tube_backend.log_error(ydl_log, mock_webpath)
    assert excinfo.value.code == 28


@pytest.mark.parametrize(
    ("ydl_log", "saved_error"),
    [
        (
            {
                "error": [
                    "\x1b[0;31mERROR:\x1b[0m [youtube] x: Private video. Sign in if you've been granted access to this video. Use --cookies-from-browser or --cookies for the authentication. See https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp for how to manually pass cookies. Also see https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies for tips on effectively exporting YouTube cookies",
                    "ERROR: [youtube] x: Private video. Sign in if you've been granted access to this video. Use --cookies-from-browser or --cookies for the authentication. See https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp for how to manually pass cookies. Also see https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies for tips on effectively exporting YouTube cookies",
                ],
                "warning": [],
                "info": [
                    "[youtube] Extracting URL: https://youtube.com/watch?v=x",
                    "[youtube] x: Downloading webpage",
                    "[youtube] x: Downloading tv client config",
                    "[youtube] x: Downloading player 7b9b4e02-main",
                    "[youtube] x: Downloading tv player API JSON",
                    "[youtube] x: Downloading android sdkless player API JSON",
                ],
            },
            "\x1b[0;31mERROR:\x1b[0m [youtube] x: Private video. Sign in if you've been granted access to this video. Use --cookies-from-browser or --cookies for the authentication. See https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp for how to manually pass cookies. Also see https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies for tips on effectively exporting YouTube cookies;ERROR: [youtube] x: Private video. Sign in if you've been granted access to this video. Use --cookies-from-browser or --cookies for the authentication. See https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp for how to manually pass cookies. Also see https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies for tips on effectively exporting YouTube cookies",
        ),
    ],
)
def test_log_error_ure(ydl_log, saved_error):
    assert tube_backend.log_error(ydl_log, mock_webpath) == (DLStatus.UNRECOVERABLE_ERROR, saved_error)


def test_get_video_download_re():
    error_msg = "HTTP Error 429"
    ydl_log = {"error": [], "warning": [error_msg], "info": []}
    assert tube_backend.log_error(ydl_log, mock_webpath) == (DLStatus.RECOVERABLE_ERROR, error_msg)


@pytest.mark.parametrize(
    ("ydl_log", "saved_error"),
    [
        (
            {
                "error": [],
                "warning": ["Unrelated warning"],
                "info": ["[download] x: has already been recorded in the archive"],
            },
            "[download] x: has already been recorded in the archive",
        ),
        (
            {
                "error": [
                    "improvements that will save relationships does not pass filter (live_status=?not_live & duration >? 59 & duration <? 14399), skipping .."
                ],
                "warning": [],
                "info": [],
            },
            "improvements that will save relationships does not pass filter (live_status=?not_live & duration >? 59 & duration <? 14399), skipping ..",
        ),
    ],
)
def test_log_error_download_blocked(ydl_log, saved_error):
    assert tube_backend.log_error(ydl_log, mock_webpath) == (DLStatus.BLOCKED, saved_error)


def test_get_video_download_unknown():
    ydl_log = {"error": ["Unknown error"], "warning": ["Unknown warning"], "info": []}
    assert tube_backend.log_error(ydl_log, mock_webpath) == (DLStatus.UNKNOWN_ERROR, "Unknown error\nUnknown warning")


def test_safe_mode():
    assert tube_backend.is_supported("https://youtu.be/HoY5RbzRcmo")
    assert tube_backend.is_supported("https://www.youtube.com/watch?v=l9-w69bPApk")
    assert tube_backend.is_supported("https://v.redd.it/c4jylachq3s81")
    assert tube_backend.is_supported("https://old.reddit.com/r/memes/comments/n1wk0w/its_going/")
    assert tube_backend.is_supported("www.com") is False


def test_tube_opts_uses_browser_cookies_and_headers(monkeypatch):
    monkeypatch.setattr(tube_backend.web, "browser_headers", lambda _args: {"User-Agent": "browser"})
    args = SimpleNamespace(
        cookies_from_browser="chrome",
        extractor_config={},
        ignore_errors=False,
        verbose=0,
    )

    opts = tube_backend.tube_opts(args)

    assert opts["cookiesfrombrowser"] == "chrome"
    assert opts["http_headers"]["User-Agent"] == "browser"


def test_tube_opts_does_not_globally_request_approximate_youtube_dates():
    args = SimpleNamespace(extractor_config={}, ignore_errors=False, verbose=0)

    opts = tube_backend.tube_opts(args)

    assert "extractor_args" not in opts


def test_get_playlist_metadata_requests_approximate_youtube_dates(monkeypatch):
    captured = {}

    class FakeYoutubeDL:
        def __init__(self, opts):
            captured["opts"] = opts

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        @staticmethod
        def add_post_processor(*_args, **_kwargs):
            pass

        @staticmethod
        def extract_info(*_args, **_kwargs):
            return {"id": "playlist"}

    fake_yt_dlp = SimpleNamespace(
        YoutubeDL=FakeYoutubeDL,
        DownloadCancelled=type("DownloadCancelled", (Exception,), {}),
        DownloadError=RuntimeError,
        postprocessor=SimpleNamespace(PostProcessor=object),
    )
    monkeypatch.setattr(tube_backend, "load_module_level_yt_dlp", lambda: fake_yt_dlp)
    args = SimpleNamespace(
        action=None,
        extractor_config={
            "extractor_args": {
                "youtubetab": {"skip": ["authcheck"]},
                "youtube": {"player_client": ["web"]},
            }
        },
        ignore_errors=False,
        verbose=0,
    )
    ydl_opts = tube_backend.tube_opts(args)

    tube_backend.get_playlist_metadata(args, "https://www.youtube.com/playlist?list=PL123", ydl_opts)

    assert captured["opts"]["extractor_args"] == {
        "youtubetab": {"skip": ["authcheck"], "approximate_date": [""]},
        "youtube": {"player_client": ["web"]},
    }
    assert ydl_opts["extractor_args"]["youtubetab"] == {"skip": ["authcheck"]}


def test_approximate_youtube_date_is_parsed_from_relative_text():
    yt_dlp = tube_backend.load_module_level_yt_dlp()

    with yt_dlp.YoutubeDL(
        tube_backend._with_youtube_approximate_dates({})  # ruff: ignore[private-member-access]
    ) as ydl:
        video = {"videoId": "x", "publishedTimeText": {"simpleText": "2 years ago"}}
        entry = ydl.get_info_extractor("YoutubeTab")._extract_video(video)  # ruff: ignore[private-member-access]

    assert entry["timestamp"] > 0


def _media_db_args():
    args = NoneSpace(database=":memory:", verbose=0, action="tube-add", extractor_config={})
    args.db = db_utils.connect(args)
    db_media.create(args)
    return args


def test_approximate_playlist_upload_time_preserves_existing_value():
    args = _media_db_args()
    video_path = "https://www.youtube.com/watch?v=example0001"
    db_media.playlist_media_add(
        args,
        video_path,
        {"path": video_path, "playlists_id": 1, "title": "Video", "timestamp": 1700000000},
    )

    db_media.playlist_media_add(
        args,
        video_path,
        {"path": video_path, "playlists_id": 1, "title": "Video", "timestamp": 1710000000},
        approximate_time_uploaded=True,
    )

    row = args.db.pop_dict("select * from media where path = ?", [video_path])
    assert row["time_uploaded"] == 1700000000


def test_approximate_playlist_upload_time_fills_missing_value_and_exact_replaces_it():
    args = _media_db_args()
    video_path = "https://www.youtube.com/watch?v=example0002"
    db_media.playlist_media_add(
        args,
        video_path,
        {"path": video_path, "playlists_id": 1, "title": "Video", "timestamp": 1710000000},
        approximate_time_uploaded=True,
    )
    assert args.db.pop_dict("select * from media where path = ?", [video_path])["time_uploaded"] == 1710000000

    db_media.playlist_media_add(
        args,
        video_path,
        {"path": video_path, "playlists_id": 1, "title": "Video", "timestamp": 1700000000},
    )
    assert args.db.pop_dict("select * from media where path = ?", [video_path])["time_uploaded"] == 1700000000


@pytest.mark.parametrize(
    ("cli_args", "expected"),
    [
        pytest.param([], {}, id="no-args"),
        pytest.param(["--abort-on-error"], {"ignoreerrors": False}, id="abort-on-error"),
        pytest.param(["--ignore-errors"], {"ignoreerrors": True}, id="ignore-errors"),
        pytest.param(["--retries", "10"], {"retries": 10}, id="retries-equal-to-cli-default"),
        pytest.param(["--update"], {}, id="update-is-cli-only"),
        pytest.param(
            ["--extractor-args", "youtube:player_client=web"],
            {"extractor_args": {"youtube": {"player_client": ["web"]}}},
            id="extractor-args",
        ),
    ],
)
def test_yt_cli_to_api(cli_args, expected):
    assert tube_backend.yt_cli_to_api(tube_backend.load_module_level_yt_dlp(), cli_args) == expected


def test_yt_cli_to_api_drops_playlist_concat_postprocessor():
    extra_args = tube_backend.yt_cli_to_api(tube_backend.load_module_level_yt_dlp(), ["--sponsorblock-remove", "sponsor"])

    postprocessor_keys = [pp["key"] for pp in extra_args["postprocessors"]]
    assert "SponsorBlock" in postprocessor_keys
    assert "FFmpegConcat" not in postprocessor_keys


def test_yt_cli_to_api_restores_yt_dlp_parser():
    import yt_dlp.options

    create_parser = yt_dlp.options.create_parser

    tube_backend.yt_cli_to_api(tube_backend.load_module_level_yt_dlp(), ["--retries", "3"])

    assert yt_dlp.options.create_parser is create_parser


@pytest.mark.skip("network")
def test_get_video_metadata():
    args = SimpleNamespace(verbose=0, ignore_errors=False)
    tube_backend.get_video_metadata(args, "https://www.youtube.com/watch?v=hRVgC7eE-Ow")


@pytest.mark.skip("network")
def test_get_video_metadata_playlist():
    args = SimpleNamespace(verbose=0, ignore_errors=False)
    tube_backend.get_video_metadata(
        args,
        "https://www.youtube.com/playlist?list=PLVoczRgDnXDLWV1UJ_tO70VT_ON0tuEdm",
    )
    tube_backend.get_video_metadata(args, "https://www.youtube.com/@ZeducationTyler")
