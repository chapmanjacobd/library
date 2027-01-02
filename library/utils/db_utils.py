import contextlib, itertools, os, shlex, sqlite3, struct
from collections.abc import Iterable
from pathlib import Path
from textwrap import dedent
from typing import Any, NoReturn

from library.utils import consts, duck_utils, iterables, nums, strings
from library.utils.log_utils import log

from sqlite_utils import Database


def trace(sql, params) -> None:
    sql = strings.remove_consecutives(dedent(sql), "\n")
    log.info(f"SQL: {sql} - params: {params}")


SQLITE_HEADER_SIZE = 100

# Concurrent lb commands share one database file. The default 5s wait expires
# during a busy scan, and the default FULL synchronous mode pays an fsync for
# every small write. NORMAL in WAL mode keeps the file consistent after a
# crash; only the last commits can be lost if the OS itself crashes.
SQLITE_BUSY_TIMEOUT_MS = 30_000
SQLITE_SYNCHRONOUS = "NORMAL"

# DuckDB can read a SQLite file in place, but importing it costs about 0.2s.
# Only route commands where a full scan dominates that fixed cost, and only for
# databases large enough that the scan does. LIBRARY_DUCKDB_ATTACH=on forces it,
# =off disables it.
DUCKDB_ATTACH_ACTIONS = {"stats"}
DUCKDB_ATTACH_MIN_BYTES = 512 * 1024 * 1024
DUCKDB_ATTACH_ENV = "LIBRARY_DUCKDB_ATTACH"


def _is_corruption_error(excinfo: sqlite3.DatabaseError) -> bool:
    message = str(excinfo).lower()
    return any(hint in message for hint in ["malformed", "not a database", "corrupt", "disk image"])


def _header_size_mismatch(database: str) -> str | None:
    """Describe a database file that is shorter than its own header claims.

    This is the signature of an interrupted copy or a partially-written restore.

    Returns
    -------
    str | None
        A size mismatch description, or None when the file is too short to tell
        or when a WAL file may hold the missing pages.

    """
    wal_path = Path(f"{database}-wal")
    if wal_path.exists() and wal_path.stat().st_size > 0:
        return None

    try:
        with open(database, "rb") as f:
            header = f.read(SQLITE_HEADER_SIZE)
        actual_size = Path(database).stat().st_size
    except OSError:
        return None

    if len(header) < SQLITE_HEADER_SIZE or not header.startswith(b"SQLite format 3\x00"):
        return None

    page_size = struct.unpack(">H", header[16:18])[0]
    if page_size == 1:
        page_size = 65536
    page_count = struct.unpack(">I", header[28:32])[0]
    expected_size = page_size * page_count
    if not page_count or expected_size <= actual_size:
        return None

    return f"file is {actual_size:,} bytes but its header expects {expected_size:,} bytes"


def _exit_on_corrupt_database(args) -> NoReturn:
    quoted_database = shlex.quote(str(args.database))
    log.error("Database file '%s' is corrupt and cannot be read.", args.database)
    mismatch = _header_size_mismatch(args.database)
    if mismatch:
        log.error("The %s, so it was likely truncated.", mismatch)
    log.error(
        "Restore it from a backup, or salvage the readable rows into a new database with:\n"
        "  sqlite3 %s '.recover' | sqlite3 %s.recovered",
        quoted_database,
        quoted_database,
    )
    raise SystemExit(1)


def _configure_connection(db) -> None:
    with db.conn:
        db.conn.execute("PRAGMA threads = 4")
        db.conn.execute("PRAGMA main.cache_size = -8000")
        db.conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
        db.conn.execute(f"PRAGMA synchronous = {SQLITE_SYNCHRONOUS}")


