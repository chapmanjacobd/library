import sqlite3

from sqlite_utils import Database

from library import usage
from library.utils import arggroups, argparse_utils

MIN_QUOTED_LENGTH = 2


def parse_args():
    parser = argparse_utils.ArgumentParser(
        description="Strip enclosing quotes from specified columns in a SQLite database."
    )
    arggroups.debug(parser)
    parser.add_argument("database", help="Path to the SQLite database file")
    parser.add_argument("columns", nargs="+", help="Column names to process")
    args = parser.parse_args()
    arggroups.args_post(args, parser, connect_db=False)
    return args


def strip_enclosing_quotes(value: str) -> str:
    if len(value) < MIN_QUOTED_LENGTH:
        return value
    if (value[0] == '"' and value[-1] == '"') or (value[0] == "'" and value[-1] == "'"):
        return value[1:-1]
    return value


def is_system_table(name: str) -> bool:
    return "_fts_" in name or name.endswith("_fts") or name.startswith("sqlite_stat")


def process_columns(database_path: str, columns: list[str]) -> None:
    db = Database(sqlite3.connect(database_path))

    for table in db.tables:
        if is_system_table(table.name):
            continue

        columns_to_update = [column for column in columns if column in table.columns_dict]
        if not columns_to_update:
            continue

        print(table)
        print(columns_to_update)

        with db.conn:
            for row in table.rows:
                updates = {
                    column: strip_enclosing_quotes(row[column])
                    for column in columns_to_update
                    if row[column] != strip_enclosing_quotes(row[column])
                }
                if updates:
                    try:
                        table.update(row["id"], updates)
                    except sqlite3.IntegrityError as exc:
                        print("Deleting row", row, exc)
                        table.delete_where("id = ?", [row["id"]])


def update_strip_quotes() -> None:
    args = parse_args()
    process_columns(args.database, args.columns)
