import os.path
import re
from collections import Counter, OrderedDict
from contextlib import suppress
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlparse, urlunparse

from idna import decode as puny_decode

from library.utils import consts, iterables, strings
from library.utils.log_utils import log

REGEX_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _strip_control_chars(s: str) -> str:
    return REGEX_CONTROL_CHARS.sub(lambda m: " " if m.group().isspace() else "", s)


def random_filename(path) -> str:
    ext = Path(path).suffix
    path = str(Path(path).with_suffix(""))
    return f"{path}.{consts.random_string()}{ext}"


def trim_path_segments(path, desired_length):
    path = Path(path)
    segments = [*list(path.parent.parts), path.stem]
    extension = path.suffix

    desired_length -= len(extension)

    while len("".join(segments)) > desired_length:
        longest_segment_index = max(range(len(segments)), key=lambda i: len(segments[i]))
        segments[longest_segment_index] = segments[longest_segment_index][:-1]

        if all(len(segment) % 2 == 0 for segment in segments):
            for i in range(len(segments)):
                segments[i] = segments[i][:-1]

    segments[-1] += extension
    return str(Path(*segments))


def bytes_len(s):
    return len(s.encode("utf-8"))


def deduplicate_path_parts(parts):
    return OrderedDict.fromkeys(parts).keys()


def clean_path(
    b,
    max_name_len=255,
    dot_space=False,
    case_insensitive=False,
    lowercase_folders=False,
    dedupe_parts=False,
    fix_mojibake=False,
) -> str:
    path = Path(b.decode("utf-8", "backslashreplace"))
    ext = path.suffix

    pre = ""
    if str(path).startswith(os.sep):
        pre = os.sep
        path = Path(str(path)[len(os.sep) :])
    elif path.drive and path.drive.endswith(":"):
        pre = path.drive
        path = Path(str(path)[len(path.drive) :])

    parent = list(path.parent.parts)
    stem = path.stem

    if fix_mojibake:
        import ftfy

        parent = [ftfy.fix_text(part, explain=False) for part in parent]
        stem = ftfy.fix_text(stem, explain=False)

    # Strip controls after ftfy so C1 bytes that are part of a mojibake
    # sequence are still available to repair the text.
    parent = [_strip_control_chars(part) for part in parent]
    stem = _strip_control_chars(stem)
    ext = _strip_control_chars(ext)

    parent = [strings.clean_string(part) for part in parent]
    stem = strings.clean_string(stem)
    # log.debug("cleaned %s %s", parent, stem)

    parent = [strings.remove_prefixes(part, [" ", "-"]) for part in parent]
    # log.debug("parent_prefixes %s %s", parent, stem)
    parent = [strings.remove_suffixes(part, [" ", "-", "_", "."]) for part in parent]
    # log.debug("parent_suffixes %s %s", parent, stem)

    stem = strings.remove_prefixes(stem, [" ", "-"])
    stem = strings.remove_suffixes(stem, [" ", "-", "."])
    # log.debug("stem %s %s", parent, stem)

    parent = ["_" if part == "" else part for part in parent]
    if lowercase_folders:
        parent = [p.lower() for p in parent]
    elif case_insensitive:

        def case_insensitive_r(p):
            if any(x in p[1:-1] for x in (" ", "_", ".")):
                return p.title()
            else:
                return p.lower()

        parent = [case_insensitive_r(p) for p in parent]

    if dedupe_parts:
        parent = list(deduplicate_path_parts(parent))

    fs_limit = max_name_len - len(ext.encode()) - 1
    if len(stem.encode()) > fs_limit:
        stem = strings.shorten_middle(stem, fs_limit, len_fn=bytes_len)

    p = str(Path(*parent) / stem)

    if dot_space:
        p = p.replace(" ", ".")

    return pre + p + ext


def sanitize_url(args, path: str) -> str:
    matches = consts.REGEX_SUBREDDIT.match(path)
    if matches:
        subreddit = iterables.conform(matches.groups())[0]
        frequency = "monthly"
        if hasattr(args, "frequency"):
            frequency = args.frequency
        return "https://old.reddit.com/r/" + subreddit + "/top/?sort=top&t=" + consts.reddit_frequency(frequency)

    if "/m." in path:
        return path.replace("/m.", "/www.")

    return path


def common_string_prefix(paths) -> str:
    # os.path.commonprefix is deprecated in py3.15 but os.path.commonpath is not equivalent:
    # this is character-based (suffixes are sliced by prefix length), not path-component-based
    if not paths:
        return ""
    prefix = paths[0]
    for path in paths[1:]:
        while prefix and not path.startswith(prefix):
            prefix = prefix[:-1]
    return prefix


