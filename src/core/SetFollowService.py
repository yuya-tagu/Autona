"""Set loading and following: which set a board shows, and keeping it
current (ADR-005 S3e-7).

Until S3e-7 this was the board widget's: ``NewSetSelected`` decided what a
newly selected set means (the clears, which set is followed and how, the
fetch), two QTimers on the board polled the provider every 5 seconds, the
provider adapter's workers resolved a station / stream to its current set
and answered into the board's signals, and ``ChangeSetData`` poured a
payload into the state. A shell without the board -- the headless one --
could not load a set at all (503), and the answers crossed through a
Worker's own signals object, which could be collected before the main
thread delivered them (the set load silently did nothing).

What is here, per board (`SetFollowService(n)`; the state is class-level,
keyed by board, so the board, the web operations and the timer's tick share
it):

- ``LoadSet(data)``: the logic of ``NewSetSelected``. ``data`` is the set
  window's / the web's / a station's ``{"id", "auto_update", "no_mains",
  ...}``. A set the board does not already show clears the players and the
  score, is recorded as followed (``SetLoadService.BeginSet``) and fetched;
  the answer is applied once it arrives (``UpdateSetData``). With no
  tournament loaded nothing happens: nothing could be fetched, so nothing
  is cleared (the board cleared the players and the score all the same
  until the S3e-7 review).
- polling: while ``general.disable_autoupdate`` is off, every load
  (re)starts a 5-second poll of what it loaded: the set again (an update,
  not a reload), the stream queue, and for a station / stream follow the
  station's current set. The clock is the shell's (``fetcher``); core keeps
  what is polled and asks the clock to follow (``Poll``).
- ``FollowStation(station)``: the station window's station or stream:
  its current set is looked up and loaded. The sets queued behind a
  station are not fetched: nothing showed them (``score.{n}.station_queue``
  stays the ``{}`` it has always been: the recorded tree's answer never
  arrived), so fetching them only added start.gg requests (ADR-005 S3f-3).
- ``PullStream(channel)``: the web's pull of the streamer's channel, which
  its auto-update switch repeats every few seconds. A pull while the board
  follows the channel is a tick -- the channel's set is looked up again and
  loaded only when it is another one; any other pull starts following the
  channel, and loads its set unless the board shows it already (the set
  loaded last: a switch turned on over a set loaded by hand keeps it).
  Following it afresh on every pull cleared the board and fetched the set
  again each time: the score went back to 0, and the board stayed empty for
  as long as the fetch took.
- ``StopFollowing(forget)``: the timer row's cancel button.
- ``ApplySetPayload(data)``: the logic of ``ChangeSetData`` -- a payload
  (a fetched set, a POST /score) into the board's state in one save cycle.
- ``Snapshot()``: what the board follows, for v1 (ADR-005 S4v), from any
  thread. Not in the state: it is what the board's clock and lookups run on,
  and the board's own writes are the golden's. ``changes`` tells that it
  changed (another station, a poll started or stopped, a set forgotten with no
  write to tell it, a set length kept from the match before): the web
  server's ``scoreboard_follow``, which carries nothing but the board.

Late answers. Request numbers decide whether an answer still applies, and
each is checked where the board's operations run (the host, below), as the
first thing there -- as is everything that changes them (a load, a follow,
the cancel, the tick). A check and the decision it checks against never
interleave: a web load-set landing right after a lookup's check waits for
the lookup's load to finish, and replaces it.

- a fetched set is dropped when it is not the set the board loaded last
  (``SetLoadService.IsStaleUpdate``, as before), and when a newer full load
  was started since it was asked for (``_loads``): an update answering
  after the operator loaded the set again does not land on the fresh load;
- a station / stream lookup -- a pull's or a tick's, one sequence -- is
  taken only when it is newer than every lookup taken before and nothing
  else decided what the board follows since it was asked for: a set loaded
  by hand or from the web, another station, the cancel button
  (``_lookups``). Two lookups answering in the other order left the older
  one's set on the board; one answering after a set loaded by hand loaded
  the station's set over the operator's.

A full load whose fetch fails -- an answer with no set, an error, no fetch
-- leaves the board cleared for the set and showing none of it. The set is
then no longer recorded as the one loaded (``_LoadFailed``): the next pull,
lookup, tick or the same set chosen again loads it again. It was skipped as
the set already shown, and the board stayed empty.

Threads. Every operation -- what it decides and what it writes -- runs
through the board host (``boardHost()``: under its lock, on the calling
thread, one at a time with the web's -- in both shells since ADR-005 S4ad;
the desktop's ran it on the GUI thread until then), the fetcher's answers
arrive on the main thread and go through it too, and
nothing here waits for another thread: the fetches are started, never
joined, and no lock of this module is held while calling out (pitfalls
#17).

The fetcher's interface (``AutonaSetFollowUtil``): ``Available()`` says
whether a tournament is loaded; ``Match(setId, onResult, onError)``,
``StreamQueue()``, ``StationSets(stationId, onResult)``, ``StreamSet(name,
onResult)`` start a fetch (False when no tournament is loaded) and call
``onResult(data)`` on the main thread when
it answers -- ``Match``'s ``onError(error)`` when it raised; ``Poll(board)``
makes the board's clock follow
``PollGeneration(board)``; ``RemainingMs(board)`` is the time to the next
tick, or None, from any thread. (``FollowChanged(board)``, which told the
Qt board what it follows changed, went in ADR-005 S4ad: ``changes`` tells
the web server.)

Import side effects: none (pitfalls #1).
"""
import copy
import threading

