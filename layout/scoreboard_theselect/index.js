// THE SELECT scoreboard, on Autona's overlay contract 1 (view from
// ../include/autona.js). Everything is inside this function: a top-level
// name could clash with globals.js or a URL parameter.
(function () {
  "use strict";

  // The artwork has score pictures for these only; other scores are text.
  var DIGIT_PICTURES = 4;
  // A name longer than its bar is scaled down; below this it is squeezed
  // sideways instead, so the letters keep a readable height.
  var MIN_SCALE = 0.62;

  var params = new URLSearchParams(window.location.search);
  if (params.get("cam") === "none") {
    document.documentElement.classList.add("cam-none");
  }

  function byId(id) {
    return document.getElementById(id);
  }

  function pop(element) {
    if (!element.animate) {
      return;
    }
    element.animate(
      [{ opacity: 0, transform: "scale(1.35)" },
       { opacity: 1, transform: "scale(1)" }],
      { duration: 380, easing: "cubic-bezier(0.2, 0.8, 0.2, 1)" });
  }

  function fade(element) {
    if (!element.animate) {
      return;
    }
    element.animate([{ opacity: 0 }, { opacity: 1 }],
                    { duration: 450, easing: "ease-out" });
  }

  // Scale a line down to the width of its box (transform only: the box
  // keeps its place in the artwork).
  function fit(line) {
    line.style.transform = "";
    var available = line.parentNode.clientWidth;
    var natural = line.scrollWidth;
    if (!natural || natural <= available) {
      return;
    }
    var scale = available / natural;
    line.style.transform =
      "scale(" + scale + ", " + Math.max(scale, MIN_SCALE) + ")";
  }

  function fitAll() {
    fit(byId("p1-line"));
    fit(byId("p2-line"));
    fit(byId("round"));
  }

  function sideName(team) {
    if (team.teamName) {
      return team.teamName;
    }
    if (team.players.length > 1) {
      return team.players
        .map(function (player) { return player.name; })
        .filter(Boolean)
        .join(" / ");
    }
    return team.name;
  }

  // The name alone: this design has no place for the sponsor (team tag).
  function drawName(side, team, changed) {
    var name = sideName(team);
    byId(side + "-name").textContent = name;
    byId(side + "-losers").hidden = !(team.losers && name);
    if (changed) {
      fade(byId(side + "-line"));
    }
  }

  function drawScore(side, artSide, score, changed) {
    var value = score === null ? 0 : score;
    var picture = byId(side + "-digit");
    var text = byId(side + "-score");
    var hasPicture =
      Number.isInteger(value) && value >= 0 && value < DIGIT_PICTURES;
    if (hasPicture) {
      picture.setAttribute(
        "src", "./img/digit_" + artSide + "_" + value + ".png");
    } else {
      text.textContent = String(value);
    }
    picture.hidden = !hasPicture;
    text.hidden = hasPicture;
    if (changed) {
      pop(hasPicture ? picture : text);
    }
  }

  function lineKey(team) {
    return sideName(team) + "\u0000" + team.losers;
  }

  Autona.onUpdate(function (view, prev) {
    var board = view.board;
    var before = prev ? prev.board : null;

    [["p1", "left"], ["p2", "right"]].forEach(function (pair) {
      var side = pair[0];
      var team = board[side];
      var old = before ? before[side] : null;
      drawName(side, team, !!old && lineKey(old) !== lineKey(team));
      drawScore(side, pair[1], team.score,
                // null draws as 0: null <-> 0 is not a change to show.
                !!old && (old.score || 0) !== (team.score || 0));
    });

    // The round alone (the phase is not drawn).
    byId("round").textContent = board.round;
    if (before && before.round !== board.round) {
      fade(byId("round"));
    }

    fitAll();
    byId("board").classList.add("ready");
  });

  // The widths change when the fonts arrive.
  if (document.fonts) {
    if (document.fonts.ready) {
      document.fonts.ready.then(fitAll);
    }
    if (document.fonts.addEventListener) {
      document.fonts.addEventListener("loadingdone", fitAll);
    }
  }
})();
