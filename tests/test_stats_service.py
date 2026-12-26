"""The statistics, with no Qt anywhere in sight (core's StatsService).

Headless core Step 4a moved the calculations and the writes out of
`AutonaStatsUtil`; ADR-005 S3e-5 moved the rest -- when a statistic is asked
for, the fetch (through an injected fetcher), the late answers. This module
pins core on its own, with a fake fetcher that records the requests and
answers when told: the arithmetic and the published shapes, the roster size
read from the state, the requests the triggers make, and which answers are
written. `tests/test_stats_util.py` drives the routes and the Qt transport;
`tests/test_stats_flow.py` the whole app against the recording of the tree
before the move.
"""
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path

import pytest

from src.core.PlayerService import PlayerService, SlotChange
from src.core.StateManager import StateManager as SM
from src.core.StatsService import StatsService
from tests.fixtures.stats.spies import FakeFetcher

_WORK_DIR = tempfile.mkdtemp(prefix="autona_stats_test_")
_ORIGINAL_CWD = os.getcwd()

# Board numbers no other module builds, so nothing here can be read as (or
# disturbed by) a real scoreboard's subtree. Never registered as held: the
# hold is the board widget's doing, and these tests are about the writes.
BOARD = 7
PREFIX = f"score.{BOARD}"
OTHER = 8


def _initialize_state_manager():
    # Same dance as tests/test_state_manager_held.py: Initialize() creates
    # ./out relative to the CWD, and is a process-wide no-op after its first
    # call, so the directories are made unconditionally.
    os.chdir(_WORK_DIR)
    os.makedirs(Path(_WORK_DIR) / "out", exist_ok=True)
    os.makedirs(Path(_WORK_DIR) / "user_data", exist_ok=True)
    try:
        SM.Initialize()
    finally:
        os.chdir(_ORIGINAL_CWD)


_initialize_state_manager()


@pytest.fixture(autouse=True)
def _in_work_dir(monkeypatch):
    os.chdir(_WORK_DIR)
    # No fetcher unless a test installs one, and request numbers / queued
    # refreshes of this module's own.
    monkeypatch.setattr(StatsService, "fetcher", None)
    monkeypatch.setattr(StatsService, "_generations", {})
    monkeypatch.setattr(StatsService, "_answers", {})
    monkeypatch.setattr(StatsService, "_queuedTeams", {})
    yield
    # Unset first, then join: the Unset is itself a save cycle, and a still
    # running export thread resolves "./out" against whatever the CWD is by
    # the time it writes -- which must never be the project root.
    SM.Unset(PREFIX)
    SM.Unset(f"score.{OTHER}")
    if SM._export_thread is not None:
        SM._export_thread.join()
    os.chdir(_ORIGINAL_CWD)


@pytest.fixture
def fetcher(monkeypatch):
    fake = FakeFetcher()
    monkeypatch.setattr(StatsService, "fetcher", fake)
    return fake


def _roster(players=1, board=BOARD):
    """`players` slots on each team of the board -- the roster size the
    statistics read (the slots already there are kept)."""
    for team in (1, 2):
        for slot in range(1, players + 1):
            key = f"score.{board}.team.{team}.player.{slot}"
            if SM.Get(key) is None:
                SM.Set(key, {"name": ""})


def _service(players=1, board=BOARD):
    _roster(players, board)
    return StatsService(board)


# ── the roster size is the state's ───────────────────────────────────────

def test_the_roster_size_is_team_ones_slots():
    assert _service(players=1).IsSingles()
    assert not _service(players=2).IsSingles()
    assert StatsService(BOARD).PlayersPerTeam() == 2


def test_a_board_with_no_slots_has_the_default_roster():
    """S3e decision 1: no slots in the state -> DefaultPlayersPerTeam(),
    the loaded game's players_per_team (1 without a game)."""
    previous = SM.Get("game.defaults")
    try:
        SM.Unset("game.defaults")
        assert StatsService(BOARD).PlayersPerTeam() == 1
        SM.Set("game.defaults", {"players_per_team": 2})
        assert StatsService(BOARD).PlayersPerTeam() == 2
        assert not StatsService(BOARD).IsSingles()
    finally:
        if previous is None:
            SM.Unset("game.defaults")
        else:
            SM.Set("game.defaults", previous)


# ── upset factor ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("bracket, seed, expected", [
    ("DOUBLE_ELIMINATION", 1, 0),      # top seed: no math at all
    ("DOUBLE_ELIMINATION", 5, 4),      # floor(log2 4) + ceil(log2 10/3)
    ("SINGLE_ELIMINATION", 5, 2),
    ("ROUND_ROBIN", 5, 0),             # unknown format: no upset scale
])
def test_placement_math(bracket, seed, expected):
    assert StatsService.CalculatePlacementMath(bracket, seed) == expected


def test_upset_factor_is_the_distance_between_the_two_seeds():
    service = _service()
    SM.Set("score.bracket_type", "DOUBLE_ELIMINATION")
    SM.Set(f"{PREFIX}.team.1.player.1.seed", 1)
    SM.Set(f"{PREFIX}.team.2.player.1.seed", 5)

    service.UpdateUpsetFactor()

    assert SM.Get(f"{PREFIX}.upset_factor") == 4


def test_a_missing_seed_resets_the_upset_factor():
    """The previous pairing's number must not survive a player change."""
    service = _service()
    SM.Set(f"{PREFIX}.team.1.player.1.seed", 1)
    SM.Set(f"{PREFIX}.team.2.player.1.seed", 5)
    service.UpdateUpsetFactor()
    assert SM.Get(f"{PREFIX}.upset_factor") == 4

    SM.Set(f"{PREFIX}.team.2.player.1.seed", None)
    service.UpdateUpsetFactor()

    assert SM.Get(f"{PREFIX}.upset_factor") == 0


def test_a_team_board_has_no_upset_factor():
    """Seeds are per player; "the seed distance" is meaningless for 2v2."""
    SM.Set(f"{PREFIX}.team.1.player.1.seed", 1)
    SM.Set(f"{PREFIX}.team.2.player.1.seed", 5)

    _service(players=2).UpdateUpsetFactor()

    assert SM.Get(f"{PREFIX}.upset_factor") == 0


# ── head-to-head request ─────────────────────────────────────────────────

def _seedPairing(p1="p1", p2="p2", videogame=1386):
    SM.Set(f"{PREFIX}.team.1.player.1.id", p1)
    SM.Set(f"{PREFIX}.team.2.player.1.id", p2)
    SM.Set("provider_videogame.id", videogame)


def test_a_full_pairing_produces_a_request():
    _seedPairing()
    assert _service().RecentSetsRequest() == ("p1", "p2", 1386)


