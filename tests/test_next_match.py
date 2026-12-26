"""The next match, prepared while the scoreboard runs this one.

Boards 11 / 12 (AutonaActions.NEXT_BOARDS) are edited, loaded and followed as
boards 1 / 2 are, and nothing of them is published
(StateManager.KeepUnpublished, tests/test_state_manager_unpublished.py).
``POST /api/v1/scoreboards/{n}:start-next`` (NextMatchService) puts what was
prepared on the scoreboard in one publish and empties the preparation board.

Through the real route tables on both shells: the desktop, whose boards 1 / 2
wait for 反映, and headless, which holds nothing. The provider is
tests/test_set_follow_flow.py's, its jobs run by hand (`_drain`).
"""
import copy

import pytest

from src.core.Actions import AutonaActions
from src.core.NextMatchService import MATCH_KEYS, NextMatchService
from src.core.SetFollowService import SetFollowService
from src.core.SetLoadService import SetLoadService
from src.core.StateManager import StateManager
from src.core.StatePersistence import StatePersistence
from src.core.StatsService import StatsService
from tests.conftest import load_player
from tests.test_set_follow import (  # noqa: F401
    _calls, _drain, _follow, _goHeadless, _noRealTick, _onWorker, _server,
    _tick, _v1)
from tests.test_set_follow_flow import (  # noqa: F401
    STREAM, _node, playerDB, provider, settings)

V1 = "/api/v1/scoreboards"
STATION = {"type": "station", "id": 77, "identifier": 4}


@pytest.fixture(params=["desktop", "headless"])
def client(request, autonaApp, monkeypatch, settings, provider,  # noqa: F811
           playerDB):  # noqa: F811
    if request.param == "headless":
        _goHeadless(autonaApp, monkeypatch)
    else:
        autonaApp.readyAll()
    http, _ws = _server(monkeypatch, headless=request.param == "headless")
    http.held = request.param == "desktop"
    yield http


@pytest.fixture
def published():
    """The rows published since, "big" for a full reload, one entry a
    publish."""
    sent = []

    def delta(payload):
        sent.append(str(payload["delta"]))

    def big():
        sent.append("big")

    observers = StateManager.observers
    observers.state_updated.subscribe(delta)
    observers.state_big_change.subscribe(big)
    yield sent
    observers.state_updated.unsubscribe(delta)
    observers.state_big_change.unsubscribe(big)


@pytest.fixture
def told():
    """("held", prefix) / ("follow", board): what the web server passes on as
    `scoreboard_pending` / `scoreboard_follow`."""
    heard = []

    def held(prefix):
        heard.append(("held", prefix))

    def follow(board):
        heard.append(("follow", board))

    StateManager.observers.held_state_updated.subscribe(held)
    SetFollowService.changes.subscribe(follow)
    yield heard
    StateManager.observers.held_state_updated.unsubscribe(held)
    SetFollowService.changes.unsubscribe(follow)


def _ok(response):
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def _load(app, client, board, setId):
    assert _v1(client, f"{V1}/{board}:load-set",
               {"setId": setId}) == (200, None)
    _drain(app)


def _apply(client, board=1):
    if client.held:
        _ok(client.post(f"{V1}/{board}:apply", json={}))


def _start(client, board=1):
    return _v1(client, f"{V1}/{board}:start-next")


def _board(app, n):
    return copy.deepcopy(app.get(f"score.{n}"))


def _tags(app, n):
    return [slot.get("name") or "" for team in ("1", "2")
            for slot in app.get(f"score.{n}.team.{team}.player").values()]


def _shown(n):
    """Board `n` as the outputs have it."""
    return StateManager.GetFullState()["state"]["score"][str(n)]


def _assertNoOutputHas(app, published, *texts):
    """No output has a preparation board, nor any of `texts`."""
    app.settle()
    assert StatePersistence.Flush(30)
    outputs = {"delta": "".join(published)}
    for pending in (False, True):
        state = StateManager.GetFullState(include_pending=pending)["state"]
        assert set(state["score"]) - {"bracket_type"} == {"1", "2", "3"}
        outputs[f"full state, pending {pending}"] = str(state)
    with open(app.dir / "out" / "program_state.json",
              encoding="utf-8") as file:
        outputs["program_state.json"] = file.read()
    with open(StatePersistence.Path(), encoding="utf-8") as file:
        outputs["state.json"] = file.read()
    assert "['score']['11']" not in outputs["delta"]
    assert not (app.dir / "out" / "score" / "11").exists()
    assert not (app.dir / "out" / "score" / "12").exists()
    assert {name: text for name, output in outputs.items()
            for text in texts if text in output} == {}


