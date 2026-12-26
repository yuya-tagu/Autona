"""The script of the design previews (core/PreviewGuard): where it goes in a
page, and which requests are for a framed one. What the server sends is
tests/test_web_access.py's, what it does in a browser
web/e2e/preview-guard.spec.ts's."""
import re
from pathlib import Path

import pytest

from src.core import PreviewGuard

ROOT = Path(__file__).resolve().parents[1]
TAG = b'<script src="/layout/include/preview_guard.js"></script>'


@pytest.mark.parametrize("page, expected", [
    (b"<!doctype html><html><head><title>x</title></head>",
     b"<!doctype html><html><head>" + TAG + b"<title>x</title></head>"),
    (b"<HTML>\n<HEAD lang='ja'>\n<script src=a.js></script>",
     b"<HTML>\n<HEAD lang='ja'>" + TAG + b"\n<script src=a.js></script>"),
    # Not the head: a comment's, and <header>.
    (b"<!doctype html><!-- <head> --><head><header>",
     b"<!doctype html><!-- <head> --><head>" + TAG + b"<header>"),
    # No head: after the doctype, which must stay first.
    (b"\xef\xbb\xbf<!doctype html>\n<html lang=ja>\n<body><header>",
     b"\xef\xbb\xbf<!doctype html>\n<html lang=ja>\n" + TAG
     + b"<body><header>"),
    (b"<script>1</script>", TAG + b"<script>1</script>"),
    # Not the page's head either: a string of its script.
    (b"<!doctype html><script>w('<html><head>')</script>",
     b"<!doctype html>" + TAG + b"<script>w('<html><head>')</script>"),
    (b"", TAG),
])
def test_the_script_is_the_first_of_the_page(page, expected):
    assert PreviewGuard.Add(page) == expected


def test_a_utf16_page_is_left_alone():
    page = "<!doctype html><head></head>".encode("utf-16")
    assert PreviewGuard.Add(page) == page


@pytest.mark.parametrize("filename, dest, wanted", [
    ("layout/x/index.html", "iframe", True),
    ("layout/x/INDEX.HTM", "frame", True),
    ("layout/x/index.html", None, False),      # no Sec-Fetch-*: plain http
    ("layout/x/index.html", "document", False),    # the off-screen renderer
    ("layout/x/index.js", "script", False),
])
def test_only_a_framed_page_is_given_it(filename, dest, wanted):
    assert PreviewGuard.Wanted(filename, dest) is wanted


def test_every_shipped_page_gets_it_before_its_own_scripts():
    pages = [page for page in (ROOT / "layout").rglob("*.html")
             if page.relative_to(ROOT / "layout").parts[0] != "custom"]
    assert pages
    assert (ROOT / PreviewGuard.SCRIPT_PATH).is_file()
    for page in pages:
        sent = PreviewGuard.Add(page.read_bytes())
        first = re.search(rb"<script[^>]*>", sent).group(0)
        assert first == TAG[:TAG.index(b">") + 1], page
