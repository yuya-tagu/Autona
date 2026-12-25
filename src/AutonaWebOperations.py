"""The web layer's operations (ADR-005 S3c), the same in both shells.

What the legacy routes, the Socket.IO events and /api/v1 call for every
operation. They used to be methods of the web server's actions class, which
needed the scoreboard dock to exist; ADR-005 S3c moved what was core's here,
S3e-1..8 moved the rest as it became core's, and S3e-9 deleted the
class. What is left of the desktop's is two shell operations, which the
shell registers (the last item below).

These kinds live here:

- core-direct: read or write core on the calling (Flask / Socket.IO) thread,
  the same in both shells -- the scores, 反映, the colours, the display
  options, the game / country / player DB readers, the tournament URL.
- the operations ADR-005 S2 moved into core (swap, the clears, the set
  fields, losers, the team name, reset score, and the readers get_swap /
  get_set / get_scoreboard). They call core in both shells, on the calling
  thread, one at a time (`boardHost`, the one BoardHost of both shells:
  its lock). The board itself is core's, made at launch in both shells,
  and held on the desktop (ADR-005 S4ac-1) -- what a write leaves there is
  published by 反映, headless at once. The player / character counts of
  boards 1/2 are core's too since S3e-6 (AutonaActions.SetRoster; they were
  the board's spinboxes, and a shell without the board refused them).

  Until ADR-005 S4ad the desktop registered a host of its own
  (DesktopBoardHost) that ran them on its GUI thread, for the Qt SCORE's
  widgets (a field being typed in finished first, a board built first);
  the widgets went with S4ac-3 and the GUI thread with S4ad.
- the crew board's operations (its members' stocks and active member, and
  its swap / resets / clears / set fields) and the caster line-up's
  (ADR-005 S3e-2): core's CrewBattleService and CommentaryService, in both
  shells. The crew ones go through the board host like the S2 ones; the
  line-up has no board and is written on the calling thread. The board and
  the Commentary page render what was written.
- 配信設定's (ADR-005 S4e): core's StreamService -- the channels, the stream
  org's assets, the thumbnail options and the thumbnail job -- and the
  destination / title through AutonaActions, in both shells, on the calling
  thread (no board). The Setup page's stream cards render what was written.
- 大会情報's (ADR-005 S4g): core's TournamentService (the set / clear and
  its status), TournamentInfoService (the five fields), TournamentMedia
  Service (the icon / banner) and ColorService (the tournament colours), in
  both shells, on the calling thread -- but the set / clear, which core
  runs on the main thread. The Setup page's tournament cards render what
  was written.
- the player slots' (ADR-005 S3e-4): the Web's player edit (v1's PATCH
  players and the legacy update-team) and the tag lookup -- core's
  PlayerService.ApplyData, through the board host like the S2 ones.
- the statistics of boards 1/2 (ADR-005 S3e-5): core's StatsService,
  through the board host like the S2 ones, in both shells. The fetches are
  the shell's (StatsService.fetcher) and answer into the state later.
- the Top 8 import (ADR-005 S3e-8): core's Top8Service, in both shells. It
  runs on the tournament provider's worker; the Top 8 page renders what it
  wrote.
- the Top 8 page's (ADR-005 S4i): core's Top8Service -- one player's
  fields, the overlay's caption, the scores and their reset -- in both
  shells, on the calling thread (no board). The page renders what was
  written.
- set loading and following (ADR-005 S3e-7): load-set, POST /score and
  pull-stream -- core's SetFollowService, through the board host like the
  S2 ones, in both shells. The fetches and the 5-second poll are the
  shell's (SetFollowService.fetcher) and answer into the state later.
- the player list's (ADR-005 S4m): core's PlayerDirectory -- its rows, and a
  record saved or deleted -- in both shells, on the calling thread (no board,
  no slot: the database's write waits for nothing under a lock).
- the match thumbnail's (ADR-005 S4o): core's ThumbnailService -- its
  settings, their defaults, the uploaded background, the preview's file -- in
  both shells, on the calling thread. Starting a render (`preview_thumbnail`
  / `generate_thumbnail`) needs the shell's image renderer, below.
- the archive clipper's (ADR-006 A1): core's ArchiveJobService -- the
  worker's status, the work folder, the jobs (start, cancel, resume, read)
  -- in both shells, on the calling thread. Not in the state (D6): the page
  polls a job. A job's results are prepared by core's ArchiveResults (A5:
  start.gg's event, the match log's day, a JSON file, with characters).
  The title templates and the titles' preview (A6) too; drawing a job's
  thumbnails (A6) needs the shell's image renderer, as a thumbnail's.
  The worker itself is installed and updated from Autona-releases by
  core's ArchiveWorkerInstaller (A7), in both shells, on the calling thread
  (the release check and the install are executor jobs).
- the shell operations (ADR-005 S3e-9): opening a board's set selection (the
  SCORE page's dialog in the desktop's window; S4ab-2 -- the Qt window on
  the way back to the Qt panel until S4ac-3), rendering its thumbnail (the legacy route,
  synchronously) and starting an image's render off-screen (S4o). Not core's:
  one opens something in the desktop's window, the others draw with a
  WebEngine view, so they need the desktop's QApplication and widgets. The
  desktop registers its shell adapter's (AutonaShellOperations:
  `openSetSelection` / `renderThumbnail` / `startImageRender`,
  bootstrap_gui(); run on its GUI thread), the headless shell registers none,
  and they raise NotAvailable: 503. No other operation needs a shell.

Imports nothing that builds anything; the registrations are plain module
attributes, filled in by the shell (pitfalls #1).
"""
import copy
import os
import threading

import orjson
from loguru import logger
from qtpy.QtCore import QCoreApplication

from .core.StateManager import StateManager
from .core.Actions import AutonaActions
from .core import ApiCatalog
from .core import ColorService
from .core import CommentaryModel as comms
from .core import CommentaryRoster
from .core import CommentaryService
from .core import LayoutCatalog
from .core import LayoutKit
from .core import PlayerDirectory
from .core import PostTemplate
from .core import Top8Service
from .core import StatsOverlays
from .core import WebAccess
from .core import AnalysisService as analysis
from .core.AnalysisService import AnalysisService
from .core.AppSettings import AppSettings
from .core.ArchiveJobService import ArchiveJobService
from .core.ArchiveWorkerInstaller import ArchiveWorkerInstaller
from .core import ArchiveResults
from .core.AssetPackService import AssetPackService
from .core import AssetPackService as assets
from .core import HotkeyRules
from .core.CountryCatalog import CountryCatalog
from .core.CrewBattleService import CrewBattleService
from .core.DictHelper import qvariantmap_copy
from .core.GameAssetCatalog import GameAssetCatalog
from .core.MatchNameCandidates import MatchNameCandidates
from .core.NextMatchService import NextMatchService
from .core.SettingsManager import SettingsManager
from .core.SetFollowService import SaveRecord, SetFollowService
from .core.SetLoadService import SetLoadService
from .core import SetSelectionService as selection
from .core.SetSelectionService import SetSelectionService
from .core.PlayerDB import PlayerDB
from .core.PlayerService import NOT_SENT, PlayerService
from .core import ResultService as results
from .core.ResultService import ResultService
from .core.StatsService import StatsService
from .core.StreamService import StreamService
from .core.ThumbnailService import ThumbnailService
from .core.TournamentInfoService import TournamentInfoService
from .core.TournamentMediaService import TournamentMediaService
from .core import HiveeUrl
from .core.TournamentService import TournamentService
from .core import StateSchema as schema
from .AutonaTournamentDataProvider import AutonaTournamentDataProvider
from .TournamentDataProvider.StartGGDataProvider import FetchEventResults
from .Helpers.AutonaLocaleHelper import AutonaLocaleHelper
from .Helpers import AutonaQtHelper
from .Helpers.AutonaQtHelper import GuiMarshalAborted


NOT_AVAILABLE_MESSAGE = "not available in headless"
# What an operation that needed the GUI thread answers once that thread will
# not run it any more (the app is shutting down; ADR-005 S3f-4 review).
SHUTTING_DOWN_MESSAGE = "the app is shutting down"
# What an operation on a board no shell has (neither 1/2 nor the crew board;
# an edit takes 11 / 12 as well: `_require_edit_board`) answers, in both
# shells (`_require_board`, ADR-005 S4x review).
NO_SUCH_BOARD_MESSAGE = "scoreboard {board} does not exist"


class NotAvailable(Exception):
    """This shell cannot run the operation: a shell operation it did not
    register (the headless shell, ADR-005 S3e-9), or a board other than
    1/2/3, which no shell has.

    The web server answers it with 503 in the /api/v1 error shape (the
    legacy routes and the Socket.IO acks too); /api/v1 maps it to its
    UNAVAILABLE code.
    """

    def __init__(self, message=NOT_AVAILABLE_MESSAGE):
        super().__init__(message)
        self.message = message


class InvalidInput(ValueError):
    """A legacy route's input is not one the operation can read (a body that
    is not a JSON object, a number that is not one). A ValueError, so what
    already caught or pinned ValueError is unchanged; the web server answers
    it 400 INVALID_ARGUMENT in the /api/v1 error shape, from the legacy
    routes only (/api/v1 wraps its own exceptions). The message is a fixed
    sentence: no payload value goes into it.
    """

    def __init__(self, message):
        super().__init__(message)
        self.message = message


class NoSuchSlot(IndexError):
    """The board has no such player slot (load_player_from_tag /
    load_player_from_key, and the field and character writes of ADR-005
    S4z). An IndexError, as the legacy route's 500 has always been; /api/v1
    tells it from an IndexError out of the load itself and answers 404."""


def _on_gui_thread(call, what):
    """`call()` -- a wait for the GUI thread (gui_thread_sync, or what makes
    one) -- or, once that thread will not run it any more (the app is
    shutting down: GuiMarshalAborted), NotAvailable: the 503 answer, logged
    at INFO, instead of a 500 with a traceback in the error log for a
    request that only came late (ADR-005 S3f-4 review)."""
    try:
        return call()
    except GuiMarshalAborted as aborted:
        logger.info(f"web operations: {what} not run: {aborted}")
        raise NotAvailable(SHUTTING_DOWN_MESSAGE) from None


def _refuse_at_shutdown():
    """NotAvailable (the 503) for a board operation off the main thread once
    the app is shutting down -- what `_on_gui_thread` answered for one while
    the desktop's host waited for the GUI thread (until ADR-005 S4ad). With
    no application at all (a script, a test without Qt) there is no shutdown
    to refuse for."""
    if AutonaQtHelper.in_gui_thread() or QCoreApplication.instance() is None:
        return
    reason = AutonaQtHelper.gui_unavailable_reason()
    if reason is not None:
        logger.info(f"web operations: a board operation not run: {reason}")
        raise NotAvailable(SHUTTING_DOWN_MESSAGE)


class BoardHost:
    """Where the board operations run, in both shells: on the calling thread,
    one at a time. The one host of both shells since ADR-005 S4ad -- until
    then the desktop registered DesktopBoardHost, which ran them on its GUI
    thread for the Qt SCORE's widgets (removed in S4ac-3) and had hooks
    around them (Prepare, Built, CommitEdit, DiscardTypedText, PlayerLoaded)
    that did nothing once the widgets were gone.

    Nothing is built: core makes every board at launch in both shells
    (AutonaActions.MakeBoards). A board no shell has (none of
    AutonaActions.BOARDS) is refused by the operations themselves
    (NotAvailable).
    """

    def __init__(self):
        # One operation at a time. A board operation is several core calls
        # (clear_all is one save cycle of several core calls, /api/v1's
        # PATCH set up to three calls in one task), and two callers' threads would interleave
        # them. Re-entrant: an operation run here runs others here (PATCH
        # set's task calls set_route).
        #
        # Taken by the web layer's request threads, by the game loader's
        # thread -- what follows a load's selection, from the roster and its
        # commit to its cycle's close (core's GameLoader._Publish; on the
        # main thread, marshalled there, until ADR-005 S-final SF-6c, and
        # the roster and commit were bootstrap.wire_game_roster's until
        # then: ADR-005 S3e-6 / S4ad) -- and by the main thread: the set
        # follow's answers and poll (SetFollowService), the desktop's board
        # hotkeys (±1, reset, 反映, swap) and format switch (ADR-005 S4ad:
        # until then the desktop's operations ran on its GUI thread, which
        # serialized them with those). Not fair: request threads may pass a
        # waiting main thread over (RLock is not FIFO); the operations are
        # short, so it waits for a few (ADR-005 S4ad review, accepted). Never with StateManager.lock
        # held -- it is always the outermost lock, so it cannot close a
        # cycle with that one. INVARIANT: nothing run under
        # it waits for the main thread (a gui_thread_sync, a queued call
        # waited on, a join of something that needs it). The main thread
        # may be the one waiting for this lock, so such a wait never ends.
        # What would wait is kept out of it -- the player database's write,
        # whose change relay runs on the main thread (`_save_record`,
        # ADR-005 S3e-4 review).
        self._lock = threading.RLock()
        # How deep the calling thread is in Run: the shutdown check is the
        # outermost call's.
        self._depth = threading.local()

    def Run(self, op, atShutdown=False):
        """Run `op()` on the calling thread, under the board lock.

        Once the app is shutting down (gui_unavailable_reason(): the window
        closed and the background tasks stopped, or the event loop over),
        an operation from a thread other than the main one -- a late
        request's -- is not run: NotAvailable, the 503 it answered when the
        desktop's host waited for the GUI thread (ADR-005 S3f-4 review;
        kept as a flag since S4ad, which runs the operations on the calling
        thread), logged at INFO, and nothing written. The same in both
        shells. Not refused: the main thread's (it ends the shutdown
        itself), an operation already running (checked on the outermost
        call, so one is not split), and `atShutdown` -- the writes of work
        already under way that the shutdown lets finish (a game load past
        its selection: core's GameLoader._Publish, so the state holds one
        game; its _SettleStopped until ADR-005 S-final SF-6c, and the
        desktop's _SettleUnannounced until SF-6b).
        """
        with self._lock:
            depth = getattr(self._depth, "value", 0)
            if depth == 0 and not atShutdown:
                _refuse_at_shutdown()
            self._depth.value = depth + 1
            try:
                return op()
            finally:
                self._depth.value = depth

    def ClearPlayers(self, board, no_mains=False):
        """Empty every player slot of board `board` (1/2), and forget the set
        it loaded last -- loading it again loads it again (ADR-005 S3e-7: a
        set loads here too). The same in both shells since ADR-005 S4x (the
        desktop's ran the board's CommandClearAll; the field being typed in
        and the typed combo text that clear finished and dropped went with
        the Qt SCORE, S4ac-3). The statistics are the operation's
        (AutonaActions.ClearPlayers, ADR-005 S3e-5). Any other board is
        refused before anything is written."""
        number = _require_edit_board(board)
        if number not in AutonaActions.EDIT_BOARDS:
            # The crew board's members are CrewBattleService.ClearCrew's.
            raise NotAvailable(f"scoreboard {number} has no player slots")
        AutonaActions.instance.ClearPlayers(board, no_mains)
        SetLoadService(number).lastSetSelected = None

    def ResetCounts(self, board):
        """Back to one player per team and one character per player.

        Core's in both shells (AutonaActions.SetRoster, ADR-005 S3e-6): the
        desktop's board follows the state. Until then the counts were a
        built board's spinboxes, which the desktop's host drove, and with no
        board the roster stayed as it was.
        """
        AutonaActions.instance.SetRoster(board, 1, 1)

    def LastSet(self, board):
        """The provider id of the set board `board` loaded last, or None.
        Kept by SetLoadService, by board (ADR-005 S3e-7: it was the board's
        and there was none here); only boards 1/2 load sets. The same in
        both shells since ADR-005 S4x: the desktop's read it from the built
        board (building it first) and raised for the crew board."""
        if _board(board) not in AutonaActions.EDIT_BOARDS:
            return None
        return SetLoadService(_board(board)).lastSetSelected


