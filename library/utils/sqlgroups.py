from library.utils import consts, db_utils, filter_engine, sql_utils
from library.utils.consts import DBType

media_select_sql = filter_engine.media_select_sql
perf_randomize_using_ids = filter_engine.perf_randomize_using_ids


def add_hostname_column(args):
    m_columns = db_utils.columns(args, "media")
    from library.utils.path_utils import domain_from_url

    args.db.register_function(domain_from_url, deterministic=True)
    if m_columns and "hostname" not in m_columns:
        args.db.execute("ALTER TABLE media ADD COLUMN hostname TEXT")
        m_columns.add("hostname")

    with args.db.conn:
        args.db.execute("UPDATE media SET hostname = domain_from_url(path) WHERE hostname IS NULL")
        args.db.execute("CREATE INDEX IF NOT EXISTS media_hostname_idx ON media (hostname)")
    return m_columns


def fs_sql(args, limit) -> tuple[str, dict]:
    m_columns = db_utils.columns(args, "media")
    args.table, m_columns = sql_utils.search_filter(args, m_columns)

    query = f"""
        SELECT
            {media_select_sql(args, m_columns)}
        FROM {args.table} m
        WHERE 1=1
            AND (1=1 {" ".join(args.filter_sql)})
            {" ".join(args.aggregate_filter_sql)}
        ORDER BY {args.sort or '1=1'}
        {sql_utils.limit_sql(limit, args.offset)}
    """

    return query, args.filter_bindings


def playlists_fs_sql(args, limit) -> tuple[str, dict]:
    pl_columns = db_utils.columns(args, "playlists")
    args.table, pl_columns = sql_utils.search_filter(args, pl_columns, table="playlists")

    query = f"""
        SELECT
            m.*
        FROM {args.table} m
        WHERE 1=1
            AND (1=1 {" ".join(args.filter_sql)})
            {" ".join(args.aggregate_filter_sql)}
        ORDER BY {args.sort or '1=1'}
        {sql_utils.limit_sql(limit, args.offset)}
    """

    return query, args.filter_bindings


def media_sql(args) -> tuple[str, dict]:
    m_columns = db_utils.columns(args, "media")
    h_columns = db_utils.columns(args, "history")
    args.table, m_columns = sql_utils.search_filter(args, m_columns)

    perf_randomize_using_ids(args)

    select_sql = media_select_sql(args, m_columns)

    query = f"""WITH m as (
            SELECT
                m.rowid as id
                , SUM(CASE WHEN h.done = 1 THEN 1 ELSE 0 END) play_count
                , MIN(h.time_played) time_first_played
                , MAX(h.time_played) time_last_played
                {', FIRST_VALUE(h.playhead) OVER (PARTITION BY h.media_id ORDER BY h.time_played DESC) playhead' if 'playhead' in h_columns else ''}
                , *
            FROM {args.table} m
            LEFT JOIN history h on h.media_id = m.rowid
            WHERE 1=1
                AND (1=1 {" ".join(args.filter_sql)})
            GROUP BY m.rowid, m.path
        )
        SELECT
            {select_sql}
            , play_count
            , time_first_played
            , time_last_played
            , playhead
        FROM m
        WHERE 1=1
            {" ".join(args.aggregate_filter_sql)}
        ORDER BY {args.sort or '1=1'}
        {sql_utils.limit_sql(args.limit, args.offset)}
    """

    args.filter_sql = [
        s for s in args.filter_sql if "in (select id from media" not in s
    ]  # only use random id constraint in first query

    return query, args.filter_bindings


