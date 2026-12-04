"""Review a year of music and audiobook listening from a media database."""

import argparse
import json
import re
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from library import usage
from library.database.manage._readonly import connect_readonly
from library.utils import argparse_utils, duck_utils, printing
from library.utils.log_utils import log

FORMAT_CHOICES = ("text", "markdown", "json")
CATEGORY_MUSIC = "music"
CATEGORY_AUDIOBOOKS = "audiobooks"
CATEGORY_PODCASTS = "podcasts"
CATEGORIES = (CATEGORY_MUSIC, CATEGORY_AUDIOBOOKS, CATEGORY_PODCASTS)
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
SESSION_GAP_SECONDS = 30 * 60
MAX_BARS = 20
MIN_COMPARABLE_PLAYS = 10

_HISTORY_SQL = """
    SELECT
        h.time_played AS time_played,
        h.done AS done,
        h.playhead AS playhead,
        m.id AS media_id,
        m.path AS path,
        m.duration AS duration,
        m.title AS title,
        m.artist AS artist,
        m.album AS album,
        m.genre AS genre,
        m.year AS media_year
    FROM history h
    JOIN media m ON m.id = h.media_id
    WHERE h.done = 1
        AND h.time_played >= ?
        AND h.time_played < ?
"""

_COMPLETED_HISTORY_SQL = """
    SELECT COUNT(*) AS count
    FROM history
    WHERE done = 1
        AND time_played >= ?
        AND time_played < ?
"""

_FIRST_ARTIST_PLAY_SQL = """
    SELECT
        LOWER(TRIM(COALESCE(m.artist, ''))) AS artist_key,
        MIN(h.time_played) AS first_played
    FROM history h
    JOIN media m ON m.id = h.media_id
    WHERE h.done = 1
        AND TRIM(COALESCE(m.artist, '')) <> ''
        AND LOWER(COALESCE(m.path, '')) NOT LIKE '%audiobook%'
        AND LOWER(COALESCE(m.path, '')) NOT LIKE '%podcast%'
    GROUP BY 1
"""


def _today() -> date:
    return datetime.now(tz=timezone.utc).astimezone().date()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse_utils.ArgumentParser(description=__doc__, usage=usage.year_review)
    parser.add_argument("database").database_positional = True
    parser.add_argument(
        "year",
        nargs="?",
        type=int,
        default=_today().year,
        help="Calendar year to review",
    )
    parser.add_argument("--db", dest="database_override", metavar="DATABASE", help="Override DATABASE")
    parser.add_argument(
        "--format",
        choices=FORMAT_CHOICES,
        default="text",
        help="Output format",
    )
    parser.add_argument("--top", "-n", type=int, default=10, help="Rows per top list")
    args = parser.parse_args(argv)

    if args.database_override:
        args.database = args.database_override
    if args.top < 1:
        parser.error("--top must be at least 1")
    return args


def _query(database, sql: str, params: tuple) -> list[dict]:
    if duck_utils.is_duckdb_path(database):
        connection = duck_utils.connect(database, read_only=True)
        try:
            return list(connection.query(sql, params))
        finally:
            connection.close()

    connection = connect_readonly(database)
    try:
        return [dict(row) for row in connection.execute(sql, params)]
    finally:
        connection.close()


def _category(path: str | None) -> str:
    lowered = (path or "").lower()
    if "audiobook" in lowered:
        return CATEGORY_AUDIOBOOKS
    if "podcast" in lowered:
        return CATEGORY_PODCASTS
    return CATEGORY_MUSIC


def _display_title(row: dict) -> str:
    title = (row.get("title") or "").strip()
    if title:
        return title

    name = re.split(r"[\\/]", row.get("path") or "")[-1]
    name = re.sub(r"\.[^.]+$", "", name).strip()
    return name or "(untitled)"


def _audiobook_title(row: dict) -> str:
    parts = [part for part in re.split(r"[\\/]", row.get("path") or "") if part]
    for index, part in enumerate(parts):
        if "audiobook" not in part.lower():
            continue

        if part.lower() not in {"audiobook", "audiobooks"}:
            return Path(part).stem

        for child in parts[index + 1 :]:
            if child.lower() in {"audiobook", "audiobooks", "rtorrent", "youtube", "downloads", "downloaded"}:
                continue
            return child

    return _display_title(row)


