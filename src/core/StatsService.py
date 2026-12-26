"""Per-board statistics: when they are asked for, what is fetched, and what
lands in the state (ADR-005 S3e-5).

The stats are the textbook case of write category (b) of ADR-004 --
"data-load results poured into the state". Nothing here is an operator edit: a fetch is triggered, a
Start.gg worker answers some time later, and the answer is written under
``score.{n}.*`` for the overlays and the Web UI to render.

Headless core Step 4a moved the decisions and the writes here. ADR-005
S3e-5 moved the rest of it: the triggers and the fetch.

- **Triggers.** Core's own operations ask: a slot's player or seed changed
  (``PlayerService`` -- a load, a clear, a renamed player; ``PlayerChanged``),
  other players on a team after a move / clear (``AutonaActions``;
  ``TeamsChanged``), a swap of the sides (for what the state does not
  already answer: ``SwapSides``, below), and anyone who wants a statistic
  again (the web routes, the Statistics page's among them; ``Refresh`` /
  ``RefreshAll``).
  They used to be the player cards' Qt signals relayed by the board, so a
  board that was not built -- and the headless shell, which builds none --
  never fetched.
- **The fetch** is the shell's, injected as ``fetcher`` (bootstrap_core():
  ``AutonaStatsUtil``, which hands the request to the tournament provider's
  thread pool and the answer back to the main thread). Core imports no
  ``src`` module; without a fetcher nothing is fetched, as with no
  tournament loaded.
- **The roster size** is the state's: the number of player slots team 1 of
  the board has (``score.{n}.team.1.player``), ``DefaultPlayersPerTeam()``
  when it has none (S3e decision 1). It was the board's card count; on a
  built board the two are the same (the roster is trimmed to the cards).

The fetcher's interface: ``IsStartGG()``; ``RecentSets(p1, p2, videogame,
onResult)``, ``LastSets(playerId, team, onResult)``, ``HistorySets(playerId,
team, videogame, onResult)`` start a fetch and call ``onResult(data)`` on
the main thread when it answers (never, when no tournament is loaded);
``Later(fn)`` runs ``fn()`` on the main thread once control is back in its
event loop.

Late answers. A fetch is numbered when it is asked for, per board, statistic
and team (`_generations`; the numbers come from one counter, so no two
requests ever share one); its answer is written only if no later request
for the same statistic was made since, *and* the slot still holds the
player it was asked for. Anything else is dropped: a slow answer for the
previous player never lands on the next one, whichever board or thread
asked. The request and its "loading" / cleared write are made under
``StateManager.lock``, so two threads asking at once cannot leave the
statistic waiting for an answer that will be dropped. The fetch itself is
started outside the lock.

A set load (SetFollowService._ApplyEntrants) loads its entrants one by one,
and each changed player asks for the head-to-head again: the first one with
the previous set's other side, an answer always dropped. Inside
``DeferredHeadToHead`` only the head-to-head's fetch waits for the end of
the load, and only the latest request is fetched; its writes ("loading",
cleared) and every other statistic are asked for as before.

Only a newer request supersedes an answer: one that lands after the board
became a team board, or after another provider was loaded, with nothing
asked for since, is written as it always was (the head-to-head would be
left "loading" otherwise). Asking again settles it.

A swap (``AutonaActions.SwapTeams``) changes which side each player is on,
not who plays: the answers are already in the state, on the other side. An
answer that was written is noted (`_answers`): whose it is, the game and the
tournament it was asked for with, and when it was written. ``SwapSides``
exchanges the answers whose note still holds instead of fetching them again
(14 requests to Start.gg for the same two players), and tells the operation
which statistics are left to ask for (``RefreshLater``). Only an answer
that says it is one (``answered`` True: the provider's requests all came
back) is noted -- a failed fetch reads as "no sets" otherwise -- and asking
again or clearing forgets the note, so a statistic being fetched is always
asked for again. A fetch in flight across a swap is dropped as ever: its
slot holds the other player.

Failures. A statistic that cannot be asked for (the fetch raised) is logged
and the others are still asked for -- by RefreshAll, PlayerChanged and the
queued team refreshes alike -- and a route that asked still answers "OK":
the old triggers were Qt signals, whose slots' errors never reached the
operation or the route that emitted them.

``score.{n}.{last_sets,history_sets,recent_sets,upset_factor}`` are the
paths StateSchema.STATS_KEYS exempts from the 反映 hold: fetched data
publishes as soon as it lands, because no operator would think to press
反映 for numbers they did not type. A refresh opens no save block of its
own: what it writes joins the caller's cycle, or is a cycle of its own, as
the Qt triggers' writes were.

A board that is never published (the next match being prepared:
StateManager.KeepUnpublished) has no statistics: nothing shows them, and
start.gg is not asked. Refresh, TeamsChanged, SwapSides and UpdateUpsetFactor
do nothing there; the board that shows the match asks once it starts
(NextMatchService).

Import side effects: none (pitfalls #1). Instances are cheap and
stateless (``StatsService(n)``); the request numbers, the notes of what was
answered and the queued refreshes are the class's.
"""
import contextlib
import itertools
import math
import threading
import time
from datetime import datetime
from typing import NamedTuple

