from library.config_cli import parse_args
from library.utils import config


def test_config_cli_parse_args(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv(config.CONFIG_ENV, raising=False)

    args = parse_args(["--path"])

    assert args.path is True
    assert args.init is False
