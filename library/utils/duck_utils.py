"""Optional DuckDB backend for filesystem databases.

DuckDB is intentionally a fallback, not a replacement for SQLite. Passing a
``.duckdb`` path to a command opts into this backend; every ``.db`` path keeps
using SQLite. The adapter implements only the sqlite-utils surface the
filesystem commands use.
"""

# ruff: file-ignore[suspicious-sql-string-construction]

from __future__ import annotations

import importlib.util
import json
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from library.utils.log_utils import log

DUCKDB_SUFFIXES = (".duckdb", ".ddb")

READ_ONLY_ACTIONS = {
    "big-dirs",
    "captions",
    "disk-free",
    "disk-usage",
    "extensions",
    "filesystem",
    "history",
    "mimetypes",
    "modified-hist",
    "mount-stats",
    "playlists",
    "search",
    "search-db",
    "sizes",
    "stats-schema",
    "stats-words",
}
"""Commands which never write. DuckDB allows several read-only processes.

``stats`` is absent because it creates the ``history`` table.
"""

_AUTOINCREMENT_RE = re.compile(
    r"(?P<column>[A-Za-z_][A-Za-z0-9_]*)\s+INTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT",
    re.IGNORECASE,
)
_CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?(?P<table>[A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)
_NAMED_PARAM_RE = re.compile(r"(?<!:):([A-Za-z_][A-Za-z0-9_]*)")
_STRFTIME_EPOCH_RE = re.compile(r"STRFTIME\s*\(\s*'%s'\s*,", re.IGNORECASE)
_DATETIME_UNIXEPOCH_RE = re.compile(
    r"datetime\s*\(\s*(?P<value>.+?)\s*,\s*'unixepoch'(?P<mods>(?:\s*,\s*'[^']+')*)\s*\)",
    re.IGNORECASE | re.DOTALL,
)
_TABLE_INFO_RE = re.compile(r"PRAGMA\s+table_info\s*\(\s*\[([^\]]+)\]\s*\)", re.IGNORECASE)
_INDEX_LIST_RE = re.compile(r"PRAGMA\s+index_list\s*\([^)]*\)", re.IGNORECASE)
_INDEX_INFO_RE = re.compile(r"PRAGMA\s+index_info\s*\([^)]*\)", re.IGNORECASE)


def is_duckdb_path(path: Any) -> bool:
    return str(path).lower().endswith(DUCKDB_SUFFIXES)


def is_available() -> bool:
    """Whether the optional DuckDB dependency is installed.

    Returns
    -------
    bool
        True when ``import duckdb`` will succeed.

    """
    return importlib.util.find_spec("duckdb") is not None


def import_duckdb():
    """Import the optional DuckDB dependency.

    Returns
    -------
    module
        The ``duckdb`` module.

    Raises
    ------
    SystemExit
        If DuckDB is not installed.

    """
    try:
        import duckdb
    except ModuleNotFoundError as exc:
        raise SystemExit(
            "DuckDB support requires the optional deluxe dependencies. Install them with: pip install 'library[deluxe]'"
        ) from exc
    return duckdb


def attach_query(database: str, sql: str, params=None) -> list[dict]:
    """Run one read-only query against a SQLite file through DuckDB.

    Returns
    -------
    list[dict]
        Rows as dictionaries, like ``Database.query``. The caller falls back to
        SQLite when this raises, so a missing extension is not fatal.

    """
    duckdb = import_duckdb()
    connection = duckdb.connect()
    try:
        try:
            connection.execute("LOAD sqlite")
        except duckdb.Error:
            connection.execute("INSTALL sqlite")
            connection.execute("LOAD sqlite")

        escaped_database = str(database).replace("'", "''")
        connection.execute(f"ATTACH '{escaped_database}' AS src (TYPE sqlite, READ_ONLY)")
        connection.execute("SET search_path = 'src.main'")

        translated = translate_sql(sql)
        if isinstance(params, dict):
            cursor = connection.execute(_translate_named_params(translated), params)
        else:
            cursor = connection.execute(translated, tuple(params) if params else [])

        columns = [description[0] for description in cursor.description]
        return [dict(zip(columns, row, strict=False)) for row in cursor.fetchall()]
    finally:
        connection.close()


def _quote_identifier(identifier: str) -> str:
    return '"' + str(identifier).replace('"', '""') + '"'


def _translate_autoincrement(sql: str) -> str:
    match = _AUTOINCREMENT_RE.search(sql)
    if match is None:
        return sql

    table_match = _CREATE_TABLE_RE.search(sql)
    if table_match is None:
        return sql

    table = table_match.group("table")
    column = match.group("column")
    sequence = f"{table}_{column}_seq"
    replacement = f"{_quote_identifier(column)} BIGINT PRIMARY KEY DEFAULT nextval('{sequence}')"
    sql = f'CREATE SEQUENCE IF NOT EXISTS "{sequence}" START 1; ' + _AUTOINCREMENT_RE.sub(replacement, sql)
    return sql


def _replace_epoch_calls(sql: str) -> str:
    """Rewrite ``strftime('%s', X)`` to ``CAST(epoch(X) AS BIGINT)``.

    DuckDB has no ``%s`` format. Balanced parentheses are tracked because X is
    often ``datetime(...)`` or another function call.

    Returns
    -------
    str
        The SQL with every epoch call replaced.

    """
    pieces = []
    position = 0
    for match in _STRFTIME_EPOCH_RE.finditer(sql):
        index = match.end()
        depth = 1
        in_quote = False
        while index < len(sql):
            char = sql[index]
            if char == "'":
                if in_quote and index + 1 < len(sql) and sql[index + 1] == "'":
                    index += 2
                    continue
                in_quote = not in_quote
            elif not in_quote:
                if char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                    if depth == 0:
                        break
            index += 1
        pieces.extend((sql[position : match.start()], f"CAST(epoch({sql[match.end() : index]}) AS BIGINT)"))
        position = index + 1
    pieces.append(sql[position:])
    return "".join(pieces)


def _replace_unixepoch(match: re.Match) -> str:
    expression = f"to_timestamp({match.group('value')})"
    for modifier in re.findall(r"'([^']+)'", match.group("mods")):
        expression = f"({expression} + INTERVAL '{modifier}')"
    return expression


def translate_sql(sql: str) -> str:
    sql = _translate_autoincrement(sql)
    # DuckDB is strongly typed, and has no STRICT table modifier.
    sql = re.sub(r"\)\s*STRICT\b", ")", sql, flags=re.IGNORECASE)
    sql = re.sub(
        r"datetime\s*\(\s*'now'\s*,\s*'([^']+)'\s*\)",
        r"(current_timestamp - INTERVAL '\1')",
        sql,
        flags=re.IGNORECASE,
    )
    sql = re.sub(r"datetime\s*\(\s*'now'\s*\)", "current_timestamp", sql, flags=re.IGNORECASE)
    sql = re.sub(r"datetime\s*\(\s*\)", "current_timestamp", sql, flags=re.IGNORECASE)
    sql = _DATETIME_UNIXEPOCH_RE.sub(_replace_unixepoch, sql)
    sql = re.sub(
        r"STRFTIME\s*\(\s*'%s'\s*,\s*'now'\s*\)",
        "CAST(epoch(current_timestamp) AS BIGINT)",
        sql,
        flags=re.IGNORECASE,
    )
    sql = _replace_epoch_calls(sql)
    sql = _TABLE_INFO_RE.sub(r"PRAGMA table_info('\1')", sql)
    # SQLite exposes these pragmas; DuckDB has no equivalent. Returning an empty
    # result keeps index-maintenance code a no-op.
    sql = _INDEX_LIST_RE.sub(
        "SELECT 0 AS seq, '' AS name, 0 AS \"unique\", 'c' AS origin, 0 AS partial WHERE 0",
        sql,
    )
    sql = _INDEX_INFO_RE.sub("SELECT 0 AS seqno, 0 AS cid, '' AS name WHERE 0", sql)
    # SQLite LIKE is case-insensitive for ASCII, DuckDB LIKE is not.
    sql = re.sub(r"\bNOT\s+LIKE\b", "NOT ILIKE", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bLIKE\b", "ILIKE", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\bLIMIT\s+-1\b", "LIMIT ALL", sql, flags=re.IGNORECASE)
    return sql


def _translate_named_params(sql: str) -> str:
    return _NAMED_PARAM_RE.sub(r"$\1", sql)


def _as_sqlite_error(exc: Exception) -> Exception:
    if "Constraint" in type(exc).__name__:
        return sqlite3.IntegrityError(str(exc))
    return sqlite3.OperationalError(str(exc))


def _python_type(duckdb_type: str) -> type:
    duckdb_type = duckdb_type.upper()
    if "BOOL" in duckdb_type:
        return bool
    if "INT" in duckdb_type:
        return int
    if any(token in duckdb_type for token in ("DOUBLE", "REAL", "FLOAT", "DECIMAL", "NUMERIC")):
        return float
    if "BLOB" in duckdb_type:
        return bytes
    return str


def _duckdb_type(values) -> str:
    non_null = [value for value in values if value is not None]
    if not non_null:
        return "VARCHAR"
    if all(isinstance(value, bool) for value in non_null):
        return "BOOLEAN"
    if all(isinstance(value, int) and not isinstance(value, bool) for value in non_null):
        return "BIGINT"
    if all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in non_null):
        return "DOUBLE"
    if all(isinstance(value, bytes) for value in non_null):
        return "BLOB"
    return "VARCHAR"