# ── nothing prepared is shown ────────────────────────────────────────────

def test_what_is_prepared_reaches_no_output(
        autonaApp, client, provider, published):  # noqa: F811
    slot = f"{V1}/11/teams/1/players/1"
    before = _shown(1)

    _load(autonaApp, client, 11, 1002)
    _ok(client.patch(f"{slot}/fields", json={"gamerTag": "PREPARED"}))
    _ok(client.patch(f"{V1}/11/match", json={"phase": "Prepared phase"}))
    _ok(client.patch(f"{V1}/11/set",
                     json={"teamName": {"team": 2, "value": "Prepared team"}}))
    _ok(client.post(f"{V1}/11/teams/1/color", json={"color": "#123456"}))
    _ok(client.post(f"{V1}/11/score:set", json={"team1": 7, "team2": 8}))
    _ok(client.post(f"{V1}/11/teams/1/score:adjust", json={"delta": 1}))
    _ok(client.post(f"{V1}/11:swap-teams", json={}))
    autonaApp.publishGameLoad()
    _drain(autonaApp)

    _assertNoOutputHas(autonaApp, published, "PREPARED", "Prepared phase",
                       "Prepared team", "delta_tw", "Round 1002", "#123456")
    assert _shown(1)["team"] == before["team"]
    # A board nobody sees asks for no statistics.
    assert _calls(provider, "GetRecentSets") == []
    assert _calls(provider, "GetLastSets") == []

    # The page's read of it: the live values, no 反映.
    data = _ok(client.get(f"{V1}/11/pending"))["data"]
    assert (data["held"], data["canHold"], data["dirty"]) == (
        False, False, False)
    assert data["board"]["swapped"] is True
    assert data["board"]["team"]["2"]["player"]["1"]["name"] == "PREPARED"
    assert data["board"]["team"]["2"]["score"] == 8
    assert data["board"]["phase"] == "Prepared phase"


def test_a_game_change_forgets_the_prepared_characters(autonaApp, client):
    for n in (1, 11):
        load_player(n, 1, {"gamerTag": "ALPHA", "mains": [["Mario", 1]]})
    AutonaActions.instance.ApplyGameRoster(replaced="another game")
    autonaApp.settle()
    assert autonaApp.get("score.11.team.1.player") \
        == autonaApp.get("score.1.team.1.player")
    assert _tags(autonaApp, 11)[0] == "ALPHA"


def test_the_two_boards_leave_each_other_alone(autonaApp, client):
    _load(autonaApp, client, 1, 1001)
    _apply(client)
    _load(autonaApp, client, 11, 1002)
    prepared = _board(autonaApp, 11)

    _ok(client.post(f"{V1}/1/teams/1/score:adjust", json={"delta": 1}))
    _apply(client)
    autonaApp.settle()
    assert _shown(1)["team"]["1"]["score"] == 1
    assert _board(autonaApp, 11) == prepared

    running = _board(autonaApp, 1)
    _ok(client.post(f"{V1}/11/score:set", json={"team1": 0, "team2": 2}))
    _ok(client.post(f"{V1}/11:reset-all", json={"confirm": True}))
    autonaApp.settle()
    assert _board(autonaApp, 1) == running
    assert not StateManager.HasPendingChanges("score.1")

    # Nor does discarding the scoreboard's edits.
    _load(autonaApp, client, 11, 1002)
    prepared = _board(autonaApp, 11)
    _ok(client.post(f"{V1}/1/score:set", json={"team1": 2, "team2": 2}))
    if client.held:
        _ok(client.post(f"{V1}/1:discard", json={"confirm": True}))
    assert _board(autonaApp, 11) == prepared


# ── starting it ──────────────────────────────────────────────────────────