@pytest.mark.parametrize("p1, p2, videogame", [
    (None, "p2", 1386),      # no player 1
    ("p1", None, 1386),      # no player 2
    ("p1", "p2", None),      # no game loaded
    ("p1", "p1", 1386),      # the same player on both sides
])
def test_an_incomplete_pairing_produces_no_request(p1, p2, videogame):
    _seedPairing(p1, p2, videogame)
    assert _service().RecentSetsRequest() is None


def test_ids_are_compared_by_value_not_identity():
    """Provider ids arrive as lists as often as scalars."""
    _seedPairing(["a", 1], ["a", 1])
    assert _service().RecentSetsRequest() is None

    _seedPairing(["a", 1], ["a", 2])
    assert _service().RecentSetsRequest() is not None


def test_a_team_board_never_fetches_head_to_head():
    _seedPairing()
    assert _service(players=2).RecentSetsRequest() is None


def test_recent_sets_markers():
    service = _service()
    service.MarkRecentSetsLoading()
    assert SM.Get(f"{PREFIX}.recent_sets") == {"state": "loading", "sets": []}

    service.ClearRecentSets()
    assert SM.Get(f"{PREFIX}.recent_sets") == {"state": "done", "sets": []}


def test_an_older_head_to_head_answer_is_not_published_over_a_newer_one():
    """The request time the provider's answer carries: the older guard."""
    service = _service()
    service.UpdateRecentSets({"request_time": 200, "sets": ["new"]})
    service.UpdateRecentSets({"request_time": 100, "sets": ["old"]})

    assert SM.Get(f"{PREFIX}.recent_sets.sets") == ["new"]


# ── last sets / placement history ────────────────────────────────────────

def test_last_sets_are_published_one_key_per_set():
    _service().UpdateLastSets({
        "playerNumber": "1",
        "last_sets": [
            {"round_name": "Winners Final", "player1_score": 2,
             "player2_score": 1, "player2_name": "OPP"},
        ],
    })

    published = SM.Get(f"{PREFIX}.last_sets.1.1")
    assert published["round_name"] == "Winners Final"
    assert published["player_score"] == 2
    # The opponent half is renamed on the way in (and misspelled in the
    # published contract -- overlays read "oponent_*", so it stays).
    assert published["oponent_score"] == 1
    assert published["oponent_name"] == "OPP"


def test_a_shorter_history_does_not_leave_the_previous_players_sets():
    """Keys are sequential 1..N, so a shorter list must reset first."""
    service = _service()
    service.UpdateLastSets({
        "playerNumber": "1",
        "last_sets": [{"round_name": "A"}, {"round_name": "B"}],
    })
    assert SM.Get(f"{PREFIX}.last_sets.1.2") is not None

    service.UpdateLastSets({
        "playerNumber": "1", "last_sets": [{"round_name": "C"}]})

    assert SM.Get(f"{PREFIX}.last_sets.1.1")["round_name"] == "C"
    assert SM.Get(f"{PREFIX}.last_sets.1.2") is None


def test_clearing_a_players_stats_empties_only_that_side():
    service = _service()
    service.UpdateLastSets({"playerNumber": "1", "last_sets": [{"a": 1}]})
    service.UpdateLastSets({"playerNumber": "2", "last_sets": [{"a": 2}]})

    service.ClearLastSets(1)

    assert SM.Get(f"{PREFIX}.last_sets.1") == {}
    assert SM.Get(f"{PREFIX}.last_sets.2.1") is not None


def test_history_sets_split_the_event_date_for_the_overlays():
    stamp = datetime(2026, 3, 14, 12, 0).timestamp()
    _service().UpdateHistorySets({
        "playerNumber": "2",
        "history_sets": [
            {"placement": 3, "event_name": "Singles", "entrants": 128,
             "tournament_name": "Autona Cup", "event_date": stamp},
        ],
    })

    published = SM.Get(f"{PREFIX}.history_sets.2.1")
    assert published["placement"] == 3
    assert published["tournament_name"] == "Autona Cup"
    # Rendered here rather than in the layout, which has no date formatting.
    assert published["event_date_day"] == "14"
    assert published["event_date_year"] == "2026"
    assert published["event_date_month"] == datetime(
        2026, 3, 14).strftime("%B")


def test_a_batch_of_sets_is_one_save_cycle():
    """Ten sets must not be ten deltas on the wire."""
    seen = []
    service = _service()

    def record(payload):
        seen.append(payload)

    SM.observers.state_updated.subscribe(record)
    try:
        service.UpdateLastSets({
            "playerNumber": "1",
            "last_sets": [{"round_name": str(i)} for i in range(10)],
        })
    finally:
        SM.observers.state_updated.unsubscribe(record)

    assert len(seen) == 1, f"{len(seen)} save cycles for one fetch result"


# ── an unchanged statistic is not written ────────────────────────────────

class _Cycles:
    """The save cycles that had a key to diff (a SaveBlock's release with
    nothing queued returns at once) and the published deltas while it is
    active."""

    def __init__(self, monkeypatch):
        self.saves = 0
        self.deltas = []
        real = SM.SaveState

        def counting():
            if SM.changedKeys:
                self.saves += 1
            return real()

        monkeypatch.setattr(SM, "SaveState", counting)

    def __enter__(self):
        SM.observers.state_updated.subscribe(self._onDelta)
        return self

    def __exit__(self, *exc):
        SM.observers.state_updated.unsubscribe(self._onDelta)
        return False

    def _onDelta(self, payload):
        self.deltas.append(payload.get("delta"))


_CLEARS = {
    "MarkRecentSetsLoading": lambda service: service.MarkRecentSetsLoading(),
    "ClearRecentSets": lambda service: service.ClearRecentSets(),
    "ClearLastSets": lambda service: service.ClearLastSets(1),
    "ClearHistorySets": lambda service: service.ClearHistorySets(2),
}


@pytest.mark.parametrize("name", list(_CLEARS))
def test_an_unchanged_clear_runs_no_save_cycle(monkeypatch, name):
    """The statistics are exempt from the hold, but an identical Set would
    still queue the key and run a save cycle (with a board's edits pending,
    a deep clone of the whole state and a diff) for no delta."""
    service = _service()
    clear = _CLEARS[name]
    with SM.lock:
        clear(service)
    with _Cycles(monkeypatch) as cycles:
        with SM.lock:
            clear(service)
            assert SM.changedKeys == []

    assert cycles.saves == 0
    assert cycles.deltas == []


