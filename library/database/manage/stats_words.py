import argparse
import operator
import re
import sqlite3
from collections import defaultdict
from types import SimpleNamespace

from library import usage
from library.utils import argparse_utils, db_utils, nums, printing, strings

VALID_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def parse_args() -> argparse.Namespace:
    parser = argparse_utils.ArgumentParser(usage=usage.stats_words)
    parser.add_argument("database", help="SQLite or DuckDB database to query")
    parser.add_argument("table", nargs="?", default="media", help="Table containing path and size columns")
    parser.add_argument(
        "--all-rows",
        action="store_true",
        help="Include duplicate rows instead of deduplicating paths",
    )
    args = parser.parse_args()
    if not VALID_IDENTIFIER.fullmatch(args.table):
        parser.error(f"invalid table name: {args.table!r}")
    return args


def word_stats(
    database: str | None = None,
    table: str = "media",
    *,
    db=None,
    all_rows: bool = False,
) -> list[dict]:
    owns_db = db is None
    if owns_db:
        db = db_utils.connect(SimpleNamespace(database=str(database), verbose=0, _duckdb_read_only=True))

    try:
        columns = set(db[table].columns_dict)
        missing = {"path", "size"} - columns
        if missing:
            missing_columns = ", ".join(sorted(missing))
            message = f"{table!r} is missing required columns: {missing_columns}"
            raise ValueError(message)

        where = " WHERE COALESCE(time_deleted, 0) = 0" if "time_deleted" in columns else ""
        groups = defaultdict(list)
        if all_rows:
            query = f"SELECT path, size FROM {table}{where}"  # ruff: ignore[hardcoded-sql-expression] - table is validated above
        else:
            # A path can belong to several playlists; size/word stats are for unique media.
            query = f"SELECT path, MAX(size) AS size FROM {table}{where} GROUP BY path"  # ruff: ignore[hardcoded-sql-expression] - table is validated above
        for path, size in db.execute(query):
            if path and size is not None:
                sentence = strings.path_to_sentence(path)
                for word in set(sentence.split()):
                    groups[word].append(size)
    finally:
        if owns_db:
            db.conn.close()

    results: list[dict] = []
    for word, sizes in groups.items():
        total = sum(sizes)
        median = nums.safe_median(sizes) or 0
        results.append({
            "name": word,
            "total": strings.file_size(total),
            "median": strings.file_size(median),
            "count": len(sizes),
            "_total": total,
        })

    results.sort(key=operator.itemgetter("_total"))
    for row in results:
        row.pop("_total")
    return results


def stats_words() -> None:
    args = parse_args()
    db = db_utils.connect(SimpleNamespace(database=args.database, verbose=0, _duckdb_read_only=True))
    try:
        rows = word_stats(table=args.table, db=db, all_rows=args.all_rows)
    except (ValueError, sqlite3.OperationalError) as exc:
        print(f"Error: {exc}")
        raise SystemExit(1) from None
    finally:
        db.conn.close()
    printing.table(rows)