def historical_media(args):
    m_columns = args.db["media"].columns_dict
    args.table, m_columns = sql_utils.search_filter(args, m_columns)

    query = f"""WITH m as (
            SELECT
                SUM(CASE WHEN h.done = 1 THEN 1 ELSE 0 END) play_count
                , MIN(h.time_played) time_first_played
                , MAX(h.time_played) time_last_played
                , FIRST_VALUE(h.playhead) OVER (PARTITION BY h.media_id ORDER BY h.time_played DESC) playhead
                , path
                {', title' if 'title' in m_columns else ''}
                {', duration' if 'duration' in m_columns else ''}
                {', subtitle_count' if 'subtitle_count' in m_columns else ''}
            FROM {args.table} m
            JOIN history h on h.media_id = m.rowid
            WHERE 1=1
            {sql_utils.filter_time_played(args)}
            {'AND COALESCE(time_deleted, 0)=0' if args.hide_deleted else ""}
            {"AND COALESCE(time_deleted, 0)>0" if args.only_deleted else ""}
            GROUP BY m.rowid, m.path
        )
        SELECT *
        FROM m
        WHERE 1=1
            {" ".join([" and " + w for w in args.where])}
            {sql_utils.filter_play_count(args)}
        ORDER BY time_last_played desc {', path' if args.completed else ', playhead desc' }
        {sql_utils.limit_sql(args.limit, args.offset)}
    """
    return query, args.filter_bindings


def construct_links_query(args, limit) -> tuple[str, dict]:
    m_columns = add_hostname_column(args)
    args.table, m_columns = sql_utils.search_filter(args, m_columns)

    if getattr(args, "category", None) and "category" in m_columns:
        args.filter_sql.append("and category = :category")
        args.filter_bindings["category"] = args.category

    args.select = ["path"]
    if args.cols:
        args.select.extend(args.cols)
    for s in ["title", "hostname", "category"]:
        if s in m_columns:
            args.select.append(s)

    query = f"""WITH m as (
            SELECT
                {', '.join(args.select) if args.select else ''}
                , COALESCE(MAX(h.time_played), 0) time_last_played
                , SUM(CASE WHEN h.done = 1 THEN 1 ELSE 0 END) play_count
                , time_deleted
            FROM {args.table} m
            LEFT JOIN history h on h.media_id = m.rowid
            WHERE 1=1
                AND (1=1 {" ".join(args.filter_sql)})
            GROUP BY m.rowid
        )
        SELECT
        {', '.join(args.select) if args.select else ''}
        {", time_last_played" if args.print else ''}
    FROM m
    WHERE 1=1
        {" ".join(args.aggregate_filter_sql)}
    ORDER BY {args.sort or '1=1'}
        , play_count
        {", ROW_NUMBER() OVER ( PARTITION BY hostname )" if "hostname" in m_columns else ", ROW_NUMBER() OVER ( PARTITION BY domain_from_url(path) )"}
        {', ROW_NUMBER() OVER ( PARTITION BY category )' if 'category' in m_columns else ''}
        , random()
    {sql_utils.limit_sql(limit, args.offset)}
    """

    return query, args.filter_bindings