def test_a_changed_statistic_is_still_written_and_published(monkeypatch):
    service = _service()
    service.ClearRecentSets()
    service.UpdateLastSets({"playerNumber": "1", "last_sets": [{"a": 1}]})
    with _Cycles(monkeypatch) as cycles:
        with SM.lock:
            service.MarkRecentSetsLoading()
            service.ClearLastSets(1)

    assert SM.Get(f"{PREFIX}.recent_sets") == {"state": "loading", "sets": []}
    assert SM.Get(f"{PREFIX}.last_sets.1") == {}
    assert cycles.saves == 2
    published = repr(cycles.deltas)
    assert len(cycles.deltas) == 2
    assert "recent_sets" in published and "last_sets" in published


@pytest.fixture
def streamRoots(monkeypatch):
    """The stream queue's two roots, put back afterwards; the channel the
    settings name is the test's."""
    from src.core.SettingsManager import SettingsManager
    channel = {"name": "chan"}
    real = SettingsManager.Get
    monkeypatch.setattr(
        SettingsManager, "Get",
        lambda key, default=None: channel["name"]
        if key == "twitch_username" else real(key, default))
    saved = {key: SM.Get(key) for key in ("streamQueue", "currentStream")}
    yield channel
    for key, value in saved.items():
        if value is None:
            SM.Unset(key)
        else:
            SM.Set(key, value)


def test_the_same_stream_queue_is_not_published_again(
        monkeypatch, streamRoots):
    queue = {"chan": {"1": {"id": 1, "p1_name": "A", "p2_name": "B"}}}
    StatsService.UpdateStreamQueue(dict(queue))
    with _Cycles(monkeypatch) as cycles:
        StatsService.UpdateStreamQueue(dict(queue))

    assert cycles.saves == 0
    assert cycles.deltas == []


def test_a_changed_stream_queue_or_channel_is_published(
        monkeypatch, streamRoots):
    queue = {"chan": {"1": {"id": 1, "p1_name": "A", "p2_name": "B"}}}
    StatsService.UpdateStreamQueue(queue)
    moved = {"chan": {"1": {"id": 2, "p1_name": "C", "p2_name": "D"}}}
    with _Cycles(monkeypatch) as cycles:
        StatsService.UpdateStreamQueue(moved)
    assert SM.Get("streamQueue") == moved
    assert len(cycles.deltas) == 1 and "streamQueue" in repr(cycles.deltas)

    streamRoots["name"] = "other"
    with _Cycles(monkeypatch) as cycles:
        StatsService.UpdateStreamQueue(moved)
    assert SM.Get("currentStream") == "other"
    assert len(cycles.deltas) == 1
    published = repr(cycles.deltas)
    assert "currentStream" in published and "streamQueue" not in published


def test_a_fresh_state_gets_current_stream_as_null_when_no_channel(
        monkeypatch, streamRoots):
    streamRoots["name"] = None
    SM.Unset("currentStream")
    StatsService.UpdateStreamQueue({})
    assert "currentStream" in SM.state and SM.state["currentStream"] is None
    with _Cycles(monkeypatch) as cycles:
        StatsService.UpdateStreamQueue({})
    assert cycles.saves == 0


# ── what is asked for (ADR-005 S3e-5) ────────────────────────────────────

def _lastSets(team, *rounds):
    return {"playerNumber": str(team),
            "last_sets": [{"round_name": name} for name in rounds]}


def _rounds(team):
    sets = SM.Get(f"{PREFIX}.last_sets.{team}") or {}
    return [value["round_name"] for value in sets.values()]


def test_refresh_all_asks_in_the_stats_panels_order(fetcher):
    _seedPairing([1, 10], [2, 20])
    SM.Set(f"{PREFIX}.team.1.player.1.seed", 1)
    SM.Set(f"{PREFIX}.team.2.player.1.seed", 5)

    _service().RefreshAll()

    assert fetcher.asked() == [
        ("recent_sets", ([1, 10], [2, 20], 1386)),
        ("last_sets", ([1, 10], 1)),
        ("last_sets", ([2, 20], 2)),
        ("history_sets", ([1, 10], 1, 1386)),
        ("history_sets", ([2, 20], 2, 1386)),
    ]
    assert SM.Get(f"{PREFIX}.recent_sets") == {"state": "loading", "sets": []}
    assert SM.Get(f"{PREFIX}.upset_factor") == 4


def test_another_player_asks_for_the_head_to_head_and_that_teams_sets(
        fetcher):
    _seedPairing([1, 10], [2, 20])

    _service().PlayerChanged(2, SlotChange(idChanged=True))

    assert fetcher.asked() == [
        ("recent_sets", ([1, 10], [2, 20], 1386)),
        ("last_sets", ([2, 20], 2)),
        ("history_sets", ([2, 20], 2, 1386)),
    ]


def test_another_seed_recalculates_the_upset_factor_only(fetcher):
    _seedPairing([1, 10], [2, 20])
    SM.Set(f"{PREFIX}.team.1.player.1.seed", 1)
    SM.Set(f"{PREFIX}.team.2.player.1.seed", 5)

    _service().PlayerChanged(1, SlotChange(seedChanged=True))

    assert fetcher.asked() == []
    assert SM.Get(f"{PREFIX}.upset_factor") == 4


def test_without_start_gg_the_head_to_head_is_done_and_no_history_asked(
        fetcher):
    """The last sets ask any loaded provider; the other two are Start.gg's
    (the provider's own guard, as before)."""
    fetcher.startGG = False
    _seedPairing([1, 10], [2, 20])
    service = _service()

    service.Refresh(StatsService.RECENT_SETS)
    service.Refresh(StatsService.HISTORY_SETS, 1)
    service.Refresh(StatsService.LAST_SETS, 1)

    assert fetcher.asked() == [("last_sets", ([1, 10], 1))]
    assert SM.Get(f"{PREFIX}.recent_sets") == {"state": "done", "sets": []}
    assert SM.Get(f"{PREFIX}.history_sets") is None


def test_a_team_board_fetches_nothing(fetcher):
    _seedPairing([1, 10], [2, 20])

    _service(players=2).RefreshAll()

    assert fetcher.asked() == []
    assert SM.Get(f"{PREFIX}.recent_sets") == {"state": "done", "sets": []}
    assert SM.Get(f"{PREFIX}.upset_factor") == 0


def test_a_slot_with_no_player_is_cleared_not_fetched(fetcher):
    _seedPairing(None, [2, 20])
    service = _service()
    service.UpdateLastSets(_lastSets(1, "OLD"))
    service.UpdateHistorySets({"playerNumber": "1", "history_sets": []})

    service.Refresh(StatsService.LAST_SETS, 1)
    service.Refresh(StatsService.HISTORY_SETS, 1)

    assert fetcher.asked() == []
    assert SM.Get(f"{PREFIX}.last_sets.1") == {}
    assert SM.Get(f"{PREFIX}.history_sets.1") == {}


