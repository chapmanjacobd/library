import argparse, functools, importlib.util, os, random, re, sqlite3, sys, textwrap, typing
from pathlib import Path
from shutil import which

from library.utils import (
    arg_utils,
    argparse_utils,
    consts,
    db_utils,
    duck_utils,
    iterables,
    nums,
    objects,
    processes,
    shell_utils,
    sql_utils,
    web,
)
from library.utils.arg_utils import override_sort, parse_ambiguous_sort
from library.utils.consts import (
    DEFAULT_FILE_ROWS_READ_LIMIT,
    PROFILE_CHOICES,
    SC,
    SCAN_MEDIA_TYPES,
    DBType,
)
from library.utils.log_utils import log

EPOCH_MILLISECONDS_THRESHOLD = 1e11


def get_caller_name():
    import inspect

    frame = inspect.currentframe()
    while frame:
        frame = frame.f_back

        if frame is None:
            return "No parse_args()"
        elif frame.f_code.co_name == "parse_args":
            frame = frame.f_back
            return frame.f_code.co_name  # type: ignore
    return None


def parser_has_option(parser, option_string: str) -> bool:
    return any(
        option_string in action.option_strings for action in parser._actions  # ruff: ignore[private-member-access]
    )


def get_argparse_defaults(parser):
    defaults = {}
    for action in parser._actions:  # ruff: ignore[private-member-access]
        if not action.required and action.default is not None and action.dest != "help":
            default = action.default
            if action.type is not None:
                default = action.type(default)
            defaults[action.dest] = default
    return defaults


def _validate_request_delay(args, parser):
    if not hasattr(args, "request_delay"):
        return {}
    request_delay = args.request_delay
    if request_delay < 0:
        parser.error("--request-delay must be >= 0")
    derived_max = args.request_delay_max is None
    if derived_max:
        args.request_delay_max = request_delay + web.DEFAULT_REQUEST_DELAY_MAX_OFFSET
    if args.request_delay_max < 0:
        parser.error("--request-delay-max must be >= 0")
    if args.request_delay_max < request_delay:
        parser.error("--request-delay-max must be >= --request-delay")
    if derived_max:
        return {"request_delay_max": args.request_delay_max}
    return {}


def args_post(args, parser, create_db=False, connect_db=True):
    args.ext = tuple(s.lstrip(".").lower() for s in args.ext)
    parser_defaults = get_argparse_defaults(parser) | _validate_request_delay(args, parser)
    args.defaults = {k: v for k, v in args.__dict__.items() if parser_defaults.get(k, None) == v}
    settings = {
        k: v
        for k, v in args.__dict__.items()
        if k not in ["database", "verbose", "defaults", *list(args.defaults.keys())]
    }
    args.extractor_config = {
        k: v
        for k, v in settings.items()
        if k not in ["db", "paths", "actions", "backfill_pages", "cookie"]
    } | (getattr(args, "extractor_config", None) or {})

    log_args = objects.dict_filter_bool(settings)
    if log_args:
        max_v = 140
        log.info(
            {
                k: (
                    v
                    if len(str(v)) < max_v
                    else textwrap.shorten(str(v), max_v, placeholder=f"[{iterables.safe_len(v)} items]")
                )
                for k, v in log_args.items()
            }
        )

    args.action = (get_caller_name() or "").replace("_", "-")
    args._duckdb_read_only = args.action in duck_utils.READ_ONLY_ACTIONS

    if getattr(args, "db", None):
        args.database = args.db
    if getattr(parser, "database_required", False) and not getattr(args, "database", None):
        parser.error("the following arguments are required: DATABASE (or --db)")

    if create_db:
        if getattr(args, "simulate", False):
            args.db = db_utils.connect(args, memory=True)
        else:
            is_duckdb = duck_utils.is_duckdb_path(args.database)
            if not is_duckdb:
                Path(args.database).touch()
            args.db = db_utils.connect(args, create=True)
            if not is_duckdb:
                try:
                    with args.db.conn:  # type: ignore
                        args.db.conn.execute("PRAGMA application_id = 0x" + bytes("XKLB", "ASCII").hex())  # type: ignore
                except sqlite3.OperationalError:
                    pass
    elif connect_db and getattr(args, "database", False):
        args.db = db_utils.connect(args)

    if getattr(args, "timeout", False):
        processes.timeout(args.timeout)

    if getattr(args, "cols", False):
        args.cols = list(iterables.flatten([s.split(",") for s in args.cols]))

    if getattr(args, "print_limit", False):
        if args.print_limit.lower() in ("inf", "all"):
            args.print_limit = None
        else:
            args.print_limit = int(args.print_limit)


def printing(parser):
    printing = parser.add_argument_group("Printing")
    printing.add_argument("--to-json", action="store_true", help="Write JSONL to stdout")
    printing.add_argument(
        "--cols", "--columns", "--fields", nargs="+", help="Include specific column(s) when printing"
    )
    printing.add_argument(
        "--print",
        "-p",
        default="",
        const="p",
        nargs="?",
        help="""Print instead of play, or format each row with a template

--print '%%(path)s\\t%%(title)s'  # print selected fields

Printing modes
-p    # print as a table
-p a  # print an aggregate report
-p b  # print a big-dirs report (see library folder large -h for more info)
-p e  # exclude paths which do not exist on-disk
-p f  # print fields (defaults to path; useful for piping to utilities like xargs or GNU Parallel)
-p d  # mark deleted
-p w  # mark watched

When a printing mode is explicitly set then all rows will be fetched unless --limit is explicitly set

Some printing modes can be combined
-p df  # print fields for piping into another program and mark as deleted
-p fe  # print fields which exist on-disk
-p bf  # print fields from big-dirs report""",
    )
    printing.add_argument("--list", action="store_const", dest="print", const="p", help="Print matching rows as a table")
    printing.add_argument("--aggregate", action="store_const", dest="print", const="a", help="Print an aggregate report")
    printing.add_argument(
        "--print-limit",
        "--preview-limit",
        "--table-limit",
        "-pL",
        "-Lp",
        default=str(consts.DEFAULT_TABLE_LIMIT),
        help="Max rows to print for table",
    )
    printing.add_argument(
        "--no-url-decode",
        "--skip-url-decode",
        action="store_true",
        help="Skip URL-decoding/unquoting when printing URLs",
    )
    if not parser_has_option(parser, "--exists"):
        printing.add_argument(
            "--exists",
            action="store_true",
            help="Filter out files which do not exist on-disk before printing",
        )


def get_compact_print_args(args) -> str:
    print_args = getattr(args, "print", "") or ""
    return "" if "%(" in print_args else print_args


def debug(parent_parser):
    parser = parent_parser.add_argument_group("Global options")
    parser.add_argument(
        "--config",
        metavar="TOML",
        help="Load default options from a TOML config file (default: ~/.config/library/config.toml)",
    )
    parser.add_argument("--no-config", action="store_true", help="Ignore the default TOML config file")
    parser.add_argument(
        "--verbose",
        "-v",
        action="count",
        default=0,
        help="""Control the level of logging verbosity
-v     # info
-vv    # debug
-vvv   # debug, with SQL query printing
-vvvv  # debug, with external libraries logging""",
    )
    parser.add_argument("--no-pdb", action="store_true", help="Exit immediately on error. Never launch debugger")
    parser.add_argument("--timeout", "-T", metavar="TIME", help="Quit after N minutes")
    parser.add_argument(
        "--timeout-size",
        "--sizeout",
        "--limit-size",
        "-LS",
        "-TS",
        metavar="SIZE",
        help="Quit after processing N bytes",
    )
    parser.add_argument("--threads", type=int, help="Load N files in parallel")
    parser.add_argument("--same-file-threads", type=int, default=1, help="Read the same file N times in parallel")
    parser.add_argument(
        "--ext",
        "--exts",
        "--extensions",
        "-e",
        default=[],
        action=argparse_utils.ArgparseList,
        help="Include only specific file extensions",
    )
    parser.add_argument("--simulate", "--dry-run", action="store_true")
    parser.add_argument("--no-confirm", "--yes", "-y", action="store_true")
    printing(parent_parser)


def capability_soft_delete(parent_parser):
    parser = parent_parser.add_argument_group("Modify Metadata")
    parser.add_argument(
        "--mark-deleted", "--soft-delete", action="store_true", help="Mark matching rows as deleted (soft-delete)"
    )
    parser.add_argument("--mark-watched", action="store_true", help="Mark matching rows as watched")
    parser.add_argument("--delete-rows", action="store_true", help="Delete matching rows from database table")


def capability_delete(parent_parser):
    parser = parent_parser.add_argument_group("Delete Files")
    parser.add_argument(
        "--override-trash", "--override-rm", "--trash-cmd", default="trash", help="Custom trash command"
    )
    parser.add_argument(
        "--delete-files",
        "--trash",
        "--rm",
        action="store_true",
        help="Delete matching files from filesystem",
    )


def database(parent_parser, *, soft_delete=True):
    parser = parent_parser.add_argument_group("Database")
    parser.add_argument("--db", "-db", metavar="DATABASE", help="SQLite database to query (overrides DATABASE)")
    positional = parser.add_argument("database", metavar="DATABASE")
    positional.database_positional = True
    parent_parser.database_required = True
    if soft_delete:
        capability_soft_delete(parent_parser)
    capability_delete(parent_parser)


def database_optional(parent_parser, *, soft_delete=True):
    parser = parent_parser.add_argument_group("Database")
    parser.add_argument("--db", "-db", dest="database", metavar="DATABASE", help="SQLite database to query")
    parent_parser.set_defaults(db=None)
    parent_parser.database_required = False
    if soft_delete:
        capability_soft_delete(parent_parser)
    capability_delete(parent_parser)


def paths_or_stdin(parent_parser, required=True, destination=False):
    parser = parent_parser.add_argument_group("Paths")
    parent_parser.set_defaults(prog=parent_parser.prog)
    parser.add_argument("--from-json", "--json", action="store_true", help="Read JSON or JSONL from stdin")

    if destination:
        parser.add_argument("paths", nargs="+", action=argparse_utils.ArgparseArgsOrStdin)
    else:
        parser.add_argument(
            "paths",
            nargs="*",
            default=argparse_utils.STDIN_DASH if required else None,
            action=argparse_utils.ArgparseArgsOrStdin,
        )


def database_paths_post(args, default_paths: list[str] | None = None) -> None:
    if args.database:
        args.include.extend(args.paths or [])
        args.paths = []
    elif not args.paths:
        # Only consume stdin when it is redirected; an interactive command with a
        # path default should not block waiting for paths the user expects to default instead.
        if sys.stdin is not None and not sys.stdin.isatty():
            args.paths = argparse_utils.read_stdin(getattr(args, "prog", None))
        args.paths = args.paths or default_paths


def add_processed_filter(parent_parser):
    parent_parser.add_argument(
        "--processed",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Filter media by processed status (AV1 video, Opus audio, AVIF, SRT, or VTT)",
    )