def test_starting_puts_it_on_the_scoreboard_in_one_publish(
        autonaApp, client, provider, published, told):  # noqa: F811
    _load(autonaApp, client, 1, 1001)
    _ok(client.post(f"{V1}/1/teams/1/color", json={"color": "#111111"}))
    _apply(client)
    _ok(client.post(f"{V1}/1/score:set", json={"team1": 2, "team2": 1}))
    # Another match's leftovers, not one of which may stay.
    StateManager.Set("score.1.team.1.player.1.city", "Osaka")
    _load(autonaApp, client, 11, 1002)
    _ok(client.post(f"{V1}/11/teams/1/color", json={"color": "#222222"}))
    prepared = _board(autonaApp, 11)
    assert prepared["match"] == "Round 1002" and prepared["best_of"] == 3
    provider.calls.clear()
    published.clear()
    told.clear()
    revision = StateManager.revision

    body = _ok(client.post(f"{V1}/1:start-next", json={}))

    assert body["revision"] == revision + 1
    assert len(published) == 1
    shown = _shown(1)
    assert shown == _board(autonaApp, 1)
    assert not StateManager.HasPendingChanges("score.1")
    for key in MATCH_KEYS:
        assert shown.get(key) == prepared.get(key), key
    for team in ("1", "2"):
        assert shown["team"][team]["player"] \
            == prepared["team"][team]["player"]
        for key in ("score", "losers", "teamName"):
            assert shown["team"][team].get(key) \
                == prepared["team"][team].get(key), key
    assert shown["team"]["1"]["player"]["1"].get("city") != "Osaka"
    assert shown["team"]["2"]["losers"] is True
    # The side's colour stays.
    assert shown["team"]["1"]["color"] == "#111111"
    assert ("held", "score.11") in told
    assert {("follow", 11), ("follow", 1)} <= set(told)

    # The statistics are the new players', asked for now.
    _drain(autonaApp)
    assert [call[:2] for call in _calls(provider, "GetRecentSets")] == [
        [[33, 330], [44, 440]]]
    assert _follow(client, 1)["setId"] == "1002"


def test_starting_empties_the_preparation_board(autonaApp, client):
    AutonaActions.instance.SetCharactersPerPlayer(11, 2)
    load_player(11, 1, {"gamerTag": "ALPHA", "city": "Osaka",
                        "mains": [["Mario", 1]]})
    _ok(client.patch(f"{V1}/11/match", json={
        "phase": "Top 8", "match": "Winners Final", "bestOf": 5}))
    _ok(client.patch(f"{V1}/11/set",
                     json={"teamName": {"team": 1, "value": "Team"}}))
    _ok(client.post(f"{V1}/11/score:set", json={"team1": 1, "team2": 0}))
    _ok(client.post(f"{V1}/11:swap-teams", json={}))
    _ok(client.post(f"{V1}/1/score:set", json={"team1": 2, "team2": 1}))
    assert _start(client) == (200, None)
    autonaApp.settle()

    board = _board(autonaApp, 11)
    assert _tags(autonaApp, 11) == ["", ""]
    for team in ("1", "2"):
        assert board["team"][team]["teamName"] == ""
        assert board["team"][team]["score"] == 0
        assert not board["team"][team]["losers"]
        slot = board["team"][team]["player"]["1"]
        assert not slot.get("city") and len(slot["character"]) == 2
    assert not board["teamsSwapped"] and board.get("set_id") is None
    # The bar is mostly the next match's too.
    assert (board["phase"], board["match"], board["best_of"]) == (
        "Top 8", "Winners Final", 5)
    assert _follow(client, 11)["bestOfKept"] == 5
    assert _shown(1)["teamsSwapped"] is True
    assert board["game_winners"] == [] and _shown(1)["game_winners"] == [2]


def test_the_kept_set_length_is_told_until_a_set_is_loaded(
        autonaApp, client):
    _load(autonaApp, client, 11, 1002)
    assert _follow(client, 11)["bestOfKept"] is None
    assert _start(client) == (200, None)
    assert _follow(client, 11)["bestOfKept"] == 3
    assert _follow(client, 1)["bestOfKept"] is None
    _load(autonaApp, client, 11, 1001)
    assert _follow(client, 11)["bestOfKept"] is None