# ── Registrations (filled in by the shell) ───────────────────────────────

# Where the board operations run: the one BoardHost of both shells (ADR-005
# S4ad; a module attribute still, so a test can give an operation its own).
boardHost = BoardHost()


def current_board_host():
    """The board host now -- what core's set follow runs its board
    operations through (SetFollowService.boardHost, bootstrap_core(); core
    does not import the web layer). Read when used, so a test that gives
    the operations a host of its own gives it to the set follow too."""
    return boardHost

# How a game is loaded by codename: (codename, async_mode=True,
# mods_active=False, mods_reload_mode=False, done=None) -> a Future of the
# attempt's outcome. bootstrap_core() registers GameLoader.instance's
# LoadGameByCodename, for both shells (ADR-005 S-final SF-6c; each shell
# registered its adapter's loader until then). None: nothing can load a
# game.
loadGameByCodename = None
# Have the game the loader ends on loaded without its modded content: () ->
# None, asked and not waited for (a tournament newly loaded: core's
# TournamentService through turn_mods_off; ADR-005 S-final SF-5b-1). The
# same loader's TurnModsOff, registered beside loadGameByCodename. None:
# the mods stay as they are.
turnModsOff = None

# The shell operations (ADR-005 S3e-9; see open_sets / get_thumbnail): the
# desktop registers its AutonaShellOperations' (bootstrap_gui(); the
# scoreboard dock's until ADR-005 S4y), the headless shell none. None: the
# operation answers NotAvailable (503).
# Open board `scoreboard`'s set selection (the SCORE page's dialog):
# (scoreboard) -> "OK".
openSetSelection = None
# Render board `scoreboard`'s thumbnail: (scoreboard, file_format) -> the
# image's absolute path, or None when none was made (a failed render raises).
renderThumbnail = None
# Start drawing an image off-screen and return, without waiting for it:
# (kind, payload, done). One operation for every generated image -- the match
# thumbnail (core/ThumbnailService) and the result (core/ResultService), by
# `kind` -- rather than one per image: what differs between them is core's, and
# the shell only has
# the view. `done(encode, error)` comes later on the GUI thread. ADR-005 S4o.
startImageRender = None


def _board(scoreboard):
    return AutonaActions._asInt(scoreboard, 0)


# The crew battle board: its operations are CrewBattleService's.
CREW_BOARD = 3


def _is_crew(scoreboard):
    return _board(scoreboard) == CREW_BOARD


def _require_board(scoreboard):
    """Board `scoreboard`'s number -- or, for one that is neither 1/2 nor the
    crew board, NotAvailable (503), raised before anything is built or
    written: no shell has such a board. The same in both shells since
    ADR-005 S4x; the desktop's host used to ask a board widget it does not
    have (500), the headless one refused it from the same call. The message
    names the board, not the shell (NOT_AVAILABLE_MESSAGE is a shell
    operation's: the desktop has no such board either)."""
    board = _board(scoreboard)
    if board not in AutonaActions.SCORE_BOARDS and board != CREW_BOARD:
        raise NotAvailable(NO_SUCH_BOARD_MESSAGE.format(board=scoreboard))
    return board


def _require_edit_board(scoreboard):
    """_require_board for an edit, a set load or a follow: the boards a next
    match is prepared on (11 / 12) take those too. Not what reads or shows a
    published board (get_scoreboard, the statistics, the thumbnail, the set
    window): those keep _require_board."""
    if _board(scoreboard) in AutonaActions.EDIT_BOARDS:
        return _board(scoreboard)
    return _require_board(scoreboard)


# ═══════════════════════════════════════════════════════════════════════
# core-direct
# ═══════════════════════════════════════════════════════════════════════

def program_state():
    return StateManager.GetFullState()


# The writes below used to emit a signal into a board widget, which did the
# writing (until headless core Step 3). They call AutonaActions directly:
# no widget is built to serve them, the write happens synchronously on the
# caller's thread (so /api/v1's `revision` is accurate for them too), and a
# board -- if one exists -- updates its display from the state notification.

def team_scoreup(scoreboard, team):
    AutonaActions.instance.AdjustScore(
        scoreboard, 1 if str(team) == "1" else 2, 1)
    return "OK"


def team_scoredown(scoreboard, team):
    AutonaActions.instance.AdjustScore(
        scoreboard, 1 if str(team) == "1" else 2, -1)
    return "OK"


def team_color(scoreboard, team, color):
    AutonaActions.instance.SetTeamColor(
        scoreboard, 1 if str(team) == "1" else 2, color)
    return "OK"


def set_display_option(data):
    """Toggle a scoreboard field's visibility from a remote client.

    One write, to the one place the option lives (headless core Step 3);
    boards that exist mirror the change from the state notification.
    Reported from the operation's own answer rather than assumed: the
    accepted key set is the schema's and Actions is the one that consults
    it, so a rejection there must not come back to the client as "OK". The
    legacy route's error string is this layer's contract.
    """
    if data is not None and not isinstance(data, dict):
        raise InvalidInput("body must be a JSON object")
    option = (data or {}).get("option")
    if isinstance(option, (list, dict)):
        # An unhashable key would fail the lookup with a 500: the same
        # answer as an unknown key, nothing written. Other values (int,
        # bool, ...) go to SetDisplayOption as before.
        return f"ERROR: unknown display option {option}"
    if not AutonaActions.instance.SetDisplayOption(
            option, bool((data or {}).get("value"))):
        return f"ERROR: unknown display option {option}"
    return "OK"


def set_scores(scoreboard, team1, team2):
    # The v1 score:set: both *state* teams in one save cycle. Pure state, so
    # no GUI hop: the board follows from the state notification.
    with StateManager.SaveBlock():
        AutonaActions.instance.SetScore(scoreboard, 1, team1)
        AutonaActions.instance.SetScore(scoreboard, 2, team2)
    return "OK"


def apply_changes(scoreboard):
    # 反映: publish the board's pending (held) edits -- the commit the
    # desktop 反映 button / hotkey performs. Pure state.
    AutonaActions.instance.ApplyChanges(scoreboard)
    return "OK"


def start_next(scoreboard):
    """Put the match prepared for board 1/2 on it and publish it
    (NextMatchService.Start): None, or that service's refusal (nothing
    written)."""
    return boardHost.Run(lambda: NextMatchService(_board(scoreboard)).Start())


def discard_changes(scoreboard):
    """Discard the board's draft, serialized with set loads and swaps."""
    def run():
        board = _board(scoreboard)
        setKey = f"score.{board}.set_id"
        # A discarded set load may still be fetching its players. Invalidate
        # that request and its poll, but leave an unchanged follow running.
        pendingSet = (StateManager.HasPendingAt(setKey)
                      and StateManager.Get(setKey) is not None)
        if AutonaActions.instance.DiscardChanges(board) and pendingSet:
            SetFollowService.ForgetBoard(board)
            SetFollowService.changes.notify(board)
        return "OK"

    return boardHost.Run(run)


# ── readers ──────────────────────────────────────────────────────────────
# The game asset readers read the Qt-free catalog (ADR-005 S1b), each
# payload from one reference the catalog takes once, so a load or rescan
# landing mid-request cannot mix two of them.

def get_games():
    return GameAssetCatalog.instance.GamesPayload()


def get_current_game():
    return StateManager.Get("game")


def get_match_names():
    return {
        "match": AutonaLocaleHelper.matchNames,
        "phase": AutonaLocaleHelper.phaseNames
    }


def get_match_name_candidates(board=None):
    # What board `board`'s three editable combos offer, in their order
    # (without their blank first row): on boards 1/2 the loaded tournament's
    # pools and entrant rounds too, on the crew board -- and with no board --
    # the terms alone (core's MatchNameCandidates, ADR-005 S4x).
    return MatchNameCandidates.instance.Candidates(board)


def get_characters():
    return GameAssetCatalog.instance.CharactersPayload()


def get_variants():
    return GameAssetCatalog.instance.VariantsPayload()


def get_comms():
    return StateManager.Get("commentary")


def get_states(countryCode: str):
    # The country catalog, read on the calling thread (ADR-005 S1c). Each
    # region comes with its flag `asset`.
    return CountryCatalog.instance.States(countryCode)


def get_countries():
    # The country combo's rows, custom flags last (ADR-005 S4i: the Top 8
    # page's country picker), read on the calling thread like get_states.
    return CountryCatalog.instance.CountriesPayload()


def get_sets(args):
    provider = AutonaTournamentDataProvider.instance.GetProvider()
    if provider is None:
        return []
    if args.get('getFinished') is not None:
        return provider.GetMatches(getFinished=True)
    return provider.GetMatches(getFinished=False)


def get_match(setId=None):
    provider = AutonaTournamentDataProvider.instance.GetProvider()
    # No tournament loaded (no provider): AttributeError, the route's 500 as
    # it always was -- looked up before the id is read, so that answer does
    # not depend on the id.
    getMatch = provider.GetMatch
    try:
        sid = SetId(setId)
    except ValueError:
        raise InvalidInput(
            "setId must be an integer or a Hivee match id") from None
    return getMatch(setId=sid)


def SetId(setId):
    """A set id as the provider takes it: start.gg's are numbers (an int,
    as they always were), a Hivee match's a uuid string (lower case).
    ValueError for anything else."""
    text = str(setId).strip()
    if HiveeUrl.IsMatchId(text):
        return text.lower()
    return int(text)


def get_playerdb():
    # Same rule as the desktop name completers: only the loaded
    # tournament's entrants when one is loaded, the whole DB otherwise.
    # A page asks for it when it needs the list (`playerdb_changed` tells it
    # that the one it has is old). A deep copy taken under the DB's lock: the
    # entrants worker and the model build change player dicts in place, and
    # this is serialised (Flask / Socket.IO) after the lock is released.
    return PlayerDB.instance.TournamentPlayers()


# ── the player list (ADR-005 S4m) ────────────────────────────────────────
# core's PlayerDirectory, on the calling thread. A save is not run on the
# board host: nothing here touches a slot, and the database's write goes with
# no lock held (PlayerService.SaveRecordToDB).

def get_players():
    """{"game", "players"}: the codename the rows' mains are of, and the rows."""
    return PlayerDirectory.Registered()


def get_player_entrants():
    """{"game", "entrants"}, as get_players."""
    return PlayerDirectory.Entrants()


def save_player(fields):
    """{"key", "created"}, or what PlayerDirectory.Save refused."""
    return PlayerDirectory.Save(fields)


def delete_player(key):
    return PlayerDirectory.Delete(key)


# ── the caster line-up (ADR-005 S3e-2) ───────────────────────────────────
# core's CommentaryService, on the calling thread: no panel is built to
# serve them (the Commentary panel renders the state when it exists). The
# caster number arrives 1-based, as the route has it.

def _caster_slot(index):
    """The caster slot for a 1-based caster number, or None. A number that
    is not one raises (InvalidInput, a ValueError), as the operations always
    did; anything that is not a string or a number still raises TypeError."""
    try:
        slot = int(index)
    except ValueError:
        raise InvalidInput("caster must be a number") from None
    if not 1 <= slot <= len(comms.SLOTS):
        return None
    return str(slot)