def sql_fs(parent_parser):
    parse_fs = parent_parser.add_argument_group("FileSystemDB SQL")
    parse_fs.add_argument(
        "--limit",
        "--queue",
        "-n",
        "-l",
        "-L",
        help="""Set play queue size
-L inf  # no limit
-L 10   # 10 files
(default: 120 media, 480 images, 7 links, 7200 downloads)""",
    )
    parse_fs.add_argument(
        "--offset",
        help="""Skip files which would have been in the queue
--offset 10  # skip 10 files""",
    )
    parse_fs.add_argument(
        "--sort",
        "-u",
        nargs="+",
        default=[],
        help="""Choose media play order
--sort duration   # play shortest media first
-u duration desc  # play longest media first

You can use multiple SQL ORDER BY expressions
-u 'subtitle_count > 0 desc' # play media that has at least one subtitle first

Prioritize large-sized media
--sort 'ntile(10000) over (order by size/duration) desc'
-u 'ntile(100) over (order by size) desc'

Sort by count of media with the same-X column (default DESC: most common to least common value)
-u same-duration
-u same-title
-u same-size
-u same-width, same-height ASC, same-fps
-u same-time_uploaded same-view_count same-upvote_ratio""",
    )
    parse_fs.add_argument(
        "--random",
        "-r",
        action="store_true",
        help="Sort by random and use performance hacks to make SQLite faster for large databases",
    )

    parse_fs.add_argument("--playlists", nargs="+", action="extend", default=[], help="Include media by playlist URLs")

    parse_fs.add_argument(
        "--where",
        "-w",
        nargs="+",
        action="extend",
        default=[],
        help="""Constrain media by arbitrary SQL expressions
--where audio_count = 2  # media which have two audio tracks
-w "language = 'eng'"    # media which have an English language tag (this could be audio _or_ subtitle)
-w subtitle_count=0      # media that doesn't have subtitles""",
    )
    parse_fs.add_argument("--fts", action=argparse.BooleanOptionalAction, default=True, help="Full Text Search mode")
    parse_fs.add_argument(
        "--include",
        "--search",
        "-s",
        nargs="+",
        action="extend",
        default=[],
        help="""Include files via search
-s happy  # path, title, or tags must match "happy"

In --fts mode (default):

Use fts syntax to search specific columns:
-s 'path : mad max'
-s "path : 'mad max'" # add "quotes" to be more strict

In --no-fts mode:

Use --where to search specific columns:
--no-fts -w 'path like "%%happy%%"'

Double spaces are equal to one space:
--no-fts -s "  ost"        # will match OST and not ghost
--no-fts -s toy story      # will match '/folder/toy/something/story.mp3'
--no-fts -s "toy  story"   # will match more strictly '/folder/toy story.mp3'""",
    )
    parse_fs.add_argument(
        "--exclude",
        "-E",
        nargs="+",
        action="extend",
        default=[],
        help="""Exclude files via search
-E sad  # path, title, or tags must not match "sad"
-w 'path not like "%%sad%%"'""",
    )
    parse_fs.add_argument(
        "--exact",
        action="store_true",
        help="""Not useful except when searching paths and excluding subpaths
-s https://files/2024/ --exact  # when you want to match the folder but not its contents""",
    )
    parse_fs.add_argument(
        "--flexible-search",
        "--or",
        "--flex",
        action="store_true",
        help="""Allow results which match only one search term
-s one two --or  # results will include /one/file.mkv and /two/file.mka
-s one two       # results will only include /one/two.mkv""",
    )
    parse_fs.add_argument(
        "--no-url-encode-search",
        action="store_true",
        help="Skip URL-encode for --include/--exclude",
    )

    parse_fs.add_argument("--online-media-only", "--online", action="store_true", help="Exclude local media")
    parse_fs.add_argument("--local-media-only", "--local", action="store_true", help="Exclude online media")

    parse_fs.add_argument(
        "--sizes",
        "--size",
        "-S",
        action="append",
        help="""Constrain media to file sizes (uses the same syntax as fd-find)
-S 6           # 6 MB exactly (not likely)
-S-6           # less than 6 MB
-S+6           # more than 6 MB
-S 6%%10       # 6 MB ±10 percent (between 5 and 7 MB)
-S+5GB -S-7GB  # between 5 and 7 GB""",
    )
    parse_fs.add_argument(
        "--bitrates",
        "-b",
        action="append",
        help="""Constrain media to bitrates
-b 6           # 6 Mbps exactly (not likely)
-b-6           # less than 6 Mbps
-b+6           # more than 6 Mbps
-b 6%%10       # 6 Mbps ±10 percent (between 5 and 7 Mbps)
-b+50KB -b-700KB  # between 50 and 700 kbit/s""",
    )

    parse_fs.add_argument(
        "--hide-deleted", action=argparse.BooleanOptionalAction, default=True, help="Exclude deleted files from results"
    )
    parse_fs.add_argument(
        "--only-deleted", "--deleted", action="store_true", help="Include only deleted files in results"
    )

    parse_fs.add_argument(
        "--time-created",
        action="append",
        default=[],
        help="""Constrain media by time_created
    --time-created='-3 days' (newer than)
    --time-created='+3 days' (older than)""",
    )
    parse_fs.add_argument(
        "--created-within",
        action="append",
        default=[],
        help="""Constrain media by time_created (newer than)
--created-within '3 days'""",
    )
    parse_fs.add_argument(
        "--created-before",
        action="append",
        default=[],
        help="""Constrain media by time_created (older than)
--created-before '3 years'""",
    )

    parse_fs.add_argument(
        "--time-modified",
        action="append",
        default=[],
        help="""Constrain media by time_modified
    --time-modified='-3 days' (newer than)
    --time-modified='+3 days' (older than)""",
    )
    parse_fs.add_argument(
        "--modified-within",
        "--changed-within",
        action="append",
        default=[],
        help="""Constrain media by time_modified (newer than)
--modified-within '3 days'""",
    )
    parse_fs.add_argument(
        "--modified-before",
        "--changed-before",
        action="append",
        default=[],
        help="""Constrain media by time_modified (older than)
--modified-before '3 years'""",
    )

    parse_fs.add_argument(
        "--deleted-within",
        action="append",
        default=[],
        help="""Constrain media by time_deleted (newer than)
--deleted-within '3 days'""",
    )
    parse_fs.add_argument(
        "--deleted-before",
        action="append",
        default=[],
        help="""Constrain media by time_deleted (older than)
--deleted-before '3 years'""",
    )
    parse_fs.add_argument(
        "--time-deleted",
        action="append",
        default=[],
        help="""Constrain media by time_deleted
--time-deleted='-3 days' (newer than)
--time-deleted='+3 days' (older than)""",
    )
    parse_fs.add_argument(
        "--downloaded-within",
        action="append",
        default=[],
        help="""Constrain media by time_downloaded (newer than)
--downloaded-within '3 days'""",
    )
    parse_fs.add_argument(
        "--downloaded-before",
        action="append",
        default=[],
        help="""Constrain media by time_downloaded (older than)
--downloaded-before '3 years'""",
    )

    parse_media = parent_parser.add_argument_group("MediaDB SQL")
    parse_media.add_argument(
        "--portrait",
        action="store_true",
        help="""Constrain media to portrait orientation video
-w 'width<height' # equivalent""",
    )
    parse_media.add_argument("--no-video", "-vn", action="store_true", help="Exclude media which have video streams")
    parse_media.add_argument("--no-audio", "-an", action="store_true", help="Exclude media which have audio streams")
    parse_media.add_argument(
        "--no-subtitles",
        "--no-subtitle",
        "--no-subs",
        "--nosubs",
        "-sn",
        action="store_true",
        help="Exclude media which have subtitle streams",
    )
    parse_media.add_argument(
        "--subtitles", "--subtitle", "-sy", action="store_true", help="Include only media which have subtitle streams"
    )

    parse_media.add_argument(
        "--played-within",
        help="""Constrain media by time_last_played (newer than)
--played-within '3 days'""",
    )
    parse_media.add_argument(
        "--played-before",
        help="""Constrain media by time_last_played (older than)
--played-before '3 years'""",
    )

    parse_media.add_argument(
        "--partial",
        "-P",
        "--previous",
        "--recent",
        default=False,
        const="n",
        nargs="?",
        help="""Play recent partially-watched videos
--partial       # play newest first
--partial old   # play oldest first
-P o            # equivalent

-P p            # sort by percent remaining
-P t            # sort by time remaining
-P s            # skip partially watched (only show unseen)

The default time used is "last-viewed" (ie. the most recent time you closed the video)
If you want to use the "first-viewed" time (ie. the very first time you opened the video)
-P f            # use watch_later file creation time instead of modified time

You can combine most of these options, though some will override others
-P fo           # using the time you first played, play the oldest videos first
-P pt           # weighted remaining (percent * time remaining)

Print media you have partially viewed with mpv
--partial -p
-P -p          # equivalent
--partial -pa  # print an aggregate report of partially watched files""",
    )

    parse_media.add_argument(
        "--duration",
        "-d",
        action="append",
        help="""Constrain media to duration
-d 6       # 6 mins exactly
-d-6       # less than 6 mins
-d+6       # more than 6 mins
-d 6%%10    # 6 mins ±10 percent (between 5 and 7 mins)
-d+5 -d-7  # between 5 and 7 mins""",
    )
    parse_media.add_argument(
        "--duration-from-size",
        action="append",
        help="""Constrain media to duration of videos which match any size constraints
--duration-from-size +3300MB -u 'duration desc, size desc'""",
    )


def parse_args_limit(args):
    if not args.limit:
        if not any(
            [
                args.print and len(args.print.replace("p", "")) > 0,
                getattr(args, "partial", False),
                getattr(args, "lower", False),
                getattr(args, "upper", False),
            ],
        ):
            if args.action in (SC.media, SC.listen, SC.watch, SC.read):
                args.limit = consts.DEFAULT_PLAY_QUEUE
            elif args.action == SC.view:
                args.limit = consts.DEFAULT_PLAY_QUEUE * 4
            elif args.action == SC.history:
                args.limit = 10
            elif args.action == SC.links_open:
                args.limit = consts.DEFAULT_OPEN_LIMIT
            elif args.action == SC.download:
                args.limit = consts.DEFAULT_PLAY_QUEUE * 60
            elif args.action == SC.tabs_open:
                args.limit = None
    elif args.limit.lower() in ("inf", "all"):
        args.limit = None
    else:
        args.limit = int(args.limit)


def parse_args_sort(args, columns, table_prefix="m.") -> tuple[str, list[str]]:
    sort_list = []
    select_list = []
    if args.sort:
        combined_sort = parse_ambiguous_sort(args.sort)

        for s in combined_sort:
            if s.startswith("same-"):
                var = s[len("same-") :]
                direction = "DESC"
                if var.lower().endswith((" asc", " desc")):
                    var, direction = var.split(" ")

                select_list.append(
                    f"CASE WHEN {var} IS NULL THEN NULL ELSE COUNT(*) OVER (PARTITION BY {var}) END AS same_{var}_count",
                )
                sort_list.append(f"same_{var}_count {direction}")
            else:
                sort_list.append(s)

    # switching between videos with and without subs is annoying
    subtitle_count = "=0"
    if random.random() < getattr(args, "subtitle_mix", consts.DEFAULT_SUBTITLE_MIX):
        # bias slightly toward videos with subtitles
        subtitle_count = ">0"

    sorts = [
        "play_count" if "play_count" in sort_list else None,
        "random" if getattr(args, "random", False) else None,
        "rank" if sort_list and "rank" in sort_list else None,
        "video_count > 0 desc" if "video_count" in columns and args.action == SC.watch else None,
        "audio_count > 0 desc" if "audio_count" in columns else None,
        table_prefix + "path like 'http%'",
        "width < height desc" if "width" in columns and getattr(args, "portrait", False) else None,
        (
            f"subtitle_count {subtitle_count} desc"
            if "subtitle_count" in columns
            and args.action == SC.watch
            and not any(
                [
                    args.print,
                    consts.PYTEST_RUNNING,
                    "subtitle_count" in " ".join(args.where),
                    args.limit != consts.DEFAULT_PLAY_QUEUE,
                ],
            )
            else None
        ),
        *(sort_list or []),
        "play_count, playhead desc, time_last_played" if args.action in (SC.media, SC.listen, SC.watch) else None,
        "duration desc" if args.action in (SC.media, SC.listen, SC.watch) and args.include else None,
        "size desc" if args.action in (SC.media, SC.listen, SC.watch) and args.include else None,
        table_prefix + "title IS NOT NULL desc" if "title" in columns else None,
        table_prefix + "path",
    ]

    sort = list(filter(bool, sorts))
    sort = [override_sort(s) for s in sort]
    sort = ",".join(sort)
    return sort.replace(",,", ","), select_list


def _normalize_include_paths(args):
    if len(args.include) == 1:
        if args.include == ["."]:
            args.include = [str(Path().cwd().resolve())]
        elif os.sep in args.include[0]:
            args.include[0] = shell_utils.resolve_existing_path(args.include[0])


def _encode_terms(terms):
    from library.utils.path_utils import safe_unquote
    from library.utils.web import url_encode

    encoded_terms = []
    for term in terms:
        if not term.startswith("http"):
            encoded_terms.append(term)
            continue
        variants = {term, url_encode(term), safe_unquote(term)}
        encoded_terms.append(list(variants) if len(variants) > 1 else term)
    return encoded_terms


def _encode_search_terms(args, *, normalize_paths: bool = True):
    if args.to_json:
        args.print = "p"
    args.include += getattr(args, "search", [])
    if normalize_paths:
        _normalize_include_paths(args)
    if not args.no_url_encode_search:
        args.include = _encode_terms(args.include)
        args.exclude = _encode_terms(args.exclude)


def _prepare_sql_filters(args, m_columns):
    args.filter_sql = []
    args.aggregate_filter_sql = []
    args.filter_bindings = {}

    aggregate_filter_columns = ["time_first_played", "time_last_played", "play_count", "playhead"]
    args.filter_sql.extend(" AND " + w for w in args.where if not any(a in w for a in aggregate_filter_columns))
    args.aggregate_filter_sql.extend(" AND " + w for w in args.where if any(a in w for a in aggregate_filter_columns))

    if args.ext:
        or_conditions = [f"m.path like '%.{ext}'" for ext in args.ext]
        args.filter_sql.append(f" AND ({' OR '.join(or_conditions)})")

    if args.local_media_only:
        args.filter_sql.append("AND m.path not LIKE 'http%'")
        if args.db and "time_downloaded" in m_columns:
            args.filter_sql.append("AND COALESCE(time_downloaded,1) != 0")

    if args.online_media_only:
        args.filter_sql.append("AND m.path LIKE 'http%'")
        if args.db and "time_downloaded" in m_columns:
            args.filter_sql.append("AND COALESCE(time_downloaded,0) = 0")

    if args.sizes:
        sql_sizes = sql_utils.parse_human_to_sql(nums.human_to_bytes, "size", args.sizes)
        args.filter_sql.append(" and size IS NOT NULL " + sql_sizes)
    if args.bitrates:
        sql_bitrates = sql_utils.parse_human_to_sql(nums.human_to_bits, "size*8/duration", args.bitrates)
        args.filter_sql.append(" and size IS NOT NULL " + sql_bitrates)


def _append_time_sql_filters(args):
    for value in args.time_created:
        if value.startswith("+"):
            args.created_before.append(value.lstrip("+"))
        else:
            args.created_within.append(value.lstrip("-"))

    for value in args.time_modified:
        if value.startswith("+"):
            args.modified_before.append(value.lstrip("+"))
        else:
            args.modified_within.append(value.lstrip("-"))

    time_filters = (
        ("created_within", "time_created", ">="),
        ("created_before", "time_created", "<"),
        ("modified_within", "time_modified", ">="),
        ("modified_before", "time_modified", "<"),
        ("deleted_within", "time_deleted", ">="),
        ("deleted_before", "time_deleted", "<"),
        ("downloaded_within", "time_downloaded", ">="),
        ("downloaded_before", "time_downloaded", "<"),
    )
    for attribute, column, operator in time_filters:
        for value in getattr(args, attribute):
            args.filter_sql.append(
                f"and m.{column} {operator} cast(STRFTIME('%s', datetime( 'now', '-{nums.sql_human_time(value)}')) as int)",
            )

    for value in args.time_deleted:
        threshold = f"cast(STRFTIME('%s', datetime( 'now', '-{nums.sql_human_time(value.lstrip('+-'))}')) as int)"
        operator = "<" if value.startswith("+") else ">="
        args.filter_sql.append(f"and (COALESCE(m.time_deleted,0) = 0 or m.time_deleted {operator} {threshold})")


def _append_media_sql_filters(args):
    if getattr(args, "keep_dir", False):
        args.keep_dir = str(Path(args.keep_dir).expanduser())

        if os.path.isabs(args.keep_dir):
            if os.path.exists(args.keep_dir):
                keep_path = Path(args.keep_dir).resolve()
                args.filter_sql.append("and path not like :keep_dir")
                args.filter_bindings["keep_dir"] = f"{keep_path}{os.sep}%"
        else:
            args.filter_sql.append("and path not like :keep_dir")
            args.filter_bindings["keep_dir"] = (
                f"%{os.sep}{args.keep_dir.lstrip(':/').strip(os.sep)}{os.sep}%"
            )

    media_filters = {
        "no_video": " and video_count=0 ",
        "no_audio": " and audio_count=0 ",
        "subtitles": " and subtitle_count>0 ",
        "no_subtitles": " and subtitle_count=0 ",
    }
    for attribute, sql in media_filters.items():
        if getattr(args, attribute):
            args.filter_sql.append(sql)


def _append_playback_sql_filters(args):
    if args.played_within:
        args.aggregate_filter_sql.append(
            f"and time_last_played >= cast(STRFTIME('%s', datetime( 'now', '-{nums.sql_human_time(args.played_within)}')) as int) ",
        )
    if args.played_before:
        args.aggregate_filter_sql.append(
            f"and time_last_played < cast(STRFTIME('%s', datetime( 'now', '-{nums.sql_human_time(args.played_before)}')) as int) ",
        )

    if args.partial:
        args.aggregate_filter_sql.append(
            "AND COALESCE(time_first_played,0) = 0 " if "s" in args.partial else "AND time_first_played>0 "
        )

    if args.duration:
        args.duration = sql_utils.parse_human_to_sql(nums.human_to_seconds, "duration", args.duration)
        args.filter_sql.append(" and duration IS NOT NULL " + args.duration)

    if args.duration_from_size:
        args.duration_from_size = sql_utils.parse_human_to_sql(nums.human_to_bytes, "size", args.duration_from_size)
        args.filter_sql.append(
            " and size IS NOT NULL and duration in (select distinct duration from media where 1=1 "
            + args.duration_from_size
            + ")",
        )


def _append_deleted_sql_filters(args, m_columns, pl_columns, table_prefix):
    if args.only_deleted:
        args.hide_deleted = False

    if args.action == SC.playlists:
        if args.db and "time_deleted" not in pl_columns:
            args.hide_deleted = False
            args.only_deleted = False
    elif args.db and "time_deleted" not in m_columns:
        args.hide_deleted = False
        args.only_deleted = False

    if "deleted" in (getattr(args, "sort_groups_by", None) or "") or "time_deleted" in " ".join(args.filter_sql):
        args.hide_deleted = False

    if args.only_deleted:
        args.filter_sql.append(f"AND COALESCE({table_prefix}time_deleted,0) > 0")
    elif args.hide_deleted:
        args.filter_sql.append(f"AND COALESCE({table_prefix}time_deleted,0) = 0")


def sql_fs_post(args, table_prefix="m.", *, normalize_paths: bool = True) -> None:
    _encode_search_terms(args, normalize_paths=normalize_paths)
    parse_args_limit(args)

    pl_columns = db_utils.columns(args, "playlists")
    args.playlists_sort, args.playlists_select = parse_args_sort(args, pl_columns)
    m_columns = db_utils.columns(args, "media")
    args.sort, args.select = parse_args_sort(args, m_columns)

    if not args.database:
        return

    _prepare_sql_filters(args, m_columns)
    _append_time_sql_filters(args)
    _append_media_sql_filters(args)
    _append_playback_sql_filters(args)
    _append_deleted_sql_filters(args, m_columns, pl_columns, table_prefix)


