"""Rich traceback helpers for CLI error reporting."""

from __future__ import annotations

from typing import Any


def install_exception_hook(*, show_locals: bool = False) -> None:
    from rich.traceback import install

    install(width=None, word_wrap=True, max_frames=30, show_locals=show_locals)


def from_exception(exc: BaseException, *, chain_traceback: bool = False):
    from rich.traceback import Traceback

    return Traceback.from_exception(
        type(exc),
        exc,
        exc.__traceback__ if chain_traceback else None,
    )


def strip_frames(tb: Any) -> Any:
    if tb is None:
        return None
    for namespace in (tb.tb_frame.f_locals, tb.tb_frame.f_globals):
        if namespace.get("__tracebackhide__"):
            return strip_frames(tb.tb_next)
    tb.tb_next = strip_frames(tb.tb_next)
    return tb


def strip_frames_from_exc(exc: BaseException | None) -> None:
    if exc is None:
        return
    exc.__traceback__ = strip_frames(exc.__traceback__)
    strip_frames_from_exc(exc.__cause__)
    strip_frames_from_exc(exc.__context__)