def test_a_team_match_brings_its_players(autonaApp, client):
    _load(autonaApp, client, 12, 4001)
    assert _start(client, 2) == (200, None)
    autonaApp.settle()
    assert [slot["name"] for team in ("1", "2")
            for slot in _shown(2)["team"][team]["player"].values()] == [
        "ALPHA", "BRAVO", "CHARLIE", "DELTA"]
    # As many slots as were prepared, no name in them.
    assert _tags(autonaApp, 12) == [""] * 4


def test_the_bracket_type_waits_for_the_start(
        autonaApp, client, provider, published, monkeypatch):  # noqa: F811
    fetch = provider.GetMatch
    monkeypatch.setattr(
        provider, "GetMatch", lambda setId, *args, **kwargs: dict(
            fetch(setId, *args, **kwargs), bracket_type="ROUND_ROBIN"))
    StateManager.Set("score.bracket_type", "DOUBLE_ELIMINATION")
    _load(autonaApp, client, 11, 1002)
    assert autonaApp.get("score.bracket_type") == "DOUBLE_ELIMINATION"
    assert "ROUND_ROBIN" not in str(published)

    assert _start(client) == (200, None)
    assert autonaApp.get("score.bracket_type") == "ROUND_ROBIN"
    assert autonaApp.get("score.11.bracket_type") is None
    # A match typed by hand names none, and changes none.
    AutonaActions.instance.SetTeamName(11, 1, "By hand")
    assert _start(client) == (200, None)
    assert autonaApp.get("score.bracket_type") == "ROUND_ROBIN"


def test_a_request_thread_starts_it_without_waiting_for_the_gui(
        autonaApp, client, settings, monkeypatch):  # noqa: F811
    """The start holds the state lock throughout (pitfalls #17)."""
    from src import AutonaWebOperations as WebOps
    from src.Helpers import AutonaQtHelper

    settings["general.disable_autoupdate"] = False
    _load(autonaApp, client, 11, 1002)
    waits = []
    with monkeypatch.context() as patched:
        patched.setattr(AutonaQtHelper.gui_executor, "run_sync",
                        lambda fn: waits.append(fn))
        assert _onWorker(lambda: WebOps.start_next(1)) is None
    assert waits == []
    _drain(autonaApp)
    assert _tags(autonaApp, 1) == ["CHARLIE", "DELTA"]
    assert SetFollowService.fetcher._timers[1].isActive()


# ── refused ──────────────────────────────────────────────────────────────

def test_a_second_press_starts_nothing(autonaApp, client):
    assert _start(client) == (409, "CONFLICT")      # nothing prepared yet
    _load(autonaApp, client, 11, 1002)
    assert _start(client) == (200, None)
    _drain(autonaApp)
    before, revision = _board(autonaApp, 1), StateManager.revision

    assert _start(client) == (409, "CONFLICT")
    _drain(autonaApp)
    assert _board(autonaApp, 1) == before
    assert StateManager.revision == revision


def test_a_set_still_loading_is_not_started(autonaApp, client):
    _load(autonaApp, client, 1, 1001)
    before = _board(autonaApp, 1)
    assert _v1(client, f"{V1}/11:load-set", {"setId": 1002}) == (200, None)
    assert _start(client) == (409, "NOT_READY")
    assert _board(autonaApp, 1) == before
    _drain(autonaApp)
    assert _start(client) == (200, None)
    assert _tags(autonaApp, 1) == ["CHARLIE", "DELTA"]


def test_a_load_let_go_of_does_not_block(autonaApp, client):
    assert _v1(client, f"{V1}/11:load-set", {"setId": 1002}) == (200, None)
    _ok(client.post(f"{V1}/11:reset-all", json={"confirm": True}))
    assert _start(client) == (409, "CONFLICT")
    load_player(11, 1, {"gamerTag": "BY HAND"})
    assert _start(client) == (200, None)
    _drain(autonaApp)
    assert _tags(autonaApp, 1) == ["BY HAND", ""]
    assert _tags(autonaApp, 11) == ["", ""]


def test_a_load_that_failed_does_not_block(
        autonaApp, client, provider, monkeypatch):  # noqa: F811
    def fails(*_args, **_kwargs):
        raise RuntimeError("start.gg did not answer")

    monkeypatch.setattr(provider, "GetMatch", fails)
    _load(autonaApp, client, 11, 1002)
    assert _start(client) == (409, "CONFLICT")