def mmv_folders(parent_parser):
    parser = parent_parser.add_argument_group("Folders")
    parser.add_argument(
        "--modify-depth", "-Dm", "-mD", action=argparse_utils.ArgparseSlice, help="Trim path parts from each source"
    )
    parser.add_argument("--relative", "--rel", action="store_true", help="Shortcut: --relative-to=/")
    parser.add_argument(
        "--relative-to",
        "--relative-from",
        help="""Preserve directory hierarchy
library folder merge relative-move /src/d1/ /mnt/d1/ /mnt/dest/
/src/d1/          /mnt/d1/           /mnt/dest
/mnt/dest/        /mnt/dest/         (without --relative or --relative-to)
/mnt/dest/src/d1/ /mnt/dest/mnt/d1/  --relative-to=/ (all directory hierarchy)
/mnt/dest/src/d1/ /mnt/dest/d1/      --relative-to=: (exclude commonpath)
/mnt/dest/src/d1/ /mnt/dest/         --relative-to=/mnt/d1""",
    )
    parser.add_argument("--bsd", "--rsync", action="store_true", help="BSD/rsync trailing slash behavior")
    parser.add_argument("--parent", "-P", action="store_true", help="Include parent (dirname) when merging")
    parser.add_argument(
        "--source-file-symlinks",
        choices=objects.class_enum(SourceSymlink),
        default="preserve",
        help="""How to handle symlinks to files found within source trees
preserve  preserve the link itself (default)
follow    use the link target
skip      ignore the link

Symlinks passed explicitly as source arguments are always followed""",
    )
    parser.add_argument(
        "--source-folder-symlinks",
        choices=objects.class_enum(SourceSymlink),
        default="preserve",
        help="""How to handle symlinks to folders found within source trees
preserve  preserve the link itself (default)
follow    use the link target contents
skip      ignore the link

Symlinks passed explicitly as source arguments are always followed""",
    )

    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dest-bsd", "--bsd-dest", "--dest", action="store_true", help="Destination match target mode")
    group.add_argument(
        "--dest-file",
        "--file",
        "-F",
        "--file-dest",
        "--file-destination",
        "--destination-file",
        "--no-target-directory",
        action="store_true",
        help="Destination-is-a-file mode",
    )
    group.add_argument(
        "--dest-folder",
        "--folder-dest",
        "--destination-folder",
        "--folder-destination",
        "--target-directory",
        action="store_true",
        help="Destination-is-a-folder mode",
    )
    parser.add_argument("--copy", "--cp", "-c", action="store_true", help=argparse.SUPPRESS)


def mmv_folders_post(args):
    if args.move_sizes:
        args.move_sizes = sql_utils.parse_human_to_lambda(nums.human_to_bytes, args.move_sizes)

    if args.relative_to and args.relative_to.startswith(":"):
        pass
    elif args.relative_to:
        args.relative_to = str(Path(args.relative_to).expanduser().resolve())
    elif args.relative:
        args.relative_to = "/"


def playback(parent_parser):
    parser = parent_parser.add_argument_group("Playback")
    parser.add_argument(
        "--crop",
        "--zoom",
        "--stretch",
        "--fit",
        "--fill",
        action="store_true",
        help="Crop video to fill window (useful with multiple-playback)",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Loop media after reaching end (useful for curation activities like multiple-playback)",
    )
    parser.add_argument("--fullscreen", "--fs", action=argparse.BooleanOptionalAction, help="Open videos in fullscreen")
    parser.add_argument("--pause", action="store_true", help="Start media paused")
    parser.add_argument(
        "--start",
        "-vs",
        help="""Start media at a specific time
--start 35%%  # start media playback at the time of 35%% of duration; wadsworth constant""",
    )
    parser.add_argument(
        "--end",
        "-ve",
        help="""Stop media at a specific time
--end 60%%  # stop media playback at the time of 60%% of duration; avogadro constant""",
    )
    parser.add_argument("--volume", type=float, help="Set volume level before playing")
    parser.add_argument("--mute", "-M", action="store_true", help="Start mpv muted")

    parser.add_argument("--mpv-socket", help="Use a custom mpv socket location")
    parser.add_argument(
        "--auto-seek",
        action="store_true",
        help="""Seek playback automatically
Experimental; does not work with --multiple-playback
--auto-seek --player='mpv --pause=yes --loop=yes --start=35%%'

DEPRECIATED: do instead:
function repeatdelay
    while $argv[2..-1]
        and sleep $argv[1]
    end
end
repeatdelay 1.1 xdotool key o
where 'o' is a key that seeks the amount you want in mpv""",
    )

    parser.add_argument(
        "--override-player",
        "--player",
        help='''Use a specific player
--player "vlc --vlc-opts"''',
    )
    parser.add_argument(
        "--ignore-errors",
        "--ignoreerrors",
        "-i",
        action="store_true",
        help="Continue to the next track after a playback error (eg. YouTube video deleted)",
    )

    parser.add_argument(
        "--prefetch", type=int, default=3, help="Prepare for playback by reading some file metadata before it is needed"
    )
    parser.add_argument(
        "--prefix", default="", help="Add a prefix for file paths; eg. SSHFS mount makes paths different from normal"
    )

    parser.add_argument("--folders", "--folder", action="store_true", help="Experimental escape hatch to open folder")
    parser.add_argument(
        "--folder-glob",
        "--folderglob",
        type=int,
        default=False,
        const=10,
        nargs="?",
        help="Experimental escape hatch to open a folder glob limited to N files",
    )


def playback_post(args):
    from shlex import split

    if args.override_player:
        args.override_player = split(args.override_player)


def post_actions(parent_parser):
    parser = parent_parser.add_argument_group("Post-Playback Actions")
    parser.add_argument(
        "--exit-code-confirm",
        action="store_true",
        help="Use exit code bifurcation (exit 0=yes vs exit 4=no) instead of asking confirmation for a post-action in the CLI or GUI",
    )
    parser.add_argument("--gui", action="store_true", help="Ask post-action confirmation in a GUI")
    parser.add_argument("--keep-dir", "--keepdir", help='ask_move: move "kept" files to this special folder')
    parser.add_argument(
        "--post-action",
        "--action",
        "-k",
        default="none",
        help="""Post-actions -- choose what to do after playing
--post-action keep    # do nothing after playing (default)
-k delete             # delete file after playing
-k softdelete         # mark deleted after playing

-k ask_delete         # ask whether to delete after playing

-k move               # move to "keep" dir after playing
-k ask_move           # ask whether to move to "keep" folder --keep-dir "/home/my/music/keep/"
                        (default: './keep/' -- relative to the played media file)
-k ask_move_or_delete # ask after each whether to move to "keep" folder or delete

You can also bind keys in mpv to different exit codes. For example in input.conf:
    ; quit 5

And if you run something like:
    --cmd5 ~/bin/process_audio.py {} # this runs the command as a daemon replacing {} with the media file
    --cmd5 echo                      # this does nothing except skip normal post-actions
    --cmd130 exit_multiple_playback  # this will close all videos, even if --ignore-errors is set

When semicolon is pressed in mpv (it will exit with error code 5) then the applicable player-exit-code command
will start with the media file as the first argument; in this case `~/bin/process_audio.py $path`.
The command will be daemonized if library exits before it completes.

Exit-codes 0, 1, 2, 3, and 4 are reserved for normal post-actions
Exit-codes 5 to 255 can be used for external post-actions """,
    )


def post_actions_post(args):
    if args.post_action:
        args.post_action = args.post_action.replace("-", "_")


def multiple_playback(parent_parser):
    parser = parent_parser.add_argument_group("Multiple Playback")
    parser.add_argument(
        "--multiple-playback",
        "-m",
        default=False,
        nargs="?",
        const=consts.DEFAULT_MULTIPLE_PLAYBACK,
        type=int,
        help="""Play multiple files at the same time
--multiple-playback    # one per display; or two if only one display detected
--multiple-playback 4  # play four media at once, divide by available screens
-m 4 --screen-name eDP # play four media at once on specific screen
-m 4 --loop --crop     # play four cropped videos on a loop
-m 4 --hstack          # use hstack style

When using `--multiple-playback` it may be helpful to set simple window focus rules to prevent keys from accidentally being entered in the wrong mpv window (as new windows are created and capture the cursor focus).
You can set and restore your previous mouse focus setting by wrapping the command like this:

    focus-under-mouse
    library play video ... --multiple-playback 4
    focus-follows-mouse

For example in KDE:

    I recommend setting focus stealing protection to "High" in KWin for mpv

    function focus-under-mouse
        kwriteconfig5 --file kwinrc --group Windows --key FocusPolicy FocusUnderMouse
        qdbus-qt5 org.kde.KWin /KWin reconfigure
    end

    function focus-follows-mouse
        kwriteconfig5 --file kwinrc --group Windows --key FocusPolicy FocusFollowsMouse
        kwriteconfig5 --file kwinrc --group Windows --key NextFocusPrefersMouse true
        qdbus-qt5 org.kde.KWin /KWin reconfigure
    end""",
    )
    parser.add_argument("--screen-name", help="Playback on a specific display")
    parser.add_argument("--hstack", action=argparse.BooleanOptionalAction, help="Force videos to stack horizontally")
    parser.add_argument("--vstack", action=argparse.BooleanOptionalAction, help="Force videos to stack vertically")
    parser.add_argument(
        "--fstack", action=argparse.BooleanOptionalAction, help="Force videos to stack on top of each other"
    )


def multiple_playback_post(args):
    if args.multiple_playback > 1:
        args.gui = True

        if "fullscreen" in args.defaults:
            args.fullscreen = False


def extractor(parent_parser, *, no_extract=True):
    parser = parent_parser.add_argument_group("Extractor")
    parser.add_argument("--no-sanitize", action="store_true", help="Don't sanitize some common URL parameters")
    parser.add_argument(
        "--url-encode",
        action="store_true",
        help="Convert UTF-8 IRIs (RFC 3987) to ASCII percent-encoded URLs (RFC 1738)",
    )
    if no_extract:
        parser.add_argument(
            "--no-extract",
            "--skip-extract",
            "--insert-only",
            "-n",
            action="store_true",
            help="Insert paths into media table",
        )  # TODO: move to its own subcommand
    else:
        parser.set_defaults(no_extract=False)
    if no_extract:
        parser.add_argument(
            "--no-extract-playlists",
            "--skip-extract-playlists",
            "--insert-only-playlists",
            action="store_true",
            help="Insert paths into playlists table",
        )
    else:
        parser.set_defaults(no_extract_playlists=False)
    parser.add_argument("--extra", action="store_true", help="Get full metadata (takes a lot longer)")


def extractor_post(args):
    from library.utils.path_utils import sanitize_url

    if getattr(args, "paths", None) is not None:
        args.paths = list({s.strip() for s in args.paths})
        if not args.no_sanitize:
            args.paths = [sanitize_url(args, p) for p in args.paths]
        args.paths = iterables.conform(args.paths)


def group_folders(parent_parser):
    parser = parent_parser.add_argument_group("Group Folders")
    parser.add_argument(
        "--big-dirs",
        "--bigdirs",
        "-B",
        action="count",
        default=0,
        help="""Group media by folders
Recommended to use with -L inf and --duration or --depth filters; see `library folder large -h` for more info""",
    )

    parser.add_argument("--episode", "--episodic", action="store_true", help="Shorthand for --file-counts '>1'")
    parser.add_argument("--solo", action="store_true", help="Shorthand for --file-counts=1")

    parser.add_argument(
        "--sort-groups-by",
        "--sort-groups",
        "--sort-by",
        nargs="+",
        help="""

--sort-groups-by 'mcda median_size,-deleted'  # sort by auto-MCDA""",
    )
    parser.add_argument("--depth", "-D", action="append", help="Folder depth of files")
    parser.add_argument("--parents", action="store_true", help="Include recursive sub-files in folder statistics")

    parser.add_argument(
        "--folder-sizes",
        "--foldersizes",
        "-FS",
        action="append",
        help="Only include folders of specific sizes (uses the same syntax as fd-find)",
    )
    parser.add_argument(
        "--file-counts",
        "--files-counts",
        "--files",
        "--counts",
        "--episodes",
        "-FC",
        action="append",
        help="""Number of files per folder

-FC=-3  # fewer than 3 siblings
-FC=+3  # more than 3 siblings

-FC=3  # exactly three siblings inclusive
-FC=+3 -FC=-3  # exactly three siblings inclusive

-FC=+12 -FC=-25  # between 12 and 25 files
-FC=5%%20  # 5 siblings ±20%% (4 to 6 siblings)""",
    )
    parser.add_argument("--folder-counts", "--folders-counts", action="append", help="Number of folders per folder")


def group_folders_post(args) -> None:
    if args.solo:
        args.file_counts = ["1"]
    if args.episode:
        args.file_counts = ["+2"]

    if args.folder_sizes:
        args.folder_sizes = sql_utils.parse_human_to_lambda(nums.human_to_bytes, args.folder_sizes)
    if args.file_counts:
        args.file_counts = sql_utils.parse_human_to_lambda(int, args.file_counts)
    if args.folder_counts:
        args.folder_counts = sql_utils.parse_human_to_lambda(int, args.folder_counts)

    if args.sort_groups_by:
        args.sort_groups_by = arg_utils.parse_ambiguous_sort(args.sort_groups_by)
        args.sort_groups_by = ",".join(args.sort_groups_by)

    args.min_depth = getattr(args, "min_depth", None) or 0
    args.max_depth = None
    if args.depth:
        for s in args.depth:
            match = re.match(r"([+-])?(\d+)", s)
            if match:
                sign, val_str = match.groups()
                val = int(val_str)

                if sign == "+":
                    args.min_depth = val
                elif sign == "-":
                    args.max_depth = val
                else:  # e.g. -D=2
                    args.min_depth = val
                    args.max_depth = val


def similar_files(parent_parser):
    parent_parser.add_argument("--filter-names", action="store_true")
    parent_parser.add_argument("--filter-sizes", action="store_true")
    parent_parser.add_argument("--filter-durations", action="store_true")


def similar_files_post(args) -> None:
    if not any([args.filter_names, args.filter_sizes, args.filter_durations]):
        args.filter_names, args.filter_sizes, args.filter_durations = True, True, True


def similar_folders(parent_parser):
    similar_files(parent_parser)
    parent_parser.add_argument("--filter-counts", action="store_true")


def similar_folders_post(args) -> None:
    if not any([args.filter_names, args.filter_sizes, args.filter_durations, args.filter_counts]):
        args.filter_names, args.filter_sizes, args.filter_durations, args.filter_counts = True, True, True, True


def text_filtering(parent_parser):
    parser = parent_parser.add_argument_group("Text filtering")
    parser.add_argument(
        "--stop-words",
        "--ignore-words",
        nargs="+",
        action="extend",
        help="""Override the default "stop-word" list to ignore specific words
--stop-words the fox jumps over the moon
--stop-words (cat stop_words.txt)""",
    )

    parser.add_argument("--duplicates", "--dups", action=argparse.BooleanOptionalAction)
    parser.add_argument("--unique", "--uniq", "-U", action=argparse.BooleanOptionalAction)