# ── which answers are written ────────────────────────────────────────────

def test_an_answer_for_a_superseded_request_is_dropped(fetcher):
    """Two fetches of one statistic in flight: whichever answers last, only
    the latest request's answer is written."""
    _seedPairing([1, 10], [2, 20])
    service = _service()
    service.Refresh(StatsService.LAST_SETS, 1)
    service.Refresh(StatsService.LAST_SETS, 1)

    fetcher.answer(1, _lastSets(1, "NEW"))
    fetcher.answer(0, _lastSets(1, "OLD"))

    assert _rounds(1) == ["NEW"]


def test_an_answer_for_a_player_no_longer_in_the_slot_is_dropped(fetcher):
    """However the slot changed hands -- even by a write that asked for
    nothing -- the previous player's sets do not land on the next one."""
    _seedPairing([1, 10], [2, 20])
    service = _service()
    service.Refresh(StatsService.LAST_SETS, 1)
    service.Refresh(StatsService.RECENT_SETS)

    SM.Set(f"{PREFIX}.team.1.player.1.id", [3, 30])
    fetcher.answer(0, _lastSets(1, "STALE"))
    fetcher.answer(1, {"request_time": 5, "sets": ["STALE"]})

    assert _rounds(1) == []
    assert SM.Get(f"{PREFIX}.recent_sets") == {"state": "loading", "sets": []}


def test_a_cleared_slot_supersedes_the_fetch_in_flight(fetcher):
    _seedPairing([1, 10], [2, 20])
    service = _service()
    service.Refresh(StatsService.LAST_SETS, 1)

    SM.Set(f"{PREFIX}.team.1.player.1.id", None)
    service.Refresh(StatsService.LAST_SETS, 1)
    # The same player back before the first answer: still not the request
    # the slot's statistic is waiting for.
    SM.Set(f"{PREFIX}.team.1.player.1.id", [1, 10])
    fetcher.answer(0, _lastSets(1, "STALE"))

    assert SM.Get(f"{PREFIX}.last_sets.1") == {}


def test_the_head_to_head_needs_both_players_still_there(fetcher):
    _seedPairing([1, 10], [2, 20])
    service = _service()
    service.Refresh(StatsService.RECENT_SETS)

    fetcher.answer(0, {"request_time": 5, "sets": ["H2H"]})

    assert SM.Get(f"{PREFIX}.recent_sets") == {
        "state": "done", "sets": ["H2H"], "request_time": 5}


def test_a_request_on_a_team_board_supersedes_the_singles_one(fetcher):
    _seedPairing([1, 10], [2, 20])
    _service().Refresh(StatsService.LAST_SETS, 1)

    _service(players=2).Refresh(StatsService.LAST_SETS, 1)
    fetcher.answer(0, _lastSets(1, "STALE"))

    assert _rounds(1) == []


def test_a_request_without_start_gg_supersedes_the_start_gg_one(fetcher):
    """The standings are Start.gg's: asked again once another provider is
    loaded, nothing is fetched -- and the answer still in flight for the
    Start.gg request is not written."""
    _seedPairing([1, 10], [2, 20])
    service = _service()
    service.Refresh(StatsService.HISTORY_SETS, 1)

    fetcher.startGG = False
    service.Refresh(StatsService.HISTORY_SETS, 1)
    fetcher.answer(0, {"playerNumber": "1", "history_sets": [{
        "placement": 1, "event_date": 0}]})

    assert len(fetcher.asked()) == 1
    assert SM.Get(f"{PREFIX}.history_sets") is None


def test_the_boards_and_teams_are_numbered_apart(fetcher):
    _seedPairing([1, 10], [2, 20])
    SM.Set(f"score.{OTHER}.team.1.player.1.id", [1, 10])
    one = _service()
    other = _service(board=OTHER)
    one.Refresh(StatsService.LAST_SETS, 1)
    one.Refresh(StatsService.LAST_SETS, 2)
    other.Refresh(StatsService.LAST_SETS, 1)

    fetcher.answer(0, _lastSets(1, "B7T1"))
    fetcher.answer(1, _lastSets(2, "B7T2"))
    fetcher.answer(2, _lastSets(1, "B8T1"))

    assert _rounds(1) == ["B7T1"]
    assert _rounds(2) == ["B7T2"]
    assert SM.Get(f"score.{OTHER}.last_sets.1.1.round_name") == "B8T1"


def _lockProbes(fetcher):
    """Make each fetch record whether another thread could take
    StateManager.lock as it started; returns the records."""
    free = []

    def probe(*_args):
        result = []
        thread = threading.Thread(target=lambda: result.append(
            SM.lock.acquire(blocking=False) and (SM.lock.release() or True)))
        thread.start()
        thread.join()
        free.append(result[0])

    fetcher.RecentSets = probe
    fetcher.LastSets = probe
    fetcher.HistorySets = probe
    return free


def test_no_fetch_is_started_with_the_state_lock_held(fetcher):
    """The fetch is the shell's (a thread pool, a network request): it is
    started after the request is numbered, outside StateManager.lock."""
    _seedPairing([1, 10], [2, 20])
    free = _lockProbes(fetcher)
    _service().RefreshAll()

    assert free == [True] * 5


def test_an_answer_in_flight_never_passes_for_a_request_made_after_a_reset(
        fetcher):
    """The numbers come from one counter: emptying the table (the harness
    does, between tests) does not make the answer to an earlier request
    the latest one's."""
    _seedPairing([1, 10], [2, 20])
    service = _service()
    service.Refresh(StatsService.LAST_SETS, 1)
    StatsService._generations.clear()
    service.Refresh(StatsService.LAST_SETS, 1)

    fetcher.answer(0, _lastSets(1, "STALE"))
    assert _rounds(1) == []
    fetcher.answer(1, _lastSets(1, "NEW"))
    assert _rounds(1) == ["NEW"]


# ── a fetch that raises (ADR-005 S3e-5 review) ───────────────────────────
#
# The provider adapter raised on the caller's thread for an id that was not
# a list (indexing it). A statistic that cannot be asked for is logged, and
# whatever asks for several goes on to the next, as when each was a Qt
# signal of its own.

@pytest.fixture
def errors():
    from loguru import logger

    messages = []
    handler = logger.add(lambda message: messages.append(str(message)),
                         level="ERROR", format="{message}")
    try:
        yield messages
    finally:
        logger.remove(handler)


