from types import SimpleNamespace

from library.torrent import torrents_dedupe


class FakeClient:
    def __init__(self, torrents):
        self.torrents = torrents
        self.deleted = []

    def torrents_info(self):
        return self.torrents

    def torrents_delete(self, delete_files=False, torrent_hashes=None):
        self.deleted.append((delete_files, list(torrent_hashes or [])))


def test_delete_duplicate_hashes_keeps_highest_progress_copy(monkeypatch):
    first = FakeClient([SimpleNamespace(hash="abc", progress=0.5)])
    second = FakeClient([SimpleNamespace(hash="abc", progress=1.0)])
    third = FakeClient([SimpleNamespace(hash="unique", progress=0.1)])
    clients = {"one:8080": first, "two:8080": second, "three:8080": third}
    monkeypatch.setattr(torrents_dedupe, "_client_for_host", lambda host, _args: clients[host])

    args = SimpleNamespace(username=None, password=None, simulate=False)
    torrents_dedupe.delete_duplicate_hashes(["one:8080", "two:8080", "three:8080"], args)

    assert first.deleted == [(True, ["abc"])]
    assert second.deleted == []
    assert third.deleted == []


def test_delete_duplicate_hashes_simulate_does_not_delete(monkeypatch):
    first = FakeClient([SimpleNamespace(hash="abc", progress=0.5)])
    second = FakeClient([SimpleNamespace(hash="abc", progress=1.0)])
    clients = {"one:8080": first, "two:8080": second}
    monkeypatch.setattr(torrents_dedupe, "_client_for_host", lambda host, _args: clients[host])

    args = SimpleNamespace(username=None, password=None, simulate=True)
    torrents_dedupe.delete_duplicate_hashes(["one:8080", "two:8080"], args)

    assert first.deleted == []
    assert second.deleted == []
