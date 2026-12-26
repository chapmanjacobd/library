"""Delete partial download files, empty files, and empty directories."""

from __future__ import annotations

import argparse

from library import usage
from library.utils import arggroups, argparse_utils, cleanup


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse_utils.ArgumentParser(usage=usage.clean_files)
    parser.add_argument(
        "--partials",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Delete *.part files left by interrupted downloads",
    )
    parser.add_argument("--empty-files", action="store_true", help="Delete zero-byte files")
    parser.add_argument(
        "--empty-dirs",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Delete empty directories",
    )
    arggroups.debug(parser)
    arggroups.paths_or_stdin(parser)
    args = parser.parse_intermixed_args(argv)
    arggroups.args_post(args, parser)
    return args


def clean_files(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    removed = []
    for root in args.paths or []:
        if args.partials:
            removed.extend(cleanup.remove_partial_files(root, simulate=args.simulate))
        if args.empty_files:
            removed.extend(cleanup.remove_empty_files(root, simulate=args.simulate))
        if args.empty_dirs:
            removed.extend(cleanup.remove_empty_dirs(root, simulate=args.simulate))

    verb = "Would delete" if args.simulate else "Deleted"
    for path in removed:
        print(path)
    print(f"{verb} {len(removed)} item(s)")
