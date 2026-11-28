"""What only the desktop's windows answer, without a board in between
(ADR-005 S4y).

The web layer's three shell operations -- the set selection, the legacy
thumbnail and the off-screen image renderer (AutonaWebOperations.
openSetSelection / renderThumbnail / startImageRender, ADR-005 S3e-9 / S4o)
-- were the scoreboard dock's (AutonaScoreboardManager), and the first two
went through a board's widget: its signal opened its own set window, its
GenerateThumbnail drew. They moved here in ADR-005 S4y, so the dock and its
boards could go (S4ac-3) and leave them working. bootstrap_gui() builds the
one instance and registers them; the headless shell has none (503).

Also here:

- **a board's set selection asked for from outside the SCORE page**: the
  load_set hotkey (AutonaHotkeys, the active board's) and the legacy
  open-set route open the SCORE page's set selection dialog (ADR-005
  S4ab-2): the main window is brought to the front on SCORE (Window.
  OpenPanel) and its shared view asked to (AutonaWebPanelHost.
  OpenScoreSets). The page shows the board of the
  battle format only, so a board other than that one opens nothing. The Qt
  set selection and station windows of boards 1 and 2 were here (and each
  board's before S4y) until ADR-005 S4ac-3 removed them with the Qt SCORE
  and its way back;
- **a board's thumbnail drawn now** (DrawThumbnail): core's
  ThumbnailService.DrawBoard with the renderer's synchronous draw, for the
  legacy route and SCORE's X post;
- **the shared view's shell requests** (ShellRequest / ShellState; ADR-005
  S-final SF-5a-1): what a page asks of the desktop in a click -- the main
  window's "always on top" (Window.SetAlwaysOnTop: its own state), the
  update check, one of the fixed outside addresses (AutonaExternalLinks.
  EXTERNAL_LINKS), a game folder to import picked in the native dialog
  (SF-5a-2: held by core's AssetPackService under an id, which the page
  imports through v1; the path is never answered), a file or folder for a
  plugin picked in the native dialog (ADR-009 D4: held by core's ShellPicks
  under an id, answered with its name only) and a plugin's link opened in
  the default browser (openPluginLink: core's PluginLinks builds the URL;
  the page names the link, never a URL). The shared view
  (AutonaWebPanelHost, given this instance by the Window) decides a request
  is one and calls these.

THREADING: the main window and the renderers are the GUI thread's. The web
layer's operations are wrapped in gui_thread_sync (the request waits for the
answer); the rest is called on the GUI thread. pickFolder's probe of the
folder picked (core's HoldFolderPick: it lists the folder, which may be on a
slow or network drive) is a TaskExecutor job, its answer handed back to the
GUI thread (GuiExecutor.later).

Import side effects: none (pitfalls #1).
"""
import functools
import os

from qtpy.QtCore import QBuffer, QIODevice, QStandardPaths, QUrl
from qtpy.QtGui import QDesktopServices
from qtpy.QtWidgets import QApplication, QFileDialog
from loguru import logger

from .AutonaExternalLinks import EXTERNAL_LINKS
from .Helpers import AutonaQtHelper
from .Helpers.AutonaQtHelper import gui_thread_sync
from .core import AssetPackService as assets
from .core import PluginLinks
from .core.ShellPicks import ParseExtensions, PickName
from .core.TaskExecutor import TaskExecutor
from .core.RenderLane import TemplateError
from .core.Actions import AutonaActions
from .core.ThumbnailService import ThumbnailService

# The React panel whose set selection the load_set hotkey opens
# (AutonaWebPanelHost.SCORE_PANEL; not imported from there: that pulls
# QtWebEngine into bootstrap_gui()'s imports).
SCORE_PANEL = "scoreboard"


# The preview's PNG (ADR-005 S4o judgment 23). Qt maps a PNG quality to the
# zlib level as (100 - quality) * 9 / 91, so 85 is level 1: lossless like
# every PNG, about five times faster than the default level (6) on a busy
# 1920x1080 picture, for a few percent more bytes. 90 and up is level 0,
# faster again but two and a half times the bytes.
PREVIEW_PNG_QUALITY = 85


