import argparse, datetime, functools, http.cookiejar, json, os, pathlib, platform, random, re, shutil, socket, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request, warnings
import contextlib
from contextlib import suppress
from email.message import Message
from email.utils import parsedate_to_datetime
from pathlib import Path
from shutil import which
from urllib.parse import parse_qs, parse_qsl, quote, urldefrag, urlencode, urljoin, urlparse, urlunparse
from zoneinfo import ZoneInfo

import bs4, requests, urllib3
from bs4 import element
from idna import encode as puny_encode

from library.data.http_errors import (
    HTTPStatus,
    HTTPTooManyRequestsError,
    RecoverableError,
    UnrecoverableError,
    raise_for_status,
)
from library._version import __version__ as library_version
from library.utils import challenges, consts, db_utils, html_meta, iterables, limits, nums, path_utils, pd_utils, printing, processes, strings
from library.utils.log_utils import clamp_index, log
from library.utils.path_utils import path_tuple_from_url

warnings.filterwarnings("ignore", category=bs4.XMLParsedAsHTMLWarning)

HTML_MIME_TYPES = ("text/html", "text/xhtml", "application/xhtml+xml")
XML_MIME_TYPES = ("text/xml", "application/xml")
DEFAULT_USER_AGENT = f"lb/{library_version}"
INTERNET_ARCHIVE_NO_RETRIES = -1
HTTP_NOT_FOUND = 404
HTTP_PARTIAL_CONTENT = 206
SMALL_DOWNLOAD_LIMIT = 5 * 1024 * 1024
MIN_DETAILS_PATH_PARTS = 3


class _WebState:
    session = None
    cookie_jar = None
    request_headers = None
    internetarchive = None
    cdx_toolkit = None
    limiter = None


class _StateProxy:
    def __init__(self, state_name):
        self.state_name = state_name

    def __getattr__(self, name):
        return getattr(_web_state, self.state_name).__getattribute__(name)

    def __bool__(self):
        return bool(getattr(_web_state, self.state_name))


_web_state = _WebState()
_SESSION_PROXY = _StateProxy("session")
_COOKIE_JAR_PROXY = _StateProxy("cookie_jar")
_INTERNETARCHIVE_PROXY = _StateProxy("internetarchive")
_CDX_TOOLKIT_PROXY = _StateProxy("cdx_toolkit")

session = _SESSION_PROXY
cookie_jar = _COOKIE_JAR_PROXY
internetarchive = _INTERNETARCHIVE_PROXY
cdx_toolkit = _CDX_TOOLKIT_PROXY


def _configured_state(value, proxy, state_name):
    if value is proxy:
        return getattr(_web_state, state_name)
    return value


class _Retry(urllib3.util.Retry):
    def increment(self, method=None, url=None, response=None, error=None, _pool=None, _stacktrace=None):
        if isinstance(error, urllib3.exceptions.NameResolutionError):
            raise urllib3.exceptions.MaxRetryError(_pool, url, error) from error
        return super().increment(method, url, response, error, _pool, _stacktrace)


def _get_retry_adapter(args):
    import requests.adapters

    same_host_threads = getattr(args, "threads", None) or 10
    retry = _get_retry(args)

    return requests.adapters.HTTPAdapter(max_retries=retry, pool_maxsize=same_host_threads, pool_block=True)


def _get_retry(args):
    import requests.adapters

    http_retries = getattr(args, "http_retries", 8)
    http_max_redirects = getattr(args, "http_max_redirects", 4)

    return _Retry(
        total=http_retries,
        connect=http_retries,
        read=http_retries,
        status=http_retries // 2,
        other=http_retries // 3,
        redirect=http_max_redirects,
        raise_on_redirect=http_max_redirects <= 0,
        backoff_factor=3,
        backoff_jitter=2,
        backoff_max=22 * 60,
        status_forcelist=[
            104,
            413,
            429,
            500,
            502,
            503,
            504,
            522,
        ],
    )


def _get_internet_archive_session(args):
    from internetarchive.session import ArchiveSession

    retry = _get_retry(args)

    class LibraryArchiveSession(ArchiveSession):
        def mount_http_adapter(self, protocol=None, max_retries=None, status_forcelist=None, host=None):
            if isinstance(max_retries, (int, float)):
                max_retries = retry
            return super().mount_http_adapter(protocol, max_retries, status_forcelist, host)

    return LibraryArchiveSession(http_adapter_kwargs={"max_retries": retry})


def _is_internet_archive_flag(value) -> bool:
    return str(value).lower() in {"1", "true", "yes"}


def parse_cookies_from_browser(input_str):
    from yt_dlp.cookies import SUPPORTED_BROWSERS, SUPPORTED_KEYRINGS

    # lifted from yt_dlp to have a compatible interface
    container = None
    mobj = re.fullmatch(
        r"""(?x)
        (?P<name>[^+:]+)
        (?:\s*\+\s*(?P<keyring>[^:]+))?
        (?:\s*:\s*(?!:)(?P<profile>.+?))?
        (?:\s*::\s*(?P<container>.+))?
    """,
        input_str,
    )
    if mobj is None:
        msg = f"invalid cookies from browser arguments: {input_str}"
        raise ValueError(msg)
    browser_name, keyring, profile, container = mobj.group("name", "keyring", "profile", "container")
    browser_name = browser_name.lower()
    if browser_name not in SUPPORTED_BROWSERS:
        msg = (
            f'unsupported browser specified for cookies: "{browser_name}". '
            f'Supported browsers are: {", ".join(sorted(SUPPORTED_BROWSERS))}'
        )
        raise ValueError(msg)
    if keyring is not None:
        keyring = keyring.upper()
        if keyring not in SUPPORTED_KEYRINGS:
            msg = (
                f'unsupported keyring specified for cookies: "{keyring}". '
                f'Supported keyrings are: {", ".join(sorted(SUPPORTED_KEYRINGS))}'
            )
            raise ValueError(msg)
    return (browser_name, profile, keyring, container)


_BROWSER_EXECUTABLES = {
    "brave": ("brave-browser", "brave"),
    "chrome": ("google-chrome-stable", "google-chrome", "chrome"),
    "chromium": ("chromium", "chromium-browser"),
    "edge": ("microsoft-edge-stable", "microsoft-edge", "edge"),
    "firefox": ("firefox",),
    "opera": ("opera",),
    "vivaldi": ("vivaldi",),
    "whale": ("whale",),
}
_CHROMIUM_BROWSERS = {"brave", "chrome", "chromium", "edge", "opera", "vivaldi", "whale"}
FIREFOX_MACOS_UA_PLATFORM = "Macintosh; Intel Mac OS X 10.15"
CHROMIUM_MACOS_UA_PLATFORM = "Macintosh; Intel Mac OS X 10_15_7"