def cluster_sort(parent_parser):
    parser = parent_parser.add_argument_group("Cluster-sort")
    parser.add_argument(
        "--cluster-sort", "--cluster", "-C", "-cs", action="store_true", help="Sort by clusters of words"
    )
    parser.add_argument("--clusters", "--n-clusters", type=int, help="Number of KMeans clusters")
    parser.add_argument(
        "--wordllama",
        metavar="KEY=VALUE",
        action=argparse_utils.ArgparseDict,
        default={"config": "l3_supercat", "dim": 64},
        help="Configure wordllama",
    )
    parser.add_argument("--tfidf", action="store_true", help="Use TF-IDF+kmeans instead of wordllama")

    parser.add_argument("--print-groups", "--groups", "-g", action="store_true", help="Print groups")
    parser.add_argument("--move-groups", action="store_true", help="Move groups into subfolders")


WORD_SORTS_OPTS = typing.get_args(consts.WordSortOpt)
LINE_SORTS_OPTS = typing.get_args(consts.LineSortOpt)

REGEXS_DEFAULT = [r"\b\w\w+\b"]
WORD_SORTS_DEFAULT = ["-dup", "count", "-len", "-lastindex", "alpha"]
LINE_SORTS_DEFAULT = ["-allunique", "alpha", "alldup", "dupmode", "line"]


def regex_sort(parent_parser):
    parser = parent_parser.add_argument_group("Regex-sort")
    parser.add_argument("--regex-sort", "-rs", action="store_true", help="Sort by splitting lines and sorting words")
    parser.add_argument("--regexs", "-re", action=argparse_utils.ArgparseList)
    parser.add_argument(
        "--word-sorts",
        "-ws",
        "-wu",
        action=argparse_utils.ArgparseList,
        help=f"""Specify the word sorting strategy to use within each line

Choose ONE OR MORE of the following options:
  skip       skip word sorting
  len        length of word
  unique     word is a unique in corpus (boolean)
  dup        word is a duplicate in corpus (boolean)
  count      count of same word in corpus
  linecount  count of same word in line
  index      index of word in line (first occurrence)
  lastindex  index of word in line (last occurrence)
  alpha      python alphabetic sorting

  natural    natsort default sorting (numbers as integers)
  signed     natsort signed numbers sorting (for negative numbers)
  path       natsort path sorting (https://natsort.readthedocs.io/en/stable/api.html#the-ns-enum)
  locale     natsort system locale sorting
  os         natsort OS File Explorer sorting. To improve non-alphanumeric sorting on Mac OS X and Linux it is necessary to install pyicu (perhaps via python3-icu -- https://gitlab.pyicu.org/main/pyicu#installing-pyicu)

  mcda       all line_sort arguments after "mcda" will be consumed by MCDA and sorted by equal-weight

(default: {', '.join(WORD_SORTS_DEFAULT)})""",
    )
    parser.add_argument(
        "--line-sorts",
        "-ls",
        "-lu",
        action=argparse_utils.ArgparseList,
        help=f"""Specify the line sorting strategy to use on the text-processed words (after regex, word-sort, etc)

Choose ONE OR MORE of the following options:
  skip       skip line sorting
  line       the original line (python alphabetic sorting)
  len        length of line
  count      count of words in line

  dup        count of duplicate in corpus words (sum of boolean)
  unique     count of unique in corpus words (sum of boolean)
  alldup     all line-words are duplicate in corpus words (boolean)
  allunique  all line-words are unique in corpus words (boolean)

  sum        count of all uses of line-words (within corpus)
  dupmax     highest line-word corpus usage
  dupmin     lowest line-word corpus usage
  dupavg     average line-word corpus usage
  dupmedian  median line-word corpus usage
  dupmode    mode (most repeated value) line-word corpus usage

  alpha    python alphabetic sorting
  natural  natsort default sorting (numbers as integers)
  ...      the other natsort options specified in --word-sort are also allowed

  mcda       all line_sort arguments after "mcda" will be consumed by MCDA and sorted by equal-weight

(default: {', '.join(LINE_SORTS_DEFAULT)})""",
    )
    parser.add_argument("--compat", action="store_true", help="Use natsort compat mode. Treats characters like ⑦ as 7")
    # parser.add_argument("--mcda", action=argparse.BooleanOptionalAction, help="Use MCDA for multi-sort")
    parser.add_argument(
        "--preprocess",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Remove junk common to filenames and URLs, eg. %%20",
    )


def regex_sort_post(args):
    if not args.regexs:
        args.regexs = REGEXS_DEFAULT
    args.regexs = [re.compile(s) for s in args.regexs]

    if not args.word_sorts:
        args.word_sorts = WORD_SORTS_DEFAULT
    if not args.line_sorts:
        args.line_sorts = LINE_SORTS_DEFAULT

    for option in args.word_sorts:
        if option.lstrip("-") not in WORD_SORTS_OPTS:
            msg = f"--word-sort option '{option}' does not exist. Choose one or more: {', '.join(WORD_SORTS_OPTS)}"
            raise ValueError(msg)

    for option in args.line_sorts:
        if option.lstrip("-") not in LINE_SORTS_OPTS:
            msg = f"--line-sort option '{option}' does not exist. Choose one or more: {', '.join(LINE_SORTS_OPTS)}"
            raise ValueError(msg)


def related(parser):
    parser.add_argument(
        "--related",
        "-R",
        action="count",
        default=0,
        help="""Find media related to the first result
--related  # Use fts to find similar content
-R         # equivalent
-RR        # above, plus ignores most filters""",
    )


class FileOverFileOptional:
    SKIP_HASH = "skip-hash"
    SKIP_SIZE = "skip-size"
    SKIP_LARGER = "skip-larger"
    SKIP_SMALLER = "skip-smaller"
    DELETE_DEST_HASH = "delete-dest-hash"
    DELETE_DEST_SIZE = "delete-dest-size"
    DELETE_DEST_LARGER = "delete-dest-larger"
    DELETE_DEST_SMALLER = "delete-dest-smaller"
    DELETE_SRC_HASH = "delete-src-hash"
    DELETE_SRC_SIZE = "delete-src-size"
    DELETE_SRC_LARGER = "delete-src-larger"
    DELETE_SRC_SMALLER = "delete-src-smaller"


class FileOverFile:
    SKIP = "skip"
    RENAME_SRC = "rename-src"
    RENAME_DEST = "rename-dest"
    DELETE_SRC = "delete-src"
    DELETE_DEST = "delete-dest"
    DELETE_DEST_ASK = "delete-dest-ask"


class SourceSymlink:
    PRESERVE = "preserve"
    FOLLOW = "follow"
    SKIP = "skip"


class DestinationSymlink:
    AS_IS = "as-is"
    FOLLOW = "follow"
    REPLACE = "replace"


class FileOverFolder:
    SKIP = "skip"
    RENAME_SRC = "rename-src"
    RENAME_DEST = "rename-dest"
    DELETE_SRC = "delete-src"
    DELETE_DEST = "delete-dest"
    MERGE = "merge"


class FolderOverFile:
    SKIP = "skip"
    RENAME_DEST = "rename-dest"
    DELETE_SRC = "delete-src"
    DELETE_DEST = "delete-dest"
    MERGE = "merge"


def file_over_file(value):
    parts = value.split()
    if not parts:
        raise argparse.ArgumentTypeError("--file-over-file should have one or more parts separated by a space")

    required_opts = objects.class_enum(FileOverFile)
    optional_opts = objects.class_enum(FileOverFileOptional)

    optionals, required = parts[:-1], parts[-1]

    for opt in optionals:
        if opt not in optional_opts:
            msg = f"Invalid optional conflict resolution option. Choose ZERO OR MORE: {', '.join(optional_opts)}"
            raise argparse.ArgumentTypeError(msg)

    if required not in required_opts:
        msg = f"Invalid required conflict resolution option. Choose ONE: {', '.join(required_opts)}"
        raise argparse.ArgumentTypeError(msg)

    return parts


def clobber(parent_parser):
    parser = parent_parser.add_argument_group("Replace Files")
    parser.add_argument(
        "--file-over-file",
        type=file_over_file,
        metavar="[action-if ...] fallback",
        default="delete-src-hash rename-dest",
        help="""Specify the conflict resolution strategy for file on file clobbering

In this scenario you have a file with the same name as a file in the target directory:

file1.zip (existing file)
file1.zip (incoming file)

Choose ZERO OR MORE of the following options:
  delete-dest-hash     will delete the existing file if the SHA-256 hash matches
  delete-dest-size     will delete the existing file if the file size matches
  delete-dest-larger   will delete the existing file if it is larger
  delete-dest-smaller  will delete the existing file if it is smaller

  If you trust your target is more recent than the source(s):
  delete-src-hash      will delete the incoming file if the SHA-256 file hash matches
  delete-src-size      will delete the incoming file if the file size matches
  delete-src-larger    will delete the incoming file if it is larger
  delete-src-smaller   will delete the incoming file if it is smaller
  Useful for `library folder merge copy`:
  skip-hash            will skip the incoming file if the SHA-256 hash matches
  skip-size            will skip the incoming file if the size matches
  skip-larger          will skip the incoming file if it is larger
  skip-smaller         will skip the incoming file if it is smaller

Choose ONE of the following required fallback options:
  skip             will skip the incoming file
  rename-dest      will rename the existing file to file1_1.zip
  delete-dest      will delete the existing file
  delete-dest-ask  will delete the existing file if confirmed for the specific file

  If you trust your target is more recent than the source(s):
  rename-src       will rename the incoming file to file1_1.zip
  delete-src       will delete the incoming file

If you use both an delete-src* option and an delete-dest* option then BOTH src and dest could be deleted!""",
    )
    parser.add_argument(
        "--file-over-folder",
        choices=objects.class_enum(FileOverFolder),
        default="merge",
        help="""Specify the conflict resolution strategy for file on folder clobbering

In this scenario you have a file with the same name as a folder in the target directory:

folder1.zip/ (existing folder)
folder1.zip  (incoming file)

Choose ONE of the following options:
  skip         will skip the incoming file
  rename-src   will rename the incoming file to folder1_1.zip
  rename-dest  will rename the existing folder to folder1_1.zip/
  delete-src   will delete the incoming file
  delete-dest  will delete the existing folder tree
  merge        will move the incoming file to folder1.zip/folder1.zip""",
    )
    parser.add_argument(
        "--folder-over-file",
        choices=objects.class_enum(FolderOverFile),
        default="merge",
        help="""Specify the conflict resolution strategy for folder on file clobbering

In this scenario you have a file with the same name as a folder somewhere in the target folder hierarchy:

en.wikipedia.org/wiki                       (existing file)
en.wikipedia.org/wiki/Telescopes/index.html (incoming folder + files)

Choose ONE of the following options:
  skip         will skip the incoming files within wiki/
  rename-dest  will rename the existing file to wiki_1
  delete-src   will delete the incoming folder tree
  delete-dest  will delete the existing file
  merge        will move the existing file to en.wikipedia.org/wiki/wiki""",
    )
    parser.add_argument(
        "--destination-file-symlinks",
        choices=objects.class_enum(DestinationSymlink),
        default="as-is",
        help="""How to handle a destination symlink that points to a file (or is dangling)
as-is    treat the symlink as the existing file entry (default)
         Conflict resolution uses --file-over-file
follow   write through the symlink to its target
replace  delete the symlink and create the incoming file in its place

Explicit destination arguments are always followed""",
    )
    parser.add_argument(
        "--destination-folder-symlinks",
        choices=objects.class_enum(DestinationSymlink),
        default="as-is",
        help="""How to handle a destination symlink that points to a folder
as-is    treat the link as a file (default)
         File-name collisions use --file-over-file
         Incoming folder merges use --folder-over-file
follow   treat the symlink as a directory and merge into its target
replace  delete the symlink and create a real directory in its place

Explicit destination arguments are always followed""",
    )
    parser.add_argument(
        "--skip-open", action="store_true", help="Skip source files that are already open in another process"
    )
    parser.add_argument("--clean-path", action=argparse.BooleanOptionalAction, default=False, help="Clean output path")


def media_scan(parent_parser):
    parser = parent_parser.add_argument_group("Media Scan")
    parser.add_argument("--ocr", "--OCR", action="store_true")
    parser.add_argument("--speech-recognition", "--speech", action="store_true")
    parser.add_argument("--scan-subtitles", "--scan-subtitle", action="store_true")
    parser.add_argument("--hash", action="store_true")


def process_ffmpeg(parent_parser):
    parser = parent_parser.add_argument_group("FFMPEG Processing")
    parser.add_argument(
        "--delete-unplayable", action="store_true", help="Delete from disk any media which does not open with ffprobe"
    )

    parser.add_argument(
        "--delete-no-video", action="store_true", help="Delete files with no video instead of transcoding audio"
    )
    parser.add_argument(
        "--delete-no-audio", action="store_true", help="Delete files with no audio instead of transcoding video"
    )
    parser.add_argument(
        "--delete-larger",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Delete larger of transcode or original files",
    )
    parser.add_argument(
        "--delete-original",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Delete the original after a successful transcode",
    )

    parser.add_argument("--max-video-height", "--max-height", type=int, default=960)
    parser.add_argument("--max-video-width", "--max-width", type=int, default=1440)
    parser.add_argument(
        "--max-width-buffer",
        type=float,
        default=0.2,
        help="""Don't resize videos if their width is within a certain percentage of the max-width
--max-width-buffer 0.1  # within 10%% (if --max-width=1440 then anything smaller than 1584px video will be transcoded but not resized)""",
    )
    parser.add_argument(
        "--max-height-buffer",
        type=float,
        default=0.2,
        help="""Don't resize videos if their height is within a certain percentage of the max-height
--max-height-buffer 0.1  # within 10%% (if --max-height=960 then anything shorter than 1056px video will be transcoded but not resized)""",
    )

    parser.add_argument(
        "--always-split",
        "--force-split",
        action="store_true",
        help="Split all video/audio files using silence in audio track",
    )
    parser.add_argument(
        "--split-longer-than",
        help="""Only split on silence for files longer than a specific duration
--split-longer-than 37mins""",
    )
    parser.add_argument(
        "--min-split-segment",
        default=consts.DEFAULT_MIN_SPLIT,
        help="Combine segments that are smaller than this length of time",
    )

    parser.add_argument("--keyframes", action="store_true", help="Only keep keyframes")
    parser.add_argument("--video-only", action="store_true", help="Only extract video")
    parser.add_argument("--audio-only", action="store_true", help="Only extract audio")
    parser.add_argument(
        "--no-preserve-video",
        action="store_true",
        help="If using --audio-only delete source files even if they have video streams",
    )

    parser.add_argument("--max-image-height", type=int, default=2400)
    parser.add_argument("--max-image-width", type=int, default=2400)

    parser.add_argument("--preset", default="7")
    parser.add_argument("--crf", default="40")


def process_ffmpeg_post(args):
    args.split_longer_than = nums.human_to_seconds(args.split_longer_than)
    args.min_split_segment = nums.human_to_seconds(args.min_split_segment)


# --- Media profiles -----------------------------------------------------------
# A "profile" is a media type (see DBType). There are two consistent shapes:
#   * `profile`  (single, mutually exclusive) -- commands with one backend
#     (download)
#   * `profiles` (multi-select scan set) -- commands that walk a file tree
#     (fs-add, web-add, merge-mv)
#
# Commands that need a second axis keep it in a separate destination: dedupe-media
# puts the dedupe `strategy` next to the media `profile`, and cluster-sort uses an
# `image` boolean instead of a profile.
#
# `auto` is a sentinel meaning "figure it out": download dispatches each URL to
# the backend that `is_supported` recognizes, while tree-walk commands scan every
# media type. `auto` only expands to `text`/`image` when their extraction deps are
# installed (`require_deps=True`); commands that only filter by extension pass
# `require_deps=False` so they always see every media type.