def _EncodeImage(image, file_format, quality=-1):
    """A QImage's bytes as "PNG" or "JPG", the encoders QPixmap.save() uses
    (`quality` as QImage.save() takes it; -1 is its default); b"" when it
    failed. Not bound to the GUI thread, unlike a QPixmap."""
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, file_format, quality):
        return b""
    return bytes(buffer.data())


def _ImageEncoder(image):
    """A render's `encode(format, fast=False)`: what QPixmap.save() writes,
    or with `fast` the preview's PNG (PREVIEW_PNG_QUALITY). `fast` changes
    only a PNG: a JPG is the same either way."""
    def encode(file_format, fast=False):
        quality = PREVIEW_PNG_QUALITY if fast and file_format == "PNG" else -1
        return _EncodeImage(image, file_format, quality)
    return encode


class ThumbnailNotDrawn(Exception):
    """The renderer drew no thumbnail. Its text says why to whoever asked:
    the renderer's code and, for a template's error (TemplateError, ADR-008
    D7 R2), the first error's message. ``code`` alone is for the log (a
    template's message may hold a player's name)."""

    def __init__(self, code, detail=""):
        super().__init__(f"Thumbnail rendering failed: {code}"
                         + (f": {detail}" if detail else ""))
        self.code = code


def _NotDrawn(why):
    """ThumbnailNotDrawn for the renderer's `why` (its syncError)."""
    errors = why.errors if isinstance(why, TemplateError) else ()
    detail = errors[0]["message"] if errors else ""
    return ThumbnailNotDrawn(str(why), detail)


def DrawThumbnailNow(payload):
    """Draw a match thumbnail's (data, config, template) at once: its
    `encode(format, fast=False)` (_ImageEncoder), as ThumbnailService.
    DrawBoard takes it. On the GUI thread, waiting in a nested event loop
    (ThumbnailRenderer.renderSync): only for what an operator asked for and
    waits on. Raises when the renderer gave no image."""
    # Built by the first render, not at startup (see StartImageRender).
    from .thumbnail.ThumbnailRenderer import ThumbnailRenderer
    data, config, template = payload
    renderer = ThumbnailRenderer.instance()
    pixmap = renderer.renderSync(data=data, config=config, template=template)
    if pixmap.isNull():
        # Why, in the renderer's code (preview_unavailable without a preview
        # listener, ADR-007 D4): the caller logs it, and the legacy route
        # answers its error text.
        why = getattr(renderer, "syncError", "") or "an empty image"
        logger.error(f"Thumbnail rendering failed: {str(why)}")
        raise _NotDrawn(why)
    return _ImageEncoder(pixmap.toImage())


def _SetBoard(board):
    """Board `board`'s number when it is one that loads sets (1/2); for the
    crew board -- which has no set selection nor thumbnail -- ValueError, the
    legacy routes' 500 (it always was). AutonaWebOperations refuses a board
    no shell has before this is asked."""
    number = AutonaActions._asInt(board, 0)
    if number not in AutonaActions.SCORE_BOARDS:
        raise ValueError(f"scoreboard {board} has no set selection nor "
                         "thumbnail")
    return number


def _StartFolder():
    """Where pickFolder's dialog opens: the user's Documents folder, else
    the home folder (not the working directory: Autona's own folder, which
    holds no game to import -- its games are in user_data/games)."""
    documents = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.DocumentsLocation)
    if documents and os.path.isdir(documents):
        return documents
    return os.path.expanduser("~")


def _ProbePicked(service, path):
    """pickFolder's answer for the folder picked (a TaskExecutor job): held
    by core (HoldFolderPick), never with its path. Not once the app is
    shutting down (the executor stopping): the shell's answer then is
    "unavailable" and nothing is held."""
    if TaskExecutor.instance.stopping.is_set():
        return {"ok": False, "error": "unavailable"}
    try:
        pick, games, conflicts = service.HoldFolderPick(path)
    except assets.AssetPackError as refusal:
        logger.info(f"Shell operations - The picked folder was refused: "
                    f"{refusal.code}")
        return {"ok": False, "error": refusal.code}
    except Exception as error:
        # Its text may name the path: the type only.
        logger.error(f"Shell operations - The picked folder could not be "
                     f"read: {type(error).__name__}")
        return {"ok": False, "error": "failed"}
    return {"ok": True, "status": "picked", "pick": pick,
            "name": PickName(path), "games": list(games),
            "conflicts": list(conflicts),
            "expiresInSec": assets.PICK_EXPIRY_SECS}


