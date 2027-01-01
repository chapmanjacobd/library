from library import usage
from library.utils import arggroups, argparse_utils, db_utils, printing

GROUP_SQL_TEMPLATES = {
    "hour": "strftime('%Y-%m-%d %H', datetime({column}, 'unixepoch'))",
    "day": "strftime('%Y-%m-%d', datetime({column}, 'unixepoch'))",
    "week": "strftime('%Y-%W', datetime({column}, 'unixepoch'))",
    "month": "strftime('%Y-%m', datetime({column}, 'unixepoch'))",
    "year": "strftime('%Y', datetime({column}, 'unixepoch'))",
}


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.random_time)
    arggroups.debug(parser)
    arggroups.database(parser)
    parser.add_argument("table_name", help="Name of the table to query.")
    parser.add_argument(
        "column", choices=["time_created", "time_modified", "time_uploaded"], help="Column to group by."
    )
    parser.add_argument(
        "group_by", choices=["hour", "day", "week", "month", "year"], help="Group by hour, day, week, month, or year."
    )
    args = parser.parse_args()
    arggroups.args_post(args, parser, connect_db=False)
    return args


def random_time() -> None:
    args = parse_args()
    db = db_utils.connect(args)

    group_sql = GROUP_SQL_TEMPLATES[args.group_by].format(column=args.column)
    query = f"""
    SELECT * FROM {args.table_name}
    WHERE {group_sql} = (
        SELECT {group_sql} FROM {args.table_name}
        ORDER BY RANDOM()
        LIMIT 1
    )
    """  # ruff: ignore[suspicious-sql-string-construction] - choices come from argparse
    printing.table(list(db.query(query)))
