import operator
from typing import Any

from tabulate import tabulate

from library import usage
from library.utils import arggroups, argparse_utils, duck_utils, printing

ALTER_SUPPORTED_TYPES = [
    "UTINYINT",
    "USMALLINT",
    "UINTEGER",
    "UBIGINT",
    "UHUGEINT",
    "TINYINT",
    "SMALLINT",
    "INTEGER",
    "BIGINT",
    "HUGEINT",
    "FLOAT",
    "DECIMAL",
    "DOUBLE",
    "TIMESTAMP WITH TIME ZONE",
    "TIMESTAMP",
    "DATE",
    "TIME",
    "INTERVAL",
    "BOOLEAN",
    "UUID",
]
CREATE_SUPPORTED_TYPES = [*ALTER_SUPPORTED_TYPES, "VARCHAR", "BLOB"]
MAX_LOSS_ROWS = 50


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.infer_types)
    parser.add_argument("--rows", type=int, default=1000, help="Number of rows to sample for type inference")
    parser.add_argument("--loss", action="store_true", help="Print records that would not round-trip")
    parser.add_argument("--force", action="store_true", help="Use TRY_CAST instead of CAST")
    parser.add_argument(
        "--create", action="store_true", help="Print a CREATE TABLE statement instead of ALTER statements"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Compatibility flag; generated ALTER statements still require confirmation unless --no-confirm is used",
    )
    arggroups.debug(parser)
    parser.add_argument("db_file", help="Path to the DuckDB file")
    parser.add_argument("table_name", help="Table to inspect or modify")
    args = parser.parse_args()
    arggroups.args_post(args, parser)
    return args


def count_valid_casts(conn, table_name: str, col_name: str, target_type: str, rows: int) -> int:
    query = f"""
        SELECT COUNT(*)
        FROM (
            SELECT TRY_CAST({col_name} AS {target_type}) AS casted
            FROM {table_name}
            LIMIT {rows}
        )
        WHERE casted IS NOT NULL;
    """  # ruff: ignore[suspicious-sql-string-construction] - identifiers come from DuckDB metadata
    result = conn.execute(query).fetchone()
    return result[0] if result else 0


def infer_column_types(
    conn,
    table_name: str,
    rows: int,
    *,
    skip_primary_key: bool = True,
    include_string_types: bool = False,
) -> dict[str, list[tuple[str, int]]]:
    columns = conn.execute(f"PRAGMA table_info({table_name})").fetchall()  # ruff: ignore[suspicious-sql-string-construction] - table is a CLI identifier
    inferred_types = {}

    for column in columns:
        col_name = column[1]
        col_type = column[2]
        col_is_pk = column[5]
        if skip_primary_key and col_is_pk:
            continue

        print(f"Analyzing column: {col_name}...")
        type_matches = []
        supported_types = CREATE_SUPPORTED_TYPES if include_string_types else ALTER_SUPPORTED_TYPES
        for dtype in supported_types:
            valid_rows = count_valid_casts(conn, table_name, col_name, dtype, rows)
            if valid_rows > 1:
                type_matches.append((dtype, valid_rows))

        if type_matches:
            type_matches.sort(key=operator.itemgetter(1), reverse=True)
            inferred_types[col_name] = type_matches
        else:
            inferred_types[col_name] = [(col_type, 0)]

    return inferred_types


def generate_create_statement(
    table_name: str,
    inferred_types: dict[str, list[tuple[str, int]]],
    *,
    force: bool = False,
) -> str:
    column_statements = []
    for col_name, matches in inferred_types.items():
        if matches:
            best_match = matches[0][0]
            cast = "TRY_CAST" if force else "CAST"
            column_statements.append(f"{cast}({col_name} AS {best_match})")
    select_list = ",\n        ".join(column_statements)
    query = f"""CREATE TABLE {table_name} AS (
    SELECT
        {select_list}
    FROM {table_name}
);"""  # ruff: ignore[suspicious-sql-string-construction] - identifiers come from DuckDB metadata
    return query


def generate_alter_statements(
    table_name: str,
    inferred_types: dict[str, list[tuple[str, int]]],
    column_types: dict[str, str],
    *,
    force: bool = False,
) -> list[str]:
    alter_statements = []
    for col_name, matches in inferred_types.items():
        if not matches:
            continue
        best_match = matches[0][0]
        if column_types.get(col_name) == best_match or matches[0][1] == 0:
            continue
        if force:
            alter_statements.append(
                f"ALTER TABLE {table_name} ALTER {col_name} SET DATA TYPE {best_match} "
                f"USING TRY_CAST({col_name} AS {best_match});"
            )
        else:
            alter_statements.append(f"ALTER TABLE {table_name} ALTER {col_name} TYPE {best_match};")
    return alter_statements


def show_data_loss(conn, table_name: str, col_name: str, target_type: str) -> list[Any]:
    query = f"""WITH loss AS (
            SELECT {col_name}, TRY_CAST({col_name} AS {target_type}) AS {col_name}_{target_type}
            FROM {table_name}
            WHERE {col_name} IS NOT NULL
            AND (
                {col_name}_{target_type} IS NULL
                OR {col_name}_{target_type}::text != {col_name}::text
            )
        )
        SELECT *, COUNT(*) count FROM loss
        GROUP BY 1,2 ORDER BY 3 DESC;
    """  # ruff: ignore[suspicious-sql-string-construction] - identifiers come from DuckDB metadata
    result = conn.execute(query).fetchall()
    if result:
        data_frame = conn.execute(query).df()
        printing.table(data_frame.head(MAX_LOSS_ROWS).to_dict(orient="records"))
        if len(data_frame) > MAX_LOSS_ROWS:
            print(f"Showing TOP {MAX_LOSS_ROWS} of", len(data_frame), "distinct values")
    return result


def infer_types() -> None:
    args = parse_args()
    duckdb = duck_utils.import_duckdb()
    conn = duckdb.connect(args.db_file)

    inferred_types = infer_column_types(
        conn,
        args.table_name,
        args.rows,
        skip_primary_key=not args.create,
        include_string_types=args.create,
    )
    column_types = {
        row[1]: row[2]
        for row in conn.execute(f"PRAGMA table_info({args.table_name})").fetchall()  # ruff: ignore[suspicious-sql-string-construction] - table is a CLI identifier
    }

    print("\nTop 3 inferred types for each column:")
    for col_name, matches in inferred_types.items():
        print(f"\nColumn: {col_name}")
        print(tabulate(matches[:3], headers=["Type", "Valid Rows"], tablefmt="pretty"))
        if args.loss and matches:
            show_data_loss(conn, args.table_name, col_name, matches[0][0])

    if args.create:
        print("\nGenerated CREATE TABLE statement:")
        print(generate_create_statement(args.table_name, inferred_types, force=args.force))
        return

    alter_statements = generate_alter_statements(args.table_name, inferred_types, column_types, force=args.force)
    print("\nGenerated ALTER TABLE statements:")
    for statement in alter_statements:
        print(statement)

    if alter_statements and not args.simulate:
        if args.no_confirm:
            execute_alter_statements(conn, alter_statements)
        else:
            confirm = input("\nDo you want to execute these statements? (y/n): ").strip().lower()
            if confirm == "y":
                execute_alter_statements(conn, alter_statements)


def execute_alter_statements(conn, alter_statements) -> None:
    for statement in alter_statements:
        conn.execute(statement)
    print("Statements executed successfully.")
