import json, os, sqlite3

from library.database.manage.dedupe_db import dedupe_rows
from library.utils import consts, date_utils, db_utils, iterables, objects
from library.utils.log_utils import log


def _quote_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _drop_path_only_unique_indexes(args) -> None:
    for index in args.db.execute("PRAGMA index_list(playlists)").fetchall():
        index_name = index[1]
        if not index[2]:
            continue
        quoted_index_name = _quote_identifier(index_name)
        index_columns = [row[2] for row in args.db.execute(f"PRAGMA index_info({quoted_index_name})")]
        if index_columns == ["path"]:
            args.db.execute(f"DROP INDEX {quoted_index_name}")


"""
playlists table
    profile = Type of extractor -- consts.DBType
    extractor_key = Name of the Extractor -- "Local", "Imgur", "YouTube"
    extractor_playlist_id = ID that the extractor uses to refer to playlists (yt-dlp playlist_id)

media table
    extractor_id = ID that the Extractor uses to refer to media
    playlists_id = Foreign key to playlists table
"""


def create(args):
    args.db.execute(
        """
        CREATE TABLE IF NOT EXISTS playlists (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            time_created INTEGER DEFAULT (strftime('%s', 'now')),
            time_modified INTEGER,
            time_deleted INTEGER,
            hours_update_delay INTEGER DEFAULT 70,
            path TEXT NOT NULL,
            extractor_config TEXT DEFAULT '{}'
        );
        """
    )
    _drop_path_only_unique_indexes(args)
    try:
        args.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS playlists_uniq_path_idx ON playlists (path, extractor_config);"
        )
    except sqlite3.IntegrityError:
        dedupe_rows(args, "playlists", ["rowid"], ["path", "extractor_config"])
        args.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS playlists_uniq_path_idx ON playlists (path, extractor_config);"
        )
    db_utils.tune_table_indexes(args.db, "playlists")


def consolidate(args, v: dict) -> dict:
    upload_time = date_utils.tube_date(v)

    cv = {}
    cv["profile"] = iterables.safe_unpack(getattr(args, "profile", None), v.pop("profile", None))
    cv["time_uploaded"] = upload_time
    cv["time_modified"] = consts.now()
    cv["time_deleted"] = 0

    cv["extractor_config"] = json.dumps(
        {
            **(v.pop("extractor_config", None) or {}),
            **(getattr(args, "extractor_config", None) or {}),
        },
        sort_keys=True,
    )

    cv["extractor_key"] = iterables.safe_unpack(
        v.pop("ie_key", None),
        v.pop("extractor_key", None),
        v.pop("extractor", None),
    )
    cv["extractor_playlist_id"] = iterables.safe_unpack(v.pop("playlist_id", None), v.pop("id", None))
    cv["title"] = iterables.safe_unpack(v.get("playlist_title"), v.pop("title", None))

    cv["uploader"] = iterables.safe_unpack(
        v.pop("playlist_uploader_id", None),
        v.pop("playlist_uploader", None),
        v.pop("playlist_channel_id", None),
        v.pop("playlist_channel", None),
        v.pop("channel_id", None),
        v.pop("uploader_url", None),
        v.pop("channel_url", None),
        v.pop("uploader", None),
        v.pop("channel", None),
        v.pop("uploader_id", None),
    )

    v = {
        k: v
        for k, v in v.items()
        if not (k.startswith("_") or k in consts.MEDIA_KNOWN_KEYS + consts.PLAYLIST_KNOWN_KEYS or v is None)
    }
    if v != {}:
        log.info("Extra playlists data %s", v)
        # breakpoint()

    return objects.dict_filter_bool(cv) or {}


def _normalize_extractor_config(args, extractor_config=None) -> str:
    extractor_config = (
        getattr(args, "extractor_config", None) if extractor_config is None else extractor_config
    )
    if isinstance(extractor_config, str):
        try:
            extractor_config = json.loads(extractor_config)
        except json.JSONDecodeError:
            return extractor_config
    return json.dumps(extractor_config or {}, sort_keys=True)


def get_id(args, playlist_path, extractor_config=None) -> int | None:
    config = _normalize_extractor_config(args, extractor_config)
    return args.db.pop(
        "select id from playlists where path=? and extractor_config=?",
        [str(playlist_path), config],
    )


def get_ids(args, playlist_paths) -> list[int]:
    playlist_paths = iterables.conform(playlist_paths)
    if not playlist_paths:
        return []
    return [
        row["id"]
        for row in args.db.query(
            "select id from playlists where path in (" + ",".join(["?"] * len(playlist_paths)) + ")",
            playlist_paths,
        )
    ]


