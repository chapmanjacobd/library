"""Show, initialize, or edit the TOML config file."""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
from pathlib import Path

from library import usage
from library.utils import arggroups, argparse_utils
from library.utils import config as config_mod
from library.utils.log_utils import log


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse_utils.ArgumentParser(usage=usage.config)
    parser.add_argument("--path", action="store_true", help="Print the config file path")
    parser.add_argument("--init", action="store_true", help="Create the config file with a commented template")
    parser.add_argument("--force", "-f", action="store_true", help="Overwrite an existing config file with --init")
    parser.add_argument("--edit", action="store_true", help="Open the config file in $EDITOR")
    arggroups.debug(parser)
    args = parser.parse_args(argv)
    arggroups.args_post(args, parser)
    return args


def _open_editor(path: Path) -> None:
    editor = os.getenv("VISUAL") or os.getenv("EDITOR")
    if not editor:
        msg = "Neither VISUAL nor EDITOR is set"
        raise SystemExit(msg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(exist_ok=True)
    command = shlex.split(editor) + [str(path)]
    subprocess.run(command, check=True)


def config() -> None:
    args = parse_args()
    path = config_mod.default_config_path()

    if args.path:
        print(path)
        return
    if args.init:
        if path.exists() and not args.force:
            msg = f"Config already exists: {path} (use --force to overwrite)"
            raise SystemExit(msg)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(config_mod.example_config(), encoding="utf-8")
        log.info("Wrote %s", path)
        return
    if args.edit:
        _open_editor(path)
        return

    if path.exists():
        print(f"# {path}")
        print(path.read_text(encoding="utf-8").rstrip())
    else:
        log.info("Config file does not exist: %s", path)
        log.info("Create one with: library config --init")
