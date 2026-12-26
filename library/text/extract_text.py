from pathlib import Path

from bs4 import BeautifulSoup, element

from library import usage
from library.database.add import fs_add_metadata
from library.data.http_errors import HTTPStatus
from library.utils import arggroups, argparse_utils, devices, iterables, printing, shell_utils, strings, web
from library.utils.log_utils import log


def parse_args():
    parser = argparse_utils.ArgumentParser(usage=usage.extract_text)
    arggroups.requests(parser)
    parser.add_argument("--local-html", action="store_true", help="Treat paths as Local HTML files")
    arggroups.selenium(parser)
    parser.add_argument(
        "--filter-links",
        action="store_true",
        help="Exclude text found inside anchor elements",
    )

    parser.add_argument("--download", "--save", "--write", action="store_true")

    parser.add_argument(
        "--selectors",
        "--select",
        default=[],
        action=argparse_utils.ArgparseList,
        help='CSS selectors to search for (e.g., ".album-artist, .album-title, div.info > span").',
    )
    parser.add_argument(
        "--separator",
        "--sep",
        default="\t",
        help="The string used to separate the extracted elements on the output line",
    )

    arggroups.debug(parser)
    arggroups.paths_or_stdin(parser)
    args = parser.parse_intermixed_args()
    arggroups.args_post(args, parser)

    web.requests_session(args)  # prepare requests session
    arggroups.selenium_post(args)

    return args


def select_all(args, html_content):
    soup = BeautifulSoup(html_content, "lxml")

    for item in soup.find_all():
        if item.name == "meta":
            continue

        for descendant in item.descendants:
            if isinstance(descendant, element.NavigableString):
                parent = descendant.find_parent()
                parent_name = parent.name if parent else None

                if parent_name == "a":
                    if not args.filter_links:
                        yield strings.un_paragraph(descendant.get_text(strip=True))
                else:
                    yield strings.un_paragraph(descendant.get_text(strip=True))


def select_grouped_info(args, html_content):
    soup = BeautifulSoup(html_content, "lxml")

    all_target_elements = []
    for selector in args.selectors:
        all_target_elements.extend(soup.select(selector))

    grouped_by_parent = {}
    for target_element in all_target_elements:
        parent = target_element.parent
        if parent:
            grouped_by_parent.setdefault(parent, []).append(target_element)

    for elements in grouped_by_parent.values():
        texts = [e.get_text(strip=True) for e in elements]
        yield args.separator.join(texts)


def _get_local_book_text(url):
    text = fs_add_metadata.munge_book_tags_fast(url)
    if text:
        tags = text.get("tags")
        if tags:
            yield tags.replace(";", "\n")


def _select_text(args, select_fn, url):
    if args.selenium:
        web.selenium_get_page(args, url)

        if args.manual:
            while devices.confirm("Extract HTML from browser?"):
                markup = web.selenium_extract_html(args.driver)
                yield from select_fn(args, markup)
        else:
            for markup in web.infinite_scroll(args.driver):
                yield from select_fn(args, markup)
        return

    if args.local_html:
        markup = Path(url).read_text(encoding="utf-8")
    else:
        try:
            try:
                response = web.session.get(url, timeout=120)
            finally:
                web.request_delay(args)
        except Exception:
            log.exception("Could not get a valid response from the server")
            return
        if response.status_code == HTTPStatus.NOT_FOUND:
            log.warning("404 Not Found Error: %s", url)
            return
        response.raise_for_status()
        markup = response.content

    yield from select_fn(args, markup)


def get_text(args, url):
    if not args.local_html and not url.startswith("http") and Path(url).is_file():
        yield from _get_local_book_text(url)
        return None

    select_fn = select_grouped_info if args.selectors else select_all
    yield from _select_text(args, select_fn, url)


def extract_text() -> None:
    args = parse_args()

    if args.selenium:
        web.load_selenium(args)
    try:
        for url in shell_utils.gen_paths(args):
            output_lines = []
            for s in iterables.return_unique(get_text)(args, url):
                if s is None:
                    break

                if args.download:
                    output_lines.append(s)
                else:
                    printing.pipe_print(s)

            if args.download:
                save_path = web.url_to_local_path(url)
                Path(save_path).parent.mkdir(exist_ok=True, parents=True)
                with open(save_path, "w", encoding="utf-8") as f:
                    f.writelines(s + "\n" for s in output_lines)
    finally:
        if args.selenium:
            web.quit_selenium(args)
