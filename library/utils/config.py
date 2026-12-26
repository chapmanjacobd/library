"""TOML config file support for command defaults."""

from __future__ import annotations

import argparse
import os
import sys
import tomllib
from pathlib import Path
from typing import Any

from library.utils.log_utils import log

CONFIG_ENV = "LIBRARY_CONFIG"
CONFIG_DIR_ENV = "XDG_CONFIG_HOME"


class ConfigError(ValueError):
    pass


def config_dir() -> Path:
    config_home = os.getenv(CONFIG_DIR_ENV)
    if config_home:
        return Path(config_home).expanduser() / "library"
    return Path("~/.config/library").expanduser()


def default_config_path() -> Path:
    override = os.getenv(CONFIG_ENV)
    if override:
        return Path(override).expanduser()
    return config_dir() / "config.toml"


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    config_path = Path(path).expanduser() if path else default_config_path()
    try:
        content = config_path.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as excinfo:
        raise ConfigError(f"Unable to read config file '{config_path}': {excinfo}") from excinfo

    try:
        data = tomllib.loads(content.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as excinfo:
        raise ConfigError(f"Invalid TOML in config file '{config_path}': {excinfo}") from excinfo

    if not isinstance(data, dict):
        raise ConfigError(f"Config file '{config_path}' must contain a TOML table")
    return data


def extract_config_args(argv: list[str]) -> tuple[Path | None, bool, list[str]]:
    """Remove global config options from argv before argparse sees them."""
    config_path: Path | None = None
    disabled = False
    cleaned: list[str] = []
    iterator = iter(argv)
    for arg in iterator:
        if arg in {"--no-config"}:
            disabled = True
        elif arg == "--config":
            try:
                config_path = Path(next(iterator)).expanduser()
            except StopIteration as excinfo:
                raise ConfigError("--config requires a path argument") from excinfo
        elif arg.startswith("--config="):
            config_path = Path(arg.split("=", 1)[1]).expanduser()
        else:
            cleaned.append(arg)
    return config_path, disabled, cleaned


def _expected_list(action: argparse.Action) -> bool:
    return isinstance(
        action,
        (
            argparse._AppendAction,  # ruff: ignore[private-member-access]
            argparse._AppendConstAction,  # ruff: ignore[private-member-access]
            argparse._ExtendAction,  # ruff: ignore[private-member-access]
        ),
    ) or action.nargs in {"*", "+"}


def validate_value(action: argparse.Action, key: str, value: Any) -> None:
    is_bool_action = isinstance(
        action,
        (
            argparse._StoreTrueAction,  # ruff: ignore[private-member-access]
            argparse._StoreFalseAction,  # ruff: ignore[private-member-access]
            argparse.BooleanOptionalAction,
        ),
    )
    if is_bool_action and not isinstance(value, bool):
        raise ConfigError(f"config option '{key}' must be a boolean")
    if _expected_list(action):
        if not isinstance(value, list):
            raise ConfigError(f"config option '{key}' must be a list")
    elif action.type in {int, float} and (
        isinstance(value, bool) or not isinstance(value, (int, float))
    ):
        raise ConfigError(f"config option '{key}' must be a number")
    elif action.type is str and not isinstance(value, str):
        raise ConfigError(f"config option '{key}' must be a string")
    if action.choices is not None and not _expected_list(action):
        if value not in action.choices:
            choices = ", ".join(map(str, action.choices))
            raise ConfigError(f"config option '{key}' must be one of: {choices}")


def apply_defaults(parser: argparse.ArgumentParser, config: dict[str, Any]) -> None:
    actions = {action.dest: action for action in parser._actions if action.dest != argparse.SUPPRESS}  # ruff: ignore[private-member-access]
    for action in actions.values():
        if not hasattr(action, "_library_default"):
            action._library_default = action.default  # type: ignore[attr-defined]
        action.default = action._library_default  # type: ignore[attr-defined]

    for raw_key, value in config.items():
        key = str(raw_key).replace("-", "_")
        action = actions.get(key)
        if action is None:
            continue
        validate_value(action, raw_key, value)
        action.default = value


def prepare_parser_argv(parser: argparse.ArgumentParser, args: list[str] | None) -> list[str]:
    argv = list(sys.argv[1:] if args is None else args)
    try:
        config_path, disabled, cleaned = extract_config_args(argv)
        config = {} if disabled else load_config(config_path)
        apply_defaults(parser, config)
    except ConfigError as excinfo:
        parser.error(str(excinfo))
    return cleaned


def example_config() -> str:
    return """# library default options (TOML). Keys use argparse destination names.
# Unknown keys are ignored so multiple commands can share one file.

# verbose = 1
# request_delay = 0.2
# request_delay_max = 2.2
# http_retries = 8
# http_max_redirects = 4
# http_download_retries = 10
# download_retries = 2
# download_chunk_size = "8MB"
# threads = 4
# host_concurrency = 4
# requests_per_second = 0
# profile = "auto"
"""
