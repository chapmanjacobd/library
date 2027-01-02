import argparse, json, random, re, sqlite3
from pathlib import Path
from typing import Any

from library import usage
from library.utils import arggroups, argparse_utils, consts, duck_utils, filter_engine, printing

SAMPLE_ROWS = 40
_IDENTIFIER_PART = r'(?:"(?:[^"]|"")*"|[A-Za-z_][A-Za-z0-9_$]*)'
_RELATION_NAME_RE = re.compile(rf"^{_IDENTIFIER_PART}(?:\.{_IDENTIFIER_PART}){{0,2}}$")
_IDENTIFIER_TOKEN_RE = re.compile(_IDENTIFIER_PART)


def _database_value(args) -> str:
    for attribute in ("db", "database"):
        value = getattr(args, attribute, None)
        if isinstance(value, (str, Path)) and str(value):
            return str(value)
    return ""


def _should_use_duckdb(args) -> bool:
    database = _database_value(args)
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
        arggroups.args_post(args, parser)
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


def _parse_relation_name(value: str) -> list[str] | None:
    if not _RELATION_NAME_RE.fullmatch(value):
        return None
    parts = []
    for token in _IDENTIFIER_TOKEN_RE.findall(value):
        if token.startswith('"') and token.endswith('"'):
            parts.append(token[1:-1].replace('""', '"'))
        else:
            parts.append(token)
    return parts


def _describe_relation(db, relation_sql: str) -> list[str] | None:
    try:
        rows = db.execute(
            f"DESCRIBE SELECT * FROM {relation_sql}"  # ruff: ignore[hardcoded-sql-expression] - relation is validated and quoted
        ).fetchall()
    except sqlite3.OperationalError:
        return None
    columns = [row[0] for row in rows]
    return columns or None


def _resolve_table(args) -> tuple[str, list[str]]:
    if not args.use_duckdb:
        args.search_table = get_table_name(args)
        return args.search_table, list(args.db[args.search_table].columns_dict)

    table = args.search_table
    if "/" in table or "\\" in table or table.lower().endswith(".parquet"):
        relation = _sql_literal(table)
        columns = _describe_relation(args.db, relation)
        if columns:
            return relation, columns
        msg = f"Table {table} does not exist in {args.database}"
        raise ValueError(msg)

    parts = _parse_relation_name(table)
    if parts:
        relation = ".".join(_sql_identifier(part) for part in parts)
        columns = _describe_relation(args.db, relation)
        if columns:
            return relation, columns

    if parts is None or len(parts) == 1:
        table_names = args.db.table_names()
        valid_tables = [
            name
            for name in table_names
            if "_fts_" not in name and not name.endswith("_fts") and "sqlite_stat" not in name
        ]
        prefix = parts[0] if parts else table
        matching_tables = [name for name in valid_tables if name.startswith(prefix)]
        if len(matching_tables) == 1:
            matching = matching_tables[0]
            relation = _sql_identifier(matching)
            columns = _describe_relation(args.db, relation)
            if columns:
                return relation, columns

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


def _sql_display_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    return _sql_literal(str(value))


def _is_named_parameter_start(query: str, index: int) -> bool:
    if query[index] != ":":
        return False
    if index > 0 and query[index - 1] == ":":
        return False
    if index + 1 >= len(query):
        return False
    next_char = query[index + 1]
    return next_char.isalpha() or next_char == "_"


def _render_query(query: str, bindings: dict[str, Any]) -> str:
    pieces = []
    index = 0
    length = len(query)
    while index < length:
        char = query[index]
        if char in {"'", '"'}:
            quote = char
            end = index + 1
            while end < length:
                if query[end] == quote:
                    if end + 1 < length and query[end + 1] == quote:
                        end += 2
                        continue
                    end += 1
                    break
                end += 1
            pieces.append(query[index:end])
            index = end
        elif _is_named_parameter_start(query, index):
            end = index + 2
            while end < length and (query[end].isalnum() or query[end] == "_"):
                end += 1
            name = query[index + 1 : end]
            if name in bindings:
                pieces.append(_sql_display_literal(bindings[name]))
                index = end
            else:
                pieces.append(char)
                index += 1
        else:
            pieces.append(char)
            index += 1
    return "".join(pieces)


def search_db() -> None:
    args = parse_args()
    table_sql, table_columns = _resolve_table(args)
    selected_columns, args.search = _resolve_columns(args, table_columns)
    arggroups.sql_fs_post(args, normalize_paths=False)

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
        literal_spaces=True,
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
                f"DELETE FROM {table_sql} {where_clause}",  # ruff: ignore[hardcoded-sql-expression] - table/columns are resolved from schema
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
                f"UPDATE {table_sql} SET time_deleted={consts.APPLICATION_START} {where_clause}",  # ruff: ignore[hardcoded-sql-expression] - table/columns are resolved from schema
                args.filter_bindings,
            )
            modified_row_count = cursor.rowcount
        print(f"Marked {modified_row_count} rows as deleted")
    else:
        query = f"SELECT * FROM {table_sql} {where_clause}"  # ruff: ignore[hardcoded-sql-expression] - table/columns are resolved from schema
        if args.limit is not None:
            query += f" LIMIT {int(args.limit)}"
        if args.use_duckdb and not args.to_json:
            print("Generated Query:", _render_query(query, args.filter_bindings))
            rows = list(args.db.query(query, args.filter_bindings))
            if rows:
                printing.table(random.sample(rows, min(SAMPLE_ROWS, len(rows))))
            print(len(rows), "matches")
        else:
            for row in args.db.query(query, args.filter_bindings):
                print(json.dumps(row))
