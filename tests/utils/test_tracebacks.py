import io

from rich.console import Console

from library.utils import tracebacks


def test_from_exception_formats_rich_traceback():
    try:
        raise ValueError("boom")
    except ValueError as exc:
        tb = tracebacks.from_exception(exc)

    output = io.StringIO()
    Console(file=output, width=120).print(tb)
    rendered = output.getvalue()
    assert "ValueError" in rendered
    assert "boom" in rendered


def _hidden_helper():
    __tracebackhide__ = True
    raise RuntimeError("hidden")


def test_strip_frames_removes_tracebackhide_frames():
    try:
        _hidden_helper()
    except RuntimeError as exc:
        stripped = tracebacks.strip_frames_from_exc(exc)
        current = exc.__traceback__
        names = []
        while current is not None:
            names.append(current.tb_frame.f_code.co_name)
            current = current.tb_next

    assert stripped is None
    assert "_hidden_helper" not in names