def test_the_statistics_of_the_players_before_do_not_stay(
        autonaApp, client, provider):  # noqa: F811
    """Not under the new names, not even until the new ones' are fetched."""
    _load(autonaApp, client, 1, 1001)
    service = StatsService(1)
    for team in (1, 2):
        service.UpdateLastSets({"playerNumber": team, "last_sets": [
            {"player1_name": "ALPHA"}]})
        service.UpdateHistorySets({"playerNumber": team, "history_sets": [
            {"placement": 1}]})
    service.UpdateRecentSets({"sets": [{"id": 1}], "request_time": 1})
    _load(autonaApp, client, 11, 1002)
    assert _start(client) == (200, None)
    shown = _shown(1)
    assert shown["last_sets"] == {"1": {}, "2": {}}
    assert shown["history_sets"] == {"1": {}, "2": {}}
    assert shown["recent_sets"]["sets"] == []


def test_a_match_typed_over_a_set_is_not_that_set(autonaApp, client):
    _load(autonaApp, client, 1, 1001)
    _load(autonaApp, client, 11, 1002)
    _ok(client.post(f"{V1}/11:reset-all", json={"confirm": True}))
    load_player(11, 1, {"gamerTag": "BY HAND"})
    assert _start(client) == (200, None)
    for key in ("set_id", "auto_update", "station"):
        assert autonaApp.get(f"score.1.{key}") is None, key
    assert _follow(client, 1)["setId"] is None


def test_a_round_typed_over_the_kept_one_drops_its_english(
        autonaApp, client):
    _load(autonaApp, client, 11, 1002)
    StateManager.Set("score.11.match_en", "Winners Final")
    assert _start(client) == (200, None)
    assert autonaApp.get("score.1.match_en") == "Winners Final"

    # The next match keeps the round, and its English form with it...
    load_player(11, 1, {"gamerTag": "SAME ROUND"})
    assert _start(client) == (200, None)
    assert autonaApp.get("score.1.match_en") == "Winners Final"

    # ... until another is typed.
    load_player(11, 1, {"gamerTag": "ANOTHER"})
    _ok(client.patch(f"{V1}/11/match", json={"match": "Typed Final"}))
    assert _start(client) == (200, None)
    assert autonaApp.get("score.1.match") == "Typed Final"
    assert autonaApp.get("score.1.match_en") == ""


# ── what the two boards follow ───────────────────────────────────────────

def test_an_answer_for_the_set_before_is_dropped(
        autonaApp, client, settings, provider):  # noqa: F811
    settings["general.disable_autoupdate"] = False
    _load(autonaApp, client, 1, 1001)
    _load(autonaApp, client, 11, 1002)
    _tick(1)                    # set 1001's update, not answered yet
    assert _start(client) == (200, None)
    started = _board(autonaApp, 1)
    _drain(autonaApp)
    after = _board(autonaApp, 1)
    assert after["team"]["1"]["player"]["1"]["name"] == "CHARLIE"
    assert after["team"]["1"]["score"] == started["team"]["1"]["score"]
    assert after["set_id"] == started["set_id"]

    # The scoreboard goes on with its own set's score.
    assert _follow(client, 1)["poll"]["mode"] == "set"
    assert _follow(client, 11)["poll"] is None
    _tick(1)
    _drain(autonaApp)
    assert _calls(provider, "GetMatch")[-1] == ["1002"]
    assert autonaApp.get("score.1.team.1.score") == 1


def test_a_full_load_for_the_set_before_is_dropped(autonaApp, client):
    _load(autonaApp, client, 11, 1002)
    assert _v1(client, f"{V1}/1:load-set", {"setId": 1001}) == (200, None)
    assert _start(client) == (200, None)
    _drain(autonaApp)
    assert _tags(autonaApp, 1) == ["CHARLIE", "DELTA"]