def construct_tabs_query(args) -> tuple[str, dict]:
    m_columns = add_hostname_column(args)
    args.table, m_columns = sql_utils.search_filter(args, m_columns)

    query = f"""WITH media_history as (
            SELECT
                path
                , frequency
                , COALESCE(MAX(h.time_played), 0) time_last_played
                , SUM(CASE WHEN h.done = 1 THEN 1 ELSE 0 END) play_count
                , time_deleted
                {', hostname' if 'hostname' in m_columns else ''}
                , category
            FROM {args.table} m
            LEFT JOIN history h on h.media_id = m.rowid
            WHERE 1=1
                AND (1=1 {" ".join(args.filter_sql)})
            GROUP BY m.rowid
        ), time_valid_tabs as (
            SELECT
                CASE
                    WHEN frequency = 'daily' THEN cast(STRFTIME('%s', datetime( time_last_played, 'unixepoch', '+1 Day', '-5 minutes' )) as int)
                    WHEN frequency = 'weekly' THEN cast(STRFTIME('%s', datetime( time_last_played, 'unixepoch', '+7 Days', '-5 minutes' )) as int)
                    WHEN frequency = 'monthly' THEN cast(STRFTIME('%s', datetime( time_last_played, 'unixepoch', '+1 Month', '-5 minutes' )) as int)
                    WHEN frequency = 'quarterly' THEN cast(STRFTIME('%s', datetime( time_last_played, 'unixepoch', '+3 Months', '-5 minutes' )) as int)
                    WHEN frequency = 'yearly' THEN cast(STRFTIME('%s', datetime( time_last_played, 'unixepoch', '+1 Year', '-5 minutes' )) as int)
                END time_valid
                , m.*
                {', ' + ', '.join(args.cols) if args.cols else ''}
            FROM media_history m
            WHERE 1=1
                {" ".join(args.aggregate_filter_sql)}
                {f"and time_valid < {consts.today_stamp()}" if not args.print else ''}
        )
    SELECT
        path
        , frequency
        {", time_last_played" if args.print else ''}
        , time_valid
        {', ' + ', '.join(args.cols) if args.cols else ''}
    FROM (
        SELECT
            CASE WHEN frequency = 'daily' THEN 1
            ELSE ROW_NUMBER() OVER (
                PARTITION BY {"hostname" if "hostname" in m_columns else "domain_from_url(path)"}, frequency = 'daily'
                ORDER BY 1=1
                    {', time_last_played desc, time_valid desc, path' if args.print else ''}
                    , frequency = 'daily' desc
                    , frequency = 'weekly' desc
                    , frequency = 'monthly' desc
                    , frequency = 'quarterly' desc
                    , frequency = 'yearly' DESC
                    , play_count
                    , time_valid
                    , time_last_played
            )
            END hostname_rank
            , m.*
        FROM time_valid_tabs m
        ) m
    WHERE 1=1
        {'and hostname_rank <= ' + str(args.max_same_domain) if args.max_same_domain else ''}
    ORDER BY 1=1
        {', time_last_played desc, time_valid desc, path' if args.print else ''}
        , frequency = 'daily' desc
        , frequency = 'weekly' desc
        , frequency = 'monthly' desc
        , frequency = 'quarterly' desc
        , frequency = 'yearly' DESC
        , play_count
        , time_valid
        , time_last_played
        {', ' + args.sort if args.sort not in args.defaults else ''}
        , ROW_NUMBER() OVER ( PARTITION BY
            play_count
            , frequency
            , {"hostname" if "hostname" in m_columns else "domain_from_url(path)"}
            , category
        ) -- prefer to spread hostname, category over time
        , random()
    {sql_utils.limit_sql(args.limit, args.offset)}
    """

    return query, args.filter_bindings


def construct_captions_search_query(args) -> tuple[str, dict]:
    m_columns = db_utils.columns(args, "media")
    c_columns = db_utils.columns(args, "captions")

    m_table, m_columns = sql_utils.search_filter(args, m_columns)

    table = "captions"
    cols = args.cols or ["path", "text", "time", "title"]

    is_fts = args.db["captions"].detect_fts()
    if is_fts and args.search_captions:
        table, search_bindings = sql_utils.fts_search_sql(
            "captions",
            fts_table=is_fts,
            include=args.search_captions,
            exclude=args.exclude,
            flexible=args.flexible_search,
        )
        args.filter_bindings = {**args.filter_bindings, **search_bindings}
        c_columns = {*c_columns, "rank"}
        cols.append("id")
        cols.append("rank")
        search_sql = []
    else:  # only exclude or no-fts
        search_sql, search_bindings = sql_utils.construct_search_bindings(
            include=args.search_captions,
            exclude=args.exclude,
            columns=["text"],
            exact=args.exact,
            flexible_search=args.flexible_search,
        )
        args.filter_bindings = {**args.filter_bindings, **search_bindings}

    args.select = [c for c in cols if c in {*c_columns, *m_columns, "*"}]

    select_sql = "\n        , ".join(args.select)
    limit_sql = "LIMIT " + str(args.limit) if args.limit else ""
    query = f"""WITH c as (
        SELECT * FROM {table} m
        WHERE 1=1
            {" ".join(search_sql)}
    )
    SELECT
        {select_sql}
    FROM c
    JOIN {m_table} m on m.rowid = c.media_id
    WHERE 1=1
        {" ".join(args.aggregate_filter_sql)}
    ORDER BY 1=1
        , {args.sort}
    {limit_sql}
    """

    return query, args.filter_bindings