import orjson
from loguru import logger

from . import StateSchema as schema
from .DictHelper import deep_clone
from .PlayerService import DefaultPlayersPerTeam
from .SettingsManager import SettingsManager
from .StateManager import StateManager


def _EventDate(stamp):
    """(month, day, year) of a start.gg timestamp; blanks when it has none.

    start.gg may send null (or omit) an event's date; one such row must not
    drop the whole list.
    """
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
        try:
            date = datetime.fromtimestamp(stamp)
        except (OverflowError, OSError, ValueError):
            return "", "", ""
        return date.strftime("%B"), date.strftime("%d"), date.strftime("%Y")
    return "", "", ""

# "No such key" for a Get that must tell it from a stored None.
_ABSENT = object()

# How long an answer may be exchanged by a swap instead of fetched again.
# The statistics grow while the event is played (a last set, a head-to-head
# just finished), and a swap has always brought them up to date: past this
# it still does. Long enough for the swaps around one match (the sides put
# right, a swap undone), short enough not to outlive a set or two.
SWAP_MAX_AGE_SECS = 5 * 60


class _Asked(NamedTuple):
    """A request for a statistic: its number, and what it was asked with
    besides the players."""
    number: int
    videogame: object
    # The last sets are the loaded event's (and the tournament's URL is the
    # event's), so an answer is worth nothing in another one.
    url: object


class _Answered(NamedTuple):
    """The note of an answer that was written: the ids it was asked for
    (the team's player, or both sides' in order for the head-to-head), the
    request, and when it was written (time.monotonic)."""
    ids: tuple
    asked: _Asked
    writtenAt: float