def connect(args, conn=None, **kwargs):
    LOG_SQL = args.verbose >= consts.LOG_DEBUG_SQL
    tracer = trace if LOG_SQL else None
    create = bool(kwargs.pop("create", False))

    sqlite3.enable_callback_tracebacks(True)  # ruff: ignore[boolean-positional-value-in-call]

    class DB(Database):
        def pop(self, sql: str, params: Iterable | dict | None = None, ignore_errors=None) -> Any | None:
            if ignore_errors is None:
                ignore_errors = ["no such table"]
            try:
                curs = self.execute(sql, params)
                data = curs.fetchone()
            except sqlite3.OperationalError as exc:
                if any(e in str(exc) for e in ignore_errors):
                    return None
                raise
            if data is None or len(data) == 0:
                return None
            return data[0]

        def pop_dict(
            self,
            sql: str,
            params: Iterable | dict | None = None,
            ignore_errors=None,
        ) -> dict | None:
            if ignore_errors is None:
                ignore_errors = ["no such table"]
            try:
                dg = self.query(sql, params)
                d = next(dg, None)
            except sqlite3.OperationalError as excinfo:
                if any(ignore_error in str(excinfo) for ignore_error in ignore_errors):
                    return None
                raise
            return d

    db_override = getattr(args, "db", None)
    if db_override and isinstance(db_override, str):
        args.database = db_override

    database = getattr(args, "database", None)
    if duck_utils.is_duckdb_path(database):
        return duck_utils.connect(
            database,
            memory=bool(kwargs.get("memory")),
            read_only=bool(getattr(args, "_duckdb_read_only", False)) and not kwargs.get("memory"),
            tracer=tracer,
            create=create,
        )

    if kwargs.get("memory"):
        db = DB(tracer=tracer, **kwargs)  # type: ignore
        return db

    if conn is None and database is None:
        return None
    elif conn is None and database is not None and not Path(database).exists() and ":memory:" not in database:
        log.error(
            f"Database file '{args.database}' does not exist. Create one with "
            "library database add filesystem, library database add video, or library database add tabs."
        )
        raise SystemExit(1)

    try:
        db = DB(conn or args.database, tracer=tracer, **kwargs)  # type: ignore
        # Wait for the writer before switching journal modes.
        db.conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")  # type: ignore
        db.enable_wal()
        _configure_connection(db)
    except sqlite3.DatabaseError as excinfo:
        if not _is_corruption_error(excinfo):
            raise
        _exit_on_corrupt_database(args)

    return db


@contextlib.contextmanager
def write_transaction(db):
    """Run a block in a transaction that takes the write lock up front.

    A deferred transaction that reads and then writes fails immediately with
    "database is locked" when another connection commits in between
    (SQLITE_BUSY_SNAPSHOT); the busy timeout cannot help because retrying would
    break the read snapshot. BEGIN IMMEDIATE waits for the other writer instead.

    Yields
    ------
    sqlite3.Connection
        The connection, inside the transaction.

    """
    if getattr(db, "is_duckdb", False):
        with db.conn:
            yield db.conn
        return

    conn = getattr(db, "conn", db)
    if conn.in_transaction:
        yield conn
        return

    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


def use_duckdb_attach(args, *, allow: bool = True) -> bool:
    """Whether a read-only analytics query should run through an in-place attach.

    ``allow=False`` marks a query that auto mode should keep on SQLite, even
    when the database is large; forcing the env var still enables it.
    """
    mode = os.getenv(DUCKDB_ATTACH_ENV, "auto").strip().lower()
    if mode in {"0", "false", "no", "off"}:
        return False
    forced = mode in {"1", "true", "yes", "on"}
    if not allow and not forced:
        return False

    if getattr(args, "action", None) not in DUCKDB_ATTACH_ACTIONS:
        return False

    database = getattr(args, "database", None)
    if not database:
        return False
    path = Path(str(database))
    if duck_utils.is_duckdb_path(path) or not path.is_file():
        return False
    if not forced and path.stat().st_size < DUCKDB_ATTACH_MIN_BYTES:
        return False
    return duck_utils.is_available()


def columns(args, table_name):
    try:
        if args.db is None or not args.db[table_name].exists():
            return set()
    except (ValueError, KeyError):
        return set()

    rows = args.db.execute(f"PRAGMA table_info([{table_name}])").fetchall()
    return {row[1] for row in rows}


# `id` is an INTEGER PRIMARY KEY in every table, so it already aliases the
# rowid and a separate index only duplicates the table.
DEFAULT_INDEX_IGNORE_COLUMNS = {"id"}

config = {
    "playlists": {
        "search_columns": ["path", "title", "tracker", "author", "comment"],
        "column_order": ["id", "path", "extractor_key"],
        "ignore_columns": ["extractor_playlist_id"],
        "unique_columns": [],
    },
    "media": {
        "search_columns": [
            "path",
            "webpath",
            "title",
            "link_text",
            "before_text",
            "after_text",
            "mood",
            "genre",
            "description",
            "artist",
            "album",
            "category",
        ],
        "column_order": ["id", "path", "webpath", "extractor_id"],
        "ignore_columns": ["extractor_id"],
        "index_ignore_columns": ["type", "orientation"],
    },
    "history": {"column_order": ["id"]},
    "captions": {"search_columns": ["text"]},
    "reddit_posts": {
        "search_columns": ["title", "selftext"],
        "column_order": ["path"],
    },
    "reddit_comments": {
        "search_columns": ["body"],
    },
    "hn_comment": {
        "search_columns": ["text", "author"],
    },
    "hn_pollopt": {
        "search_columns": ["text", "author"],
    },
    "hn_poll": {
        "search_columns": ["title", "text", "author"],
    },
    "hn_job": {
        "search_columns": ["title", "text", "author", "path"],
    },
    "hn_story": {
        "search_columns": ["title", "text", "author", "path"],
    },
}