from loguru import logger

from .Actions import AutonaActions
from .Observable import ObserverChannel
from .PlayerDB import PlayerDB
from .PlayerService import PlayerService, SlotChange
from .SetLoadService import SetLoadService
from .SettingsManager import SettingsManager
from .StateManager import StateManager
from .StatsService import StatsService


class SetFollowService:
    """The set loading and following of one board (one of
    AutonaActions.EDIT_BOARDS: 1 / 2, or 11 / 12, where their next match is
    prepared)."""

    # The interval of the poll, as the board's QTimer had it.
    POLL_MS = 5000

    # Registered by bootstrap_core(): the provider and the clock
    # (AutonaSetFollowUtil), and where a board operation runs -- a callable
    # answering the board host (AutonaWebOperations.boardHost, read when it
    # is used: core does not import the web layer). None: nothing is
    # fetched / the operation runs on the calling thread.
    fetcher = None
    boardHost = None

    # (board): what Snapshot() answers about the station, the poll or the kept
    # set length changed, or its set was forgotten with no write to the board
    # to tell it (a load that failed, a station chosen afresh). A set the
    # board writes is told by its own state. Only for a change: a cancel with nothing to cancel is
    # silent. Told where the board's operations run, possibly with
    # StateManager.lock held: a subscriber only takes note (pitfalls
    # #17).
    changes = ObserverChannel("set_follow_changes")

    _lock = threading.RLock()
    # {board: {"data", "mode", "identifier", "generation"}}: what the poll
    # follows. No entry: not polling.
    _polls = {}
    # {board: station dict}: the station / stream followed (the window's
    # `lastStationSelected`), kept through a set loaded by hand.
    _stations = {}
    # {board: int}: the request number of the newest station / stream
    # lookup taken, or of the latest decision about what the board follows
    # (a set loaded, a follow, the cancel). A lookup's answer is taken only
    # above it (_TakeLookup).
    _lookups = {}
    # {board: int}: the request number of the latest full load.
    _loads = {}
    # {board: (set id, set length)}: the set loaded last when its payload
    # carried no length and the board kept the one of the match before
    # (start.gg's offline sets, every Hivee set). What Snapshot()'s
    # `bestOfKept` is answered from.
    _keptBestOf = {}
    # {board: int}: the full load whose answer is not applied yet (Loading).
    _loading = {}
    # The boards showing a set loaded by hand since their station / stream
    # was chosen (HandOver).
    _byHand = set()
    # Every request number, of every kind and board: one sequence.
    _counter = 0

    def __init__(self, scoreboardNumber):
        self.scoreboardNumber = AutonaActions._asInt(
            scoreboardNumber, scoreboardNumber)
        self.setLoad = SetLoadService(self.scoreboardNumber)

    # ── registrations ────────────────────────────────────────────────────

    @classmethod
    def _Host(cls):
        host = cls.boardHost() if cls.boardHost is not None else None
        return host if host is not None else _CallerThread()

    @classmethod
    def _Fetcher(cls):
        return cls.fetcher if cls.fetcher is not None else _NoFetcher()

    @staticmethod
    def Polling() -> bool:
        """Whether a load starts polling: `general.disable_autoupdate` off.
        The desktop turns the setting on at every launch (TurnOffPolling;
        a board's toggle left the UI), and the settings page's "Disable
        automatic set updating" switch turns it off again until the next
        launch (the next board build until ADR-005 S4ac-1). A shell that
        never wrote the key does not poll: there is no web operation to stop
        it."""
        return not SettingsManager.Get("general.disable_autoupdate", True)

    @staticmethod
    def TurnOffPolling():
        """What the desktop does as it makes a 1v1 / team board
        (AutonaActions.EnsureBoard with `panel`, ADR-005 S4y), i.e. at
        launch since S4ac-1 (AutonaActions.MakeBoards; as it first built a
        board's widgets until then, and the board's constructor until S4t):
        polling left the board's UI, so a stale setting from an older
        session must not keep it running. Not part of the shared launch write
        (AutonaActions.SeedFreshBoard): on the headless shell the setting is
        the operator's (Polling).

        When the launch could not read settings.json, this is its first
        write: SettingsManager reads the file again first (adopted, or a
        corrupt one moved aside) and writes nothing while it still cannot be
        opened -- Polling then reads the key as on, which is what this would
        write. It used to skip the write itself (ADR-005 S4ac-1, review D)."""
        SettingsManager.Set("general.disable_autoupdate", True)

    @classmethod
    def _Next(cls):
        with cls._lock:
            cls._counter += 1
            return cls._counter

    def _Bump(self):
        """Something decided what the board follows: every lookup asked for
        until now answers for nothing."""
        number = self._Next()
        with SetFollowService._lock:
            SetFollowService._lookups[self.scoreboardNumber] = number

    def _TakeLookup(self, number):
        """In the host: whether the answer of lookup `number` is still the
        board's to load -- newer than every lookup taken, and asked for
        after the last decision about what the board follows. Taken, it
        drops the older ones still to answer."""
        with SetFollowService._lock:
            if number <= SetFollowService._lookups.get(
                    self.scoreboardNumber, 0):
                return False
            SetFollowService._lookups[self.scoreboardNumber] = number
            return True

    # ── what the board follows (read by the board's timer row) ──────────

    @classmethod
    def PollGeneration(cls, board):
        """The number of the board's running poll, or None when it polls
        nothing. A new number is a new 5 seconds."""
        with cls._lock:
            poll = cls._polls.get(AutonaActions._asInt(board, board))
            return None if poll is None else poll["generation"]

    def Following(self):
        """(mode, identifier) of the running poll -- "set", "stream" or
        "station", and the stream / station it follows -- or None."""
        with SetFollowService._lock:
            poll = SetFollowService._polls.get(self.scoreboardNumber)
            return None if poll is None else (poll["mode"],
                                              poll["identifier"])

    def SecondsLeft(self):
        """Whole seconds to the next tick, or None when not polling."""
        if self.Following() is None:
            return None
        remaining = self._Fetcher().RemainingMs(self.scoreboardNumber)
        if remaining is None or remaining < 0:
            return None
        return int(remaining / 1000)

    def Station(self):
        with SetFollowService._lock:
            return SetFollowService._stations.get(self.scoreboardNumber)

    def Snapshot(self) -> dict:
        """What the board follows, from any thread, three things that come
        apart. `station`: the station / stream followed ({"type", "id",
        "identifier"}), kept through a set loaded by hand and with polling off
        (the desktop's default: a follow is then one lookup). `poll`: what is
        polled ({"mode", "identifier", "secondsLeft"}), None while not.
        `pollingEnabled`: whether a load starts polling. `setId`: the set
        loaded last, as a string, or None. `bestOfKept`: the set length the
        board kept from the match before, that set having brought none
        (_NoteBestOf), or None; a board with another length by now has had
        it changed since (not told: the board's own write tells it). With no
        set loaded, the length a started match left for the next one
        (HandOver)."""
        with SetFollowService._lock:
            station = SetFollowService._stations.get(self.scoreboardNumber)
            station = None if station is None else {
                "type": station.get("type"), "id": station.get("id"),
                "identifier": station.get("identifier")}
            kept = SetFollowService._keptBestOf.get(self.scoreboardNumber)
        following = self.Following()
        poll = None if following is None else {
            "mode": following[0], "identifier": following[1],
            "secondsLeft": self.SecondsLeft()}
        setId = self.setLoad.lastSetSelected
        setId = None if setId is None else str(setId)
        return {"station": station, "poll": poll,
                "pollingEnabled": self.Polling(),
                "setId": setId,
                "bestOfKept": kept[1] if kept is not None
                and kept[0] == setId else None}

    # ── loading a set (the board's NewSetSelected) ──────────────────────

    def LoadSet(self, data):
        """Show set `data` on the board (see the module docstring), loaded
        by hand or from the web."""
        host = self._Host()
        host.Run(lambda: self._Load(host, data, chosen=True))

    def _Load(self, host, data, chosen=False, lookedUp=False):
        """The load itself, in the host. `chosen`: a set loaded by hand or
        from the web, which a lookup still to answer must not replace.
        `lookedUp`: a lookup's set, the one shown whichever type its id
        comes in (the lookups answer an int, the web loads a str)."""
        fetcher = self._Fetcher()
        board = self.scoreboardNumber
        if not fetcher.Available():
            logger.info(f"score.{board}: no tournament loaded, set "
                        f"{data.get('id')} not loaded")
            return
        setId = data.get("id")
        shown = self.setLoad.lastSetSelected
        if lookedUp:
            loads = setId is not None and str(setId) != str(shown) \
                and not self._IsOnAir(setId)
        else:
            # `!=` on the raw ids, as before: the set window hands an int,
            # the web a str.
            loads = setId is not None and setId != shown
        if loads:
            with SetFollowService._lock:
                if chosen:
                    SetFollowService._byHand.add(board)
                elif lookedUp:
                    SetFollowService._byHand.discard(board)
        if loads and chosen:
            # A lookup still to answer must not replace it. Bumped where
            # the lookups are checked: one checked before this loads its set
            # first, and this replaces it. Only a load that loads decides:
            # the set shown chosen again, or nothing to fetch it from,
            # leaves the follow as it was.
            self._Bump()
        if self.Polling():
            self._StartPoll(data)
        with StateManager.SaveBlock():
            fetcher.StreamQueue()
            if loads:
                noMains = data.get("no_mains") \
                    if data.get("no_mains") is not None else False
                # The previous set's players and score go first: a set's
                # score arrives as 0-0 until it is reported, and is not
                # written as such (ClearScore, not ResetMatch: the round
                # name / phase / pool stay until the new set brings its
                # own). The clear forgets the set loaded last, which
                # is why it is recorded after it.
                host.ClearPlayers(board, no_mains=noMains)
                AutonaActions.instance.ClearScore(board)
                self.setLoad.lastSetSelected = setId
                station = self.Station()
                self.setLoad.BeginSet(
                    setId, data.get("auto_update"),
                    station.get("identifier") if station else None)
                self._RequestMatch(setId, True, noMains)

    def _IsOnAir(self, setId) -> bool:
        """On the board a next match is prepared on: whether `setId` is the
        set the scoreboard shows now. A station followed there still has it
        as its current set while the match runs, and it is not the next one.
        A scoreboard cleared since shows none: the set may be prepared."""
        for shown, nextBoard in AutonaActions.NEXT_BOARDS.items():
            if nextBoard == self.scoreboardNumber:
                current = SetLoadService(shown).setShown
                return current is not None and str(current) == str(setId)
        return False

    def Loading(self) -> bool:
        """In the host: whether the board was cleared for a set whose fetch
        has not answered yet. Not one a clear forgot since: its answer will
        be dropped (IsStaleUpdate)."""
        with SetFollowService._lock:
            return self.scoreboardNumber in SetFollowService._loading \
                and self.setLoad.lastSetSelected is not None

    def _LoadAnswered(self, seq):
        """In the host: full load `seq` was applied, dropped or failed."""
        with SetFollowService._lock:
            if SetFollowService._loading.get(self.scoreboardNumber) == seq:
                del SetFollowService._loading[self.scoreboardNumber]

    def _RequestMatch(self, setId, overwrite, noMains, tick=False):
        """In the host: fetch set `setId`, a full load (`overwrite`) or an
        update. `tick`: the poll's update, which its next tick waits for
        (Tick)."""
        seq = self._Next()
        if overwrite:
            with SetFollowService._lock:
                SetFollowService._loads[self.scoreboardNumber] = seq
                SetFollowService._loading[self.scoreboardNumber] = seq
        if tick:
            with SetFollowService._lock:
                poll = SetFollowService._polls.get(self.scoreboardNumber)
                if poll is not None:
                    poll["fetching"] = seq
        started = self._Fetcher().Match(
            setId,
            lambda data: self._OnMatch(seq, setId, data, overwrite, noMains),
            lambda error: self._OnMatchFailed(seq, setId, error))
        if not started:
            self._TickAnswered(seq)
            self._LoadFailed(seq, setId, "nothing to fetch it from")

    def _TickAnswered(self, seq):
        """Fetch `seq` answered (or never started): if it is the poll's
        update its next tick waits for, that tick fetches again."""
        with SetFollowService._lock:
            poll = SetFollowService._polls.get(self.scoreboardNumber)
            if poll is not None and poll.get("fetching") == seq:
                del poll["fetching"]

    def _OnMatch(self, seq, setId, data, overwrite, noMains):
        self._TickAnswered(seq)
        if not isinstance(data, dict) or data.get("id") is None:
            # No set in the answer: the provider's requests failed (it
            # answers what it has, with no id), or it knows no such set.
            self._OnMatchFailed(seq, setId, "the answer has no set")
            return
        data.update({"overwrite": overwrite, "no_mains": noMains})
        self.UpdateSetData(data, _request=seq)

    def _OnMatchFailed(self, seq, setId, error):
        self._TickAnswered(seq)
        self._Host().Run(lambda: self._LoadFailed(seq, setId, error))

    def _LoadFailed(self, seq, setId, error):
        """In the host: the fetch of full load `seq` failed. The board was
        cleared for set `setId` and shows none of it, so the set is no
        longer recorded as loaded: the next pull, lookup or the set chosen
        again loads it again, and so does the next tick of a poll following
        it (an update would be dropped, there being no set to update).
        Nothing for an update, a load another replaced, or a set a clear
        forgot since."""
        board = self.scoreboardNumber
        self._LoadAnswered(seq)
        with SetFollowService._lock:
            if SetFollowService._loads.get(board) != seq:
                return
            poll = SetFollowService._polls.get(board)
        if self.setLoad.lastSetSelected is None or \
                str(self.setLoad.lastSetSelected) != str(setId):
            return
        logger.warning(f"score.{board}: set {setId} was not loaded "
                       f"({error}); it loads again when asked for again")
        self.setLoad.lastSetSelected = None
        if poll is not None and str(poll["data"].get("id")) == str(setId):
            with SetFollowService._lock:
                poll["retry"] = True
        SetFollowService.changes.notify(board)

    def _Superseded(self, request):
        """Whether a full load was started after fetch `request`."""
        with SetFollowService._lock:
            return request < SetFollowService._loads.get(
                self.scoreboardNumber, 0)

    def UpdateSetData(self, data, _request=None):
        """A fetched set: applied unless the board moved on (see the module
        docstring). With `general.disable_overwrite`, each team's first
        entrant keeps what the local player database knows of them; a team
        with no entrant yet is left as it is."""
        host = self._Host()

        def run():
            try:
                return apply()
            finally:
                if _request is not None:
                    self._LoadAnswered(_request)

        def apply():
            if _request is not None and self._Superseded(_request):
                return None
            if SetLoadService.IsStaleUpdate(
                    data, self.setLoad.lastSetSelected):
                return None
            if SettingsManager.Get("general.disable_overwrite", False):
                db = PlayerDB.instance
                for team in data.get("entrants") or []:
                    if db is None or not team or not isinstance(
                            team[0], dict):
                        continue
                    tag = team[0].get("gamerTag")
                    if not tag:
                        continue
                    # Copy under the DB lock: Get returns the live dict
                    # that the entrants worker may be writing.
                    with db.lock:
                        stored = copy.deepcopy(db.Get(tag))
                    if isinstance(stored, dict):
                        team[0] = team[0] | stored
            return self.ApplySetPayload(data)

        SaveRecord(host.Run(run))

    # ── polling ──────────────────────────────────────────────────────────

    def _StartPoll(self, data):
        """In the host."""
        mode = data.get("auto_update")
        station = self.Station()
        identifier = station.get("identifier") \
            if station and mode in ("stream", "station") else None
        with SetFollowService._lock:
            SetFollowService._polls[self.scoreboardNumber] = {
                "data": data, "mode": mode, "identifier": identifier,
                "generation": self._Next()}
        self._Fetcher().Poll(self.scoreboardNumber)
        SetFollowService.changes.notify(self.scoreboardNumber)

    def Tick(self):
        """The poll's 5 seconds are up: the set again (an update), the
        stream queue, and a station's / stream's current set. A set whose
        load failed is loaded again instead (_LoadFailed).

        Nothing is fetched while the poll's previous update has not
        answered (ADR-005 S3f-2 review): with start.gg slow, each tick
        queued two or three more fetches behind the ones still waiting, on
        a job lane every tournament fetch shares, and the queue only grew.
        Its answer lets the next tick fetch again; a new poll (a load, a
        follow) starts without one."""
        host = self._Host()

        def run():
            board = self.scoreboardNumber
            with SetFollowService._lock:
                poll = SetFollowService._polls.get(board)
                retry = poll is not None and poll.pop("retry", False)
                fetching = None if poll is None else poll.get("fetching")
            if poll is None:
                return
            data = poll["data"]
            if retry and self.setLoad.lastSetSelected is None:
                self._Load(host, data)
                return
            if fetching is not None:
                logger.info(f"score.{board}: the last poll's update has not "
                            "answered yet; this tick fetches nothing")
                return
            if not self._IsOnAir(data.get("id")):
                self._RequestMatch(data.get("id"), False, False, tick=True)
            self._Fetcher().StreamQueue()
            if data.get("auto_update") in ("stream", "station"):
                self._Resolve()

        host.Run(run)

    def StopFollowing(self, forget=False):
        """Stop polling; with `forget` (the cancel button), also forget the
        station and the followed set -- and the set loaded last with it."""
        def run():
            board = self.scoreboardNumber
            with SetFollowService._lock:
                stopped = SetFollowService._polls.pop(board, None) is not None
                if forget and SetFollowService._stations.pop(
                        board, None) is not None:
                    stopped = True
            self._Bump()
            self._Fetcher().Poll(board)
            if forget:
                self.setLoad.ClearSetTracking()
            if stopped:
                SetFollowService.changes.notify(board)

        self._Host().Run(run)

    # ── the next match starts (NextMatchService) ─────────────────────────

    def HandOver(self, shown, keptBestOf):
        """In the host: the set prepared on this board (11 / 12) goes on
        board `shown` (its SetFollowService), and this board is left for the
        match after it.

        `shown` has it as if loaded by hand: whatever was still to answer for
        its set before is dropped, and the set is polled for its score when
        polling is on. A match prepared without a set leaves it polling
        nothing. The station it followed is kept, as through a set loaded by
        hand.

        This board goes on following a station / stream, a lookup still to
        answer included -- its next set loads here (_IsOnAir) -- unless a set
        loaded by hand since is what it had.
        `keptBestOf`: the set length left on it, for Snapshot (0: none)."""
        setId = self.setLoad.setShown
        cls, board = SetFollowService, self.scoreboardNumber

        shown._Bump()
        changed = shown.setLoad.lastSetSelected != setId
        shown.setLoad.lastSetSelected = setId
        polls = setId is not None and self.Polling()
        with cls._lock:
            cls._loads[shown.scoreboardNumber] = cls._Next()
            changed |= cls._keptBestOf.pop(
                shown.scoreboardNumber, None) is not None
            if not polls:
                changed |= cls._polls.pop(
                    shown.scoreboardNumber, None) is not None
        if polls:
            shown._StartPoll({"id": setId, "auto_update": "set"})
        else:
            self._Fetcher().Poll(shown.scoreboardNumber)
            if changed:
                cls.changes.notify(shown.scoreboardNumber)

        kept = (None, keptBestOf) if keptBestOf > 0 else None
        with cls._lock:
            poll = cls._polls.get(board)
            station = cls._stations.get(board)
            follows = station is not None and board not in cls._byHand
            cls._byHand.discard(board)
            changed = setId is not None or cls._keptBestOf.get(board) != kept
            if not follows:
                changed |= cls._polls.pop(board, None) is not None
                changed |= cls._stations.pop(board, None) is not None
            cls._keptBestOf.pop(board, None)
            if kept is not None:
                cls._keptBestOf[board] = kept
        if not follows:
            self._Bump()
            self._Fetcher().Poll(board)
        elif poll is not None and poll["mode"] == "set":
            # Of the set loaded by hand before the station was chosen, whose
            # lookup has not answered yet: the station's from now on.
            self._StartPoll({"id": poll["data"].get("id"),
                             "auto_update": station.get("type")})
        self.setLoad.ClearSetTracking()
        if changed:
            cls.changes.notify(board)

    # ── stations and streams ─────────────────────────────────────────────

    def FollowStation(self, station):
        """Follow `station` -- ``{"type": "station", "id", "identifier"}``
        or ``{"type": "stream", "identifier": channel}``: its current set is
        looked up and loaded, whatever the board shows now."""
        station = dict(station)
        self._Host().Run(lambda: self._Follow(station))

    def PullStream(self, channel):
        """The web's pull of the streamer's channel `channel` (see the
        module docstring): looked up again as a tick does if the board
        follows it, followed otherwise -- without forgetting the set shown,
        which stays if it is the channel's. Nothing with no tournament
        loaded."""
        def run():
            if not self._Fetcher().Available():
                logger.info(f"score.{self.scoreboardNumber}: no tournament "
                            "loaded, the stream is not pulled")
                return
            station = self.Station()
            if station and station.get("type") == "stream" \
                    and station.get("identifier") == channel:
                # The set shown stays; the lookup loads the channel's only
                # if it is another one.
                self._Resolve()
            else:
                self._Follow({"type": "stream", "identifier": channel},
                             reload=False)

        self._Host().Run(run)

    def _Follow(self, station, reload=True):
        """In the host: follow `station` and look its set up. `reload` (the
        station window): its set is loaded whatever the board shows -- the
        set loaded last is forgotten. A pull keeps it: the board shows the
        channel's set already when it is that one (the auto-update switch
        turned on over a set loaded by hand), and is not cleared for it."""
        changed = reload and self.setLoad.lastSetSelected is not None
        if reload and self.Loading():
            # Its answer is dropped, and the board stays cleared for it.
            self.setLoad.lastSetSelected = None
        elif reload:
            self.setLoad.ReloadNext()
        with SetFollowService._lock:
            SetFollowService._byHand.discard(self.scoreboardNumber)
            if SetFollowService._stations.get(
                    self.scoreboardNumber) != station:
                changed = True
            SetFollowService._stations[self.scoreboardNumber] = station
        self._Bump()
        if changed:
            SetFollowService.changes.notify(self.scoreboardNumber)
        self._Resolve()

    def _Resolve(self):
        """In the host: look the followed station's / stream's set up. Each
        lookup -- a pull's, a tick's, a follow's -- takes the next request
        number: its answer is loaded only if no newer one was."""
        station = self.Station()
        if not station:
            return
        number = self._Next()
        fetcher = self._Fetcher()
        if station.get("type") == "stream":
            fetcher.StreamSet(
                station.get("identifier"),
                lambda node: self._OnResolved(number, station, node))
        else:
            fetcher.StationSets(
                station.get("id"),
                lambda sets: self._OnStationSets(number, station, sets))

    def _OnStationSets(self, number, station, sets):
        host = self._Host()

        def run():
            if not self._TakeLookup(number):
                return
            # Only the first set is loaded; the sets queued behind it are
            # not fetched (see the module docstring).
            first = sets[0] if sets is not None and len(sets) > 0 else None
            self._LoadResolved(host, station, first)

        host.Run(run)

    def _OnResolved(self, number, station, node):
        host = self._Host()

        def run():
            if not self._TakeLookup(number):
                return
            self._LoadResolved(host, station, node)

        host.Run(run)

    def _LoadResolved(self, host, station, node):
        """In the host: the set a lookup found (none: an empty load)."""
        data = dict(node) if node else {}
        data["auto_update"] = station.get("type")
        self._Load(host, data, lookedUp=True)

    # ── a payload into the state (the board's ChangeSetData) ────────────

    def ApplySetPayload(self, data):
        """Apply a set payload to the board, in one save cycle.

        A fetched set, a POST /score: the match information, the scores,
        the set length, the losers flags, the bracket type, and either the
        two entrant rosters or one player (`team` / `player` / `data`). The
        prepared database record of a one-player payload's
        `savePlayerToDb` is returned, for the caller to save once it holds
        no lock (`SaveRecord`); None otherwise.
        """
        board = self.scoreboardNumber
        service = self.setLoad
        record = None
        with StateManager.SaveBlock():
            service.ApplyMatchInfo(data)
            service.ApplyScores(data)

            bestOf = service.BestOfFromSetData(data)
            if bestOf is not None:
                AutonaActions.instance.SetBestOf(board, bestOf)
            if self._NoteBestOf(data, bestOf):
                SetFollowService.changes.notify(board)

            # The flag and its team's " [L]" names (ADR-005 S2b). The
            # stream URL is the operator's (the dropdown): not written.
            service.ApplyLosers(data)

            upsetStale = False
            if data.get("entrants"):
                upsetStale = self._ApplyEntrants(data)
            else:
                applied, record = self._ApplySinglePlayer(data)
                if not applied:
                    # Neither entrants nor a team / player: nothing more to
                    # apply -- the bracket type included, as before (a
                    # payload carrying a bracket type carries entrants).
                    return None

            # The upset factor of the bracket type / roster this set brought.
            if service.ApplyBracketType(data) or upsetStale:
                StatsService(board).RefreshQuietly(StatsService.UPSET_FACTOR)
        return record

    def _NoteBestOf(self, data, bestOf) -> bool:
        """Record whether set payload `data` left the board with the length
        of the match before. A full load decides (`overwrite`); an update
        only when it brings a length after all. A board without a length (0)
        has kept none. True when the record changed: a payload writes no key
        for a length it does not carry, so nothing else tells it."""
        if not data.get("overwrite") and bestOf is None:
            return False
        setId = data.get("id")
        value = AutonaActions._asInt(StateManager.Get(
            f"score.{self.scoreboardNumber}.best_of", 0), 0)
        kept = (str(setId), value) if (
            bestOf is None and setId is not None and value > 0) else None
        with SetFollowService._lock:
            before = SetFollowService._keptBestOf.pop(
                self.scoreboardNumber, None)
            if kept is not None:
                SetFollowService._keptBestOf[self.scoreboardNumber] = kept
        return kept != before

    def _ApplyEntrants(self, data) -> bool:
        """Pour a set's two entrant rosters into the player slots.

        True when the upset factor is left to recalculate: the roster went
        from one player a side to several or back -- the factor is the
        seeds' distance in singles and 0 otherwise (StatsService.IsSingles)
        -- and no player's seed moved, which would have recalculated it
        already (PlayerService.Announce).
        """
        entrants = data.get("entrants")
        stats = StatsService(self.scoreboardNumber)
        wasSingles = stats.IsSingles()
        # The slots the larger side needs; the board's cards follow once the
        # save block is over -- the players load into the state's slots. The
        # operation of the board's PLAYERS spinbox and the Web's players
        # (AutonaActions.SetPlayersPerTeam): a board with no character slot
        # gives the new players the count core keeps for it (the host's /
        # the board's spinbox's until ADR-005 S4x).
        AutonaActions.instance.SetPlayersPerTeam(
            self.scoreboardNumber, len(max(entrants, key=lambda x: len(x))))
        singlesChanged = stats.IsSingles() != wasSingles
        seedMoved = False

        # One head-to-head fetch for the whole load, the last pairing's:
        # team 1's player asks with the previous set's team 2 still in
        # place, an answer always dropped (StatsService).
        with stats.DeferredHeadToHead():
            try:
                # `!=` kept exactly: no_mains comes from a provider payload, and
                # `1 != True` is False in Python.
                noMains = data.get("no_mains")
                if noMains is None:
                    noMains = False
                for t, team in enumerate(entrants):
                    stateTeam = self.setLoad.DisplayTeam(t + 1)

                    if len(team) > 1:
                        # The team name and the crest that follows from it.
                        self.setLoad.ApplyTeamName(
                            t + 1, data.get(f"p{t + 1}_name"))

                    for p, player in enumerate(team):
                        change = SlotChange()
                        if data.get("overwrite"):
                            # The full player dict carries the mains; the
                            # mains-only load is for the non-overwrite case.
                            change = self._ApplyPlayer(
                                stateTeam, p + 1, player, True, True, noMains)
                        else:
                            update = self._PlayerUpdate(data, player, noMains)
                            if update:
                                change = self._ApplyPlayer(
                                    stateTeam, p + 1, update, False, False)
                        seedMoved = seedMoved or change.seedChanged
            except Exception as e:
                logger.error(f"Error while setting entrants: {e}")
        return singlesChanged and not seedMoved

    @staticmethod
    def _PlayerUpdate(data, player, noMains):
        """What an update (not a full load) writes of one entrant's player:
        its `mains` when the set brings a selection -- unless the provider
        says this player's did not change (`selection_changed` False: Hivee,
        whose every read carries the characters; writing them again would
        put back the skin the operator picked) -- and the fields a provider
        filled in since the set was loaded (`filled_in`: Hivee's seed, X
        handle and avatar that were not there yet when the set was loaded,
        such as a seat decided later). {}:
        nothing to write. start.gg sends neither key: its mains whenever the
        set has a selection, as before."""
        update = dict(player.get("filled_in") or {})
        if (data.get("has_selection_data") and noMains != True  # noqa: E712 -- stored value may be 0/1 as well as a bool; == keeps the exact semantics
                and player.get("selection_changed", True)):
            update["mains"] = player.get("mains")
        return update

    def _ApplySinglePlayer(self, data):
        """A one-player payload (POST /score's `team` / `player` / `data`):
        (False, None) when it names no team or player.

        The state team is addressed directly (no swap flip): the caller
        names the side it is looking at. A slot the state does not have --
        a team other than 1 / 2, a player outside 1..the roster, "0" and
        negative numbers included -- is logged and nothing is written, as
        the legacy update-team route does (it used to be a list index, and
        "0" wrote team 2 / the last player). So is a load that raises.
        Applied all the same: the bracket type still follows.
        """
        team, player = data.get("team"), data.get("player")
        if not team or not player:
            return False, None
        board = self.scoreboardNumber
        record = None
        try:
            team_, player_ = int(team), int(player)
            if team_ not in (1, 2) or not \
                    1 <= player_ <= AutonaActions.RosterCount(board, team_):
                raise IndexError(f"team {team} has no player {player}")
            payload = data.get("data")
            self._ApplyPlayer(team_, player_, payload, True, False)
            if payload.get("savePlayerToDb", False):
                record = PlayerService(
                    _SlotPath(board, team_, player_)).PrepareSaveToDB()
        except Exception as e:
            logger.error(f"post_score: scoreboard {board} team {team} "
                         f"player {player} not written: {e}")
        return True, record

    def _ApplyPlayer(self, team, slot, data, loadFromDB, clear,
                     no_mains=False) -> SlotChange:
        """Load a player into slot `slot` of state team `team`
        (PlayerService.ApplyData, which asks for its statistics too), in one
        save cycle. (The host was told of it until ADR-005 S4ad, for the Qt
        cards' typed combo text: PlayerLoaded, empty since S4ac-3.)"""
        service = PlayerService(_SlotPath(self.scoreboardNumber, team, slot))
        with StateManager.SaveBlock():
            return service.ApplyData(data, loadFromDB, clear, no_mains)

    @classmethod
    def ForgetBoard(cls, board=None):
        """Drop what board `board` (every board: None) follows and loaded,
        and every answer still in flight for it. Used when discarding a
        pending set load and when the test harness rebuilds boards."""
        with cls._lock:
            for store in (cls._polls, cls._stations, cls._keptBestOf,
                          cls._loading):
                if board is None:
                    store.clear()
                else:
                    store.pop(AutonaActions._asInt(board, board), None)
            if board is None:
                cls._byHand.clear()
            else:
                cls._byHand.discard(AutonaActions._asInt(board, board))
            numbers = ({AutonaActions._asInt(board, board)}
                       if board is not None else
                       set(AutonaActions.EDIT_BOARDS) | set(cls._lookups)
                       | set(cls._loads))
            # Moved on, not dropped: a number back at 0 would let a lookup
            # or a fetch asked for before pass.
            for number in numbers:
                cls._lookups[number] = cls._Next()
                cls._loads[number] = cls._Next()
        SetLoadService.ForgetLastSets(board)
        if cls.fetcher is not None:
            for number in ((board,) if board is not None
                           else AutonaActions.EDIT_BOARDS):
                cls.fetcher.Poll(AutonaActions._asInt(number, number))


def SaveRecord(prepared):
    """The player database half of a one-player payload's `savePlayerToDb`
    (PlayerService.SaveRecordToDB), out of every lock: the database's change
    relay waits for the main thread (ADR-005 S3e-4 review)."""
    if prepared is not None:
        PlayerService.SaveRecordToDB(prepared)


def _SlotPath(board, team, player):
    return f"score.{board}.team.{team}.player.{player}"


class _CallerThread:
    """No board host registered: the operation runs here."""

    def Run(self, op):
        return op()

    def ClearPlayers(self, board, no_mains=False):
        AutonaActions.instance.ClearPlayers(board, no_mains)
        SetLoadService(board).lastSetSelected = None


class _NoFetcher:
    """No fetcher registered: nothing is fetched, and nothing ticks."""

    def Available(self):
        return False

    def Match(self, setId, onResult, onError=None):
        return False

    def StreamQueue(self):
        return False

    def StationSets(self, stationId, onResult):
        return False

    def StreamSet(self, name, onResult):
        return False

    def Poll(self, board):
        pass

    def RemainingMs(self, board):
        return None
