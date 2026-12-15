import sys

from library.utils import log_utils


def test_argparse_log_does_not_enable_debugger_under_pytest(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["pytest", "-v"])
    monkeypatch.setattr(log_utils, "check_stdio", lambda: (True, True))
    original_excepthook = sys.excepthook
    original_breakpointhook = sys.breakpointhook

    logger = log_utils.argparse_log()

    assert logger.name == "library"
    assert sys.excepthook is original_excepthook
    assert sys.breakpointhook is original_breakpointhook