def _reset_fts(db, table):
    try:
        db[table].disable_fts()  # type: ignore
    except Exception as excinfo:
        log.debug(excinfo)

    triggers = db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name = ?;", [table]).fetchall()
    for (trigger_name,) in triggers:
        db.execute(f"DROP TRIGGER IF EXISTS {trigger_name};")

    fts_tables = db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND (name LIKE ? OR name LIKE ?);",
        [f"{table}_fts_%", f"{table}_fts"],
    ).fetchall()
    for (fts_name,) in fts_tables:
        db.execute(f"DROP TABLE IF EXISTS {fts_name};")


def _quote_identifier(identifier: str) -> str:
    return '"' + str(identifier).replace('"', '""') + '"'


def _is_duckdb(db) -> bool:
    return getattr(db, "is_duckdb", False)


def _ignored_index_columns(table: str) -> set[str]:
    table_config = config.get(table) or {}
    return set(DEFAULT_INDEX_IGNORE_COLUMNS) | set(table_config.get("index_ignore_columns") or [])


def _index_exists(db, table: str, index_name: str) -> bool:
    try:
        return (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ? AND tbl_name = ?",
                [index_name, table],
            ).fetchone()
            is not None
        )
    except sqlite3.OperationalError:
        return False


def _drop_ignored_indexes(db, table: str, ignored_columns: set[str]) -> None:
    """Drop single-column indexes which duplicate the rowid or add little value.

    Unique indexes are left alone because they enforce a constraint.
    """
    if _is_duckdb(db) or not ignored_columns:
        return

    try:
        indexes = db.execute(f"PRAGMA index_list([{table}])").fetchall()
    except sqlite3.OperationalError:
        return

    for index in indexes:
        index_name = index[1]
        is_unique = index[2]
        if is_unique:
            continue
        try:
            index_columns = [row[2] for row in db.execute(f"PRAGMA index_info({_quote_identifier(index_name)})")]
        except sqlite3.OperationalError:
            continue
        if len(index_columns) == 1 and index_columns[0] in ignored_columns:
            log.info("Dropping low-value index: %s", index_name)
            db.execute(f"DROP INDEX IF EXISTS {_quote_identifier(index_name)}")


def tune_table_indexes(db, table: str) -> None:
    """Apply the index shape the filesystem queries expect.

    Safe to call on every scan: existing indexes are left alone and only cheap
    metadata checks run.
    """
    if _is_duckdb(db):
        return
    try:
        if not db[table].exists():  # type: ignore
            return
        columns = db[table].columns_dict  # type: ignore
    except (KeyError, ValueError, sqlite3.OperationalError):
        return

    _drop_ignored_indexes(db, table, _ignored_index_columns(table))

    if table != "media" or not {"size", "path", "time_deleted"}.issubset(columns):
        return

    # The common filesystem queries filter on coalesce(time_deleted, 0) = 0 and
    # either order by size or read path/size/duration. A partial covering index
    # keeps deleted rows out of the scan and avoids a sort.
    cover_columns = ["size", "path"]
    if "duration" in columns:
        cover_columns.append("duration")
    quoted_columns = ", ".join(_quote_identifier(column) for column in cover_columns)
    if _index_exists(db, "media", "idx_media_active_size"):
        return
    log.info("Creating partial index: idx_media_active_size")
    db.execute(
        f"CREATE INDEX IF NOT EXISTS idx_media_active_size "
        f"ON media ({quoted_columns}) WHERE COALESCE(time_deleted, 0) = 0"
    )


def _rebuild_table_indexes(args, db, table, int_columns, str_columns, unique_columns):
    if _is_duckdb(db):
        return

    if getattr(args, "force", False):
        for index in db[table].indexes:  # type: ignore
            if index.unique == 1:
                db.execute(f"REINDEX {index.name}")
            else:
                db.execute(f"DROP index {index.name}")

    ignored_columns = _ignored_index_columns(table)
    for column in int_columns + str_columns:
        if column in ignored_columns:
            continue
        log.info("Creating index: %s", column)
        try:
            db[table].create_index([column], unique=column in unique_columns, if_not_exists=True, analyze=True)  # type: ignore
        except sqlite3.IntegrityError:
            log.warning("%s %s table %s column is not unique", args.database, table, column)
            db[table].create_index([column], if_not_exists=True, analyze=True)  # type: ignore


