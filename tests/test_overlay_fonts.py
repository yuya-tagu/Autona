"""The fonts of the shipped overlays (layout/).

A stylesheet from the internet holds back an overlay's first paint until it
answers, so an overlay takes LINE Seed JP from Autona's own files
(layout/include/line_seed_jp.css). That file has weight 700 only: a page that
uses 800 stays on Google Fonts, and is named here.
"""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STYLESHEET = ROOT / "layout" / "include" / "line_seed_jp.css"
# Weight 800 (their index.css), which is not among Autona's files.
FROM_GOOGLE = {
    "layout/scoreboard_Universal/index.html",
    "layout/scoreboard_simple/index.html",
    "layout/scoreboard_team/index.html",
}


def _tracked(*patterns):
    # What git has is what a release ships (scripts/gen_release.ps1).
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", *patterns], cwd=ROOT,
        capture_output=True, check=True, encoding="utf-8").stdout
    return [name for name in listed.split("\0") if name]


def _pages_with(text):
    return {name for name in _tracked("layout/*.html")
            if text in (ROOT / name).read_text(encoding="utf-8")}


def test_only_the_pages_that_need_weight_800_ask_google_fonts():
    assert _pages_with("fonts.googleapis.com") == FROM_GOOGLE


def test_the_bundled_stylesheet_and_its_font_ship():
    sources = re.findall(r'url\("([^"]+)"\)',
                         STYLESHEET.read_text(encoding="utf-8"))
    assert len(sources) == 1
    font = (STYLESHEET.parent / sources[0]).resolve()
    names = [path.relative_to(ROOT).as_posix() for path in (STYLESHEET, font)]
    assert sorted(_tracked(*names)) == sorted(names)


def test_a_page_on_the_bundled_font_uses_no_heavier_weight():
    pages = _pages_with("../include/line_seed_jp.css")
    assert pages
    for page in pages:
        folder = (ROOT / page).parent
        for path in (ROOT / page, *folder.glob("*.css"), *folder.glob("*.js")):
            heavier = re.findall(
                r"font-?weight[\"']?\s*[:=]\s*[\"']?(?:[89]\d\d|bolder)",
                path.read_text(encoding="utf-8"), re.IGNORECASE)
            assert not heavier, path
