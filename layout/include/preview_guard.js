/* What a design runs under in the app's preview, and only there.
 *
 * The preview listener adds this file, first in the page, to every page it
 * serves into a frame (src/core/PreviewGuard.py). OBS, a browser that opens
 * the layout and the off-screen renderer never load it: what goes on air is
 * the layout as its author wrote it. Nothing to add to a layout by hand.
 *
 * It tells the page around the frame that the layout still runs:
 * {type: "autona:alive", leaving: false} now and every second, and
 * leaving: true as this document goes (the next one may not have this file).
 * A layout whose script never ends stops saying so, and the app
 * (web/src/CommentaryPage/DesignPane.tsx) takes its frame out.
 *
 * It changes nothing of how the layout draws: a preview that ran its
 * animations slower than OBS would show the author another layout.
 */
(() => {
  "use strict";
  if (window.parent === window) return;

  const ALIVE_MS = 1000;
  const say = (leaving) =>
    window.parent.postMessage({ type: "autona:alive", leaving }, "*");
  say(false);
  const timer = window.setInterval(() => say(false), ALIVE_MS);
  window.addEventListener("pagehide", () => say(true));

  // A layout may clear every timer there is (ids 1 to n): not this one, or it
  // would be taken for one that hangs.
  for (const name of ["clearInterval", "clearTimeout"]) {
    const clear = window[name].bind(window);
    window[name] = (id) => {
      if (Number(id) !== timer) clear(id);
    };
  }
})();