def set_commentary_data(index, data):
    slot = _caster_slot(index)
    if slot is None:
        return f"ERROR : index must be 1..{len(comms.SLOTS)}"
    # A `data` that is not a dict is ignored (logged), and still "OK": the
    # answer has never depended on it.
    CommentaryService.ApplyPlayerData(slot, data)
    return "OK"


def load_commentator_from_tag(index, tag, no_mains=False):
    # `no_mains` is accepted for the route's sake; casters carry no
    # characters. "OK" once the caster is filled, "ERROR" when the local
    # player DB has no such tag -- until S3e-2 both answered None (the
    # legacy route a 500, the Socket.IO ack null), and the range checked
    # was 1..8 against twelve slots.
    slot = _caster_slot(index)
    if slot is None:
        return f"ERROR : index must be 1..{len(comms.SLOTS)}"
    if not CommentaryService.LoadFromTag(slot, tag):
        return "ERROR"
    return "OK"


# The Commentary page's (ADR-005 S4b): the core operations the page
# asks for, one each. The v1 routes validate; these apply. Slots are
# CommentaryModel.SLOTS strings ("1".."12").

def get_commentary_options():
    """What the page offers: the role candidates (free text; only
    suggestions), the icon stems with their labels, the slots and how many
    may be shown. From core's constants, so the page holds no copy."""
    return {
        "roles": list(comms.ROLES),
        "icons": [{"id": stem, "label": label}
                  for stem, label in comms.ICONS.items()],
        "slots": list(comms.SLOTS),
        "maxDisplay": comms.MAX_DISPLAY,
    }


def get_commentary_roster():
    return CommentaryRoster.List()


def save_caster_profile(data):
    return CommentaryRoster.Save(data)


def delete_caster_profile(key):
    return CommentaryRoster.Delete(key)


def update_caster(slot, fields):
    """Write `fields` (field -> value, already validated) to caster `slot`
    in one save cycle. False, writing none of them, when they would show a
    caster past MAX_DISPLAY others; True otherwise (an unchanged field is
    not written, as in the panel).

    The lock is taken before the save block (pitfalls #17): the
    publish that closes the block then runs in the same hold, so no other
    thread's write joins this cycle between these writes and their
    publish. The check and the writes hold the lock together, so two
    requests showing a caster at once cannot both pass the check past
    MAX_DISPLAY."""
    with StateManager.lock:
        with StateManager.SaveBlock():
            if fields.get("display") and not CommentaryService.CanShow(slot):
                return False
            for field, value in fields.items():
                CommentaryService.SetField(slot, field, value)
    return True


def reorder_casters(order):
    return CommentaryService.Reorder(order)


def apply_caster_player(slot, data):
    return CommentaryService.ApplyPlayerData(slot, data)


# ── the panels' layout selection and colours (ADR-005 S4b) ─────────────
# Settings, not state: what the Qt panels keep in settings.json, under the
# same keys and in the same form.

def get_selected_layout(kind):
    return LayoutCatalog.SelectedLayout(kind)


def select_layout(kind, layoutId):
    return LayoutCatalog.SelectLayout(kind, layoutId)


def get_board_files():
    return LayoutCatalog.BoardFiles()


def reveal_board_file(target, designId=None):
    return LayoutCatalog.RevealBoardFile(target, designId)


# ── The layout kit (ADR-008 D2) ──────────────────────────────────────────
# The design lists' "make a new design", "copy for an AI" and "open the
# folder": core's LayoutKit / LayoutCatalog, in both shells, on the calling
# thread (layout/, no state). Their v1 routes are WebAccess.SHELL, the shared
# view's own fetches.

def create_layout(kind, name, displayName=None):
    return LayoutKit.NewDesign(kind, name, displayName)


def get_layout_ai_prompt(kind):
    return LayoutKit.AiPrompt(kind)


def reveal_layout_folder(layoutId):
    return LayoutCatalog.RevealLayoutFolder(layoutId)


def reveal_layouts_folder():
    return LayoutCatalog.RevealRoot()


def set_feature_colors(feature, colors):
    """Set one feature's theme / accent colours (ColorService kind ->
    "#rrggbb"), both in one save cycle when both come -- the Qt card's
    "match the tournament" writes the two."""
    with StateManager.SaveBlock():
        for kind, color in colors.items():
            ColorService.SetFeatureColor(feature, kind, color)


# ── 統計情報表示設定 (ADR-005 S4l) ─────────────────────────────────────
# The Stats Display Settings page's: core's StatsOverlays (the table and the
# kept selection, settings.json) and the Companion macro's request.

STATS_REFRESH_METHOD = "POST"
STATS_REFRESH_PATH = "/scoreboards/1/stats:refresh"


def get_stats_overlays():
    from .Helpers.AutonaNetworkHelper import GetLocalIP
    from .AutonaWebServer import WebServer
    # What the server really listens on (a change in the settings takes
    # effect at the next start); the settings only when none runs.
    port, lan = WebServer.Serving()
    host = GetLocalIP() if lan else "127.0.0.1"
    return {
        "overlays": StatsOverlays.Overlays(),
        "selected": StatsOverlays.Selected(),
        # Built here, not by the page: only the server knows the LAN IP.
        "refresh": {
            "method": STATS_REFRESH_METHOD,
            "path": STATS_REFRESH_PATH,
            "url": f"http://{host}:{port}/api/v1"
                   + STATS_REFRESH_PATH,
        },
    }


def select_stats_overlay(key):
    return StatsOverlays.Select(key)


# ── 設定 (ADR-005 S4ae) ──────────────────────────────────────────────────
# The settings page's: core's AppSettings (the general switches and colours,
# the web server's port and LAN access, the languages) and HotkeyRules, in
# both shells, on the calling thread (settings.json, no board but for
# apply_immediately: update_general_settings). A hotkey
# save re-registers through StateManagerBridge.hotkeys_changed where a shell
# registers them (the desktop's, bootstrap_gui()). The v1 routes answer the
# refusals; these apply.

def get_settings():
    """{"general", "network", "language", "hotkeys", "defaults", ...}: an
    allow-list (AppSettings.Describe + HotkeyRules.Describe, the hotkey
    switch's default in defaults.hotkeys), never the access token."""
    described = AppSettings.instance.Describe()
    return dict(described,
                defaults=dict(described["defaults"],
                              hotkeys=HotkeyRules.Defaults()),
                hotkeys=HotkeyRules.Describe())


def update_general_settings(fields):
    """AppSettings.UpdateGeneral. With `apply_immediately` among the fields,
    the save and the boards' switch are one board operation: refused whole at
    shutdown, and no other board operation falls between the two. The boards
    follow even when nothing was written: a launch that could not read
    settings.json held them whatever it says."""
    if not isinstance(fields, dict) or "apply_immediately" not in fields:
        return AppSettings.instance.UpdateGeneral(fields)

    def run():
        refusal, written = AppSettings.instance.UpdateGeneral(fields)
        if refusal is None:
            AutonaActions.instance.FollowApplySetting()
        return refusal, written

    return boardHost.Run(run)


def update_network_settings(fields):
    return AppSettings.instance.UpdateNetwork(fields)


def update_language_settings(fields):
    return AppSettings.instance.UpdateLanguage(fields)


def update_hotkey_settings(enabled=None, keys=None):
    return HotkeyRules.Update(enabled=enabled, keys=keys)


# ── The guides (ADR-005 S-final SF-3a) ───────────────────────────────────
# What the API / Companion / OBS guide pages read (SF-4a-2; the Qt windows
# read it for themselves until then): core's API catalogue, where the
# server and its out/ files are, and the access token (SF-4a-1: its routes
# are WebAccess.SHELL, the shared view's own fetches only). Both shells,
# the calling thread.

def get_api_catalog():
    return ApiCatalog.Payload()


def get_access_token():
    """The access token in use ("" when there is none to use), as the API
    page shows it: WebAccess.Token()."""
    return WebAccess.Token()


def regenerate_access_token():
    """Replace the access token, as the API page's button does:
    ``(token, issued)``. ``issued`` is False when none was issued (settings
    .json could not be read at launch and still cannot be opened) -- the
    token is then the old one, still in use."""
    before = WebAccess.TokenGeneration()
    token = WebAccess.RegenerateToken()
    return token, WebAccess.TokenGeneration() != before


def get_shell_session():
    """The shell request's ticket (ADR-005 S-final SF-5a-1): what the shared
    view's page puts in its window.open of /web/shell-request
    (WebAccess.IssueShellTicket; issued by the first call). Its route is
    WebAccess.SHELL, so only the shared view's own fetches get here, and
    the headless app never does."""
    return WebAccess.IssueShellTicket()


def get_connection():
    """What the guide pages show of the server and its files.

    `port` / `lan` are WebServer.Serving() (what it is bound with; the
    settings while none runs) and `lanAtRestart` WebServer.LanOnAtRestart()
    (LAN access saved as on while the running server is this PC's only: the
    pages' "takes effect after a restart"). `baseUrl` is the API's at the
    address user-facing URLs advertise (this PC's LAN IP with LAN access,
    else the loopback; the API and Companion pages'), `localBaseUrl` the
    loopback's (the OBS page's: OBS runs on this PC). `outDir` is out/'s
    absolute path (the OBS page's watch files are below it) and
    `pathSeparator` the one to join them with."""
    from .Helpers.AutonaNetworkHelper import GetWebServerHost
    from .AutonaWebServer import WebServer
    # One reading for the port and the host (GetWebServerHost, given this
    # reading's LAN access).
    port, lan = WebServer.Serving()
    return {
        "port": port,
        "lan": lan,
        "lanAtRestart": WebServer.LanOnAtRestart(),
        "baseUrl": f"http://{GetWebServerHost(lan)}:{port}/api/v1",
        "localBaseUrl": f"http://127.0.0.1:{port}/api/v1",
        "outDir": os.path.normpath(os.path.abspath("./out")),
        "pathSeparator": os.sep,
    }


# ── Game asset packs (ADR-005 S-final SF-3b / SF-4b-1) ───────────────────
# What the "Add game assets" window shows and does, for the page that
# replaces it (SF-4b): core's AssetPackService, in both shells, on the
# calling thread (the list may fetch the index there: the network; an upload
# is read there). The v1 routes validate and confirm; these call core.

def get_asset_packs(refresh=False):
    return AssetPackService.instance.Packs(fetch=True, refresh=refresh)


def get_assets_job():
    return AssetPackService.instance.Job()


def upload_assets_zip(stream, length, fileName):
    """(id, games, conflicts) of the ZIP read from ``stream``: core holds
    it (AssetPackService.ReceiveUpload)."""
    return AssetPackService.instance.ReceiveUpload(stream, length, fileName)


def asset_upload_games(uploadId):
    return AssetPackService.instance.UploadGames(uploadId)


def drop_asset_upload(uploadId):
    return AssetPackService.instance.DropUpload(uploadId)


def import_asset_upload(uploadId, overwrite):
    return AssetPackService.instance.ImportUpload(uploadId, overwrite)


# The folder the shell's pickFolder held (SF-5a-2): named by its id only.
def asset_folder_pick_games(pick):
    return AssetPackService.instance.FolderPickGames(pick)


def import_asset_folder_pick(pick, overwrite):
    return AssetPackService.instance.ImportFolderPick(pick, overwrite)


def install_asset_packs(game, packs):
    # The cached index (the page has listed the packs from it): no fetch on
    # a write.
    return AssetPackService.instance.Install(game, packs, fetch=False)


def cancel_assets_job(revision):
    return AssetPackService.instance.Cancel(revision)


def reveal_games_folder():
    return assets.RevealGamesFolder()


# ── The archive clipper (ADR-006 A1) ────────────────────────────────────
# Its jobs: core's ArchiveJobService, in both shells, on the calling thread
# (the status and a start may probe the worker there: a child process, one
# probe of up to 8 s at most). Not the StateManager's (ADR-006 D6). The v1
# routes map its refusals.

def get_archive_status(refresh=False):
    return ArchiveJobService.instance.Status(refresh=refresh)


def update_archive_settings(body):
    """The page's settings, {"work_dir"?, "thumbnail_background"?} (ADR-006
    A6: what a set's thumbnail is drawn on) -> the status."""
    ArchiveJobService.instance.UpdateSettings(body)
    return ArchiveJobService.instance.Status()


def get_archive_jobs():
    return ArchiveJobService.instance.Jobs()


def create_archive_job(source, results, event):
    return ArchiveJobService.instance.Create(source, results, event)


def get_archive_job(jobId):
    """(Job, the parsed out/sets.json or None)."""
    return ArchiveJobService.instance.Job(jobId)


def cancel_archive_job(jobId):
    return ArchiveJobService.instance.Cancel(jobId)


def resume_archive_job(jobId):
    return ArchiveJobService.instance.Resume(jobId)


def reanalyze_archive_job(jobId, results):
    """Run the job's analysis again with `results` (results:prepare's): the
    split and the names redone from the worker's cache."""
    return ArchiveJobService.instance.Reanalyze(jobId, results)


def redetect_archive_job(jobId):
    """Repeat video detection on this job, keeping its results."""
    return ArchiveJobService.instance.Redetect(jobId)


def get_archive_video(jobId):
    """(path, type) of the video the job was run on (ADR-006 A3)."""
    return ArchiveJobService.instance.VideoFile(jobId)


def get_archive_preview(jobId, start, audio):
    return ArchiveJobService.instance.Preview(jobId, start, audio)