# Every command's default profile, in one place.
#   str  -> seeds the single `profile`
#   list -> seeds the multi `profiles`
# Commands that have no default (eg. web-add) are simply omitted.
PROFILE_DEFAULTS = {
    SC.download: DBType.auto,
    SC.tube_add: DBType.video,
    SC.tube_update: DBType.video,
    SC.gallery_add: DBType.image,
    SC.gallery_update: DBType.image,
    SC.fs_add: [DBType.auto],
    SC.fs_update: [DBType.auto],
    SC.merge_mv: [DBType.filesystem],
}

_MEDIA_TYPE_FLAGS = {
    DBType.auto: ["--auto"],
    DBType.audio: ["--audio"],
    DBType.video: ["--video"],
    DBType.image: ["--image", "--images"],
    DBType.text: ["--text"],
    DBType.filesystem: ["--filesystem", "--fs"],
}


@functools.lru_cache(maxsize=1)
def text_profile_available() -> bool:
    """Check whether the `text` profile dependencies are available."""
    return importlib.util.find_spec("textract") is not None


@functools.lru_cache(maxsize=1)
def image_profile_available() -> bool:
    """Check whether the `image` profile dependencies are available."""
    return importlib.util.find_spec("exiftool") is not None and which("exiftool") is not None


def default_profile(command, fallback=None):
    """Return the registered default profile for a command."""
    return PROFILE_DEFAULTS.get(command, fallback)


def text_extensions(args) -> set:
    """Return extensions the `text` profile extracts from, including OCR/speech sources.

    Shared by the metadata extractor and the process-pool router so they cannot disagree.
    """
    exts = set(consts.TEXTRACT_EXTENSIONS)
    if getattr(args, "ocr", False):
        exts |= consts.OCR_EXTENSIONS
    if getattr(args, "speech_recognition", False):
        exts |= consts.SPEECH_RECOGNITION_EXTENSIONS
    return exts


def profile_extensions(profiles, *, ocr=False, speech_recognition=False) -> set:
    """Map a multi-select `profiles` scan set to a flat extension set.

    Does not include `filesystem`; callers treat that (or `--scan-all-files`) as "no filter".
    """
    exts = set()
    if DBType.audio in profiles:
        exts |= consts.AUDIO_ONLY_EXTENSIONS
    if DBType.video in profiles:
        exts |= consts.VIDEO_EXTENSIONS
    if DBType.image in profiles:
        exts |= consts.IMAGE_EXTENSIONS
    if DBType.text in profiles:
        exts |= consts.TEXTRACT_EXTENSIONS
    if ocr:
        exts |= consts.OCR_EXTENSIONS
    if speech_recognition:
        exts |= consts.SPEECH_RECOGNITION_EXTENSIONS
    return exts


def warn_missing_profile_deps(profiles) -> None:
    """Warn when an explicitly selected `profiles` scan set needs a missing optional dep.

    The scan still runs, but the affected files are added with basic metadata only
    (the extraction step is skipped; see fs_add_metadata/extract_chunk).
    """
    if DBType.text in profiles and not text_profile_available():
        log.warning(
            "The text profile was selected but textract is not installed;"
            " text extraction will be skipped (pip install textract-py3)"
        )
    if DBType.image in profiles and not image_profile_available():
        log.warning(
            "The image profile was selected but PyExifTool/exiftool is not installed;"
            " image metadata extraction will be skipped (pip install PyExifTool)"
        )


def auto_scan_media_types() -> tuple:
    """Return the scannable media types that `auto` expands to.

    Keyed on the (cached) availability of the optional `text`/`image` deps so the result is
    computed once per availability combination, not on every `is_profile` call.
    """
    return _auto_scan_media_types(text_available=text_profile_available(), image_available=image_profile_available())


@functools.lru_cache(maxsize=4)
def _auto_scan_media_types(*, text_available: bool, image_available: bool) -> tuple:
    return tuple(
        p for p in SCAN_MEDIA_TYPES if (p != DBType.text or text_available) and (p != DBType.image or image_available)
    )


def expand_profiles(profiles, *, require_deps=True):
    """Expand the `auto` sentinel into every scannable media type, de-duplicated.

    With `require_deps=True` (metadata extraction), `text` and `image` are skipped when
    their extraction deps are missing so default scans do not require the optional
    extras. Pass `require_deps=False` for commands that only filter by extension
    (eg. merge-mv) so `auto` really does mean every media type.
    """
    expanded = []
    for profile in iterables.conform(profiles):
        if profile == DBType.auto:
            candidates = auto_scan_media_types() if require_deps else SCAN_MEDIA_TYPES
        else:
            candidates = (profile,)
        for candidate in candidates:
            if candidate not in expanded:
                expanded.append(candidate)
    return expanded


def resolve_profiles(command, profiles, *, fallback=None, require_deps=True):
    """Seed the multi `profiles` from PROFILE_DEFAULTS when empty, then expand `auto`."""
    if not profiles:
        profiles = default_profile(command, fallback) or []
    return expand_profiles(profiles, require_deps=require_deps)


def _add_media_type_argument(container, db_type, *, dest, action, help_text):
    container.add_argument(*_MEDIA_TYPE_FLAGS[db_type], action=action, dest=dest, const=db_type, help=help_text)


def download(parent_parser, *, default=None, profile=True, direct=False, safe=True, profiles=None):
    parser = parent_parser.add_argument_group("Download")
    parser.add_argument(
        "--extractor-config",
        action=argparse_utils.ArgparseDict,
        default={},
        metavar="KEY=VALUE",
        help="Add key/value pairs to override or extend default extractor/downloader configuration",
    )
    parser.add_argument("--download-archive", help="yt-dlp/gallery-dl download archive location")
    parser.add_argument(
        "--extract-audio-ext",
        default="opus",
        help="""Custom file extension to convert to after download
--extract-audio-ext mp3""",
    )

    parser.add_argument(
        "--ignore-errors",
        "--ignoreerrors",
        "-i",
        action="store_true",
        help="Ignore some types of download errors (do not use this blindly!)",
    )
    if safe:
        parser.add_argument("--safe", action="store_true", help="Download only from known domains; skip generic URLs")
    if direct is True:
        parser.add_argument(
            "--direct",
            action="store_true",
            help="Download URLs with the built-in downloader instead of yt-dlp/gallery-dl",
        )

    parser.add_argument(
        "--retry-delay",
        default="14 days",
        help="Must be specified in SQLite Time Modifiers format: N seconds, minutes, hours, days, months, or years",
    )
    parser.add_argument(
        "--download-retries",
        "--max-download-retries",
        "--download-attempts",
        "--max-download-attempts",
        type=int,
        default=2,
        help="Skip links that have failed more than N times (ie. previous sessions, requires DB)",
    )
    parser.add_argument(
        "--http-download-retries", type=int, default=10, help="Use N retries for downloads (current session)"
    )
    parser.add_argument("--download-chunk-size", type=nums.human_to_bytes, default="8MB")
    parser.add_argument(
        "--min-download-speed",
        "--slow-download-speed",
        type=nums.human_to_bytes,
        default="0",
        help="Retry downloads whose average speed stays below this over 10 seconds (0 disables)",
    )
    parser.add_argument(
        "--ignore-size",
        action="store_true",
        help="Do not error when a downloaded file is smaller than its Content-Length",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Fetch metadata for paths even if they are already in the media table",
    )
    parser.add_argument("--prefix", default=os.getcwd())

    if profile:
        download_profile(
            parser,
            default=default if default is not None else default_profile(SC.download),
            profiles=profiles,
        )


def download_profile(parent_parser, *, default, profiles=None):
    """Add the single mutually-exclusive `profile` selection.

    Kept separate from `download()` so the `profile=False` callers (eg. process-text,
    images-to-pdf) can reuse only the downloader options without a media type.
    """
    profiles = tuple(profiles or PROFILE_CHOICES)
    help_text = {
        DBType.auto: "Automatically choose a downloader per URL",
        DBType.audio: "Use audio downloader",
        DBType.video: "Use video downloader",
        DBType.image: "Use image downloader",
        DBType.filesystem: "Use filesystem downloader",
        DBType.text: "Use text downloader",
    }
    profile = parent_parser.add_mutually_exclusive_group()
    for db_type in profiles:
        _add_media_type_argument(profile, db_type, dest="profile", action="store_const", help_text=help_text[db_type])
    profile.add_argument(
        "--media-type",
        choices=profiles,
        dest="profile",
        metavar="TYPE",
        help="Select the download media type",
    )
    profile.set_defaults(profile=default)


def download_media_filters(parent_parser):
    """yt-dlp/gallery-dl output filters shared by the download and link-download commands."""
    parser = parent_parser.add_argument_group("Download Media Filters")
    parser.add_argument("--live", action="store_true", help="Video: Allow live streams to be downloaded")
    parser.add_argument("--small", action="store_true", help="Video: Prefer 480p-like")
    parser.add_argument("--photos", action="store_true", help="Image: Only download JPG and WEBP")
    parser.add_argument("--drawings", action="store_true", help="Image: Only download PNG")
    parser.add_argument("--gifs", action="store_true", help="Image: Only download MP4 and GIFs")


def download_subtitle(parent_parser):
    parser = parent_parser.add_argument_group("Subtitle Download")
    parser.add_argument("--subs", action="store_true", help="Download and embed subtitles")
    parser.add_argument("--auto-subs", "--autosubs", action="store_true", help="Prefer machine-translated subtitles")
    parser.add_argument(
        "--subtitle-languages",
        "--subtitle-language",
        "--sl",
        action=argparse_utils.ArgparseList,
        help="Download specific subtitle languages",
    )


def table_like(parent_parser):
    parser = parent_parser.add_argument_group("Table-like")
    parser.add_argument(
        "--mimetype",
        "--filetype",
        "--file-type",
        "--type",
        help="""Treat given files as having a specific file type
--filetype csv""",
    )
    parser.add_argument(
        "--encoding",
        help="""Treat given files as having a specific encoding
--encoding utf8""",
    )
    parser.add_argument("--table-name", "--table", "-t", help="Load from a specific table by name")
    parser.add_argument("--table-index", type=int, help="Load from a specific table by index")
    parser.add_argument("--table-rename", "--rename-table", "--as-table-name", help="Load to specific table by name")
    parser.add_argument("--skip-headers", "--ignore-headers", action="store_true")
    parser.add_argument("--start-row", "--skiprows", type=int, default=None, help="Skip reading N rows")
    parser.add_argument(
        "--end-row",
        "--nrows",
        "--limit",
        "-L",
        default=str(DEFAULT_FILE_ROWS_READ_LIMIT),
        help="Stop reading after N rows",
    )
    parser.add_argument(
        "--join-tables",
        "--concat",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Concat all detected tables",
    )
    parser.add_argument("--transpose", action="store_true", help="Swap X and Y axis. Move columns to rows.")
    parser.add_argument("--repl", "-r", action="store_true")


def table_like_post(args):
    if args.end_row.lower() in ("inf", "none", "all"):
        args.end_row = None
    else:
        args.end_row = int(args.end_row)

    if args.paths is None:
        processes.exit_error("No paths passed in")

    if args.from_json:
        args.paths = ["\n".join(args.paths)]
        # stdin may be a JSON array or JSON Lines; pandas only parses arrays correctly without lines=True
        args.mimetype = "json" if args.paths[0].lstrip().startswith("[") else "jsonl"
        args.join_tables = True
        args.table_name = "stdin"


def spider(parent_parser):
    parser = parent_parser.add_argument_group("Spider")
    parser.add_argument(
        "--recursive",
        "--mirror",
        "--crawl",
        "-R",
        action="store_true",
        help="""Follow links recursively

Only links within the same domain and parent directory as the given path are spidered.
Links pointing elsewhere are still downloaded, but are not followed further.""",
    )
    parser.add_argument(
        "--webcache",
        "--wayback",
        action="store_true",
        help="""Extract links from a web archive CDX index instead of fetching pages live

Queries the CDX API for archived captures under each given path's domain and parent
directory. By default Internet Archive Wayback URLs are emitted. Combine with
--recursive to also parse archived pages for further links.""",
    )
    parser.add_argument(
        "--webcache-source",
        choices=["ia", "cc"],
        default="ia",
        help="""Which CDX index to query

ia (default): Internet Archive Wayback Machine
cc: Common Crawl""",
    )
    parser.add_argument(
        "--webcache-limit",
        type=int,
        default=1000,
        help="Maximum number of captures to request per CDX query",
    )
    parser.add_argument(
        "--webcache-from",
        help="""Only include captures on or after this timestamp

Format: 2006, 200601, 20060102, or 20060102150405. Intended for targeting a specific
time period of an archived site.""",
    )
    parser.add_argument(
        "--webcache-to",
        help="""Only include captures on or before this timestamp

Format: 2006, 200601, 20060102, or 20060102150405. Intended for targeting a specific
time period of an archived site.""",
    )
    parser.add_argument(
        "--webcache-filter",
        action="append",
        help="""CDX server filter expression. May be repeated

Internet Archive syntax: --webcache-filter status:200
Common Crawl syntax: --webcache-filter =status:200""",
    )
    parser.add_argument(
        "--no-http-cache",
        "--no-cache",
        action="store_true",
        help="Do not use the persistent ETag/Last-Modified page cache",
    )


def filter_links(parent_parser):
    parser = parent_parser.add_argument_group("Filter Links")
    parser.add_argument(
        "--path-include",
        "--include-path",
        nargs="+",
        default=[],
        help="path substrings or globs for inclusion (all must match to include)",
    )
    parser.add_argument(
        "--text-include",
        "--include-text",
        nargs="+",
        default=[],
        help="link text substrings or globs for inclusion (all must match to include)",
    )
    parser.add_argument(
        "--after-include",
        "--include-after",
        nargs="+",
        default=[],
        help="plain text substrings or globs after URL for inclusion (all must match to include)",
    )
    parser.add_argument(
        "--before-include",
        "--include-before",
        nargs="+",
        default=[],
        help="plain text substrings or globs before URL for inclusion (all must match to include)",
    )
    parser.add_argument(
        "--path-exclude",
        "--exclude-path",
        nargs="+",
        default=consts.DEFAULT_LINK_PATH_EXCLUDES,
        help="path substrings or globs for exclusion (any must match to exclude)",
    )
    parser.add_argument(
        "--text-exclude",
        "--exclude-text",
        nargs="+",
        default=[],
        help="link text substrings or globs for exclusion (any must match to exclude)",
    )
    parser.add_argument(
        "--after-exclude",
        "--exclude-after",
        nargs="+",
        default=[],
        help="plain text substrings or globs after URL for exclusion (any must match to exclude)",
    )
    parser.add_argument(
        "--before-exclude",
        "--exclude-before",
        nargs="+",
        default=[],
        help="plain text substrings or globs before URL for exclusion (any must match to exclude)",
    )

    parser.add_argument("--strict-include", action="store_true", help="All include args must resolve true")
    parser.add_argument("--strict-exclude", action="store_true", help="All exclude args must resolve true")
    parser.add_argument("--case-sensitive", action="store_true", help="Filter with case sensitivity")
    parser.add_argument(
        "--url-encode-filters",
        "--encode-filters",
        action="store_true",
        help="URL-encode --path-include/--path-exclude patterns (disabled by default)",
    )
    parser.add_argument(
        "--url-renames",
        "--url-replaces",
        action=argparse_utils.ArgparseDict,
        default={},
        metavar="KEY=VALUE",
        help="Add key/value pairs for renaming: old_name=new_name",
    )
    parser.add_argument("--local-html", action="store_true", help="Treat paths as Local HTML files")
    parser.add_argument("--href", action="store_true", help="Include href values")
    parser.add_argument("--url", action="store_true", help="Include url values")
    parser.add_argument("--src", action="store_true", help="Include src values")
    parser.add_argument("--data-src", action="store_true", help="Include data-src values")
    parser.add_argument("--srcset", action="store_true", help="Include srcset values")
    parser.add_argument("--data-srcset", action="store_true", help="Include data-srcset values")