def _format_duration(seconds: float) -> str:
    minutes = round(max(seconds, 0) / 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:,}h {minutes:02d}m"
    return f"{minutes}m"


def _bucket() -> dict:
    return {"plays": 0, "seconds": 0.0, "tracks": set(), "artists": set(), "albums": set()}


def _category_summary(bucket: dict) -> dict:
    seconds = round(bucket["seconds"])
    return {
        "plays": bucket["plays"],
        "seconds": seconds,
        "duration": _format_duration(seconds),
        "tracks": len(bucket["tracks"]),
        "artists": len(bucket["artists"]),
        "albums": len(bucket["albums"]),
    }


def _top_rows(mapping: dict, *, sort_field: str, n: int, label_field: str) -> list[dict]:
    rows = sorted(
        mapping.values(),
        key=lambda row: (-row[sort_field], -row["plays"], row[label_field].casefold()),
    )
    return rows[:n]


def _new_artist_rows(mapping: dict, new_keys: set[str], n: int) -> list[dict]:
    rows = [row for key, row in mapping.items() if key in new_keys]
    return sorted(rows, key=lambda row: (-row["plays"], -row["seconds"], row["artist"].casefold()))[:n]


def _session(rows: list[tuple[int, float]]) -> dict | None:
    if not rows:
        return None

    rows = sorted(rows)
    best_seconds = 0.0
    best_start = None
    current_start = rows[0][0]
    current_seconds = 0.0
    previous_time = None

    for played_at, duration in rows:
        if previous_time is not None and played_at - previous_time > SESSION_GAP_SECONDS:
            if current_seconds > best_seconds:
                best_seconds = current_seconds
                best_start = current_start
            current_start = played_at
            current_seconds = 0.0

        current_seconds += duration
        previous_time = played_at

    if current_seconds > best_seconds:
        best_seconds = current_seconds
        best_start = current_start

    if best_start is None:
        return None

    return {
        "seconds": round(best_seconds),
        "duration": _format_duration(best_seconds),
        "start": datetime.fromtimestamp(best_start, tz=timezone.utc).astimezone().isoformat(timespec="minutes"),
    }


def _longest_streak(day_keys: list[str]) -> dict:
    if not day_keys:
        return {"days": 0, "start": None, "end": None}

    days = sorted(date.fromisoformat(day) for day in day_keys)
    best_days = 1
    best_start = days[0]
    best_end = days[0]
    run_start = days[0]
    previous = days[0]

    for day in days[1:]:
        if (day - previous).days == 1:
            previous = day
        else:
            run_days = (previous - run_start).days + 1
            if run_days > best_days:
                best_days = run_days
                best_start = run_start
                best_end = previous
            run_start = day
            previous = day

    run_days = (previous - run_start).days + 1
    if run_days > best_days:
        best_days = run_days
        best_start = run_start
        best_end = previous

    return {"days": best_days, "start": best_start.isoformat(), "end": best_end.isoformat()}


def _period(year: int, today: date) -> tuple[datetime, datetime]:
    start = datetime.combine(date(year, 1, 1), time.min)
    end = datetime.combine(date(year + 1, 1, 1), time.min)
    if year == today.year:
        end = min(end, datetime.combine(today + timedelta(days=1), time.min))
    elif year > today.year:
        end = start
    return start, end


def _previous_period(year: int, end: datetime) -> tuple[datetime, datetime]:
    start = datetime.combine(date(year - 1, 1, 1), time.min)
    if end == datetime.combine(date(year + 1, 1, 1), time.min):
        return start, datetime.combine(date(year, 1, 1), time.min)

    last_day = end.date() - timedelta(days=1)
    try:
        previous_end = datetime.combine(date(year - 1, last_day.month, last_day.day) + timedelta(days=1), time.min)
    except ValueError:
        previous_end = datetime.combine(date(year - 1, 2, 28) + timedelta(days=1), time.min)
    return start, previous_end


def _date_range_label(start: datetime, end: datetime) -> dict:
    if end <= start:
        return {"start": start.date().isoformat(), "end": start.date().isoformat()}
    return {"start": start.date().isoformat(), "end": (end.date() - timedelta(days=1)).isoformat()}


