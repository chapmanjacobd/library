import argparse, json, random
from pathlib import Path

from library import usage
from library.utils import arggroups, argparse_utils, consts, duck_utils, filter_engine, printing

SAMPLE_ROWS = 40


def _should_use_duckdb(args) -> bool:
    database = str(getattr(args, "database", None) or "")
    table = str(getattr(args, "search_table", "") or "")
    if getattr(args, "duckdb", False) or duck_utils.is_duckdb_path(database) or database in {"", ":memory:"}:
        return True
    if "/" in table or "\\" in table or table.lower().endswith(".parquet"):
        return True
    path = Path(database)
    if not path.is_file():
        return False
    try:
        with path.open("rb") as file:
            header = file.read(16)
    except OSError:
        return False
    if header:
        return not header.startswith(b"SQLite format 3\x00")
    return path.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}


def parse_args() -> argparse.Namespace:
    parser = argparse_utils.ArgumentParser(usage=usage.search_db)
    arggroups.sql_fs(parser)
    arggroups.debug(parser)

    arggroups.database(parser)
    parser.add_argument("--duckdb", action="store_true", help="Force the DuckDB backend")
    parser.add_argument(
        "--search-columns",
        nargs="+",
        action=argparse_utils.ArgparseList,
        help="Limit searching to specific columns",
    )
    parser.add_argument("search_table")
    parser.add_argument("search", nargs="*", default=[], action=argparse_utils.ArgparseArgsOrStdin)
    args = parser.parse_intermixed_args()

    args.use_duckdb = _should_use_duckdb(args)
    if args.use_duckdb:
        arggroups.args_post(args, parser, connect_db=False)
        write = bool(args.delete_rows or args.mark_deleted)
        database = args.database
        read_only = not write and database not in {None, "", ":memory:"} and Path(str(database)).exists()
        args.db = duck_utils.connect(database or ":memory:", read_only=read_only)
    else:
        arggroups.args_post(args, parser, create_db=True)
    return args


def get_table_name(args):
    if args.search_table in args.db.table_names():
        return args.search_table

    valid_tables = [
        s for s in args.db.table_names() if "_fts_" not in s and not s.endswith("_fts") and "sqlite_stat" not in s
    ]
    matching_tables = [s for s in valid_tables if s.startswith(args.search_table)]

    if len(matching_tables) == 1:
        return matching_tables[0]

    msg = f"Table {args.search_table} does not exist in {args.database}"
    raise ValueError(msg)


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _sql_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _resolve_table(args) -> tuple[str, list[str]]:
    if not args.use_duckdb:
        args.search_table = get_table_name(args)
        return args.search_table, list(args.db[args.search_table].columns_dict)

    table_names = args.db.table_names()
    table = args.search_table
    if table in table_names:
        return _sql_identifier(table), list(args.db[table].columns_dict)

    if "/" in table or "\\" in table or table.lower().endswith(".parquet"):
        relation = _sql_literal(table)
        rows = args.db.execute(
            f"DESCRIBE SELECT * FROM {relation}"  # ruff: ignore[suspicious-sql-string-construction] - relation is a quoted file path
        ).fetchall()
        columns = [row[0] for row in rows]
        if not columns:
            msg = f"Table {table} does not exist in {args.database}"
            raise ValueError(msg)
        return relation, columns

    valid_tables = [
        name for name in table_names if "_fts_" not in name and not name.endswith("_fts") and "sqlite_stat" not in name
    ]
    matching_tables = [name for name in valid_tables if name.startswith(table)]
    if len(matching_tables) == 1:
        matching = matching_tables[0]
        return _sql_identifier(matching), list(args.db[matching].columns_dict)

    msg = f"Table {table} does not exist in {args.database}"
    raise ValueError(msg)


def _resolve_columns(args, table_columns: list[str]) -> tuple[list[str], list[str]]:
    raw_search = list(getattr(args, "search", None) or [])
    selected = getattr(args, "search_columns", None)

    if selected:
        selected_columns = [part for item in selected for part in item.split(",") if part]
        search_terms = raw_search
    else:
        candidate_columns = [part for token in raw_search for part in token.split(",") if part]
        if raw_search and candidate_columns and all(column in table_columns for column in candidate_columns):
            selected_columns = candidate_columns
            search_terms = []
        else:
            selected_columns = list(table_columns)
            search_terms = raw_search

    missing = [column for column in selected_columns if column not in table_columns]
    if missing:
        msg = f"Columns {missing} do not exist in {args.search_table}"
        raise ValueError(msg)
    return selected_columns, search_terms


def search_db() -> None:
    args = parse_args()
    table_sql, table_columns = _resolve_table(args)
    selected_columns, args.search = _resolve_columns(args, table_columns)
    arggroups.sql_fs_post(args)

    args.filter_sql = []
    args.filter_bindings = {}

    if args.use_duckdb:
        columns_sql = [f"CAST({_sql_identifier(column)} AS VARCHAR)" for column in selected_columns]
        flexible_search = True
    else:
        columns_sql = selected_columns
        flexible_search = args.flexible_search

    search_sql, search_bindings = filter_engine.construct_search_bindings(
        include=args.include,
        exclude=args.exclude,
        columns=columns_sql,
        exact=args.exact,
        flexible_search=flexible_search,
    )
    args.filter_sql.extend(search_sql)
    args.filter_bindings = {**args.filter_bindings, **search_bindings}

    where_clause = "WHERE 1=1 " + " ".join(args.filter_sql)

    if args.delete_rows:
        if args.simulate:
            print("Would delete matching rows")
            return
        with args.db.conn:
            cursor = args.db.conn.execute(
                f"DELETE FROM {table_sql} {where_clause}",  # ruff: ignore[suspicious-sql-string-construction] - table/columns are resolved from schema
                args.filter_bindings,
            )
            deleted_count = cursor.rowcount
        print(f"Deleted {deleted_count} rows")
    elif args.mark_deleted:
        if args.simulate:
            print("Would mark matching rows as deleted")
            return
        with args.db.conn:
            cursor = args.db.conn.execute(
                f"UPDATE {table_sql} SET time_deleted={consts.APPLICATION_START} {where_clause}",  # ruff: ignore[suspicious-sql-string-construction] - table/columns are resolved from schema
                args.filter_bindings,
            )
            modified_row_count = cursor.rowcount
        print(f"Marked {modified_row_count} rows as deleted")
    else:
        query = f"SELECT * FROM {table_sql} {where_clause}"  # ruff: ignore[suspicious-sql-string-construction] - table/columns are resolved from schema
        if args.limit is not None:
            query += f" LIMIT {int(args.limit)}"
        if args.use_duckdb and not args.to_json:
            print("Generated Query:", query)
            rows = list(args.db.query(query, args.filter_bindings))
            if rows:
                printing.table(random.sample(rows, min(SAMPLE_ROWS, len(rows))))
            print(len(rows), "matches")
        else:
            for row in args.db.query(query, args.filter_bindings):
                print(json.dumps(row))