@functools.cache
def _browser_version(browser_name):
    for executable_name in _BROWSER_EXECUTABLES.get(browser_name, ()):
        executable = which(executable_name)
        if executable is None:
            continue
        try:
            result = subprocess.run(
                [executable, "--version"],
                capture_output=True,
                check=False,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        version_match = re.search(r"\b\d+(?:\.\d+)+\b", f"{result.stdout}\n{result.stderr}")
        if version_match:
            return version_match.group()
    return None


def _read_json_file(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as excinfo:
        log.debug("Could not read browser preferences %s: %s", path, excinfo)
        return {}
    return value if isinstance(value, dict) else {}


def _read_firefox_preferences(profile_path):
    preferences = {}
    preference_pattern = re.compile(
        r"""user_pref\(\s*"(?P<name>(?:\\.|[^"])*)"\s*,\s*(?P<value>true|false|null|"(?:\\.|[^"])*")\s*\);"""
    )
    for filename in ("prefs.js", "user.js"):
        try:
            contents = (profile_path / filename).read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        except (OSError, UnicodeDecodeError) as excinfo:
            log.debug("Could not read Firefox preferences %s: %s", profile_path / filename, excinfo)
            continue
        for match in preference_pattern.finditer(contents):
            try:
                name = json.loads(f'"{match.group("name")}"')
                value = json.loads(match.group("value"))
            except json.JSONDecodeError:
                continue
            preferences[name] = value
    return preferences


def _browser_profile_for_headers(browser_name, profile):
    if profile and any(sep in profile for sep in (os.path.sep, os.path.altsep) if sep):
        expanded_profile = os.path.expanduser(profile)
        if os.path.isdir(expanded_profile):
            return Path(expanded_profile)

    profile_root = get_browser_profile_path(browser_name, profile)
    if profile_root is None:
        return None
    profile_root = Path(profile_root)
    if browser_name in _CHROMIUM_BROWSERS:
        profile_name = profile or _chromium_last_used_profile(profile_root)
        if profile_name:
            profile_path = profile_root / profile_name
            if profile_path.is_dir():
                return profile_path
    return profile_root


def _browser_platform():
    if sys.platform == "win32":
        return "Windows"
    if sys.platform == "darwin":
        return "macOS"
    if sys.platform.startswith("linux"):
        return "Linux"
    return platform.system() or "Unknown"


def _browser_ua_platform(browser_name):
    if sys.platform == "win32":
        return "Windows NT 10.0; Win64; x64"
    if sys.platform == "darwin":
        # Browsers freeze these tokens in their UA; they are not derived from the host's
        # macOS version. Firefox uses a dotted version, Chromium uses underscores.
        return FIREFOX_MACOS_UA_PLATFORM if browser_name == "firefox" else CHROMIUM_MACOS_UA_PLATFORM
    return f"X11; Linux {platform.machine()}"


def _browser_user_agent_override(browser_name, profile_path):
    if profile_path is None:
        return None
    if browser_name == "firefox":
        preferences = _read_firefox_preferences(profile_path)
        override = preferences.get("general.useragent.override")
    elif browser_name in _CHROMIUM_BROWSERS:
        preferences = _read_json_file(profile_path / "Preferences")
        override = preferences.get("user_agent")
    else:
        override = None
    return override if isinstance(override, str) and override else None


def _browser_user_agent(browser_name, profile_path):
    override = _browser_user_agent_override(browser_name, profile_path)
    if override:
        return override
    version = _browser_version(browser_name)
    if not version:
        return None

    if browser_name == "firefox":
        return f"Mozilla/5.0 ({_browser_ua_platform(browser_name)}; rv:{version}) Gecko/20100101 Firefox/{version}"

    user_agent = f"Mozilla/5.0 ({_browser_ua_platform(browser_name)}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{version} Safari/537.36"
    browser_tokens = {
        "edge": f" Edg/{version}",
        "opera": f" OPR/{version}",
        "vivaldi": f" Vivaldi/{version}",
        "whale": f" Whale/{version}",
    }
    return user_agent + browser_tokens.get(browser_name, "")


def _mirrored_selenium_user_agent(args):
    """Return the live Selenium UA, but only when it belongs to a cookie source we are using."""
    if not (getattr(args, "cookies_from_browser", None) or getattr(args, "cookies", None)):
        return None
    return getattr(args, "selenium_user_agent", None)


def browser_headers(args):
    selenium_user_agent = _mirrored_selenium_user_agent(args)
    if selenium_user_agent:
        return {"User-Agent": selenium_user_agent}

    cookies_from_browser = getattr(args, "cookies_from_browser", None)
    if not cookies_from_browser:
        return {}

    browser_name, profile, _keyring, _container = parse_cookies_from_browser(cookies_from_browser)
    profile_path = _browser_profile_for_headers(browser_name, profile)
    headers = {}

    user_agent = _browser_user_agent(browser_name, profile_path)
    if user_agent:
        headers["User-Agent"] = user_agent

    if profile_path is not None:
        if browser_name == "firefox":
            preferences = _read_firefox_preferences(profile_path)
            accept_languages = preferences.get("intl.accept_languages")
            do_not_track = preferences.get("privacy.donottrackheader.enabled")
        elif browser_name in _CHROMIUM_BROWSERS:
            preferences = _read_json_file(profile_path / "Preferences")
            accept_languages = preferences.get("intl", {}).get("accept_languages")
            do_not_track = preferences.get("enable_do_not_track")
        else:
            accept_languages = None
            do_not_track = None

        if isinstance(accept_languages, str) and accept_languages:
            headers["Accept-Language"] = accept_languages
        if do_not_track is True:
            headers["DNT"] = "1"

    if browser_name in _CHROMIUM_BROWSERS and user_agent:
        version_match = re.search(r"(?:Chrome|Edg|OPR|Vivaldi|Whale)/(\d+)", user_agent)
        if version_match:
            major_version = version_match.group(1)
            browser_brand = {
                "chrome": "Google Chrome",
                "edge": "Microsoft Edge",
                "opera": "Opera",
                "vivaldi": "Vivaldi",
                "whale": "Whale",
            }.get(browser_name)
            brands = [f'"Chromium";v="{major_version}"', '"Not_A Brand";v="99"']
            if browser_brand:
                brands.append(f'"{browser_brand}";v="{major_version}"')
            headers.update(
                {
                    "Sec-CH-UA": ", ".join(brands),
                    "Sec-CH-UA-Mobile": "?0",
                    "Sec-CH-UA-Platform": f'"{_browser_platform()}"',
                }
            )

    return headers


def request_headers(args=None):
    """Headers for the requests session.

    Mirror the browser that produced the cookies when one is known (``--cookies-from-browser``
    or a live Selenium session); otherwise identify as ``lb`` so sites that challenge
    browser-like agents still serve the file.
    """
    if args is None:
        args = argparse.Namespace()

    headers = browser_headers(args)
    headers.setdefault("User-Agent", DEFAULT_USER_AGENT)
    return headers


def _request_headers(args=None):
    from yt_dlp.utils.networking import std_headers

    headers = dict(std_headers)
    headers.update(request_headers(args))
    return headers


def load_cookie_jar(args):
    current_cookie_jar = _configured_state(cookie_jar, _COOKIE_JAR_PROXY, "cookie_jar")

    if current_cookie_jar is None:
        cookie_file = getattr(args, "cookies", None)
        cookies_from_browser = getattr(args, "cookies_from_browser", None)

        if cookie_file or cookies_from_browser:
            from yt_dlp.cookies import load_cookies

            if cookies_from_browser:
                cookies_from_browser = parse_cookies_from_browser(cookies_from_browser)
            current_cookie_jar = load_cookies(cookie_file, cookies_from_browser, ydl=None)
            _web_state.cookie_jar = current_cookie_jar

    return current_cookie_jar


def requests_session(args=None):
    provided_args = args is not None
    if args is None:
        args = argparse.Namespace()
    current_session = _configured_state(session, _SESSION_PROXY, "session")
    current_cookie_jar = load_cookie_jar(args)

    if current_session is None:
        import requests

        max_redirects = getattr(args, "http_max_redirects", 4)

        current_session = requests.Session()
        _web_state.session = current_session
        _web_state.limiter = limits.HostLimiter(
            per_host=getattr(args, "host_concurrency", 4),
            total=getattr(args, "max_concurrency", None),
            rate=getattr(args, "requests_per_second", 0) or 0,
        )
        current_session.mount("http://", _get_retry_adapter(args))
        current_session.mount("https://", _get_retry_adapter(args))

        _web_state.request_headers = _request_headers(args)
        current_session.headers.update(_web_state.request_headers)
        std_params = {"timeout": consts.REQUESTS_TIMEOUT, "allow_redirects": max_redirects > 0}
        current_session.request = functools.partial(current_session.request, **std_params)
        current_session.get = functools.partial(current_session.get, **std_params)

        if getattr(args, "allow_insecure", False):
            from urllib3.exceptions import InsecureRequestWarning

            requests.packages.urllib3.disable_warnings(category=InsecureRequestWarning)  # type: ignore
            current_session.verify = False

        if current_cookie_jar:
            current_session.cookies = current_cookie_jar  # type: ignore
    elif provided_args and (current_request_headers := request_headers(args)):
        _web_state.request_headers = {
            **(_web_state.request_headers or _request_headers()),
            **current_request_headers,
        }
        current_session.headers.update(current_request_headers)

    return current_session


def _request_limiter() -> limits.HostLimiter:
    if _web_state.limiter is None:
        _web_state.limiter = limits.HostLimiter()
    return _web_state.limiter


@contextlib.contextmanager
def request_slot(url: str):
    with _request_limiter().slot(url):
        yield


def _handle_response(response, url, skip_404, ignore_errors, ignore_429):
    challenges.check_response(response.headers, None, url)
    code = HTTPStatus(response.status_code)
    if code.is_informational or code.is_success:
        return response
    if code == HTTPStatus.NOT_FOUND:
        if skip_404:
            log.warning("404 Not Found: %s", url)
            return None
        raise FileNotFoundError
    if code.is_redirection:
        response.raise_for_status()
    elif code.is_client_error:
        if code == HTTPStatus.TOO_MANY_REQUESTS and ignore_429:
            return response
        if code != HTTPStatus.TOO_MANY_REQUESTS and ignore_errors:
            return response
        response.raise_for_status()
    elif code.is_server_error:
        response.raise_for_status()

    log.info("Something weird is happening probably: %s", url)
    raise RuntimeError


def get(args, url, skip_404=True, ignore_errors=False, ignore_429=False, **kwargs):
    s = requests_session(args)
    try:
        try:
            with request_slot(url):
                response = s.get(url, **kwargs)
        finally:
            request_delay(args)
    except (ConnectionError, requests.exceptions.SSLError) as excinfo:
        log.error("%s %s", url, excinfo)
    except (
        requests.exceptions.Timeout,
        requests.exceptions.ChunkedEncodingError,
        requests.exceptions.ContentDecodingError,
        requests.exceptions.RequestException,
    ):
        raise
    else:
        return _handle_response(response, url, skip_404, ignore_errors, ignore_429)


class PartialContent:
    def __init__(self, url, max_size=1048576, args=None):
        self.url = url
        self.max_size = max_size
        self.args = args
        self.temp_file = None

    def __enter__(self):
        current_session = _configured_state(session, _SESSION_PROXY, "session")
        assert current_session is not None

        try:
            try:
                with (
                    processes.timeout_thread(max(consts.REQUESTS_TIMEOUT) + 5),
                    current_session.get(self.url, stream=True) as r,
                ):
                    code = r.status_code
                    if code == HTTP_NOT_FOUND:
                        log.warning("404 Not Found: %s", self.url)
                        return None
                    else:
                        r.raise_for_status()

                    self.temp_file = tempfile.NamedTemporaryFile(delete=False)

                    for chunk in r.iter_content(chunk_size=65536):
                        if self.temp_file.tell() < self.max_size:
                            self.temp_file.write(chunk)
                        else:
                            break

                self.temp_file.close()
                return self.temp_file.name
            finally:
                request_delay(self.args)
        except TimeoutError:
            return None

    def __exit__(self, exc_type, exc_value, traceback):
        if self.temp_file:
            os.unlink(self.temp_file.name)


def download_embeds(args, soup):
    for img in soup.find_all("img"):
        local_path = Path.cwd() / "images"
        local_path.mkdir(exist_ok=True)
        local_path = local_path / Path(urllib.parse.unquote(img["src"])).name

        response = get(args, img["src"])
        if response:
            Path(local_path).write_bytes(response.content)

            img["src"] = local_path.relative_to(Path.cwd())  # Update image source to point to local file


def find_date(soup):
    import dateutil.parser

    for value in html_meta.extract_dates(soup):
        try:
            return dateutil.parser.parse(value)
        except (ValueError, TypeError, OverflowError):
            pass

    for text in soup.find_all(string=True):
        try:
            date = dateutil.parser.parse(text)
            return date
        except ValueError:
            pass
    return None


def set_timestamp(headers, path):
    if "Last-Modified" in headers:
        modified_time = (
            datetime.datetime.strptime(headers["Last-Modified"], "%a, %d %b %Y %H:%M:%S GMT")
            .replace(tzinfo=ZoneInfo("GMT"))
            .astimezone()
        )
        mtime = time.mktime(modified_time.timetuple())
        atime = time.time()
        os.utime(path, (atime, mtime))


def _firefox_profile_path(profile, browser_dirs):
    profile_roots = [root for root in browser_dirs() if os.path.isfile(os.path.join(root, "profiles.ini"))]
    if not profile_roots:
        return None
    root = profile_roots[0]
    if profile:
        candidate = os.path.join(root, profile)
        if os.path.isdir(candidate):
            return candidate
    default_profile = _firefox_default_profile(root)
    if default_profile and os.path.isdir(os.path.join(root, default_profile)):
        return os.path.join(root, default_profile)
    return root


def _chromium_profile_path(browser_name, browser_settings):
    settings = browser_settings(browser_name)
    browser_dir = settings["browser_dir"]
    if not os.path.isdir(browser_dir):
        return None
    return browser_dir


def get_browser_profile_path(browser_name, profile=None):
    from yt_dlp.cookies import _firefox_browser_dirs, _get_chromium_based_browser_settings

    browser_name = browser_name.lower()
    if browser_name == "firefox":
        return _firefox_profile_path(profile, _firefox_browser_dirs)
    if browser_name in {"chrome", "chromium", "brave", "edge", "opera", "vivaldi", "whale"}:
        return _chromium_profile_path(browser_name, _get_chromium_based_browser_settings)
    return None


def _chromium_last_used_profile(browser_dir):
    state_path = Path(browser_dir) / "Local State"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        state = {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as excinfo:
        log.warning("Could not read Chromium profile state %s: %s", state_path, excinfo)
        state = {}

    profile_state = state.get("profile") if isinstance(state, dict) else None
    profile = profile_state.get("last_used") if isinstance(profile_state, dict) else None
    if isinstance(profile, str) and (Path(browser_dir) / profile).is_dir():
        return profile

    profile_dirs = sorted(
        path.name
        for path in Path(browser_dir).iterdir()
        if path.is_dir() and (path.name == "Default" or path.name.startswith("Profile "))
    )
    return profile_dirs[0] if profile_dirs else None


def _firefox_default_profile(root):
    import configparser

    def read_ini(ini_name):
        ini_path = os.path.join(root, ini_name)
        if not os.path.isfile(ini_path):
            return None
        parser = configparser.RawConfigParser()
        try:
            with open(ini_path, encoding="utf8") as f:
                parser.read_file(f)
        except (configparser.Error, OSError):
            return None
        return parser

    installs = read_ini("installs.ini")
    if installs:
        for section in installs.sections():
            if section.lower().startswith("install"):
                default = installs.get(section, "Default", fallback=None)
                if default and os.path.isdir(os.path.join(root, default)):
                    return default

    profiles = read_ini("profiles.ini")
    if not profiles:
        return None
    sections = [s for s in profiles.sections() if s.lower().startswith("profile")]
    for section in sections:
        if profiles.get(section, "Default", fallback="") == "1":
            path = profiles.get(section, "Path", fallback=None)
            if path and os.path.isdir(os.path.join(root, path)):
                return path
    return next((p for p in (profiles.get(s, "Path", fallback=None) for s in sections) if p), None)


def copy_firefox_profile_for_selenium(source_profile, selenium_profile):
    selenium_profile.mkdir(parents=True, exist_ok=True)
    source_cookies = source_profile / "cookies.sqlite"
    if source_cookies.exists():
        for suffix in ("", "-wal", "-shm"):
            src_file = source_cookies.with_suffix(source_cookies.suffix + suffix)
            if src_file.exists():
                shutil.copy2(src_file, selenium_profile / src_file.name)
    for name in ("logins.json", "key4.db", "cert9.db", "permissions.sqlite"):
        src_file = source_profile / name
        if src_file.exists():
            shutil.copy2(src_file, selenium_profile / name)


SKIP_CHROMIUM_DIRS = {"Cache", "Code Cache", "GPUCache", "Service Worker", "Service Worker/CacheStorage", "Session Storage", "Sessions", "databases", "blob_storage", "File System", "IndexedDB", "WebStorage", "GamepadMappings", "safe_browsing", "SafetyTips", "Subresource Filter", "BudgetDatabase", "CELPuzzles", "Crowd Deny", "MEIPreload", "Segmentation Platform", "TranslateRanker", "TranslateScripts", "VideoDecodeStats"}


def copy_chromium_profile_for_selenium(source_profile, selenium_profile):
    source_profile = Path(source_profile)
    selenium_profile = Path(selenium_profile)
    for item in source_profile.iterdir():
        if item.name in SKIP_CHROMIUM_DIRS or item.name in {"LOCK", "LOG", "LOG.old"} or item.name.startswith(".org.chromium."):
            continue
        if item.is_dir():
            shutil.copytree(item, selenium_profile / item.name, ignore=shutil.ignore_patterns("*.lock", "LOCK"))
        else:
            shutil.copy2(item, selenium_profile / item.name)


def _strip_chromium_window_placement(profile_path):
    """Drop the source desktop's saved window bounds from a copied profile."""
    preferences_path = Path(profile_path) / "Preferences"
    preferences = _read_json_file(preferences_path)
    browser = preferences.get("browser")
    if not isinstance(browser, dict) or browser.pop("window_placement", None) is None:
        return
    preferences_path.write_text(json.dumps(preferences), encoding="utf-8")


def _configure_selenium_profile(args):
    _profile = None
    if not args.user_data_dir and getattr(args, "cookies_from_browser", None):
        from library.utils.web import parse_cookies_from_browser

        browser_name, profile, _keyring, _container = parse_cookies_from_browser(args.cookies_from_browser)
        if getattr(args, "chrome", False) and browser_name not in _CHROMIUM_BROWSERS:
            log.debug("Ignoring %s profile because Chrome was requested", browser_name)
            return None
        if getattr(args, "firefox", False) and browser_name != "firefox":
            log.debug("Ignoring %s profile because Firefox was requested", browser_name)
            return None
        resolved = get_browser_profile_path(browser_name, profile)
        if resolved:
            args.user_data_dir = resolved
            if browser_name in {"chrome", "chromium", "brave", "edge", "opera", "vivaldi", "whale"}:
                _profile = profile or _chromium_last_used_profile(resolved)
            else:
                _profile = profile
            args.profile_directory = _profile
            log.info("Using browser profile: %s", resolved)
            if browser_name == "firefox" and not getattr(args, "chrome", False):
                args.firefox = True
            elif browser_name in {"chrome", "chromium", "brave", "edge", "opera", "vivaldi", "whale"}:
                args.chrome = True
    return _profile


SELENIUM_DISPLAY_SIZE = (1280, 720)
WAYLAND_ENV_VARS = ("WAYLAND_DISPLAY", "WAYLAND_SOCKET", "MOZ_ENABLE_WAYLAND")


def _start_selenium_display(args) -> str:
    """Start a virtual X screen for the browser.

    Returns:
        "virtual" for an isolated Xvfb screen, "headless" when requested, or "host"
        for the current desktop.

    """
    if getattr(args, "manual", False) or getattr(args, "host_display", False):
        return "host"
    if getattr(args, "headless", False):
        return "headless"
    if not sys.platform.startswith("linux"):
        log.debug("Virtual screens are only supported on Linux; using the current desktop")
        return "host"

    try:
        from pyvirtualdisplay.display import Display

        display = Display(visible=False, size=SELENIUM_DISPLAY_SIZE)
        display.start()
    except Exception as excinfo:  # pyvirtualdisplay raises several exception types
        log.warning("Could not start a virtual screen; using the current desktop: %s", excinfo)
        return "host"

    # Browsers prefer Wayland when WAYLAND_DISPLAY is inherited, which puts the
    # window back on the user's desktop even though DISPLAY points at Xvfb.
    args.driver_display = display
    args.driver_display_env = {key: os.environ.pop(key, None) for key in WAYLAND_ENV_VARS}
    return "virtual"


def _stop_selenium_display(args) -> None:
    display_env = getattr(args, "driver_display_env", None)
    if display_env is not None:
        for key, value in display_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        args.driver_display_env = None

    display = getattr(args, "driver_display", None)
    if display is not None:
        with suppress(Exception):
            display.stop()
        args.driver_display = None


def _load_firefox_driver(args, webdriver, display_mode):
    from selenium.webdriver.firefox.options import Options
    from selenium.webdriver.firefox.service import Service

    service = Service(log_path=tempfile.mktemp(".geckodriver.log"))
    options = Options()
    using_real_profile = bool(args.user_data_dir)
    if using_real_profile:
        real_profile = Path(args.user_data_dir)
        selenium_profile = Path(tempfile.mkdtemp(prefix="ff_selenium_")) / "profile"
        copy_firefox_profile_for_selenium(real_profile, selenium_profile)
        args.selenium_profile_dir = selenium_profile
        args.user_data_dir = str(selenium_profile)
        log.info("Selenium profile: %s (cookies from %s)", selenium_profile, real_profile)

    if args.user_data_dir:
        options.add_argument("--profile")
        options.add_argument(args.user_data_dir)

    options.set_preference("media.volume_scale", "0.0")
    if display_mode == "headless":
        options.add_argument("--headless")

    args.driver = webdriver.Firefox(service=service, options=options)
    if using_real_profile:
        return

    addons = [Path("~/.local/lib/ublock_origin.xpi").expanduser().resolve()]
    if getattr(args, "auto_pager", False):
        addons.append(Path("~/.local/lib/weautopagerize.xpi").expanduser().resolve())
    for addon_path in addons:
        try:
            args.driver.install_addon(str(addon_path))
        except Exception:
            if args.verbose > 0:
                log.warning("Could not install firefox addon. Missing file %s", addon_path)
            else:
                log.exception("Could not install firefox addon. Missing file %s", addon_path)
    if getattr(args, "auto_pager", False):
        time.sleep(60)


def _configure_chrome_profile(args, profile):
    using_real_profile = bool(args.user_data_dir)
    profile_name = profile or "Default"
    if using_real_profile:
        real_profile = Path(args.user_data_dir)
        real_profile_dir = real_profile / profile_name
        selenium_profile = Path(tempfile.mkdtemp(prefix="chrome_selenium_"))
        copy_chromium_profile_for_selenium(real_profile_dir, selenium_profile / profile_name)
        source_file = real_profile / "Local State"
        if source_file.exists():
            shutil.copy2(source_file, selenium_profile / "Local State")
        args.selenium_profile_dir = selenium_profile
        args.user_data_dir = str(selenium_profile)
        log.info("Selenium profile: %s (cookies from %s)", selenium_profile, real_profile_dir)
    return using_real_profile, profile_name


def _install_chrome_addons(args, options):
    addons = [Path("~/.local/lib/ublock_origin.crx").expanduser().resolve()]
    if getattr(args, "auto_pager", False):
        addons.append(Path("~/.local/lib/autopager.crx").expanduser().resolve())
    for addon_path in addons:
        try:
            options.add_extension(str(addon_path))
        except Exception:
            if args.verbose > 0:
                log.warning("Could not install chrome extension. Missing file %s", addon_path)
            else:
                log.exception("Could not install chrome extension. Missing file %s", addon_path)


def _emulate_chrome_headless_screen(driver) -> None:
    width, height = SELENIUM_DISPLAY_SIZE
    try:
        driver.execute_cdp_cmd(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": width,
                "height": height,
                "deviceScaleFactor": 1,
                "mobile": False,
                "screenWidth": width,
                "screenHeight": height,
            },
        )
        window = driver.execute_cdp_cmd("Browser.getWindowForTarget", {})
        driver.execute_cdp_cmd(
            "Browser.setWindowBounds",
            {"windowId": window["windowId"], "bounds": {"width": width, "height": height}},
        )
    except Exception as excinfo:
        log.debug("Could not emulate the headless Chrome screen: %s", excinfo)


def _hide_chrome_headless_user_agent(driver) -> None:
    """Strip Chrome's HeadlessChrome UA token when it could not be set at launch."""
    try:
        user_agent = driver.execute_script("return navigator.userAgent")
        if not isinstance(user_agent, str) or "HeadlessChrome/" not in user_agent:
            return
        driver.execute_cdp_cmd(
            "Network.setUserAgentOverride",
            {"userAgent": user_agent.replace("HeadlessChrome/", "Chrome/")},
        )
    except Exception as excinfo:
        log.debug("Could not hide the headless Chrome User-Agent: %s", excinfo)


def _load_chrome_driver(args, webdriver, display_mode, profile):
    from selenium.webdriver.chrome.options import Options

    options = Options()
    using_real_profile, profile_name = _configure_chrome_profile(args, profile)
    if display_mode == "headless" and using_real_profile:
        _strip_chromium_window_placement(Path(args.user_data_dir) / profile_name)

    if args.user_data_dir:
        options.add_argument(f"--user-data-dir={args.user_data_dir}")
        if using_real_profile:
            options.add_argument(f"--profile-directory={profile_name}")
        elif profile:
            options.add_argument(f"--profile-directory={profile}")
    else:
        options.add_experimental_option(
            "prefs",
            {
                "credentials_enable_service": False,
                "profile.password_manager_enabled": False,
                "profile.default_content_setting_values.notifications": 2,
            },
        )
    options.add_argument("--disable-notifications")
    options.add_argument("--mute-audio")
    if display_mode == "headless":
        options.add_argument("--headless=new")
        profile_path = Path(args.user_data_dir) / profile_name if using_real_profile else None
        user_agent = _browser_user_agent("chrome", profile_path)
        if user_agent:
            options.add_argument(f"--user-agent={user_agent}")
    elif display_mode == "virtual":
        options.add_argument("--ozone-platform=x11")

    if not using_real_profile:
        _install_chrome_addons(args, options)

    args.driver = webdriver.Chrome(options=options)
    if display_mode == "headless":
        # A real navigation resets the initial window bounds, so settle on a blank
        # page before applying the emulated screen size.
        args.driver.get("about:blank")
        _emulate_chrome_headless_screen(args.driver)
        _hide_chrome_headless_user_agent(args.driver)


def _sync_selenium_user_agent(args):
    """Use the live browser's exact User-Agent for the requests session and backends.

    A browser built from a profile can report a different UA than the version string we
    reconstruct from the executable (ESR builds, platform overrides, snap/flatpak wrappers).
    Cookies issued by bot challenges can be bound to that exact UA, so prefer the driver's.
    """
    driver = getattr(args, "driver", None)
    if driver is None:
        return

    try:
        user_agent = driver.execute_script("return navigator.userAgent")
    except Exception as excinfo:
        log.debug("Could not read Selenium User-Agent: %s", excinfo)
        return
    if not isinstance(user_agent, str) or not user_agent:
        return
    if not (getattr(args, "cookies_from_browser", None) or getattr(args, "cookies", None)):
        return

    args.selenium_user_agent = user_agent

    current_session = _configured_state(session, _SESSION_PROXY, "session")
    if current_session is not None:
        current_session.headers["User-Agent"] = user_agent
        for header in list(current_session.headers):
            if header.startswith("Sec-CH-UA"):
                del current_session.headers[header]

    if _web_state.request_headers:
        _web_state.request_headers["User-Agent"] = user_agent
        for header in list(_web_state.request_headers):
            if header.startswith("Sec-CH-UA"):
                del _web_state.request_headers[header]


def load_selenium(args, wire=False):
    if getattr(args, "driver", False):
        return

    profile = _configure_selenium_profile(args)
    if wire:
        import logging

        from seleniumwire import webdriver

        log_levels = [logging.ERROR, logging.ERROR, logging.WARNING, logging.INFO, logging.DEBUG]
        for logger_name in logging.root.manager.loggerDict.keys():
            if logger_name.startswith("selenium"):
                logging.getLogger(logger_name).setLevel(clamp_index(log_levels, args.verbose - 1))

    else:
        from selenium import webdriver

    display_mode = _start_selenium_display(args)
    if (which("firefox") or getattr(args, "firefox", False)) and not getattr(args, "chrome", False):
        _load_firefox_driver(args, webdriver, display_mode)
    else:
        _load_chrome_driver(args, webdriver, display_mode, profile)
    _sync_selenium_user_agent(args)


def quit_selenium(args):
    args.driver.quit()
    _selenium_dir = getattr(args, "selenium_profile_dir", None)
    if _selenium_dir:
        shutil.rmtree(_selenium_dir, ignore_errors=True)
    _stop_selenium_display(args)


DEFAULT_REQUEST_DELAY = 0.05
DEFAULT_REQUEST_DELAY_MAX_OFFSET = 0.5


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def request_delay(args) -> None:
    raw_delay = getattr(args, "request_delay", None)
    if raw_delay is None:
        return

    delay = raw_delay
    max_delay = getattr(args, "request_delay_max", None)
    if max_delay is None:
        if delay <= 0:
            return
        max_delay = delay + DEFAULT_REQUEST_DELAY_MAX_OFFSET
    if max_delay > delay:
        delay = random.uniform(delay, max_delay)
    if delay > 0:
        log.debug("Sleeping %s seconds ...", delay)
        _sleep(delay)


def filename_from_content_disposition(response):
    content_disposition = response.headers.get("Content-Disposition", "")
    if not content_disposition:
        return None

    # Handle filename* (RFC 5987)
    filename_star_match = re.search(r"filename\*=UTF-8\\?'\\?'([^;]+)", content_disposition, re.IGNORECASE)
    if filename_star_match:
        with suppress(Exception):
            return urllib.parse.unquote(filename_star_match.group(1))

    # Handle filename (RFC 2183)
    if "filename=" in content_disposition.lower():
        msg = Message()
        msg["content-disposition"] = content_disposition
        filename = msg.get_filename()
        if filename:
            return filename

    return None


def url_to_local_path(url, response=None, output_prefix=None):
    dir_path, filename = path_tuple_from_url(url)

    if response:
        filename_from_site = filename_from_content_disposition(response)
        if filename_from_site:
            if url.endswith("/"):
                filename = path_utils.safe_join(filename, filename_from_site)
            else:
                filename = filename_from_site

    if not filename:
        content_type = ""
        if response:
            content_type = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()

        if not content_type or content_type in HTML_MIME_TYPES:
            filename = "index.html"
        elif content_type in XML_MIME_TYPES or content_type.endswith("+xml"):
            filename = "index.xml"

    output_path = filename
    if dir_path:
        output_path = path_utils.safe_join(dir_path, filename)

    output_path = path_utils.clean_path(output_path.encode())

    if output_prefix:
        output_path = path_utils.safe_join(output_prefix, output_path)

    return output_path


def ensure_download_parent(path: Path) -> None:
    parent = path.parent
    while not parent.exists():
        if parent == parent.parent:
            return
        parent = parent.parent

    if parent.is_dir():
        path.parent.mkdir(parents=True, exist_ok=True)
        return
    if not parent.is_file():
        raise NotADirectoryError(parent)

    legacy_path = parent.with_name(f"{parent.name}.library-file")
    suffix = 1
    while legacy_path.exists():
        legacy_path = parent.with_name(f"{parent.name}.library-file.{suffix}")
        suffix += 1

    parent.rename(legacy_path)
    parent.mkdir()
    legacy_path.rename(parent / "index.html")
    path.parent.mkdir(parents=True, exist_ok=True)
    log.warning("Moved existing file %s to %s to create a download directory", legacy_path, parent)


class IncompleteDownloadError(RuntimeError):
    pass


SLOW_DOWNLOAD_PERIOD = 10.0


def _part_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.part")


def _resume_download(url, path, response, remote_size, current_session):
    part_path = _part_path(path)

    if path.exists():
        local_size = path.stat().st_size
        if remote_size is None:
            log.warning("Skipped download. File already exists: %s", path)
            part_path.unlink(missing_ok=True)
            return response, path, True
        if local_size == remote_size:
            log.warning("Skipped download. File with same size already exists: %s", path)
            part_path.unlink(missing_ok=True)
            return response, path, True
        if local_size > remote_size or local_size < SMALL_DOWNLOAD_LIMIT:
            log.warning(
                "Existing file size does not match remote (%s != %s); restarting: %s",
                local_size,
                remote_size,
                path,
            )
            path.unlink()
        else:
            log.warning(
                "Resuming existing download. %s => %s: %s",
                strings.file_size(local_size),
                strings.file_size(remote_size),
                path,
            )
            part_path.unlink(missing_ok=True)
            os.replace(path, part_path)

    if not part_path.exists():
        log.info("Downloading %s", url)
        return response, part_path, False

    local_size = part_path.stat().st_size
    if remote_size is None:
        if local_size < SMALL_DOWNLOAD_LIMIT:
            part_path.unlink()
            return response, part_path, False
    elif local_size == remote_size:
        log.warning("Skipped download. Partial file is already complete: %s", path)
        path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(part_path, path)
        return response, path, True
    elif local_size > remote_size or local_size < SMALL_DOWNLOAD_LIMIT:
        part_path.unlink()
        return response, part_path, False

    log.warning(
        "Resuming download. %s => %s: %s",
        strings.file_size(local_size),
        strings.file_size(remote_size or 0),
        path,
    )
    headers = {"Range": f"bytes={local_size}-"}
    response.close()
    response = current_session.get(url, headers=headers, stream=True)
    if response.status_code != HTTP_PARTIAL_CONTENT:
        log.warning("Server did not honor range request; restarting: %s", url)
        response.close()
        part_path.unlink(missing_ok=True)
        response = current_session.get(url, stream=True)
    return response, part_path, False


def _check_free_space(path: Path, remote_size: int | None, existing_size: int = 0) -> None:
    if not remote_size:
        return
    needed = max(0, remote_size - existing_size)
    if needed <= 0:
        return
    try:
        free = shutil.disk_usage(path.parent).free
    except OSError:
        return
    if free < needed:
        msg = (
            f"Not enough free space for {path}: need {strings.file_size(needed)}, "
            f"have {strings.file_size(free)}"
        )
        raise RuntimeError(msg)


def _min_download_speed(args) -> int:
    value = getattr(args, "min_download_speed", 0)
    if not value:
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    return nums.human_to_bytes(str(value))


def _write_download(args, url, path, response, remote_size, retry_num, *, final_path=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_size = path.stat().st_size if path.exists() else 0
    _check_free_space(final_path or path, remote_size, existing_size)

    min_speed = _min_download_speed(args)
    window_start = time.monotonic()
    window_bytes = 0

    try:
        with open(path, "ab") as output_file:
            for chunk in response.iter_content(chunk_size=args.download_chunk_size):
                if not chunk:
                    continue
                output_file.write(chunk)
                window_bytes += len(chunk)
                if min_speed:
                    now = time.monotonic()
                    elapsed = now - window_start
                    if elapsed >= SLOW_DOWNLOAD_PERIOD:
                        speed = window_bytes / elapsed
                        if speed < min_speed:
                            msg = f"Download speed {strings.file_size(int(speed))}/s is below minimum {strings.file_size(min_speed)}/s"
                            raise IncompleteDownloadError(msg)
                        window_start = now
                        window_bytes = 0
    except HTTPTooManyRequestsError:
        raise
    except OSError as excinfo:
        if excinfo.errno in consts.EnvironmentErrors:
            raise
        raise IncompleteDownloadError(str(excinfo)) from excinfo

    downloaded_size = path.stat().st_size
    if remote_size and not getattr(args, "ignore_size", False) and downloaded_size < remote_size:
        msg = f"Incomplete download ({strings.percent(downloaded_size / remote_size)}) {path}"
        raise IncompleteDownloadError(msg)

    if final_path is not None:
        final_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(path, final_path)
        return str(final_path)
    return str(path)


def _download_url_once(args, url, output_path, retry_num):
    response = None
    current_session = requests_session()
    try:
        with request_slot(url):
            response = current_session.get(url, stream=True)
            code = HTTPStatus(response.status_code)
            if code.is_client_error or code.is_server_error:
                log.error(f"Error {response.status_code} {url}")
                raise_for_status(response.status_code)
            challenges.check_response(response.headers, None, url)

            remote_size = nums.safe_int(response.headers.get("Content-Length")) or None
            if not output_path:
                output_path = url_to_local_path(url, response=response, output_prefix=args.prefix)
            if output_path == ".":
                log.warning("Skipping directory %s", url)
                return None

            path = Path(output_path)
            ensure_download_parent(path)
            if path.is_dir():
                output_path = str(path / "index.html")
                path = Path(output_path)

            with limits.target_lock(path):
                response, download_path, skip_write = _resume_download(url, path, response, remote_size, current_session)
                if skip_write:
                    return str(download_path)
                output_path = _write_download(
                    args,
                    url,
                    download_path,
                    response,
                    remote_size,
                    retry_num,
                    final_path=path,
                )
                if output_path is None:
                    return None
                set_timestamp(response.headers, output_path)
                return str(output_path)
    finally:
        if response is not None:
            response.close()


def download_url(args, url: str, output_path=None, retry_num=0) -> str | None:
    if url in challenges.KNOWN_BAD_URLS:
        status = challenges.KNOWN_BAD_URLS[url]
        msg = f"HTTP{status}: known bad URL {url}"
        raise UnrecoverableError(msg)
    if _configured_state(session, _SESSION_PROXY, "session") is None:
        log.warning("Creating new web.session")
        requests_session()

    while True:
        if retry_num > args.http_download_retries:
            msg = f"Max retries exceeded for {url}"
            raise RuntimeError(msg)

        log.debug("Downloading file %s retry %s", url, retry_num)
        try:
            result = _download_url_once(args, url, output_path, retry_num)
        except requests.exceptions.SSLError as excinfo:
            if args.allow_insecure and url.startswith("https://"):
                return download_url(args, url.replace("https://", "http://", 1), output_path, retry_num)
            log.error("%s %s", url, excinfo)
            result = None
        except (
            IncompleteDownloadError,
            requests.exceptions.ConnectionError,
            requests.exceptions.ChunkedEncodingError,
            requests.exceptions.ContentDecodingError,
        ) as excinfo:
            log.debug("Retry #%s %s: %s", retry_num + 1, url, excinfo)
            request_delay(args)
            retry_num += 1
            if retry_num > args.http_download_retries:
                msg = f"Max retries exceeded for {url}"
                raise RuntimeError(msg) from excinfo
            time.sleep(retry_num)
            continue
        except (
            requests.exceptions.RetryError,
            urllib3.exceptions.MaxRetryError,
            urllib3.exceptions.NameResolutionError,
            socket.gaierror,
        ) as excinfo:
            log.error("%s %s", url, excinfo)
            result = None

        request_delay(args)
        if not result or not Path(result).exists():
            return None
        return result


def load_cdx_toolkit():
    current_cdx_toolkit = _configured_state(cdx_toolkit, _CDX_TOOLKIT_PROXY, "cdx_toolkit")
    if current_cdx_toolkit is None:
        try:
            import cdx_toolkit as _cdx_toolkit
        except ModuleNotFoundError:
            log.error(
                "cdx_toolkit is required for --webcache. Install with pip install cdx_toolkit"
                " or pip install library[deluxe]"
            )
            raise

        current_cdx_toolkit = _cdx_toolkit
        _web_state.cdx_toolkit = current_cdx_toolkit
    return current_cdx_toolkit


def load_internetarchive():
    current_internetarchive = _configured_state(internetarchive, _INTERNETARCHIVE_PROXY, "internetarchive")
    if current_internetarchive is None:
        import internetarchive as ia

        current_internetarchive = ia
        _web_state.internetarchive = current_internetarchive
    return current_internetarchive


def internet_archive_identifier(url: str) -> str | None:
    parsed_url = urlparse(url)
    if parsed_url.netloc.lower() not in {"archive.org", "www.archive.org"}:
        return None

    path_parts = parsed_url.path.split("/")
    if len(path_parts) < MIN_DETAILS_PATH_PARTS or path_parts[1].lower() != "details" or not path_parts[2]:
        return None

    return urllib.parse.unquote(path_parts[2])


def _internet_archive_files(item, identifier):
    original_files = []
    private_files = []
    for archive_file in item.get_files():
        if archive_file.source != "original":
            continue
        if archive_file.name in {f"{identifier}_files.xml", "__ia_thumb.jpg"}:
            log.info("Skipping Internet Archive generated file %s", archive_file.name)
            continue
        if str(getattr(archive_file, "private", "")).lower() == "true":
            private_files.append(archive_file)
            log.info("Skipping private Internet Archive file %s", archive_file.name)
            continue
        original_files.append(archive_file)
    return original_files, private_files


def _download_internet_archive_files(item, original_files, identifier, destdir, archive_root, *, args):
    errors = []
    current_file = None
    for index, archive_file in enumerate(original_files, start=1):
        current_file = archive_file.name
        local_path = archive_root / archive_file.name
        if not local_path.resolve().is_relative_to(archive_root):
            message = f"Unsafe Internet Archive file path: {archive_file.name}"
            raise RuntimeError(message)

        remote_size = nums.safe_int(getattr(archive_file, "size", None))
        if local_path.is_file() and remote_size is not None and local_path.stat().st_size == remote_size:
            message = (
                f"Skipping Internet Archive item {identifier} ({index}/{len(original_files)}): "
                f"{archive_file.name} (same size)"
            )
            printing.print_overwrite(message)
            continue

        printing.print_overwrite(
            f"Downloading Internet Archive item {identifier} ({index}/{len(original_files)}): {archive_file.name}"
        )
        errors.extend(
            item.download(
                files=[archive_file.name],
                source="original",
                checksum=True,
                destdir=destdir,
                retries=INTERNET_ARCHIVE_NO_RETRIES,
            )
        )
        request_delay(args)
    return errors, current_file


def download_internet_archive(args, url: str) -> str | None:
    identifier = internet_archive_identifier(url)
    if identifier is None:
        msg = f"Not an Internet Archive details URL: {url}"
        raise ValueError(msg)

    log.info("Downloading Internet Archive item %s", identifier)
    ia = load_internetarchive()
    from internetarchive.exceptions import AccountAPIError, AuthenticationError, InvalidChecksumError, ItemLocateError

    current_file = None
    progress_started = False
    access_restricted = False
    try:
        item = ia.get_item(identifier, archive_session=_get_internet_archive_session(args))
        item_metadata = getattr(item, "item_metadata", {}) or {}
        metadata = item_metadata.get("metadata", {}) or getattr(item, "metadata", {}) or {}
        access_restricted = _is_internet_archive_flag(metadata.get("access-restricted-item"))

        unavailable_flags = {
            "servers_unavailable": (RecoverableError, "RecoverableError: Internet Archive item servers unavailable"),
            "nodownload": (RecoverableError, "RecoverableError: Internet Archive item marked nodownload"),
            "is_dark": (UnrecoverableError, "UnrecoverableError: Internet Archive item is dark"),
        }
        for flag, (error_type, message_prefix) in unavailable_flags.items():
            if _is_internet_archive_flag(item_metadata.get(flag)):
                message = f"{message_prefix}: {identifier}"
                log.warning(message)
                raise error_type(message)

        original_files, private_files = _internet_archive_files(item, identifier)

        if not original_files:
            if private_files:
                log.info("Internet Archive item %s has no downloadable public original files", identifier)
                return str(Path(args.prefix).expanduser() / identifier)
            msg = f"Internet Archive item has no downloadable original files: {identifier}"
            raise RuntimeError(msg)

        destdir = str(Path(args.prefix).expanduser())
        archive_root = Path(destdir).expanduser().resolve() / identifier
        progress_started = True
        errors, current_file = _download_internet_archive_files(
            item, original_files, identifier, destdir, archive_root, args=args
        )
    except (
        AccountAPIError,
        AuthenticationError,
        InvalidChecksumError,
        ItemLocateError,
        OSError,
        requests.exceptions.RequestException,
    ) as excinfo:
        target = f"{identifier}/{current_file}" if current_file else identifier
        access_message = " (access-restricted-item=true; item may require a loan)" if access_restricted else ""
        msg = f"Internet Archive download failed for {target}{access_message}: {excinfo}"
        raise RuntimeError(msg) from excinfo
    finally:
        if progress_started:
            printing.print_overwrite_end()

    if errors:
        access_message = " (access-restricted-item=true; item may require a loan)" if access_restricted else ""
        msg = f"Internet Archive files failed to download for {identifier}{access_message}: {', '.join(errors)}"
        raise RuntimeError(
            msg
        )

    return str(Path(args.prefix).expanduser() / identifier)


def download_link(args, url: str) -> str | None:
    if internet_archive_identifier(url) is not None:
        return download_internet_archive(args, url)
    return download_url(args, url)


def get_elements_forward(start, end):
    elements = []
    current_tag = start.next_sibling
    while current_tag and current_tag != end:
        if isinstance(current_tag, element.NavigableString):  # type: ignore
            elements.append(current_tag)
        current_tag = current_tag.next_element
    return elements


def extract_nearby_text(a_element, delimiter):
    prev_a = a_element.find_previous(delimiter)
    next_a = a_element.find_next(delimiter)

    before = ""
    if prev_a:
        before = " ".join(s.get_text(strip=True) for s in get_elements_forward(prev_a, a_element))

    after = ""
    if next_a:
        after = " ".join(s.get_text(strip=True) for s in get_elements_forward(a_element, next_a))

    return before, after


def tags_with_text(soup, delimit_fn):
    tags = soup.find_all(delimit_fn)

    for i, tag in enumerate(tags):
        before_text = []
        after_text = []

        if i == 0:
            current_tag = tag.previous_element
            while current_tag and current_tag != tag:
                if isinstance(current_tag, element.NavigableString):
                    text = strings.un_paragraph(current_tag.get_text()).strip()
                    if text and text not in before_text:
                        before_text.append(text)
                current_tag = current_tag.previous_element
            before_text.reverse()

        current_tag = tag.next_sibling
        while current_tag and (i == len(tags) - 1 or current_tag != tags[i + 1]):  # end tag or until next tag
            if isinstance(current_tag, element.NavigableString):
                text = strings.un_paragraph(current_tag.get_text()).strip()
                if text and text not in after_text:
                    after_text.append(text)
            current_tag = current_tag.next_element

        tag.before_text = "\n".join(before_text).strip()
        tag.after_text = "\n".join(after_text).strip()

    return tags


def save_html_table(args, html_file):
    import pandas as pd

    dfs = pd.read_html(html_file, extract_links="body", flavor="bs4")
    tables = []
    for dataframe in dfs:
        df = pd_utils.columns_snake_case(dataframe)

        # extract URLs into their own columns
        for col in df.columns:
            if df[col].dtype == "object":
                df[[col, f"{col}_url"]] = pd.DataFrame(df[col].tolist(), index=df.index)
        df.columns = df.columns.astype(str)
        df = df.dropna(axis=1, how="all")  # drop empty columns

        df = pd_utils.convert_dtypes(df)

        tables.append({"table_name": None, "data": df.to_dict(orient="records")})

    tables = db_utils.add_missing_table_names(args, tables)
    for d in tables:
        args.db[d["table_name"]].insert_all(iterables.list_dict_filter_bool(d["data"]), alter=True)


def re_trigger_input(driver):
    from selenium.common.exceptions import NoSuchElementException
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys

    input_field = None
    for by, name in [
        (By.NAME, "q"),
        (By.NAME, "query"),
        (By.CSS_SELECTOR, "input[type='search']"),
        (By.NAME, "search"),
        (By.NAME, "search-input"),
        (By.NAME, "search-query"),
        (By.NAME, "search-box"),
        (By.ID, "q"),
        (By.ID, "query"),
        (By.ID, "search"),
        (By.ID, "search-input"),
        (By.ID, "search-query"),
        (By.ID, "search-input"),
        (By.ID, "search-box"),
        (By.CLASS_NAME, "q"),
        (By.CLASS_NAME, "query"),
        (By.CLASS_NAME, "search"),
        (By.CLASS_NAME, "search-input"),
        (By.CLASS_NAME, "search-query"),
        (By.CLASS_NAME, "search-input"),
        (By.CLASS_NAME, "search-box"),
        (By.TAG_NAME, "input"),
    ]:
        try:
            input_field = driver.find_element(by, name)
            break
        except NoSuchElementException:
            pass

    if input_field is None:
        return
    else:
        input_field.send_keys(Keys.RETURN)
        driver.implicitly_wait(8)


def selenium_get_page(args, url):
    current_cookie_jar = load_cookie_jar(args)
    if current_cookie_jar is None:
        current_cookie_jar = _configured_state(cookie_jar, _COOKIE_JAR_PROXY, "cookie_jar")

    using_native_profile = bool(getattr(args, "user_data_dir", None))

    if current_cookie_jar and not using_native_profile:
        if path_utils.fqdn_from_url(url) != path_utils.fqdn_from_url(args.driver.current_url):
            args.driver.get(path_utils.fqdn_from_url(url))

        for cookie in current_cookie_jar.get_cookies_for_url(url):
            cookie_dict = {
                "name": cookie.name,
                "value": cookie.value,
                "domain": cookie.domain,
                "secure": bool(cookie.secure),
            }
            if cookie.expires:
                cookie_dict["expiry"] = cookie.expires
            if cookie.path_specified:
                cookie_dict["path"] = cookie.path
            with suppress(Exception):
                args.driver.add_cookie(cookie_dict)

    args.driver.get(url)
    args.driver.implicitly_wait(5)

    if getattr(args, "poke", False):
        re_trigger_input(args.driver)

    if current_cookie_jar:
        new_cookies = args.driver.get_cookies()

        for cookie_data in new_cookies:
            new_cookie = http.cookiejar.Cookie(
                version=0,
                name=cookie_data["name"],
                value=cookie_data["value"],
                port=None,
                port_specified=False,
                domain=cookie_data["domain"],
                domain_specified=bool(cookie_data["domain"]),
                domain_initial_dot=cookie_data["domain"].startswith("."),
                path=cookie_data["path"],
                path_specified=bool(cookie_data["path"]),
                secure=cookie_data["secure"],
                expires=cookie_data.get("expiry"),
                discard=False,
                comment=None,
                comment_url=None,
                rest={},
            )
            current_cookie_jar.set_cookie(new_cookie)


def scroll_down(driver):
    driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
    time.sleep(2)
    new_height = driver.execute_script("return document.body.scrollHeight")
    return new_height


def extract_html(url) -> str:
    session = requests_session()
    r = session.get(url, timeout=120, headers=_web_state.request_headers)
    r.raise_for_status()
    markup = r.text
    return markup


def selenium_extract_html(driver) -> str:
    # trigger rollover events
    driver.execute_script(
        """
            (function(){
            function k(x) {
                if (typeof x.onmouseover === "function") {
                x.onmouseover();
                x.backupmouseover = x.onmouseover;
                x.backupmouseout = x.onmouseout;
                x.onmouseover = null;
                x.onmouseout = null;
                } else if (typeof x.backupmouseover === "function") {
                x.onmouseover = x.backupmouseover;
                x.onmouseout = x.backupmouseout;
                if (typeof x.onmouseover === "function") x.onmouseover();
                if (typeof x.onmouseout === "function") x.onmouseout();
                }
            }

            var i, x;
            for (i = 0; (x = document.links[i]); ++i) k(x);
            for (i = 0; (x = document.images[i]); ++i) k(x);
        })();
        """
    )

    # include Shadow DOM
    html_text = driver.execute_script(
        'function s(n=document.body){if(!n)return"";if(n.nodeType===Node.TEXT_NODE)return n.textContent.trim();if(n.nodeType!==Node.ELEMENT_NODE)return"";let t="";let r=n.cloneNode();n=n.shadowRoot||n;if(n.children.length)for(let o of n.childNodes)if(o.assignedNodes){if(o.assignedNodes()[0])t+=s(o.assignedNodes()[0]);else t+=o.innerHTML}else t+=s(o);else t=n.innerHTML;return r.innerHTML=t,r.outerHTML}; return s()'
    )

    return html_text


def infinite_scroll(driver):
    last_height = driver.execute_script("return document.body.scrollHeight")
    while True:
        new_height = scroll_down(driver)
        yield selenium_extract_html(driver)

        if new_height == last_height:  # last page
            time.sleep(5)  # try once more in case slow page
            new_height = scroll_down(driver)
            if new_height == last_height:
                break
        last_height = new_height

    yield selenium_extract_html(driver)


def construct_search(engine, s):
    s = urllib.parse.quote(s, safe="")
    return engine.replace("%", s, 1)


def construct_absolute_url(base_url, href):
    up = urlparse(href)
    if up.scheme and up.scheme not in ("https", "http", "ftp"):
        return href

    if href.startswith("//"):
        return "https:" + href

    if not up.netloc:
        href = urljoin(base_url, href)

    return href


def is_index(url):
    if url.endswith("/"):
        return True

    patterns = [
        r"/index\.php\?dir=",
        r"/index\.php$",
        r"/index\.html?$",
    ]
    for pattern in patterns:
        if re.search(pattern, url, re.IGNORECASE):
            return True

    return False


def remove_apache_sorting_params(url):
    parsed_url = urlparse(url)
    query_params = parse_qs(parsed_url.query)

    apache_sorting_keys = ["C", "O"]
    for key in apache_sorting_keys:
        query_params.pop(key, None)
    new_query_string = urlencode(query_params, doseq=True)

    new_url = urlunparse(
        (
            parsed_url.scheme,
            parsed_url.netloc,
            parsed_url.path,
            parsed_url.params,
            new_query_string,
            parsed_url.fragment,
        )
    )

    return new_url


def safe_quote(url):
    try:
        parsed_url = urlparse(url)
    except UnicodeDecodeError:
        return url

    def selective_quote(component, restricted_chars):
        try:
            quoted = quote(component, errors="strict")
        except UnicodeDecodeError:
            return component
        return "".join(quote(char, safe="%") if char in restricted_chars else char for char in quoted)

    def quote_query_params(query):
        query_pairs = parse_qsl(query, keep_blank_values=True)
        return "&".join(selective_quote(key, "=&#") + "=" + selective_quote(value, "=&#") for key, value in query_pairs)

    quoted_path = selective_quote(parsed_url.path, ";?#")
    quoted_params = selective_quote(parsed_url.params, "?#")
    quoted_query = quote_query_params(parsed_url.query)
    quoted_fragment = selective_quote(parsed_url.fragment, "")

    new_url = urlunparse(
        (parsed_url.scheme, parsed_url.netloc, quoted_path, quoted_params, quoted_query, quoted_fragment)
    )

    return new_url


def url_encode(href):
    href = safe_quote(href)
    up = urlparse(href)
    if up.netloc:
        with suppress(Exception):
            href = href.replace(up.netloc, puny_encode(up.netloc).decode(), 1)
    return href


WAYBACK_URL_RE = re.compile(
    r"^https?://web\.archive\.org/web/(?P<timestamp>\d{4,14})(?P<modifier>[a-z_]*)"
    r"/(?P<original>.+)$",
    re.IGNORECASE,
)


def is_wayback_url(url: str) -> bool:
    return WAYBACK_URL_RE.match(url) is not None


def wayback_timestamp(url: str) -> str | None:
    match = WAYBACK_URL_RE.match(url)
    return match.group("timestamp") if match else None


def wayback_original_url(url: str) -> str | None:
    """Return the archived URL from a Wayback Machine URL, or None if not a Wayback URL."""
    match = WAYBACK_URL_RE.match(url)
    if not match:
        return None

    original = match.group("original")
    # treat http:/ and http:// Wayback URLs as equivalent
    original = original.replace("http:///", "http://").replace("https:///", "https://")
    if not original.startswith(("http://", "https://")):
        original = original.replace("http:/", "http://", 1).replace("https:/", "https://", 1)
    return original


def wayback_normalize(url: str) -> str:
    """Collapse a Wayback Machine URL to its original archived URL (for scope and dedup)."""
    return wayback_original_url(url) or url


def wayback_snapshot_url(timestamp: str, original: str) -> str:
    """Build a directly-downloadable Wayback Machine snapshot URL."""
    return f"https://web.archive.org/web/{timestamp}id_/{original}"


def wayback_replay_url(url: str) -> str:
    """Return the Wayback replay URL (modifier stripped) so served HTML links stay within the archive."""
    match = WAYBACK_URL_RE.match(url)
    if not match:
        return url
    return f"https://web.archive.org/web/{match.group('timestamp')}/{match.group('original')}"


def is_subpath(parent_url, child_url):
    parent = urlparse(urldefrag(parent_url)[0])
    child = urlparse(urldefrag(child_url)[0])

    if child.scheme != parent.scheme or child.netloc != parent.netloc:
        return False
    elif not child.path:
        return False

    parent_parts = parent.path.split("/")
    if not parent.path.endswith("/"):
        parent_parts.pop()

    parent_path = "/".join(parent_parts)
    return child.path.startswith(parent_path)


media_extensions = tuple(
    "." + ext
    for ext in consts.IMAGE_EXTENSIONS
    | consts.ARCHIVE_EXTENSIONS
    | consts.IMAGE_ANIMATION_EXTENSIONS
    | consts.PIL_EXTENSIONS
    | consts.VIDEO_EXTENSIONS
    | consts.AUDIO_ONLY_EXTENSIONS
    | consts.OCRMYPDF_EXTENSIONS
    | consts.HTML_SIDECAR_EXTENSIONS
)


def is_html(args, url, max_size=2 * 1024 * 1024):
    if url.endswith(media_extensions):
        return False

    r = None
    try:
        with request_slot(url):
            r = requests_session().head(url, timeout=(5, 8))

        content_length = r.headers.get("Content-Length")
        if content_length and int(content_length) > max_size:
            return False

        content_type = r.headers.get("Content-Type")
        if content_type and not any(s in content_type for s in HTML_MIME_TYPES + XML_MIME_TYPES):
            # log.debug('not is_html %s %s', content_type, url)
            return False
    except requests.exceptions.RetryError:
        return False
    finally:
        if r:
            r.close()
        request_delay(args)

    return True  # if ambiguous, return True


def fake_title(url):
    p = urllib.parse.urlparse(url)
    title = f"{p.netloc} {p.path} {p.params} {p.query}: {p.fragment}"

    title = title.removeprefix("www.")

    title = title.replace("/", " ")
    title = title.replace("?", " ")
    title = title.replace("#", ": ")

    return title.strip()


def get_title(args, url):
    current_session = _configured_state(session, _SESSION_PROXY, "session")
    if current_session is None:
        log.warning("Creating new web.session")
        current_session = requests_session()

    import requests.exceptions
    from bs4 import BeautifulSoup

    try:
        if getattr(args, "local_html", False):
            html_text = Path(url).read_text(encoding="utf-8")
            url = "file://" + url
        elif args.selenium:
            selenium_get_page(args, url)
            html_text = args.driver.page_source
        else:
            response = None
            try:
                with request_slot(url):
                    response = current_session.get(url)
                html_text = response.text
                challenges.check_response(response.headers, html_text, url)
            finally:
                request_delay(args)

        soup = BeautifulSoup(html_text, "lxml")
        title = soup.title.text.strip() if soup.title and soup.title.text.strip() else ""
        if not title:
            open_graph = html_meta.extract_open_graph(soup)
            title = open_graph.get("title", "")
        if not title:
            json_ld = html_meta.extract_json_ld(soup)
            for key in ("headline", "name"):
                values = html_meta.json_ld_values(json_ld, key)
                if values:
                    title = str(values[0])
                    break
        if not title:
            title = url
    except requests.exceptions.RequestException:
        title = fake_title(url)
    except challenges.ChallengeError as excinfo:
        log.warning("%s; using fallback title", excinfo)
        title = fake_title(url)

    if title.startswith("Stream ") and "SoundCloud" in title:
        title = title.replace("Stream ", "", 1)

    for x in consts.COMMON_SITE_TITLE_SUFFIXES:
        title = title.replace(x, "")

    title = strings.remove_consecutive_whitespace(title)

    log.info("[%s]: got title %s", url, title)
    return title


class WebStatResult:
    def __init__(self, response):
        self.st_size = nums.safe_int(response.headers.get("Content-Length")) or 0
        self.st_atime = consts.now()
        self.st_mtime = (
            nums.safe_int(
                parsedate_to_datetime(response.headers.get("Last-Modified")).timestamp()
                if response.headers.get("Last-Modified")
                else None
            )
            or consts.now()
        )


class WebPath:
    def __new__(cls, *args):
        if args and str(args[0]).startswith("http"):
            return object.__new__(cls)
        return pathlib.Path(*args)

    def __init__(self, path):
        self._path = str(path)
        self._head = None

    def __fspath__(self):
        return str(self)

    @property
    def parent(self):
        scheme, netloc, path, params, query, fragment = urlparse(str(self))

        if fragment:
            fragments = fragment.rstrip("&").rsplit("&", 1)
            fragment = "" if len(fragments) == 1 else fragments[0]
        elif query:
            queries = query.rstrip("&").rsplit("&", 1)
            query = "" if len(queries) == 1 else queries[0]
        elif params:
            parameters = params.rstrip("&").rsplit("&", 1)
            params = "" if len(parameters) == 1 else parameters[0]
        elif path:
            paths = path.rstrip("/").rsplit("/", 1)
            path = "" if len(paths) == 1 else paths[0]

        return WebPath(urlunparse((scheme, netloc, path, params, query, fragment)))

    @property
    def parts(self):
        res = urlparse(str(self))
        parts = []
        if res.scheme:
            parts += [res.scheme]
        if res.netloc:
            parts += [res.netloc]
        if res.path:
            parts += [p for p in res.path.split("/") if p]
        if res.params:
            parts += [p for p in res.params.split("&") if p]
        if res.query:
            parts += [p for p in res.query.split("&") if p]
        if res.fragment:
            parts += [p for p in res.fragment.split("&") if p]
        return tuple(parts)

    @processes.with_timeout_thread(max(consts.REQUESTS_TIMEOUT) + 5)
    def head(self, follow_symlinks=True):
        if self._head:
            return self._head

        current_session = _configured_state(session, _SESSION_PROXY, "session")
        if current_session is None:
            log.warning("Creating new web.session")
            current_session = requests_session()

        self._head = current_session.head(str(self), allow_redirects=follow_symlinks)
        return self._head

    def stat(self, follow_symlinks=True):
        r = self.head(follow_symlinks=follow_symlinks)

        code = HTTPStatus(r.status_code)
        if code.is_informational or code.is_success or code.is_redirection:
            return WebStatResult(r)
        elif r.status_code == HTTPStatus.NOT_FOUND:
            raise FileNotFoundError
        else:
            r.raise_for_status()

        return WebStatResult(r)

    def exists(self, *, follow_symlinks=True):
        try:
            self.stat(follow_symlinks=follow_symlinks)
        except FileNotFoundError:
            return False
        return True

    def unlink(self, *args, **kwargs):
        pass

    def as_posix(self) -> str:
        return path_utils.safe_join(*path_tuple_from_url(str(self)))

    def remote_name(self):
        return filename_from_content_disposition(self.head())

    def __truediv__(self, other):
        return WebPath(f"{self!s}/{other!s}")

    def __str__(self):
        return self._path


@processes.with_timeout_thread(max(consts.REQUESTS_TIMEOUT) + 5)
def stat(url, follow_symlinks=True, args=None):
    current_session = _configured_state(session, _SESSION_PROXY, "session")
    if current_session is None:
        log.warning("Creating new web.session")
        current_session = requests_session()

    try:
        r = current_session.head(url, allow_redirects=follow_symlinks)
    finally:
        request_delay(args)

    code = HTTPStatus(r.status_code)
    if code.is_informational or code.is_success or code.is_redirection:
        return WebStatResult(r)
    elif r.status_code == HTTPStatus.NOT_FOUND:
        raise FileNotFoundError
    else:
        r.raise_for_status()

    return WebStatResult(r)


def gen_output_path(args, path, target_extension):
    output_path = Path(url_to_local_path(path) if str(path).startswith("http") else path)
    if args.clean_path:
        before = output_path
        output_path = Path(path_utils.clean_path(os.fsencode(output_path), max_name_len=255 - len(target_extension)))
        if before != output_path:
            log.warning("Output folder will be different due to path cleaning: %s", Path(output_path).parent)
    output_path = Path(output_path).with_suffix(target_extension)
    return output_path