def add_entry(args, entry):
    entry = {**entry, "extractor_config": _normalize_extractor_config(args, entry.get("extractor_config"))}
    playlists_id = get_id(args, entry["path"], entry["extractor_config"])
    if getattr(args, "simulate", False):
        return playlists_id

    if playlists_id:
        entry["id"] = playlists_id
        entry["time_modified"] = consts.now()
        entry["time_deleted"] = 0
        args.db["playlists"].upsert(entry, pk="id", alter=True)
    else:
        _drop_path_only_unique_indexes(args)
        entry["time_created"] = consts.APPLICATION_START
        entry["hours_update_delay"] = 70  # about three days
        args.db["playlists"].insert(entry, alter=True)
        playlists_id = get_id(args, entry["path"], entry["extractor_config"])
        assert playlists_id is not None
    return playlists_id


def exists(args, playlist_path, extractor_config=None) -> bool:
    config = _normalize_extractor_config(args, extractor_config)
    try:
        known = args.db.pop(
            "select 1 from playlists where path=? and extractor_config=?",
            [str(playlist_path), config],
        )
    except sqlite3.OperationalError as excinfo:
        log.debug(excinfo)
        return False
    if known is None:
        return False
    return True


def get_parentpath_playlists_id(args, playlist_path, extractor_config=None) -> int | None:
    config = _normalize_extractor_config(args, extractor_config)
    try:
        known = args.db.pop(
            "SELECT id FROM playlists WHERE ? LIKE path || ? || '%' AND path != ? AND extractor_config=?",
            [str(playlist_path), os.sep, str(playlist_path), config],
        )
    except sqlite3.OperationalError as excinfo:
        log.debug(excinfo)
        return None
    return known


def mark_media_deleted(args, playlist_paths) -> int:
    if getattr(args, "simulate", False):
        return 0

    playlist_paths = iterables.conform(playlist_paths)
    playlist_ids = get_ids(args, playlist_paths)

    deleted_playlist_count = 0
    deleted_media_count = 0
    if playlist_ids:
        df_chunked = iterables.chunks(playlist_ids, consts.SQLITE_PARAM_LIMIT)
        for chunk_ids in df_chunked:
            with args.db.conn:
                cursor = args.db.conn.execute(
                    f"""update playlists
                    set time_deleted={consts.APPLICATION_START}
                    where id in ("""
                    + ",".join(["?"] * len(chunk_ids))
                    + ")",
                    (*chunk_ids,),
                )
                deleted_playlist_count += cursor.rowcount

        try:
            df_chunked = iterables.chunks(playlist_ids, consts.SQLITE_PARAM_LIMIT)
            for chunk_ids in df_chunked:
                with args.db.conn:
                    cursor = args.db.conn.execute(
                        f"""UPDATE media
                        SET time_deleted={consts.APPLICATION_START}
                        WHERE playlists_id in ("""
                        + ",".join(["?"] * len(chunk_ids))
                        + ")",
                        (*chunk_ids,),
                    )
                    deleted_media_count += cursor.rowcount
        except sqlite3.OperationalError:  # no such column: playlists_id
            pass

    log.info(f"Deleted {deleted_playlist_count} playlists ({deleted_media_count} media records)")

    return deleted_playlist_count


def delete_subpath_playlists(args, playlist_path, replacement_playlist_id=None, extractor_config=None) -> int | None:
    if getattr(args, "simulate", False):
        return 0

    config = _normalize_extractor_config(args, extractor_config)
    subpath_filter = """
        COALESCE(time_deleted, 0)=0
        AND path LIKE ?
        AND path != ?
        AND extractor_config = ?
    """
    subpath_params = [str(playlist_path) + os.sep + "%", str(playlist_path), config]

    if replacement_playlist_id:
        try:
            with args.db.conn:
                args.db.conn.execute(
                    f"""
                    UPDATE media
                    SET playlists_id = ?
                    WHERE playlists_id IN (
                        SELECT id FROM playlists WHERE {subpath_filter}
                    )
                    """,
                    [replacement_playlist_id, *subpath_params],
                )
        except sqlite3.OperationalError:
            pass

    try:
        with args.db.conn:
            args.db.conn.execute(
                f"""
                DELETE from playlists
                WHERE {subpath_filter}
                """,
                subpath_params,
            )
    except sqlite3.OperationalError:
        pass