def get_archive_frame(jobId, number):
    """(path, type) of set `number`'s background frame (ADR-006 A3)."""
    return ArchiveJobService.instance.FrameFile(jobId, number)


def get_archive_review(jobId):
    """The job's review (ADR-006 A4: confirmed, IN / OUT, which result)."""
    return ArchiveJobService.instance.Review(jobId)


def get_archive_chapters(jobId, opening=None):
    """The YouTube chapters of the job's whole stream, from its confirmed
    sets."""
    return ArchiveJobService.instance.Chapters(jobId, opening)


def save_archive_review(jobId, review):
    return ArchiveJobService.instance.SaveReview(jobId, review)


def export_archive_job(jobId):
    """Cut the job's confirmed sets (the worker's export, ADR-006 A4)."""
    return ArchiveJobService.instance.StartExport(jobId)


def prepare_archive_results(body):
    """A job's results with their characters (ADR-006 A5): core's
    ArchiveResults, given start.gg's fetch of an event's completed sets (the
    provider's: core does not reach it). On the calling thread; a start.gg
    event waits for start.gg there."""
    return ArchiveResults.Prepare(body, fetchEvent=FetchEventResults)


def get_archive_match_logs():
    """The match log's days, their tournaments and records (ADR-006 A5)."""
    return ArchiveResults.Days()


def get_archive_characters(game):
    """The skins of scanned game `game`'s characters, each with its icon
    (ADR-006 A6: the colours a set's thumbnail may draw them in; the set's
    game, not necessarily the loaded one)."""
    return GameAssetCatalog.instance.GameCharacterSkins(game)


def get_archive_templates():
    """The title templates, in the worker's order (ADR-006 A6)."""
    return ArchiveJobService.instance.Templates()


def get_archive_template(templateId):
    return ArchiveJobService.instance.Template(templateId)


def save_archive_template(templateId, template):
    return ArchiveJobService.instance.SaveTemplate(templateId, template)


def duplicate_archive_template(templateId):
    return ArchiveJobService.instance.DuplicateTemplate(templateId)


def delete_archive_template(templateId):
    return ArchiveJobService.instance.DeleteTemplate(templateId)


def preview_archive_titles(jobId, template):
    """The titles a template makes for the job's sets (the worker's titles,
    on the calling thread: within 12 s with the probe, one at a time)."""
    return ArchiveJobService.instance.PreviewTitles(jobId, template)


def generate_archive_thumbs(jobId):
    """Draw the job's confirmed sets' thumbnails (ADR-006 A6) with the
    shell's image renderer: only a shell with one can (NotAvailable: 503)."""
    if startImageRender is None:
        raise NotAvailable()
    return ArchiveJobService.instance.StartThumbs(jobId)


def get_archive_thumb(jobId, number):
    """(path, type) of set `number`'s thumbnail (ADR-006 A6)."""
    return ArchiveJobService.instance.ThumbFile(jobId, number)


def get_archive_worker(refresh=False):
    """The worker's install (ADR-006 A7): the installed version, the latest
    release, the install's state (ArchiveWorkerInstaller.Snapshot; the
    check runs in the background)."""
    return ArchiveWorkerInstaller.instance.Snapshot(refresh=refresh)


def install_archive_worker(version):
    """Install the latest release, shown as `version` -> the install's
    state. Raises ArchiveWorkerInstaller's InstallerError."""
    return ArchiveWorkerInstaller.instance.Install(version)


def cancel_archive_worker_install(revision):
    return ArchiveWorkerInstaller.instance.Cancel(revision)


# ── 配信設定 (ADR-005 S4e) ─────────────────────────────────────────────
# The Setup page's stream cards': core's StreamService (and AutonaActions for the two
# state fields), in both shells, on the calling thread -- there is no board.
# The v1 routes validate; these apply.

def update_stream(fields):
    """Write the stream destination and / or the broadcast title (`url` /
    `title` -> str, already validated) in one save cycle. The lock before
    the save block, as update_caster takes it (pitfalls #17)."""
    with StateManager.lock:
        with StateManager.SaveBlock():
            if "url" in fields:
                AutonaActions.instance.SetStreamUrl(fields["url"])
            if "title" in fields:
                AutonaActions.instance.SetStreamTitle(fields["title"])


def get_stream_channels():
    return StreamService.instance.Channels()


def add_stream_channel(name, url):
    return StreamService.instance.AddChannel(name, url)


def update_stream_channel(index, name, url):
    return StreamService.instance.UpdateChannel(index, name, url)


def delete_stream_channel(index):
    return StreamService.instance.DeleteChannel(index)


def import_stream_org_asset(kind, data):
    return StreamService.instance.ImportOrgAsset(kind, data)


def reset_stream_org_assets():
    StreamService.instance.ResetOrgAssets()


def get_stream_thumbnail_options():
    return StreamService.instance.ThumbnailOptions()


def set_stream_thumbnail_options(changes):
    return StreamService.instance.SetThumbnailOptions(changes)


def generate_stream_thumbnail():
    return StreamService.instance.GenerateThumbnail()


# ── the match thumbnail (ADR-005 S4o) ────────────────────────────────────

def describe_thumbnail():
    """The settings, the game they are for, the templates, the video title
    and whether this shell can draw (canRender)."""
    return dict(ThumbnailService.instance.Describe(),
                canRender=startImageRender is not None)


def get_thumbnail_settings():
    return ThumbnailService.instance.Settings()


def update_thumbnail_settings(changes):
    return ThumbnailService.instance.Update(changes)


def reset_thumbnail_settings():
    ThumbnailService.instance.Reset()


def import_thumbnail_background(data):
    return ThumbnailService.instance.ImportBackground(data)


def preview_thumbnail():
    """Draw the preview image in the background: the revision of the run that
    will. Only a shell with a renderer can (NotAvailable: 503)."""
    if startImageRender is None:
        raise NotAvailable()
    return ThumbnailService.instance.Preview()


def generate_thumbnail(board=1):
    """Draw and save board `board`'s (1 / 2) thumbnail in the background: the
    revision of the run that will, or BUSY. Only a shell with a renderer can
    (NotAvailable: 503)."""
    if startImageRender is None:
        raise NotAvailable()
    return ThumbnailService.instance.Generate(board)


def get_thumbnail_preview():
    """The preview image's bytes (a PNG); None while there is none."""
    return ThumbnailService.instance.PreviewImage()


def get_thumbnail_payload():
    """What the page's live preview of the template draws
    (ThumbnailService.PreviewPayload). No renderer needed: the browser draws
    it, so a headless shell answers too."""
    return ThumbnailService.instance.PreviewPayload(
        games=GameAssetCatalog.instance)


# ── the tournament result (ADR-005 S4q) ──────────────────────────────────

def describe_result():
    """What the page shows (ResultService.Describe) and whether this shell can
    draw (canRender)."""
    return dict(ResultService.instance.Describe(),
                canRender=startImageRender is not None)


def get_result_post():
    return ResultService.instance.PostText()


def get_result_layout():
    return ResultService.instance.Layout()


def set_result_layout(layout):
    return ResultService.instance.SetLayout(layout)


def get_result_count():
    entries = results.LayoutEntries()
    return results.ShownCount(ResultService.instance.Layout(entries), entries)


def set_result_config(fields):
    """Some of {"layout", "count"} saved, the layout first, the count checked
    against the layout it will be drawn on (ResultService.CountFits). None
    when written; else the field refused ("layout" | "count", and the most a
    count may be), nothing written."""
    service = ResultService.instance
    entries = results.LayoutEntries()
    layout = fields["layout"] if "layout" in fields else service.Layout(entries)
    if "layout" in fields and (not isinstance(layout, str)
                               or layout not in entries):
        return "layout", None
    if "count" in fields \
            and not results.CountFits(fields["count"], layout, entries):
        return "count", results.CountLimit(layout, entries)
    if "layout" in fields:
        service.SetLayout(layout, entries)
    if "count" in fields:
        service.SetCount(fields["count"], layout, entries)
    return None


def update_result_player(slot, fields):
    return results.UpdatePlayer(slot, fields)


def update_result_team(slot, fields):
    return results.UpdateTeam(slot, fields)


def reorder_result(kind, order):
    return results.Reorder(kind, order)


def clear_result(kind):
    return results.Clear(kind)


def load_result_standings(confirmed):
    return ResultService.instance.LoadStandings(confirmed)


def save_result_to_db():
    return ResultService.instance.SaveToDb()


def preview_result():
    """Draw the preview image in the background: the revision of the run that
    will. Only a shell with a renderer can (NotAvailable: 503)."""
    if startImageRender is None:
        raise NotAvailable()
    return ResultService.instance.Preview()


def generate_result():
    """Draw and save the result in the background: the revision of the run
    that will, BUSY or NO_DATA. Only a shell with a renderer can (NotAvailable:
    503)."""
    if startImageRender is None:
        raise NotAvailable()
    return ResultService.instance.Generate()


def get_result_preview():
    """The preview image's bytes (a PNG); None while there is none."""
    return ResultService.instance.PreviewImage()


def get_result_payload():
    """What the page's live preview of the layout draws
    (ResultService.PreviewPayload). No renderer needed: the browser draws
    it, so a headless shell answers too."""
    return ResultService.instance.PreviewPayload(
        games=GameAssetCatalog.instance)


def start_image_render(kind, payload, done):
    """Hand an image to the shell's renderer (`render` of core's
    ThumbnailService and ResultService). Waits for the GUI thread to take it,
    not for the image."""
    if startImageRender is None:
        raise NotAvailable()
    return _on_gui_thread(lambda: startImageRender(kind, payload, done),
                          "the image render")


# ── the tournament ───────────────────────────────────────────────────────

def load_tournament(url=None):
    """Set the tournament at `url`, or clear it when empty (the legacy
    route and Socket.IO). Through core's TournamentService (ADR-005 S4f),
    like every other entrance: the URL normalised and saved there, the
    loaded URL not re-fetched, the media not fetched, and a clear forgets
    the selected game. A URL that is not a start.gg event / admin URL
    changes nothing (it used to be saved and then load no tournament).
    "OK" whichever it was, as it always answered; on the GUI thread the
    load is done when this returns."""
    # As it was asked for: an old Hivee overlay URL pasted again carries
    # its token (core/HiveeUrl.py).
    logger.info(f"Tournament URL requested: {HiveeUrl.Mask(url)}")
    if url is None or url == "":
        TournamentService.instance.ClearTournament()
        return "OK"
    TournamentService.instance.SetTournament(url)
    return "OK"


def set_tournament(url, force=False, fetchMedia=False):
    """v1's POST /tournament (ADR-005 S4g): set the tournament at `url` (a
    start.gg event / admin URL, already checked), the loaded URL re-fetched
    only with `force`, its icon / banner fetched once loaded with
    `fetchMedia`; or clear it when `url` is empty. On the calling thread,
    which publishes the request's tournamentInfo.load before this returns
    (the load itself runs on the main thread). Its revision -- or a later
    request's, when another one came in between: the one whose result the
    state then shows anyway."""
    # As it was asked for: an old Hivee overlay URL pasted again carries
    # its token (core/HiveeUrl.py).
    logger.info(f"Tournament URL requested: {HiveeUrl.Mask(url)}")
    if not url:
        TournamentService.instance.ClearTournament()
    else:
        TournamentService.instance.SetTournament(
            url, force=force, fetchMedia=fetchMedia)
    return TournamentService.Load()["revision"]


def clear_tournament():
    """Unload the tournament (v1's DELETE /tournament, ADR-005 S4g): core's
    ClearTournament, which forgets the selected game too. The revision of
    tournamentInfo.load it was published at, as set_tournament's."""
    TournamentService.instance.ClearTournament()
    return TournamentService.Load()["revision"]


def get_tournament():
    """The tournament URL last set, whether a provider is there, and how
    the newest set / clear is going: tournamentInfo.url / load as published
    (TournamentService.Load()). `loaded` is the provider's presence, not a
    load that worked (S4g review L6): a tournament whose load failed has
    one too -- `status` tells how it went. `hiveeKey`: whether a community
    API key is saved for the URL's Hivee site ({"origin", "configured"};
    None when the URL is no Hivee one) -- never the key."""
    return {
        "url": TournamentService.TournamentUrl(),
        "loaded": AutonaTournamentDataProvider.instance.GetProvider()
        is not None,
        **TournamentService.Load(),
        "hiveeKey": TournamentService.HiveeKeyStatus(),
    }


def set_hivee_key(key):
    """v1's PUT /tournament/hivee-key: save `key` as the API key of the
    tournament URL's Hivee site and load the tournament again with it
    (TournamentService.SetHiveeKey's answer). Never logged."""
    return TournamentService.instance.SetHiveeKey(key)


def clear_hivee_key():
    """v1's DELETE /tournament/hivee-key (TournamentService.ClearHiveeKey's
    answer)."""
    return TournamentService.instance.ClearHiveeKey()


def update_tournament_info(fields):
    """Write some of the six fields (v1 field name -> value, already
    validated: the three texts, numEntrants, startAtDate, and the 表示大会名)
    in one save cycle, through TournamentInfoService. The lock before the save
    block, as update_stream takes it (pitfalls #17). False, with nothing
    written, when the day cannot be made a time on this PC
    (TournamentInfoService.SetDate): checked first. The 表示大会名 goes last,
    whatever the request's order: a tournament name in the same request may
    carry over into it (FollowDisplayName), and what was asked for wins."""
    service = TournamentInfoService.instance
    with StateManager.lock:
        day = fields.get(schema.TOURNAMENT_START_AT_DATE_KEY)
        if day is not None and service.DayTime(day) is None:
            return False
        with StateManager.SaveBlock():
            for field, value in fields.items():
                if field in schema.TOURNAMENT_TEXT_FIELDS:
                    service.SetTextField(field, value)
                elif field in schema.TOURNAMENT_NUMBER_FIELDS:
                    service.SetNumberField(field, value)
                elif field == schema.TOURNAMENT_START_AT_DATE_KEY:
                    service.SetDate(schema.TOURNAMENT_START_AT_KEY, value)
            if schema.TOURNAMENT_DISPLAY_NAME_KEY in fields:
                service.SetDisplayName(
                    fields[schema.TOURNAMENT_DISPLAY_NAME_KEY])
    return True