def _normalize_value(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True)
    return value


class DuckCursor:
    def __init__(self, cursor):
        self._cursor = cursor

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    @property
    def description(self):
        return self._cursor.description

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    def __iter__(self):
        return iter(self._cursor.fetchall())


class DuckConnection:
    """Small sqlite3.Connection look-alike that keeps ``with db.conn`` working."""

    def __init__(self, db: DuckDB):
        self._db = db

    def execute(self, sql: str, params=None):
        return self._db.execute(sql, params)

    def executemany(self, sql: str, params):
        return self._db.executemany(sql, params)

    def close(self) -> None:
        self._db.close()

    def __enter__(self):
        self._db.begin()
        return self

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is None:
            self._db.commit()
        else:
            self._db.rollback()
        return False


class DuckTable:
    def __init__(self, db: DuckDB, name: str):
        self.db = db
        self.name = name

    def exists(self) -> bool:
        return self.name in self.db.table_names()

    @property
    def count(self) -> int:
        return self.db.execute(f"SELECT count(*) FROM {_quote_identifier(self.name)}").fetchone()[0]

    @property
    def columns_dict(self) -> dict[str, type]:
        rows = self.db.execute(f"PRAGMA table_info('{self.name}')").fetchall()
        return {row[1]: _python_type(row[2]) for row in rows}

    @property
    def indexes(self) -> list[SimpleNamespace]:
        rows = self.db.execute(
            "SELECT index_name, is_unique FROM duckdb_indexes() WHERE table_name = ?",
            [self.name],
        ).fetchall()
        return [SimpleNamespace(name=row[0], unique=1 if row[1] else 0) for row in rows]

    @staticmethod
    def detect_fts():
        return None

    @staticmethod
    def transform(**_kwargs) -> None:
        return None

    def create_index(self, columns, *, unique: bool = False, if_not_exists: bool = True, analyze: bool = False) -> None:
        del analyze
        if isinstance(columns, str):
            columns = [columns]
        columns = list(columns)
        index_name = f"idx_{self.name}_{'_'.join(columns)}"
        unique_sql = "UNIQUE " if unique else ""
        exists_sql = "IF NOT EXISTS " if if_not_exists else ""
        quoted_columns = ", ".join(_quote_identifier(column) for column in columns)
        self.db.execute(
            f"CREATE {unique_sql}INDEX {exists_sql}{_quote_identifier(index_name)} "
            f"ON {_quote_identifier(self.name)} ({quoted_columns})"
        )

    def _ensure_columns(self, records: list[dict], pk, *, alter: bool) -> list[str]:
        columns: list[str] = []
        for record in records:
            for key in record:
                if key not in columns:
                    columns.append(key)

        if not self.exists():
            definitions = []
            for column in columns:
                values = [_normalize_value(record.get(column)) for record in records]
                definitions.append(f"{_quote_identifier(column)} {_duckdb_type(values)}")
            primary_key = []
            if pk:
                primary_key = [pk] if isinstance(pk, str) else list(pk)
                definitions.append(
                    "PRIMARY KEY (" + ", ".join(_quote_identifier(column) for column in primary_key) + ")"
                )
            self.db.execute(f"CREATE TABLE {_quote_identifier(self.name)} ({', '.join(definitions)})")
            return columns

        if alter:
            existing = set(self.columns_dict)
            for column in columns:
                if column in existing:
                    continue
                values = [_normalize_value(record.get(column)) for record in records]
                self.db.execute(
                    f"ALTER TABLE {_quote_identifier(self.name)} "
                    f"ADD COLUMN {_quote_identifier(column)} {_duckdb_type(values)}"
                )
        return columns

    def insert_all(self, records, pk=None, *, alter=False, replace=False, **_kwargs):
        records = [record for record in records if record]
        if not records:
            return self
        records = [{key: _normalize_value(value) for key, value in record.items()} for record in records]
        columns = self._ensure_columns(records, pk, alter=alter)
        columns = [column for column in columns if column in set().union(*(record.keys() for record in records))]
        if not columns:
            return self

        quoted_columns = ", ".join(_quote_identifier(column) for column in columns)
        placeholders = "(" + ", ".join(["?"] * len(columns)) + ")"
        insert_keyword = "INSERT OR REPLACE" if replace else "INSERT"

        # Keep the SQL statement below DuckDB's parameter limits while still
        # loading a whole scan chunk in one round trip.
        rows_per_chunk = max(1, min(len(records), 50_000 // max(1, len(columns)), 15_000))
        for start in range(0, len(records), rows_per_chunk):
            chunk = records[start : start + rows_per_chunk]
            values_sql = ", ".join([placeholders] * len(chunk))
            params = [record.get(column) for record in chunk for column in columns]
            sql = f"{insert_keyword} INTO {_quote_identifier(self.name)} ({quoted_columns}) VALUES {values_sql}"
            try:
                self.db.execute(sql, params)
            except sqlite3.OperationalError as exc:
                if not replace or "UNIQUE/PRIMARY KEY" not in str(exc):
                    raise
                self.db.execute(sql.replace("INSERT OR REPLACE", "INSERT", 1), params)
        return self

    def insert(self, record, pk=None, *, alter=False, replace=False, **_kwargs):
        return self.insert_all([record], pk=pk, alter=alter, replace=replace)

    def upsert(self, record, pk="id", *, alter=False, **_kwargs):
        record = {key: _normalize_value(value) for key, value in record.items()}
        columns = self._ensure_columns([record], pk, alter=alter)
        primary_key = [pk] if isinstance(pk, str) else list(pk)
        quoted_columns = ", ".join(_quote_identifier(column) for column in columns)
        placeholders = ", ".join(["?"] * len(columns))
        params = [record.get(column) for column in columns]

        if any(record.get(column) is None for column in primary_key):
            if len(primary_key) == 1:
                row = self.db.execute(
                    f"INSERT INTO {_quote_identifier(self.name)} ({quoted_columns}) "
                    f"VALUES ({placeholders}) RETURNING {_quote_identifier(primary_key[0])}",
                    params,
                ).fetchone()
                return row[0] if row else None
            self.db.execute(
                f"INSERT INTO {_quote_identifier(self.name)} ({quoted_columns}) VALUES ({placeholders})",
                params,
            )
            return None

        updates = [column for column in columns if column not in primary_key]
        update_sql = ", ".join(
            f"{_quote_identifier(column)} = excluded.{_quote_identifier(column)}" for column in updates
        )
        conflict = ", ".join(_quote_identifier(column) for column in primary_key)
        sql = (
            f"INSERT INTO {_quote_identifier(self.name)} ({quoted_columns}) VALUES ({placeholders}) "
            f"ON CONFLICT ({conflict}) "
        )
        if update_sql:
            sql += f"DO UPDATE SET {update_sql}"
        else:
            sql += "DO NOTHING"
        self.db.execute(sql, params)
        return record.get(primary_key[0])


class DuckDB:
    is_duckdb = True

    def __init__(
        self, database=None, *, memory: bool = False, read_only: bool = False, tracer=None, create: bool = False
    ):
        self._duckdb = import_duckdb()
        self.database = database
        self.tracer = tracer
        target = ":memory:" if memory else str(database)
        if not memory and target != ":memory:" and not create and not Path(target).exists():
            log.error(
                "Database file '%s' does not exist. Create one with "
                "library database add filesystem, library database add video, or library database add tabs.",
                database,
            )
            raise SystemExit(1)
        self._con = self._duckdb.connect(target, read_only=read_only)
        self._con.execute("SET threads = 4")
        self._tx_depth = 0
        self.conn = DuckConnection(self)

    def begin(self) -> None:
        if self._tx_depth == 0:
            try:
                self._con.execute("BEGIN")
            except self._duckdb.TransactionException:
                pass
        self._tx_depth += 1

    def commit(self) -> None:
        if self._tx_depth == 0:
            return
        self._tx_depth -= 1
        if self._tx_depth == 0:
            try:
                self._con.execute("COMMIT")
            except self._duckdb.TransactionException:
                pass

    def rollback(self) -> None:
        self._tx_depth = 0
        try:
            self._con.execute("ROLLBACK")
        except self._duckdb.TransactionException:
            pass

    def _execute_cursor(self, translated: str, params):
        if params is None:
            return self._con.execute(translated)
        if isinstance(params, dict):
            return self._con.execute(_translate_named_params(translated), params)
        return self._con.execute(translated, tuple(params))

    def execute(self, sql: str, params=None):
        translated = translate_sql(sql)
        if self.tracer:
            self.tracer(sql, params)
        try:
            cursor = self._execute_cursor(translated, params)
        except self._duckdb.Error as exc:
            raise _as_sqlite_error(exc) from exc
        return DuckCursor(cursor)

    def executemany(self, sql: str, params):
        translated = translate_sql(sql)
        try:
            cursor = self._con.executemany(translated, [tuple(row) for row in params])
        except self._duckdb.Error as exc:
            raise _as_sqlite_error(exc) from exc
        return DuckCursor(cursor)

    def query(self, sql: str, params=None):
        cursor = self.execute(sql, params)
        columns = [description[0] for description in cursor.description]
        for row in cursor.fetchall():
            yield dict(zip(columns, row, strict=False))

    def pop(self, sql: str, params=None, ignore_errors=None):
        if ignore_errors is None:
            ignore_errors = ["no such table", "does not exist"]
        try:
            data = self.execute(sql, params).fetchone()
        except sqlite3.OperationalError as exc:
            if any(error in str(exc) for error in ignore_errors):
                return None
            raise
        if data is None or len(data) == 0:
            return None
        return data[0]

    def pop_dict(self, sql: str, params=None, ignore_errors=None):
        if ignore_errors is None:
            ignore_errors = ["no such table", "does not exist"]
        try:
            return next(self.query(sql, params), None)
        except sqlite3.OperationalError as exc:
            if any(error in str(exc) for error in ignore_errors):
                return None
            raise

    def table_names(self) -> list[str]:
        rows = self._con.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'main' AND table_type = 'BASE TABLE' ORDER BY table_name"
        ).fetchall()
        return [row[0] for row in rows]

    def __getitem__(self, table: str) -> DuckTable:
        return DuckTable(self, table)

    @staticmethod
    def enable_wal() -> None:
        return None

    def vacuum(self) -> None:
        self._con.execute("CHECKPOINT")

    def analyze(self) -> None:
        self._con.execute("ANALYZE")

    def close(self) -> None:
        self._con.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False


def connect(
    database=None,
    *,
    memory: bool = False,
    read_only: bool = False,
    tracer=None,
    create: bool = False,
) -> DuckDB:
    return DuckDB(database, memory=memory, read_only=read_only, tracer=tracer, create=create)


def _declared_type(declared_type: str | None) -> str:
    upper_type = (declared_type or "").upper()
    if "INT" in upper_type:
        return "BIGINT"
    if any(token in upper_type for token in ("REAL", "FLOA", "DOUB", "NUM", "DEC")):
        return "DOUBLE"
    if "BLOB" in upper_type:
        return "BLOB"
    return "VARCHAR"


def convert_sqlite_table(connection: DuckDB, table: str, columns, primary_key, *, strict: bool = False) -> None:  # ruff: ignore[too-many-branches]
    """Copy one SQLite table into DuckDB.

    By default every column is copied as VARCHAR so SQLite dynamic values are
    preserved. With ``strict=True`` the declared SQLite type is used as a hint
    and ``TRY_CAST`` keeps a nonconforming value from aborting the conversion,
    storing NULL instead.
    """

    def column_type(column) -> str:
        return _declared_type(column["type"]) if strict else "VARCHAR"

    select_columns = []
    for column in columns:
        quoted = _quote_identifier(column["name"])
        duck_type = _declared_type(column["type"])
        if strict and duck_type in {"BIGINT", "DOUBLE"}:
            select_columns.append(f"TRY_CAST({quoted} AS {duck_type}) AS {quoted}")
        else:
            select_columns.append(quoted)

    auto_column = None
    if strict and len(primary_key) == 1:
        pk_name = primary_key[0]
        pk_column = next((column for column in columns if column["name"] == pk_name), None)
        if pk_column is not None and _declared_type(pk_column["type"]) == "BIGINT":
            auto_column = pk_name

    sequence = f"{table}_{auto_column}_seq" if auto_column else None
    if sequence:
        max_id = connection.execute(
            f"SELECT COALESCE(TRY_CAST(MAX({_quote_identifier(auto_column)}) AS BIGINT), 0) "
            f"FROM src.{_quote_identifier(table)}"
        ).fetchone()[0]
        connection.execute(f'CREATE SEQUENCE IF NOT EXISTS "{sequence}" START {int(max_id) + 1}')

    definitions = []
    for column in columns:
        definition = f"{_quote_identifier(column['name'])} {column_type(column)}"
        if column["name"] == auto_column:
            definition = f"{definition} PRIMARY KEY DEFAULT nextval('{sequence}')"
        else:
            if column.get("default") is not None:
                definition = f"{definition} DEFAULT {column['default']}"
            if column["notnull"]:
                definition = f"{definition} NOT NULL"
        definitions.append(definition)

    if primary_key and auto_column is None:
        definitions.append("PRIMARY KEY (" + ", ".join(_quote_identifier(column) for column in primary_key) + ")")

    connection.execute(f"CREATE TABLE {_quote_identifier(table)} ({', '.join(definitions)})")
    connection.execute(
        f"INSERT INTO {_quote_identifier(table)} ({', '.join(_quote_identifier(c['name']) for c in columns)}) "
        f"SELECT {', '.join(select_columns)} FROM src.{_quote_identifier(table)}"
    )

    column_names = {column["name"] for column in columns}
    if table == "playlists" and {"path", "extractor_config"}.issubset(column_names):
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS playlists_uniq_path_idx ON playlists (path, extractor_config)"
        )
    elif "path" in column_names:
        unique = "UNIQUE " if table == "media" else ""
        index_name = _quote_identifier(f"idx_{table}_path")
        try:
            connection.execute(
                f"CREATE {unique}INDEX IF NOT EXISTS {index_name} "
                f"ON {_quote_identifier(table)} ({_quote_identifier('path')})"
            )
        except sqlite3.IntegrityError:
            connection.execute(
                f"CREATE INDEX IF NOT EXISTS {index_name} ON {_quote_identifier(table)} ({_quote_identifier('path')})"
            )
    if any(column["name"] == "playlists_id" for column in columns):
        connection.execute(
            f"CREATE INDEX IF NOT EXISTS {_quote_identifier(f'idx_{table}_playlists_id')} "
            f"ON {_quote_identifier(table)} ({_quote_identifier('playlists_id')})"
        )
    log.info("Converted table %s (%s columns)", table, len(columns))
