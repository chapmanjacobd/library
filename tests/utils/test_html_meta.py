from types import SimpleNamespace

import pytest

from library.utils import html_meta, media_props, web


HTML = """
<html>
  <head>
    <title>Fallback</title>
    <meta property="og:title" content="OG Title">
    <meta property="og:image" content="https://example.com/cover.jpg">
    <meta property="article:published_time" content="2024-03-05T12:30:00Z">
    <script type="application/ld+json">
      {"@type": "NewsArticle", "headline": "LD Headline", "datePublished": "2024-03-04T08:00:00Z"}
    </script>
    <script id="__NEXT_DATA__" type="application/json">{"props": {"pageProps": {"id": 7}}}</script>
    <script id="__NUXT_DATA__" type="application/json">[{"title": 1}, "Nuxt Title"]</script>
  </head>
  <body>2025-01-02</body>
</html>
"""


def test_extract_open_graph_and_json_ld():
    props = html_meta.extract_open_graph(HTML)
    assert props == {
        "title": "OG Title",
        "image": "https://example.com/cover.jpg",
    }

    objects = html_meta.extract_json_ld(HTML)
    assert len(objects) == 1
    obj = html_meta.find_json_ld(objects, type_name="NewsArticle", keys=("headline",))
    assert obj["headline"] == "LD Headline"
    assert html_meta.json_ld_values(objects, "datePublished") == ["2024-03-04T08:00:00Z"]


def test_extract_open_graph_falls_back_to_title_tag_or_h1():
    assert html_meta.extract_open_graph("<html><title>Plain</title></html>") == {"title": "Plain"}
    assert html_meta.extract_open_graph("<html><body><h1>Heading</h1></body></html>") == {"title": "Heading"}


def test_extract_dates_orders_meta_before_json_ld():
    dates = html_meta.extract_dates(HTML)
    assert dates[0] == "2024-03-05T12:30:00Z"
    assert "2024-03-04T08:00:00Z" in dates


def test_extract_next_data_and_nuxt_data():
    assert html_meta.extract_next_data(HTML) == {"props": {"pageProps": {"id": 7}}}
    assert html_meta.extract_nuxt_data(HTML) == [{"title": 1}, "Nuxt Title"]


def test_extract_next_flight():
    script = (
        "<script>self.__next_f.push([1,\"0:{\\\"a\\\":1}\\n1:{\\\"b\\\":2}\\n\"])</script>"
    )
    flight = html_meta.extract_next_flight(script)
    assert flight == {"0": {"a": 1}, "1": {"b": 2}}


def test_extract_nuxt_window_assignment():
    script = '<script>window.__NUXT__={"data":[1,2]};</script>'
    assert html_meta.extract_nuxt_data(script) == {"data": [1, 2]}


def test_web_find_date_prefers_structured_metadata():
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(HTML, "lxml")
    date = web.find_date(soup)
    assert date.year == 2024
    assert date.month == 3
    assert date.day == 5


def test_web_get_title_uses_og_when_title_missing(monkeypatch):
    html = '<html><head><meta property="og:title" content="Structured Title"></head><body></body></html>'

    class Response:
        headers = {"Content-Type": "text/html"}
        text = html

    current = SimpleNamespace(get=lambda _url: Response())
    monkeypatch.setattr(web, "requests_session", lambda: current)
    monkeypatch.setattr(web, "request_delay", lambda _args: None)
    monkeypatch.setattr(web, "session", None)

    title = web.get_title(SimpleNamespace(selenium=False, request_delay=None), "https://example.com/x")

    assert title == "Structured Title"


@pytest.mark.parametrize(
    ("value", "width", "height"),
    [
        ("1080p", 1920, 1080),
        ("1920x1080", 1920, 1080),
        ("640,480", 640, 480),
        ("4k", 3840, 2160),
        (720, 1280, 720),
    ],
)
def test_resolution_parse(value, width, height):
    resolution = media_props.Resolution.parse(value)
    assert (resolution.width, resolution.height) == (width, height)


def test_resolution_name_and_aspect_ratio():
    resolution = media_props.Resolution(3840, 2160)
    assert resolution.name == "4K"
    assert str(resolution.aspect_ratio) == "16/9"
    with pytest.raises(ValueError):
        media_props.Resolution.parse("not a size")


def test_codecs_parse_and_pretty_name():
    codecs = media_props.Codecs.parse("avc1.640028,mp4a.40.2")
    assert codecs.video == "avc1.640028"
    assert codecs.audio == "mp4a.40.2"
    assert media_props.Codecs.pretty_name("hvc1.1.6.L93.B0") == "hevc"

    hdr = media_props.Codecs.parse("av01.0.04M.10")
    assert hdr.video == "av01.0.04M.10"
    assert hdr.hdr == "HDR10"


def test_guess_extension_from_content_type():
    assert media_props.guess_extension("image/jpeg") == "jpg"
    assert media_props.guess_extension("image/jpg") == "jpg"
    assert media_props.guess_extension("text/html; charset=utf-8") == "html"
    assert media_props.guess_extension(None) == ""