class AutonaShellOperations:
    """See the module docstring. One per process (bootstrap_gui())."""

    instance: "AutonaShellOperations" = None

    def __init__(self):
        # The main window, which does not exist yet (UiMounted).
        self._parent = None
        # A pick is in hand (_PickFolder / _PickFile): its dialog is open,
        # or the game folder picked is being probed. One at a time, another
        # pickFolder / pickFile is answered "busy" meanwhile.
        self._picking = False
        # The plugin side (UsePlugins): where a plugin's pick is held
        # (core's ShellPicks), the plugin registry (its Get(id), for an
        # installed plugin's links) and the listing's lookup (id -> its
        # "owner/name" repository; P5b). None until wired: the requests that
        # need one answer "not_ready".
        self._picks = None
        self._registry = None
        self._listingRepo = None
        self._listingBlocked = None

    def UsePlugins(self, *, picks=None, registry=None, listingRepo=None,
                   listingBlocked=None):
        """Wire the plugin side of the shell requests (ADR-009 D4): `picks`
        (core's ShellPicks: pickFile and pickFolder for a plugin hold their
        picks there), `registry` (PluginRegistry: openPluginLink's installed
        plugins), `listingRepo(id) -> "owner/name" | None`
        (openPluginLink's listing rows) and `listingBlocked(id) -> bool` (a
        blocked row opens none; P5b). Each one passed replaces the one
        held; one left out (None) stays as it is."""
        if picks is not None:
            self._picks = picks
        if registry is not None:
            self._registry = registry
        if listingRepo is not None:
            self._listingRepo = listingRepo
        if listingBlocked is not None:
            self._listingBlocked = listingBlocked

    def UiMounted(self, window):
        """The main window is there (Window.__init__): what shows the SCORE
        page for its set selection (Window.OpenPanel). Until ADR-005 S4ac-3 the
        Qt set windows were built here too, parented to it, so that they
        followed the tournament's phases from the start."""
        self._parent = window

    # ── the set selection ────────────────────────────────────────────────

    def ShowSetSelection(self, board):
        """Open board `board`'s (1/2) set selection: the SCORE page's dialog
        (_Open). The load_set hotkey's; the legacy route is
        OpenSetSelection. Until ADR-005 S4ac-3 the way back to the Qt panel
        (and an ask before the main window was there) opened the Qt
        window."""
        self._Open(_SetBoard(board))

    def _Open(self, board):
        """Have the SCORE page open board `board`'s (1/2) set selection
        (_OpenOnPage), once the main window is there: before that (the
        shell is bootstrapped, the window not built yet) nothing opens, and
        that is logged. What it raises is logged, not raised: neither the
        hotkey's handler nor the legacy route's answer fails on it (as an
        open of the Qt window that failed did not)."""
        try:
            if self._parent is None:
                logger.info(
                    f"Shell operations - The set selection of scoreboard "
                    f"{board} was asked for before the main window is there: "
                    "nothing opened")
                return
            self._OpenOnPage(board)
        except Exception:
            logger.opt(exception=True).error(
                f"Shell operations - The set selection of scoreboard {board} "
                "did not open")

    def _OpenOnPage(self, board):
        """Have the main window show SCORE, brought to the front
        (Window.OpenPanel), and its page open board `board`'s set selection
        dialog (the host's OpenScoreSets: it hands it to the page once it
        can): only for the board of the battle format, the one the page
        shows. Another one -- the legacy /scoreboard2-open-set in 1v1 --
        opens nothing and is logged (the owner's call, 2026-11-11): the page
        would not show it, and switching the format is not the route's to
        do. Nothing is asked of a window that is closing (OpenPanel answers
        no host then)."""
        active = AutonaActions.instance.ActiveBoard()
        if board != active:
            logger.info(
                f"Shell operations - The set selection of scoreboard {board} "
                f"was asked for while SCORE shows scoreboard {active}: "
                "nothing opened")
            return
        host = self._parent.OpenPanel(SCORE_PANEL)
        if host is not None:
            host.OpenScoreSets(board)

    # ── a board's thumbnail ──────────────────────────────────────────────

    def DrawThumbnail(self, board):
        """Board `board`'s match thumbnail, drawn now and saved
        (ThumbnailService.DrawBoard): its PNG's path, the .jpg beside it.
        On the GUI thread (DrawThumbnailNow). Raises what DrawBoard raises:
        ThumbnailDataMissing with no match to draw, the renderer's failure.
        Needs no board widget (there are none since ADR-005 S4ac-3)."""
        return ThumbnailService.instance.DrawBoard(board, DrawThumbnailNow)

    # ── The shared view's shell requests (ADR-005 S-final SF-5a-1) ───────
    # AutonaWebPanelHost calls these on the GUI thread, from the event loop
    # (not inside Chromium's new-window call), for a request it took
    # (ParseShellRequest: the verb and its arguments are SHELL_VERBS'
    # values). Each answer is handed to the page as it is (JSON):
    # {"ok": True, ...} or {"ok": False, "error": <code>}.

    def ShellState(self):
        """What the pages show of the desktop: {"alwaysOnTop"} (False
        before the main window is there)."""
        window = self._parent
        return {"alwaysOnTop": bool(window is not None
                                    and window.IsAlwaysOnTop())}

    def ShellRequest(self, verb, args, answer=None):
        """Run shell request `verb` with `args` (its arguments, str values):
        its answer -- or None when it answers later, through `answer(the
        answer)`, called once on the GUI thread (pickFolder for a game folder,
        once the folder picked is probed; not at all once the app shuts down
        meanwhile). That pickFolder needs `answer` (TypeError without it)."""
        if verb == "alwaysOnTop":
            return self._AlwaysOnTop(args.get("on"))
        if verb == "checkUpdates":
            return self._CheckUpdates()
        if verb == "openExternal":
            return self._OpenExternal(args.get("target"))
        if verb == "pickFolder":
            return self._PickFolder(args.get("purpose"), answer)
        if verb == "pickFile":
            return self._PickFile(args.get("extensions"))
        if verb == "openPluginLink":
            return self._OpenPluginLink(args.get("source"), args.get("id"),
                                        args.get("link"))
        logger.warning(f"Shell operations - Unknown shell request {verb!r}")
        return {"ok": False, "error": "unknown_verb"}

    def _AlwaysOnTop(self, on):
        """The main window's "always on top", set to `on` ("0" / "1")
        (Window.SetAlwaysOnTop: its state and the window flag; the window is
        hidden and shown again by Qt): the state it is in then."""
        if on not in ("0", "1"):
            return {"ok": False, "error": "bad_argument"}
        window = self._parent
        if window is None:
            return {"ok": False, "error": "not_ready"}
        window.SetAlwaysOnTop(on == "1")
        return {"ok": True, "alwaysOnTop": bool(window.IsAlwaysOnTop())}

    def _CheckUpdates(self):
        """The update check, as the Help & Settings menu's "Check for
        updates" starts it (not silent: the updater shows its answer in a
        dialog of its own). Started, not waited for. While a check is still
        running (the startup's silent one, or one asked before) the updater
        starts nothing, so the answer says so ("busy") instead of "ok"."""
        # Desktop-only, and nothing of it is needed before the first ask.
        from .AutonaUpdater import AutonaUpdater
        updater = AutonaUpdater.instance
        if updater is None:
            return {"ok": False, "error": "not_ready"}
        # Read only: the updater's own guard in CheckForUpdates is the same
        # test, and the updater is not changed for the page (SF-5a-1).
        running = getattr(updater, "_check_thread", None)
        if running is not None and running.isRunning():
            return {"ok": False, "error": "busy"}
        updater.CheckForUpdates(silent=False)
        return {"ok": True}

    def _OpenExternal(self, target):
        """Open outside address `target` (a key of EXTERNAL_LINKS; never a
        URL from the page) as the Help & Settings menu does: the default
        browser, or the mail program for the inquiry address."""
        address = EXTERNAL_LINKS.get(target)
        if address is None:
            return {"ok": False, "error": "bad_argument"}
        if not QDesktopServices.openUrl(QUrl(address)):
            logger.warning(f"Shell operations - The system could not open "
                           f"the {target} address")
            return {"ok": False, "error": "open_failed"}
        return {"ok": True}

    def _PickFolder(self, purpose, answer):
        """pickFolder for `purpose` (ShellPicks.FOLDER_PURPOSES): a game
        folder to import (_PickGameFolder) or a plugin's folder
        (_PickPluginFolder). Anything else is "bad_argument"."""
        if purpose == "assets":
            return self._PickGameFolder(answer)
        if purpose == "plugin":
            return self._PickPluginFolder()
        return {"ok": False, "error": "bad_argument"}

    def _PickGameFolder(self, answer):
        """Ask the operator for a game folder to import, in the native
        dialog over the main window (QFileDialog.getExistingDirectory: a
        modal loop of its own, so the host runs this from the event loop,
        never inside Chromium's call -- pitfalls #9; it opens on the
        user's Documents folder, else the home folder, not the working
        directory), and have core hold it (AssetPackService.HoldFolderPick:
        probed, under an id) -- on the TaskExecutor's job lane (the folder
        may be on a slow or network drive): None is returned then, and the
        answer goes to `answer` on the GUI thread (_HoldPicked).

        The answer never carries the path: {"ok": True, "status": "picked",
        "pick": <id>, "name": <the folder's name>, "games": [names],
        "conflicts": [the installed ones], "expiresInSec"} -- v1's POST
        /assets:importFolder imports it by "pick" -- or the same keys with
        "status": "cancelled" (nothing held, a pick held before stays). One
        request at a time, from the dialog to the probe's answer: another
        pick meanwhile is "busy". "not_ready"
        before the main window or the service is there; "unavailable" once
        the app is shutting down (no dialog, no probe: GuiExecutor's
        gui_unavailable_reason); a folder that holds no game is its
        refusal's code (AssetPackError: "not_a_folder", "no_game",
        "bad_name"), anything else "failed". Logged without the path, and
        the import of the pick tells none either (the job's messages are an
        OSError's reason: core's _JobText)."""
        if answer is None:
            raise TypeError("pickFolder answers later: pass `answer`")
        if self._picking:
            return {"ok": False, "error": "busy"}
        window = self._parent
        service = assets.AssetPackService.instance
        if window is None or service is None:
            return {"ok": False, "error": "not_ready"}
        if AutonaQtHelper.gui_unavailable_reason() is not None:
            return {"ok": False, "error": "unavailable"}
        self._picking = True
        handedOn = False
        try:
            path = QFileDialog.getExistingDirectory(
                window, QApplication.translate(
                    "app", "Select a game folder to import"),
                _StartFolder())
            if not path:
                return {"ok": True, "status": "cancelled", "pick": None,
                        "name": None, "games": [], "conflicts": [],
                        "expiresInSec": 0}
            if AutonaQtHelper.gui_unavailable_reason() is not None:
                # The shutdown began while the dialog was open: the probe
                # does not start.
                logger.info("Shell operations - The picked folder is not "
                            "probed: the app is shutting down")
                return {"ok": False, "error": "unavailable"}
            TaskExecutor.instance.submit(
                _ProbePicked, service, path, task_name="asset folder pick",
                then=functools.partial(self._HoldPicked, answer),
                on_error=functools.partial(self._PickProbeFailed, answer))
            handedOn = True
            return None
        finally:
            if not handedOn:
                self._picking = False

    def _HoldPicked(self, answer, result):
        # On the job lane (the submit's `then`): the probe's answer goes to
        # the GUI thread, where the request ends (another may come) and the
        # host is answered. Nothing runs once the event loop has exited.
        AutonaQtHelper.gui_executor.later(
            functools.partial(self._PickAnswered, answer, result))

    def _PickProbeFailed(self, answer, error):
        # On the job lane: _ProbePicked raised (it answers its failures, so
        # this is a bug; the executor logged it with its traceback).
        self._HoldPicked(answer, {"ok": False, "error": "failed"})

    def _PickAnswered(self, answer, result):
        self._picking = False
        answer(result)

    def _PluginPickReady(self):
        """((picks, window), None) for a plugin's pick, or (None, the
        refusal): "busy" while another pick is in hand, "not_ready" before
        the main window or the picks are there, "unavailable" once the app
        is shutting down (no dialog)."""
        if self._picking:
            return None, {"ok": False, "error": "busy"}
        window = self._parent
        if window is None or self._picks is None:
            return None, {"ok": False, "error": "not_ready"}
        if AutonaQtHelper.gui_unavailable_reason() is not None:
            return None, {"ok": False, "error": "unavailable"}
        return (self._picks, window), None

    def _HoldPluginPick(self, picks, kind, path, extensions=()):
        """The answer to a plugin's pick of `path` ("" when the dialog was
        closed) of `kind` ("file" / "folder"): held by core (ShellPicks) and
        answered by its id and name (routes_v1.json pick_answer), never the
        path -- {"ok": True, "status": "picked", "id", "name"} -- or
        {"ok": True, "status": "cancelled"} (nothing held). A file of
        another extension than `extensions` (one typed in the dialog's name
        box) is "bad_extension"; a path not on a drive of this PC (a UNC
        path) "not_local"; the app shutting down meanwhile "unavailable".
        Logged without the path."""
        if not path:
            return {"ok": True, "status": "cancelled"}
        if AutonaQtHelper.gui_unavailable_reason() is not None:
            logger.info("Shell operations - The plugin's pick is not held: "
                        "the app is shutting down")
            return {"ok": False, "error": "unavailable"}
        if kind == "file" and \
                os.path.splitext(path)[1][1:].lower() not in extensions:
            logger.info("Shell operations - The file picked for a plugin "
                        "has another extension")
            return {"ok": False, "error": "bad_extension"}
        try:
            pickId = picks.Hold(kind, path)
        except ValueError:
            logger.info(f"Shell operations - The {kind} picked for a plugin "
                        "is not on a drive of this PC")
            return {"ok": False, "error": "not_local"}
        return {"ok": True, "status": "picked", "id": pickId,
                "name": PickName(path)}

    def _PickPluginFolder(self):
        """Ask the operator for a plugin's folder (a folder field's value, a
        dev folder to add; ADR-009 D4) in the native dialog over the main
        window (QFileDialog.getExistingDirectory, run from the event loop as
        _PickGameFolder's), and hold it (_HoldPluginPick). Answered now:
        nothing is probed (the route that takes the id checks the folder
        when it uses it). One pick at a time ("busy")."""
        ready, refusal = self._PluginPickReady()
        if refusal is not None:
            return refusal
        picks, window = ready
        self._picking = True
        try:
            path = QFileDialog.getExistingDirectory(
                window, QApplication.translate("app", "Select a folder"),
                _StartFolder())
            return self._HoldPluginPick(picks, "folder", path)
        finally:
            self._picking = False

    def _PickFile(self, extensions):
        """Ask the operator for a file for a plugin's file field (ADR-009
        D4), of one of `extensions` ("png,jpg": ShellPicks.ParseExtensions;
        anything else is "bad_argument"), in the native dialog over the main
        window (QFileDialog.getOpenFileName with those extensions as its
        filter, run from the event loop as _PickGameFolder's), and hold it
        (_HoldPluginPick: the page gets its id and name, never the path).
        One pick at a time ("busy")."""
        allowed = ParseExtensions(extensions)
        if allowed is None:
            return {"ok": False, "error": "bad_argument"}
        ready, refusal = self._PluginPickReady()
        if refusal is not None:
            return refusal
        picks, window = ready
        self._picking = True
        try:
            path, _filter = QFileDialog.getOpenFileName(
                window, QApplication.translate("app", "Select a file"),
                _StartFolder(), " ".join(f"*.{ext}" for ext in allowed))
            return self._HoldPluginPick(picks, "file", path, allowed)
        finally:
            self._picking = False

    def _OpenPluginLink(self, source, pluginId, link):
        """Open a plugin's link in the default browser (ADR-009 D4,
        openPluginLink): `source` "installed" / "listing", `pluginId`, `link`
        "homepage" / "funding" / "repo". The URL is built by core
        (PluginLinks.PluginLinkUrl: the installed manifest's homepage /
        funding, or the listing row's GitHub repository; https only) --
        never taken from the page. Its refusal is the answer's error
        (PluginLinks' codes: "not_ready", "unknown_plugin", "blocked",
        "no_link", "bad_link"); "open_failed" when the system opened
        nothing. Logged without the URL."""
        if source not in PluginLinks.SOURCES \
                or link not in PluginLinks.LINKS \
                or not isinstance(pluginId, str):
            return {"ok": False, "error": "bad_argument"}
        url, refusal = PluginLinks.PluginLinkUrl(
            source, pluginId, link, registry=self._registry,
            listingRepo=self._listingRepo,
            listingBlocked=self._listingBlocked)
        if refusal is not None:
            logger.info(f"Shell operations - The plugin's {link} link was "
                        f"not opened: {refusal}")
            return {"ok": False, "error": refusal}
        address = QUrl(url, QUrl.ParsingMode.StrictMode)
        if not address.isValid() or address.scheme() != "https":
            return {"ok": False, "error": PluginLinks.BAD_LINK}
        if not QDesktopServices.openUrl(address):
            logger.warning(f"Shell operations - The system could not open "
                           f"the plugin's {link} link")
            return {"ok": False, "error": "open_failed"}
        return {"ok": True}

    # ── The web layer's shell operations (ADR-005 S3e-9) ─────────────────
    # bootstrap_gui() registers them as AutonaWebOperations.openSetSelection
    # / renderThumbnail / startImageRender. On the GUI thread, where the
    # main window and the renderers live; the request waits for the answer.
    # They were the scoreboard dock's until ADR-005 S4y, which built the
    # board first and asked its widget. Neither builds nor makes a board.

    @gui_thread_sync
    def OpenSetSelection(self, number):
        """Open board `number`'s set selection: "OK". The crew board has none
        and raises (the legacy route's 500, as before).

        The SCORE page's dialog (ADR-005 S4ab-2): the main window is brought
        to the front on SCORE and its page opens it (_Open). No board is made
        ready for it -- what the dialog loads goes through /api/v1's
        :load-set -- and a board other than the format's (the one the page
        shows) opens nothing and is logged. Until ADR-005 S4ac-3 the way back
        to the Qt panel opened the Qt window instead, its board made ready
        first through the board host.

        Opening it never fails the request: until S3e-9 the window was
        queued from the request's thread, so what it raised was only
        reported and the answer was "OK". It still is: logged here. So is a
        board the page does not show, and an ask before the main window is
        there: "OK" as well, as an open that the legacy route's callers
        (Companion's buttons) cannot tell apart from one that opened -- they
        never could: the answer never said whether a window came up."""
        self._Open(_SetBoard(number))
        return "OK"

    @gui_thread_sync
    def RenderThumbnail(self, number, file_format):
        """Render board `number`'s thumbnail (quietly: no message box): the
        image's absolute path -- its .jpg sibling for "jpg" -- or None when
        none was made. The crew board has none and raises (500, as before);
        so does a render that failed, logged first."""
        board = _SetBoard(number)
        try:
            thumbnailPath = self.DrawThumbnail(board)
        except ThumbnailNotDrawn as error:
            # Its code only: its text may hold a template's message.
            logger.error(
                f"Shell operations - The thumbnail of scoreboard {number} "
                f"failed: {error.code}")
            raise
        except Exception:
            logger.opt(exception=True).error(
                f"Shell operations - The thumbnail of scoreboard {number} "
                "failed")
            raise
        if thumbnailPath:
            if file_format == "jpg":
                thumbnailPath = thumbnailPath.replace(".png", ".jpg")
            return os.path.abspath(thumbnailPath)
        return None

    @gui_thread_sync
    def StartImageRender(self, kind, payload, done):
        """Start drawing an image off-screen, on the GUI thread, and return:
        the wait for the GUI thread ends here, not at the image. `kind` says
        which renderer ("thumbnail" or "result": payload is its (data, config,
        template) or (data, config, layout), each with a view of its own);
        `done(encode, error)` comes on the GUI thread, once, with
        `encode(format, fast=False)` -> the image's bytes (callable from any
        thread: a QImage, not the QPixmap; `fast`: _ImageEncoder), or None
        when it failed (`error`)."""
        if kind not in ("thumbnail", "result"):
            raise ValueError(f"unknown kind of image: {kind}")
        # Built by the first render, not at startup: the off-screen view and
        # its page load cost seconds most launches do not need.
        if kind == "thumbnail":
            from .thumbnail.ThumbnailRenderer import ThumbnailRenderer as Renderer
        else:
            from .result.ResultPageRenderer import ResultPageRenderer as Renderer

        def finished(pixmap, error):
            if pixmap is None:
                done(None, error)
                return
            done(_ImageEncoder(pixmap.toImage()), "")

        data, config, template = payload
        Renderer.instance().renderAsync(data, config, template, finished)