def import_tournament_media(kind, data):
    return TournamentMediaService.instance.ImportMedia(kind, data)


def reset_tournament_media():
    return TournamentMediaService.instance.ResetMedia()


def fetch_tournament_media():
    return TournamentMediaService.instance.FetchMedia()


def set_tournament_colors(colors):
    """Set the tournament's theme / accent colours (ColorService kind ->
    "#rrggbb"), both in one save cycle when both come. Each clears the
    feature overrides that followed it (SetTournamentColor's cascade), as
    the Qt card did."""
    with StateManager.SaveBlock():
        for kind, color in colors.items():
            ColorService.SetTournamentColor(kind, color)


def update_bracket(done=None):
    """Re-import the Top 8 from Start.gg (core: Top8Service, ADR-005 S3e-8).

    Starts the import on the provider's worker and returns at once, in
    either shell (no panel is involved; the Top 8 page renders it). Answers
    what RefreshFromProvider answers (``Top8Service.STARTED`` / ``BUSY`` /
    ``NO_TOURNAMENT``): /api/v1 maps it to 202 / 409; the legacy route and
    the Socket.IO event answer "OK" whichever it was, as they always did.
    `done()` as in RefreshFromProvider.
    """
    return Top8Service.RefreshFromProvider(done=done)


# ── The tournament's match list (ADR-005 S4k) ────────────────────────────
# The Statistics page's この大会の試合一覧: core's AnalysisService, in both
# shells, on the calling thread. Its progress is the state's `analysis`;
# the rows are only read here (too many for the state, S4j decision 2).

def refresh_analysis():
    """Start fetching the loaded tournament's match list
    (AnalysisService.Refresh): ``analysis.STARTED`` / ``BUSY`` /
    ``NO_TOURNAMENT`` (also when the shell built no service). /api/v1 maps
    it to 202 / 409."""
    service = AnalysisService.instance
    if service is None:
        return analysis.NO_TOURNAMENT
    return service.Refresh()


def get_analysis():
    """`analysis`'s status, and the rows of the newest fetch that made them
    with the URL of the tournament they are from -- when that tournament is
    the one loaded now; else no rows and no URL. The service drops its rows
    when the tournament changes (Forget); comparing the URL as well keeps a
    reader from ever being handed another tournament's rows.

    The rows, the provider and the status are read in one hold of
    StateManager.lock: the service changes its rows and publishes
    `analysis` in one hold of it (_Publish / Forget), so the three are of
    the same moment -- not a fetch's rows with the status before it ended,
    or idle with the rows Forget is about to drop. The lock order is the
    service's: StateManager.lock, then its own (ResultRef). The rows are
    copied after the hold (a fetch's rows never change once made), so a
    large list does not stall every state write and delta while it is
    copied -- and not at all when they are another tournament's."""
    service = AnalysisService.instance
    with StateManager.lock:
        url, rows, _revision = (service.ResultRef() if service is not None
                                else ("", None, None))
        provider = AutonaTournamentDataProvider.instance.GetProvider()
        current = (getattr(provider, "url", None)
                   if provider is not None else None)
        status = AnalysisService.Progress()["status"]
    if not url or url != current:
        return {"status": status, "url": "", "rows": []}
    # Compared as the provider's own URL.
    return {"status": status, "url": url,
            "rows": copy.deepcopy(rows) if rows is not None else []}


# ── the set selection's lists (ADR-005 S4v) ──────────────────────────────
# core's SetSelectionService, in both shells, on the calling thread. Their
# progress is the state's `set_selection`; the rows are only read here. Which
# set is then loaded and which station followed is below ("set loading and
# following").

def refresh_tournament_phases():
    """Start fetching the tournament's phases (selection.STARTED / BUSY /
    NO_TOURNAMENT, also when the shell built no service). /api/v1 maps it to
    202 / 409."""
    service = SetSelectionService.instance
    if service is None:
        return selection.NO_TOURNAMENT
    return service.RefreshPhases()


def refresh_tournament_stations():
    """Start fetching the tournament's stations and streams, likewise."""
    service = SetSelectionService.instance
    if service is None:
        return selection.NO_TOURNAMENT
    return service.RefreshStations()


def refresh_tournament_sets(phase=None, finished=False):
    """Start fetching the set list of `phase`: those, or PHASE_REQUIRED /
    UNKNOWN_PHASE (SetSelectionService.RefreshSets)."""
    service = SetSelectionService.instance
    if service is None:
        return selection.NO_TOURNAMENT
    return service.RefreshSets(phase, finished)


def cancel_tournament_sets():
    """Stop the set list's fetch: whether one was running."""
    service = SetSelectionService.instance
    return service is not None and service.CancelSets()


def _get_selection_list(kind):
    """List `kind`'s status and rows -- the rows, with when they were fetched,
    only when they are of the tournament loaded now. Read in one hold of
    StateManager.lock, as get_analysis' are: the service changes its rows and
    publishes their status in one hold of it."""
    service = SetSelectionService.instance
    with StateManager.lock:
        result = service.Result(kind) if service is not None else None
        provider = AutonaTournamentDataProvider.instance.GetProvider()
        current = (getattr(provider, "url", None)
                   if provider is not None else None)
        status = SetSelectionService.Progress(kind)["status"]
    if result is None or not result["url"] or result["url"] != current:
        return {"status": status, "url": "", "fetchedAt": None, "rows": [],
                "query": None}
    # Compared as the provider's own URL.
    return {"status": status, "url": result["url"],
            "fetchedAt": result["fetchedAt"], "rows": result["rows"],
            "query": result["query"]}


def get_tournament_phases():
    answer = _get_selection_list(selection.PHASES)
    del answer["query"]
    return answer


def get_tournament_stations():
    answer = _get_selection_list(selection.STATIONS)
    del answer["query"]
    return answer


def get_tournament_sets():
    """As the others, and the `query` the rows were asked for: the window's
    cache brings back its phase and its checkbox with its rows."""
    return _get_selection_list(selection.SETS)


# ── Top 8 (ADR-005 S4i) ──────────────────────────────────────────────────
# The Top 8 page's: core's Top8Service, in both shells, on the calling
# thread -- there is no board. The v1 routes validate the shapes; these
# apply.

def update_top8_player(slot, fields):
    """Write some of one Top 8 player's fields in one save cycle (core:
    Top8Service.UpdatePlayer): name / sponsor (str), country (a code -- a
    custom flag's name -- or None), character ((en_name, skin row,
    codename or None) or None), already shaped by the route. Every
    identifier is resolved against one reference to each catalog before
    anything is written; nothing is written when one names nothing or the
    character was picked on another game's list. Answers which
    (Top8Service.UNKNOWN_* / OTHER_GAME), else None."""
    return Top8Service.UpdatePlayer(slot, fields)


def set_top8_phase_label(text):
    """The overlay's caption; empty is the default ("TOP 8"). Answers what
    was published."""
    return Top8Service.SetPhaseLabel(text)


def apply_top8_scores(scores):
    """Apply some matches' scores ({match id: [s1, s2]}, already
    validated): a merge, the other matches kept (Top8Service.ApplyScores).
    Answers the matches published, or None when core refused them."""
    return Top8Service.ApplyScores(scores)


def reset_top8_scores():
    """Every score and result back to none (全リセット). Answers the
    matches published."""
    return Top8Service.ResetMatches()


# ── the game ─────────────────────────────────────────────────────────────

def set_game(data):
    # The legacy route's answer is "OK" once the load's attempt is over: the
    # game in the state with what follows it (the roster, its commit, the
    # pick) published -- or the attempt skipped or failed (logged),
    # answered "OK" too when this ran on the GUI thread, or not run because
    # the app is shutting down (that wait used to hang). A newer request
    # overtaking it: once that one's attempt is over. The synchronous load
    # below waits on the calling thread (ADR-005 S3f-4; this ran on the GUI
    # thread until then) for the loader (core's GameLoader), which does all
    # of it on its own thread (ADR-005 S-final SF-6c); what the load's
    # notification sets off on the main thread (the web push, the player
    # DB's refresh) is queued there and may come after the answer. Not
    # serialized with the board operations: one can run between the
    # selection and what follows it, as an async load always allowed.
    if not isinstance(data, dict):
        raise InvalidInput("body must be a JSON object")
    set_codename = data.get("codename")
    if set_codename not in GameAssetCatalog.instance.GameCodenames():
        return f"Could not find game {set_codename}"
    if loadGameByCodename is None:
        logger.error(f"no game loader registered; {set_codename} not loaded")
        return f"Could not find game {set_codename}"

    # By codename, not by its position in the scan, which the load would
    # re-read: a rescan in between could load another game.
    loadGameByCodename(
        set_codename, async_mode=False,
        # bool() keeps the truthiness the loader already applies; state gets a real bool
        mods_active=bool(data.get("mods_active", False)), mods_reload_mode=True)
    return "OK"


def load_game(codename, mods_active=False, done=None):
    """Start loading `codename` (reloading it if it is the loaded one) in
    the background (the shell's loader job: core's GameLoader, ADR-005
    S-final SF-6b).
    `done()` is called once the attempt is over, whichever way it went
    (/api/v1's in-progress flag)."""
    if loadGameByCodename is None:
        logger.error(f"no game loader registered; {codename} not loaded")
        if done is not None:
            done()
        return
    loadGameByCodename(
        codename, async_mode=True, mods_active=mods_active,
        mods_reload_mode=True, done=done)


def turn_mods_off():
    """Have the game the loader ends on loaded without its modded content,
    without waiting for it (a tournament newly loaded: what bootstrap_core()
    hands core's TournamentService; ADR-005 S-final SF-5b-1). The loader
    decides what to ask (its TurnModsOff: an intent it applies to what it
    loads next, ADR-005 S-final SF-6b).
    Read when called, as load_game reads its loader: the shells register it
    after bootstrap_core()."""
    if turnModsOff is None:
        logger.warning("no game loader registered; the mods stay as they are")
        return
    turnModsOff()


# ── the battle format (ADR-005 S4x) ──────────────────────────────────────

def get_battle_format():
    """{"format", "board", "nextBoard"}: the battle format in force ("singles"
    / "team" / "crew", AutonaActions.ResolveBattleFormat -- the legacy
    team_mode fallback included), the board it shows (ActiveBoard,
    /api/v1/health's activeBoard) and the board its next match is prepared on
    (None: the crew board has none). A setting: read on the calling
    thread."""
    actions = AutonaActions.instance
    fmt = actions.ResolveBattleFormat()
    board = AutonaActions.FORMAT_BOARDS[fmt]
    return {"format": fmt, "board": board,
            "nextBoard": AutonaActions.NEXT_BOARDS.get(board)}


def set_battle_format(fmt):
    """Switch the battle format (AutonaActions.SetBattleFormat, the sidebar's
    operation): True if it switched, False for the format in force (nothing
    written, nothing notified). ValueError for an unknown format, before
    anything is written. Run under the board lock, on the calling thread
    (the sidebar's switch too, ADR-005 S4ad), so two switches never
    interleave their check and their writes. The desktop's window hears of
    it through the bridge's battle_format_changed: queued to the GUI thread
    from another thread (on the GUI thread until S4ad, so it was shown
    before this returned)."""
    return boardHost.Run(lambda: AutonaActions.instance.SetBattleFormat(fmt))


# ═══════════════════════════════════════════════════════════════════════
# The S2 operations (see the module docstring)
# ═══════════════════════════════════════════════════════════════════════

def _parse_int(value, name):
    """int(value); a value that is not a number is InvalidInput (400). A
    TypeError (not a string or number) passes through, as it always did."""
    try:
        return int(value)
    except ValueError:
        raise InvalidInput(f"{name} must be an integer") from None