def _month_keys(year: int, end: datetime) -> list[str]:
    if end <= datetime.combine(date(year, 1, 1), time.min):
        return []
    last = end.date() - timedelta(days=1)
    return [f"{year}-{month:02d}" for month in range(1, last.month + 1)]


def build_report(database, year: int, *, today: date | None = None, top_n: int = 10) -> dict:
    today = today or _today()
    start, end = _period(year, today)
    previous_start, previous_end = _previous_period(year, end)

    rows = _query(database, _HISTORY_SQL, (int(start.timestamp()), int(end.timestamp())))
    previous_rows = _query(database, _HISTORY_SQL, (int(previous_start.timestamp()), int(previous_end.timestamp())))
    history_plays = _query(database, _COMPLETED_HISTORY_SQL, (int(start.timestamp()), int(end.timestamp())))
    total_history_plays = history_plays[0]["count"] if history_plays else 0

    category_totals = {category: _bucket() for category in CATEGORIES}
    music_artists = {}
    music_albums = {}
    music_tracks = {}
    music_genres = {}
    audiobook_books = {}
    podcast_tracks = {}
    months = {month: _bucket() for month in _month_keys(year, end)}
    weekdays = {weekday: _bucket() for weekday in WEEKDAYS}
    hours = {}
    days = {}
    sessions = []

    for row in rows:
        played_at = int(row.get("time_played") or 0)
        if played_at <= 0:
            continue

        duration = max(float(row.get("duration") or 0), 0)
        played = datetime.fromtimestamp(played_at, tz=timezone.utc).astimezone()
        category = _category(row.get("path"))
        artist = (row.get("artist") or "").strip()
        album = (row.get("album") or "").strip()
        genre = (row.get("genre") or "").strip()
        media_id = row.get("media_id")

        bucket = category_totals[category]
        bucket["plays"] += 1
        bucket["seconds"] += duration
        bucket["tracks"].add(media_id)
        if artist:
            bucket["artists"].add(artist.casefold())
        if album:
            bucket["albums"].add((album.casefold(), artist.casefold()))

        month_key = played.strftime("%Y-%m")
        month_bucket = months.setdefault(month_key, _bucket())
        month_bucket["plays"] += 1
        month_bucket["seconds"] += duration

        weekday_bucket = weekdays[played.strftime("%A")]
        weekday_bucket["plays"] += 1
        weekday_bucket["seconds"] += duration

        hour_bucket = hours.setdefault(played.hour, _bucket())
        hour_bucket["plays"] += 1
        hour_bucket["seconds"] += duration

        day_key = played.date().isoformat()
        day_bucket = days.setdefault(day_key, _bucket())
        day_bucket["plays"] += 1
        day_bucket["seconds"] += duration

        sessions.append((played_at, duration))

        if category == CATEGORY_MUSIC:
            if artist:
                artist_key = artist.casefold()
                artist_row = music_artists.setdefault(
                    artist_key, {"artist": artist, "plays": 0, "seconds": 0.0, "tracks": set()}
                )
                artist_row["plays"] += 1
                artist_row["seconds"] += duration
                artist_row["tracks"].add(media_id)

            title = _display_title(row)
            track_key = (artist.casefold(), title.casefold())
            track_row = music_tracks.setdefault(
                track_key, {"artist": artist, "title": title, "plays": 0, "seconds": 0.0}
            )
            track_row["plays"] += 1
            track_row["seconds"] += duration

            if album:
                album_key = (album.casefold(), artist.casefold())
                album_row = music_albums.setdefault(
                    album_key, {"album": album, "artist": artist, "plays": 0, "seconds": 0.0}
                )
                album_row["plays"] += 1
                album_row["seconds"] += duration

            if genre:
                genre_key = genre.casefold()
                genre_row = music_genres.setdefault(genre_key, {"genre": genre, "plays": 0, "seconds": 0.0})
                genre_row["plays"] += 1
                genre_row["seconds"] += duration
        elif category == CATEGORY_AUDIOBOOKS:
            book = _audiobook_title(row)
            book_row = audiobook_books.setdefault(book.casefold(), {"book": book, "plays": 0, "seconds": 0.0})
            book_row["plays"] += 1
            book_row["seconds"] += duration
        else:
            title = _display_title(row)
            track_row = podcast_tracks.setdefault(
                title.casefold(), {"title": title, "artist": artist, "plays": 0, "seconds": 0.0}
            )
            track_row["plays"] += 1
            track_row["seconds"] += duration

    first_artist_plays = {
        row["artist_key"]: int(row["first_played"] or 0)
        for row in _query(database, _FIRST_ARTIST_PLAY_SQL, ())
        if row.get("artist_key")
    }
    year_start = int(datetime.combine(date(year, 1, 1), time.min).timestamp())
    new_artist_keys = {
        key for key, first_played in first_artist_plays.items() if year_start <= first_played < int(end.timestamp())
    }
    new_artist_keys &= set(music_artists)

    overall_seconds = sum(bucket["seconds"] for bucket in category_totals.values())
    overall_tracks = set()
    for bucket in category_totals.values():
        overall_tracks.update(bucket["tracks"])

    previous_category_totals = {category: _bucket() for category in CATEGORIES}
    for row in previous_rows:
        if not row.get("time_played"):
            continue
        bucket = previous_category_totals[_category(row.get("path"))]
        bucket["plays"] += 1
        bucket["seconds"] += max(float(row.get("duration") or 0), 0)

    busiest_day = None
    if days:
        day_key, day_bucket = max(days.items(), key=lambda item: (item[1]["plays"], item[1]["seconds"], item[0]))
        busiest_day = {
            "date": day_key,
            "plays": day_bucket["plays"],
            "seconds": round(day_bucket["seconds"]),
            "duration": _format_duration(day_bucket["seconds"]),
        }

    peak_hours = sorted(
        hours.items(),
        key=lambda item: (-item[1]["plays"], -item[1]["seconds"], item[0]),
    )[:5]
    peak_hour_rows = [
        {
            "hour": f"{hour:02d}:00",
            "plays": bucket["plays"],
            "seconds": round(bucket["seconds"]),
            "duration": _format_duration(bucket["seconds"]),
        }
        for hour, bucket in peak_hours
    ]

    def track_rows(values, sort_field: str) -> list[dict]:
        ordered = sorted(
            values,
            key=lambda row: (-row[sort_field], -row["plays"], row["title"].casefold()),
        )
        return [
            {
                "artist": row["artist"],
                "title": row["title"],
                "plays": row["plays"],
                "seconds": round(row["seconds"]),
                "duration": _format_duration(row["seconds"]),
            }
            for row in ordered[:top_n]
        ]

    top_artists = [
        {
            "artist": row["artist"],
            "plays": row["plays"],
            "seconds": round(row["seconds"]),
            "duration": _format_duration(row["seconds"]),
            "tracks": len(row["tracks"]),
        }
        for row in _top_rows(music_artists, sort_field="plays", n=top_n, label_field="artist")
    ]
    top_artists_by_time = [
        {
            "artist": row["artist"],
            "plays": row["plays"],
            "seconds": round(row["seconds"]),
            "duration": _format_duration(row["seconds"]),
            "tracks": len(row["tracks"]),
        }
        for row in _top_rows(music_artists, sort_field="seconds", n=top_n, label_field="artist")
    ]
    top_albums = [
        {
            "album": row["album"],
            "artist": row["artist"],
            "plays": row["plays"],
            "seconds": round(row["seconds"]),
            "duration": _format_duration(row["seconds"]),
        }
        for row in sorted(
            music_albums.values(),
            key=lambda row: (-row["plays"], -row["seconds"], row["album"].casefold()),
        )[:top_n]
    ]
    top_genres = [
        {
            "genre": row["genre"],
            "plays": row["plays"],
            "seconds": round(row["seconds"]),
            "duration": _format_duration(row["seconds"]),
        }
        for row in sorted(
            music_genres.values(),
            key=lambda row: (-row["plays"], -row["seconds"], row["genre"].casefold()),
        )[:top_n]
    ]
    new_artists = [
        {
            "artist": row["artist"],
            "plays": row["plays"],
            "seconds": round(row["seconds"]),
            "duration": _format_duration(row["seconds"]),
            "tracks": len(row["tracks"]),
        }
        for row in _new_artist_rows(music_artists, new_artist_keys, top_n)
    ]
    top_books = [
        {
            "book": row["book"],
            "plays": row["plays"],
            "seconds": round(row["seconds"]),
            "duration": _format_duration(row["seconds"]),
        }
        for row in sorted(
            audiobook_books.values(),
            key=lambda row: (-row["plays"], -row["seconds"], row["book"].casefold()),
        )[:top_n]
    ]
    top_podcasts = [
        {
            "title": row["title"],
            "artist": row["artist"],
            "plays": row["plays"],
            "seconds": round(row["seconds"]),
            "duration": _format_duration(row["seconds"]),
        }
        for row in sorted(
            podcast_tracks.values(),
            key=lambda row: (-row["plays"], -row["seconds"], row["title"].casefold()),
        )[:top_n]
    ]

    month_rows = [
        {
            "month": month,
            "plays": bucket["plays"],
            "seconds": round(bucket["seconds"]),
            "duration": _format_duration(bucket["seconds"]),
        }
        for month, bucket in sorted(months.items())
    ]
    weekday_rows = [
        {
            "weekday": weekday,
            "plays": bucket["plays"],
            "seconds": round(bucket["seconds"]),
            "duration": _format_duration(bucket["seconds"]),
        }
        for weekday, bucket in weekdays.items()
    ]

    unknown_artist_plays = sum(
        1 for row in rows if _category(row.get("path")) == CATEGORY_MUSIC and not (row.get("artist") or "").strip()
    )

    return {
        "year": year,
        "period": _date_range_label(start, end),
        "overall": {
            "plays": len(rows),
            "history_plays": int(total_history_plays or 0),
            "unmatched_plays": max(int(total_history_plays or 0) - len(rows), 0),
            "seconds": round(overall_seconds),
            "duration": _format_duration(overall_seconds),
            "tracks": len(overall_tracks),
            "active_days": len(days),
        },
        "category_totals": {category: _category_summary(bucket) for category, bucket in category_totals.items()},
        "music": {
            "top_artists": top_artists,
            "top_artists_by_time": top_artists_by_time,
            "top_albums": top_albums,
            "top_tracks": track_rows(music_tracks.values(), "plays"),
            "most_replayed_tracks": track_rows([row for row in music_tracks.values() if row["plays"] > 1], "plays"),
            "longest_tracks": track_rows(music_tracks.values(), "seconds"),
            "top_genres": top_genres,
            "unknown_artist_plays": unknown_artist_plays,
            "new_artists": {"count": len(new_artist_keys), "top": new_artists},
        },
        "audiobooks": {"books": len(audiobook_books), "top_books": top_books},
        "podcasts": {"top_tracks": top_podcasts},
        "listening_rhythm": {
            "months": month_rows,
            "weekdays": weekday_rows,
            "peak_hours": peak_hour_rows,
            "busiest_day": busiest_day,
            "longest_streak": _longest_streak(list(days)),
            "longest_session": _session(sessions),
        },
        "comparison": {
            "previous_year": year - 1,
            "period": _date_range_label(previous_start, previous_end),
            "overall": {
                "plays": sum(bucket["plays"] for bucket in previous_category_totals.values()),
                "seconds": round(sum(bucket["seconds"] for bucket in previous_category_totals.values())),
            },
            "category_totals": {
                category: _category_summary(bucket) for category, bucket in previous_category_totals.items()
            },
        },
    }