def _failing(fetcher, kind, team=None):
    """Make `fetcher` raise for `kind` (of `team`), the request recorded."""
    name = {StatsService.RECENT_SETS: "RecentSets",
            StatsService.LAST_SETS: "LastSets",
            StatsService.HISTORY_SETS: "HistorySets"}[kind]
    original = getattr(fetcher, name)

    def raising(*args):
        original(*args)
        if team is None or args[1] == team:
            raise TypeError("the fetch")

    setattr(fetcher, name, raising)


def test_a_fetch_that_raises_does_not_stop_the_rest_of_refresh_all(
        fetcher, errors):
    _seedPairing([1, 10], [2, 20])
    SM.Set(f"{PREFIX}.team.1.player.1.seed", 1)
    SM.Set(f"{PREFIX}.team.2.player.1.seed", 5)
    _failing(fetcher, StatsService.LAST_SETS, 1)

    _service().RefreshAll()

    assert [kind for kind, _ in fetcher.asked()] == [
        "recent_sets", "last_sets", "last_sets", "history_sets",
        "history_sets"]
    assert SM.Get(f"{PREFIX}.upset_factor") == 4
    assert any("last_sets (team 1): asking for the statistic failed"
               in message for message in errors)


def test_another_player_goes_on_past_a_fetch_that_raises(fetcher, errors):
    _seedPairing([1, 10], [2, 20])
    SM.Set(f"{PREFIX}.team.1.player.1.seed", 1)
    SM.Set(f"{PREFIX}.team.2.player.1.seed", 5)
    _failing(fetcher, StatsService.RECENT_SETS)

    _service().PlayerChanged(
        2, SlotChange(idChanged=True, seedChanged=True))

    assert [kind for kind, _ in fetcher.asked()] == [
        "recent_sets", "last_sets", "history_sets"]
    assert SM.Get(f"{PREFIX}.upset_factor") == 4
    assert errors


def test_a_queued_team_refresh_goes_on_past_a_fetch_that_raises(
        fetcher, errors):
    _seedPairing([1, 10], [2, 20])
    _failing(fetcher, StatsService.HISTORY_SETS, 1)

    _service().TeamsChanged((1, 2))
    fetcher.runLater()

    assert [kind for kind, _ in fetcher.asked()] == [
        "recent_sets", "last_sets", "history_sets", "last_sets",
        "history_sets"]
    assert errors


def test_a_later_that_raises_leaves_nothing_queued(fetcher, errors):
    """A board left queued would never be asked for again (every later
    TeamsChanged of it waits on the refresh that was never delivered)."""
    _seedPairing([1, 10], [2, 20])
    handed = []

    def raising(fn):
        handed.append(fn)
        raise RuntimeError("no event loop")

    fetcher.Later = raising
    service = _service()

    service.TeamsChanged((1,))          # logged, not raised
    assert StatsService._queuedTeams == {}
    service.TeamsChanged((2,))

    assert len(handed) == 2
    assert any("not asked for again" in message for message in errors)


# ── a swap / move / clear: the queued refresh ────────────────────────────

def test_teams_changed_is_one_refresh_later_however_often_it_is_asked(
        fetcher):
    _seedPairing([1, 10], [2, 20])
    service = _service()

    service.TeamsChanged((2,))
    service.TeamsChanged((1,))
    service.TeamsChanged((1, 2))

    assert fetcher.asked() == []
    assert len(fetcher.later) == 1
    fetcher.runLater()

    assert fetcher.asked() == [
        ("recent_sets", ([1, 10], [2, 20], 1386)),
        ("last_sets", ([1, 10], 1)),
        ("history_sets", ([1, 10], 1, 1386)),
        ("last_sets", ([2, 20], 2)),
        ("history_sets", ([2, 20], 2, 1386)),
    ]
    # Once run, the next change queues again.
    service.TeamsChanged((1,))
    assert len(fetcher.later) == 1


def test_teams_changed_reads_the_ids_when_it_runs(fetcher):
    _seedPairing([1, 10], [2, 20])
    service = _service()

    service.TeamsChanged((1,))
    SM.Set(f"{PREFIX}.team.1.player.1.id", [3, 30])
    fetcher.runLater()

    assert ("last_sets", ([3, 30], 1)) in fetcher.asked()


def test_the_boards_queue_apart(fetcher):
    _seedPairing([1, 10], [2, 20])
    _service().TeamsChanged((1,))
    _service(board=OTHER).TeamsChanged((1,))

    assert len(fetcher.later) == 2


def test_teams_changed_without_a_fetcher_runs_now():
    """Nothing to defer to (no shell registered a fetcher): the clears
    happen at once, and nothing is fetched."""
    _seedPairing(None, [2, 20])
    service = _service()
    service.UpdateLastSets(_lastSets(1, "OLD"))

    service.TeamsChanged((1,))

    assert SM.Get(f"{PREFIX}.recent_sets") == {"state": "done", "sets": []}
    assert SM.Get(f"{PREFIX}.last_sets.1") == {}
    assert StatsService._queuedTeams == {}


# ── a swap: the answers change sides (SwapSides) ─────────────────────────

A, B = [1, 10], [2, 20]
_EVERYTHING = {("recent_sets", None), ("last_sets", 1), ("last_sets", 2),
               ("history_sets", 1), ("history_sets", 2)}


@pytest.fixture
def clock(monkeypatch):
    """The monotonic clock the notes are dated with, moved by hand."""
    from types import SimpleNamespace
    now = SimpleNamespace(value=1000.0)
    monkeypatch.setattr("src.core.StatsService.time",
                        SimpleNamespace(monotonic=lambda: now.value))
    return now


@pytest.fixture
def tournament():
    """The loaded event's URL, put back afterwards."""
    previous = SM.Get("tournamentInfo.url")
    SM.Set("tournamentInfo.url", "https://www.start.gg/tournament/t/event/e")
    yield
    if previous is None:
        SM.Unset("tournamentInfo.url")
    else:
        SM.Set("tournamentInfo.url", previous)


def _payload(kind, args, **extra):
    """What the provider answers `kind` asked with `args`: rows that name
    the player (or both, in order) they are about."""
    if kind == StatsService.RECENT_SETS:
        ahead = args[0] == A
        return {"request_time": 5, "sets": [
            {"id": 1, "score": [3, 1] if ahead else [1, 3],
             "winner": 0 if ahead else 1},
            {"id": 2, "score": ["L", "W"] if ahead else ["W", "L"],
             "winner": 1 if ahead else 0}], **extra}
    playerId, team = args[:2]
    if kind == StatsService.LAST_SETS:
        return {"playerNumber": str(team),
                "last_sets": [{"round_name": f"of {playerId[0]}"}], **extra}
    return {"playerNumber": str(team),
            "history_sets": [{"placement": playerId[0]}], **extra}