def filter_links_post(args):
    if not any([args.href, args.url, args.src, args.data_src, args.srcset, args.data_srcset]):
        args.href, args.url, args.src, args.data_src = True, True, True, True

    if not args.case_sensitive:
        args.before_include = [s.lower() for s in args.before_include]
        args.path_include = [s.lower() for s in args.path_include]
        args.text_include = [s.lower() for s in args.text_include]
        args.after_include = [s.lower() for s in args.after_include]
        args.before_exclude = [s.lower() for s in args.before_exclude]
        args.path_exclude = [s.lower() for s in args.path_exclude]
        args.text_exclude = [s.lower() for s in args.text_exclude]
        args.after_exclude = [s.lower() for s in args.after_exclude]

    if args.url_encode_filters:
        from library.utils.web import url_encode

        def encode_pattern(pattern):
            # Leave glob patterns intact so * survives url encoding
            if "*" in pattern:
                return pattern
            return url_encode(pattern)

        args.path_include = [encode_pattern(s) for s in args.path_include]
        args.path_exclude = [encode_pattern(s) for s in args.path_exclude]


def requests(parent_parser):
    parser = parent_parser.add_argument_group("Requests")
    parser.add_argument(
        "--cookies-from-browser",
        metavar="BROWSER[+KEYRING][:PROFILE][::CONTAINER]",
        help="""Load cookies from your browser
--cookies-from-browser firefox
--cookies-from-browser chrome
(uses the same syntax as yt-dlp)""",
    )
    parser.add_argument("--cookies", help="path to a Netscape formatted cookies file")
    parser.add_argument(
        "--allow-insecure",
        "--allow-untrusted",
        "--disable-tls",
        action="store_true",
        help='Allow loading data from non-TLS, non-"https" servers',
    )
    parser.add_argument(
        "--http-retries", "--http-max-retries", "--retries", type=int, default=8, help="Use N retries for requests"
    )
    parser.add_argument(
        "--http-max-redirects",
        "--max-redirects",
        "--redirects",
        type=int,
        default=4,
        help="Allow N redirects (also counted as a retry)",
    )
    parser.add_argument(
        "--host-concurrency",
        type=int,
        default=4,
        help="Limit concurrent HTTP requests/downloads per host (0 disables)",
    )
    parser.add_argument(
        "--max-concurrency",
        type=int,
        help="Limit concurrent HTTP requests/downloads overall",
    )
    parser.add_argument(
        "--requests-per-second",
        "--rate-limit",
        type=float,
        default=10,
        help="Limit HTTP requests to N per second (0 disables)",
    )
    parser.add_argument(
        "--request-delay",
        metavar="SECONDS",
        type=float,
        default=web.DEFAULT_REQUEST_DELAY,
        help="Number of seconds to sleep after each built-in HTTP request",
    )
    parser.add_argument(
        "--request-delay-max",
        metavar="SECONDS",
        type=float,
        help=(
            "Maximum number of seconds to sleep after each built-in HTTP request. "
            "Chooses a random delay between --request-delay and this value"
        ),
    )
    for alias in ("--sleep-requests", "--sleep-interval", "--min-sleep-interval"):
        parser.add_argument(alias, dest="request_delay", type=float, help=argparse.SUPPRESS)
    parser.add_argument("--max-sleep-interval", dest="request_delay_max", type=float, help=argparse.SUPPRESS)


def selenium(parent_parser):
    parser = parent_parser.add_argument_group("Selenium")
    parser.add_argument("--selenium", "--js", action="store_true", help="Use selenium")
    parser.add_argument("--firefox", action="store_true", help="Use selenium with firefox")
    parser.add_argument("--chrome", action="store_true", help="Use selenium with chrome")
    parser.add_argument("--scroll", action="store_true", help="Scroll down the page; infinite scroll")
    parser.add_argument("--manual", action="store_true", help="Confirm manually in shell before exiting the browser")
    display = parser.add_mutually_exclusive_group()
    display.add_argument("--headless", action="store_true", help="Run the browser headless on any platform")
    display.add_argument(
        "--host-display",
        action="store_true",
        help="Show the browser on the current desktop instead of an isolated virtual screen",
    )
    parser.add_argument(
        "--auto-pager", "--autopager", action="store_true", help="Use an auto-pager plugin to load additional pages"
    )
    parser.add_argument("--poke", action="store_true", help="Find a filled-in search box and press enter in it")
    parser.add_argument(
        "--user-data-dir", help="Specify the browser user data directory to load settings and cookies from"
    )


def selenium_post(args):
    selenium_flags = ("scroll", "firefox", "chrome", "auto_pager", "poke", "headless", "host_display")
    if any(getattr(args, name, False) for name in selenium_flags):
        args.selenium = True
    if args.selenium:
        web.load_selenium(args)


def sample_hash_bytes(parent_parser):
    parser = parent_parser.add_argument_group("Sample Hash")
    parser.add_argument(
        "--chunk-size",
        type=int,
        help="Chunk size in bytes (default is 1%%~0.2%% dependent on file size). If set, recommended to use at least 1048576 (for performance)",
    )
    parser.add_argument(
        "--gap",
        type=nums.float_from_percent,
        default="10%",
        help="Width between chunks to skip. Values greater than 1 are treated as number of bytes",
    )


def media_check(parent_parser):
    parser = parent_parser.add_argument_group("Media Check")
    parser.add_argument(
        "--chunk-size",
        type=float,
        help="Chunk size in seconds. If set, recommended to use >0.1 seconds",
        default=0.5,
    )
    parser.add_argument(
        "--gap",
        type=nums.float_from_percent,
        default="5%",
        help="Width between chunks to skip. Values greater than 1 are treated as number of seconds",
    )
    parser.add_argument(
        "--delete-corrupt",
        "--delete-corruption",
        type=nums.float_from_percent,
        help="Delete media that is more corrupt or equal to this threshold. Values greater than 1 are treated as number of seconds",
    )
    parser.add_argument(
        "--full-scan-if-corrupt",
        "--full-scan-if-corruption",
        type=nums.float_from_percent,
        help="Full scan as second pass if initial scan result more corruption or equal to this threshold. Values greater than 1 are treated as number of seconds",
    )
    parser.add_argument("--full-scan", action="store_true", help="Decode the full media file")
    parser.add_argument("--audio-scan", action="store_true", help="Count errors in audio track only")


DB_PROFILE_HELPS = {
    DBType.auto: "Extract metadata for every media type",
    DBType.audio: "Extract audio metadata",
    DBType.filesystem: "Extract filesystem metadata",
    DBType.video: "Extract video metadata",
    DBType.text: "Extract text metadata",
    DBType.image: "Extract image metadata",
}
FILE_PROFILE_HELPS = {
    DBType.auto: "Include all media types",
    DBType.audio: "Only include audio files",
    DBType.filesystem: "Include all files (default)",
    DBType.video: "Only include video files",
    DBType.text: "Only include text files",
    DBType.image: "Only include image files",
}


def db_profiles(parser, *, title="DB Profiles", kind="db"):
    """Add the multi-select `profiles` scan set and (for DB scans) `--scan-all-files`.

    `kind="files"` switches the help text from "extract metadata" to "only include"
    wording for commands which filter files rather than build a database.
    """
    if kind == "files":
        helps = FILE_PROFILE_HELPS
        media_type_help = "Only include the selected media type (auto includes every media type)"
        scan_all_files = False
    else:
        helps = DB_PROFILE_HELPS
        media_type_help = "Extract metadata for the selected media type (auto scans every media type)"
        scan_all_files = True

    profiles = parser.add_argument_group(title)
    for db_type in (DBType.auto, DBType.audio, DBType.filesystem, DBType.video, DBType.text, DBType.image):
        _add_media_type_argument(profiles, db_type, dest="profiles", action="append_const", help_text=helps[db_type])
    profiles.add_argument(
        "--media-type",
        choices=PROFILE_CHOICES,
        action="append",
        dest="profiles",
        metavar="TYPE",
        help=media_type_help,
    )
    if scan_all_files:
        parser.add_argument("--scan-all-files", action="store_true")


def frequency(parser):
    parser.add_argument(
        "--frequency",
        "--freqency",
        "-f",
        default="monthly",
        const="monthly",
        type=str.lower,
        nargs="?",
        help=f"One of: {', '.join(consts.frequency)} (default: %(default)s)",
    )


def frequency_post(args):
    from library.utils.strings import partial_startswith

    args.frequency = partial_startswith(args.frequency, consts.frequency)


def history(parser):
    parser = parser.add_argument_group("History")
    history = parser.add_mutually_exclusive_group()
    history.add_argument(
        "--completed",
        "--played",
        "--watched",
        "--listened",
        action="store_true",
        help="Exclude partially watched media",
    )
    history.add_argument(
        "--in-progress",
        "--playing",
        "--watching",
        "--listening",
        action="store_true",
        help="Exclude completely watched media",
    )


def ocrmypdf(parent_parser):
    parser = parent_parser.add_argument_group("OCRMyPDF")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--no-ocr", action="store_true", help="Skip OCR")
    mode.add_argument(
        "--force-ocr",
        action="store_true",
        help="Rasterize any text or vector objects on each page, apply OCR, and "
        "save the rastered output (this rewrites the PDF)",
    )
    mode.add_argument(
        "--skip-text",
        action="store_true",
        help="Skip OCR on any pages that already contain text, but include the "
        "page in final output; useful for PDFs that contain a mix of "
        "images, text pages, and/or previously OCRed pages",
    )
    mode.add_argument(
        "--redo-ocr",
        action="store_true",
        help="Attempt to detect and remove the hidden OCR layer from files that "
        "were previously OCRed with OCRmyPDF or another program. Apply OCR "
        "to text found in raster images. Existing visible text objects will "
        "not be changed. If there is no existing OCR, OCR will be added.",
    )


def ocrmypdf_post(args):
    if not any([args.no_ocr, args.force_ocr, args.skip_text, args.redo_ocr]):
        if which("tesseract") and which("gs"):
            args.skip_text = True
        else:
            args.no_ocr = True


def build_actions(unknown_args, df_columns):
    import matplotlib.pyplot as plt

    def is_plt_method(token):
        return callable(getattr(plt, token, None))

    actions = []
    i = 0
    while i < len(unknown_args):
        token = unknown_args[i]
        method_name, value = token.split("=", 1) if "=" in token else (token, None)
        if token == "--":  # bare separator between plt commands  # ruff: ignore[hardcoded-password-string]
            i += 1
            continue
        if is_plt_method(token):
            cols = []
            pargs = []
            kwargs = {}
            i += 1
            while i < len(unknown_args):
                nxt = unknown_args[i]
                if nxt == "--":  # next plt command begins after this separator
                    i += 1
                    break
                if nxt in df_columns:
                    cols.append(nxt)
                elif "=" in nxt:
                    k, v = nxt.split("=", 1)
                    if is_plt_method(k):  # e.g. xlabel=foo is a new plt command
                        break
                    kwargs[k] = objects.coerce_arg(v)
                elif is_plt_method(nxt):
                    break
                else:  # current element is a positional method value
                    pargs.append(nxt)

                i += 1

            actions.append((method_name, cols, pargs, kwargs))

        elif is_plt_method(method_name):  # e.g. xlabel=foo, title=My Plot, grid=True
            pargs = [] if objects.coerce_arg(value) is True else [objects.coerce_arg(value)]
            actions.append((method_name, [], pargs, {}))

            i += 1
        else:
            log.warning("Unknown argument %s at position %s", token, i)
            i += 1

    return actions


def col_axis_kind(col):
    """Guess what a column represents so we can add units and tick formatters."""
    c = col.lower()
    if c == "index":
        return "index"
    checks = (
        ("date", any(k in c for k in ("timestamp", "epoch", "created", "modified", "uploaded", "downloaded", "deleted", "published", "added", "time_", "_time", "_date")) or c == "time"),
        ("bytes", "size" in c or c in ("bytes", "byte")),
        ("duration", any(k in c for k in ("duration", "runtime", "seconds", "secs", "length"))),
        ("bitrate", "bitrate" in c),
        ("fps", "fps" in c or "framerate" in c),
        ("bpm", c == "bpm"),
    )
    for kind, matches in checks:
        if matches:
            return kind
    return None


def humanize_col_label(col):
    if col.lower() == "index":
        return "Row Index"
    words = [w.upper() if w.lower() in ("fps", "bpm", "id", "url", "md5", "sha", "gps", "ip") else w.capitalize() for w in col.replace("_", " ").replace("-", " ").split()]
    return " ".join(words) or col


def make_tick_formatter(kind):
    import datetime as dt

    import numpy as np
    from humanize import naturalsize

    def fmt_bytes(v, _pos=None):
        if not np.isfinite(v):
            return ""
        return naturalsize(float(v))

    def fmt_duration(v, _pos=None):
        if not np.isfinite(v):
            return ""
        sign = "-" if v < 0 else ""
        v = abs(int(v))
        h, rem = divmod(v, 3600)
        m, s = divmod(rem, 60)
        return f"{sign}{h}:{m:02d}:{s:02d}" if h else f"{sign}{m}:{s:02d}"

    def fmt_date(v, _pos=None):
        if not np.isfinite(v):
            return ""
        v = float(v)
        if abs(v) > EPOCH_MILLISECONDS_THRESHOLD:  # likely milliseconds
            v /= 1000.0
        try:
            return dt.datetime.fromtimestamp(v, tz=dt.timezone.utc).astimezone().strftime("%Y-%m-%d")
        except (ValueError, OSError, OverflowError):
            return ""

    fmt = {"date": fmt_date, "bytes": fmt_bytes, "duration": fmt_duration}.get(kind)
    if fmt is None:
        return None
    from matplotlib.ticker import FuncFormatter

    return FuncFormatter(fmt)


def plot_title(x_cols, y_cols, hist):
    if hist and len(x_cols) == 1 and not y_cols:
        return f"{humanize_col_label(x_cols[0])} Distribution"
    if len(x_cols) == 1 and len(y_cols) == 1:
        return f"{humanize_col_label(y_cols[0])} vs {humanize_col_label(x_cols[0])}"
    if len(x_cols) == 1 and len(y_cols) > 1:
        return f"{humanize_col_label(x_cols[0])} vs {len(y_cols)} Columns"
    return None


def label_axis(ax, which, col):
    axis = ax.xaxis if which == "x" else ax.yaxis
    kind = col_axis_kind(col)
    axis.set_label_text(humanize_col_label(col) + ({"bytes": " (bytes)", "duration": " (s)", "bitrate": " (bit/s)"}.get(kind, "")))
    fmt = make_tick_formatter(kind)
    if fmt:
        axis.set_major_formatter(fmt)