def set_route(scoreboard, bestOf=None, phase=None, pool=None, match=None,
              players=None, characters=None, losers=None, team=None,
              teamName=None):
    """The legacy scoreboard<n>-set route and the Socket.IO set event (and
    /api/v1's PATCH set): each field given, in the order below, on boards
    1/2 -- the crew board where it has the field. "OK".

    A board other than 1/2/3 has none of them: its set fields (best of,
    phase, pool, match, losers) and counts are refused before anything is
    written (NotAvailable: 503, legacy / Socket.IO / v1 alike), and a team
    name for it writes nothing, as before. (Until ADR-005 S4ad the board
    host was not asked for it either: the desktop's would have logged an
    unknown scoreboard.)

    Every field is parsed before anything is written, so a malformed
    number (ValueError) or losers (TypeError) leaves the board untouched.
    """
    host = boardHost

    def run():
        # The counts are core's in both shells: boards 1/2's roster
        # (AutonaActions.SetRoster, ADR-005 S3e-6 -- the board's two
        # spinboxes until then, so a shell with no board refused them), the
        # crew board's member count (S3e-2). Every board is made at launch
        # (ADR-005 S4ac-1), so the change is held for 反映 on the desktop;
        # until then the board was built first, or the seed of a later build
        # wiped it.
        crew = _is_crew(scoreboard)
        if players is not None or characters is not None:
            # Boards 1/2 and the crew board have counts; any other is
            # refused before anything is written, as it was when the counts
            # were the board's widgets (503, legacy / Socket.IO / v1 alike)
            # -- not answered OK having changed nothing.
            _require_edit_board(scoreboard)

        # Parse everything first: a bad value in a later field must not
        # leave the earlier ones written. The number is still parsed on the
        # crew board for characters, as the board's spinbox parsed it.
        bestOfN = _parse_int(bestOf, "best-of") if bestOf is not None else None
        playersN = _parse_int(players, "players") if players is not None \
            else None
        charactersN = _parse_int(characters, "characters") \
            if characters is not None else None
        # The team number of a team name is parsed here too, so a bad one
        # does not leave the fields above it written.
        teamIdx = _parse_int(team, "team") \
            if teamName is not None and team is not None else None
        if losers is None:
            losersFlag = None
        elif isinstance(losers, str):
            losersFlag = False if losers.lower() == 'false' else True
        else:
            raise TypeError("losers must be a string")

        # The whole query is one save cycle (one publish where the board is
        # not held): the calls below nest their own blocks in this one.
        with StateManager.SaveBlock():
            # best-of=<Best Of Amount>
            if bestOfN is not None:
                _apply_set_fields(scoreboard, {'bestOf': bestOfN})

            # phase=<Phase Name>
            if phase is not None:
                _apply_set_fields(scoreboard, {'tournament_phase': phase})

            # pool=<Pool Name>
            if pool is not None:
                _apply_set_fields(scoreboard, {'tournament_pool': pool})

            # match=<Match Name>
            if match is not None:
                _apply_set_fields(scoreboard, {'round_name': match})

            # players=<Amount of Players> (the crew board: its member count).
            if playersN is not None:
                if crew:
                    CrewBattleService(CREW_BOARD).SetMemberCount(playersN)
                else:
                    _set_players(host, scoreboard, playersN)

            # characters=<Amount of Characters> (none on the crew board; the
            # number is still parsed, as the board's spinbox parsed it)
            if charactersN is not None:
                if not crew:
                    _set_characters(host, scoreboard, charactersN)

            # losers=<True/False>&team=<Team Number>
            # Set-shaped: `team` is the set's team, which a swap moves to the
            # other column (SetLoadService.ApplyLosers).
            if losersFlag is not None:
                _apply_set_fields(scoreboard, {
                    'team' + str(team) + 'losers': losersFlag})

            # teamName=<Name>&team=<Team Number> (team-mode boards)
            # The literal column (no swap flip), as the operator typing the name
            # into it: the name and the crest that follows it, written only when
            # the name changes. Boards 1/2 only -- the crew board has never had
            # the column this addressed.
            if teamIdx is not None:
                board = _board(scoreboard)
                idx = teamIdx
                if idx in (1, 2) and board in AutonaActions.EDIT_BOARDS:
                    with StateManager.SaveBlock():
                        if AutonaActions.instance.SetTeamName(
                                scoreboard, idx, teamName):
                            SetLoadService(board).PublishTeamLogo(idx, teamName)
        return "OK"

    return host.Run(run)


def _set_players(host, scoreboard, players):
    """set_route's players on board 1/2: the operation of the SCORE page's
    players field (AutonaActions.SetPlayersPerTeam; the Qt board's PLAYERS
    spinbox's until ADR-005 S4ac-3), with the characters
    per player core keeps for a board with no character slot left. Players=0,
    then characters=2, then players=2 is two players a team with two
    characters each. The count kept was the board host's (headless) and the
    board's hidden spinbox (desktop) until ADR-005 S4x: one memory now, in
    both shells."""
    AutonaActions.instance.SetPlayersPerTeam(scoreboard, players)


def _set_characters(host, scoreboard, count):
    """set_route's characters on board 1/2: the character slots of every
    player, or -- on a board with none -- the count its next players get
    (AutonaActions.SetCharactersPerPlayer, the SCORE page's characters
    field's operation; the Qt board's spinbox's until ADR-005 S4ac-3)."""
    AutonaActions.instance.SetCharactersPerPlayer(scoreboard, count)


def _apply_set_fields(scoreboard, payload):
    """One set_route field, as the set payload it has always been.

    On boards 1/2 that payload is applied by core (ADR-005 S2d), as the
    board's ChangeSetData applied it: the match bar fields and the English
    round text (blanked by every payload that carries none --
    SetLoadService.ApplyMatchInfo), a best of (AutonaActions.SetBestOf, S2e;
    0 is not carried -- SetLoadService.BestOfFromSetData) and a losers flag
    (ApplyLosers). On the desktop the write waits for 反映 like any other
    (the board is held from launch). The crew board reads the payload by its
    own rules (CrewBattleService.ApplySetData, S3e-2). Any other board has
    none to apply it to: refused before anything is written (NotAvailable),
    as the counts are. It was emitted on that board's signal: the headless host
    refused it the same way, and the desktop failed on the board it does
    not have (500).
    """
    board = _require_edit_board(scoreboard)
    if board == CREW_BOARD:
        CrewBattleService(CREW_BOARD).ApplySetData(payload)
        return
    setLoad = SetLoadService(board)
    with StateManager.SaveBlock():
        setLoad.ApplyMatchInfo(payload)
        bestOf = SetLoadService.BestOfFromSetData(payload)
        if bestOf is not None:
            AutonaActions.instance.SetBestOf(scoreboard, bestOf)
        setLoad.ApplyLosers(payload)


def set_team_losers(scoreboard, team, value):
    """The v1 counterpart of `set_route`'s losers (ADR-005 S2b).

    `team` is the *state* team: AutonaActions.SetTeamLosers, which also puts
    the " [L]" on that team's player names -- not set_route's set-shaped
    `team{N}losers` payload, which lands on the other side of a swapped
    board. What that payload did besides is kept, because it is visible
    from outside: the match-info half of the payload blanks match_en for a
    payload without round_name_en -- also when the flag does not change.
    Applied first, in the same save block: one save cycle, as before.
    """
    host = boardHost

    def run():
        board = _board(scoreboard)
        if board not in AutonaActions.EDIT_BOARDS:
            return f"ERROR: scoreboard {scoreboard} is not available"
        with StateManager.SaveBlock():
            SetLoadService(board).ApplyMatchInfo({})
            AutonaActions.instance.SetTeamLosers(scoreboard, team, value)
        return "OK"

    return host.Run(run)


def swap_teams(scoreboard):
    # A 1v1 / team board's swap is a state operation (AutonaActions.SwapTeams,
    # ADR-005 S2c); the crew board's is CrewBattleService.SwapTeams (S3e-2).
    # The flag is `score.{n}.teamsSwapped` on all three (the crew board's since
    # S4w). Any other board: NotAvailable (`_require_board`).
    host = boardHost

    def run():
        board = _require_edit_board(scoreboard)
        if board == CREW_BOARD:
            CrewBattleService(CREW_BOARD).SwapTeams()
        else:
            AutonaActions.instance.SwapTeams(scoreboard)
        return "OK"

    return host.Run(run)


def _swap_flag(board):
    """Whether board `board` (1/2/3) is swapped, live."""
    return bool(StateManager.Get(f"score.{board}.teamsSwapped", False))


def get_swap(scoreboard):
    # The live flag: a swap is reported as soon as it is made, before 反映
    # publishes it. Any other board: NotAvailable, before anything is read.
    board = _require_board(scoreboard)
    return str(_swap_flag(board))


def get_scoreboard(scoreboard):
    # Read from the state: core made every board at launch, whole, in both
    # shells (AutonaActions.MakeBoards, ADR-005 S4ac-1). Until S4ac-1 the
    # desktop built the board here: building wrote its full initial subtree,
    # and an unbuilt board's was only the skeleton (StateSchema.SeedBoard).
    # Committed view: pending (not yet 反映-applied) desktop edits must not
    # leak to remote clients ahead of the delta stream. A board no shell
    # has is refused first (503, ADR-005 S4x review): the desktop built
    # nothing for it and the route answered 500 for the None it read.
    _require_board(scoreboard)
    return StateManager.GetCommitted(f'score.{_board(scoreboard)}')


def get_pending(scoreboard):
    """What board `scoreboard` (1/2/3) holds back, for a client drawing its
    form from the live values (the SCORE page, ADR-005 S4u): (held, canHold,
    dirty, the live subtree, the swap flag, the revision), all from one hold
    of the lock. canHold is the shell's: true for the desktop's boards 1/2,
    which are held unless general.apply_immediately is on. The crew board and
    every headless board are never held and have nothing pending.
    get_scoreboard stays the published view; the route answering this
    one is guarded, not READ."""
    board = _board(scoreboard)
    prefix = f"score.{board}"
    with StateManager.lock:
        return (prefix in StateManager.heldPrefixes,
                AutonaActions.instance.CanHold(board),
                StateManager.HasPendingChanges(prefix),
                copy.deepcopy(StateManager.Get(prefix)),
                _swap_flag(board),
                StateManager.revision)


def reset_scores(scoreboard):
    # Boards 1/2 go through Actions; a crew board's "reset score" restores
    # every member's stocks (CrewBattleService.ResetStocks, S3e-2). Any other
    # board: NotAvailable (`_require_board`).
    host = boardHost

    def run():
        board = _require_edit_board(scoreboard)
        if board != CREW_BOARD:
            AutonaActions.instance.ResetScore(scoreboard)
            return "OK"
        CrewBattleService(CREW_BOARD).ResetStocks()
        return "OK"

    return host.Run(run)


def _reset_match(scoreboard):
    # The operator's reset (scores + losers flags + round name / phase /
    # pool, ADR-005 S2d), not the set-load pre-pass ClearScore, which keeps
    # the match bar; then the best of -- both in one save cycle, so no
    # overlay is ever sent the reset board with its old set length. The
    # crew board (3), which the core operation refuses: full stocks and
    # nobody playing plus the same match bar and its raw best of, in one
    # cycle too (S3e-2). Asked first, so that its reset opens no block the
    # core operation would leave empty. The callers refused any other board
    # first (`_require_board`).
    if _is_crew(scoreboard):
        crew = CrewBattleService(CREW_BOARD)
        with StateManager.SaveBlock():
            crew.ResetStocks()
            AutonaActions.instance.ClearMatchInfo(scoreboard)
            crew.ApplyBestOf(0)
        return
    with StateManager.SaveBlock():
        if AutonaActions.instance.ResetMatch(scoreboard):
            AutonaActions.instance.SetBestOf(scoreboard, 0)
            return
    _require_edit_board(scoreboard)


def _clear_players(host, scoreboard):
    # Every member row of the crew board emptied (core's, S3e-2); a 1v1 /
    # team board's players through its host (BoardHost.ClearPlayers, which
    # refuses any other board).
    if _is_crew(scoreboard):
        CrewBattleService(CREW_BOARD).ClearCrew()
        return
    host.ClearPlayers(scoreboard)


def _reset_counts(host, scoreboard):
    # Back to one member a crew (core's, S3e-2), or one player a team and
    # one character a player (core's since S3e-6, through the host).
    if _is_crew(scoreboard):
        CrewBattleService(CREW_BOARD).SetMemberCount(1)
        return
    host.ResetCounts(scoreboard)


def reset_match(scoreboard):
    host = boardHost

    def run():
        _require_edit_board(scoreboard)
        _reset_match(scoreboard)
        return "OK"

    return host.Run(run)


def reset_players(scoreboard):
    host = boardHost

    def run():
        _clear_players(host, scoreboard)
        return "OK"

    return host.Run(run)


def clear_all(scoreboard):
    # Not AutonaActions.ClearBoard (the desktop's reset-all): this keeps the
    # team names (unless the roster shrinks to one player: SetRoster), and
    # the player / character counts change between the reset and the
    # players' clear -- in this order, which decides what the mains end up
    # as. All three in one save cycle (the blocks inside nest in it): the
    # writes land in the same order, but the overlays are sent only the
    # cleared board, never a step on the way (e.g. full stocks under the
    # names still there).
    host = boardHost

    def run():
        _require_edit_board(scoreboard)
        with StateManager.SaveBlock():
            _reset_match(scoreboard)
            _reset_counts(host, scoreboard)
            _clear_players(host, scoreboard)
        return "OK"

    return host.Run(run)


def reset_all(scoreboard):
    """すべての入力値をリセット on board 1/2 (AutonaActions.ClearBoard): the
    players, the score, the match bar, the team names with their crests and
    the best of, in one save cycle; the counts stay. Not clear_all, which
    resets the counts and keeps the team names (ADR-005 S2 decision 3). The
    set loaded last is forgotten too, so loading it again loads it. (The
    field being typed in and the cards' typed combo text, which the Qt
    board's button finished and dropped around it, went with the Qt SCORE,
    ADR-005 S4ac-3.)"""
    host = boardHost

    def run():
        board = _board(scoreboard)
        with StateManager.SaveBlock():
            AutonaActions.instance.ClearBoard(board)
            SetLoadService(board).lastSetSelected = None
        return "OK"

    return host.Run(run)


# ── the crew board's members (ADR-005 S3e-2) ─────────────────────────────
# Core's (CrewBattleService), run where the board operations run (the board
# host, ADR-005 S4ad). Another board has no members, and answers "OK"
# having done nothing, as it always did (without reading the numbers).
# `team` and `member` are 1-based; on the crew board a number that is not
# one is InvalidInput (the legacy route's 400).

