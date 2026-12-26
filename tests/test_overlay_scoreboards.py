"""The 1v1 / team scoreboard overlays' game boxes, and the fade of a value.

``layout/include/globals.js`` (SetInnerHtml) and the ``common.js`` of the three
overlays with boxes run under node's ``vm`` with the shipped gsap and he and a
stand-in for the page: elements holding one ``.text``, and the boxes read out
of the HTML put into it. Who won each game is the state's
``score.{N}.game_winners`` (tests/test_actions.py); an overlay only shows it.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

LAYOUT = Path(__file__).resolve().parent.parent / "layout"
OVERLAYS = ("scoreboard_Universal", "scoreboard_simple", "scoreboard_team")

# argv: the layout folder, the overlay's folder or "", the scenario's code. It
# runs in the page and prints what it returns. `wait(ms)`; `text(selector)`:
# the HTML an element shows; `boxes()`: "12---", X where both sides show.
_HARNESS = r"""
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const [layout, overlay, scenario] = process.argv.slice(1);
const include = (name) => path.join(layout, "include", name);
const gsap = require(include("gsap.min.js")).gsap;
const nodes = {};

function parse(html) {
  return [...html.matchAll(/<div class="([^"]*)"><\/div>/g)].map((match) => {
    const classes = new Set(match[1].split(" "));
    return {classes, classList: {
      toggle: (name, on) => (on ? classes.add(name) : classes.delete(name))}};
  });
}
function $(selector) {
  const node = nodes[selector] = nodes[selector] || {text: null};
  return {
    0: node, length: 1, addClass() {}, removeClass() {},
    html: () => { node.text = {autoAlpha: 1, html: "&nbsp;", boxes: []}; },
    find() {
      const found = node.text ? [node.text] : [];
      found.addClass = found.removeClass = () => {};
      found.html = (html) => {
        if (html === undefined) return node.text.html;
        node.text.html = html;
        node.text.boxes = parse(html);
      };
      return found;
    },
  };
}
const allBoxes = () => Object.values(nodes).flatMap((n) => n.text ? n.text.boxes : []);
const document = new EventTarget();
document.fonts = {ready: Promise.resolve()};
document.querySelector = (selector) => allBoxes().find((box) =>
  selector.split(".").filter(Boolean).every((name) => box.classes.has(name))) || null;
const sandbox = {
  console, setTimeout, clearTimeout, setInterval, clearInterval,
  URLSearchParams, EventTarget, Event, CustomEvent, document, gsap, $,
  he: require(include("he.js")),
  location: {search: "", protocol: "http:", host: "h", pathname: "/layout/x/index.html"},
  ResizeObserver: class { observe() {} },
  wait: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
  text: (selector) => nodes[selector].text.html,
  boxes: () => {
    let shown = "";
    for (let i = 1; document.querySelector(`.game${i}.neither_won`); i += 1) {
      const won = [1, 2].filter((side) =>
        document.querySelector(`.game${i}.p${side}_won`).classes.has("unhidden"));
      shown += won.length > 1 ? "X" : String(won[0] || "-");
    }
    return shown;
  },
};
sandbox.window = sandbox;
sandbox.scoreboardNumber = 1;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(include("globals.js"), "utf8"), sandbox);
if (overlay) {
  vm.runInContext(
    fs.readFileSync(path.join(layout, overlay, "common.js"), "utf8"), sandbox);
}
sandbox.FitText = () => {};
vm.runInContext(`(async () => {${scenario}})()`, sandbox).then((result) => {
  process.stdout.write(JSON.stringify(result), () => process.exit(0));
}, (error) => { console.error(error); process.exit(1); });
"""


def _run(scenario, overlay=""):
    result = subprocess.run(
        [NODE, "-e", _HARNESS, str(LAYOUT), overlay, scenario],
        capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_value_that_goes_back_during_the_fade_stays():
    assert _run("""
        const el = $(".name"), set = (html) => SetInnerHtml(el, html, {fadeTime: 0.1});
        await set("A"); await wait(20);
        set("B"); await wait(30);
        set("A"); await wait(300);
        const back = text(".name");
        set("B"); set("A"); await wait(300);
        return [back, text(".name")];
    """) == ["A", "A"]


def test_a_value_whose_fade_was_killed_can_be_set_again():
    # No stagger: gsap does not kill a staggered `overwrite: true` tween.
    assert _run("""
        const el = $(".name"), set = (html) => SetInnerHtml(
            el, html, {fadeTime: 0.1, anim_out: {stagger: 0}});
        await set("A"); await wait(20);
        set("B"); await wait(30);
        gsap.killTweensOf(el.find(".text")); await wait(150);
        const killed = text(".name");
        set("B"); await wait(300);
        return [killed, text(".name")];
    """) == ["A", "B"]


@pytest.mark.parametrize("overlay", OVERLAYS)
def test_the_boxes_show_the_games_won_whatever_the_best_of_did(overlay):
    """As index.js's Update runs them: the best of taken away and given back,
    also within the fade, a game won meanwhile, a shorter set, a swap."""
    assert _run("""
        gsap.globalTimeline.timeScale(5);
        const board = {best_of: 5, game_winners: [1, 2, 1]};
        data = {score: {1: board}};
        let saved = 0;
        const update = async (change, ms = 400) => {
            Object.assign(board, change);
            saved = createGameBoxes(saved);
            colorInBoxes();
            await wait(ms);
            return boxes();
        };
        const shown = [await update({}), await update({best_of: 0})];
        await update({game_winners: [1, 2, 1, 2]});
        shown.push(await update({best_of: 5}));
        await update({best_of: 0}, 30);
        shown.push(await update({best_of: 5}));
        shown.push(await update({best_of: 3}));
        shown.push(await update({game_winners: [2, 1, 2, 1]}));
        shown.push(await update({game_winners: []}));
        return shown;
    """, overlay) == ["121--", "", "1212-", "1212-", "121", "212", "---"]