def test_a_match_without_a_set_ends_the_poll_of_the_one_before(
        autonaApp, client, settings):  # noqa: F811
    settings["general.disable_autoupdate"] = False
    _load(autonaApp, client, 1, 1001)
    load_player(11, 1, {"gamerTag": "BY HAND"})
    assert _start(client) == (200, None)
    _drain(autonaApp)
    follow = _follow(client, 1)
    assert follow["poll"] is None and follow["setId"] is None
    assert autonaApp.get("score.1.set_id") is None
    assert not SetFollowService.fetcher._timers[1].isActive()


def test_a_followed_station_prepares_the_match_after(
        autonaApp, client, settings, provider):  # noqa: F811
    """The station's current set is the one just started for as long as it
    runs: it is not prepared again, and the one after it is."""
    settings["general.disable_autoupdate"] = False
    provider.stations["77"] = [_node(1001)]
    assert _v1(client, f"{V1}/11:follow", STATION) == (200, None)
    _drain(autonaApp)
    assert _tags(autonaApp, 11) == ["ALPHA", "BRAVO"]

    assert _start(client) == (200, None)
    _drain(autonaApp)
    assert _follow(client, 1)["poll"]["mode"] == "set"
    follow = _follow(client, 11)
    assert follow["station"] == STATION
    assert follow["poll"]["mode"] == "station" and follow["setId"] is None

    provider.calls.clear()
    _tick(11)
    _drain(autonaApp)
    assert _calls(provider, "GetStationMatchsId") == [[77]]
    assert _calls(provider, "GetMatch") == []
    assert _tags(autonaApp, 11) == ["", ""]
    assert _start(client) == (409, "CONFLICT")

    provider.stations["77"] = [_node(1002)]
    _tick(11)
    _drain(autonaApp)
    assert _tags(autonaApp, 11) == ["CHARLIE", "DELTA"]
    assert _tags(autonaApp, 1) == ["ALPHA", "BRAVO"]


@pytest.mark.parametrize("polling", [True, False])
def test_a_station_chosen_after_a_set_loaded_by_hand_is_kept(
        autonaApp, client, settings, provider, polling):  # noqa: F811
    """Started before the station's lookup answered: the set is started as
    itself, and the station goes on preparing the one after."""
    settings["general.disable_autoupdate"] = not polling
    provider.stations["77"] = [_node(1002)]
    _load(autonaApp, client, 11, 1002)
    assert _v1(client, f"{V1}/11:follow", STATION) == (200, None)
    assert _start(client) == (200, None)
    assert str(autonaApp.get("score.1.set_id")) == "1002"
    assert _follow(client, 1)["setId"] == "1002"
    follow = _follow(client, 11)
    assert follow["station"] == STATION
    assert (follow["poll"] or {}).get("mode") == (
        "station" if polling else None)
    if polling:
        assert _follow(client, 1)["poll"]["mode"] == "set"

    # The lookup answers the set just started: not the next match.
    _drain(autonaApp)
    assert _tags(autonaApp, 11) == ["", ""]
    assert _tags(autonaApp, 1) == ["CHARLIE", "DELTA"]

    if polling:
        provider.stations["77"] = [_node(1001)]
        _tick(11)
        _drain(autonaApp)
        assert _tags(autonaApp, 11) == ["ALPHA", "BRAVO"]


def test_a_set_loaded_by_hand_ends_the_station(
        autonaApp, client, provider):  # noqa: F811
    provider.stations["77"] = [_node(1001)]
    assert _v1(client, f"{V1}/11:follow", STATION) == (200, None)
    _drain(autonaApp)
    _load(autonaApp, client, 11, 1002)
    assert _follow(client, 11)["station"] == STATION
    assert _start(client) == (200, None)
    assert _follow(client, 11)["station"] is None


def test_a_station_chosen_over_a_loading_set_has_nothing_to_start(
        autonaApp, client, provider):  # noqa: F811
    """The board was cleared for the set, whose answer is dropped."""
    provider.stations["77"] = []
    assert _v1(client, f"{V1}/11:load-set", {"setId": 1002}) == (200, None)
    assert _v1(client, f"{V1}/11:follow", STATION) == (200, None)
    assert _start(client) == (409, "CONFLICT")
    _drain(autonaApp)
    assert _start(client) == (409, "CONFLICT")


