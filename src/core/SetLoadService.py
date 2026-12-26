"""Set loading: turning a provider payload into one board's state.

``AutonaScoreboardWidget.ChangeSetData`` (the Qt board, removed in ADR-005
S4ac-3) was the single largest write in the
app that had no reason to be Qt: 140 lines deciding what a loaded set means
-- which round name to show, whose score goes on which side, whether an
empty pool clears the previous one -- expressed entirely as widget
manipulation. It set a combo's text and emitted ``editingFinished`` so the
objectName-to-keypath lambda would write the key; it drove the score
spinboxes so their ``valueChanged`` would write the score. The state was the
*byproduct* of poking a form.

Since headless core Step 4b it is the other way round, matching what Step 3
did to the score: **this class decides and
writes, the board renders what it finds in the state** (the Qt board's
``_SyncSetFields`` / ``_SyncScoreDisplays`` until S4ac-3; the SCORE page
now). That
is what makes "an empty tournament_pool clears the pool but a phase-only web
edit does not touch it" a rule with a test instead of a comment above a
combo.

What deliberately did NOT move (and why):

- **Player data.** A player slot is ``core/PlayerService.py``'s: each
  entrant is loaded with ``PlayerService.ApplyData`` (ADR-005 S3e-3; it was
  ``AutonaScoreboardPlayerWidget.SetData``, which resolved the country,
  region, character, skin and variant against Qt models), the database
  merge, the bad-word filter and the catalogs included. What is here is the
  *addressing* (which entrant lands on which team once the teams have been
  swapped, see ``DisplayTeam``) and the team name that comes with it.
Best of: what a payload carries is read here (``BestOfFromSetData``), and
written by ``AutonaActions.SetBestOf`` -- the operation every entry point of
the set length shares since ADR-005 S2e (it was the BEST OF spinbox, which
the board drove from a set load).

Import side effects: none (pitfalls #1). An instance is bound to one
board and holds nothing of its own (the set loaded last is class-level, by
board), so anyone may make one: the board, the web operations and the set
follow (core/SetFollowService, ADR-005 S3e-7) do.
"""
import os

from loguru import logger

from .Actions import AutonaActions
from .PlayerService import RepublishTeamMergedNames
from .SettingsManager import SettingsManager
from .StateManager import StateManager

# Operator-supplied team crests, matched by lower-cased team name. Relative
# to the process CWD like every other mutable path (./out, ./user_data).
TEAM_LOGO_DIR = "./user_data/team_logo"


