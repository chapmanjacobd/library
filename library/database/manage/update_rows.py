import sqlite3
import sys
from pathlib import Path

from library import usage
from library.utils import arggroups, argparse_utils, consts, iterables


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.update_rows)
    parser.add_argument("--pk", default="path", help="Primary key column")
    arggroups.debug(parser)

    parser.add_argument("database", help="Path to the SQLite database file")
    parser.add_argument("table", help="Table name")
    parser.add_argument("data", help="Key=Value data to update (SQL injection allowed)")
    args = parser.parse_args()
    arggroups.args_post(args, parser, connect_db=False)
    return args


def update_database(db_path, table, pk_column, pks, data):
    try:
        conn = sqlite3.connect(db_path)
        with conn:
            cursor = conn.cursor()

            modified_row_count = 0
            pks_chunked = iterables.chunks(pks, consts.SQLITE_PARAM_LIMIT)
            for chunk_pks in pks_chunked:
                placeholders = ",".join(["?"] * len(chunk_pks))
                sql = f"""UPDATE {table} SET {data} WHERE {pk_column} IN ({placeholders})"""  # ruff: ignore[suspicious-sql-string-construction] - DATA is intentionally raw SQL
                cursor.execute(sql, tuple(chunk_pks))
                modified_row_count += cursor.rowcount

            conn.commit()
    finally:
        if "conn" in locals() and conn:
            conn.close()
    return modified_row_count


def update_rows() -> None:
    args = parse_args()
    if not Path(args.database).exists():
        print(f"Error: Database file '{args.database}' not found.")
        sys.exit(1)

    pks = [line.strip() for line in sys.stdin]
    update_database(args.database, args.table, args.pk, pks, args.data)