def crew_member_stock(scoreboard, team, member, change):
    host = boardHost

    def run():
        if _is_crew(scoreboard):
            CrewBattleService(CREW_BOARD).AdjustMemberStock(
                _parse_int(team, "team"), _parse_int(member, "member"),
                _parse_int(change, "change"))
        return "OK"

    return host.Run(run)


def crew_set_active(scoreboard, team, member):
    # 0 (or less) marks nobody as playing.
    host = boardHost

    def run():
        if _is_crew(scoreboard):
            CrewBattleService(CREW_BOARD).SelectActiveMember(
                _parse_int(team, "team"), _parse_int(member, "member"))
        return "OK"

    return host.Run(run)


# /api/v1's, with the numbers and values already checked by the route (ADR-005
# S4w). The same values again write nothing.

def crew_member_count():
    """How many members the crew board shows: the state's count (every
    board is made at launch since ADR-005 S4ac-1)."""
    return CrewBattleService(CREW_BOARD).MemberNum()


def crew_update_member(team, member, fields):
    """Some of one member's `name` / `stock` / `active`, in one save cycle."""
    host = boardHost

    def run():
        CrewBattleService(CREW_BOARD).UpdateMember(team, member, **fields)

    host.Run(run)


def crew_update_set(fields):
    """Some of the board's `phase` / `pool` / `match` (the operations its
    combos call), `bestOf`, `players` and `teamName` ((team, name), its name
    field's operation), in one save cycle. Not set_route: that is the legacy
    reading of a set payload, which writes no team name on this board."""
    host = boardHost

    def run():
        crew = CrewBattleService(CREW_BOARD)
        actions = AutonaActions.instance
        with StateManager.SaveBlock():
            for field in schema.SCORE_MATCH_FIELDS:
                if field in fields:
                    actions.SetMatchField(CREW_BOARD, field, fields[field])
            if "bestOf" in fields:
                crew.ApplyBestOf(fields["bestOf"])
            if "players" in fields:
                crew.SetMemberCount(fields["players"])
            if "teamName" in fields:
                actions.SetTeamName(CREW_BOARD, *fields["teamName"])

    host.Run(run)


def crew_team_color(team, color):
    """One crew's colour, the operation its colour button calls. Unlike
    `team_color`, it runs under the board lock (until ADR-005 S4ac-1 the
    board was built first, as an unbuilt board's seed wiped the write), and
    a colour it already has is not written."""
    host = boardHost

    def run():
        with StateManager.lock:
            if StateManager.Get(
                    f"score.{CREW_BOARD}.team.{team}.color") != color:
                AutonaActions.instance.SetTeamColor(CREW_BOARD, team, color)

    host.Run(run)


def update_post_template(templates, overrides):
    return PostTemplate.Save(templates, overrides)


def get_board_post(scoreboard, editor=None):
    """Board `scoreboard`'s X post as its button builds it: {"text",
    "missing"} -- the crew board's CrewBattleService.PostText (ADR-005 S4w),
    boards 1/2's AutonaActions.PostText (S4x; the button adds the thumbnail
    on the clipboard). Reads the state, so no board is built for it. The
    route validated the board (1..3)."""
    if _is_crew(scoreboard):
        text, missing = CrewBattleService(CREW_BOARD).PostText(editor=editor)
    else:
        text, missing = AutonaActions.instance.PostText(scoreboard, editor=editor)
    return {"text": text, "missing": missing}


# ── the player slots of boards 1/2 (ADR-005 S3e-4) ───────────────────────
# Core's (PlayerService.ApplyData, S3e-3), run where the board operations
# run (the board host: on the calling thread, in both shells since ADR-005
# S4ad; the desktop's ran them on its GUI thread until then, where the
# board's Qt cards were until S4ac-3). A slot is one the *state* has --
# core seeds them as it makes the board (AutonaActions.SeedFreshBoard), at
# launch in both shells since ADR-005 S4ac-1 -- so the range is checked the
# same way in both shells. The SCORE
# page draws the load from the state, like any write.

def _player_path(board, team, player):
    """The path of player `player` of state team `team` on board `board`
    (ints), or None when the state has no such slot."""
    if team not in (1, 2) or player < 1:
        return None
    path = f"score.{board}.team.{team}.player.{player}"
    if not isinstance(StateManager.Get(path), dict):
        return None
    return path


def _load_player(board, team, player, data, loadFromDB, clear,
                 no_mains=False):
    """Load `data` into the slot (an existing one: _player_path), in one
    save block. The load asks for its statistics itself
    (PlayerService.Announce): `recent_sets` / `upset_factor` are written
    into the same cycle, as the cards' were. Raises what the load raises.
    (Until ADR-005 S4ad the host was told of it, for the Qt cards' typed
    combo text: PlayerLoaded, empty since S4ac-3.)"""
    service = PlayerService(_player_path(board, team, player))
    with StateManager.SaveBlock():
        service.ApplyData(data, loadFromDB, clear, no_mains)


def update_player(scoreboard, team, player, data):
    """/api/v1's PATCH .../teams/{t}/players/{p}: the player write of the
    legacy update-team route without the set payload around it (which
    blanks match_en). `team` is the state team (no swap flip).

    True when applied; False when the state team has no such slot (the
    route's 404). An exception from the write propagates (500).
    One save cycle, `savePlayerToDb`'s state write included; its database
    write follows, outside the host (_save_record).
    """
    host = boardHost

    def run():
        board = _board(scoreboard)
        team_, player_ = int(team), int(player)
        if board not in AutonaActions.EDIT_BOARDS:
            return False, None
        path = _player_path(board, team_, player_)
        if path is None:
            return False, None
        record = None
        with StateManager.SaveBlock():
            _load_player(board, team_, player_, data, True, False)
            if data.get("savePlayerToDb", False):
                record = PlayerService(path).PrepareSaveToDB()
        return True, record

    applied, record = host.Run(run)
    _save_record(record)
    return applied


def _edit_slot(scoreboard, team, player, edit):
    """`edit(service)` on the PlayerService of slot `player` of state team
    `team` on board 1/2, where the board operations run; what it returns.
    NoSuchSlot when the state team has no such slot."""
    host = boardHost

    def run():
        board = _require_edit_board(scoreboard)
        if board not in AutonaActions.EDIT_BOARDS:
            raise NotAvailable(f"scoreboard {scoreboard} has no player slots")
        path = _player_path(board, int(team), int(player))
        if path is None:
            raise NoSuchSlot(
                f"scoreboard {board} team {team} has no player {player}")
        return edit(PlayerService(path))

    return host.Run(run)


def update_player_fields(scoreboard, team, player, texts,
                         country=NOT_SENT, region=NOT_SENT, seed=NOT_SENT):
    """/api/v1's PATCH .../teams/{t}/players/{p}/fields (ADR-005 S4z): some
    of the card's fields, written as the card writes them
    (PlayerService.Edit: `texts` by state key, the country / region codes,
    the seed, NOT_SENT for one not sent). `team` is the state team. None, or
    Edit's refusal (nothing written). One save cycle, held on the desktop:
    no load, no database."""
    return _edit_slot(
        scoreboard, team, player,
        lambda service: service.Edit(texts, country, region, seed))


def update_player_character(scoreboard, team, player, row,
                            character=NOT_SENT, skin=NOT_SENT,
                            variant=NOT_SENT, game=None):
    """/api/v1's PATCH .../players/{p}/characters/{row} (ADR-005 S4z): one
    character row, picked as on the card (PlayerService.EditCharacter).
    `team` is the state team. None, or EditCharacter's refusal (nothing
    written)."""
    return _edit_slot(
        scoreboard, team, player,
        lambda service: service.EditCharacter(
            row, character, skin, variant, game))


def update_match(scoreboard, fields):
    """/api/v1's PATCH /scoreboards/{n}/match (ADR-005 S4z): some of board
    1/2's `phase` / `pool` / `match` (the operation the match bar's combos
    call: AutonaActions.SetMatchField, "" empties) and `bestOf` (its BEST OF
    spinbox's: SetBestOf), in one save cycle, held on the desktop. Not
    set_route: that is a set payload's reading (SetLoadService
    .ApplyMatchInfo), which empties `match_en` and reads a blank phase or
    round as "not carried"."""
    host = boardHost

    def run():
        board = _require_edit_board(scoreboard)
        if board not in AutonaActions.EDIT_BOARDS:
            raise NotAvailable(f"scoreboard {scoreboard} has no match bar")
        actions = AutonaActions.instance
        with StateManager.SaveBlock():
            for field in schema.SCORE_MATCH_FIELDS:
                if field in fields:
                    actions.SetMatchField(board, field, fields[field])
            if "bestOf" in fields:
                actions.SetBestOf(board, fields["bestOf"])

    host.Run(run)


def _save_record(prepared):
    """The player database half of `savePlayerToDb` (PlayerService
    .SaveRecordToDB) for the record a load prepared (None: none). Out of
    the host on purpose: the database's change relay waits for the main
    thread, which the headless host's lock is never held across (ADR-005
    S3e-4 review). The record is what the slot held inside the host, and
    it is numbered there: a save that arrives after a newer one of the same
    player is dropped."""
    if prepared is not None:
        PlayerService.SaveRecordToDB(prepared)


def set_team_data(scoreboard, team, player, data):
    """The legacy update-team route and the Socket.IO update_team event: a
    set payload carrying one player, `{"team", "player", "data"}`, applied
    as a set payload is (SetFollowService.ApplySetPayload).

    Its set half on boards 1/2 is the match information, which blanks
    match_en (the payload never carries round_name_en) -- kept, as visible
    from outside; on the crew board, its own reading of a payload, which
    finds nothing to write here (`_apply_set_fields`). The player half
    addresses the state team (no swap flip), and only when the payload
    names both a team and a player. Without the clear (an update), and
    with `savePlayerToDb` (its database write after the host, as
    update_player's). A slot the state does not have, or a load or a save
    that raises, is logged and ignored: "OK" whatever happened, as the
    route always answered. One save cycle.

    A board other than 1/2/3 has no set fields to apply the payload to: it
    is refused before anything is written and before the board is asked
    for (NotAvailable: 503, as `_apply_set_fields` refuses it; the
    desktop's host would log an unknown scoreboard).
    """
    host = boardHost
    payload = {"team": team, "player": player, "data": data}

    def fail(board, e):
        logger.error(f"update-team: scoreboard {board} team {team} "
                     f"player {player} not written: {e}")

    def run():
        board = _require_edit_board(scoreboard)
        record = None
        with StateManager.SaveBlock():
            _apply_set_fields(scoreboard, payload)
            if board in AutonaActions.EDIT_BOARDS and team and player:
                try:
                    team_, player_ = int(team), int(player)
                    path = _player_path(board, team_, player_)
                    if path is None:
                        raise IndexError(
                            f"team {team} has no player {player}")
                    _load_player(board, team_, player_, data, True, False)
                    if data.get("savePlayerToDb", False):
                        record = PlayerService(path).PrepareSaveToDB()
                except Exception as e:
                    fail(board, e)
        return board, record

    board, record = host.Run(run)
    try:
        _save_record(record)
    except Exception as e:
        fail(board, e)
    return "OK"


def load_player_from_tag(scoreboard, tag, team, player, no_mains=False):
    """Load the local player DB's `tag` into a slot, clearing it first:
    "OK", or "ERROR" when the DB has no such tag.

    `team` is the set's team: after a swap team 1 is shown on the right, so
    it lands on state team 2 (SetLoadService.DisplayTeam, from the state's
    `teamsSwapped`). As the route always did, numbers that are not numbers
    raise before the lookup, a slot the board does not have raises after a
    tag that was found (the legacy route's 400), and only boards 1/2 have
    slots -- the crew board raised too (it has no player cards). A board no
    shell has is refused before the lookup (NotAvailable: 503, since the
    ADR-005 S4x review; it raised as the crew board does).
    """
    return _load_player_record(
        scoreboard, lambda db: db.GetPlayerFromTag(str(tag)), team, player,
        no_mains)


def load_player_from_key(scoreboard, key, team, player, no_mains=False):
    """load_player_from_tag, of the record stored under `key` -- the local
    player DB's own key, sponsor and tag (PlayerDB.PlayerTag), matched
    exactly (ADR-005 S4z: v1's `:load` with a `key`). "ERROR" when the DB
    has no record under it (or what it has there is no record). `team` is
    the set's team, and the rest is the same, as load_player_from_tag's."""
    def lookup(db):
        record = db.Get(str(key))
        return record if isinstance(record, dict) else None

    return _load_player_record(scoreboard, lookup, team, player, no_mains)


def _load_player_record(scoreboard, lookup, team, player, no_mains):
    """load_player_from_tag / load_player_from_key: `lookup(db)` is the
    record (the live dict, or None), called under the DB's lock."""
    host = boardHost

    def run():
        # A board no shell has: 503 (ADR-005 S4x review); the crew board
        # raises, as it always did.
        board = _require_edit_board(scoreboard)
        if board not in AutonaActions.EDIT_BOARDS:
            raise ValueError(f"scoreboard {scoreboard} has no player slots")
        team_, player_ = (_parse_int(team, "team"),
                          _parse_int(player, "player"))
        # The live dict (PlayerDB.Get): copied under the lock it is written
        # under, as the load is not.
        db = PlayerDB.instance
        with db.lock:
            playerData = copy.deepcopy(lookup(db))
        if not playerData:
            return "ERROR"
        path = None
        if team_ in (1, 2):
            team_ = SetLoadService(board).DisplayTeam(team_)
            path = _player_path(board, team_, player_)
        if path is None:
            raise NoSuchSlot(
                f"scoreboard {board} team {team} has no player {player}")
        _load_player(board, team_, player_, playerData, True, True, no_mains)
        return "OK"

    return host.Run(run)