def _bar(seconds: float, maximum: float) -> str:
    if maximum <= 0 or seconds <= 0:
        return ""
    return "█" * max(1, round(seconds / maximum * MAX_BARS))


def _glance_rows(report: dict) -> list[dict]:
    overall = report["overall"]
    categories = report["category_totals"]
    rows = [
        {"metric": "Matched completed plays", "value": f"{overall['plays']:,}"},
        {"metric": "Listening time", "value": overall["duration"]},
        {
            "metric": "Music",
            "value": f"{categories[CATEGORY_MUSIC]['plays']:,} plays · {categories[CATEGORY_MUSIC]['duration']}",
        },
        {
            "metric": "Audiobooks",
            "value": f"{categories[CATEGORY_AUDIOBOOKS]['plays']:,} plays · {categories[CATEGORY_AUDIOBOOKS]['duration']}",
        },
        {
            "metric": "Podcasts",
            "value": f"{categories[CATEGORY_PODCASTS]['plays']:,} plays · {categories[CATEGORY_PODCASTS]['duration']}",
        },
        {"metric": "Unique tracks", "value": f"{overall['tracks']:,}"},
        {"metric": "Active days", "value": f"{overall['active_days']:,}"},
    ]
    if overall["unmatched_plays"]:
        rows.insert(0, {"metric": "Completed history plays", "value": f"{overall['history_plays']:,}"})
        rows.append(
            {
                "metric": "History plays without media metadata",
                "value": f"{overall['unmatched_plays']:,} plays",
            }
        )
    return rows