def _answerAll(fetcher, skip=(), **extra):
    """Answer every request not answered yet but the `skip` (statistic,
    team) ones, and forget the requests."""
    requests, fetcher.requests = fetcher.requests, []
    kept = []
    for kind, args, onResult in requests:
        team = None if kind == StatsService.RECENT_SETS else args[1]
        if (kind, team) in skip:
            kept.append((kind, args, onResult))
        else:
            onResult(_payload(kind, args, **extra))
    return kept


def _statistics():
    return {key: SM.Get(f"{PREFIX}.{key}")
            for key in ("recent_sets", "last_sets", "history_sets")}


def _exchangePlayers():
    one = SM.Get(f"{PREFIX}.team.1.player.1.id")
    SM.Set(f"{PREFIX}.team.1.player.1.id",
           SM.Get(f"{PREFIX}.team.2.player.1.id"))
    SM.Set(f"{PREFIX}.team.2.player.1.id", one)


def _swap(service):
    """What AutonaActions.SwapTeams does with the statistics."""
    with SM.SaveBlock(), SM.lock:
        _exchangePlayers()
        left = service.SwapSides()
    if left:
        service.RefreshLater(left)
    return left


def _answered(fetcher, **extra):
    """A 1v1 board of A and B with every statistic answered."""
    _seedPairing(A, B)
    service = _service()
    service.RefreshAll()
    _answerAll(fetcher, **{"answered": True, **extra})
    return service


def _sides():
    """Whose last sets / standings each side shows."""
    return [(SM.Get(f"{PREFIX}.last_sets.{team}.1.round_name"),
             SM.Get(f"{PREFIX}.history_sets.{team}.1.placement"))
            for team in (1, 2)]


def test_a_swap_exchanges_the_answers_and_fetches_nothing(
        fetcher, clock, tournament):
    service = _answered(fetcher)
    assert _sides() == [("of 1", 1), ("of 2", 2)]

    assert _swap(service) == set()

    assert fetcher.later == [] and fetcher.asked() == []
    assert _sides() == [("of 2", 2), ("of 1", 1)]
    assert SM.Get(f"{PREFIX}.recent_sets") == {
        "state": "done", "request_time": 5, "sets": [
            {"id": 1, "score": [1, 3], "winner": 1},
            {"id": 2, "score": ["W", "L"], "winner": 0}]}


def test_the_exchanged_answers_are_what_a_fetch_would_have_written(
        fetcher, clock, tournament):
    service = _answered(fetcher)
    _swap(service)
    swapped = _statistics()

    service.RefreshAll()
    _answerAll(fetcher, answered=True)

    assert swapped == _statistics()


def test_two_swaps_put_everything_back(fetcher, clock, tournament):
    service = _answered(fetcher)
    before = _statistics()

    assert _swap(service) == set()
    assert _statistics() != before
    assert _swap(service) == set()

    assert _statistics() == before
    assert fetcher.later == [] and fetcher.asked() == []


def test_the_exchange_writes_new_values(fetcher, clock, tournament):
    """The dicts already in the state can be the published state's, which
    the next diff compares with: they are not changed."""
    service = _answered(fetcher)
    recent = SM.Get(f"{PREFIX}.recent_sets")

    _swap(service)

    assert recent["sets"][0] == {"id": 1, "score": [3, 1], "winner": 0}


def test_a_player_with_no_sets_is_an_answer_too(fetcher, clock, tournament):
    _seedPairing(A, B)
    service = _service()
    service.RefreshAll()
    requests, fetcher.requests = fetcher.requests, []
    for kind, args, onResult in requests:
        onResult({"request_time": 5, "sets": [], "answered": True}
                 if kind == StatsService.RECENT_SETS else
                 {"playerNumber": str(args[1]), kind: [], "answered": True})

    assert _swap(service) == set()


@pytest.mark.parametrize("extra", [{}, {"answered": False}],
                         ids=["does not say", "failed"])
def test_an_answer_that_is_not_known_to_be_one_is_fetched_again(
        fetcher, clock, tournament, extra):
    _seedPairing(A, B)
    service = _service()
    service.RefreshAll()
    _answerAll(fetcher, **extra)
    before = _statistics()

    assert _swap(service) == _EVERYTHING

    # Untouched until asked again, once, in the order it has always been.
    assert _statistics() == before
    assert fetcher.asked() == [] and len(fetcher.later) == 1
    fetcher.runLater()
    assert fetcher.asked() == [
        ("recent_sets", (B, A, 1386)),
        ("last_sets", (B, 1)), ("history_sets", (B, 1, 1386)),
        ("last_sets", (A, 2)), ("history_sets", (A, 2, 1386))]


def test_a_swap_while_everything_is_fetched_asks_again(
        fetcher, clock, tournament):
    _seedPairing(A, B)
    service = _service()
    service.RefreshAll()

    assert _swap(service) == _EVERYTHING


def test_what_is_being_asked_for_again_is_not_exchanged(
        fetcher, clock, tournament):
    """Answered once, then asked for again: the old answer is still shown
    (last sets) or gone (loading), and either way no longer the one."""
    service = _answered(fetcher)
    service.Refresh(StatsService.RECENT_SETS)
    service.Refresh(StatsService.LAST_SETS, 1)

    assert _swap(service) == {("recent_sets", None), ("last_sets", 2)}
    assert SM.Get(f"{PREFIX}.recent_sets.state") == "loading"


def test_only_the_side_with_an_answer_is_moved(fetcher, clock, tournament):
    """B's last sets are still being fetched when the sides are swapped:
    A's go to side 2, B's are asked for again on side 1 -- and the answer
    on its way for side 2 does not land on A's."""
    _seedPairing(A, B)
    service = _service()
    service.RefreshAll()
    (_, _, late), = _answerAll(fetcher, skip={("last_sets", 2)},
                               answered=True)

    assert _swap(service) == {("last_sets", 1)}
    assert _rounds(2) == ["of 1"]
    late(_payload("last_sets", (B, 2), answered=True))
    assert _rounds(2) == ["of 1"]

    fetcher.runLater()
    assert fetcher.asked() == [("last_sets", (B, 1))]
    _answerAll(fetcher, answered=True)
    assert _sides() == [("of 2", 2), ("of 1", 1)]
    # Both sides have theirs again.
    assert _swap(service) == set()


