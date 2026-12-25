"""The fonts of the shipped overlays (layout/).

A stylesheet from the internet holds back an overlay's first paint until it
answers, so the overlays take LINE Seed JP from Autona's own files
(layout/include/line_seed_jp.css: weights 700 and 800).
"""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STYLESHEET = ROOT / "layout" / "include" / "line_seed_jp.css"
# Without the link a page falls back to another font, and nothing says so.
PAGES = {
    "layout/h2h_record/index.html",
    "layout/last_sets/player1.html",
    "layout/last_sets/player2.html",
    "layout/recent_sets/index.html",
    "layout/scoreboard_Universal/index.html",
    "layout/scoreboard_crewbattle/index.html",
    "layout/scoreboard_simple/index.html",
    "layout/scoreboard_team/index.html",
    "layout/scoreboard_topleft/index.html",
    "layout/scoreboard_topleft/index_portraits.html",
    "layout/tournament_history/player1.html",
    "layout/tournament_history/player2.html",
    "layout/upset_factor/index.html",
    "layout/winner_popup/index.html",
}


def _tracked(*patterns):
    # What git has is what a release ships (scripts/gen_release.ps1).
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", *patterns], cwd=ROOT,
        capture_output=True, check=True, encoding="utf-8").stdout
    return [name for name in listed.split("\0") if name]


def _files_with(pattern, *files):
    return {name for name in _tracked(*files)
            if re.search(pattern, (ROOT / name).read_text(encoding="utf-8"))}


def test_no_page_or_stylesheet_asks_google_fonts():
    assert _files_with(r"fonts\.(googleapis|gstatic)\.com",
                       "layout/*.html", "layout/*.css") == set()


def test_the_pages_link_the_bundled_stylesheet():
    link = r'<link rel="stylesheet" href="\.\./include/line_seed_jp\.css" />'
    assert _files_with(link, "layout/*.html") == PAGES


def test_the_bundled_stylesheet_and_its_fonts_ship():
    faces = re.findall(
        r'font-weight: (\d+);.*?url\("([^"]+)"\)',
        STYLESHEET.read_text(encoding="utf-8"), re.DOTALL)
    assert [(weight, Path(source).name) for weight, source in faces] == [
        ("700", "LINESeedJP-Bold.ttf"), ("800", "LINESeedJP-ExtraBold.ttf")]
    files = [STYLESHEET, *((STYLESHEET.parent / source).resolve()
                           for _, source in faces)]
    names = [path.relative_to(ROOT).as_posix() for path in files]
    assert sorted(_tracked(*names)) == sorted(names)