def common_path_full(paths):
    common_prefix = common_string_prefix(paths)

    suffix_words = []
    for path in paths:
        suffix = path[len(common_prefix) :]
        words = list(iterables.ordered_set(strings.path_to_sentence(suffix).split()))
        suffix_words.extend(words)

    word_counts = Counter(suffix_words)
    common_words = [w for w, c in word_counts.items() if c > int(len(paths) * 0.6) and len(w) > 1]

    # join but preserve order
    suffix = "*".join(s for s in iterables.ordered_set(suffix_words) if s in common_words)

    common_path = common_prefix.strip() + "*" + suffix
    return common_path


def bfs_removedirs(root_dir):
    for dirpath, _, _ in os.walk(root_dir, topdown=False):
        try:
            os.rmdir(dirpath)
        except OSError:
            pass


def ext(path):
    return os.path.basename(path).rsplit(".", 1)[-1].lower()


def parent(s):
    return os.path.basename(os.path.dirname(s))


def basename(path):
    """Return a basename after stripping a trailing slash, if present.
    Thus we always get the last component of the path, even for directories.

    e.g.
    >>> os.path.basename('/bar/foo')
    'foo'
    >>> os.path.basename('/bar/foo/')
    ''
    """
    path = os.fspath(path)
    sep = os.path.sep + (os.path.altsep or "")
    return os.path.basename(path.rstrip(sep))


def build_nested_dir_dict(path_str, nested_value):
    p = Path(path_str)
    if p.drive.endswith(":"):  # Windows Drives
        drive = p.drive.strip(":")
        segments = (drive, *p.parts[1:])
    elif p.drive.startswith("\\\\"):  # UNC paths
        server_share = p.parts[0]
        segments = (*server_share.lstrip("\\").split("\\"), *p.parts[1:])
    else:
        segments = p.parts[1:]

    def _build_dict(segments):
        if not segments:
            return nested_value
        return {segments[0]: _build_dict(segments[1:])}

    return _build_dict(segments)


def is_empty_folder(path):
    folder = Path(path)

    if not any(folder.iterdir()):
        return True

    for file_path in folder.rglob("*"):
        if file_path.is_file() and file_path.stat().st_size != 0:
            return False

    return True


def folder_size(path):
    folder = Path(path)

    size = 0
    for file_path in folder.rglob("*"):
        if file_path.is_file():
            size += file_path.stat().st_size

    return size


def folder_utime(folder_path, times: tuple[int, int] | tuple[float, float]):
    folder = Path(folder_path)

    os.utime(folder, times)

    for file_path in folder.rglob("*"):
        if file_path.is_file():
            os.utime(file_path, times)


def domain_from_url(tracker):
    url = urlparse(tracker)
    if url.hostname:
        return url.hostname.lower()
    return url.netloc.rsplit(":")[0].lower()


def tld_from_url(url):
    if not url:
        return None

    import tldextract

    components = tldextract.extract(url)
    if not components.registered_domain:
        try:
            return url.split("://", 1)[1].split(":", 1)[0].split("/", 1)[0]
        except IndexError:
            return url

    return components.registered_domain


def fqdn_from_url(tracker):
    url = urlparse(tracker)
    domain = url.scheme.lower() + "://" + url.netloc.lower()
    return domain


def mountpoint(path):
    path = os.path.abspath(path)

    while not os.path.isdir(path):
        path = os.path.dirname(path)

    path_dev = os.stat(path).st_dev
    while path != os.path.dirname(path):
        parent = os.path.dirname(path)  # go up

        if os.stat(parent).st_dev != path_dev:
            if path in ("/", "/home", "/var/home"):
                return os.path.expanduser("~")
            return path
        path = parent

    return os.path.expanduser("~")


def is_within_dir(path: str | Path, directory: str | Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(directory).resolve())
    except ValueError:
        return False
    return True


def same_path(path1: str | Path, path2: str | Path) -> bool:
    return os.path.normpath(os.path.abspath(os.fspath(path1))) == os.path.normpath(
        os.path.abspath(os.fspath(path2))
    )


def relative_to_root(path: str | Path, root: str | Path) -> Path | None:
    path = Path(path).resolve()
    root = Path(root).resolve()
    if root.is_file():
        return Path(path.name) if path == root else None
    try:
        return path.relative_to(root)
    except ValueError:
        return None


