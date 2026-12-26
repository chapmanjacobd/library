import argparse
from pathlib import Path

import pytest

from library.__main__ import library as lb
from library.utils import argparse_utils, config


def _parser():
    parser = argparse_utils.ArgumentParser()
    parser.add_argument("--request-delay", type=float, default=0.2)
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--enabled", action=argparse.BooleanOptionalAction, default=False)
    parser.add_argument("--tags", nargs="+", default=[])
    parser.add_argument("path", nargs="?")
    return parser


def test_config_defaults_apply_and_cli_overrides(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "config.toml"
    cfg.write_text('request_delay = 1.5\nthreads = 7\nenabled = true\ntags = ["a", "b"]\n', encoding="utf-8")
    monkeypatch.setenv(config.CONFIG_ENV, str(cfg))

    args = _parser().parse_args(["--threads", "3"])

    assert args.request_delay == 1.5
    assert args.threads == 3
    assert args.enabled is True
    assert args.tags == ["a", "b"]


def test_explicit_config_option_and_no_config(tmp_path, monkeypatch):
    cfg = tmp_path / "other.toml"
    cfg.write_text("threads = 9\n", encoding="utf-8")
    monkeypatch.setenv(config.CONFIG_ENV, str(tmp_path / "missing.toml"))

    assert _parser().parse_args(["--config", str(cfg)]).threads == 9
    assert _parser().parse_args(["--config", str(cfg), "--no-config"]).threads == 1


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("threads = ", "Invalid TOML"),
        ('threads = "many"', "must be a number"),
        ("enabled = 1", "must be a boolean"),
        ("tags = 5", "must be a list"),
    ],
)
def test_invalid_config_reports_parser_error(tmp_path, monkeypatch, capsys, content, message):
    cfg = tmp_path / "bad.toml"
    cfg.write_text(content, encoding="utf-8")
    monkeypatch.setenv(config.CONFIG_ENV, str(cfg))

    with pytest.raises(SystemExit):
        _parser().parse_args([])

    assert message in capsys.readouterr().err


def test_unknown_config_keys_and_unrelated_options_are_ignored(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text("unrelated_command_option = true\nthreads = 2\n", encoding="utf-8")
    monkeypatch.setenv(config.CONFIG_ENV, str(cfg))

    args = _parser().parse_args([])

    assert args.threads == 2
    assert not hasattr(args, "unrelated_command_option")


def test_config_command_init_and_path(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv(config.CONFIG_ENV, raising=False)

    lb(["config", "--path"])
    expected = tmp_path / "library" / "config.toml"
    assert capsys.readouterr().out.strip() == str(expected)

    lb(["config", "--init"])
    assert expected.exists()
    assert "request_delay" in expected.read_text(encoding="utf-8")

    with pytest.raises(SystemExit):
        lb(["config", "--init"])

    lb(["config", "--init", "--force"])
    assert expected.exists()