def construct_playlists_query(args) -> tuple[str, dict]:
    pl_columns = db_utils.columns(args, "playlists")

    pl_table = "playlists"
    if args.db["playlists"].detect_fts() and args.include:
        pl_table, search_bindings = sql_utils.fts_search_sql(
            "playlists",
            fts_table=args.db["playlists"].detect_fts(),
            include=args.include,
            exclude=args.exclude,
            flexible=args.flexible_search,
        )
        args.filter_bindings = {**args.filter_bindings, **search_bindings}
    else:  # only exclude or no-fts
        search_sql, search_bindings = sql_utils.construct_search_bindings(
            include=args.include,
            exclude=args.exclude,
            columns=[k for k in pl_columns if k in db_utils.config["playlists"]["search_columns"] if k in pl_columns],
            exact=args.exact,
            flexible_search=args.flexible_search,
        )
        args.filter_sql.extend(search_sql)
        args.filter_bindings = {**args.filter_bindings, **search_bindings}

    query = f"""SELECT *
    FROM {pl_table} m
    WHERE 1=1
        AND (1=1 {" ".join(args.filter_sql)})
        {'AND extractor_key != "Local"' if args.online_media_only else ''}
        {'AND extractor_key = "Local"' if args.local_media_only else ''}
    ORDER BY 1=1
        {', ' + args.playlists_sort if args.playlists_sort else ''}
        , path
        , random()
    {sql_utils.limit_sql(args.limit, args.offset)}
    """

    return query, args.filter_bindings