def _optimize_table_fts(args, db, table, fts_columns, was_transformed):
    if _is_duckdb(db):
        return
    if not getattr(args, "fts", True) or not any(fts_columns):
        return
    if db[table].detect_fts() is None or was_transformed:  # type: ignore
        log.info("Creating fts index: %s", fts_columns)
        db[table].enable_fts(
            fts_columns,
            create_triggers=True,
            replace=True,
            tokenize="trigram" if sqlite3.sqlite_version_info >= (3, 34, 0) else 'unicode61 "tokenchars=_."',
        )
    else:
        with db.conn:  # type: ignore
            log.info("Optimizing fts index: %s", table)
            db[table].optimize()  # type: ignore


def _optimize_table(args, db, table):
    if getattr(args, "force", False) and not _is_duckdb(db):
        _reset_fts(db, table)

    log.info("Processing table: %s", table)
    table_columns = db[table].columns_dict
    table_config = config.get(table) or {}
    ignore_columns = table_config.get("ignore_columns") or []
    search_columns = table_config.get("search_columns") or []

    fts_columns = [column for column in search_columns if column in table_columns]
    int_columns = [key for key, value in table_columns.items() if value is int and key not in search_columns + ignore_columns]
    str_columns = [key for key, value in table_columns.items() if value is str and key not in search_columns + ignore_columns]
    if "path" in table_columns:
        str_columns = list({*str_columns, "path"})
    unique_columns = table_config.get("unique_columns")
    if unique_columns is None:
        unique_columns = ["path"] if "path" in table_columns else []

    optimized_column_order = list(iterables.ordered_set([*int_columns, *(table_config.get("column_order") or [])]))
    compare_order = zip(table_columns, optimized_column_order, strict=False)
    was_transformed = False
    if not _is_duckdb(db) and not all(first == second for first, second in compare_order):
        log.info("Transforming column order: %s", optimized_column_order)
        db[table].transform(column_order=optimized_column_order)  # type: ignore
        was_transformed = True

    _rebuild_table_indexes(args, db, table, int_columns, str_columns, unique_columns)
    tune_table_indexes(db, table)
    _optimize_table_fts(args, db, table, fts_columns, was_transformed)


def optimize(args) -> None:
    log.info("\nOptimizing database")
    db: Database = args.db

    for table in config:
        if table in db.table_names():
            _optimize_table(args, db, table)

    log.info("Running VACUUM")
    db.vacuum()
    log.info("Running ANALYZE")
    db.analyze()


def rebuild_fts(db: "Database", table: str = "media") -> None:
    fts_table = db[table].detect_fts()
    if not fts_table:
        return
    with db.conn:
        log.info("Rebuilding FTS index for table: %s", table)
        db.execute(f'INSERT INTO [{fts_table}] ([{fts_table}]) VALUES ("rebuild")')


def most_similar_schema(keys, existing_tables):
    best_match = None
    highest_ratio = 0

    keys = set(keys)
    threshold = nums.linear_interpolation(len(keys), [(3, 0.8), (100, 0.3)]) or 0.73

    for table_name, columns_dict in existing_tables.items():
        existing_keys = set(columns_dict.keys())

        if keys == existing_keys:
            return table_name

        similar_values = len(keys.intersection(existing_keys))
        if not similar_values:
            avg_commonality = 0
        else:
            provided = similar_values / len(keys)
            existing = similar_values / len(existing_keys)
            avg_commonality = (provided + existing) / 2

            if avg_commonality >= threshold and avg_commonality > highest_ratio:
                highest_ratio = avg_commonality
                best_match = table_name
        log.debug("%s %.2f%%", table_name, avg_commonality * 100)

    return best_match


def add_missing_table_names(args, tables):
    if all(d["table_name"] for d in tables):
        return tables

    existing_tables = {table_name: args.db[table_name].columns_dict for table_name in args.db.table_names()}
    table_id_gen = itertools.count(start=1)

    tables = sorted(tables, key=lambda d: len(d["data"]), reverse=True)
    for d in tables:
        if d["table_name"] is None:
            first_dict_keys = d["data"][0].keys()
            existing_candidate = most_similar_schema(first_dict_keys, existing_tables)
            if existing_candidate:
                d["table_name"] = existing_candidate
            else:
                table_name = f"t{next(table_id_gen)}"
                while table_name in existing_tables:
                    table_name = f"t{next(table_id_gen)}"
                d["table_name"] = table_name

    return tables


