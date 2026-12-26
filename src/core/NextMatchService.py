"""Starting the next match: what was prepared goes on the scoreboard.

The next match of board 1 / 2 is prepared on a board of its own, 11 / 12
(``AutonaActions.NEXT_BOARDS``), edited, loaded and followed by the same
operations as the board itself, so that the running match's score can be
changed and applied meanwhile. Nothing of it is published
(``StateManager.KeepUnpublished``). ``NextMatchService(board).Start()`` puts it
on board 1 / 2 and publishes that board, in one save cycle, and leaves the
preparation board empty for the match after it.

Not copied: the statistics (emptied, and fetched again for the players now
shown),
``station_queue`` and the team colours, which are the sides' and are set on
the board shown.

Import side effects: none (pitfalls #1).
"""
from types import MappingProxyType

from . import StateSchema as schema
from .Actions import AutonaActions
from .DictHelper import deep_clone
from .SetFollowService import SetFollowService
from .StateManager import StateManager
from .StatsService import StatsService

# "This dict has no such key" (None is a value: no set, no crest).
_MISSING = object()

# What goes with the match, and what the scoreboard gets for a key the
# prepared board does not have: the previous match's value must not stay.
MATCH_KEYS = MappingProxyType({
    schema.PHASE_KEY: "", schema.POOL_KEY: "", schema.MATCH_KEY: "",
    "match_en": "",
    "best_of": 0, "best_of_short_text": "", "best_of_text": "",
    "first_to": 0, "first_to_short_text": "", "first_to_text": "",
    "teamsSwapped": False, "game_winners": []})
# The set it is of, if it is one's.
SET_KEYS = MappingProxyType({
    "set_id": None, "auto_update": None, "station": None})
TEAM_KEYS = MappingProxyType({
    "score": 0, schema.TEAM_LOSERS_KEY: False, schema.TEAM_NAME_KEY: "",
    "logo": None})


