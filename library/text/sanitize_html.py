"""Redact PII from HTML snippets while preserving markup and CSS."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from library import usage
from library.utils import arggroups, argparse_utils
from library.utils.html_sanitize import sanitize_html as sanitize_html_text


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse_utils.ArgumentParser(usage=usage.sanitize_html)
    parser.add_argument(
        "paths",
        nargs="*",
        metavar="FILE",
        help="HTML files to sanitize; read standard input when omitted or when FILE is -",
    )
    parser.add_argument(
        "--structure-only",
        "-s",
        action="store_true",
        help="Keep only HTML structure, attributes, and CSS while removing all innerText",
    )
    arggroups.debug(parser)
    args = parser.parse_args(argv)
    arggroups.args_post(args, parser)
    return args


def sanitize_html(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    paths = args.paths or ["-"]
    wrote_output = False
    previous_ended_with_newline = True

    for path in paths:
        try:
            source = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as excinfo:
            raise SystemExit(f"{path}: {excinfo}") from excinfo

        result = sanitize_html_text(source, structure_only=args.structure_only)
        if wrote_output and not previous_ended_with_newline:
            sys.stdout.write("\n")
        sys.stdout.write(result)
        wrote_output = True
        previous_ended_with_newline = result.endswith("\n")