def auto_label_axes(plt, actions):
    """Add axis labels, units, and a title based on the column names that were actually plotted."""
    data_actions = [(m, cols) for m, cols, _, _ in actions if cols]
    if not data_actions:
        return
    user_labels = {m for m, _, _, _ in actions if m in ("xlabel", "ylabel", "title")}

    x_cols, y_cols, hist = [], [], False
    for m, cols in data_actions:
        if len(cols) == 1:
            if m == "hist":
                x_cols.append(cols[0])
                hist = True
            else:  # a single dataset is plotted against the row index
                y_cols.append(cols[0])
                x_cols.append("index")
        else:
            x_cols.append(cols[0])
            y_cols.extend(cols[1:])
    x_cols = list(dict.fromkeys(x_cols))
    y_cols = list(dict.fromkeys(y_cols))

    ax = plt.gca()

    if "xlabel" not in user_labels and len(x_cols) == 1:
        label_axis(ax, "x", x_cols[0])

    if "ylabel" not in user_labels:
        if len(y_cols) == 1:
            label_axis(ax, "y", y_cols[0])
        elif hist and not y_cols:
            ax.set_ylabel("Count")

    if "title" not in user_labels:
        title = plot_title(x_cols, y_cols, hist)
        if title:
            ax.set_title(title)


def is_key_col(col):
    """Columns that identify rows rather than measure them (skip in auto plots)."""
    c = col.lower()
    return (
        c in ("index", "id", "idx", "key", "uuid", "guid", "md5", "sha", "sha1", "sha256")
        or c.endswith(("_id", "_idx", "_key", "_uuid", "_guid", "_md5", "_sha", "_sha1"))
    )


AUTO_PLOT_MIN_HIST_BINS = 2
AUTO_PLOT_MAX_HIST_BINS = 50
AUTO_PLOT_MIN_CATEGORIES = 2
AUTO_PLOT_MAX_CATEGORIES = 30
AUTO_PLOT_MAX_TIME_SERIES = 5
AUTO_PLOT_MIN_ROWS_TIME_SERIES = 2
AUTO_PLOT_MIN_ROWS_CORRELATION = 3
AUTO_PLOT_MAX_PAIRS = 6
AUTO_PLOT_PAIRS_CAP_NUMERIC_COLS = 4
AUTO_PLOT_FIGSIZE_MIN = 4
AUTO_PLOT_FIGSIZE_PER_COL = 0.5
DIST_DETECT_MIN_SAMPLES = 30
DIST_DETECT_ALPHA = 0.05
DIST_RENDER_MIN_UNIQUE = 2
DIST_LOG_RATIO = 100.0
DIST_SYMLOG_RATIO = 100.0
DIST_SKEW_THRESHOLD = 1.0


def auto_plot_add_figure(figures, fig, tight=True):
    if tight:
        try:
            fig.tight_layout()
        except Exception:
            log.debug("Could not apply tight_layout", exc_info=True)
    figures.append(fig)


def detect_distribution(s):
    """Classify a numeric series to pick a histogram axis scale: 'normal', 'lognormal', 'log',
    'symlog', 'logit', 'skewed', or None if too small."""
    import numpy as np
    from scipy.stats import normaltest

    s = s.dropna()
    if len(s) < DIST_DETECT_MIN_SAMPLES or s.nunique() < DIST_RENDER_MIN_UNIQUE:
        return None
    try:
        _, p = normaltest(s.to_numpy())
    except ValueError:
        return None

    result = "skewed"
    if np.isfinite(p) and p > DIST_DETECT_ALPHA:
        result = "normal"
    elif s.gt(0).all() and s.lt(1).all():
        result = "logit"  # proportions/probabilities in (0,1)
    elif s.gt(0).all():
        log_p = np.nan
        try:
            _, log_p = normaltest(np.log(s.to_numpy()))
        except ValueError:
            pass
        if np.isfinite(log_p) and log_p > DIST_DETECT_ALPHA:
            result = "lognormal"
        elif np.isfinite(s.skew()) and s.skew() > DIST_SKEW_THRESHOLD and s.max() / s.min() > DIST_LOG_RATIO:
            result = "log"  # strictly positive, heavy right-skew
    else:
        nonzero = s[s != 0].abs()
        if (
            len(nonzero) >= DIST_RENDER_MIN_UNIQUE
            and nonzero.max() / nonzero.min() > DIST_SYMLOG_RATIO
            and abs(s.skew()) > DIST_SKEW_THRESHOLD
        ):
            result = "symlog"  # spans orders of magnitude with zero/negative values
    return result


def log_bins(s, nbins):
    """Bin edges evenly spaced in log space for a positive series."""
    import numpy as np

    s = s[s > 0]
    return np.logspace(np.log10(s.min()), np.log10(s.max()), num=nbins)


def overlay_fitted_pdf(ax, s, kind, bins, n):
    """Overlay a fitted distribution PDF scaled to a count histogram's bars."""
    import numpy as np
    from scipy.stats import lognorm, norm

    if kind == "normal":
        s = s.dropna()
        if s.nunique() < DIST_RENDER_MIN_UNIQUE:
            return
        mu, std = norm.fit(s)
        x = np.linspace(bins[0], bins[-1], 200)
        y = norm.pdf(x, mu, std) * n.sum() * np.diff(bins).mean()
        ax.plot(x, y, color="tab:red", lw=1.5)
    elif kind == "lognormal":
        s = s[s > 0]
        if len(s) < DIST_RENDER_MIN_UNIQUE or s.nunique() < DIST_RENDER_MIN_UNIQUE:
            return
        shape, loc, scale = lognorm.fit(s)
        widths = np.diff(bins)
        centers = bins[:-1] + widths / 2
        ax.plot(centers, lognorm.pdf(centers, shape, loc, scale) * n.sum() * widths, color="tab:red", lw=1.5)


def plot_histogram(ax, s, kind=None, bins=None, **kwargs):
    """Draw a count histogram on a scale matched to the data. `kind` is None (auto-detect), a scale
    name ('normal', 'log', 'symlog', 'logit'), or 'off'. Returns the effective kind."""
    s = s.dropna()
    if kind is None:
        kind = detect_distribution(s)

    scale = {"normal": "linear", "lognormal": "log", "log": "log", "symlog": "symlog", "logit": "logit"}.get(
        kind, "linear"
    )
    if scale == "log" and (s <= 0).any():
        scale, kind = "linear", None  # non-positive data can't be log-scaled
    if scale == "logit" and not (s.gt(0).all() and s.lt(1).all()):
        scale, kind = "linear", None  # logit only makes sense for data in (0,1)

    if scale == "log":
        ax.set_xscale("log")
        if bins is None:
            bins = log_bins(s, min(AUTO_PLOT_MAX_HIST_BINS, max(AUTO_PLOT_MIN_HIST_BINS, s.nunique())))
    elif scale == "symlog":
        ax.set_xscale("symlog")
    elif scale == "logit":
        ax.set_xscale("logit")
    if bins is None:
        bins = min(AUTO_PLOT_MAX_HIST_BINS, max(AUTO_PLOT_MIN_HIST_BINS, s.nunique()))

    n, bins, _ = ax.hist(s.to_numpy(), bins=bins, alpha=kwargs.pop("alpha", 0.7), **kwargs)

    if kind in ("normal", "lognormal"):
        overlay_fitted_pdf(ax, s, kind, bins, n)
    return kind


def auto_plot_histograms(figures, df, numeric_cols, scale=None):
    import matplotlib.pyplot as plt

    for col in numeric_cols:
        s = df[col].dropna()
        if s.empty or s.nunique() < AUTO_PLOT_MIN_HIST_BINS:
            continue
        kind = None if scale == "auto" else scale  # a forced scale or 'off'
        fig, ax = plt.subplots()
        kind = plot_histogram(ax, s, kind=kind)
        ax.set_ylabel("Count")
        label_axis(ax, "x", col)
        title = f"{humanize_col_label(col)} Distribution"
        suffix = {"lognormal": " (Log-normal)", "log": " (Log)", "symlog": " (Symlog)", "logit": " (Logit)"}.get(
            kind, ""
        )
        ax.set_title(title + suffix)
        auto_plot_add_figure(figures, fig)


def auto_plot_categories(figures, df, categorical_cols):
    import matplotlib.pyplot as plt

    for col in categorical_cols:
        unique_count = df[col].nunique(dropna=True)
        if not AUTO_PLOT_MIN_CATEGORIES <= unique_count <= AUTO_PLOT_MAX_CATEGORIES:
            continue
        vc = df[col].value_counts(dropna=True).head(AUTO_PLOT_MAX_CATEGORIES)
        if vc.empty:
            continue
        fig, ax = plt.subplots()
        ax.bar(range(len(vc)), vc.values, alpha=0.7)
        ax.set_xticks(range(len(vc)))
        ax.set_xticklabels([str(v) for v in vc.index], rotation=45, ha="right")
        ax.set_ylabel("Count")
        ax.set_title(f"Common Values of {humanize_col_label(col)}")
        auto_plot_add_figure(figures, fig)


def auto_plot_time_series(figures, df, numeric_cols):
    import matplotlib.pyplot as plt
    import pandas as pd

    if len(df) < AUTO_PLOT_MIN_ROWS_TIME_SERIES:
        return
    date_cols = [
        c
        for c in df.columns
        if not is_key_col(c)
        and (
            pd.api.types.is_datetime64_any_dtype(df[c])
            or (col_axis_kind(c) == "date" and pd.api.types.is_numeric_dtype(df[c]))
        )
    ]
    if not date_cols:
        return
    date_col = date_cols[0]
    is_epoch = pd.api.types.is_numeric_dtype(df[date_col])
    for col in numeric_cols[:AUTO_PLOT_MAX_TIME_SERIES]:
        if col == date_col:
            continue
        tmp = df[[date_col, col]].sort_values(date_col).dropna()
        if tmp.empty:
            continue
        fig, ax = plt.subplots()
        ax.plot(tmp[date_col].to_numpy(), tmp[col].to_numpy(), alpha=0.7)
        if is_epoch:
            label_axis(ax, "x", date_col)
        else:
            ax.set_xlabel(humanize_col_label(date_col))
        label_axis(ax, "y", col)
        ax.set_title(f"{humanize_col_label(col)} over time")
        auto_plot_add_figure(figures, fig)


def auto_plot_correlation(figures, df, numeric_cols):
    import itertools

    import matplotlib.pyplot as plt
    import numpy as np

    if len(numeric_cols) < AUTO_PLOT_MIN_CATEGORIES or len(df) < AUTO_PLOT_MIN_ROWS_CORRELATION:
        return
    corr = df[numeric_cols].corr()

    figsize = max(AUTO_PLOT_FIGSIZE_MIN, len(numeric_cols) * AUTO_PLOT_FIGSIZE_PER_COL)
    fig, ax = plt.subplots(figsize=(figsize, figsize))
    im = ax.imshow(corr, cmap="coolwarm", vmin=-1, vmax=1)
    ax.set_xticks(range(len(numeric_cols)))
    ax.set_xticklabels([humanize_col_label(c) for c in numeric_cols], rotation=45, ha="right")
    ax.set_yticks(range(len(numeric_cols)))
    ax.set_yticklabels([humanize_col_label(c) for c in numeric_cols])
    for i in range(len(numeric_cols)):
        for j in range(len(numeric_cols)):
            v = corr.iloc[i, j]
            if np.isfinite(v):
                ax.text(j, i, f"{v:.2f}", ha="center", va="center")
    fig.colorbar(im, ax=ax)
    ax.set_title("Correlation Heatmap")
    auto_plot_add_figure(figures, fig, tight=False)

    pairs = [
        (a, b, corr.loc[a, b])
        for a, b in itertools.combinations(numeric_cols, AUTO_PLOT_MIN_CATEGORIES)
        if np.isfinite(corr.loc[a, b])
    ]
    pairs.sort(key=lambda ab: abs(ab[2]), reverse=True)
    max_pairs = AUTO_PLOT_MAX_PAIRS if len(numeric_cols) > AUTO_PLOT_PAIRS_CAP_NUMERIC_COLS else len(pairs)
    for a, b, _ in pairs[:max_pairs]:
        fig, ax = plt.subplots()
        ax.scatter(df[a], df[b], s=3, alpha=0.5)
        label_axis(ax, "x", a)
        label_axis(ax, "y", b)
        ax.set_title(f"{humanize_col_label(b)} vs {humanize_col_label(a)}")
        auto_plot_add_figure(figures, fig)


def auto_plot_grouped(figures, df):
    import matplotlib.pyplot as plt
    import pandas as pd

    agg = df.attrs.get("plot_agg", "count")
    key_col = df.columns[0]
    for agg_col in df.columns[1:]:
        if not pd.api.types.is_numeric_dtype(df[agg_col]):
            continue
        fig, ax = plt.subplots()
        ax.bar(range(len(df)), df[agg_col].to_numpy(), alpha=0.7)
        ax.set_xticks(range(len(df)))
        ax.set_xticklabels([str(v) for v in df[key_col]], rotation=45, ha="right")
        label_axis(ax, "y", agg_col)
        label = humanize_col_label(agg_col)
        if agg != "count":
            label = f"{agg.capitalize()} {label}"
        ax.set_title(f"{label} per {humanize_col_label(key_col)}")
        auto_plot_add_figure(figures, fig)


def auto_plot_missing(figures, df):
    import matplotlib.pyplot as plt

    missing = df.isna().sum()
    missing = missing[missing > 0]
    if missing.empty:
        return
    fig, ax = plt.subplots()
    ax.bar(range(len(missing)), missing.values, alpha=0.7)
    ax.set_xticks(range(len(missing)))
    ax.set_xticklabels([humanize_col_label(c) for c in missing.index], rotation=45, ha="right")
    ax.set_ylabel("Count")
    ax.set_title("Missing Values per Column")
    auto_plot_add_figure(figures, fig)


def auto_plot(df, scale=None):
    """Analyze a dataframe like `library table analyze` and return a list of useful figures."""
    import pandas as pd

    figures = []

    if df.attrs.get("plot_grouped"):
        auto_plot_grouped(figures, df)
        return figures

    data_cols = [c for c in df.columns if not is_key_col(c)]
    numeric_cols = [c for c in data_cols if pd.api.types.is_numeric_dtype(df[c])]
    categorical_cols = [c for c in data_cols if c not in numeric_cols]

    auto_plot_histograms(figures, df, numeric_cols, scale)
    auto_plot_categories(figures, df, categorical_cols)
    auto_plot_time_series(figures, df, numeric_cols)
    auto_plot_correlation(figures, df, numeric_cols)
    auto_plot_missing(figures, df)
    return figures


def matplotlib_post(args, unknown_args):
    import matplotlib.pyplot as plt
    import pandas as pd

    if not unknown_args:
        args.plot_fn = functools.partial(auto_plot, scale=getattr(args, "scale", "auto"))
        return

    def plot_fn(df):
        actions = build_actions(unknown_args, [*df.columns, "index"])

        if any("index" in cols for _, cols, _, _ in actions):
            df = df.copy()
            df["index"] = range(len(df))

        def series(col):
            s = df[col]
            if not pd.api.types.is_numeric_dtype(s):
                return pd.to_numeric(s, errors="coerce")
            return s

        for method_name, cols, pargs, kwargs in actions:
            method = getattr(plt, method_name)

            # kwarg values that name a column are passed as the column data, e.g. c=size
            converted_kwargs = {
                key: (series(value) if isinstance(value, str) and value in df.columns else value)
                for key, value in kwargs.items()
            }

            if not cols:
                log.debug("Running plt.%s(%s, %s)", method_name, pargs, kwargs)
                method(*pargs, **converted_kwargs)
            elif len(cols) == 1:
                log.debug("Running plt.%s(df[%s], %s, %s)", method_name, cols[0], pargs, kwargs)
                s = series(cols[0])
                if method_name == "hist":
                    kind = getattr(args, "scale", "auto")
                    if kind == "auto":
                        kind = detect_distribution(s)
                    plot_histogram(plt.gca(), s, kind=kind, **converted_kwargs)
                else:
                    method(s, *pargs, **converted_kwargs)
            else:
                # the first column is x-axis and the rest are y-axes
                x = series(cols[0])
                for y_col in cols[1:]:
                    log.debug("Running plt.%s(df[%s], df[%s], %s, %s)", method_name, cols[0], y_col, pargs, kwargs)
                    method(x, series(y_col), *pargs, **converted_kwargs)

        auto_label_axes(plt, actions)

        return plt

    args.plot_fn = plot_fn