def default_backup_path(source: str | Path, now=None) -> Path:
    import datetime

    source = Path(source).expanduser().resolve()
    stamp = (now or datetime.datetime.now()).strftime("%Y%m%dT%H%M%S")
    suffix = source.suffix or ".db"
    stem = source.stem if source.suffix else source.name
    return source.with_name(f"{stem}_{stamp}.backup{suffix}")


def _unique_backup_path(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(1, 1000):
        candidate = path.with_name(f"{path.stem}-{index}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"Unable to find an unused backup filename for {path}")


def backup_database(
    source: str | Path,
    destination: str | Path | None = None,
    *,
    overwrite: bool = False,
    checkpoint: bool = True,
) -> Path:
    """Back up a SQLite database using the online backup API."""
    source = Path(source).expanduser().resolve()
    if not source.is_file():
        msg = f"Database does not exist: {source}"
        raise FileNotFoundError(msg)
    if source.suffix.lower() in {".duckdb", ".ddb"}:
        msg = f"Backing up DuckDB databases is not supported: {source}"
        raise ValueError(msg)

    if destination is None:
        destination_path = _unique_backup_path(default_backup_path(source))
    else:
        destination_path = Path(destination).expanduser().resolve()
        if destination_path == source:
            msg = "Source and destination are the same file"
            raise ValueError(msg)
        if destination_path.exists():
            if not overwrite:
                msg = f"Destination already exists: {destination_path} (use --overwrite)"
                raise FileExistsError(msg)
            destination_path.unlink()
    destination_path.parent.mkdir(parents=True, exist_ok=True)

    with contextlib.closing(sqlite3.connect(source, timeout=SQLITE_BUSY_TIMEOUT_MS / 1000)) as src:
        src.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
        if checkpoint:
            try:
                src.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            except sqlite3.OperationalError as excinfo:
                log.warning("Unable to checkpoint WAL before backup: %s", excinfo)

        temp_path = destination_path.with_name(destination_path.name + ".part")
        temp_path.unlink(missing_ok=True)
        try:
            with contextlib.closing(sqlite3.connect(temp_path)) as dst:
                src.backup(dst, pages=1_000, sleep=0.05)
                result = dst.execute("PRAGMA quick_check").fetchone()
                if result is None or result[0] != "ok":
                    msg = f"Backup failed integrity check: {result!r}"
                    raise RuntimeError(msg)
            temp_path.replace(destination_path)
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise

    log.info("Backed up %s to %s", source, destination_path)
    return destination_path


def check_database(
    source: str | Path,
    *,
    full: bool = False,
    fix_foreign_keys: bool = False,
) -> dict[str, Any]:
    """Run SQLite integrity and foreign key checks, optionally deleting orphan rows."""
    source = Path(source).expanduser().resolve()
    if not source.is_file():
        msg = f"Database does not exist: {source}"
        raise FileNotFoundError(msg)

    integrity_sql = "PRAGMA integrity_check" if full else "PRAGMA quick_check"
    with contextlib.closing(sqlite3.connect(source, timeout=SQLITE_BUSY_TIMEOUT_MS / 1000)) as conn:
        conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
        integrity = [row[0] for row in conn.execute(integrity_sql).fetchall()]
        foreign_keys = [
            {
                "table": row[0],
                "rowid": row[1],
                "parent": row[2],
                "fkid": row[3],
            }
            for row in conn.execute("PRAGMA foreign_key_check").fetchall()
        ]

        fixed = 0
        if fix_foreign_keys and foreign_keys:
            grouped: dict[str, set[int]] = {}
            for row in foreign_keys:
                grouped.setdefault(str(row["table"]), set()).add(int(row["rowid"]))
            with conn:
                for table, rowids in grouped.items():
                    quoted_table = _quote_identifier(table)
                    for batch in itertools.batched(sorted(rowids), 900):
                        placeholders = ",".join("?" for _ in batch)
                        cursor = conn.execute(
                            f"DELETE FROM {quoted_table} WHERE rowid IN ({placeholders})",
                            batch,
                        )
                        fixed += cursor.rowcount

    return {
        "ok": all(item == "ok" for item in integrity) and not foreign_keys,
        "integrity": integrity,
        "foreign_keys": foreign_keys,
        "fixed_foreign_keys": fixed,
    }