def test_the_stream_pulled_for_the_next_match(
        autonaApp, client, provider):  # noqa: F811
    provider.streams[STREAM] = _node(2001)
    assert _v1(client, f"{V1}/11:pull-stream") == (200, None)
    _drain(autonaApp)
    assert _tags(autonaApp, 11) == ["STREAMER", "BRAVO"]
    assert _v1(client, f"{V1}/11:stop-follow") == (200, None)
    assert _follow(client, 11)["station"] is None
    assert SetLoadService(1).lastSetSelected is None


# ── the rest of the app does not see them ────────────────────────────────

def test_a_prepared_board_has_no_statistics(autonaApp, client):
    load_player(11, 1, {"gamerTag": "ALPHA", "seed": 9})
    load_player(11, 2, {"gamerTag": "BRAVO", "seed": 1})
    before = _board(autonaApp, 11)
    service = StatsService(11)
    service.UpdateUpsetFactor()
    service.TeamsChanged((1, 2))
    for kind in (service.RECENT_SETS, service.LAST_SETS):
        service.Refresh(kind, 1)
    autonaApp.settle()
    assert _board(autonaApp, 11) == before


def test_the_result_takes_no_player_from_a_prepared_match(autonaApp, client):
    from src.core.ResultService import _ScoreboardPlayers

    load_player(11, 1, {"gamerTag": "ALPHA"})
    assert list(_ScoreboardPlayers("alpha")) == []
    load_player(1, 1, {"gamerTag": "ALPHA"})
    assert len(list(_ScoreboardPlayers("alpha"))) == 1


# ── /api/v1: which routes take 11 / 12 ───────────────────────────────────

@pytest.mark.parametrize("n", [11, 12])
@pytest.mark.parametrize("method, path, body", [
    ("get", "", None), ("get", "/post", None),
    ("post", ":apply", {}), ("post", ":discard", {"confirm": True}),
    ("post", "/stats:refresh", {"kinds": ["recent_sets"]}),
    ("post", ":start-next", {}),
])
def test_what_needs_a_shown_board_refuses(client, n, method, path, body):
    response = client.open(f"{V1}/{n}{path}", method=method.upper(),
                           json=body)
    assert response.status_code == 400, response.get_data(as_text=True)
    error = response.get_json()["error"]
    assert error["code"] == "INVALID_ARGUMENT"
    assert f"/scoreboards/{n}/pending" in error["message"]


@pytest.mark.parametrize("n", [11, 12])
@pytest.mark.parametrize("path, body", [
    ("/score:reset", {}), (":clear", {"confirm": True}),
    (":reset-all", {"confirm": True}), (":reset-players", {"confirm": True}),
    (":reset-match", {"confirm": True}), (":stop-follow", {}),
    ("/teams/1/players/1:clear", {"confirm": True}),
])
def test_the_resets_take_a_prepared_board(autonaApp, client, n, path, body):
    load_player(n, 1, {"gamerTag": "ALPHA"})
    _ok(client.post(f"{V1}/{n}/score:set", json={"team1": 1, "team2": 2}))
    shown = _shown(n - 10)
    _ok(client.post(f"{V1}/{n}{path}", json=body))
    autonaApp.settle()
    assert _shown(n - 10) == shown


@pytest.mark.parametrize("n", [0, 4, 10, 13])
def test_there_is_no_other_board(client, n):
    for method, path, body in (("get", "/pending", None),
                               ("get", "/follow", None),
                               ("post", ":clear", {"confirm": True}),
                               ("post", ":start-next", {})):
        response = client.open(f"{V1}/{n}{path}", method=method.upper(),
                               json=body)
        assert response.status_code == 400
        assert response.get_json()["error"]["code"] == "INVALID_ARGUMENT"


def test_the_crew_board_prepares_nothing(client):
    assert _start(client, 3) == (400, "INVALID_ARGUMENT")


def test_the_match_names_offered_are_the_scoreboards(client):
    def offered(board):
        return _ok(client.get(
            f"/api/v1/match-names/candidates?board={board}"))["data"]

    assert offered(11) == offered(1)
    assert offered(12) == offered(2)


def test_a_prepared_match_is_no_hotkeys_board(client):
    assert set(AutonaActions.FORMAT_BOARDS.values()) == {1, 2, 3}
    assert NextMatchService(1).nextBoard == 11
    assert NextMatchService(2).nextBoard == 12