def qBittorrent(parent_parser):
    parser = parent_parser.add_argument_group("qBittorrent")
    parser.add_argument("--host", default="localhost", help="qBittorrent WebUI host")
    parser.add_argument("--port", type=int, default=8080, help="qBittorrent WebUI port")
    parser.add_argument("--username", help="qBittorrent WebUI username")
    parser.add_argument("--password", help="qBittorrent WebUI password")


def qBittorrent_paths(parent_parser):
    parser = parent_parser.add_argument_group("qBittorrent Paths")
    parser.add_argument("--download-drive", "--prefix", default=str(Path.cwd()), help="Download drive")
    parser.add_argument("--download-prefix", default="seeding", help="Download root")
    parser.add_argument("--temp-drive", help="Temporary download drive")
    parser.add_argument("--temp-prefix", default="downloading", help="Temporary download root")
    parser.add_argument(
        "--tracker-dirnames",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Add the tracker name as a subfolder of the download root",
    )


def torrents_start(parser):
    parser.add_argument("--stop", "--pause", action="store_true", default=False, help="Add torrent stopped")
    parser.add_argument("--force-start", action=argparse.BooleanOptionalAction, help="Add torrent force-started")
    parser.add_argument(
        "--match-size",
        action="store_true",
        help="Match existing files by size, update qBittorrent paths, recheck, and start only after reverting failed matches",
    )
    parser.add_argument(
        "--delete-torrent", action=argparse.BooleanOptionalAction, default=True, help="Delete torrent file after adding"
    )
    parser.add_argument(
        "--match-path",
        action="store_true",
        help="Match existing files by torrent-relative paths under the temp/download drives (and their prefixes), "
        "then set both paths to that location (overrides --tracker-dirnames)",
    )


def _qBittorrent_torrent_state(parser):
    parser.add_argument("--active", action="store_true", help="Include active torrents")
    parser.add_argument("--inactive", "--dead", action="store_true", help="Include inactive torrents")
    parser.add_argument("--now", action=argparse.BooleanOptionalAction, help="Include currently UL/DL torrents")
    parser.add_argument("--fast", action=argparse.BooleanOptionalAction, help="Include currently fast UL/DL torrents")
    parser.add_argument(
        "--dl-speed",
        "-D",
        action="append",
        help="""Constrain torrents to bitrates
-D 6           # 6 Mbps exactly (not likely)
-D-6           # less than 6 Mbps
-D+6           # more than 6 Mbps
-D 6%%10       # 6 Mbps ±10 percent (between 5 and 7 Mbps)
-D+50KB -b-700KB  # between 50 and 700 kbit/s""",
    )
    parser.add_argument(
        "--ul-speed",
        "--up-speed",
        "-U",
        action="append",
        help="""Constrain torrents to bitrates
-U 6           # 6 Mbps exactly (not likely)
-U-6           # less than 6 Mbps
-U+6           # more than 6 Mbps
-U 6%%10       # 6 Mbps ±10 percent (between 5 and 7 Mbps)
-U+50KB -b-700KB  # between 50 and 700 kbit/s""",
    )

    parser.add_argument("--stopped", "--paused", action=argparse.BooleanOptionalAction, help="Include stopped torrents")
    parser.add_argument("--missing", action=argparse.BooleanOptionalAction, help="Include missing torrents")
    parser.add_argument("--errored", action=argparse.BooleanOptionalAction, help="Include errored torrents")
    parser.add_argument("--moving", action=argparse.BooleanOptionalAction, help="Include moving torrents")
    parser.add_argument("--checking", action=argparse.BooleanOptionalAction, help="Include checking torrents")
    parser.add_argument("--queued", action=argparse.BooleanOptionalAction, help="Include queued torrents")

    parser.add_argument(
        "--complete",
        "--uploading",
        "--upload",
        "--up",
        "--ul",
        "--seeding",
        action="store_true",
        help="Include completed torrents",
    )
    parser.add_argument(
        "--completed",
        action="store_true",
        help="Include torrents with a recorded completion timestamp",
    )
    parser.add_argument(
        "--incomplete",
        "--downloading",
        "--download",
        "--down",
        "--dl",
        "--leeching",
        action="store_true",
        help="Include incomplete torrents",
    )
    parser.add_argument(
        "--any-exists", "--exists", action=argparse.BooleanOptionalAction, help="Include torrents with any file on-disk"
    )
    parser.add_argument(
        "--all-exists", action=argparse.BooleanOptionalAction, help="Include torrents with all files on-disk"
    )
    parser.add_argument(
        "--opened",
        action=argparse.BooleanOptionalAction,
        help="Include torrents with files currently in use by processes",
    )
    parser.add_argument("--private", action=argparse.BooleanOptionalAction, help="Match only private torrents")
    drive_filter = parser.add_mutually_exclusive_group()
    drive_filter.add_argument(
        "--different-drives",
        dest="different_drives",
        action="store_true",
        help="Include torrents whose incomplete and final paths are on different mountpoints",
    )
    drive_filter.add_argument(
        "--no-different-drives",
        "--same-drives",
        dest="different_drives",
        action="store_false",
        help="Include torrents whose incomplete and final paths are on the same mountpoint",
    )
    parser.set_defaults(different_drives=None)
    parser.add_argument(
        "--path-search",
        choices=["status", "download", "save", "both"],
        help="Path used by positional torrent searches: status, download, save, or both (content paths are always searched)",
    )


def _qBittorrent_torrent_constraints(parser):
    parser.add_argument(
        "--sizes",
        "--size",
        "-S",
        action="append",
        help="""Include torrents constrained by total file sizes (uses the same syntax as fd-find)
-S 6           # 6 MB exactly (not likely)
-S-6           # less than 6 MB
-S+6           # more than 6 MB
-S 6%%10       # 6 MB ±10 percent (between 5 and 7 MB)
-S+5GB -S-7GB  # between 5 and 7 GB""",
    )
    parser.add_argument(
        "--avg-sizes",
        action="append",
        help="""Include torrents constrained by average file sizes (uses the same syntax as fd-find)""",
    )
    parser.add_argument(
        "--file-count", "--files", action="append", help="Include torrents constrained by total file counts"
    )
    parser.add_argument("--seeders", action="append", help="Include torrents with N seeders")
    parser.add_argument("--leechers", action="append", help="Include torrents with N leechers")
    parser.add_argument("--time-added", action="append", help="Include torrents with N time since added")
    parser.add_argument("--time-stalled", action="append", help="Include torrents with N time since last activity")
    parser.add_argument("--time-unseeded", action="append", help="Include torrents with N time since last seeder")
    parser.add_argument("--time-active", action="append", help="Include torrents with N time active")
    parser.add_argument("--time-downloading", action="append", help="Include torrents with N time downloading")
    parser.add_argument(
        "--time-seeding", "--time-uploading", action="append", help="Include torrents with N time seeding"
    )
    parser.add_argument("--time-completed", action="append", help="Include torrents with N time completed")
    parser.add_argument("--time-remaining", "--eta", action="append", help="Include torrents with N time remaining")
    parser.add_argument("--priority", action="append", help="Include torrents with N priority")
    parser.add_argument("--progress", action="append", help="Include torrents with N%% progress")
    parser.add_argument("--remaining", action="append", help="Include torrents with N bytes remaining")
    parser.add_argument("--downloaded", action="append", help="Include torrents with N bytes downloaded")
    parser.add_argument("--uploaded", action="append", help="Include torrents with N bytes uploaded")
    parser.add_argument(
        "--downloaded-session",
        action="append",
        help="Include torrents with N bytes downloaded during the current session",
    )
    parser.add_argument(
        "--uploaded-session",
        action="append",
        help="Include torrents with N bytes uploaded during the current session",
    )
    parser.add_argument("--ratio", action="append", help="Include torrents with N ratio")
    parser.add_argument(
        "--tracker-count", "--trackers-count", action="append", help="Include only torrents with N number of trackers"
    )


def _qBittorrent_torrent_output(parser):
    parser.add_argument("--file-counts", action="store_true", help="Include file counts column (a bit slow)")
    parser.add_argument("--trackers", action="store_true", help="Include tracker column")
    parser.add_argument("--status", "--state", action="store_true", help="Include state column")
    parser.add_argument("--paths", action="store_true", help="Include downloading/seeding path columns")

    parser.add_argument(
        "--tagged", action=argparse_utils.ArgparseList, help="The tags to search for (exact match only)"
    )
    parser.add_argument(
        "--no-tagged", action=argparse_utils.ArgparseList, help="The tags to exclude (exact match only)"
    )
    parser.add_argument(
        "--tracker", action=argparse_utils.ArgparseList, help="The tracker to search for (exact match only)"
    )
    parser.add_argument(
        "--no-tracker", action=argparse_utils.ArgparseList, help="The tracker to exclude (exact match only)"
    )
    parser.add_argument("--limit", "-n", "-l", "-L", type=int, help="Limit number of torrents")

    parser.add_argument(
        "--file-search", "-s", action=argparse_utils.ArgparseList, help="The file path substring to search for"
    )
    parser.add_argument("--file-exclude", action=argparse_utils.ArgparseList, help="The file path substring to exclude")
    parser.add_argument(
        "--torrent-exclude",
        "-E",
        action=argparse_utils.ArgparseList,
        help="The info_hash, name, or save_path substring to exclude",
    )
    parser.add_argument(
        "--torrent-include",
        "-I",
        action=argparse_utils.ArgparseList,
        help="The info_hash, name, or save_path substring to include",
    )
    parser.add_argument("torrent_search", nargs="*", help="The info_hash, name, or save_path substring to search for")


def qBittorrent_torrents(parent_parser):
    parser = parent_parser.add_argument_group("qBittorrent Torrents")
    _qBittorrent_torrent_state(parser)
    _qBittorrent_torrent_constraints(parser)
    _qBittorrent_torrent_output(parser)


def qBittorrent_torrents_post(args):
    converters = {
        "sizes": nums.human_to_bytes,
        "dl_speed": (nums.human_to_bits, 8),
        "ul_speed": (nums.human_to_bits, 8),
        "remaining": nums.human_to_bytes,
        "downloaded": nums.human_to_bytes,
        "uploaded": nums.human_to_bytes,
        "downloaded_session": nums.human_to_bytes,
        "uploaded_session": nums.human_to_bytes,
        "avg_sizes": nums.human_to_bytes,
        "file_count": int,
        "tracker_count": int,
        "priority": int,
        "seeders": int,
        "leechers": int,
        "time_added": nums.human_to_seconds,
        "time_stalled": nums.human_to_seconds,
        "time_unseeded": nums.human_to_seconds,
        "time_active": nums.human_to_seconds,
        "time_downloading": nums.human_to_seconds,
        "time_seeding": nums.human_to_seconds,
        "time_completed": nums.human_to_seconds,
        "time_remaining": nums.human_to_seconds,
        "ratio": nums.float_from_percent,
        "progress": nums.float_from_percent,
    }
    for attribute, converter_spec in converters.items():
        value = getattr(args, attribute)
        if value:
            if isinstance(converter_spec, tuple):
                value = value * converter_spec[1]
                converter = converter_spec[0]
            else:
                converter = converter_spec
            setattr(args, attribute, sql_utils.parse_human_to_lambda(converter, value))

    if set(["active", "inactive"]).issubset(args.defaults.keys()) and (args.torrent_search or args.file_search):
        args.active = False
        args.inactive = False


def files(parent_parser, no_db=False):
    add_processed_filter(parent_parser)
    parse_fs = parent_parser.add_argument_group("Files")
    # parse_fs.add_argument("--errored", action=argparse.BooleanOptionalAction, help="Include files with read errors")
    # parse_fs.add_argument(
    #     "--opened",
    #     action=argparse.BooleanOptionalAction,
    #     help="Include files with files currently in use by other processes",
    # )

    parse_fs.add_argument("--type", action=argparse_utils.ArgparseList, help="The type of files to include")
    parse_fs.add_argument("--no-type", action=argparse_utils.ArgparseList, help="The type of files to exclude")

    if no_db:
        parse_fs.add_argument(
            "--sizes",
            "--size",
            "-S",
            action="append",
            help="""Constrain media to file sizes (uses the same syntax as fd-find)
    -S 6           # 6 MB exactly (not likely)
    -S-6           # less than 6 MB
    -S+6           # more than 6 MB
    -S 6%%10       # 6 MB ±10 percent (between 5 and 7 MB)
    -S+5GB -S-7GB  # between 5 and 7 GB""",
        )

        parse_fs.add_argument(
            "--time-created",
            action="append",
            default=[],
            help="""Constrain media by time_created
    --time-created='-3 days' (newer than)
    --time-created='+3 days' (older than)""",
        )
        parse_fs.add_argument(
            "--created-within",
            action="append",
            default=[],
            help="""Constrain media by time_created (newer than)
    --created-within '3 days'""",
        )
        parse_fs.add_argument(
            "--created-before",
            action="append",
            default=[],
            help="""Constrain media by time_created (older than)
    --created-before '3 years'""",
        )

        parse_fs.add_argument(
            "--time-modified",
            action="append",
            default=[],
            help="""Constrain media by time_modified
    --time-modified='-3 days' (newer than)
    --time-modified='+3 days' (older than)""",
        )
        parse_fs.add_argument(
            "--modified-within",
            "--changed-within",
            action="append",
            default=[],
            help="""Constrain media by time_modified (newer than)
    --modified-within '3 days'""",
        )
        parse_fs.add_argument(
            "--modified-before",
            "--changed-before",
            action="append",
            default=[],
            help="""Constrain media by time_modified (older than)
    --modified-before '3 years'""",
        )
        parse_fs.add_argument(
            "--time-deleted",
            action="append",
            default=[],
            help="""Constrain media by time_deleted
    --time-deleted='-3 days' (newer than)
    --time-deleted='+3 days' (older than)""",
        )


def files_post(args):
    if not getattr(args, "database", None):
        import time

        if args.sizes:
            args.sizes = sql_utils.parse_human_to_lambda(nums.human_to_bytes, args.sizes)

        now = time.time()

        # Calculate threshold timestamps for time_created
        created_within_thresholds = [now - nums.human_to_seconds(s) for s in args.created_within]
        created_before_thresholds = [now - nums.human_to_seconds(s) for s in args.created_before]

        def time_created_filter(timestamp):
            if timestamp is None:
                return False
            for threshold in created_within_thresholds:
                if timestamp < threshold:
                    return False
            for threshold in created_before_thresholds:
                if timestamp >= threshold:
                    return False
            return True

        args.time_created = time_created_filter

        # Calculate threshold timestamps for time_modified
        modified_within_thresholds = [now - nums.human_to_seconds(s) for s in args.modified_within]
        modified_before_thresholds = [now - nums.human_to_seconds(s) for s in args.modified_before]

        def time_modified_filter(timestamp):
            if timestamp is None:
                return False
            for threshold in modified_within_thresholds:
                if timestamp < threshold:
                    return False
            for threshold in modified_before_thresholds:
                if timestamp >= threshold:
                    return False
            return True

        args.time_modified = time_modified_filter

    if args.type:
        args.type = set(args.type)
    if args.no_type:
        args.no_type = set(args.no_type)
