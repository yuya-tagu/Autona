/* What a design runs under in the app's preview, and only there.
 *
 * The preview listener adds this file, first in the page, to every page it
 * serves into a frame (src/core/PreviewGuard.py). OBS, a browser that opens
 * the layout and the off-screen renderer never load it: what goes on air is
 * the layout as its author wrote it. Nothing to add to a layout by hand.
 *
 * - It tells the page around the frame that the layout still runs:
 *   {type: "autona:alive", leaving: false} now and every second, and
 *   leaving: true as this document goes (the next one may not have this
 *   file). A layout whose script never ends stops saying so, and the app
 *   (web/src/CommentaryPage/DesignPane.tsx) takes its frame out.
 * - requestAnimationFrame runs about 30 times a second instead of at the
 *   screen's rate: half the drawing of a canvas or GSAP animation, for a
 *   picture shown at a third of its size. CSS animations are the browser's
 *   own and keep their rate.
 */
(() => {
  "use strict";
  if (window.parent === window) return;

  const ALIVE_MS = 1000;
  const say = (leaving) =>
    window.parent.postMessage({ type: "autona:alive", leaving }, "*");
  say(false);
  window.setInterval(() => say(false), ALIVE_MS);
  window.addEventListener("pagehide", () => say(true));

  const FRAME_MS = 1000 / 30;
  // Up to this much early is on time: the browser's frames do not fall
  // exactly on ours.
  const EARLY_MS = 4;
  const nativeRequest = window.requestAnimationFrame.bind(window);
  let waiting = new Map();
  let running = new Map();
  let handles = 0;
  let armed = false;
  // The last frame drawn: its own time, and when it ran (some of a frame
  // later).
  let last = -Infinity;
  let ran = -Infinity;

  const run = (now) => {
    if (now - last < FRAME_MS - EARLY_MS) {
      nativeRequest(run);
      return;
    }
    armed = false;
    last = now;
    ran = performance.now();
    running = waiting;
    waiting = new Map();
    // One cancelled by another of the same frame is deleted from the map
    // meanwhile, and so not reached.
    for (const callback of running.values()) {
      try {
        callback(now);
      } catch (error) {
        // Uncaught, as from the browser's own: the others still run.
        setTimeout(() => {
          throw error;
        }, 0);
      }
    }
  };

  window.requestAnimationFrame = (callback) => {
    if (typeof callback !== "function") {
      throw new TypeError("requestAnimationFrame: not a function");
    }
    handles += 1;
    waiting.set(handles, callback);
    if (!armed) {
      armed = true;
      // The frames in between are not asked for at all.
      const wait = ran + FRAME_MS - EARLY_MS - performance.now();
      if (wait > 0) {
        setTimeout(() => nativeRequest(run), wait);
      } else {
        nativeRequest(run);
      }
    }
    return handles;
  };
  window.cancelAnimationFrame = (handle) => {
    waiting.delete(handle);
    running.delete(handle);
  };
})();