def add(args, playlist_path: str, info: dict, check_subpath=False, extractor_key=None) -> int:
    playlist_path = playlist_path.strip()
    playlist = consolidate(args, objects.dumbcopy(info))
    config = playlist.get("extractor_config", _normalize_extractor_config(args))
    if playlist_path and check_subpath:
        parentpath_playlist_id = get_parentpath_playlists_id(args, playlist_path, config)
        if parentpath_playlist_id:
            return parentpath_playlist_id

    if playlist_path:
        playlist = {**playlist, "path": playlist_path}
    if extractor_key:
        playlist["extractor_key"] = extractor_key
    playlists_id = add_entry(args, objects.dict_filter_bool(playlist) or {})
    if playlist_path and check_subpath:
        delete_subpath_playlists(
            args,
            playlist_path,
            replacement_playlist_id=playlists_id,
            extractor_config=config,
        )
    return playlists_id


def media_exists(args, path, playlist_path, extractor_config=None) -> bool:
    m_columns = db_utils.columns(args, "media")
    config = _normalize_extractor_config(args, extractor_config)

    try:
        known = args.db.execute(
            f"select 1 from media where playlists_id in (select id from playlists where path = ? and extractor_config = ?) and (path=? or {'webpath' if 'webpath' in m_columns else 'path'}=?)",
            [str(playlist_path), config, str(path), str(path)],
        ).fetchone()
    except sqlite3.OperationalError as excinfo:
        log.debug(excinfo)
        return False

    if known is None:
        return False
    return True


def update_more_frequently(args, playlist_path, extractor_config=None) -> None:
    if getattr(args, "simulate", False):
        return

    if "playlists" not in args.db.table_names():
        return

    config = _normalize_extractor_config(args, extractor_config)
    try:
        with args.db.conn:
            args.db.conn.execute(
                """
                UPDATE playlists
                SET time_modified = cast(STRFTIME('%s', 'now') as int)
                , hours_update_delay = CASE
                    WHEN 0.3 * hours_update_delay <= 1 THEN 1
                    WHEN 0.3 * hours_update_delay >= 8760 THEN 8760
                    ELSE cast(0.3 * hours_update_delay as int)
                END
                WHERE hours_update_delay IS NOT NULL
                    AND path = ?
                    AND extractor_config = ?
                """,
                [playlist_path, config],
            )
    except sqlite3.OperationalError:
        with args.db.conn:
            args.db.conn.execute("ALTER TABLE playlists ADD COLUMN hours_update_delay INTEGER DEFAULT 70")


def update_less_frequently(args, playlist_path, extractor_config=None) -> None:
    if getattr(args, "simulate", False):
        return

    if "playlists" not in args.db.table_names():
        return

    config = _normalize_extractor_config(args, extractor_config)
    try:
        with args.db.conn:
            args.db.conn.execute(
                """
                UPDATE playlists
                SET time_modified = cast(STRFTIME('%s', 'now') as int)
                ,   hours_update_delay = CASE
                    WHEN 2 * hours_update_delay <= 1 THEN 1
                    WHEN 2 * hours_update_delay >= 8760 THEN 8760
                    ELSE 2 * hours_update_delay
                END
                WHERE hours_update_delay IS NOT NULL
                    AND path = ?
                    AND extractor_config = ?
                """,
                [playlist_path, config],
            )
    except sqlite3.OperationalError:
        with args.db.conn:
            args.db.conn.execute("ALTER TABLE playlists ADD COLUMN hours_update_delay INTEGER DEFAULT 70")


def get_all(args, cols="path, extractor_config", sql_filters=None, order_by="random()") -> list[dict]:
    pl_columns = db_utils.columns(args, "playlists")
    if sql_filters is None:
        sql_filters = []
    if "time_deleted" in pl_columns:
        sql_filters.append("AND COALESCE(time_deleted,0) = 0")
    if "hours_update_delay" in pl_columns and not getattr(args, "force", False):
        sql_filters.append("AND (cast(STRFTIME('%s', 'now') as int) - time_modified) >= (hours_update_delay * 60 * 60)")

    try:
        known_playlists = list(
            args.db.query(f"select {cols} from playlists where 1=1 {' '.join(sql_filters)} order by {order_by}"),
        )
    except TypeError:
        known_playlists = []
    return known_playlists


def log_problem(args, playlist_path) -> None:
    if exists(args, playlist_path):
        log.warning("Start of known playlist reached %s", playlist_path)
    else:
        log.warning("Could not add playlist %s", playlist_path)


def save_undownloadable(args, playlist_path) -> None:
    entry = {"extractor_config": args.extractor_config}
    add_entry(args, consolidate(args, entry) | {"path": playlist_path})

    if args.action == consts.SC.tube_update:
        update_less_frequently(args, playlist_path, args.extractor_config)