class NextMatchService:
    """The next match of one board (1 or 2)."""

    # Why Start() refused.
    LOADING = "loading"
    NOTHING_PREPARED = "nothing_prepared"

    def __init__(self, scoreboardNumber):
        self.scoreboardNumber = scoreboardNumber
        self.nextBoard = AutonaActions.NEXT_BOARDS[scoreboardNumber]

    def Start(self):
        """In the board host: the prepared match on the scoreboard. None, or
        why not (LOADING: the prepared set's players are still being fetched.
        NOTHING_PREPARED: also a second press, which would put an empty board
        on the stream), nothing written then.

        The scoreboard's edits not applied go out with it: those the match
        replaces are gone, and the rest (a team colour) belongs to the board.
        """
        follow = SetFollowService(self.nextBoard)
        if follow.Loading():
            return self.LOADING
        if not self._IsPrepared(follow):
            return self.NOTHING_PREPARED
        # Under the lock throughout: a score changed on another thread falls
        # before or after, never between the copy and the clear.
        stats = StatsService(self.scoreboardNumber)
        with StateManager.SaveBlock(), StateManager.lock:
            self._CopyMatch(follow.setLoad.setShown is not None)
            # The players' before: not under the new names until the new
            # ones' are fetched (as a set loaded there empties them).
            for team in (1, 2):
                stats.ClearLastSets(team)
                stats.ClearHistorySets(team)
            stats.ClearRecentSets()
            follow.HandOver(
                SetFollowService(self.scoreboardNumber),
                AutonaActions._asInt(StateManager.Get(
                    f"score.{self.nextBoard}.best_of"), 0))
            self._EmptyNextBoard()
            stats.UpdateUpsetFactor()
            StateManager.CommitHeld(f"score.{self.scoreboardNumber}")
        stats.TeamsChanged((1, 2))
        return None

    def _IsPrepared(self, follow) -> bool:
        """Whether the preparation board has a set, a player or a team."""
        if follow.setLoad.setShown is not None:
            return True
        for team in (1, 2):
            prefix = f"score.{self.nextBoard}.team.{team}"
            names = [StateManager.Get(f"{prefix}.{schema.TEAM_NAME_KEY}")]
            roster = StateManager.Get(f"{prefix}.player")
            if isinstance(roster, dict):
                names += [slot.get(schema.PLAYER_TAG_KEY)
                          for slot in roster.values()
                          if isinstance(slot, dict)]
            if any(isinstance(name, str) and name.strip() for name in names):
                return True
        return False

    def _CopyMatch(self, ofSet):
        """The prepared values onto the scoreboard. `ofSet`: the match is a
        set's. `score.{n}.set_id` stays through a clear of the players: what
        was typed after it is not that set's. Caller holds the lock and the
        block."""
        source = f"score.{self.nextBoard}"
        target = f"score.{self.scoreboardNumber}"
        if not ofSet:
            self._DropStaleEnglish(source, target)
        self._CopyLeaves(source, target, MATCH_KEYS)
        if ofSet:
            self._CopyLeaves(source, target, SET_KEYS)
        else:
            for key, default in SET_KEYS.items():
                StateManager.SetIfChanged(f"{target}.{key}", default)
        for team in (1, 2):
            self._CopyLeaves(
                f"{source}.team.{team}", f"{target}.team.{team}", TEAM_KEYS)
            # The slots whole, as many as were prepared: a key only the
            # previous player had goes with him.
            StateManager.SetIfChanged(
                f"{target}.team.{team}.player",
                deep_clone(StateManager.Get(f"{source}.team.{team}.player")
                           or {}))
        # Shared by the boards and published as it is written (SetLoadService
        # .ApplyBracketType): the scoreboard's from now on. A match typed by
        # hand has none and leaves it, as on the scoreboard.
        bracketType = StateManager.Get(f"{source}.bracket_type")
        if bracketType:
            StateManager.SetIfChanged("score.bracket_type", bracketType)

    @staticmethod
    def _DropStaleEnglish(source, target):
        """The match bar stays from one prepared match to the next, and a
        round name typed over the last one's leaves its English form
        (PATCH /match writes the inputs only): that is the running match's,
        not this one's."""
        english = StateManager.Get(f"{source}.match_en")
        if english and english == StateManager.Get(f"{target}.match_en") \
                and StateManager.Get(f"{source}.{schema.MATCH_KEY}") \
                != StateManager.Get(f"{target}.{schema.MATCH_KEY}"):
            StateManager.SetIfChanged(f"{source}.match_en", "")

    @staticmethod
    def _CopyLeaves(source, target, keys):
        for key, default in keys.items():
            value = StateManager.Get(f"{source}.{key}", _MISSING)
            if value is _MISSING:
                if StateManager.Get(f"{target}.{key}", _MISSING) is _MISSING:
                    continue
                value = default
            # A list of its own on each board (game_winners).
            StateManager.SetIfChanged(f"{target}.{key}", deep_clone(value))

    def _EmptyNextBoard(self):
        """The preparation board for the match after: no players (as many
        empty slots as before), names, score or set. The match bar and the
        best of stay: the next match is mostly of the same phase. Caller holds
        the lock and the block."""
        actions = AutonaActions.instance
        board = self.nextBoard
        players = max(actions.RosterCount(board, team) for team in (1, 2))
        characters = actions.CharacterSlots(board)
        for team in (1, 2):
            prefix = f"score.{board}.team.{team}"
            # Dropped, not cleared: a clear leaves the city, the birthday and
            # the mains, which the next player typed here would take along.
            StateManager.Set(f"{prefix}.player", {})
            actions.SetTeamName(board, team, "")
            StateManager.SetIfChanged(f"{prefix}.logo", None)
            actions.SetTeamLosers(board, team, False)
            actions.SetScore(board, team, actions.SCORE_MIN)
        actions.SetRoster(
            board, players, actions.EmptyRosterCharacters(board)
            if characters is None else characters)
        StateManager.SetIfChanged(f"score.{board}.teamsSwapped", False)
        if StateManager.Get(f"score.{board}.bracket_type") is not None:
            StateManager.Unset(f"score.{board}.bracket_type")
