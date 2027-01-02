"""SQLite database backup and integrity check commands."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from library import usage
from library.utils import arggroups, argparse_utils, db_utils
from library.utils.log_utils import log

if TYPE_CHECKING:
    import argparse
import sqlite3

MAX_FOREIGN_KEY_ROWS = 20


def _backup_parser(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse_utils.ArgumentParser(usage=usage.database_backup)
    parser.add_argument("database", metavar="DATABASE", help="SQLite database to back up")
    parser.add_argument(
        "--output",
        "-o",
        metavar="BACKUP",
        type=Path,
        help="Backup destination path (default: timestamped file beside the source)",
    )
    parser.add_argument("--overwrite", "-f", action="store_true", help="Replace an existing destination file")
    arggroups.debug(parser)
    return parser.parse_args(argv)


def database_backup(argv: list[str] | None = None) -> None:
    args = _backup_parser(argv)
    destination = db_utils.backup_database(args.database, args.output, overwrite=args.overwrite)
    print(destination)


def _check_parser(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse_utils.ArgumentParser(usage=usage.database_check)
    parser.add_argument("database", metavar="DATABASE", nargs="+", help="SQLite database(s) to check")
    parser.add_argument("--full", action="store_true", help="Run PRAGMA integrity_check instead of quick_check")
    parser.add_argument(
        "--fix-foreign-keys",
        "--delete-orphans",
        action="store_true",
        help="Delete rows reported by PRAGMA foreign_key_check",
    )
    arggroups.debug(parser)
    return parser.parse_args(argv)


def database_check(argv: list[str] | None = None) -> None:
    args = _check_parser(argv)
    failed = False
    for database in args.database:
        print(f"database: {database}")
        try:
            result = db_utils.check_database(
                database,
                full=args.full,
                fix_foreign_keys=args.fix_foreign_keys,
            )
        except (OSError, sqlite3.DatabaseError) as exc:
            log.error("Error: %s", exc)
            failed = True
            continue
        failed = failed or not result["ok"]

        integrity_ok = all(item == "ok" for item in result["integrity"])
        if integrity_ok:
            print("integrity: ok")
        else:
            for item in result["integrity"]:
                log.error("%s", item)
            print("integrity: FAILED")

        foreign_keys = result["foreign_keys"]
        if foreign_keys:
            count = len(foreign_keys)
            print(f"foreign_keys: {count} violation(s)")
            for row in foreign_keys[:MAX_FOREIGN_KEY_ROWS]:
                print(f"  {row['table']} rowid={row['rowid']} -> {row['parent']} (fkid={row['fkid']})")
            if count > MAX_FOREIGN_KEY_ROWS:
                print(f"  ... {count - MAX_FOREIGN_KEY_ROWS} more")
            if args.fix_foreign_keys:
                print(f"deleted: {result['fixed_foreign_keys']} row(s)")
            else:
                print("Run with --fix-foreign-keys to delete these rows")
        else:
            print("foreign_keys: ok")

    if failed and not args.fix_foreign_keys:
        raise SystemExit(1)