class StatsService:
    """The stats of one scoreboard. Bound to ``score.{scoreboardNumber}``."""

    # What Refresh() is asked for.
    RECENT_SETS = "recent_sets"
    LAST_SETS = "last_sets"
    HISTORY_SETS = "history_sets"
    UPSET_FACTOR = "upset_factor"

    # How a statistic is fetched (see the module docstring). Registered by
    # bootstrap_core(); None: nothing is fetched.
    fetcher = None

    # (board, statistic, team) -> the number of the latest request. Read and
    # written under StateManager.lock. The numbers are _counter's, unique
    # across every key: an answer still in flight is never taken for a
    # later request's, even once this table was emptied (the tests do).
    _generations = {}
    _counter = itertools.count(1)

    # (board, statistic, team) -> the _Answered note of what the state holds
    # there, only while no later request was made and nothing cleared it
    # (SwapSides). Read and written under StateManager.lock.
    _answers = {}

    # board -> the (statistic, team) pairs queued for the main thread
    # (RefreshLater). Under its own lock: it is taken from any thread, and
    # never with anything else held.
    _queuedTeams = {}
    _queueLock = threading.Lock()

    # This thread's DeferredHeadToHead: `depth` (how many are open) and
    # `pending` (board -> the latest (request, generation) not fetched yet).
    # Thread-local: a request from another thread is never deferred.
    _deferred = threading.local()

    def __init__(self, scoreboardNumber):
        self.scoreboardNumber = int(scoreboardNumber)

    # ── helpers ──────────────────────────────────────────────────────────

    @property
    def prefix(self) -> str:
        return f"score.{self.scoreboardNumber}"

    def _HasStatistics(self) -> bool:
        return not StateManager.IsUnpublished(self.prefix)

    def PlayersPerTeam(self) -> int:
        """How many players each team of the board has: team 1's player
        slots in the state, the default roster size when it has none."""
        roster = StateManager.Get(f"{self.prefix}.team.1.player")
        count = len(roster) if isinstance(roster, dict) else 0
        return count if count > 0 else DefaultPlayersPerTeam()

    def IsSingles(self) -> bool:
        """True when each side is one player, the only case stats cover --
        a "recent sets between these two" means nothing for a 5-man crew."""
        return self.PlayersPerTeam() == 1

    def PlayerId(self, team):
        """The provider id of team `team`'s first player (1-based team)."""
        return StateManager.Get(f"{self.prefix}.team.{team}.player.1.id")

    @staticmethod
    def VideogameId():
        """The loaded tournament's game, as the provider queries want it."""
        return StateManager.Get("provider_videogame.id")

    @staticmethod
    def TournamentUrl():
        """The loaded event's URL."""
        return StateManager.Get(
            f"{schema.TOURNAMENT_INFO_ROOT}.{schema.TOURNAMENT_URL_KEY}")

    @staticmethod
    def _SameId(a, b) -> bool:
        # Ids are provider payloads (lists as often as scalars), so they are
        # compared by their serialised form rather than with ==.
        return orjson.dumps(a) == orjson.dumps(b)

    @classmethod
    def _IsStartGG(cls) -> bool:
        fetcher = cls.fetcher
        return bool(fetcher is not None and fetcher.IsStartGG())

    # ── what asks for the statistics ─────────────────────────────────────

    def Refresh(self, kind, team=None):
        """Fetch / recalculate one statistic of this board now (`team`: 1 or
        2, for the per-player ones)."""
        if not self._HasStatistics():
            return
        if kind == self.RECENT_SETS:
            self._RefreshRecentSets()
        elif kind == self.LAST_SETS:
            self._RefreshLastSets(int(team))
        elif kind == self.HISTORY_SETS:
            self._RefreshHistorySets(int(team))
        elif kind == self.UPSET_FACTOR:
            self.UpdateUpsetFactor()
        else:
            raise ValueError(f"unknown statistic {kind!r}")

    def RefreshQuietly(self, kind, team=None):
        """Refresh, with a failure logged rather than raised (see the module
        docstring): what asks for several statistics goes on to the next,
        and a route answers "OK"."""
        try:
            self.Refresh(kind, team)
        except Exception:
            logger.exception(
                f"Stats: {self.prefix} {kind}"
                f"{'' if team is None else f' (team {team})'}: "
                "asking for the statistic failed")

    def RefreshAll(self):
        """Every statistic of the board, in the order they have always been
        asked for: the Statistics button's (the page's since S4k, through
        the web's refresh)."""
        self.RefreshQuietly(self.RECENT_SETS)
        self.RefreshQuietly(self.LAST_SETS, 1)
        self.RefreshQuietly(self.LAST_SETS, 2)
        self.RefreshQuietly(self.HISTORY_SETS, 1)
        self.RefreshQuietly(self.HISTORY_SETS, 2)
        self.RefreshQuietly(self.UPSET_FACTOR)

    def PlayerChanged(self, team, change):
        """A write changed slot 1..N of `team` (`change`: a PlayerService
        SlotChange): another player -- the head-to-head and the team's last
        sets / standings -- and / or another seed -- the upset factor. Run
        now, into the caller's save cycle."""
        if change.idChanged:
            self.RefreshQuietly(self.RECENT_SETS)
            self.RefreshQuietly(self.LAST_SETS, team)
            self.RefreshQuietly(self.HISTORY_SETS, team)
        if change.seedChanged:
            self.RefreshQuietly(self.UPSET_FACTOR)

    def TeamsChanged(self, teams):
        """An operation put other players on `teams` without loading anyone
        (a move, a clear): fetch their statistics again -- the head-to-head
        once, then each team's last sets / standings (RefreshLater)."""
        teams = {int(team) for team in teams}
        if teams:
            self.RefreshLater({(self.RECENT_SETS, None)} | {
                (kind, team) for team in teams
                for kind in (self.LAST_SETS, self.HISTORY_SETS)})

    def RefreshLater(self, statistics):
        """Fetch `statistics` ((statistic, team) pairs; the team is None for
        the head-to-head) again.

        Not now: once the main thread is back in its event loop, in save
        cycles of their own after the operation's, and once however many
        operations asked in between, as the board's deferred request did
        (it was emitted from the event loop, never from inside the state
        notification that noticed the change; pitfalls #9). The ids
        are read then. Without a fetcher, now.

        A Later that raises takes the board's queue back (logged, not
        raised: the operation is done): a queue left behind would swallow
        every later RefreshLater of the board."""
        if not statistics or not self._HasStatistics():
            return
        board = self.scoreboardNumber
        with StatsService._queueLock:
            queued = StatsService._queuedTeams.get(board)
            first = queued is None
            StatsService._queuedTeams[board] = (
                queued or set()) | set(statistics)
        if not first:
            return
        fetcher = StatsService.fetcher
        if fetcher is None:
            StatsService._RunQueuedTeams(board)
            return
        try:
            fetcher.Later(lambda: StatsService._RunQueuedTeams(board))
        except Exception:
            with StatsService._queueLock:
                StatsService._queuedTeams.pop(board, None)
            logger.exception(
                f"Stats: score.{board}: the statistics of the teams were "
                "not asked for again")

    @staticmethod
    def _RunQueuedTeams(board):
        with StatsService._queueLock:
            queued = StatsService._queuedTeams.pop(board, set())
        stats = StatsService(board)
        for statistic in ((StatsService.RECENT_SETS, None),
                          (StatsService.LAST_SETS, 1),
                          (StatsService.HISTORY_SETS, 1),
                          (StatsService.LAST_SETS, 2),
                          (StatsService.HISTORY_SETS, 2)):
            if statistic in queued:
                stats.RefreshQuietly(*statistic)

    # ── a swap: the answers change sides ─────────────────────────────────

    def SwapSides(self):
        """The two sides of the board were just exchanged: exchange the
        statistics that are still good with them, in the state. The
        (statistic, team) pairs that are not, for RefreshLater -- which the
        caller calls once it has let go of the state lock.

        Called with the players already on their new sides, into the
        caller's save cycle. A statistic left to ask for keeps what it
        shows until it is asked, as it always did after a swap."""
        with StateManager.lock:
            if not self._HasStatistics():
                return set()
            singles = self.IsSingles()
            left = set()
            if not (singles and self._SwapRecentSets()):
                left.add((self.RECENT_SETS, None))
            for kind in (self.LAST_SETS, self.HISTORY_SETS):
                swapped = self._SwapPlayerSets(kind) if singles else ()
                left |= {(kind, team) for team in (1, 2)
                         if team not in swapped}
            return left

    def _SwapRecentSets(self):
        """The head-to-head seen from the other side; False when it has to
        be asked for. Caller holds StateManager.lock."""
        key = (self.scoreboardNumber, self.RECENT_SETS, None)
        answer = StatsService._answers.pop(key, None)
        recent = StateManager.Get(f"{self.prefix}.recent_sets")
        if not (self._StillGood(answer, (self.PlayerId(2), self.PlayerId(1)))
                and isinstance(recent, dict)
                and isinstance(recent.get("sets"), list)):
            return False
        # New values, not the state's own changed in place: the published
        # state the next diff compares with can be the same objects.
        StateManager.SetIfChanged(f"{self.prefix}.recent_sets", {
            **recent,
            "sets": [self._FromTheOtherSide(set_) for set_ in recent["sets"]],
        })
        StatsService._answers[key] = answer._replace(ids=answer.ids[::-1])
        return True

    @staticmethod
    def _FromTheOtherSide(set_):
        """A head-to-head's set with player 1 and 2 exchanged: the score's
        order and the winner (0 / 1), the only two that name a side."""
        if not isinstance(set_, dict):
            return set_
        flipped = dict(set_)
        if isinstance(set_.get("score"), (list, tuple)):
            flipped["score"] = list(reversed(set_["score"]))
        if set_.get("winner") in (0, 1):
            flipped["winner"] = 1 - set_["winner"]
        return flipped

    def _SwapPlayerSets(self, kind):
        """Move each player's `kind` (last_sets / history_sets) to the side
        they are on now. The teams that have theirs; the others' stay as
        they are. Caller holds StateManager.lock."""
        moved = {}
        for team, was in ((1, 2), (2, 1)):
            answer = StatsService._answers.pop(
                (self.scoreboardNumber, kind, was), None)
            sets = StateManager.Get(f"{self.prefix}.{kind}.{was}")
            if (self._StillGood(answer, (self.PlayerId(team),))
                    and isinstance(sets, dict)):
                moved[team] = (answer, sets)
        for team, (answer, sets) in moved.items():
            # A copy: with only one side moved, the other keeps its own.
            StateManager.SetIfChanged(
                f"{self.prefix}.{kind}.{team}", deep_clone(sets))
            StatsService._answers[
                (self.scoreboardNumber, kind, team)] = answer
        return set(moved)

    def _StillGood(self, answer, ids):
        """Whether a request for `ids` made now would ask what `answer` (an
        _Answered note, or None) was the answer to, not long ago."""
        return (answer is not None
                and self._SameId(answer.ids, ids)
                and self._SameId(answer.asked.videogame, self.VideogameId())
                and self._SameId(answer.asked.url, self.TournamentUrl())
                and time.monotonic() - answer.writtenAt <= SWAP_MAX_AGE_SECS)

    # ── a load's head-to-head, fetched once ──────────────────────────────

    @contextlib.contextmanager
    def DeferredHeadToHead(self):
        """Inside: this board's head-to-head is not fetched when this thread
        asks for it, only numbered and marked as always; on the way out
        (an exception too) the latest request is fetched, if no later one
        was made since. Nests: the outermost exit fetches. Waits on no
        other thread (pitfalls #17)."""
        deferred = StatsService._deferred
        board = self.scoreboardNumber
        depth = getattr(deferred, "depth", None)
        if depth is None:
            depth = deferred.depth = {}
            deferred.pending = {}
        outermost = depth.get(board, 0) == 0
        depth[board] = depth.get(board, 0) + 1
        try:
            yield self
        finally:
            depth[board] -= 1
            if outermost:
                del depth[board]
                pending = deferred.pending.pop(board, None)
                if pending is not None:
                    self._FetchDeferredRecentSets(*pending)

    def _Deferring(self):
        depth = getattr(StatsService._deferred, "depth", None)
        return bool(depth) and depth.get(self.scoreboardNumber, 0) > 0

    def _FetchDeferredRecentSets(self, request, asked):
        try:
            with StateManager.lock:
                key = (self.scoreboardNumber, self.RECENT_SETS, None)
                latest = StatsService._generations.get(key) == asked.number
            fetcher = StatsService.fetcher
            if not latest or fetcher is None:
                return
            fetcher.RecentSets(
                *request, self._Answer(self.RECENT_SETS, None, asked,
                                       request[:2], self.UpdateRecentSets))
        except Exception:
            # As RefreshQuietly: the load is done, the failure is logged.
            logger.exception(
                f"Stats: {self.prefix} {self.RECENT_SETS}: "
                "asking for the statistic failed")

    # ── request numbers ──────────────────────────────────────────────────

    def _Ask(self, kind, team):
        """Number a new request for `kind` (/ `team`): an _Asked. What was
        answered before is no longer what is wanted. Caller holds
        StateManager.lock."""
        self._Forget(kind, team)
        asked = _Asked(next(StatsService._counter), self.VideogameId(),
                       self.TournamentUrl())
        StatsService._generations[
            (self.scoreboardNumber, kind, team)] = asked.number
        return asked

    def _Forget(self, kind, team):
        """Drop the note of what `kind` (/ `team`) holds: a swap asks for it
        again. Caller holds StateManager.lock."""
        StatsService._answers.pop((self.scoreboardNumber, kind, team), None)

    def _Answer(self, kind, team, asked, ids, update):
        """The callback a fetch answers into: `update(data)`, if the request
        is still the latest one and the slots still hold `ids` (the team's
        player, or both sides' for the head-to-head). What it wrote is
        noted for SwapSides when the provider says its requests were
        answered (``answered``; Hivee's answers do not say)."""
        key = (self.scoreboardNumber, kind, team)

        def onResult(data):
            with StateManager.lock:
                latest = StatsService._generations.get(key) == asked.number
                holds = [self.PlayerId(team)] if team is not None \
                    else [self.PlayerId(1), self.PlayerId(2)]
                if not (latest and all(self._SameId(held, id_)
                                       for held, id_ in zip(holds, ids))):
                    logger.debug(
                        f"Stats: {self.prefix} {kind}"
                        f"{'' if team is None else f' (team {team})'}: "
                        "dropped an answer for a superseded request")
                    return
                if update(data) and data.get("answered") is True:
                    StatsService._answers[key] = _Answered(
                        tuple(ids), asked, time.monotonic())
        return onResult

    # ── recent sets (head to head) ───────────────────────────────────────

    def RecentSetsRequest(self):
        """(p1id, p2id, videogame) for a head-to-head fetch, or None.

        None means "there is nothing to ask for", which the caller answers
        by publishing an empty, finished result rather than leaving the
        previous pairing's sets on screen.
        """
        if not self.IsSingles():
            return None
        p1id = self.PlayerId(1)
        p2id = self.PlayerId(2)
        videogame = self.VideogameId()
        if not (p1id and p2id and videogame):
            return None
        if self._SameId(p1id, p2id):
            return None
        return p1id, p2id, videogame

    def _RefreshRecentSets(self):
        startGG = self._IsStartGG()
        with StateManager.lock:
            request = self.RecentSetsRequest() if startGG else None
            asked = self._Ask(self.RECENT_SETS, None)
            deferring = self._Deferring()
            if request is None:
                if deferring:
                    # Superseded: its answer would be dropped anyway.
                    StatsService._deferred.pending.pop(
                        self.scoreboardNumber, None)
                self.ClearRecentSets()
                return
            self.MarkRecentSetsLoading()
        if deferring:
            # Fetched at the end of the load (DeferredHeadToHead).
            StatsService._deferred.pending[self.scoreboardNumber] = (
                request, asked)
            return
        StatsService.fetcher.RecentSets(
            *request, self._Answer(self.RECENT_SETS, None, asked,
                                   request[:2], self.UpdateRecentSets))

    # The loading / cleared writes below are skipped when the value is
    # already there: the statistics keys are exempt from the hold, but an
    # identical Set still runs a save cycle (with a board's edits pending,
    # a deep clone of the whole state and a diff) for no delta. The
    # callers hold StateManager.lock, so the comparison and the write are
    # one step.

    def MarkRecentSetsLoading(self):
        StateManager.SetIfChanged(f"{self.prefix}.recent_sets",
                                  {"state": "loading", "sets": []})

    # A clear forgets the note too, whoever asks for it (NextMatchService
    # clears without asking): "no sets" is then not the players' answer.

    def ClearRecentSets(self):
        with StateManager.lock:
            self._Forget(self.RECENT_SETS, None)
            StateManager.SetIfChanged(f"{self.prefix}.recent_sets",
                                      {"state": "done", "sets": []})

    def UpdateRecentSets(self, data):
        """Publish a head-to-head result, unless a newer one already landed.
        True if it was written.

        The request timestamp is the older guard (from before the requests
        were numbered) and stays: it is what the provider's answer carries.
        """
        lastUpdateTime = StateManager.Get(
            f"{self.prefix}.recent_sets.request_time", 0)
        if data.get("request_time", 0) <= lastUpdateTime:
            return False
        StateManager.Set(f"{self.prefix}.recent_sets", {
            "state": "done",
            "sets": data.get("sets"),
            "request_time": data.get("request_time"),
        })
        return True

    # ── last sets (per player) ───────────────────────────────────────────

    def _RefreshLastSets(self, team):
        # Unlike the Start.gg-only statistics below, any loaded provider is
        # asked (the provider answers nothing when none is loaded).
        with StateManager.lock:
            # Numbered even when nothing is fetched: an answer still in
            # flight for an earlier request is superseded all the same.
            asked = self._Ask(self.LAST_SETS, team)
            if not self.IsSingles():
                return
            playerId = self.PlayerId(team)
            if not playerId:
                self.ClearLastSets(team)
        logger.info(f"Stats: last sets for team {team}: {'asking' if playerId else 'no player id'}")
        fetcher = StatsService.fetcher
        if playerId and fetcher is not None:
            fetcher.LastSets(playerId, team, self._Answer(
                self.LAST_SETS, team, asked, [playerId],
                self.UpdateLastSets))

    def ClearLastSets(self, playerNumber):
        # Unchanged is not written (see MarkRecentSetsLoading).
        with StateManager.lock:
            self._Forget(self.LAST_SETS, int(playerNumber))
            StateManager.SetIfChanged(
                f"{self.prefix}.last_sets.{playerNumber}", {})

    def UpdateLastSets(self, data):
        """Publish a player's last sets. True: they are always written."""
        playerNumber = data.get("playerNumber")
        with StateManager.SaveBlock():
            # Reset first so sets from the previous player don't linger when
            # the new player has fewer sets (keys are sequential 1..N).
            StateManager.Set(f"{self.prefix}.last_sets.{playerNumber}", {})
            for index, set_ in enumerate(data.get("last_sets", []), start=1):
                StateManager.Set(
                    f"{self.prefix}.last_sets.{playerNumber}.{index}", {
                        "phase_id": set_.get("phase_id"),
                        "phase_name": set_.get("phase_name"),
                        "round_name": set_.get("round_name"),
                        "player_score": set_.get("player1_score"),
                        "player_seed": set_.get("player1_seed"),
                        "player_team": set_.get("player1_team"),
                        "player_name": set_.get("player1_name"),
                        "oponent_score": set_.get("player2_score"),
                        "oponent_seed": set_.get("player2_seed"),
                        "oponent_team": set_.get("player2_team"),
                        "oponent_name": set_.get("player2_name"),
                    })
        return True

    # ── placement history (per player) ───────────────────────────────────

    def _RefreshHistorySets(self, team):
        startGG = self._IsStartGG()
        with StateManager.lock:
            # Numbered even when nothing is fetched (see _RefreshLastSets).
            asked = self._Ask(self.HISTORY_SETS, team)
            if not (startGG and self.IsSingles()):
                return
            playerId = self.PlayerId(team)
            if not playerId:
                self.ClearHistorySets(team)
                return
        StatsService.fetcher.HistorySets(
            playerId, team, asked.videogame, self._Answer(
                self.HISTORY_SETS, team, asked, [playerId],
                self.UpdateHistorySets))

    def ClearHistorySets(self, playerNumber):
        # Unchanged is not written (see MarkRecentSetsLoading).
        with StateManager.lock:
            self._Forget(self.HISTORY_SETS, int(playerNumber))
            StateManager.SetIfChanged(
                f"{self.prefix}.history_sets.{playerNumber}", {})

    def UpdateHistorySets(self, data):
        """Publish a player's placements. True: they are always written."""
        playerNumber = data.get("playerNumber")
        with StateManager.SaveBlock():
            # Same stale-key reset as UpdateLastSets.
            StateManager.Set(f"{self.prefix}.history_sets.{playerNumber}", {})
            for index, set_ in enumerate(
                    data.get("history_sets", []), start=1):
                month, day, year = _EventDate(set_.get("event_date"))
                StateManager.Set(
                    f"{self.prefix}.history_sets.{playerNumber}.{index}", {
                        "placement": set_.get("placement"),
                        "event_name": set_.get("event_name"),
                        "tournament_name": set_.get("tournament_name"),
                        "entrants": set_.get("entrants"),
                        "event_date_month": month,
                        "event_date_day": day,
                        "event_date_year": year,
                    })
        return True

    # ── upset factor ─────────────────────────────────────────────────────

    def UpdateUpsetFactor(self):
        """Publish |seed distance| for the current pairing, or 0.

        Fully local: the seeds are already in the state, so this is the one
        statistic with no fetch behind it.
        """
        if not self._HasStatistics():
            return
        key = f"{self.prefix}.upset_factor"
        if not self.IsSingles():
            StateManager.SetIfChanged(key, 0)
            return

        bracket_type = StateManager.Get(
            "score.bracket_type", "DOUBLE_ELIMINATION")
        p1 = StateManager.Get(f"{self.prefix}.team.1.player.1.seed")
        logger.debug(
            f"Scoreboard {self.scoreboardNumber} - P1 Seed: " + str(p1))
        p2 = StateManager.Get(f"{self.prefix}.team.2.player.1.seed")
        logger.debug(
            f"Scoreboard {self.scoreboardNumber} - P2 Seed: " + str(p2))
        if p1 and p2:
            StateManager.SetIfChanged(key, abs(
                self.CalculatePlacementMath(bracket_type, int(p1))
                - self.CalculatePlacementMath(bracket_type, int(p2))))
        else:
            # One (or both) seeds missing: reset instead of leaving the
            # previous pairing's upset factor in state.
            StateManager.SetIfChanged(key, 0)

    # Calculation of Seeding/Placement to determine
    # Upset Factor or Seeding Performance Rating
    #
    # bracket_type [STRING] = The bracket type returned from Start.GG
    #
    # x [INTEGER] = The seeding/placement value being used to determine
    # the end product (Ex. Seeding for UF or Seeding/Placement for SPR)
    @staticmethod
    def CalculatePlacementMath(bracket_type, x):
        # Due to how the logs works, if the player is first seed,
        # the value will always be 0 and no math needs to be done.
        if x <= 1:
            return 0

        single_elim_calc = math.floor(math.log2(x - 1))
        double_elim_calc = math.ceil(math.log2((2 * x) / 3))

        # Double Elimination Sum of Values
        if bracket_type == "DOUBLE_ELIMINATION":
            return single_elim_calc + double_elim_calc
        # Single Elimination Sum of Values
        elif bracket_type == "SINGLE_ELIMINATION":
            return single_elim_calc
        else:
            return 0

    # ── stream queue ─────────────────────────────────────────────────────
    #
    # Board-independent (it writes the two roots below, not score.{n}), but
    # it arrives from the same provider as the statistics, and the fetcher
    # relays it (AutonaStatsUtil).

    @staticmethod
    def UpdateStreamQueue(data):
        """Publish the provider's stream queue and the stream it is for.

        Each is written only when it changed: the provider re-sends the
        same queue, and an identical Set still runs a save cycle (a deep
        clone of the whole state and a diff while a board has edits
        pending) for no delta.
        """
        channel = SettingsManager.Get("twitch_username")
        # The compare and the write are one step under the state lock (the
        # outermost lock; nothing here waits on another thread).
        with StateManager.lock, StateManager.SaveBlock():
            StateManager.SetIfChanged("streamQueue", data)
            # An absent key is written even for None, so a new state keeps
            # its `"currentStream": null` in the output files.
            if (StateManager.Get("currentStream", _ABSENT) is _ABSENT
                    or StateManager.Get("currentStream") != channel):
                StateManager.Set("currentStream", channel)