def render_markdown(report: dict) -> str:
    year = report["year"]
    period = report["period"]
    overall = report["overall"]
    category_totals = report["category_totals"]

    lines = [f"# {year} Year in Review", "", f"**{period['start']} to {period['end']}**", ""]

    glance = _glance_rows(report)
    lines += ["## At a glance", "", _markdown_table(glance), ""]
    if overall["unmatched_plays"]:
        note = (
            "_Only completed plays that still match a media row are included; "
            f"{overall['unmatched_plays']:,} history plays could not be matched._"
        )
        lines += [note, ""]

    lines += ["## Music", ""]
    if not category_totals[CATEGORY_MUSIC]["plays"]:
        lines += ["_No music plays matched this period._", ""]
    else:
        top_artists = _select(report["music"]["top_artists"], ("artist", "plays", "duration", "tracks"))
        lines += ["### Top artists", "", _markdown_table(top_artists), ""]
        by_time = report["music"]["top_artists_by_time"]
        if by_time:
            lines += [f"Most listening time: **{by_time[0]['artist']}** ({by_time[0]['duration']}).", ""]
        if report["music"]["top_albums"]:
            top_albums = _select(report["music"]["top_albums"], ("album", "artist", "plays", "duration"))
            lines += ["### Top albums", "", _markdown_table(top_albums), ""]
        replayed = _select(report["music"]["most_replayed_tracks"], ("artist", "title", "plays", "duration"))
        lines += ["### Most replayed tracks", ""]
        if replayed:
            lines += [_markdown_table(replayed), ""]
        else:
            lines += ["_No track was played more than once._", ""]
        if report["music"]["longest_tracks"]:
            longest = _select(report["music"]["longest_tracks"], ("artist", "title", "plays", "duration"))
            lines += ["### Longest listens", "", _markdown_table(longest), ""]
        if report["music"]["top_genres"]:
            genres = _select(report["music"]["top_genres"], ("genre", "plays", "duration"))
            lines += ["### Top genres", "", _markdown_table(genres), ""]
        if report["music"]["unknown_artist_plays"]:
            lines += [f"{report['music']['unknown_artist_plays']:,} music plays had no artist metadata.", ""]

        discoveries = report["music"]["new_artists"]
        lines += [
            "### First appearances",
            "",
            f"{discoveries['count']:,} artists first appeared in the matched history this year.",
            "",
        ]
        if discoveries["top"]:
            new_artists = _select(discoveries["top"], ("artist", "plays", "duration", "tracks"))
            lines += [_markdown_table(new_artists), ""]

    lines += ["## Audiobooks", ""]
    if not category_totals[CATEGORY_AUDIOBOOKS]["plays"]:
        lines += ["_No audiobook plays matched this period._", ""]
    else:
        audiobook_summary = (
            f"{category_totals[CATEGORY_AUDIOBOOKS]['plays']:,} plays across "
            f"{category_totals[CATEGORY_AUDIOBOOKS]['duration']} from "
            f"{report['audiobooks']['books']:,} books."
        )
        lines += [
            audiobook_summary,
            "",
            "### Top books",
            "",
            _markdown_table(_select(report["audiobooks"]["top_books"], ("book", "plays", "duration"))),
            "",
        ]

    if category_totals[CATEGORY_PODCASTS]["plays"]:
        podcast_summary = (
            f"{category_totals[CATEGORY_PODCASTS]['plays']:,} plays across "
            f"{category_totals[CATEGORY_PODCASTS]['duration']}."
        )
        lines += [
            "## Podcasts",
            "",
            podcast_summary,
            "",
            _markdown_table(_select(report["podcasts"]["top_tracks"], ("title", "artist", "plays", "duration"))),
            "",
        ]

    rhythm = report["listening_rhythm"]
    monthly_max = max((row["seconds"] for row in rhythm["months"]), default=0)
    months = [
        {
            "month": row["month"],
            "plays": row["plays"],
            "duration": row["duration"],
            "bar": _bar(row["seconds"], monthly_max),
        }
        for row in rhythm["months"]
    ]
    lines += ["## Listening rhythm", "", "### By month", "", _markdown_table(months), ""]
    if rhythm["peak_hours"]:
        peak_hours = _select(rhythm["peak_hours"], ("hour", "plays", "duration"))
        lines += ["### Peak hours", "", _markdown_table(peak_hours), ""]
    if rhythm["busiest_day"]:
        busiest_day = (
            f"- Busiest day: **{rhythm['busiest_day']['date']}** "
            f"({rhythm['busiest_day']['plays']:,} plays, {rhythm['busiest_day']['duration']})"
        )
        lines += [busiest_day]
    streak = rhythm["longest_streak"]
    if streak["days"]:
        lines += [f"- Longest daily streak: **{streak['days']:,} days** ({streak['start']} to {streak['end']})"]
    session = rhythm["longest_session"]
    if session:
        lines += [f"- Longest session: **{session['duration']}** starting {session['start']}"]
    lines += [""]

    previous = report["comparison"]
    lines += [
        f"## Compared with {previous['previous_year']}",
        "",
        f"_{previous['period']['start']} to {previous['period']['end']}_",
        "",
    ]
    previous_overall = previous.get("overall", {})
    if previous_overall.get("plays"):
        comparison = []
        for category in CATEGORIES:
            current = category_totals[category]
            old = previous["category_totals"][category]
            comparison.append(
                {
                    "category": category.title(),
                    "plays": current["plays"],
                    "previous plays": old["plays"],
                    "listening time": current["duration"],
                    "previous time": old["duration"],
                }
            )
        lines += [_markdown_table(comparison), ""]
        if previous_overall["plays"] < MIN_COMPARABLE_PLAYS:
            note = (
                f"_The previous period has only {previous_overall['plays']:,} matched plays, "
                "so this comparison is incomplete._"
            )
            lines += [note, ""]
    else:
        lines += ["_No matched plays in the previous period._", ""]

    return "\n".join(lines).rstrip() + "\n"


