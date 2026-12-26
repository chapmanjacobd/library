import pathlib
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from library.utils import web


class FakeResponse:
    def __init__(self, chunks, headers=None, status_code=200, on_chunk=None):
        self._chunks = chunks
        self.headers = headers or {}
        self.status_code = status_code
        self._on_chunk = on_chunk
        self.closed = False
        self.iterated = False

    def iter_content(self, chunk_size=1):
        del chunk_size
        self.iterated = True
        for chunk in self._chunks:
            if self._on_chunk:
                self._on_chunk()
            yield chunk

    def close(self):
        self.closed = True


def _args(tmp_path, **overrides):
    args = SimpleNamespace(
        allow_insecure=False,
        download_chunk_size=1024,
        http_download_retries=0,
        prefix=str(tmp_path),
        ignore_size=False,
        request_delay=None,
        request_delay_max=None,
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def _install_session(monkeypatch, *responses):
    session = Mock()
    if len(responses) == 1:
        session.get.return_value = responses[0]
    else:
        session.get.side_effect = list(responses)
    monkeypatch.setattr(web, "session", session)
    return session


def test_download_url_writes_to_part_file_then_renames(tmp_path, monkeypatch):
    final_path = tmp_path / "example.com" / "file.txt"
    part_path = pathlib.Path(str(final_path) + ".part")
    seen = []

    def on_chunk():
        seen.append((part_path.exists(), final_path.exists()))

    response = FakeResponse([b"hello ", b"world"], {"Content-Length": "11"}, on_chunk=on_chunk)
    _install_session(monkeypatch, response)

    result = web.download_url(_args(tmp_path), "https://example.com/file.txt")

    assert result == str(final_path)
    assert final_path.read_bytes() == b"hello world"
    assert not part_path.exists()
    assert seen
    assert all(part_exists and not final_exists for part_exists, final_exists in seen)
    assert response.closed


def test_download_url_skips_existing_final_file_even_without_remote_size(tmp_path, monkeypatch):
    final_path = tmp_path / "example.com" / "file.txt"
    final_path.parent.mkdir(parents=True)
    final_path.write_bytes(b"already here")
    response = FakeResponse([b"new body"], {})
    session = _install_session(monkeypatch, response)

    result = web.download_url(_args(tmp_path), "https://example.com/file.txt")

    assert result == str(final_path)
    assert final_path.read_bytes() == b"already here"
    assert not response.iterated
    assert session.get.call_count == 1


def test_download_url_resumes_existing_non_part_file(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "SMALL_DOWNLOAD_LIMIT", 4)
    final_path = tmp_path / "example.com" / "file.txt"
    final_path.parent.mkdir(parents=True)
    final_path.write_bytes(b"hello")

    initial = FakeResponse([], {"Content-Length": "11"})
    resumed = FakeResponse([b" world"], {"Content-Length": "6"}, status_code=206)
    session = _install_session(monkeypatch, initial, resumed)

    result = web.download_url(_args(tmp_path), "https://example.com/file.txt")

    assert result == str(final_path)
    assert final_path.read_bytes() == b"hello world"
    assert initial.closed
    assert session.get.call_count == 2
    assert session.get.call_args_list[1].kwargs["headers"] == {"Range": "bytes=5-"}
    assert not pathlib.Path(str(final_path) + ".part").exists()


def test_download_url_retries_incomplete_download_from_part(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "SMALL_DOWNLOAD_LIMIT", 4)
    monkeypatch.setattr(web.time, "sleep", lambda _seconds: None)
    final_path = tmp_path / "example.com" / "file.txt"

    first = FakeResponse([b"hello"], {"Content-Length": "11"})
    retry_initial = FakeResponse([], {"Content-Length": "11"})
    resumed = FakeResponse([b" world"], {"Content-Length": "6"}, status_code=206)
    session = _install_session(monkeypatch, first, retry_initial, resumed)

    result = web.download_url(_args(tmp_path, http_download_retries=2), "https://example.com/file.txt")

    assert result == str(final_path)
    assert final_path.read_bytes() == b"hello world"
    assert session.get.call_count == 3
    assert session.get.call_args_list[2].kwargs["headers"] == {"Range": "bytes=5-"}


def test_download_url_checks_free_space_before_writing(tmp_path, monkeypatch):
    class Usage:
        total = 1000
        used = 990
        free = 5

    monkeypatch.setattr(web.shutil, "disk_usage", lambda _path: Usage())
    response = FakeResponse([b"1234567890"], {"Content-Length": "10"})
    _install_session(monkeypatch, response)

    with pytest.raises(RuntimeError, match="Not enough free space"):
        web.download_url(_args(tmp_path), "https://example.com/file.txt")

    assert not (tmp_path / "example.com" / "file.txt").exists()


def test_download_url_restarts_when_server_ignores_range(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "SMALL_DOWNLOAD_LIMIT", 4)
    final_path = tmp_path / "example.com" / "file.txt"
    final_path.parent.mkdir(parents=True)
    final_path.write_bytes(b"hello")

    initial = FakeResponse([], {"Content-Length": "11"})
    range_ignored = FakeResponse([b"hello world"], {"Content-Length": "11"}, status_code=200)
    full = FakeResponse([b"hello world"], {"Content-Length": "11"}, status_code=200)
    session = _install_session(monkeypatch, initial, range_ignored, full)

    result = web.download_url(_args(tmp_path), "https://example.com/file.txt")

    assert result == str(final_path)
    assert final_path.read_bytes() == b"hello world"
    assert session.get.call_count == 3