def _MatchText(value):
    """A match-bar field value as text, or None when it is not text-like."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return str(value)
    return None


class SetLoadService:
    """The set-loading rules of one board. Bound to ``score.{number}``.

    Which way round the two sides are is read from the state,
    ``score.{n}.teamsSwapped``, which ``AutonaActions.SwapTeams`` toggles
    (ADR-005 S2c). Until then the swap was a widget-to-widget copy of the
    player fields and the board's own ``teamsSwapped`` attribute was the
    authority, handed in here as a callable; the key was only its mirror.
    """

    # The provider id of the set each board last loaded ({board: id}; no
    # entry: none). Class-level since ADR-005 S3e-7: the board, the web
    # operations and the set follow (core/SetFollowService) each make their
    # own instance and must see the same one -- it was the board's instance
    # attribute, so with no board there was none.
    _lastSets = {}
    # {board: set id}: the set still shown though it is to be loaded again
    # (ReloadNext).
    _reloading = {}

    def __init__(self, scoreboardNumber):
        self.scoreboardNumber = scoreboardNumber

    @property
    def lastSetSelected(self):
        """The provider id of the set this board last loaded, or None
        (ADR-005 S2d; it was the board's own attribute). Outside the state
        on purpose: `score.{n}.set_id` says which set is *followed* and stays
        through a clear, while this is forgotten by every clear of the
        players, so that loading the same set again loads it again
        (SetFollowService.LoadSet skips a set it already has). It is also
        what an async refresh is checked against (IsStaleUpdate) and what
        the Web's get_set answers."""
        return SetLoadService._lastSets.get(self._boardKey())

    @lastSetSelected.setter
    def lastSetSelected(self, value):
        SetLoadService._reloading.pop(self._boardKey(), None)
        if value is None:
            SetLoadService._lastSets.pop(self._boardKey(), None)
        else:
            SetLoadService._lastSets[self._boardKey()] = value

    def ReloadNext(self):
        """Forget the set loaded last so that the next one loads whichever it
        is, the board still showing this one (a station chosen afresh)."""
        shown = self.setShown
        self.lastSetSelected = None
        if shown is not None:
            SetLoadService._reloading[self._boardKey()] = shown

    @property
    def setShown(self):
        """The set whose match the board shows: `lastSetSelected`, also
        while it is to be loaded again. None after a clear."""
        key = self._boardKey()
        return SetLoadService._lastSets.get(
            key, SetLoadService._reloading.get(key))

    def _boardKey(self):
        return AutonaActions._asInt(self.scoreboardNumber,
                                    self.scoreboardNumber)

    @classmethod
    def ForgetLastSets(cls, board=None):
        """Forget the set board `board` (every board: None) loaded last."""
        for store in (cls._lastSets, cls._reloading):
            if board is None:
                store.clear()
            else:
                store.pop(AutonaActions._asInt(board, board), None)

    # ── key paths ────────────────────────────────────────────────────────

    @property
    def prefix(self) -> str:
        return f"score.{self.scoreboardNumber}"

    def _teamKey(self, team, leaf) -> str:
        return f"{self.prefix}.team.{team}.{leaf}"

    # ── helpers ──────────────────────────────────────────────────────────

    def DisplayTeam(self, setTeam) -> int:
        """Which state-side team the set's team `setTeam` (1 or 2) lands on.

        The one rule the old code spelled out four times, once per thing it
        moved (scores, losers flags, team names, entrant rosters), each as
        its own list-reversal. After a swap the set's first entrant is shown
        on the right, so it writes ``team.2``.
        """
        setTeam = 1 if int(setTeam) == 1 else 2
        if StateManager.Get(f"{self.prefix}.teamsSwapped", False):
            return 3 - setTeam
        return setTeam

    @staticmethod
    def _asInt(value):
        """`value` as an int, or None when it is not a number at all.

        The score used to be handed straight to ``QSpinBox.setValue``, which
        raises on anything that is not an int -- inside a signal handler, so
        the traceback went to stderr and the rest of the set load was
        abandoned. Refusing the one key is the smaller failure.
        """
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            return value
        try:
            return int(str(value).strip())
        except (TypeError, ValueError):
            return None

    # Write `key` only when it would actually change; True if written (the
    # shared `StateManager.SetIfChanged`). Every write under a held prefix
    # marks the board dirty and lights the 反映 button, so re-writing a value
    # the state already holds would announce an edit the operator did not
    # make. The Qt path got this for free from the widgets (``setChecked`` /
    # ``setValue`` emit nothing when the value is unchanged); doing it here
    # keeps that property now that the write no longer goes through them.
    _SetIfChanged = staticmethod(StateManager.SetIfChanged)

    # ── match information (phase / pool / round) ─────────────────────────

    def ApplyMatchInfo(self, data) -> bool:
        """Write the round/phase/pool fields a set (or a web edit) carries.

        Three deliberately different tests, all of them load-bearing:

        - ``round_name`` / ``tournament_phase``: truthiness. An empty round
          name means "this payload does not carry one" -- ``set_route``
          builds ``{'round_name': match}`` from a query parameter, and a
          blank one must not wipe what the operator typed.
        - ``tournament_pool``: key *presence*. A set from a pool-less phase
          carries ``tournament_pool = ""`` and has to clear the previous
          pool, while a phase-only edit (no such key) must leave it alone.
        - ``match_en``: written unconditionally, which is how it has always
          behaved. It is the raw English long-form round text used by the
          English-only outputs (the YouTube title generator), and a payload
          that carries no ``round_name_en`` blanks it.
        """
        if not isinstance(data, dict):
            return False
        written = False

        roundName = data.get("round_name")
        if roundName is not None:
            roundName = _MatchText(roundName)
            if roundName is None:
                logger.warning("match info: round_name is {}, skipped",
                               type(data.get("round_name")).__name__)
        if roundName:
            written |= self._SetIfChanged(f"{self.prefix}.match", roundName)

        written |= self._SetIfChanged(
            f"{self.prefix}.match_en", data.get("round_name_en") or "")

        phase = data.get("tournament_phase")
        if phase is not None:
            phase = _MatchText(phase)
            if phase is None:
                logger.warning("match info: tournament_phase is {}, skipped",
                               type(data.get("tournament_phase")).__name__)
        if phase:
            written |= self._SetIfChanged(f"{self.prefix}.phase", phase)

        if "tournament_pool" in data:
            raw = data.get("tournament_pool")
            pool = "" if not raw else _MatchText(raw)
            if pool is None:
                logger.warning("match info: tournament_pool is {}, skipped",
                               type(raw).__name__)
            else:
                written |= self._SetIfChanged(f"{self.prefix}.pool", pool)

        return bool(written)

    # ── best of ───────────────────────────────────────────────────────────

    @classmethod
    def BestOfFromSetData(cls, data):
        """The set length a payload carries, or None when it carries none.

        Truthiness, which is how boards 1/2 have always read it
        (``if data.get("bestOf")`` in front of the spinbox): ``bestOf: 0``
        is "not carried" here, so set_route's / /api/v1's ``bestOf=0`` has
        never cleared it -- the resets do (``AutonaActions.SetBestOf(n,
        0)``). The crew board reads it with ``is not None``
        (``CrewBattleService.BestOfFromSetData``). A value that is not a
        number is dropped with a warning, where setValue() raised inside the
        set load.
        """
        if not isinstance(data, dict):
            return None
        raw = data.get("bestOf")
        if not raw:
            return None
        value = cls._asInt(raw)
        if value is None:
            logger.warning(f"Set load: ignoring non-numeric bestOf {raw!r}")
        return value

    # ── score ────────────────────────────────────────────────────────────

    def ApplyScores(self, data) -> bool:
        """Write the two team scores the payload carries.

        `reset_score` zeroes both first, exactly as the old code did by
        driving the spinboxes to 0 -- but the zero and the value that
        follows it now land in the same save cycle (the caller's block).

        `general.disable_scoreupdate` suppresses only the scores the payload
        brought, never the reset -- same as before.

        The games won (`game_winners`) follow the scores the payload leaves,
        so a reset that brings the same scores again keeps their order.
        """
        if not isinstance(data, dict):
            return False
        written = False
        with StateManager.SaveBlock(), StateManager.lock:
            if data.get("reset_score"):
                for setTeam in (1, 2):
                    written |= self._SetIfChanged(
                        self._teamKey(self.DisplayTeam(setTeam), "score"),
                        AutonaActions.SCORE_MIN)

            if not SettingsManager.Get("general.disable_scoreupdate", False):
                for setTeam in (1, 2):
                    raw = data.get(f"team{setTeam}score")
                    if raw is None:
                        continue
                    value = self._asInt(raw)
                    if value is None:
                        logger.warning(
                            f"Set load: ignoring non-numeric "
                            f"team{setTeam}score {raw!r}")
                        continue
                    written |= self._SetIfChanged(
                        self._teamKey(self.DisplayTeam(setTeam), "score"),
                        max(AutonaActions.SCORE_MIN,
                            min(AutonaActions.SCORE_MAX, value)))

            if written:
                AutonaActions._FollowGameWinners(self.scoreboardNumber)
        return bool(written)

    # ── losers bracket flag ──────────────────────────────────────────────

    def ApplyLosers(self, data) -> bool:
        """Write the loaded losers flag onto the display team it belongs to.

        Unlike a one-player payload (``SetFollowService._ApplySinglePlayer``),
        which addresses the state teams directly because its caller names
        the side it is looking at, this goes
        through ``DisplayTeam(setTeam)`` -- the web `set_route?losers=`
        query reuses the same `team{N}losers` payload shape as a set load,
        so it is treated as a set-team write and flips with the board's
        swap state. The neighboring `teamName=` query, by contrast, drives
        the QLineEdit in the literal `team{N}column` slot and does not flip
        (see AutonaWebOperations.set_route), and neither does
        `set_team_data`, whose caller names the team it means.

        That inconsistency predates this file (the old code reversed
        `losersContainers` the same way) and is **still open**: `losers=` is
        the odd one out among the web queries, so the consistent reading is
        that `team=` always means the column the operator is looking at.
        Making it so is a semantics change to a legacy REST route with no
        test coverage, on the one query an operator may already be using
        while swapped -- a product call, not a refactor, so it is recorded
        here rather than taken. (/api/v1's ``PATCH set`` no longer goes
        through here for its losers flag: it names the state team and calls
        ``AutonaActions.SetTeamLosers``, ADR-005 S2b.)

        A flag that changes takes its team's display names with it, in the
        same save cycle -- the " [L]" suffix, rebuilt from the slots' state by
        ``PlayerService.RepublishTeamMergedNames`` exactly as
        ``AutonaActions.SetTeamLosers`` does. The board used to do that half
        per player card (``_ApplyLosersToPlayers`` / ``_AdoptTeamLosers``).
        Slots a set load creates afterwards (a roster that grows) need
        nothing: their name is published once their entrant is in, and that
        reads the flag written here.
        """
        if not isinstance(data, dict):
            return False
        written = False
        with StateManager.SaveBlock():
            for setTeam in (1, 2):
                value = data.get(f"team{setTeam}losers")
                if value is None:
                    continue
                team = self.DisplayTeam(setTeam)
                if self._SetIfChanged(
                        self._teamKey(team, "losers"), bool(value)):
                    RepublishTeamMergedNames(self.scoreboardNumber, team)
                    written = True
        return written

    # ── team name and its crest ──────────────────────────────────────────

    def ApplyTeamName(self, setTeam, name):
        """Set one team's name and re-resolve the crest that goes with it.

        The crest lookup used to hang off the Qt board's QLineEdit's
        ``editingFinished`` (``AutonaScoreboardWidget.ExportTeamLogo``, gone
        with the Qt SCORE in ADR-005 S4ac-3), so a name written any other way
        silently kept the previous team's logo. Writing them together is
        what makes the pair a single operation.
        """
        team = self.DisplayTeam(setTeam)
        self._SetIfChanged(self._teamKey(team, "teamName"), name or "")
        self.PublishTeamLogo(team, name)

    def PublishTeamLogo(self, team, name):
        """Point ``team.{t}.logo`` at ./user_data/team_logo/<name>.png or None."""
        path = None
        if isinstance(name, str) and name:
            candidate = f"{TEAM_LOGO_DIR}/{name.lower()}.png"
            if os.path.exists(candidate):
                path = candidate
        self._SetIfChanged(self._teamKey(team, "logo"), path)

    # ── bracket type (board-independent) ─────────────────────────────────

    def ApplyBracketType(self, data) -> bool:
        """Publish the set's bracket type; True when the caller should
        recompute the upset factor.

        ``score.bracket_type`` sits beside the boards rather than inside one
        (AutonaStatsUtil reads it for the upset-factor math), so it is
        outside every held prefix and publishes immediately. The set of a
        match being prepared must not change it: its bracket type waits in
        ``score.{n}.bracket_type`` until the match starts
        (NextMatchService).

        The write is skipped when the value is unchanged (an identical Set
        still runs a save cycle, and a full-state diff when a held board is
        dirty), but the return value does not follow it: it is the caller's
        cue to recalculate the upset factor, and that has to happen on every
        payload that carries a bracket type -- the factor also depends on the
        seeds, which the same set load just rewrote. So True whether or not
        anything was written.
        """
        if not isinstance(data, dict) or not data.get("bracket_type"):
            return False
        key = f"{self.prefix}.bracket_type" \
            if StateManager.IsUnpublished(self.prefix) \
            else "score.bracket_type"
        StateManager.SetIfChanged(key, data.get("bracket_type"))
        return True

    # ── set lifecycle (which set this board is following) ────────────────

    def BeginSet(self, setId, autoUpdate=None, station=None):
        """Record which set the board is now showing, and how it follows it."""
        with StateManager.SaveBlock():
            StateManager.Set(f"{self.prefix}.set_id", setId)
            StateManager.Set(f"{self.prefix}.auto_update", autoUpdate)
            StateManager.Set(f"{self.prefix}.station", station)

    def ClearSetTracking(self):
        """Forget the followed set (the timer's cancel button), and the set
        loaded last with it."""
        self.lastSetSelected = None
        with StateManager.SaveBlock():
            self._SetIfChanged(f"{self.prefix}.auto_update", None)
            self._SetIfChanged(f"{self.prefix}.set_id", None)
            self._SetIfChanged(f"{self.prefix}.station", None)

    @staticmethod
    def IsStaleUpdate(data, lastSetSelected) -> bool:
        """True when an async set refresh must be dropped on arrival.

        Two cases, both of which used to be spelled out at the top of
        ``UpdateSetData``: an empty payload (the provider found nothing), and
        a payload for a set the operator has already navigated away from --
        an in-flight fetch answering after the next set was loaded would
        otherwise overwrite it with the previous match.
        """
        if not isinstance(data, dict) or not data or data.get("id") is None:
            return True
        return str(data.get("id")) != str(lastSetSelected)