def test_a_superseded_answer_does_not_land_on_an_exchanged_one(
        fetcher, clock, tournament):
    """Asked twice before the swap, the first answer arriving after it."""
    _seedPairing(A, B)
    service = _service()
    service.RefreshAll()
    first, fetcher.requests = fetcher.requests, []
    service.RefreshAll()
    _answerAll(fetcher, answered=True)
    _swap(service)
    swapped = _statistics()

    for kind, args, onResult in first:
        onResult(_payload(kind, args, answered=True, request_time=9)
                 if kind == StatsService.RECENT_SETS
                 else _payload(kind, args, answered=True))
    assert _statistics() == swapped
    # Nor once the players are back where they were asked for.
    _swap(service)
    back = _statistics()
    for kind, args, onResult in first:
        onResult(_payload(kind, args, answered=True))
    assert _statistics() == back


def test_an_answer_is_exchanged_for_five_minutes(fetcher, clock, tournament):
    """The age is the answer's: a swap does not make it younger."""
    service = _answered(fetcher)
    clock.value += 200
    assert _swap(service) == set()
    clock.value += 100
    assert _swap(service) == set()
    clock.value += 1
    assert _swap(service) == _EVERYTHING


def test_another_game_or_tournament_asks_again(fetcher, clock, tournament):
    service = _answered(fetcher)
    SM.Set("provider_videogame.id", 1)
    assert _swap(service) == _EVERYTHING

    SM.Set("provider_videogame.id", 1386)
    service.RefreshAll()
    _answerAll(fetcher, answered=True)
    SM.Set("tournamentInfo.url", "https://www.start.gg/tournament/t/event/f")
    assert _swap(service) == _EVERYTHING


def test_the_tournament_is_the_one_loaded_when_it_was_asked(
        fetcher, clock, tournament):
    """Another event loaded while the fetch was out: the answer is the
    first one's."""
    _seedPairing(A, B)
    service = _service()
    service.RefreshAll()
    SM.Set("tournamentInfo.url", "https://www.start.gg/tournament/t/event/f")
    _answerAll(fetcher, answered=True)

    assert _swap(service) == _EVERYTHING


def test_a_team_board_asks_again(fetcher, clock, tournament):
    _answered(fetcher)

    assert _swap(_service(players=2)) == _EVERYTHING


def test_another_player_asks_again_for_what_is_theirs(
        fetcher, clock, tournament):
    """The id written with nothing asked for: only the other player's
    answers are still somebody's."""
    service = _answered(fetcher)
    SM.Set(f"{PREFIX}.team.2.player.1.id", [3, 30])

    assert _swap(service) == {
        ("recent_sets", None), ("last_sets", 1), ("history_sets", 1)}
    assert _rounds(2) == ["of 1"]


def test_a_cleared_statistic_is_asked_for_again(fetcher, clock, tournament):
    """The next match's clears (NextMatchService) ask for nothing."""
    service = _answered(fetcher)
    service.ClearRecentSets()
    service.ClearLastSets(1)
    service.ClearHistorySets(2)

    assert _swap(service) == {
        ("recent_sets", None), ("last_sets", 2), ("history_sets", 1)}


def test_asking_again_is_a_fetch_whatever_was_answered(
        fetcher, clock, tournament):
    """The exchange is the swap's alone: the other triggers fetch."""
    service = _answered(fetcher)

    service.TeamsChanged((1, 2))
    fetcher.runLater()
    assert len(fetcher.asked()) == 5
    fetcher.requests.clear()
    service.RefreshAll()
    assert len(fetcher.asked()) == 5


def test_an_unpublished_board_has_nothing_to_exchange(
        fetcher, clock, tournament, monkeypatch):
    service = _answered(fetcher)
    monkeypatch.setattr(SM, "IsUnpublished",
                        staticmethod(lambda prefix: prefix == PREFIX))

    assert _swap(service) == set()
    assert fetcher.later == []


# ── the slot's writes announce (PlayerService.Announce) ──────────────────

def _slot(team=1, board=BOARD):
    return PlayerService(f"score.{board}.team.{team}.player.1")


def _announce_id(slot, value):
    changed = slot.SetPlayerId(value)
    if changed:
        slot.Announce(SlotChange(idChanged=True))
    return changed


def test_a_new_id_asks_once_and_a_reasserted_one_not_at_all(fetcher):
    _seedPairing([1, 10], [2, 20])
    _roster()

    assert _announce_id(_slot(2), [3, 30]) is True
    assert _announce_id(_slot(2), [3, 30]) is False
    # Without Announce (an operation that asks once for everything).
    _slot(1).SetPlayerId([4, 40])

    assert [kind for kind, _ in fetcher.asked()] == [
        "recent_sets", "last_sets", "history_sets"]


def test_a_seed_asks_for_the_upset_factor(fetcher):
    _roster()
    SM.Set(f"{PREFIX}.team.2.player.1.seed", 5)

    _slot(1).SetSeed(1)
    _slot(1).Announce(SlotChange(seedChanged=True))
    assert SM.Get(f"{PREFIX}.upset_factor") == 4

    _slot(1).SetSeed(3)   # no Announce: the factor stays
    assert SM.Get(f"{PREFIX}.upset_factor") == 4


def test_a_load_asks_for_what_it_changed_in_its_own_cycle(fetcher):
    _seedPairing([1, 10], [2, 20])
    _roster()
    cycles = []
    SM.observers.state_updated.subscribe(cycles.append)
    try:
        _slot(1).ApplyData({"gamerTag": "NEW", "id": [5, 50], "seed": 2},
                           False, True)
    finally:
        SM.observers.state_updated.unsubscribe(cycles.append)

    assert [kind for kind, _ in fetcher.asked()] == [
        "recent_sets", "last_sets", "history_sets"]
    assert len(cycles) == 1
    written = str(cycles[0]["delta"])
    assert "recent_sets" in written and "upset_factor" in written


def test_a_load_starts_its_fetches_outside_the_state_lock(fetcher):
    """ApplyData asks inside its save cycle (Announce), once it has let go
    of StateManager.lock: the fetches start there."""
    _seedPairing([1, 10], [2, 20])
    _roster()
    free = _lockProbes(fetcher)

    _slot(1).ApplyData({"gamerTag": "NEW", "id": [5, 50]}, False, True)

    assert free == [True] * 3


def test_a_slot_outside_the_boards_has_no_statistics(fetcher):
    slot = PlayerService("elsewhere.1")
    try:
        slot.ApplyData({"gamerTag": "X", "id": [9, 90], "seed": 4},
                       False, True)
        _announce_id(slot, [8, 80])
        slot.SetSeed(2)
        slot.Announce(SlotChange(seedChanged=True))
    finally:
        SM.Unset("elsewhere")

    assert fetcher.asked() == []
    assert StatsService._generations == {}


