"""Convert SQLite databases to DuckDB for read-only analytics."""

import argparse
import operator
import re
import sqlite3
from pathlib import Path
from urllib.parse import quote

from library import usage
from library.utils import argparse_utils, duck_utils, iterables
from library.utils.log_utils import log


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse_utils.ArgumentParser(description=__doc__, usage=usage.convert_db)
    parser.add_argument("databases", nargs="+", metavar="DATABASE")
    parser.add_argument(
        "--output",
        "-o",
        metavar="DUCKDB",
        help="Output path. Defaults to each source with a .duckdb suffix. Only valid for one source.",
    )
    parser.add_argument("--overwrite", "-f", action="store_true", help="Replace an existing output database")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Use declared SQLite column types and set values which do not match to NULL",
    )
    args = parser.parse_args(argv)
    if args.output and len(args.databases) != 1:
        parser.error("--output can only be used with one source database")
    return args


def _quote_identifier(identifier: str) -> str:
    return '"' + str(identifier).replace('"', '""') + '"'


def _sqlite_tables(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [table for (table,) in rows]


def _sqlite_views(connection: sqlite3.Connection) -> list[tuple[str, str]]:
    rows = connection.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'view' AND sql IS NOT NULL ORDER BY rowid"
    ).fetchall()
    return [(name, sql) for name, sql in rows]


def _sqlite_indexes(connection: sqlite3.Connection) -> list[tuple[str, str]]:
    rows = connection.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL ORDER BY rowid"
    ).fetchall()
    return [(name, sql) for name, sql in rows]


def _create_indexes(duck, source: Path, indexes: list[tuple[str, str]]) -> None:
    for name, sql in indexes:
        statement = re.sub(
            r"^(CREATE\s+(?:UNIQUE\s+)?INDEX)\s+(?!IF\s+NOT\s+EXISTS\b)",
            r"\1 IF NOT EXISTS ",
            sql,
            count=1,
            flags=re.IGNORECASE,
        )
        try:
            duck.execute(statement)
        except Exception as exc:
            log.warning("Skipping index %s.%s: %s", source.name, name, exc)
        else:
            log.info("Converted index %s.%s", source.name, name)


def _table_columns(connection: sqlite3.Connection, table: str) -> list[dict]:
    quoted_table = _quote_identifier(table)
    rows = connection.execute(f"PRAGMA table_info({quoted_table})").fetchall()
    return [{"name": row[1], "type": row[2], "notnull": bool(row[3]), "default": row[4], "pk": row[5]} for row in rows]


def _primary_key(columns: list[dict]) -> list[str]:
    return [column["name"] for column in sorted(columns, key=operator.itemgetter("pk")) if column["pk"]]


def default_output(source: Path) -> Path:
    return source.with_suffix(".duckdb")


def _create_views(duck, source: Path, views: list[tuple[str, str]]) -> None:
    pending = list(views)
    while pending:
        failed = []
        for name, sql in pending:
            try:
                duck.execute(sql)
            except sqlite3.Error as exc:
                failed.append((name, sql, exc))
            else:
                log.info("Converted view %s.%s", source.name, name)
        if not failed:
            return
        if len(failed) == len(pending):
            for name, _sql, exc in failed:
                log.warning("Skipping view %s.%s: %s", source.name, name, exc)
            return
        pending = [(name, sql) for name, sql, _exc in failed]


def convert_database(  # ruff: ignore[too-many-branches, too-many-statements] - conversion handles tables, views, and schema variants
    source: str | Path,
    output: str | Path | None = None,
    *,
    overwrite: bool = False,
    strict: bool = False,
) -> Path:
    source = Path(source).expanduser().resolve()
    if duck_utils.is_duckdb_path(source):
        message = f"source is already a DuckDB database: {source}"
        raise ValueError(message)
    if not source.is_file():
        message = f"source database does not exist: {source}"
        raise ValueError(message)

    target = Path(output).expanduser().resolve() if output else default_output(source)
    if target == source:
        message = "source and output are the same file"
        raise ValueError(message)
    if target.exists():
        if not overwrite:
            message = f"output already exists: {target} (use --overwrite)"
            raise ValueError(message)
        for suffix in ("", ".wal"):
            Path(f"{target}{suffix}").unlink(missing_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)

    sqlite_connection = sqlite3.connect(f"file:{quote(str(source), safe='/')}?mode=ro", uri=True)
    try:
        tables = _sqlite_tables(sqlite_connection)
        schema = {table: _table_columns(sqlite_connection, table) for table in tables}
        views = _sqlite_views(sqlite_connection)
        indexes = _sqlite_indexes(sqlite_connection)
    finally:
        sqlite_connection.close()

    duck = duck_utils.connect(target, create=True)
    try:
        try:
            duck.execute("INSTALL sqlite; LOAD sqlite")
        except sqlite3.OperationalError as exc:
            message = (
                "DuckDB's sqlite extension is required for conversion. Install it once with: duckdb -c 'INSTALL sqlite'"
            )
            raise SystemExit(message) from exc

        duck.execute("SET sqlite_all_varchar = true")
        escaped_source = str(source).replace("'", "''")
        duck.execute(f"ATTACH '{escaped_source}' AS src (TYPE sqlite, READ_ONLY)")

        for table in tables:
            columns = schema[table]
            if not columns:
                continue
            log.info("Converting %s.%s", source.name, table)
            try:
                duck_utils.convert_sqlite_table(duck, table, columns, _primary_key(columns), strict=strict)
            except sqlite3.Error as exc:
                log.warning("Skipping table %s.%s: %s", source.name, table, exc)
                try:
                    duck.execute(f"DROP TABLE IF EXISTS {_quote_identifier(table)}")
                except sqlite3.Error:
                    pass

        _create_indexes(duck, source, indexes)
        _create_views(duck, source, views)

        duck.execute("ANALYZE")
        duck.vacuum()
    finally:
        duck.close()

    log.info("Wrote %s", target)
    return target


def convert_db(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    outputs = [
        convert_database(database, args.output, overwrite=args.overwrite, strict=args.strict)
        for database in iterables.conform(args.databases)
    ]
    if len(outputs) > 1:
        log.info("Converted %s databases", len(outputs))
