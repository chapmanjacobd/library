import re
from collections import defaultdict

from library.utils import consts, strings
from library.utils.log_utils import log

QUALITIES = [
    "576p",
    "540p",
    "720p",
    "480p",
    "hdtv",
    "1080p",
    "1080",
    "x265",
    "x264",
    "h264",
    "web-dl",
    "web.dl",
    "web",
    "webrip",
    "bdrip",
    "brrip",
    "dvd",
    "dvdrip",
    "hdrip",
    "hd",
    "720i",
    "540i",
    "480i",
    "1080i",
    "xvid",
    "divx6",
    "divx521",
    "divx511",
    "divx5",
    "divx",
    "2160p",
    "uhdtv",
    "4k",
    "dvb",
    "pdtv",
    "tvcap",
    "vhsrip",
    "ac3",
    "aac",
    "mp3",
    "mg2",
]

REGEX_QUALITY = re.compile(r"\.(" + "|".join(map(re.escape, QUALITIES)) + r").*\.torrent$", re.IGNORECASE)
REGEX_VIDEO_EXT = re.compile(r'\.(' + "|".join(consts.VIDEO_EXTENSIONS | consts.AUDIO_ONLY_EXTENSIONS) + r")\.", re.IGNORECASE)
QUALITY_MAP = {quality: index for index, quality in enumerate(QUALITIES)}


def prioritize_resolution(path: str) -> int:
    for part in path.lower().split("."):
        for quality, index in QUALITY_MAP.items():
            if quality in part:
                return index

    log.info("resolution not found %s", path)
    return len(QUALITIES)


def extract_base_name(path: str) -> str:
    base_name = REGEX_QUALITY.sub("", path.rsplit("/", 1)[-1])
    base_name = REGEX_VIDEO_EXT.sub(".", base_name)
    return strings.path_to_sentence(base_name)


def _format_match(pattern_type, groups, prefix) -> str | None:
    year = prefix["year"] or "NOYEAR"
    series = prefix["series"] or "NOSERIES"
    episode = (groups.get("episode") or "").lstrip("0")
    result = None
    if pattern_type == "prefixed_xofy":
        total = groups["total"].lstrip("0")
        result = f"Y{year}.A{series}.{episode}of{total}"
    elif pattern_type == "prefixed_part":
        part = groups["part"].lstrip("0")
        result = f"Y{year}.A{series}.Part{part}"
    elif pattern_type == "season_ep":
        season = groups["season"].lstrip("0")
        result = (
            f"Y{year}.A{series}.S{season}E{episode}"
            if prefix["year"] or prefix["series"]
            else f"S{season}E{episode}"
        )
    elif pattern_type in {"episode", "ep"}:
        result = (
            f"Y{year}.A{series}.Ep{episode}"
            if prefix["year"] or prefix["series"]
            else f"Ep{episode}"
        )
    elif pattern_type == "year":
        result = f"Y{groups['year'] or 'NOYEAR'}"
    return result


def seep(filename: str) -> str | None:
    dot = r"\.?\s?"
    optional_prefix = (
        rf"(?:(?:(?P<year>\d{4}){dot}(?:Series{dot})?(?P<series>\d+)?{dot})"
        rf"|(?:(?:Series{dot})?(?P<series_only>\d+){dot}(?P<year_only>\d{4})?{dot}))?"
    )

    patterns = {
        "prefixed_xofy": optional_prefix + r"(?P<episode>\d+)\s?of\s?(?P<total>\d+)",
        "prefixed_part": optional_prefix + r"Part\s?(?P<part>\d+)",
        "season_ep": optional_prefix + rf"[Ss]{dot}(?P<season>\d+)[Ee]{dot}(?P<episode>\d+)",
        "episode": optional_prefix + rf"[Ee]pisode{dot}(?P<episode>\d+)",
        "ep": optional_prefix + rf"[Ee][Pp]?{dot}(?P<episode>\d+)",
        "year": rf"{dot}(?P<year>\d{4}){dot}",
    }

    for pattern_type, pattern in patterns.items():
        match = re.search(pattern, filename)
        if not match:
            continue
        groups = match.groupdict()
        prefix = {
            "year": groups.get("year") or groups.get("year_only"),
            "series": groups.get("series") or groups.get("series_only"),
        }
        return _format_match(pattern_type, groups, prefix)
    return None


def group_episodes(bases):
    groups = {}
    for base in bases:
        key = seep(base)
        groups.setdefault(key, []).append(base)
    return list(groups.values())


def cluster_paths(args, all_paths):
    clusters = []
    processed = set()

    base_names = {path: extract_base_name(path) for path in all_paths}
    unique_bases = list(set(base_names.values()))

    if args.similar is not None:
        from rapidfuzz import fuzz, process

        threshold = args.similar * 100 if 0 <= args.similar <= 1 else args.similar

        for base in unique_bases:
            if base in processed:
                continue
            matches = process.extract(base, unique_bases, scorer=fuzz.ratio, score_cutoff=threshold)
            similar_bases = {match[0] for match in matches}
            for similar_group in group_episodes(similar_bases):
                cluster_paths_list = [path for path, base_name in base_names.items() if base_name in similar_group]
                if len(cluster_paths_list) > 1:
                    clusters.append(cluster_paths_list)
                    processed.update(similar_group)
                else:
                    log.debug("Could not find enough matches %s", base)
    else:
        groups = defaultdict(list)
        for path, base in base_names.items():
            groups[base].append(path)
        clusters = [group for group in groups.values() if len(group) > 1]

    return clusters


def get_torrent_quality_duplicates(args) -> list[dict]:
    rows = list(
        args.db.query(
            "SELECT path, COALESCE(size, 0) AS size FROM media WHERE COALESCE(time_deleted, 0) = 0"
        )
    )
    sizes = {row["path"]: row["size"] for row in rows}
    all_paths = [row["path"] for row in rows]
    clusters = cluster_paths(args, all_paths)
    duplicates = []
    for similar_paths in clusters:
        best_path = min(similar_paths, key=prioritize_resolution)
        for path in similar_paths:
            if path == best_path:
                continue
            duplicates.append(
                {
                    "keep_path": best_path,
                    "duplicate_path": path,
                    "duplicate_size": sizes.get(path, 0),
                }
            )
    return duplicates
