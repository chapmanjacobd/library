"""Convert SQLite databases to DuckDB for read-only analytics."""

import argparse
import operator
import sqlite3
from pathlib import Path
from urllib.parse import quote

from library import usage
from library.utils import argparse_utils, duck_utils, iterables
from library.utils.log_utils import log

SKIP_TABLES = {"folder_stats", "folder_stats_meta"}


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
    args = parser.parse_args(argv)
    if args.output and len(args.databases) != 1:
        parser.error("--output can only be used with one source database")
    return args


def _sqlite_tables(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    tables = []
    for (table,) in rows:
        if table in SKIP_TABLES or "_fts" in table or table.endswith("_fts"):
            continue
        tables.append(table)
    return tables


def _table_columns(connection: sqlite3.Connection, table: str) -> list[dict]:
    quoted_table = '"' + table.replace('"', '""') + '"'
    rows = connection.execute(f"PRAGMA table_info({quoted_table})").fetchall()
    return [
        {"name": row[1], "type": row[2], "notnull": bool(row[3]), "pk": row[5]}
        for row in rows
    ]


def _primary_key(columns: list[dict]) -> list[str]:
    return [column["name"] for column in sorted(columns, key=operator.itemgetter("pk")) if column["pk"]]


def default_output(source: Path) -> Path:
    return source.with_suffix(".duckdb")


def convert_database(source: str | Path, output: str | Path | None = None, *, overwrite: bool = False) -> Path:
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
    finally:
        sqlite_connection.close()

    duck = duck_utils.connect(target)
    try:
        try:
            duck.execute("INSTALL sqlite; LOAD sqlite")
        except sqlite3.OperationalError as exc:
            message = (
                "DuckDB's sqlite extension is required for conversion. "
                "Install it once with: duckdb -c 'INSTALL sqlite'"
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
            duck_utils.convert_sqlite_table(duck, table, columns, _primary_key(columns))

        duck.execute("ANALYZE")
        duck.vacuum()
    finally:
        duck.close()

    log.info("Wrote %s", target)
    return target


def convert_db(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    outputs = [
        convert_database(database, args.output, overwrite=args.overwrite)
        for database in iterables.conform(args.databases)
    ]
    if len(outputs) > 1:
        log.info("Converted %s databases", len(outputs))