def test_the_last_sets_refresh_does_not_log_the_player_id(fetcher):
    from loguru import logger

    _seedPairing(987654321, 2)
    service = _service()
    messages = []
    handler = logger.add(lambda m: messages.append(str(m)), format="{message}")
    try:
        service.Refresh(StatsService.LAST_SETS, 1)
    finally:
        logger.remove(handler)

    assert any("last sets for team 1" in m for m in messages)
    assert not any("987654321" in m for m in messages)


def test_a_null_or_broken_event_date_blanks_only_its_own_row():
    stamp = datetime(2026, 3, 14, 12, 0).timestamp()
    _service().UpdateHistorySets({
        "playerNumber": "2",
        "history_sets": [
            {"placement": 1, "event_date": None},
            {"placement": 2, "event_date": "abc"},
            {"placement": 3, "event_date": stamp},
            {"placement": 4},
        ],
    })

    rows = [SM.Get(f"{PREFIX}.history_sets.2.{i}") for i in range(1, 5)]
    assert [row["placement"] for row in rows] == [1, 2, 3, 4]
    assert rows[2]["event_date_day"] == "14"
    assert rows[2]["event_date_year"] == "2026"
    for row in (rows[0], rows[1], rows[3]):
        assert row["event_date_month"] == ""
        assert row["event_date_day"] == ""
        assert row["event_date_year"] == ""


# ── a set load's head-to-head, fetched once (DeferredHeadToHead) ─────────

def _recentAsked(fetcher):
    return [args for kind, args in fetcher.asked()
            if kind == StatsService.RECENT_SETS]


def test_inside_the_window_only_the_latest_head_to_head_is_fetched(fetcher):
    """A load's entrants each ask: only the last pairing is fetched, on the
    way out; the loading marker and the other statistics as before."""
    _seedPairing([1, 10], [2, 20])
    service = _service()
    with service.DeferredHeadToHead():
        service.PlayerChanged(1, SlotChange(idChanged=True))
        assert SM.Get(f"{PREFIX}.recent_sets") == {
            "state": "loading", "sets": []}
        SM.Set(f"{PREFIX}.team.2.player.1.id", [3, 30])
        service.PlayerChanged(2, SlotChange(idChanged=True))
        assert _recentAsked(fetcher) == []

    assert _recentAsked(fetcher) == [([1, 10], [3, 30], 1386)]
    assert [kind for kind, _ in fetcher.asked()] == [
        "last_sets", "history_sets", "last_sets", "history_sets",
        "recent_sets"]

    fetcher.answer(len(fetcher.requests) - 1,
                   {"sets": ["h2h"], "request_time": 10})
    assert SM.Get(f"{PREFIX}.recent_sets") == {
        "state": "done", "sets": ["h2h"], "request_time": 10}


def test_outside_the_window_the_head_to_head_is_fetched_at_once(fetcher):
    _seedPairing([1, 10], [2, 20])
    _service().PlayerChanged(1, SlotChange(idChanged=True))

    assert [kind for kind, _ in fetcher.asked()] == [
        "recent_sets", "last_sets", "history_sets"]


def test_a_pairing_with_nothing_to_ask_drops_the_deferred_fetch(fetcher):
    _seedPairing([1, 10], [2, 20])
    service = _service()
    with service.DeferredHeadToHead():
        service.Refresh(StatsService.RECENT_SETS)
        SM.Set(f"{PREFIX}.team.2.player.1.id", [1, 10])
        service.Refresh(StatsService.RECENT_SETS)

    assert _recentAsked(fetcher) == []
    assert SM.Get(f"{PREFIX}.recent_sets") == {"state": "done", "sets": []}


def test_the_outermost_window_fetches(fetcher):
    _seedPairing([1, 10], [2, 20])
    service = _service()
    with service.DeferredHeadToHead():
        with StatsService(BOARD).DeferredHeadToHead():
            service.Refresh(StatsService.RECENT_SETS)
        assert _recentAsked(fetcher) == []
    assert _recentAsked(fetcher) == [([1, 10], [2, 20], 1386)]


def test_the_window_defers_only_its_board_and_its_thread(fetcher):
    _seedPairing([1, 10], [2, 20])
    SM.Set(f"score.{OTHER}.team.1.player.1.id", [5, 50])
    SM.Set(f"score.{OTHER}.team.2.player.1.id", [6, 60])
    service = _service()
    other = _service(board=OTHER)
    with service.DeferredHeadToHead():
        other.Refresh(StatsService.RECENT_SETS)
        thread = threading.Thread(
            target=lambda: service.Refresh(StatsService.RECENT_SETS))
        thread.start()
        thread.join()
        assert _recentAsked(fetcher) == [
            ([5, 50], [6, 60], 1386), ([1, 10], [2, 20], 1386)]
    # Nothing was deferred on this thread: nothing more on the way out.
    assert len(_recentAsked(fetcher)) == 2


def test_a_later_request_from_elsewhere_supersedes_the_deferred_one(
        fetcher):
    """Another thread asked after the load did: the load's request is no
    longer the latest (its answer would be dropped), so it is not fetched."""
    _seedPairing([1, 10], [2, 20])
    service = _service()
    with service.DeferredHeadToHead():
        service.Refresh(StatsService.RECENT_SETS)
        thread = threading.Thread(
            target=lambda: service.Refresh(StatsService.RECENT_SETS))
        thread.start()
        thread.join()

    assert _recentAsked(fetcher) == [([1, 10], [2, 20], 1386)]


def test_the_deferred_fetch_is_started_when_the_load_raises(fetcher):
    _seedPairing([1, 10], [2, 20])
    service = _service()
    with pytest.raises(RuntimeError):
        with service.DeferredHeadToHead():
            service.Refresh(StatsService.RECENT_SETS)
            raise RuntimeError("the load")

    assert _recentAsked(fetcher) == [([1, 10], [2, 20], 1386)]


def test_the_deferred_fetch_starts_outside_the_state_lock(fetcher):
    _seedPairing([1, 10], [2, 20])
    free = _lockProbes(fetcher)
    service = _service()
    with service.DeferredHeadToHead():
        service.Refresh(StatsService.RECENT_SETS)
    assert free == [True]


def test_a_deferred_fetch_that_raises_is_logged(fetcher, errors):
    _seedPairing([1, 10], [2, 20])
    _failing(fetcher, StatsService.RECENT_SETS)
    service = _service()
    with service.DeferredHeadToHead():
        service.Refresh(StatsService.RECENT_SETS)

    assert _recentAsked(fetcher) == [([1, 10], [2, 20], 1386)]
    assert any("recent_sets: asking for the statistic failed" in message
               for message in errors)