def relative_from_mountpoint(src: str | Path, dest: str | Path) -> Path:
    dest = Path(dest)
    src = Path(src)
    if not src.is_absolute():
        src = src.resolve()

    if dest.is_absolute() and is_within_dir(src, dest):
        return src

    mount_path = Path(mountpoint(src))
    relative_src_parts = src.parts[len(mount_path.parts) :]

    if dest.is_absolute():
        dest /= Path(*relative_src_parts)
    else:
        dest_parts = []
        for part in dest.parts:
            if part == "..":
                if relative_src_parts:
                    relative_src_parts = relative_src_parts[1:]
            else:
                dest_parts.append(part)
        relative_src_parts = tuple(dest_parts) + relative_src_parts

        dest = mount_path / Path(*relative_src_parts)

    return dest


def safe_join(base, user_path):
    user_path = os.path.normpath(user_path)
    user_paths = [s for s in user_path.split(os.sep) if s and s not in [os.curdir, os.pardir]]
    combined = os.sep.join([base.rstrip(os.sep), *user_paths])
    return combined


def safe_unquote(url):
    # https://en.wikipedia.org/wiki/Internationalized_Resource_Identifier
    # we aren't writing HTML so we can unquote

    try:
        parsed_url = urlparse(url)
    except Exception:  # (UnicodeDecodeError, ValueError, ...)
        return url

    def selective_unquote(component, restricted_chars):
        try:
            unquoted = unquote(component, errors="strict")
        except Exception:  # (UnicodeDecodeError, ...)
            return component
        # re-quote restricted chars
        return "".join(quote(char, safe="") if char in restricted_chars else char for char in unquoted)

    def unquote_query_params(query):
        query_pairs = parse_qsl(query, keep_blank_values=True)
        return "&".join(
            selective_unquote(key, "=&#") + "=" + selective_unquote(value, "=&#") for key, value in query_pairs
        )

    unquoted_path = selective_unquote(parsed_url.path, ";?#")
    unquoted_params = selective_unquote(parsed_url.params, "?#")
    unquoted_query = unquote_query_params(parsed_url.query)
    unquoted_fragment = selective_unquote(parsed_url.fragment, "")

    new_url = urlunparse(
        (parsed_url.scheme, parsed_url.netloc, unquoted_path, unquoted_params, unquoted_query, unquoted_fragment)
    )

    return new_url


def url_decode(href):
    href = safe_unquote(href)
    up = urlparse(href)
    if up.netloc:
        with suppress(Exception):
            href = href.replace(up.netloc, puny_decode(up.netloc), 1)
    return href


def relativize(p: Path):
    if p.drive.endswith(":"):  # Windows Drives
        p = Path(p.drive.strip(":")) / p.relative_to(p.drive + "\\")
    elif p.drive.startswith("\\\\"):  # UNC paths
        server_share = p.parts[0]
        p = Path(server_share.lstrip("\\").replace("\\", os.sep)) / os.sep.join(p.parts[1:])

    if str(p).startswith("\\"):
        p = p.relative_to("\\")
    if str(p).startswith("/"):
        p = p.relative_to("/")
    return p


@strings.repeat_until_same
def strip_mount_syntax(path):
    return str(relativize(Path(path)))


def path_tuple_from_url(url):
    url = url_decode(url)
    parsed_url = urlparse(url)

    relative_path = parsed_url.path.lstrip("/")
    netloc = parsed_url.netloc.replace(":", ".")
    absolute_path = safe_join(netloc, relative_path)
    parent_path = os.path.dirname(absolute_path) or netloc

    parent = strip_mount_syntax(parent_path)
    filename = basename(relative_path)
    return parent, filename


def gen_rel_path(source: str, dest: str, relative_to):
    abspath = Path(source).expanduser().resolve()

    if str(dest).startswith(":/"):
        dest = os.path.join(mountpoint(abspath), dest.lstrip(":/"))
        relpath = relativize(abspath)

        source_destination = os.path.join(dest, relpath)
        log.debug("source destination %s", source_destination)

        return source_destination
    if relative_to:
        if str(relative_to).startswith("::"):
            rel_to = os.path.commonpath([abspath, dest])
            rel_to = Path(rel_to, str(relative_to).lstrip(":").lstrip(os.sep)).resolve()
        elif str(relative_to) == ":":
            rel_to = mountpoint(abspath)
        else:
            rel_to = Path(relative_to).expanduser().resolve()

        log.debug("rel_to %s", rel_to)
        try:
            relpath = abspath.relative_to(rel_to)
            log.debug("abspath %s relative to %s = %s", abspath, rel_to, relpath)
        except ValueError:
            relpath = relativize(abspath)
            log.debug("ValueError using abspath %s", relpath)
    else:
        relpath = relativize(abspath)

    source_destination = str(Path(dest) / relpath)
    log.debug("source destination %s", source_destination)

    return source_destination