def _select(rows: list[dict], keys: tuple[str, ...]) -> list[dict]:
    return [{key: row.get(key, "") for key in keys} for row in rows]


def _format_cell(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _markdown_table(rows: list[dict]) -> str:
    if not rows:
        return ""

    keys = list(rows[0])
    headers = [key.replace("_", " ").title() for key in keys]
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in keys) + " |"]
    lines.extend("| " + " | ".join(_format_cell(row.get(key, "")) for key in keys) + " |" for row in rows)
    return "\n".join(lines)


def render_text(report: dict) -> None:
    year = report["year"]
    period = report["period"]
    overall = report["overall"]
    category_totals = report["category_totals"]

    print(f"{year} Year in Review")
    print("=" * len(f"{year} Year in Review"))
    print(f"{period['start']} to {period['end']}\n")

    print("At a glance")
    glance = _glance_rows(report)
    printing.table(glance)
    if overall["unmatched_plays"]:
        print(
            "  Only completed plays that still match a media row are included; "
            f"{overall['unmatched_plays']:,} history plays could not be matched."
        )

    print("\nMusic")
    if not category_totals[CATEGORY_MUSIC]["plays"]:
        print("  No music plays matched this period.")
    else:
        print("  Top artists")
        printing.table(_select(report["music"]["top_artists"], ("artist", "plays", "duration", "tracks")))
        by_time = report["music"]["top_artists_by_time"]
        if by_time:
            print(f"  Most listening time: {by_time[0]['artist']} ({by_time[0]['duration']}).")
        if report["music"]["top_albums"]:
            print("\n  Top albums")
            printing.table(_select(report["music"]["top_albums"], ("album", "artist", "plays", "duration")))
        print("\n  Most replayed tracks")
        replayed = _select(report["music"]["most_replayed_tracks"], ("artist", "title", "plays", "duration"))
        if replayed:
            printing.table(replayed)
        else:
            print("  No track was played more than once.")
        if report["music"]["longest_tracks"]:
            print("\n  Longest listens")
            printing.table(_select(report["music"]["longest_tracks"], ("artist", "title", "plays", "duration")))
        if report["music"]["top_genres"]:
            print("\n  Top genres")
            printing.table(_select(report["music"]["top_genres"], ("genre", "plays", "duration")))
        if report["music"]["unknown_artist_plays"]:
            print(f"  {report['music']['unknown_artist_plays']:,} music plays had no artist metadata.")

        discoveries = report["music"]["new_artists"]
        print(
            f"\n  First appearances: {discoveries['count']:,} artists first appeared in the matched history this year."
        )
        if discoveries["top"]:
            printing.table(_select(discoveries["top"], ("artist", "plays", "duration", "tracks")))

    print("\nAudiobooks")
    if not category_totals[CATEGORY_AUDIOBOOKS]["plays"]:
        print("  No audiobook plays matched this period.")
    else:
        print(
            f"  {category_totals[CATEGORY_AUDIOBOOKS]['plays']:,} plays across "
            f"{category_totals[CATEGORY_AUDIOBOOKS]['duration']} from {report['audiobooks']['books']:,} books."
        )
        printing.table(_select(report["audiobooks"]["top_books"], ("book", "plays", "duration")))

    if category_totals[CATEGORY_PODCASTS]["plays"]:
        print("\nPodcasts")
        print(
            f"  {category_totals[CATEGORY_PODCASTS]['plays']:,} plays across "
            f"{category_totals[CATEGORY_PODCASTS]['duration']}."
        )
        printing.table(_select(report["podcasts"]["top_tracks"], ("title", "artist", "plays", "duration")))

    rhythm = report["listening_rhythm"]
    monthly_max = max((row["seconds"] for row in rhythm["months"]), default=0)
    months = [
        {
            "month": row["month"],
            "plays": row["plays"],
            "duration": row["duration"],
            "bar": _bar(row["seconds"], monthly_max),
        }
        for row in rhythm["months"]
    ]
    print("\nListening rhythm")
    print("  By month")
    printing.table(months)
    if rhythm["peak_hours"]:
        print("\n  Peak hours")
        printing.table(_select(rhythm["peak_hours"], ("hour", "plays", "duration")))
    if rhythm["busiest_day"]:
        print(
            f"\n  Busiest day: {rhythm['busiest_day']['date']} "
            f"({rhythm['busiest_day']['plays']:,} plays, {rhythm['busiest_day']['duration']})"
        )
    streak = rhythm["longest_streak"]
    if streak["days"]:
        print(f"  Longest daily streak: {streak['days']:,} days ({streak['start']} to {streak['end']})")
    session = rhythm["longest_session"]
    if session:
        print(f"  Longest session: {session['duration']} starting {session['start']}")

    previous = report["comparison"]
    print(f"\nCompared with {previous['previous_year']} ({previous['period']['start']} to {previous['period']['end']})")
    previous_overall = previous.get("overall", {})
    if previous_overall.get("plays"):
        comparison = []
        for category in CATEGORIES:
            current = category_totals[category]
            old = previous["category_totals"][category]
            comparison.append(
                {
                    "category": category.title(),
                    "plays": current["plays"],
                    "previous plays": old["plays"],
                    "listening time": current["duration"],
                    "previous time": old["duration"],
                }
            )
        printing.table(comparison)
        if previous_overall["plays"] < MIN_COMPARABLE_PLAYS:
            print(
                f"  The previous period has only {previous_overall['plays']:,} matched plays, "
                "so this comparison is incomplete."
            )
    else:
        print("  No matched plays in the previous period.")


def year_review() -> None:
    args = parse_args()
    try:
        report = build_report(args.database, args.year, top_n=args.top)
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        log.error("The database does not have the media and history tables needed for a year review.")
        raise SystemExit(1) from None

    if args.format == "json":
        print(json.dumps(report, indent=2, ensure_ascii=False))
    elif args.format == "markdown":
        print(render_markdown(report), end="")
    else:
        render_text(report)