def clear_player(scoreboard, team, player):
    """Empty one player slot of state team `team` on board 1/2, as the card's
    clear button does (PlayerService.ClearSlot, statistics included). False
    when the team has no such slot."""
    host = boardHost

    def run():
        board = _board(scoreboard)
        path = _player_path(board, team, player)
        if path is None:
            return False
        PlayerService(path).ClearSlot()
        return True

    return host.Run(run)


def swap_players(scoreboard, team, first, second):
    """Exchange two player slots of state team `team` on board 1/2, as a
    card's move up / down does (AutonaActions.SwapPlayers). False when the
    team lacks either: SwapPlayers would move the slot it has into the gap.
    """
    host = boardHost

    def run():
        board = _board(scoreboard)
        with StateManager.lock:
            if (_player_path(board, team, first) is None
                    or _player_path(board, team, second) is None):
                return False
            AutonaActions.instance.SwapPlayers(board, team, first, second)
        return True

    return host.Run(run)


# ── the statistics of boards 1/2 (ADR-005 S3e-5) ─────────────────────────
# Core's (StatsService), run where the board operations run (the desktop
# built the board when asking its stats util for them until ADR-005
# S4ac-1). A statistic is fetched or recalculated now; a fetch answers into the
# state later (the provider's worker), which is all the routes ever waited
# for. "OK" whatever there was to fetch -- a fetch that raised included
# (logged: StatsService.RefreshQuietly), as when the routes only emitted
# the board's signals. Only boards 1/2 have statistics: the crew board
# raises (ValueError: the legacy route's 500, as its missing stats util
# did); a board no shell has is refused (NotAvailable:
# 503, since the ADR-005 S4x review); a board number that is not a number
# is InvalidInput (the legacy route's 400).

def _stats_board(scoreboard):
    board = _parse_int(scoreboard, "scoreboard")
    # A board no shell has: 503, as every board operation (ADR-005 S4x
    # review). The crew board raises below (500), as it always did.
    _require_board(board)
    if board not in AutonaActions.SCORE_BOARDS:
        raise ValueError(f"scoreboard {scoreboard} has no statistics")
    return StatsService(board)


def stats_recent_sets(scoreboard):
    host = boardHost

    def run():
        _stats_board(scoreboard).RefreshQuietly(
            StatsService.RECENT_SETS)
        return "OK"

    return host.Run(run)


def stats_upset_factor(scoreboard):
    host = boardHost

    def run():
        _stats_board(scoreboard).RefreshQuietly(
            StatsService.UPSET_FACTOR)
        return "OK"

    return host.Run(run)


def _stats_players(player, what):
    """The teams `player` ("1", "2" or "both") names, or None (logged)."""
    if str(player) == "1":
        return (1,)
    if str(player) == "2":
        return (2,)
    if player == "both":
        return (1, 2)
    logger.error(f"[{what}] Unable to find player defined. "
                 "Allowed values are: 1, 2, or both")
    return None


def stats_last_sets(scoreboard, player):
    # A player that is none of the three is logged and answered "OK",
    # before the board is looked at, as it always was.
    teams = _stats_players(player, "Last Sets")
    if teams is None:
        return "OK"
    host = boardHost

    def run():
        stats = _stats_board(scoreboard)
        for team in teams:
            stats.RefreshQuietly(StatsService.LAST_SETS, team)
        return "OK"

    return host.Run(run)


def stats_history_sets(scoreboard, player):
    teams = _stats_players(player, "History Standings")
    if teams is None:
        return "OK"
    host = boardHost

    def run():
        stats = _stats_board(scoreboard)
        for team in teams:
            stats.RefreshQuietly(StatsService.HISTORY_SETS, team)
        return "OK"

    return host.Run(run)


def refresh_stats(scoreboard):
    """Every statistic of a board, as the Statistics page's button asks for
    them (StatsService.RefreshAll). The fetches are async: this returns
    once they are started, and the results land in the state a moment
    later. A board other than 1/2 answers an error string."""
    host = boardHost

    def run():
        board = int(scoreboard)
        if board not in AutonaActions.SCORE_BOARDS:
            logger.warning(f"[Stats] scoreboard {scoreboard} has no stats")
            return f"ERROR: scoreboard {scoreboard} does not support stats"
        StatsService(board).RefreshAll()
        return "OK"

    return host.Run(run)


def get_set(scoreboard):
    # The set the board loaded last (its SetLoadService's, ADR-005 S2d; kept
    # by board, headless too, since S3e-7), or "0", the answer for no set.
    host = boardHost
    lastSet = host.Run(lambda: host.LastSet(scoreboard))
    if lastSet is None:
        return "0"
    return str(lastSet)


# ── set loading and following (ADR-005 S3e-7) ────────────────────────────
# Core's (SetFollowService), run where the board operations run (the board
# host, as the set follow's own answers and poll are). The set is fetched,
# and followed, from the provider's worker and the shell's clock; what they
# answer lands in the state later, which is all the routes ever waited for.
# Only boards 1/2 load sets: the crew board raises (ValueError: the legacy
# route's 500, as the board's missing signal did), and a board no shell has
# is refused (NotAvailable: 503, since the ADR-005 S4x review).

def _set_board(scoreboard):
    # A board no shell has: 503, as every board operation (ADR-005 S4x
    # review). The crew board raises below (500), as it always did.
    board = _require_edit_board(scoreboard)
    if board not in AutonaActions.EDIT_BOARDS:
        raise ValueError(f"scoreboard {scoreboard} does not load sets")
    return SetFollowService(board)


def load_set(scoreboard, set=None, no_mains=False):
    """Load set `set` (a provider id) onto board 1/2, as the set window
    does (SetFollowService.LoadSet: the clears, the set recorded as
    followed, the fetch, the poll). "OK"; nothing happens without a set or
    without a tournament loaded (/api/v1 answers NOT_READY for the latter),
    and a set that is not a str is set '0', as the route always did."""
    if set is None:
        return "OK"
    if not isinstance(set, str):
        set = '0'
    # Through JSON and back, as the board's signal was handed it.
    data = orjson.loads(orjson.dumps({
        'id': set,
        'auto_update': "set",
        'no_mains': no_mains
    }))
    host = boardHost

    def run():
        _set_board(scoreboard).LoadSet(data)
        return "OK"

    return host.Run(run)


def post_score(data):
    """POST /score and the Socket.IO score event: a set payload (JSON) for
    board `scoreboard` (1 if the payload names none, or a board that is not
    a number), with both scores reset first (`reset_score`).

    Boards 1/2 apply it as a fetched set is applied
    (SetFollowService.ApplySetPayload: the match information, the scores,
    the set length, the losers flags, the entrants or one player, the
    bracket type), the crew board by its own rules
    (CrewBattleService.ApplySetData). The payload is the copy the boards'
    `dict` signal handed them (DictHelper.qvariantmap_copy: every object's
    keys in QVariantMap order), so what lands in the state is unchanged.
    A payload the board fails to apply is logged and answered "OK", as
    when it was the board's slot; a one-player payload's `savePlayerToDb`
    reaches the player database after the host (`SaveRecord`). One save
    cycle.
    """
    # Everything is checked before the host runs: a refused body writes
    # nothing.
    try:
        score = orjson.loads(data)
    except orjson.JSONDecodeError:
        raise InvalidInput("body must be a JSON object") from None
    if not isinstance(score, dict):
        raise InvalidInput("body must be a JSON object")
    scoreboard_number = 1

    if "scoreboard" in score:
        try:
            scoreboard_number = int(score["scoreboard"])
        except TypeError:
            raise InvalidInput("scoreboard must be a number") from None
        except ValueError:
            logger.warning(f"Couldn't parse scoreboard [${score['scoreboard']}] from /post_data as int, falling back to scoreboard 1")
            scoreboard_number = 1

    score.update({"reset_score": True})
    payload = qvariantmap_copy(score)
    host = boardHost

    def run():
        if scoreboard_number == CREW_BOARD:
            try:
                CrewBattleService(CREW_BOARD).ApplySetData(payload)
            except Exception:
                logger.exception("post_score: the crew board's payload "
                                 "was not applied")
            return None
        follow = _set_board(scoreboard_number)
        try:
            return follow.ApplySetPayload(payload)
        except Exception:
            logger.exception(f"post_score: scoreboard {scoreboard_number}'s "
                             "payload was not applied")
            return None

    record = host.Run(run)
    try:
        SaveRecord(record)
    except Exception:
        logger.exception("post_score: the player was not saved")
    return "OK"


def stream_channel():
    """The streamer's channel the stream follow reads (`twitch_username`),
    or None when it is not set."""
    return SettingsManager.Get("twitch_username") or None


def pull_stream_set(scoreboard):
    """Load the set the streamer's channel is showing next onto board 1/2
    and follow the stream (SetFollowService.PullStream): "OK". The Web's
    auto-update switch repeats it every few seconds, so a pull while the
    board follows the channel only looks its set up again -- the set shown
    stays unless the channel moved on. It emitted a board signal nothing
    was connected to until ADR-005 S3e-7 (論点 3). With no channel set, or
    no tournament loaded, there is nothing to follow: "OK" all the same
    (/api/v1 answers NOT_READY)."""
    host = boardHost

    def run():
        follow = _set_board(scoreboard)
        channel = stream_channel()
        if channel is None:
            return "OK"
        follow.PullStream(channel)
        return "OK"

    return host.Run(run)


def get_follow(scoreboard):
    """What board 1/2 follows (SetFollowService.Snapshot). On the calling
    thread, and builds nothing: a board never built follows nothing."""
    board = _board(scoreboard)
    if board not in AutonaActions.EDIT_BOARDS:
        raise ValueError(f"scoreboard {scoreboard} does not load sets")
    return SetFollowService(board).Snapshot()


def follow_station(scoreboard, station):
    """Follow a station or a stream on board 1/2, as the station window does
    (SetFollowService.FollowStation: its current set is looked up and loaded,
    whatever the board shows). `station` is what a row of the list names:
    {"type", "id", "identifier"}."""
    host = boardHost
    host.Run(lambda: _set_board(scoreboard).FollowStation(station))


def stop_follow(scoreboard):
    """The board's timer row's cancel button: stop polling, forget the station
    and the followed set (SetFollowService.StopFollowing(forget=True)), on a
    board that follows nothing writing nothing (its writes are SetIfChanged).
    Every board is made at launch (ADR-005 S4ac-1); until S4ad this asked
    the host whether the board was built first, and the desktop's could say
    no until S4ac-1."""
    board = _board(scoreboard)
    if board not in AutonaActions.EDIT_BOARDS:
        raise ValueError(f"scoreboard {scoreboard} does not load sets")
    boardHost.Run(lambda: SetFollowService(board).StopFollowing(forget=True))


# ═══════════════════════════════════════════════════════════════════════
# The shell operations (ADR-005 S3e-9)
# ═══════════════════════════════════════════════════════════════════════
# What only the desktop's windows do (see the module docstring), through
# what the shell registered (openSetSelection / renderThumbnail). With
# nothing registered -- the headless shell -- NotAvailable: the legacy
# routes' 503, the 503 body as the Socket.IO event's ack. /api/v1 has
# neither operation.

def open_sets(scoreboard):
    """Open board `scoreboard`'s set selection: "OK". The SCORE page's
    dialog while SCORE is the React page -- the desktop's window brought to
    the front on SCORE, nothing opened for a board other than the format's
    -- else the Qt window (AutonaShellOperations.OpenSetSelection; ADR-005
    S4ab-2). A board no shell has is refused first, whatever the shell
    registered (503, ADR-005 S4x review: the desktop's window answered
    500)."""
    _require_board(scoreboard)
    if openSetSelection is None:
        raise NotAvailable()
    return _on_gui_thread(lambda: openSetSelection(scoreboard),
                          "the set selection")


# Lets the legacy thumbnail requests through one at a time, on the
# requests' threads, so the GUI thread never stacks renderSync's nested
# event loops (see get_thumbnail). Not re-entrant: never taken on the GUI
# thread, where a request holding it waits for that thread.
_thumbnailDrawLock = threading.Lock()


def get_thumbnail(scoreboard, file_format):
    """Render board `scoreboard`'s thumbnail as `file_format` ("png" /
    "jpg"): the image's absolute path, or None when it failed. A board no
    shell has is refused first, as by open_sets.

    Serialized off the GUI thread: the render waits in a nested event loop
    (ThumbnailRenderer.renderSync), and a second request's task would run
    inside it and nest another, so N quick requests (a Companion button
    pressed repeatedly) unwind LIFO -- the first answers only after the last
    render -- and an inner render's outcome overwrites the renderer's shared
    syncError before the outer one reads it. On the GUI thread it runs as
    before, without the lock (taking it there could deadlock with a request
    holding it while it waits for the GUI thread)."""
    _require_board(scoreboard)
    if renderThumbnail is None:
        raise NotAvailable()

    def render():
        return _on_gui_thread(
            lambda: renderThumbnail(scoreboard, file_format), "the thumbnail")

    if AutonaQtHelper.in_gui_thread():
        return render()
    # Refused before waiting for the lock: at shutdown a queued request
    # would otherwise wait behind a render that may never finish.
    _refuse_at_shutdown()
    # A shutdown's GuiMarshalAborted (NotAvailable from _on_gui_thread)
    # leaves the with block too, so the lock never stays taken.
    with _thumbnailDrawLock:
        return render()
