from library.__main__ import library as lb
from library.utils import config


def test_report_prints_environment_and_config(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv(config.CONFIG_ENV, raising=False)

    lb(["report"])

    output = capsys.readouterr().out
    assert "library" in output
    assert "python" in output
    assert "sqlite" in output
    assert str(tmp_path / "library" / "config.toml") in output