def construct_download_query(args, dl_status=False) -> tuple[str, dict]:
    m_columns = db_utils.columns(args, "media")
    pl_columns = db_utils.columns(args, "playlists")
    args.filter_sql = getattr(args, "filter_sql", [])
    args.filter_bindings = getattr(args, "filter_bindings", {})

    args.table, m_columns = sql_utils.search_filter(args, m_columns)

    safe_filter = False
    if getattr(args, "safe", False) and not getattr(args, "extract_links", False):
        # Filter in SQL so `--limit` can backfill supported URLs. With link extraction the rows
        # are pages, not downloads: `--safe` is applied to the extracted links instead.
        # `download._download` re-checks rows that did not come from this query
        # (--from-json / positional paths).
        from library.download.download import safe_supported

        def is_supported(url):
            return safe_supported(args, url)

        if getattr(args, "db", None) is not None:
            args.db.register_function(is_supported, deterministic=True)
        safe_filter = True

    time_modified_filter = ""
    if "time_modified" in m_columns and not dl_status:
        time_modified_filter = f"""cast(STRFTIME('%s',
            datetime( COALESCE(m.time_modified,0), 'unixepoch', '+{args.retry_delay}')
            ) as int) < STRFTIME('%s', datetime())"""

    has_subtitle_columns = (
        "time_subtitle_downloaded" in m_columns
        and "time_subtitle_modified" in m_columns
        and "webpath" in m_columns
    )
    include_subtitle_retries = (
        has_subtitle_columns
        and not dl_status
        and not getattr(args, "extract_links", False)
        and getattr(args, "profile", None) in (None, DBType.auto, DBType.video)
    )
    if not dl_status:
        video_conditions = ["COALESCE(m.time_downloaded,0) = 0", "m.path LIKE 'http%'"]
        if "download_attempts" in m_columns:
            video_conditions.append(f"COALESCE(m.download_attempts,0) < {args.download_retries}")
        if time_modified_filter:
            video_conditions.append(time_modified_filter)

        if include_subtitle_retries:
            subtitle_conditions = [
                "COALESCE(m.time_downloaded,0) > 0",
                "m.path NOT LIKE 'http%'",
                "COALESCE(m.webpath,'') LIKE 'http%'",
                "COALESCE(m.time_deleted,0) = 0",
                "m.time_subtitle_downloaded = 0",
                f"""cast(STRFTIME('%s',
                    datetime( COALESCE(m.time_subtitle_modified,0), 'unixepoch', '+{args.retry_delay}')
                    ) as int) < STRFTIME('%s', datetime())""",
            ]
            if "download_attempts" in m_columns:
                subtitle_conditions.append(f"COALESCE(m.download_attempts,0) < {args.download_retries}")
            condition_sql = (
                "AND (("
                + " AND ".join(video_conditions)
                + ") OR ("
                + " AND ".join(subtitle_conditions)
                + "))"
            )
        else:
            condition_sql = "AND " + " AND ".join(video_conditions)
    else:
        condition_sql = ""

    safe_filter_sql = ""
    if safe_filter:
        if "webpath" in m_columns:
            safe_filter_sql = "AND (is_supported(m.path) OR is_supported(COALESCE(m.webpath, '')))"
        else:
            safe_filter_sql = "AND is_supported(m.path)"

    same_subdomain = """AND m.path like (
        SELECT '%' || SUBSTR(m.path, INSTR(m.path, '//') + 2, INSTR( SUBSTR(m.path, INSTR(m.path, '//') + 2), '/') - 1) || '%'
        FROM media
        WHERE 1=1
            AND COALESCE(m.time_downloaded,0) = 0
            AND COALESCE(m.time_deleted,0) = 0
        ORDER BY RANDOM()
        LIMIT 1
    )"""

    is_media_playlist = "playlists_id" in m_columns and "id" in pl_columns
    query = f"""select
            m.rowid as id
            {', m.playlists_id' if "playlists_id" in m_columns else ''}
            , m.path
            {', p.path playlist_path' if is_media_playlist else ''}
            {', m.category' if 'category' in m_columns else ''}
            {', m.title' if 'title' in m_columns else ''}
            {', m.duration' if 'duration' in m_columns else ''}
            , m.time_created
            {', m.size' if 'size' in m_columns else ''}
            {', m.time_modified' if 'time_modified' in m_columns else ''}
            {', m.download_attempts' if 'download_attempts' in m_columns else ''}
            {', m.time_downloaded' if 'time_downloaded' in m_columns else ''}
            {', m.time_subtitle_downloaded' if 'time_subtitle_downloaded' in m_columns else ''}
            {', m.time_subtitle_modified' if 'time_subtitle_modified' in m_columns else ''}
            {', m.time_deleted' if 'time_deleted' in m_columns else ''}
            {', m.error' if 'error' in m_columns and args.verbose >= consts.LOG_DEBUG else ''}
            {', p.extractor_config' if is_media_playlist and 'extractor_config' in pl_columns else ''}
            {', p.extractor_key' if is_media_playlist and 'extractor_key' in pl_columns else ", 'Playlist-less media' as extractor_key"}
        FROM {args.table} m
        {'LEFT JOIN playlists p on p.id = m.playlists_id' if is_media_playlist else ''}
        WHERE 1=1
            {condition_sql}
            {safe_filter_sql}
            {'and COALESCE(p.time_deleted, 0) = 0' if is_media_playlist and 'time_deleted' in pl_columns and args.hide_deleted else ''}
            {same_subdomain if getattr(args, 'same_domain', False) else ''}
            {'AND (score IS NULL OR score > 7)' if 'score' in m_columns else ''}
            {'AND (upvote_ratio IS NULL OR upvote_ratio > 0.73)' if 'upvote_ratio' in m_columns else ''}
            AND (1=1 {" ".join(args.filter_sql)})
        ORDER BY 1=1
            {', CASE WHEN COALESCE(m.time_downloaded,0) = 0 THEN 0 ELSE 1 END' if include_subtitle_retries else ''}
            {', COALESCE(m.time_modified, 0) = 0 DESC' if 'time_modified' in m_columns else ''}
            {', m.error IS NULL DESC' if 'error' in m_columns else ''}
            {', ' + args.sort if 'sort' not in args.defaults else ''}
            {', p.extractor_key IS NOT NULL DESC' if is_media_playlist and 'extractor_key' in pl_columns and 'sort' in args.defaults else ''}
            , random()
        {sql_utils.limit_sql(args.limit, args.offset)}
    """

    return query, args.filter_bindings
