"""The script a design's preview runs under (layout/include/preview_guard.js),
added to the pages the preview listener serves into a frame.

The files on disk stay as their authors wrote them, and so does what OBS and
the off-screen renderer load: only a framed page of the preview listener gets
the script, first in the page, before any of the layout's own.
"""
import re

from .WebAccess import FRAME_DESTINATIONS

SCRIPT_PATH = "layout/include/preview_guard.js"
_TAG = f'<script src="/{SCRIPT_PATH}"></script>'.encode("ascii")

_PAGE_EXTENSIONS = (".html", ".htm")
# Comments first, so that a tag inside one is not taken for the page's.
_COMMENT_OR_HEAD = re.compile(rb"<!--.*?-->|(<head(?:\s[^>]*)?>)",
                              re.IGNORECASE | re.DOTALL)
# What may stand before the first element: the script goes after it, or the
# page would lose its doctype (quirks mode, not what OBS draws).
_PROLOGUE = re.compile(
    rb"(?:\xef\xbb\xbf)?(?:\s+|<!--.*?-->|<!doctype[^>]*>|<html(?:\s[^>]*)?>)*",
    re.IGNORECASE | re.DOTALL)
_UTF16_MARKS = (b"\xff\xfe", b"\xfe\xff")


def Wanted(filename, fetchDest) -> bool:
    """Whether a request to the preview listener is for a framed page:
    ``filename`` a page, ``fetchDest`` (Sec-Fetch-Dest) a frame. A browser on
    another computer sends none over plain http: its previews go without the
    script, as before."""
    return (filename.lower().endswith(_PAGE_EXTENSIONS)
            and isinstance(fetchDest, str)
            and fetchDest.strip().lower() in FRAME_DESTINATIONS)


def Add(page: bytes) -> bytes:
    """``page`` (HTML) with the script as the first of its head. Unchanged
    when it is UTF-16, which the tag's bytes are not."""
    if page.startswith(_UTF16_MARKS):
        return page
    at = next((match.end() for match in _COMMENT_OR_HEAD.finditer(page)
               if match.group(1)), None)
    if at is None:
        at = _PROLOGUE.match(page).end()
    return page[:at] + _TAG + page[at:]
