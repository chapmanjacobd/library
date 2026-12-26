import aiohttp

from library.__main__ import library as lb
from tests.utils import connect_db_args


def test_lb_hn_add(temp_db, monkeypatch):
    class FakeResponse:
        def __init__(self, data):
            self.data = data

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc_value, traceback):
            return None

        async def json(self):
            return self.data

    def fake_get(_session, url):
        hn_id = int(url.rsplit("/", 1)[-1].removesuffix(".json"))
        return FakeResponse(
            {
                "id": hn_id,
                "type": "story",
                "title": f"Story {hn_id}",
                "by": "test",
                "time": 0,
                "url": f"https://example.com/{hn_id}",
            }
        )

    monkeypatch.setattr(aiohttp.ClientSession, "get", fake_get)

    db1 = temp_db()
    lb(["hn-add", db1, "--oldest", "--max-id=5"])

    args = connect_db_args(db1)
    assert args.db.pop("SELECT COUNT(*) FROM hn_story") == 3
