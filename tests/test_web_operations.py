"""The web operations of both shells (src/AutonaWebOperations.py, ADR-005 S3c).

The routes call the same functions in the desktop app and in
``main.py --headless``, through the same board host (one BoardHost since
ADR-005 S4ad; the desktop registered its own, which ran them on the GUI
thread, until then); what differs is whether the boards are held. Pinned
here:

- the S2 operations write the same state in both shells -- the desktop's
  (the board held, the write waiting for 反映) and the headless one (not
  held, published at once);
- on the desktop they run on the calling thread, as headless, without
  waiting for the GUI thread (ADR-005 S4ad);
- headless, only the two shell operations (ADR-005 S3e-9) -- opening the
  set selection window and the thumbnail, which the desktop registers --
  are refused with NotAvailable, and the server turns that into 503 in the
  /api/v1 error shape: legacy routes, Socket.IO acks (/api/v1 has neither;
  its UNAVAILABLE stays the contract). Every other route and event answers
  in both shells (pinned below by walking the route table): the crew
  board's operations and the caster line-up's since ADR-005 S3e-2 (their
  recordings: tests/test_crew_operations.py,
  tests/test_commentary_service.py), the player slots' -- the Web's player
  edit and the tag lookup -- since S3e-4 (pinned below; the board's
  recording: tests/test_player_apply.py), the player / character counts of
  boards 1/2 since S3e-6 (pinned below; the board's recording:
  tests/test_roster_flow.py), and set loading and following -- load-set,
  POST /score, pull-stream -- since S3e-7 (tests/test_set_follow.py; the
  board's recording: tests/test_set_follow_flow.py);
- the S2 operations run one at a time (the host's re-entrant lock), so a
  composite one (clear_all) is not interleaved with another request.
"""
import copy
import json
import os
import re
import shutil
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from src import AutonaWebOperations as WebOps
from src.AutonaWebOperations import BoardHost, NotAvailable
from tests.conftest import remove_tree
from tests.fixtures import template_packages
from tests.fixtures.stats.spies import StatsTriggers
from tests.test_designer_service import make_project
from tests.test_webserver_routes import (
    EXPECTED_API_V1_ROUTES, EXPECTED_EVENTS, EXPECTED_PLUGIN_ROUTES,
    EXPECTED_ROUTES)

BOARD = 2   # the team board: every S2 field (team names included) applies

UNAVAILABLE_BODY = {"ok": False, "error": {
    "code": "UNAVAILABLE", "message": "not available in headless"}}


def _no_such_board(n):
    """The 503 body for board `n`, which no shell has (_require_board names
    the board since the ADR-005 S4x review; it said "not available in
    headless", which was not why, on either host)."""
    return {"ok": False, "error": {
        "code": "UNAVAILABLE", "message": f"scoreboard {n} does not exist"}}


def _state():
    from src.core.StateManager import StateManager
    return StateManager


def _prepare(n):
    """The same starting point for both hosts, written through core."""
    from src.core.Actions import AutonaActions
    actions = AutonaActions.instance
    with _state().SaveBlock():
        actions.SetTeamName(n, 1, "Alpha")
        actions.SetTeamName(n, 2, "Bravo")
        actions.SetScore(n, 1, 2)
        actions.SetScore(n, 2, 1)
        # Both flags: a built board seeds team 1's as False, the headless
        # skeleton (the desktop's unbuilt boards' too) has no key yet.
        actions.SetTeamLosers(n, 1, False)
        actions.SetTeamLosers(n, 2, True)
        actions.SetMatchField(n, "phase", "Pools")
        actions.SetMatchField(n, "pool", "A")
        actions.SetMatchField(n, "match", "Winners Final")
        actions.SetBestOf(n, 5)


def _view(app, n):
    """What the operations below write: the teams and the match bar."""
    def get(key):
        return app.get(f"score.{n}.{key}")
    return {
        "teams": {team: {key: get(f"team.{team}.{key}")
                         for key in ("teamName", "score", "losers")}
                  for team in ("1", "2")},
        "match": {key: get(key)
                  for key in ("phase", "pool", "match", "match_en",
                              "best_of")},
        "teamsSwapped": bool(get("teamsSwapped")),
    }


def _goHeadless(app, monkeypatch):
    """No board built and the headless host: what main.py --headless runs,
    on the boards it seeds (src/headless._SeedBoards)."""
    from src import headless
    app.dropAllBoards()
    with _state().SaveBlock():
        headless._SeedBoards()
    app.settle()
    monkeypatch.setattr(WebOps, "boardHost", BoardHost())


@pytest.fixture
def headless(autonaApp, monkeypatch):
    _goHeadless(autonaApp, monkeypatch)
    try:
        yield autonaApp
    finally:
        for number in (1, 2, 3):
            _state().Unset(f"score.{number}")
        autonaApp.settle()


# ── the same state from both hosts ───────────────────────────────────────

OPERATIONS = {
    "swap": lambda n: WebOps.swap_teams(n),
    "reset scores": lambda n: WebOps.reset_scores(n),
    "reset match": lambda n: WebOps.reset_match(n),
    "clear all": lambda n: WebOps.clear_all(n),
    "set fields": lambda n: WebOps.set_route(
        n, phase="Top 8", pool="", match="Grand Final", bestOf=3),
    "team name": lambda n: WebOps.set_route(n, team="2", teamName="Charlie"),
    "set losers": lambda n: WebOps.set_route(n, team="1", losers="true"),
    "team losers": lambda n: WebOps.set_team_losers(n, 1, True),
    "score up": lambda n: WebOps.team_scoreup(n, 1),
    "scores": lambda n: WebOps.set_scores(n, 3, 0),
    "reset all": lambda n: WebOps.reset_all(n),
}


@pytest.mark.parametrize("name", list(OPERATIONS))
def test_both_hosts_write_the_same_state(autonaApp, monkeypatch, name):
    operation = OPERATIONS[name]

    # The desktop: the board made as at launch (held; no widget).
    autonaApp.ready(BOARD)
    _prepare(BOARD)
    autonaApp.settle()
    # 反映 first, so what is pending afterwards is the operation's.
    WebOps.apply_changes(BOARD)
    autonaApp.settle()
    assert not _state().HasPendingChanges(f"score.{BOARD}")
    operation(BOARD)
    autonaApp.settle()
    desktop = _view(autonaApp, BOARD)
    # Held for 反映 there, as every write to a built board is.
    assert _state().HasPendingChanges(f"score.{BOARD}")

    # Headless: no board, the write published at once. The player slots
    # the headless shell seeds, as the desktop board has its own: clear_all
    # sets the roster (ADR-005 S3e-6), and a roster that goes to one player
    # from any other count empties the team names.
    try:
        _goHeadless(autonaApp, monkeypatch)
        _prepare(BOARD)
        autonaApp.settle()
        operation(BOARD)
        autonaApp.settle()
        headless = _view(autonaApp, BOARD)
        assert not _state().HasPendingChanges(f"score.{BOARD}")
        assert _state().GetCommitted(f"score.{BOARD}.team.1.teamName") == (
            headless["teams"]["1"]["teamName"])
    finally:
        for number in (1, 2, 3):
            _state().Unset(f"score.{number}")
        autonaApp.settle()

    assert headless == desktop


# ── the player slots (ADR-005 S3e-4) ─────────────────────────────────────
#
# The Web's player edit (v1's PATCH players, the legacy update-team and its
# Socket.IO event) and the tag lookup were the board's (WebServerActions)
# and answered 503 headless. They are PlayerService.ApplyData on the slot
# the *state* has, through the board host: the same state from both shells.

_PLAYER = {"gamerTag": "ALPHA", "prefix": "SP", "name": "Real Alpha",
           "twitter": "alphatw", "custom_textbox": "note", "id": 7,
           "seed": 2, "city": "Osaka", "country_code": "JP",
           "state_code": "13"}


def _dropHeadlessBoards(app):
    # With what core keeps of each board out of the state: the characters
    # per player of an empty roster (ADR-005 S4x: the headless host's memory
    # until then, which a new host started without).
    from src.core.Actions import AutonaActions
    for number in (1, 2, 3):
        _state().Unset(f"score.{number}")
        AutonaActions.instance._emptyCharacters.pop(number, None)
    app.settle()


@pytest.fixture
def playerDB(monkeypatch):
    """The local player database the loads read, as `db.players` ({DB tag:
    record}); what savePlayerToDb hands it is recorded in `db.saved`
    instead of written (the harness's database file is process-global),
    and neither the file write nor the change announcement that follow a
    save happen."""
    from src.core.PlayerDB import PlayerDB
    instance = PlayerDB.instance
    db = types.SimpleNamespace(players={}, saved=[])
    monkeypatch.setattr(instance, "database", db.players)

    def addPlayers(players, overwrite=False, deferRefresh=False):
        db.saved.append(copy.deepcopy(players))

    monkeypatch.setattr(instance, "AddPlayers", addPlayers)
    monkeypatch.setattr(instance, "SaveDB", lambda: None)
    monkeypatch.setattr(instance, "NotifyChanged", lambda: None)
    return db


def _swapThenLookup(n):
    WebOps.swap_teams(n)
    # The set's team 1, shown on the right after the swap: state team 2.
    assert WebOps.load_player_from_tag(n, "alpha", 1, 1) == "OK"


def _updateThenRename(n):
    assert WebOps.update_player(n, 2, 1, dict(_PLAYER)) is True
    assert WebOps.update_player(n, 2, 1, {"gamerTag": "BRAVO"}) is True


def _updateThenAddASponsor(n):
    # What the Web UI sends: the whole card, the sponsor typed in front of
    # the tag. Another player by the rule (the id goes), the face and the
    # seed stay (LIVE-BUG-1, S3e-4 review).
    assert WebOps.update_player(n, 2, 1, dict(
        _PLAYER, prefix="", avatar="avatars/alpha.png")) is True
    assert WebOps.update_player(n, 2, 1, {
        "gamerTag": "ALPHA", "prefix": "TEAM", "name": "", "twitter": "",
        "custom_textbox": "", "country_code": "", "state_code": ""}) is True


PLAYER_OPERATIONS = {
    "v1 player edit": lambda n: WebOps.update_player(
        n, 2, 1, dict(_PLAYER)),
    "legacy update-team": lambda n: WebOps.set_team_data(
        n, "2", "1", dict(_PLAYER)),
    "tag lookup": lambda n: WebOps.load_player_from_tag(n, "alpha", 2, 1),
    "tag lookup after a swap": _swapThenLookup,
    "an update naming another player": _updateThenRename,
    "a sponsor added to the tag": _updateThenAddASponsor,
}


def _playerView(app, n):
    def get(key):
        return app.get(f"score.{n}.{key}")
    return {
        "players": {team: copy.deepcopy(get(f"team.{team}.player"))
                    for team in ("1", "2")},
        "match_en": get("match_en"),
        "teamsSwapped": bool(get("teamsSwapped")),
    }


@pytest.mark.parametrize("name", list(PLAYER_OPERATIONS))
def test_both_hosts_load_the_same_player(autonaApp, monkeypatch, playerDB,
                                         name):
    operation = PLAYER_OPERATIONS[name]
    playerDB.players["SP ALPHA"] = dict(_PLAYER)
    n = 1

    # The desktop: the board made as at launch (held; no widget).
    autonaApp.ready(n)
    _state().Set(f"score.{n}.match_en", "Winners Final")
    autonaApp.settle()
    operation(n)
    autonaApp.settle()
    desktop = _playerView(autonaApp, n)
    assert _state().HasPendingChanges(f"score.{n}")

    # Headless: the seeded slots, the load published at once.
    try:
        _goHeadless(autonaApp, monkeypatch)
        _state().Set(f"score.{n}.match_en", "Winners Final")
        autonaApp.settle()
        operation(n)
        autonaApp.settle()
        headless = _playerView(autonaApp, n)
        assert not _state().HasPendingChanges(f"score.{n}")
    finally:
        _dropHeadlessBoards(autonaApp)

    # Values and key order (program_state.json is written in it).
    assert json.dumps(headless) == json.dumps(desktop)
    loaded = headless["players"]["2"]["1"]
    if name == "an update naming another player":
        assert (loaded["name"], loaded["team"], loaded["id"],
                loaded["city"], loaded["seed"]) == ("BRAVO", "SP", None,
                                                    None, 2)
    elif name == "a sponsor added to the tag":
        assert (loaded["name"], loaded["team"], loaded["id"],
                loaded["city"], loaded["seed"], loaded["online_avatar"])             == ("ALPHA", "TEAM", None, None, 2, "avatars/alpha.png")
    else:
        assert (loaded["name"], loaded["team"], loaded["id"],
                loaded["city"], loaded["seed"]) == ("ALPHA", "SP", 7,
                                                    "Osaka", 2)
    # The legacy route's set payload blanks the English round text; the
    # v1 edit and the tag lookup leave it.
    assert headless["match_en"] == (
        "" if name == "legacy update-team" else "Winners Final")


def test_both_hosts_save_the_player_to_the_database(autonaApp, monkeypatch,
                                                    playerDB):
    data = dict(_PLAYER, savePlayerToDb=True)
    autonaApp.ready(1)
    assert WebOps.update_player(1, 1, 1, dict(data)) is True
    assert WebOps.set_team_data(1, "2", "1", dict(data)) == "OK"
    autonaApp.settle()
    desktop = copy.deepcopy(playerDB.saved)
    playerDB.saved.clear()

    try:
        _goHeadless(autonaApp, monkeypatch)
        assert WebOps.update_player(1, 1, 1, dict(data)) is True
        assert WebOps.set_team_data(1, "2", "1", dict(data)) == "OK"
        autonaApp.settle()
    finally:
        _dropHeadlessBoards(autonaApp)

    assert playerDB.saved == desktop
    assert [[(p["prefix"], p["gamerTag"], p["name"], p["country_code"])
             for p in saved] for saved in desktop] \
        == [[("SP", "ALPHA", "Real Alpha", "JP")]] * 2
    # Without the flag nothing is saved.
    autonaApp.ready(1)
    playerDB.saved.clear()
    WebOps.update_player(1, 1, 1, dict(_PLAYER))
    WebOps.set_team_data(1, "1", "1", dict(_PLAYER, savePlayerToDb=False))
    autonaApp.settle()
    assert playerDB.saved == []


@pytest.fixture
def realPlayerDB(autonaApp, tmp_path):
    """PlayerDB.instance with its real AddPlayers -- the file write and the
    change announcement, relayed to AutonaPlayerDB.SetupModel -- over an
    empty database of the test's own, saved under tmp_path. Put back, and
    the relay run for it, afterwards."""
    from src.core.PlayerDB import PlayerDB
    instance = PlayerDB.instance
    with instance.lock:
        saved = (instance.database, instance.path)
        instance.database = {}
        instance.path = str(tmp_path / "local_players.json")
    try:
        yield instance
    finally:
        with instance.lock:
            instance.database, instance.path = saved
        instance.NotifyChanged()
        autonaApp.settle()


def _heldElsewhere(lock):
    """Whether a thread holds `lock` (an RLock: tried from another thread,
    since the holder's own acquire would succeed)."""
    free = []

    def attempt():
        if lock.acquire(blocking=False):
            lock.release()
            free.append(True)

    worker = threading.Thread(target=attempt)
    worker.start()
    worker.join()
    return not free


@pytest.mark.parametrize("host", ["desktop", "headless"])
def test_the_database_save_is_made_outside_the_board_host(
        autonaApp, monkeypatch, realPlayerDB, host):
    """savePlayerToDb's database write is PlayerDB.AddPlayers, whose change
    announcement is relayed to AutonaPlayerDB.SetupModel -- subscribed in
    both shells -- which runs on the main thread and is waited for. Made
    under the headless host's lock, a request thread held the lock across
    that wait (ADR-005 S3e-4 review). Through the real AddPlayers: the write
    comes after the host has run the load, with neither the host's lock
    nor the state's held, and the slot already holding what is saved."""
    if host == "desktop":
        autonaApp.ready(1)
    else:
        _goHeadless(autonaApp, monkeypatch)
    boardHost = WebOps.boardHost
    hostRun = boardHost.Run
    running = []

    def run(op):
        running.append(op)
        try:
            return hostRun(op)
        finally:
            running.pop()

    monkeypatch.setattr(boardHost, "Run", run)
    seen = []

    def onChanged():
        get = _state().Get
        seen.append({
            "in the host": bool(running),
            "host lock held": _heldElsewhere(boardHost._lock),
            "state lock held": _heldElsewhere(_state().lock),
            "names": (get("score.1.team.1.player.1.name"),
                      get("score.1.team.2.player.1.name"))})

    realPlayerDB.changed.subscribe(onChanged)
    try:
        data = dict(_PLAYER, savePlayerToDb=True)
        assert WebOps.update_player(1, 1, 1, dict(data)) is True
        assert WebOps.set_team_data(
            1, "2", "1", dict(data, gamerTag="BRAVO", name="Real Bravo")) \
            == "OK"
        autonaApp.settle()
    finally:
        realPlayerDB.changed.unsubscribe(onChanged)
        if host == "headless":
            _dropHeadlessBoards(autonaApp)

    outside = {"in the host": False, "host lock held": False,
               "state lock held": False}
    assert seen == [dict(outside, names=("ALPHA", None)),
                    dict(outside, names=("ALPHA", "BRAVO"))]
    # What the slots held, in the database and its file.
    with realPlayerDB.lock:
        database = copy.deepcopy(realPlayerDB.database)
    assert {tag: (player["name"], player["country_code"],
                  player["state_code"])
            for tag, player in database.items()} == {
        "SP ALPHA": ("Real Alpha", "JP", "13"),
        "SP BRAVO": ("Real Bravo", "JP", "13")}
    with open(realPlayerDB.path, encoding="utf-8") as file:
        written = json.load(file)
    assert sorted((p["prefix"], p["gamerTag"]) for p in written) \
        == [("SP", "ALPHA"), ("SP", "BRAVO")]


def test_two_saves_of_one_player_arriving_out_of_order_keep_the_newer(
        autonaApp, monkeypatch, realPlayerDB):
    """Each edit's database write comes after its board host let go, so two
    edits of one player can write in the other order (the first request's
    thread scheduled last). The record is numbered as the host reads the
    slot, and the older one is dropped (S3e-4 review)."""
    _goHeadless(autonaApp, monkeypatch)
    save = WebOps._save_record
    held = []
    monkeypatch.setattr(WebOps, "_save_record", held.append)
    try:
        assert WebOps.update_player(1, 1, 1, dict(
            _PLAYER, name="Older", savePlayerToDb=True)) is True
        assert WebOps.update_player(1, 1, 1, {
            "gamerTag": "ALPHA", "prefix": "SP", "name": "Newer",
            "savePlayerToDb": True}) is True
    finally:
        _dropHeadlessBoards(autonaApp)

    for prepared in reversed(held):
        save(prepared)

    with realPlayerDB.lock:
        assert realPlayerDB.database["SP ALPHA"]["name"] == "Newer"
    with open(realPlayerDB.path, encoding="utf-8") as file:
        assert [p["name"] for p in json.load(file)] == ["Newer"]


def _onAWorkerThread(call, timeout=10.0):
    """`call()` on a request thread while this thread -- the main thread,
    where the harness's Qt objects live -- keeps dispatching its events, as
    the shell's event loop does. Returns its result; fails if it has not
    finished after `timeout` seconds."""
    from qtpy.QtCore import QCoreApplication

    outcome = {}

    def work():
        try:
            outcome["result"] = call()
        except BaseException as e:
            outcome["error"] = e

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    deadline = time.monotonic() + timeout
    while worker.is_alive() and time.monotonic() < deadline:
        QCoreApplication.processEvents()
        worker.join(0.005)
    assert not worker.is_alive(), f"the request did not finish in {timeout}s"
    if "error" in outcome:
        raise outcome["error"]
    return outcome["result"]


def test_a_save_from_a_request_thread_finishes(
        autonaApp, realPlayerDB):
    """The real path from a request thread: the board host runs the
    operation on the request thread, under its lock (the one host of both
    shells since ADR-005 S4ad; the desktop's queued it on the GUI thread
    and waited for it until then, so this ran once per shell). The database
    write that follows announces the change, and AutonaPlayerDB.SetupModel
    -- the refresh, which normalises the mains (it rebuilt the desktop's
    player model until the Qt model clean-up's PR3) -- runs on the main
    thread (the GUI executor) while the request thread waits.

    While it waits, the main thread runs a board operation of its own
    (another edit) -- the lock it takes must be free. With the write made
    under the host's lock, the main thread would wait for the lock the
    request thread holds while that thread waits for the main thread: the
    lock is tried with a timeout here, so that is a failure rather than a
    hang."""
    from src.Helpers.AutonaQtHelper import gui_thread_sync

    autonaApp.ready(1)
    boardHost = WebOps.boardHost
    seen = []

    @gui_thread_sync
    def onTheMainThread():
        lock = boardHost._lock
        if not lock.acquire(timeout=2):
            seen.append("the host's lock is held")
            return
        lock.release()
        seen.append(("main thread",
                     threading.current_thread() is threading.main_thread()))
        seen.append(("edit", WebOps.update_player(
            1, 2, 1, {"gamerTag": "BRAVO"})))

    realPlayerDB.changed.subscribe(onTheMainThread)
    try:
        applied = _onAWorkerThread(lambda: WebOps.update_player(
            1, 1, 1, dict(_PLAYER, savePlayerToDb=True)))
        autonaApp.settle()
        names = (_state().Get("score.1.team.1.player.1.name"),
                 _state().Get("score.1.team.2.player.1.name"))
    finally:
        realPlayerDB.changed.unsubscribe(onTheMainThread)

    assert applied is True
    assert seen == [("main thread", True), ("edit", True)]
    assert names == ("ALPHA", "BRAVO")
    with realPlayerDB.lock:
        assert list(realPlayerDB.database) == ["SP ALPHA"]


# ── the thread a desktop board operation runs on (ADR-005 S4ad) ──────────

# The board operations by kind: the S2 ones, a composite one, the set
# fields, a player load, the crew board's, the set follow's. v1's routes
# call these same functions.
THREAD_OPERATIONS = {
    "swap": lambda: WebOps.swap_teams(1),
    "clear all": lambda: WebOps.clear_all(2),
    "set fields": lambda: WebOps.set_route(1, bestOf=3, match="Final"),
    "player": lambda: WebOps.update_player(
        1, 1, 1, {"gamerTag": "ALPHA", "prefix": "SP"}),
    "crew": lambda: WebOps.crew_member_stock(3, 1, 1, -1),
    "reset all": lambda: WebOps.reset_all(1),
}


@pytest.mark.parametrize("name", list(THREAD_OPERATIONS))
def test_a_desktop_board_operation_runs_on_the_calling_thread(
        autonaApp, monkeypatch, boardLock, name):
    """On the desktop's own bootstrap (the board host bootstrap_gui()
    leaves, the boards it made and holds), a board operation from a request
    thread runs there, under the host's lock, and returns without this
    thread -- the GUI thread -- dispatching a single event meanwhile: it
    waits for nothing on the GUI thread, as headless. Its writes are made
    on the request thread too, and the host's lock is taken without the
    state's held (the host's is the outer one). Until ADR-005 S4ad the
    desktop's host (DesktopBoardHost) queued it on the GUI thread and
    waited for it."""
    autonaApp.readyAll()
    for board in (1, 2):
        _prepare(board)
    autonaApp.settle()
    host = WebOps.boardHost
    assert type(host) is BoardHost
    hostRun = host.Run
    runs = []

    def run(op, **kwargs):
        # StateManager.lock is core's RLock, which the test cannot wrap
        # under its live holders: asked directly.
        runs.append((threading.current_thread(), _state().lock._is_owned()))
        return hostRun(op, **kwargs)

    monkeypatch.setattr(host, "Run", run)
    written = []

    def onWrite(*args):
        written.append((threading.current_thread(), boardLock.held()))

    channels = (_state().observers.state_updated,
                _state().observers.held_state_updated)
    outcome = {}
    done = threading.Event()

    def work():
        try:
            outcome["result"] = THREAD_OPERATIONS[name]()
        except BaseException as e:  # surfaced below
            outcome["error"] = e
        finally:
            done.set()

    worker = threading.Thread(target=work, daemon=True)
    for channel in channels:
        channel.subscribe(onWrite)
    try:
        worker.start()
        # No event of this thread is dispatched while the request runs.
        finished = done.wait(5)
    finally:
        for channel in channels:
            channel.unsubscribe(onWrite)
        # A host that waits for this thread (the desktop's until S4ad) is
        # let finish, so a failure here does not leave it waiting.
        deadline = time.monotonic() + 10
        while worker.is_alive() and time.monotonic() < deadline:
            autonaApp.settle()
            worker.join(0.01)
        autonaApp.settle()

    assert finished, "the operation waited for the GUI thread"
    assert "error" not in outcome, outcome.get("error")
    assert runs and set(runs) == {(worker, False)}
    assert written, "the operation wrote nothing"
    assert set(written) == {(worker, True)}


@pytest.mark.parametrize("host", ["desktop", "headless"])
def test_a_web_load_asks_for_the_statistics(autonaApp, monkeypatch,
                                            playerDB, host):
    """The statistics a load calls for (another player in the slot: the
    recent sets and that team's last sets / standings; a seed that moved:
    the upset factor) are the load's own since ADR-005 S3e-5
    (PlayerService.Announce), in both shells. Until then the built board's
    card asked for them (the desktop board host's PlayerLoaded, removed in
    S4ad), and headless nothing did."""
    playerDB.players["SP ALPHA"] = dict(_PLAYER)
    if host == "desktop":
        autonaApp.ready(1)
    else:
        _goHeadless(autonaApp, monkeypatch)
    try:
        with StatsTriggers(1) as triggers:
            assert WebOps.update_player(1, 2, 1, dict(_PLAYER)) is True
            autonaApp.settle()
            afterUpdate = dict(triggers.counts)
            # The same player again: nothing changed, nothing asked for.
            assert WebOps.set_team_data(1, "2", "1", {
                "gamerTag": "ALPHA", "prefix": "SP"}) == "OK"
            autonaApp.settle()
            afterSame = dict(triggers.counts)
            # Another player through the tag lookup, on team 1.
            assert WebOps.load_player_from_tag(1, "alpha", 1, 1) == "OK"
            autonaApp.settle()
        upset = autonaApp.get("score.1.upset_factor")
    finally:
        if host == "headless":
            _dropHeadlessBoards(autonaApp)

    assert afterUpdate == {
        "RecentSetsSignal": 1, "LastSetsP1Signal": 0, "LastSetsP2Signal": 1,
        "PlayerHistoryStandingsP1Signal": 0,
        "PlayerHistoryStandingsP2Signal": 1, "UpsetFactorCalculation": 1}
    assert afterSame == afterUpdate
    assert triggers.counts == {
        "RecentSetsSignal": 2, "LastSetsP1Signal": 1, "LastSetsP2Signal": 1,
        "PlayerHistoryStandingsP1Signal": 1,
        "PlayerHistoryStandingsP2Signal": 1, "UpsetFactorCalculation": 2}
    # Both players seeded 2: no upset (recalculated, not left unset).
    assert upset == 0


def test_a_load_names_the_state_team_or_the_set_team(autonaApp, playerDB):
    """After a swap, the edit (v1 and legacy) names the state team -- the
    column the Web UI shows -- and the tag lookup the set's team, as each
    always did."""
    playerDB.players["SP ALPHA"] = dict(_PLAYER)
    autonaApp.ready(1)
    WebOps.swap_teams(1)
    autonaApp.settle()

    assert WebOps.update_player(1, 1, 1, {"gamerTag": "LEFT"}) is True
    assert WebOps.set_team_data(1, "2", "1", {"gamerTag": "RIGHT"}) == "OK"
    autonaApp.settle()
    assert autonaApp.get("score.1.team.1.player.1.name") == "LEFT"
    assert autonaApp.get("score.1.team.2.player.1.name") == "RIGHT"

    assert WebOps.load_player_from_tag(1, "ALPHA", 2, 1) == "OK"
    autonaApp.settle()
    assert autonaApp.get("score.1.team.1.player.1.name") == "ALPHA"
    assert autonaApp.get("score.1.team.2.player.1.name") == "RIGHT"


@pytest.mark.parametrize("host", ["desktop", "headless"])
def test_a_slot_the_state_does_not_have_is_not_written(
        autonaApp, monkeypatch, playerDB, host):
    """v1 answers False (its 404), the legacy edit logs and answers "OK",
    the tag lookup raises (the legacy route's 500) for a tag it found and
    answers "ERROR" for one it did not. Board 1 has one player a side; a 0
    is no slot either (it used to wrap around to the last card)."""
    playerDB.players["SP ALPHA"] = dict(_PLAYER)
    if host == "desktop":
        autonaApp.ready(1)
    else:
        _goHeadless(autonaApp, monkeypatch)
    try:
        before = json.loads(json.dumps(autonaApp.get("score.1")))
        for team, player in ((1, 2), (1, 0), (3, 1), (0, 1)):
            assert WebOps.update_player(
                1, team, player, {"gamerTag": "X"}) is False
            assert WebOps.set_team_data(
                1, str(team), str(player), {"gamerTag": "X"}) == "OK"
            with pytest.raises(IndexError):
                WebOps.load_player_from_tag(1, "alpha", team, player)
            assert WebOps.load_player_from_tag(
                1, "nobody", team, player) == "ERROR"
        autonaApp.settle()
        after = json.loads(json.dumps(autonaApp.get("score.1")))
        # The legacy edit's set payload blanks match_en, slot or not.
        for state in (before, after):
            state.pop("match_en", None)
        assert after == before
    finally:
        if host == "headless":
            _dropHeadlessBoards(autonaApp)


def test_the_crew_board_has_no_player_slots(headless):
    assert WebOps.update_player(3, 1, 1, {"gamerTag": "X"}) is False
    with pytest.raises(ValueError):
        WebOps.load_player_from_tag(3, "alpha", 1, 1)


# ── headless ─────────────────────────────────────────────────────────────

def test_a_headless_write_is_published_at_once(headless):
    assert WebOps.team_scoreup(1, 1) == "OK"
    headless.settle()

    assert _state().GetCommitted("score.1.team.1.score") == 1
    assert not _state().HasPendingChanges("score.1")
    assert WebOps.get_scoreboard(1)["team"]["1"]["score"] == 1


def test_headless_clears_the_players_without_a_board(headless):
    state = _state()
    with state.SaveBlock():
        state.Set("score.1.team.1.teamName", "Alpha")
        state.Set("score.1.team.1.player.1.name", "LEFT")
        state.Set("score.1.team.2.player.1.name", "RIGHT")
    headless.settle()

    assert WebOps.reset_players(1) == "OK"
    headless.settle()
    assert headless.get("score.1.team.1.player.1.name") == ""
    assert headless.get("score.1.team.2.player.1.name") == ""

    state.Set("score.1.team.1.player.1.name", "AGAIN")
    assert WebOps.clear_all(1) == "OK"
    headless.settle()
    assert headless.get("score.1.team.1.player.1.name") == ""
    # The legacy clear keeps the team names (ADR-005 S2 decision 3).
    assert headless.get("score.1.team.1.teamName") == "Alpha"


def test_headless_has_no_last_set(headless):
    assert WebOps.get_set(1) == "0"
    assert WebOps.get_swap(1) == "False"


# The player / character counts of boards 1/2 were the board's spinboxes
# and answered NotAvailable (503) headless until ADR-005 S3e-6. They are the
# state's now (AutonaActions.SetRoster): both hosts write the same roster --
# the slots, their character slots, the team names and crests a roster of
# one empties -- byte for byte (what the board's cards follow:
# tests/test_roster_flow.py).
ROSTER_OPERATIONS = {
    "players and a match": lambda n: WebOps.set_route(
        n, players=2, match="Final"),
    "characters": lambda n: WebOps.set_route(n, characters=2),
    "players and characters": lambda n: WebOps.set_route(
        n, players=3, characters=1),
    "back to one player": lambda n: (WebOps.set_route(n, players=2),
                                     WebOps.set_route(n, players=1)),
    "no players, then two": lambda n: (WebOps.set_route(n, players=0),
                                       WebOps.set_route(n, players=2)),
    "clear all": lambda n: (WebOps.set_route(n, players=3, characters=2),
                            WebOps.clear_all(n)),
    # A board with no player left keeps a characters per player for the
    # next ones, as its spinbox did: the one asked for meanwhile, else the
    # one it had (AutonaActions.EmptyRosterCharacters; the hosts' until
    # ADR-005 S4x).
    "no players, two characters, then two players": lambda n: (
        WebOps.set_route(n, players=0), WebOps.set_route(n, characters=2),
        WebOps.set_route(n, players=2)),
    "four characters, no players, then two": lambda n: (
        WebOps.set_route(n, characters=4), WebOps.set_route(n, players=0),
        WebOps.set_route(n, players=2)),
}


def _prepareRoster(n):
    """Team names and a match bar, the same on both hosts. Both LOSERS flags
    are written as they stand (False) straight into the state: a built
    board seeds team 1's and the headless skeleton neither, and the first
    write of one through core (_prepare's, or clear_all's reset) republishes
    that team's player names -- on one host only."""
    from src.core.Actions import AutonaActions
    actions = AutonaActions.instance
    with _state().SaveBlock():
        for team in (1, 2):
            _state().Set(f"score.{n}.team.{team}.losers", False)
        actions.SetTeamName(n, 1, "Alpha")
        actions.SetTeamName(n, 2, "Bravo")
        actions.SetMatchField(n, "match", "Winners Final")


def _roster(app, n):
    def get(key):
        return app.get(f"score.{n}.{key}")
    return {"teams": {team: {key: get(f"team.{team}.{key}")
                             for key in ("player", "teamName", "logo")}
                      for team in ("1", "2")},
            "match": get("match")}


@pytest.mark.parametrize("name", list(ROSTER_OPERATIONS))
def test_both_hosts_write_the_same_roster(autonaApp, monkeypatch, name):
    operation = ROSTER_OPERATIONS[name]

    autonaApp.ready(BOARD)
    _prepareRoster(BOARD)
    autonaApp.settle()
    WebOps.apply_changes(BOARD)
    autonaApp.settle()
    operation(BOARD)
    autonaApp.settle()
    desktop = json.dumps(_roster(autonaApp, BOARD), ensure_ascii=False)

    try:
        _goHeadless(autonaApp, monkeypatch)
        _prepareRoster(BOARD)
        autonaApp.settle()
        operation(BOARD)
        autonaApp.settle()
        headless = json.dumps(_roster(autonaApp, BOARD), ensure_ascii=False)
        assert not _state().HasPendingChanges(f"score.{BOARD}")
    finally:
        _dropHeadlessBoards(autonaApp)

    assert headless == desktop


@pytest.mark.parametrize("host", ["desktop", "headless"])
def test_an_emptied_board_gives_its_next_players_the_characters_it_keeps(
        autonaApp, monkeypatch, host):
    """players=0, characters=2, players=2: two players a team with two
    characters each -- and the characters a board had when its last player
    went, when nothing was asked for since -- as the two spinboxes had it.
    SetRoster alone would give them the default (3)."""
    if host == "desktop":
        autonaApp.ready(BOARD)
    else:
        _goHeadless(autonaApp, monkeypatch)
    try:
        def counts():
            autonaApp.settle()
            return [len(slot["character"]) for team in (1, 2)
                    for slot in (autonaApp.get(
                        f"score.{BOARD}.team.{team}.player") or {}).values()]

        WebOps.set_route(BOARD, players=0)
        assert counts() == []
        WebOps.set_route(BOARD, characters=2)
        assert counts() == []
        WebOps.set_route(BOARD, players=2)
        assert counts() == [2, 2, 2, 2]

        WebOps.set_route(BOARD, characters=5)
        WebOps.set_route(BOARD, players=0)
        WebOps.set_route(BOARD, players=1)
        assert counts() == [5, 5]
    finally:
        if host == "headless":
            _dropHeadlessBoards(autonaApp)


def _askPlayers(number):
    from src.core.Actions import AutonaActions
    return lambda n: AutonaActions.instance.SetPlayersPerTeam(n, number)


def _askCharacters(number):
    from src.core.Actions import AutonaActions
    return lambda n: AutonaActions.instance.SetCharactersPerPlayer(n, number)


# The board's two spinboxes asked the operations the Web's players /
# characters ask (AutonaActions.SetPlayersPerTeam / SetCharactersPerPlayer,
# ADR-005 S4x), and the characters a board with no player gives its next
# ones are one memory, core's -- the desktop's was the board's hidden
# spinbox and the headless host's its own dict, so a count asked for on one
# was not the other's. The spinboxes went in ADR-005 S4ac-3; the first of
# each pair is what they ran. (the board's input, the Web's)
ROSTER_SCRIPT = [
    (_askPlayers(0), lambda n: WebOps.set_route(n, players=0)),
    (_askCharacters(2), lambda n: WebOps.set_route(n, characters=2)),
    (_askPlayers(2), lambda n: WebOps.set_route(n, players=2)),
    (_askCharacters(4), lambda n: WebOps.set_route(n, characters=4)),
    (_askPlayers(0), lambda n: WebOps.set_route(n, players=0)),
    (_askPlayers(1), lambda n: WebOps.set_route(n, players=1)),
    (_askPlayers(0), lambda n: WebOps.set_route(n, players=0)),
    (_askCharacters(1), lambda n: WebOps.set_route(n, characters=1)),
    (_askPlayers(3), lambda n: WebOps.set_route(n, players=3)),
]


def _playRoster(app, pick):
    """The script, each step through `pick(index)`'s input; the roster after
    each."""
    rosters = []
    for index, (byBoard, byWeb) in enumerate(ROSTER_SCRIPT):
        pick(index, byBoard, byWeb)
        app.settle()
        rosters.append(json.dumps(_roster(app, BOARD), ensure_ascii=False))
    return rosters


def test_the_spinboxes_and_the_web_keep_one_memory(autonaApp, monkeypatch):
    def fresh():
        autonaApp.ready(BOARD)
        _prepareRoster(BOARD)
        autonaApp.settle()

    fresh()
    byBoard = _playRoster(autonaApp, lambda _i, input_, _web: input_(BOARD))

    fresh()
    mixed = _playRoster(autonaApp, lambda i, input_, web: (
        input_(BOARD) if i % 2 else web(BOARD)))
    assert mixed == byBoard

    fresh()
    mixed = _playRoster(autonaApp, lambda i, input_, web: (
        web(BOARD) if i % 2 else input_(BOARD)))
    assert mixed == byBoard

    try:
        _goHeadless(autonaApp, monkeypatch)
        _prepareRoster(BOARD)
        autonaApp.settle()
        headless = _playRoster(autonaApp, lambda _i, _input, web: web(BOARD))
    finally:
        _dropHeadlessBoards(autonaApp)
    assert headless == byBoard
    # Not a script of nothing: the counts the empty board kept reached the
    # players that came after it.
    assert [[len(slot["character"]) for slot in
             json.loads(step)["teams"]["1"]["player"].values()]
            for step in (byBoard[2], byBoard[5], byBoard[8])]         == [[2, 2], [4], [1, 1, 1]]


def test_the_board_gives_its_players_a_count_the_web_asked_for(autonaApp):
    """The count the Web asks for on a board with no player writes no
    state; the board's PLAYERS (what its spinbox ran until ADR-005 S4ac-3)
    reads core's memory."""
    autonaApp.ready(BOARD)
    WebOps.set_route(BOARD, players=0)
    WebOps.set_route(BOARD, characters=5)
    autonaApp.settle()

    _askPlayers(2)(BOARD)
    autonaApp.settle()
    assert [len(autonaApp.get(f"score.{BOARD}.team.{team}.player.{slot}"
                              ".character"))
            for team in (1, 2) for slot in (1, 2)] == [5, 5, 5, 5]


def test_the_hidden_spinbox_shows_the_count_core_keeps(autonaApp):
    """A count asked for again after the Web asked for another is a change:
    the board's hidden spinbox showed core's count so that it was (it went
    in ADR-005 S4ac-3, with what it ran: SetCharactersPerPlayer)."""
    from src.core.Actions import AutonaActions
    autonaApp.ready(BOARD)
    WebOps.set_route(BOARD, players=1, characters=2)
    WebOps.set_route(BOARD, players=0)
    autonaApp.settle()

    WebOps.set_route(BOARD, characters=5)
    AutonaActions.instance.SetTeamName(BOARD, 1, "Alpha")
    autonaApp.settle()

    _askCharacters(2)(BOARD)
    _askPlayers(1)(BOARD)
    autonaApp.settle()
    assert [len(autonaApp.get(f"score.{BOARD}.team.{team}.player.1"
                              ".character")) for team in (1, 2)] == [2, 2]


# The board host's ClearPlayers is the same in both shells since ADR-005
# S4x (the desktop's ran the board's CommandClearAll): the players emptied
# and the set loaded last forgotten. (The field being typed in and the
# cards' typed combo text it finished and dropped went with the Qt SCORE in
# ADR-005 S4ac-3, the hooks for them with the desktop's host in S4ad.)
@pytest.mark.parametrize("no_mains", [False, True])
def test_both_hosts_clear_the_players_to_the_same_state(
        autonaApp, monkeypatch, no_mains):
    from src.core.SetLoadService import SetLoadService
    from tests.fixtures.write_recording import WriteRecorder

    def fill():
        WebOps.set_route(BOARD, players=2, characters=2)
        for team in (1, 2):
            for slot in (1, 2):
                WebOps.update_player(BOARD, team, slot, {
                    "gamerTag": f"T{team}P{slot}", "prefix": "SP",
                    "twitter": "@x", "name": "Real"})
        _state().Set(f"score.{BOARD}.team.1.player.1.city", "Shibuya")
        SetLoadService(BOARD).lastSetSelected = "321"
        autonaApp.settle()

    autonaApp.ready(BOARD)
    _prepareRoster(BOARD)
    fill()
    with WriteRecorder() as onTheDesktop:
        WebOps.boardHost.ClearPlayers(BOARD, no_mains)
        autonaApp.settle()
    desktop = json.dumps(autonaApp.get(f"score.{BOARD}"), ensure_ascii=False)
    assert SetLoadService(BOARD).lastSetSelected is None
    assert onTheDesktop.sets

    try:
        _goHeadless(autonaApp, monkeypatch)
        _prepareRoster(BOARD)
        fill()
        with WriteRecorder() as headlessRun:
            WebOps.boardHost.ClearPlayers(BOARD, no_mains)
            autonaApp.settle()
        headless = json.dumps(autonaApp.get(f"score.{BOARD}"),
                              ensure_ascii=False)
        assert SetLoadService(BOARD).lastSetSelected is None
    finally:
        _dropHeadlessBoards(autonaApp)
    assert headlessRun.sets == onTheDesktop.sets
    assert headless == desktop


def test_headless_answers_the_counts_without_a_board(headless):
    # The headless fixture's boards have no slot yet: two players a side,
    # with the characters per player a new player gets on a board that has
    # none (core's default), then two characters each.
    assert WebOps.set_route(1, players=2, match="Final") == "OK"
    headless.settle()
    assert sorted(headless.get("score.1.team.1.player")) == ["1", "2"]
    assert sorted(headless.get("score.1.team.2.player")) == ["1", "2"]
    assert headless.get("score.1.match") == "Final"
    assert WebOps.set_route(1, characters=2) == "OK"
    headless.settle()
    assert [len(headless.get(f"score.1.team.{team}.player.{slot}.character"))
            for team in (1, 2) for slot in (1, 2)] == [2, 2, 2, 2]
    assert not _state().HasPendingChanges("score.1")


def test_the_headless_host_runs_one_operation_at_a_time():
    # One lock: an operation another request's thread asks for waits for
    # the one running. Re-entrant: an operation may run another (v1's
    # PATCH set runs set_route inside its own task).
    host = BoardHost()
    inside = threading.Event()
    release = threading.Event()
    order = []

    def first():
        order.append("first")
        inside.set()
        release.wait(5)
        host.Run(lambda: order.append("first, nested"))
        order.append("first, done")

    running = threading.Thread(target=host.Run, args=(first,))
    running.start()
    assert inside.wait(5)
    waiting = threading.Thread(
        target=host.Run, args=(lambda: order.append("second"),))
    waiting.start()
    waiting.join(0.3)
    try:
        assert waiting.is_alive()
        assert order == ["first"]
    finally:
        release.set()
        running.join(5)
        waiting.join(5)

    assert not running.is_alive() and not waiting.is_alive()
    assert order == ["first", "first, nested", "first, done", "second"]


def test_a_headless_clear_is_not_interleaved_with_another_request(
        headless, monkeypatch):
    # clear_all is several core calls in one save cycle; a swap asked for while it is between two of
    # them lands after the clear, not inside it.
    host = WebOps.boardHost
    midway = threading.Event()
    release = threading.Event()

    def resetCounts(board):   # the step between the reset and the players
        midway.set()
        release.wait(5)

    monkeypatch.setattr(host, "ResetCounts", resetCounts)
    state = _state()
    state.Set("score.1.team.1.player.1.name", "LEFT")
    headless.settle()

    clearing = threading.Thread(target=WebOps.clear_all, args=(1,))
    clearing.start()
    assert midway.wait(5)
    swapping = threading.Thread(target=WebOps.swap_teams, args=(1,))
    swapping.start()
    swapping.join(0.3)
    try:
        assert swapping.is_alive()
        assert not state.Get("score.1.teamsSwapped", False)
        assert state.Get("score.1.team.1.player.1.name") == "LEFT"
    finally:
        release.set()
        clearing.join(5)
        swapping.join(5)
    headless.settle()

    assert not clearing.is_alive() and not swapping.is_alive()
    assert state.Get("score.1.teamsSwapped") is True
    assert state.Get("score.1.team.1.player.1.name") == ""


def test_get_set_is_zero_headless_rather_than_refused(headless):
    # "0" is the answer for "no set loaded", and with no board none is --
    # the crew board included (the desktop's crew board has no set loader
    # and raises; headless there is nothing to ask).
    assert WebOps.get_set(2) == "0"
    assert WebOps.get_set(3) == "0"


# ── the 503 answers ──────────────────────────────────────────────────────

@pytest.fixture
def server(monkeypatch, tmp_path):
    """The real Flask app + Socket.IO server with no shell operations
    registered (the headless shell's, ADR-005 S3e-9), cwd = tmp_path."""
    from src.AutonaApiV1 import api_v1
    from src.AutonaWebServer import WebServer, _build_web_app
    from src.core import WebAccess
    from src.core.SettingsManager import SettingsManager

    monkeypatch.setattr(SettingsManager, "settings", {})
    monkeypatch.setattr(SettingsManager, "SaveSettings", lambda: None)
    monkeypatch.setattr(SettingsManager, "loadFailed", False)
    monkeypatch.setattr(WebAccess, "_token", None)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(WebOps, "openSetSelection", None)
    monkeypatch.setattr(WebOps, "renderThumbnail", None)
    monkeypatch.setattr(WebOps, "startImageRender", None)
    monkeypatch.setattr(WebServer, "_lan_hosts", ())
    monkeypatch.setattr(WebServer, "_refusals", WebAccess.RefusalLog())

    app, socketio = _build_web_app()
    app.register_blueprint(api_v1)
    monkeypatch.setattr(WebServer, "socketio", socketio)
    return app, socketio


def test_a_legacy_route_answers_503(server):
    app, _ = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"

    response = client.get("/scoreboard1-open-set")

    assert response.status_code == 503
    assert response.get_json() == UNAVAILABLE_BODY


def test_a_socketio_event_acks_the_503_body(server):
    app, socketio = server
    flask_client = app.test_client()
    flask_client.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    ws = socketio.test_client(app, flask_test_client=flask_client)
    ws.get_received()

    ack = ws.emit("open_set", json.dumps({"scoreboardNumber": "1"}),
                  callback=True)

    assert ack == UNAVAILABLE_BODY
    assert ws.get_received() == []


# What a web operation itself refuses -- NotAvailable for a board that is
# neither 1/2 nor the crew board, which no shell has: the same 503, as a
# route's answer and as an event's ack. Raised by the operations themselves
# since ADR-005 S4x (the board host's Widget(), which the desktop answered
# with a 500, is gone: test_a_board_no_shell_has_is_refused_by_both_hosts
# below); the player / character counts of boards 1/2 were refused too until
# ADR-005 S3e-6 (core's now: test_the_roster_routes_answer_headless below).
def test_a_legacy_route_a_web_operation_refuses_answers_503(
        server, monkeypatch):
    monkeypatch.setattr(WebOps, "boardHost", BoardHost())
    app, _ = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"

    response = client.get("/scoreboard4-swap-teams")

    assert response.status_code == 503
    assert response.get_json() == _no_such_board(4)


def test_a_socketio_event_a_web_operation_refuses_acks_the_503_body(
        server, monkeypatch):
    monkeypatch.setattr(WebOps, "boardHost", BoardHost())
    app, socketio = server
    flask_client = app.test_client()
    flask_client.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    ws = socketio.test_client(app, flask_test_client=flask_client)
    ws.get_received()

    ack = ws.emit("set", json.dumps({"scoreboardNumber": "4",
                                     "match": "Final"}), callback=True)

    assert ack == _no_such_board(4)
    assert ws.get_received() == []


# The counts of a board that has none -- neither 1/2 nor the crew board:
# refused before anything is written, as when the counts were the board's
# widgets, rather than answered OK having changed nothing. Nor does the
# board host remember characters for one.
def test_the_counts_of_a_board_without_any_answer_503(server, monkeypatch):
    host = BoardHost()
    monkeypatch.setattr(WebOps, "boardHost", host)
    app, socketio = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"

    for path, board in (("/scoreboard4-set?players=2", 4),
                        ("/scoreboard4-set?characters=2", 4),
                        ("/scoreboard4-set?players=0&match=Final", 4),
                        ("/scoreboard0-set?characters=1", 0)):
        response = client.get(path)
        assert response.status_code == 503, path
        assert response.get_json() == _no_such_board(board), path
    ws = socketio.test_client(app, flask_test_client=client)
    ws.get_received()
    ack = ws.emit("set", json.dumps({"scoreboardNumber": "4",
                                     "players": 2}), callback=True)
    assert ack == _no_such_board(4)
    assert _state().Get("score.4") is None
    assert _state().Get("score.0") is None

    # The characters per player kept for a board with no character slot are
    # core's since ADR-005 S4x, for boards 1/2 alone.
    from src.core.Actions import AutonaActions
    actions = AutonaActions.instance
    before = dict(actions._emptyCharacters)
    try:
        assert actions.SetCharactersPerPlayer(4, 2) is False
        assert actions.SetCharactersPerPlayer(3, 2) is False
        assert actions.SetPlayersPerTeam(0, 0) is False
        assert actions._emptyCharacters == before
    finally:
        actions._emptyCharacters.clear()
        actions._emptyCharacters.update(before)


# A board no shell has -- neither 1/2 nor the crew board -- is refused by the
# operations themselves, before anything is built or written: the same 503
# on both hosts (ADR-005 S4x). The desktop's host used to ask a board widget
# it does not have for one (BoardHost.Widget), and answered 500. The board's
# get, its statistics, its sets, a player from a tag and the shell's two
# operations answered 500 on both hosts until the S4x review (get read the
# None the board is; the rest raised as the crew board does), the shell's
# two only on the desktop (the headless one does not register them).
BOARDLESS_ROUTES = (
    "/scoreboard4-swap-teams", "/scoreboard4-get-swap",
    "/scoreboard4-reset-scores", "/scoreboard4-reset-match",
    "/scoreboard4-reset-players", "/scoreboard4-clear-all",
    "/scoreboard0-swap-teams", "/scoreboard0-reset-players",
    "/scoreboard4-get", "/scoreboard4-stats-recent-sets",
    "/scoreboard4-stats-upset-factor", "/scoreboard4-stats-last-sets-1",
    "/scoreboard4-stats-history-sets-1", "/scoreboard4-load-set?set=1001",
    "/scoreboard4-pull-stream",
    "/scoreboard4-load-player-from-tag-1-1?tag=Nobody",
    "/scoreboard4-open-set", "/scoreboard4-get-thumbnail-png",
    "/scoreboard0-get")
BOARDLESS_OPERATIONS = {
    "swap": WebOps.swap_teams, "get swap": WebOps.get_swap,
    "reset scores": WebOps.reset_scores, "reset match": WebOps.reset_match,
    "reset players": WebOps.reset_players, "clear all": WebOps.clear_all,
    "get": WebOps.get_scoreboard,
    "recent sets": WebOps.stats_recent_sets,
    "upset factor": WebOps.stats_upset_factor,
    "last sets": lambda board: WebOps.stats_last_sets(board, 1),
    "history sets": lambda board: WebOps.stats_history_sets(board, 1),
    "load set": lambda board: WebOps.load_set(board, "1001"),
    "pull stream": WebOps.pull_stream_set,
    "player from a tag": lambda board: WebOps.load_player_from_tag(
        board, "Nobody", 1, 1),
    "score": lambda board: WebOps.post_score(json.dumps(
        {"scoreboard": board, "team1score": 1})),
    "open set": WebOps.open_sets,
    "thumbnail": lambda board: WebOps.get_thumbnail(board, "png"),
}
BOARDLESS_EVENTS = {
    "swap_teams": {}, "load_set": {"set": "1001"}, "pull_stream": {},
    "stats_recent_sets": {}, "stats_upset_factor": {},
    "stats_last_sets": {"player": "1"}, "stats_history_sets": {"player": "1"},
    "load_player_from_tag": {"tag": "Nobody", "team": "1", "player": "1"},
    "open_set": {},
}


def _route_board(path):
    return int(re.match(r"/scoreboard(\d+)-", path).group(1))


@pytest.mark.parametrize("shell", ["desktop", "headless"])
def test_a_board_no_shell_has_is_refused_by_both_hosts(
        server, autonaApp, monkeypatch, shell):
    from tests.fixtures.write_recording import WriteRecorder

    if shell == "headless":
        monkeypatch.setattr(WebOps, "boardHost", BoardHost())
    else:
        assert type(WebOps.boardHost) is BoardHost
        # What bootstrap_gui() registers (the server fixture unregisters
        # them): the board is refused before the shell is asked.
        from src.AutonaShellOperations import AutonaShellOperations
        shell = AutonaShellOperations.instance
        monkeypatch.setattr(WebOps, "openSetSelection",
                            shell.OpenSetSelection)
        monkeypatch.setattr(WebOps, "renderThumbnail",
                            shell.RenderThumbnail)
    made = autonaApp.boardsNow()["made"]
    app, socketio = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"

    with WriteRecorder() as recorder:
        for path in BOARDLESS_ROUTES:
            response = client.get(path)
            assert (response.status_code, response.get_json()) == (
                503, _no_such_board(_route_board(path))), path
        response = client.post("/score", json={"scoreboard": 4,
                                               "team1score": 1})
        assert (response.status_code, response.get_json()) == (
            503, _no_such_board(4))
        for name, operation in BOARDLESS_OPERATIONS.items():
            with pytest.raises(NotAvailable, match="scoreboard 4 does not"):
                operation(4)
        ws = socketio.test_client(app, flask_test_client=client)
        ws.get_received()
        for event, message in BOARDLESS_EVENTS.items():
            assert ws.emit(event, json.dumps(
                dict(message, scoreboardNumber="4")),
                callback=True) == _no_such_board(4), event
        assert ws.emit("score", json.dumps({"scoreboard": 4}),
                       callback=True) == _no_such_board(4)
        assert ws.get_received() == []
        autonaApp.settle()

    assert recorder.sets == []
    assert autonaApp.boardsNow()["made"] == made
    assert _state().Get("score.4") is None
    assert _state().Get("score.0") is None


def test_no_board_host_has_a_widget_any_more():
    # What the operations used to reach the board widgets through
    # (ADR-005 S4x): gone, with the memory of the characters per player of
    # an empty board (core's). The desktop's own host went in S4ad, with
    # the hooks it and the headless one had for the Qt SCORE's widgets
    # (empty since S4ac-3): one BoardHost for both shells.
    import src.AutonaWebOperations as module
    for name in ("Widget", "EmptyRosterCharacters",
                 "KeepEmptyRosterCharacters", "Prepare", "Built",
                 "CommitEdit", "DiscardTypedText", "PlayerLoaded"):
        assert not hasattr(BoardHost, name), name
    assert not hasattr(module, "DesktopBoardHost")
    assert not hasattr(module, "gui_thread_sync")


# What answered 503 until ADR-005 S3e-6 (the board host's NotAvailable):
# the player / character counts of boards 1/2, through every route. Core's
# now (test_both_hosts_write_the_same_roster above).
def test_the_roster_routes_answer_headless(server, autonaApp, monkeypatch):
    app, socketio = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    _goHeadless(autonaApp, monkeypatch)
    try:
        for path in ("/scoreboard1-set?players=2",
                     "/scoreboard2-set?characters=2"):
            response = client.get(path)
            assert response.status_code == 200, path
            assert response.get_data(as_text=True) == "OK", path
        response = client.patch("/api/v1/scoreboards/2/set",
                                json={"players": 3})
        assert response.status_code == 200, response.get_json()
        ws = socketio.test_client(app, flask_test_client=client)
        ws.get_received()
        ws.emit("set", json.dumps({"scoreboardNumber": "1",
                                   "characters": 1}))
        answers = [event["args"] for event in ws.get_received()
                   if event["name"] == "set"]
        autonaApp.settle()

        assert answers == [["OK"]]
        assert sorted(autonaApp.get("score.1.team.1.player")) == ["1", "2"]
        assert [len(slot["character"]) for team in (1, 2) for slot
                in autonaApp.get(f"score.1.team.{team}.player").values()] \
            == [1, 1, 1, 1]
        assert sorted(autonaApp.get("score.2.team.2.player")) \
            == ["1", "2", "3"]
        assert [len(autonaApp.get(f"score.2.team.1.player.{slot}.character"))
                for slot in (1, 2, 3)] == [2, 2, 2]
    finally:
        _dropHeadlessBoards(autonaApp)


# What answered 503 until ADR-005 S3e-2: the crew board's operations and the
# caster line-up's are core's now, and answer headless through the routes
# too (what they write: tests/test_crew_operations.py and
# tests/test_commentary_service.py, against the widgets' recordings).
ANSWERED_ROUTES = [
    ("/scoreboard3-crew-member1-1-stockdown", "OK"),
    ("/scoreboard3-crew-active2-3", "OK"),
    ("/scoreboard3-swap-teams", "OK"),
    ("/scoreboard3-get-swap", "True"),
    ("/scoreboard3-set?players=4&match=Final", "OK"),
    ("/scoreboard3-reset-scores", "OK"),
    ("/load-commentator-from-tag-12?tag=Nobody", "ERROR"),
]


def test_the_crew_and_caster_routes_answer_headless(server, headless):
    app, _ = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"

    for path, answer in ANSWERED_ROUTES:
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.get_data(as_text=True) == answer, path
    response = client.post("/update-commentary-3", json={"gamerTag": "Cast"})
    assert response.get_data(as_text=True) == "OK"
    headless.settle()

    assert headless.get("score.3.team.2.player.1.stock") == 3   # reset
    assert headless.get("score.3.team.1.activeMember") == "0"
    assert headless.get("score.3.team.1.memberNum") == 4
    assert headless.get("score.3.match") == "Final"
    assert headless.get("commentary.3.name") == "Cast"


# No /api/v1 operation answers 503 any more. /api/v1/bracket:refresh did
# until ADR-005 S3e-8 (the Top 8 import is core's now:
# tests/test_top8_refresh.py), /api/v1/scoreboards/{n}/stats:refresh until
# S3e-5 (the statistics are core's: test_the_stats_routes_answer_headless
# below), and :load-set / :pull-stream until S3e-7 (set loading and
# following are core's: tests/test_set_follow.py, where :pull-stream
# without a channel answers NOT_READY).


def _headlessPlayers(autonaApp, monkeypatch, playerDB):
    _goHeadless(autonaApp, monkeypatch)
    playerDB.players["SP ALPHA"] = dict(_PLAYER)


def test_the_player_routes_answer_headless(server, autonaApp, monkeypatch,
                                           playerDB):
    """They answered 503 until ADR-005 S3e-4. The bodies are the ones the
    desktop answers: v1's envelope (404 for a slot the state does not
    have), the legacy routes' "OK" / "ERROR" / "No tag provided"."""
    app, _ = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    _headlessPlayers(autonaApp, monkeypatch, playerDB)
    try:
        response = client.patch("/api/v1/scoreboards/1/teams/1/players/1",
                                json={"gamerTag": "V1", "prefix": "P"})
        assert response.status_code == 200, response.get_json()
        assert response.get_json()["ok"] is True
        response = client.patch("/api/v1/scoreboards/1/teams/1/players/2",
                                json={"gamerTag": "V1"})
        assert response.status_code == 404
        assert response.get_json()["error"]["code"] == "NOT_FOUND"
        assert client.patch("/api/v1/scoreboards/1/teams/1/players/1",
                            json={}).status_code == 200

        response = client.post("/scoreboard1-update-team-2-1",
                               json={"gamerTag": "LEGACY"})
        assert response.get_data(as_text=True) == "OK"
        response = client.post("/scoreboard1-update-team-2-5",
                               json={"gamerTag": "NOWHERE"})
        assert response.get_data(as_text=True) == "OK"
        autonaApp.settle()
        assert autonaApp.get("score.1.team.2.player.1.name") == "LEGACY"

        for path, answer in (
                ("/scoreboard1-load-player-from-tag-2-1?tag=alpha", "OK"),
                ("/scoreboard1-load-player-from-tag-2-1?tag=nobody",
                 "ERROR"),
                ("/scoreboard1-load-player-from-tag-2-1", "No tag provided")):
            response = client.get(path)
            assert response.status_code == 200, path
            assert response.get_data(as_text=True) == answer, path
        autonaApp.settle()

        assert autonaApp.get("score.1.team.1.player.1.mergedName") == "P | V1"
        assert autonaApp.get("score.1.team.2.player.1.name") == "ALPHA"
        assert _state().GetCommitted("score.1.team.2.player.1.id") == 7
    finally:
        _dropHeadlessBoards(autonaApp)


def test_the_player_events_emit_their_answer_headless(
        server, autonaApp, monkeypatch, playerDB):
    app, socketio = server
    flask_client = app.test_client()
    flask_client.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    _headlessPlayers(autonaApp, monkeypatch, playerDB)
    try:
        ws = socketio.test_client(app, flask_test_client=flask_client)
        ws.get_received()

        ws.emit("update_team", json.dumps({
            "scoreboardNumber": "1", "team": "1", "player": "1",
            "gamerTag": "SOCKET"}))
        for tag in ("alpha", "nobody", None):
            message = {"scoreboardNumber": "1", "team": "2", "player": "1"}
            if tag is not None:
                message["tag"] = tag
            ws.emit("load_player_from_tag", json.dumps(message))
        answers = [(event["name"], event["args"])
                   for event in ws.get_received()
                   if event["name"] in ("update_team",
                                        "load_player_from_tag")]
        autonaApp.settle()

        assert answers == [
            ("update_team", ["OK"]),
            ("load_player_from_tag", ["OK"]),
            ("load_player_from_tag", ["ERROR"]),
            ("load_player_from_tag", ["No tag provided"]),
        ]
        assert autonaApp.get("score.1.team.1.player.1.name") == "SOCKET"
        assert autonaApp.get("score.1.team.2.player.1.name") == "ALPHA"
    finally:
        _dropHeadlessBoards(autonaApp)


# ── the statistics headless (ADR-005 S3e-5) ──────────────────────────────

def _twoPlayers():
    """Board 1's two sides, loaded through the Web's player edit."""
    assert WebOps.update_player(1, 1, 1, {
        "gamerTag": "ONE", "id": [1, 10], "seed": 1}) is True
    assert WebOps.update_player(1, 2, 1, {
        "gamerTag": "TWO", "id": [2, 20], "seed": 5}) is True


def test_headless_asks_for_the_statistics_a_swap_and_a_clear_call_for(
        autonaApp, monkeypatch, playerDB):
    """What the desktop's board asked for after a swap / move / clear --
    once the event loop was back, once per operation -- is the operation's
    since ADR-005 S3e-5, so the headless shell asks too; the upset factor
    is recalculated inside the operation, as on the desktop."""
    from src.core.StatsService import StatsService
    from tests.fixtures.stats.spies import FakeFetcher
    fetcher = FakeFetcher()
    monkeypatch.setattr(StatsService, "fetcher", fetcher)
    _goHeadless(autonaApp, monkeypatch)
    videogame = autonaApp.get("provider_videogame")
    _state().Set("provider_videogame", {"id": 1386, "name": "G"})
    try:
        _twoPlayers()
        autonaApp.settle()
        assert autonaApp.get("score.1.upset_factor") == 4
        assert autonaApp.get("score.1.recent_sets") == {
            "state": "loading", "sets": []}
        fetcher.requests.clear()

        assert WebOps.swap_teams(1) == "OK"
        autonaApp.settle()
        assert fetcher.asked() == []          # not inside the operation
        fetcher.runLater()
        assert fetcher.asked() == [
            ("recent_sets", ([2, 20], [1, 10], 1386)),
            ("last_sets", ([2, 20], 1)),
            ("history_sets", ([2, 20], 1, 1386)),
            ("last_sets", ([1, 10], 2)),
            ("history_sets", ([1, 10], 2, 1386)),
        ]
        assert autonaApp.get("score.1.upset_factor") == 4
        # The head-to-head answers: written (the same two players).
        fetcher.answer(0, {"request_time": 7, "sets": ["H2H"]})
        assert autonaApp.get("score.1.recent_sets.sets") == ["H2H"]
        fetcher.requests.clear()

        # A clear: no player left to fetch for -- the statistics are
        # emptied rather than left showing the previous pairing.
        assert WebOps.clear_all(1) == "OK"
        fetcher.runLater()
        autonaApp.settle()
        assert fetcher.asked() == []
        assert autonaApp.get("score.1.recent_sets") == {
            "state": "done", "sets": []}
        assert autonaApp.get("score.1.last_sets") == {"1": {}, "2": {}}
        assert autonaApp.get("score.1.history_sets") == {"1": {}, "2": {}}
        assert autonaApp.get("score.1.upset_factor") == 0
    finally:
        if videogame is None:
            _state().Unset("provider_videogame")
        else:
            _state().Set("provider_videogame", videogame)
        _dropHeadlessBoards(autonaApp)


STATS_ROUTES = [
    "/scoreboard1-stats-recent-sets",
    "/scoreboard1-stats-upset-factor",
    "/scoreboard1-stats-last-sets-both",
    "/scoreboard1-stats-history-sets-1",
]


def test_the_stats_routes_answer_headless(server, autonaApp, monkeypatch,
                                          playerDB):
    """They answered 503 until ADR-005 S3e-5 (and v1's stats:refresh too).
    No tournament is loaded here: the head-to-head settles as "done", the
    upset factor is the seeds' -- the bodies are the desktop's."""
    app, socketio = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    _goHeadless(autonaApp, monkeypatch)
    try:
        _twoPlayers()
        autonaApp.settle()
        _state().Set("score.1.upset_factor", None)
        _state().Set("score.1.recent_sets", None)

        for path in STATS_ROUTES:
            response = client.get(path)
            assert response.status_code == 200, path
            assert response.get_data(as_text=True) == "OK", path
        autonaApp.settle()
        assert autonaApp.get("score.1.upset_factor") == 4
        assert autonaApp.get("score.1.recent_sets") == {
            "state": "done", "sets": []}

        _state().Set("score.1.upset_factor", None)
        response = client.post("/api/v1/scoreboards/1/stats:refresh",
                               json={})
        assert response.status_code == 200, response.get_json()
        assert response.get_json()["ok"] is True
        assert autonaApp.get("score.1.upset_factor") == 4

        ws = socketio.test_client(
            app, flask_test_client=client)
        ws.get_received()
        ws.emit("stats_upset_factor", json.dumps({"scoreboardNumber": "1"}))
        answers = [event["args"] for event in ws.get_received()
                   if event["name"] == "stats_upset_factor"]
        assert answers == [["OK"]]

        # The crew board has no statistics: the legacy routes' 500, v1's
        # 400 (require_board_12), as on the desktop.
        assert client.get(
            "/scoreboard3-stats-recent-sets").status_code == 500
        response = client.post("/api/v1/scoreboards/3/stats:refresh",
                               json={})
        assert response.status_code == 400
    finally:
        _dropHeadlessBoards(autonaApp)


_LAST_SET = {
    "winnerId": 1, "fullRoundText": "Winners Final",
    "entrant1Score": 3, "entrant2Score": 1,
    "phaseGroup": {"displayIdentifier": "1", "phase": {"name": "Top 8"}},
    "slots": [
        {"initialSeedNum": 1, "entrant": {"participants": [{"player": {
            "id": 1, "prefix": "SP", "gamerTag": "ONE"}}]}},
        {"initialSeedNum": 4, "entrant": {"participants": [{"player": {
            "id": 3, "prefix": None, "gamerTag": "THREE"}}]}},
    ]}


def test_headless_statistics_from_a_request_thread_to_the_state(
        server, autonaApp, monkeypatch, playerDB):
    """All the way, headless, with only the network faked: a request on a
    thread of its own (the server's) asks through the route, WebOps and
    StatsService; the fetcher bootstrap registered (AutonaStatsUtil) hands
    it to the tournament provider adapter, whose job (the task executor's,
    ADR-005 S3f-2) runs the real Start.gg provider's query and parse; the
    answer is written on the main thread (ADR-005 S3e-5 review)."""
    from src.AutonaStatsUtil import AutonaStatsUtil
    from src.AutonaTournamentDataProvider import         AutonaTournamentDataProvider
    from src.core.StatsService import StatsService
    from src.core.TaskExecutor import TaskExecutor
    from src.TournamentDataProvider.StartGGDataProvider import         StartGGDataProvider

    assert isinstance(StatsService.fetcher, AutonaStatsUtil)
    app, _ = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    _goHeadless(autonaApp, monkeypatch)
    adapter = AutonaTournamentDataProvider.instance
    try:
        # The players first, with no tournament loaded: nothing is fetched.
        monkeypatch.setattr(adapter, "provider", None)
        _twoPlayers()
        autonaApp.settle()

        startgg = StartGGDataProvider(
            "https://www.start.gg/tournament/t/event/e", adapter)
        queries = []

        def query(url=None, type=None, headers={}, jsonParams=None,
                  params=None):
            # The network: the one thing faked.
            queries.append((threading.current_thread(),
                            jsonParams.get("operationName"),
                            jsonParams.get("variables")))
            if jsonParams.get("operationName") != "PlayerLastSetsQuery":
                return {}
            return {"data": {"event": {"sets": {"nodes": [_LAST_SET]}}}}

        monkeypatch.setattr(startgg, "QueryRequests", query)
        monkeypatch.setattr(adapter, "provider", startgg)
        writes = []
        update = StatsService.UpdateLastSets

        def recording(self, data):
            writes.append(threading.current_thread())
            return update(self, data)

        monkeypatch.setattr(StatsService, "UpdateLastSets", recording)

        answers = []
        request = threading.Thread(target=lambda: answers.append(
            client.get("/scoreboard1-stats-last-sets-1")))
        request.start()
        request.join(10)
        assert [(r.status_code, r.get_data(as_text=True))
                for r in answers] == [(200, "OK")]

        deadline = time.monotonic() + 10
        while not writes and time.monotonic() < deadline:
            autonaApp.settle()
            time.sleep(0.02)
        assert TaskExecutor.instance.drain(10)
        autonaApp.settle()

        assert [(name, variables) for _, name, variables in queries] == [
            ("PlayerLastSetsQuery",
             {"eventSlug": "tournament/t/event/e", "playerID": 1})]
        worker = queries[0][0]
        assert worker not in (threading.main_thread(), request)
        assert writes == [threading.main_thread()]
        sets = autonaApp.get("score.1.last_sets.1")
        assert list(sets) == ["1"]
        assert {key: value for key, value in sets["1"].items()
                if key != "round_name"} == {
            "phase_id": "", "phase_name": "Top 8",
            "player_score": 3, "player_seed": 1, "player_team": "SP",
            "player_name": "ONE", "oponent_score": 1, "oponent_seed": 4,
            "oponent_team": None, "oponent_name": "THREE"}
    finally:
        TaskExecutor.instance.drain(10)
        _dropHeadlessBoards(autonaApp)


# ── the shell operations (ADR-005 S3e-9) ────────────────────────────────
#
# Opening a board's set selection and rendering its thumbnail are the
# desktop's windows' work: the desktop registers its shell operations'
# (bootstrap_gui(); the scoreboard dock's until ADR-005 S4y), the headless
# shell nothing, and the operation answers NotAvailable (503). They were the
# web server's actions class until then, handed in by the desktop window and
# None headless.

def test_the_shell_operations_are_refused_without_a_shell_that_has_them(
        monkeypatch):
    monkeypatch.setattr(WebOps, "openSetSelection", None)
    monkeypatch.setattr(WebOps, "renderThumbnail", None)
    monkeypatch.setattr(WebOps, "startImageRender", None)

    with pytest.raises(NotAvailable):
        WebOps.open_sets("1")
    with pytest.raises(NotAvailable):
        WebOps.get_thumbnail("1", "png")
    with pytest.raises(NotAvailable):
        WebOps.start_image_render("thumbnail", ({}, {}, {}), lambda *_: None)
    with pytest.raises(NotAvailable):
        WebOps.preview_thumbnail()
    with pytest.raises(NotAvailable):
        WebOps.generate_thumbnail()
    with pytest.raises(NotAvailable):
        WebOps.preview_result()
    with pytest.raises(NotAvailable):
        WebOps.generate_result()

    calls = []
    monkeypatch.setattr(WebOps, "openSetSelection",
                        lambda n: calls.append(("open", n)) or "OK")
    monkeypatch.setattr(WebOps, "renderThumbnail",
                        lambda n, f: calls.append(("thumb", n, f)) or "/t.jpg")
    assert WebOps.open_sets("2") == "OK"
    assert WebOps.get_thumbnail("1", "jpg") == "/t.jpg"
    assert calls == [("open", "2"), ("thumb", "1", "jpg")]


def test_concurrent_thumbnail_requests_render_one_at_a_time(monkeypatch):
    """Two requests' threads at once: the second waits for the first's
    render rather than queueing its task onto the GUI thread, where it would
    run inside the first's nested event loop (renderSync) and nest another;
    each gets its own answer."""
    active = [0]
    peak = [0]
    count = threading.Lock()
    entered = threading.Event()
    release = threading.Event()

    def render(board, file_format):
        with count:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        entered.set()
        release.wait(5)
        time.sleep(0.02)
        with count:
            active[0] -= 1
        return f"/thumb-{board}.{file_format}"

    monkeypatch.setattr(WebOps, "renderThumbnail", render)
    answers = {}

    def request(board):
        answers[board] = WebOps.get_thumbnail(board, "png")

    workers = [threading.Thread(target=request, args=(board,))
               for board in (1, 2)]
    for worker in workers:
        worker.start()
    try:
        assert entered.wait(5)
        time.sleep(0.2)   # the other request has reached the lock by now
        assert active[0] == 1
    finally:
        release.set()
        for worker in workers:
            worker.join(5)

    assert not any(worker.is_alive() for worker in workers)
    assert peak[0] == 1
    assert answers == {1: "/thumb-1.png", 2: "/thumb-2.png"}
    assert not WebOps._thumbnailDrawLock.locked()


def test_a_thumbnail_request_refused_at_shutdown_releases_the_lock(
        monkeypatch):
    from src.Helpers.AutonaQtHelper import GuiMarshalAborted

    def render(board, file_format):
        raise GuiMarshalAborted("shutting down")

    monkeypatch.setattr(WebOps, "renderThumbnail", render)
    outcome = {}

    def request():
        try:
            WebOps.get_thumbnail(1, "png")
        except NotAvailable as error:
            outcome["error"] = error

    worker = threading.Thread(target=request)
    worker.start()
    worker.join(5)

    assert not worker.is_alive()
    assert isinstance(outcome.get("error"), NotAvailable)
    assert not WebOps._thumbnailDrawLock.locked()


def test_a_thumbnail_request_at_shutdown_is_refused_without_the_lock(
        monkeypatch):
    """Once the app is shutting down the request answers 503 at once, even
    while another request holds the draw lock."""
    import types
    monkeypatch.setattr(WebOps, "QCoreApplication",
                        types.SimpleNamespace(instance=lambda: object()))
    monkeypatch.setattr(WebOps.AutonaQtHelper, "in_gui_thread",
                        lambda: False)
    monkeypatch.setattr(WebOps.AutonaQtHelper, "gui_unavailable_reason",
                        lambda: "shutting down")
    rendered = []
    monkeypatch.setattr(WebOps, "renderThumbnail",
                        lambda board, file_format: rendered.append(board))
    outcome = {}

    def request():
        try:
            WebOps.get_thumbnail(1, "png")
        except NotAvailable as error:
            outcome["error"] = error

    assert WebOps._thumbnailDrawLock.acquire(timeout=5)
    try:
        worker = threading.Thread(target=request)
        worker.start()
        worker.join(5)
        assert not worker.is_alive()
    finally:
        WebOps._thumbnailDrawLock.release()

    assert isinstance(outcome.get("error"), NotAvailable)
    assert rendered == []


def test_a_thumbnail_on_the_gui_thread_does_not_take_the_lock(monkeypatch):
    """On the GUI thread the render runs without the lock: a request's
    thread holding it waits for that thread, so waiting for the lock there
    would deadlock."""
    monkeypatch.setattr(WebOps.AutonaQtHelper, "in_gui_thread", lambda: True)
    monkeypatch.setattr(WebOps, "renderThumbnail",
                        lambda board, file_format: "/t.png")
    answers = []
    assert WebOps._thumbnailDrawLock.acquire(timeout=5)
    try:
        worker = threading.Thread(
            target=lambda: answers.append(WebOps.get_thumbnail(1, "png")))
        worker.start()
        worker.join(5)
        assert not worker.is_alive()
    finally:
        WebOps._thumbnailDrawLock.release()

    assert answers == ["/t.png"]


def test_the_desktop_shell_operations_run_on_the_gui_thread(autonaApp,
                                                            monkeypatch):
    """What bootstrap_gui() registered: AutonaShellOperations' (ADR-005 S4y;
    the scoreboard dock's until then), run on the GUI thread while the
    request's thread waits for the answer -- the SCORE page asked to open
    its set selection before "OK" (it used to be queued for later: the
    request's thread emitted the board's signal; the Qt window it opened
    went in ADR-005 S4ac-3), the thumbnail's absolute path (its .jpg sibling
    for "jpg"), None when none was made."""
    from src.AutonaShellOperations import AutonaShellOperations
    from src.Helpers.AutonaQtHelper import in_gui_thread
    shell = AutonaShellOperations.instance
    assert WebOps.openSetSelection == shell.OpenSetSelection
    assert WebOps.renderThumbnail == shell.RenderThumbnail
    assert WebOps.startImageRender == shell.StartImageRender
    autonaApp.ready(1)
    main = _MainWindow()
    monkeypatch.setattr(shell, "_parent", main)
    calls = []
    thumbnail = os.path.join("out", "thumbnails", "board.png")

    def generate(board):
        calls.append(("thumbnail", in_gui_thread(), board))
        return thumbnail

    monkeypatch.setattr(shell, "DrawThumbnail", generate)

    answers = []

    def request():
        answers.append(WebOps.open_sets("1"))
        answers.append(len(main.asked))   # opened before the answer
        answers.append(WebOps.get_thumbnail("1", "png"))
        answers.append(WebOps.get_thumbnail("1", "jpg"))

    worker = threading.Thread(target=request)
    worker.start()
    deadline = time.monotonic() + 10
    while worker.is_alive() and time.monotonic() < deadline:
        autonaApp.settle()
        time.sleep(0.01)
    worker.join(1)

    assert not worker.is_alive()
    assert answers == [
        "OK", 1, os.path.abspath(thumbnail),
        os.path.abspath(os.path.join("out", "thumbnails", "board.jpg"))]
    assert main.asked == [(1, True)]
    assert calls == [("thumbnail", True, 1),
                     ("thumbnail", True, 1)]

    monkeypatch.setattr(shell, "DrawThumbnail", lambda board: None)
    assert WebOps.get_thumbnail("1", "png") is None


# The desktop's shell operations as the Web reaches them: the routes'
# answers (the thumbnail sent as the image it is, under the type the route
# names), the Socket.IO event's emitted "OK", and what has no window or
# thumbnail -- the crew board, a board that is none -- the 500 it always
# was.
def test_the_desktop_shell_operations_answer_through_the_routes(
        server, autonaApp, monkeypatch, tmp_path):
    from src.AutonaShellOperations import AutonaShellOperations
    shell = AutonaShellOperations.instance
    monkeypatch.setattr(WebOps, "openSetSelection", shell.OpenSetSelection)
    monkeypatch.setattr(WebOps, "renderThumbnail", shell.RenderThumbnail)
    app, socketio = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    autonaApp.ready(1)
    main = _MainWindow()
    monkeypatch.setattr(shell, "_parent", main)
    png = tmp_path / "thumbnails" / "board.png"
    png.parent.mkdir()
    png.write_bytes(b"\x89PNG\r\n\x1a\n-the-png")
    jpg = png.with_suffix(".jpg")
    jpg.write_bytes(b"\xff\xd8\xff-the-jpg")
    monkeypatch.setattr(shell, "DrawThumbnail", lambda board: str(png))

    response = client.get("/scoreboard1-open-set")
    assert (response.status_code, response.get_data(as_text=True)) == (
        200, "OK")
    assert main.asked == [(1, True)]

    for fileFormat, image in (("png", png), ("jpg", jpg)):
        response = client.get(f"/scoreboard1-get-thumbnail-{fileFormat}")
        try:
            assert response.status_code == 200
            assert response.headers["Content-Type"] == f"image/{fileFormat}"
            assert response.get_data() == image.read_bytes()
        finally:
            response.close()

    # An unknown format echoes the URL piece: as text/plain (never HTML), the
    # words and the 200 unchanged.
    response = client.get("/scoreboard1-get-thumbnail-%3Cimg%20src%3Dx%3E",
                          headers={"Sec-Fetch-Site": "none"})
    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith("text/plain")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.get_data(as_text=True) == (
        "File format <img src=x> not recognized")

    # The failure answer is plain text too.
    monkeypatch.setattr(WebOps, "renderThumbnail", lambda n, f: None)
    response = client.get("/scoreboard1-get-thumbnail-png")
    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith("text/plain")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert b"An error has occured" in response.get_data()
    monkeypatch.setattr(WebOps, "renderThumbnail", shell.RenderThumbnail)

    ws = socketio.test_client(app, flask_test_client=client)
    ws.get_received()
    ack = ws.emit("open_set", json.dumps({"scoreboardNumber": "1"}),
                  callback=True)
    assert ack != UNAVAILABLE_BODY
    assert [(item["name"], item["args"]) for item in ws.get_received()] == [
        ("open_set", ["OK"])]
    assert main.asked == [(1, True)] * 2
    ws.disconnect()

    # The crew board has no set window nor thumbnail: the 500 it always
    # answered -- and it is not made for that (ADR-005 S4y: the dock built
    # it first). A board no shell has is refused before the shell is asked
    # (the ADR-005 S4x review; the desktop's window answered 500 for it).
    from src.core.Actions import AutonaActions
    for path in ("/scoreboard3-open-set", "/scoreboard3-get-thumbnail-png"):
        assert client.get(path).status_code == 500, path
    assert not AutonaActions.instance.BoardEnsured(3)
    assert main.asked == [(1, True)] * 2
    for path in ("/scoreboard4-open-set", "/scoreboard4-get-thumbnail-png"):
        response = client.get(path)
        assert (response.status_code, response.get_json()) == (
            503, _no_such_board(4)), path
    autonaApp.settle()


def test_the_window_hands_itself_to_the_shell():
    """What opens the SCORE page's set selection is the shell's
    (AutonaShellOperations, ADR-005 S4y), through the main window: the
    Window hands itself over (UiMounted) once, as it builds. Until ADR-005
    S4ac-3 it did so before it built the board widgets it showed (pinned
    here then), when the Qt set windows parented to it were built there.
    src/Autona.py is the app's start: read, not imported (pitfalls
    #1)."""
    import ast

    source = (Path(WebOps.__file__).parent / "Autona.py").read_text(
        encoding="utf-8")
    window = next(node for node in ast.parse(source).body
                  if isinstance(node, ast.ClassDef) and node.name == "Window")
    buildUi = next(node for node in window.body
                   if isinstance(node, ast.FunctionDef)
                   and node.name == "_BuildUi")
    calls = [ast.unparse(node) for node in ast.walk(buildUi)
             if isinstance(node, ast.Call)]
    assert calls.count(
        "AutonaShellOperations.instance.UiMounted(self)") == 1


def test_the_thumbnail_builds_no_board(autonaApp, monkeypatch):
    """The legacy thumbnail is core's ThumbnailService.DrawBoard with the
    desktop's synchronous draw (ADR-005 S4y): it reads the state, so an
    unbuilt board is drawn as it is and stays unbuilt -- the dock built it
    first, seeding it (a board made by the thumbnail lost what was written
    to it unbuilt) and turning polling off. The files are the encoder's
    (what QPixmap.save() writes); the renderer is stood in for."""
    import src.AutonaShellOperations as shellModule
    from qtpy.QtGui import QColor, QImage
    from src.core.Actions import AutonaActions
    from src.core.SettingsManager import SettingsManager

    autonaApp._dropBoard(2)
    polling = SettingsManager.Get("general.disable_autoupdate", True)
    game = copy.deepcopy(_state().Get("game"))
    SettingsManager.Set("general.disable_autoupdate", False)
    with _state().SaveBlock():
        _state().Set("game", {"codename": "tgame", "name": "T"})
        _state().Set("score.2.team.1.player.1.name", "Alpha")
        _state().Set("score.2.team.2.player.1.name", "Bravo")
    autonaApp.settle()
    image = QImage(64, 36, QImage.Format.Format_RGB32)
    image.fill(QColor(10, 200, 30))
    drawn = []

    def draw(payload):
        drawn.append(payload[1]["scoreboardNumber"])
        return shellModule._ImageEncoder(image)

    monkeypatch.setattr(shellModule, "DrawThumbnailNow", draw)
    output = autonaApp.dir / "out" / "thumbnails"
    # The templates are the catalog's thumbnail packages (ADR-007 T1): the
    # shipped ones, in the runtime's layout/ for this test.
    packages = template_packages.Install(autonaApp.dir / "layout",
                                         template_packages.THUMBNAIL_FOLDERS)
    try:
        path = WebOps.get_thumbnail("2", "png")
        jpg = WebOps.get_thumbnail("2", "jpg")

        assert drawn == [2, 2]
        assert Path(path).name.startswith("Alpha-vs-Bravo-")
        assert Path(path).read_bytes() == shellModule._EncodeImage(
            image, "PNG")
        assert Path(jpg).read_bytes() == shellModule._EncodeImage(
            image, "JPG")
        assert not AutonaActions.instance.BoardEnsured(2)
        assert "score.2" not in autonaApp.state.heldPrefixes
        assert SettingsManager.Get("general.disable_autoupdate") is False
    finally:
        SettingsManager.Set("general.disable_autoupdate", polling)
        remove_tree(output)
        for folder in packages:
            remove_tree(folder)
        with _state().SaveBlock():
            _state().Unset("score.2")
            if game is None:
                _state().Unset("game")
            else:
                _state().Set("game", game)
        autonaApp.settle()


# ── on the SCORE page, its dialog (ADR-005 S4ab-2) ───────────────────────
#
# The legacy open-set opens the SCORE page's set selection dialog
# (Window.OpenPanel: the window brought to the front on SCORE; then the
# host it hands back is asked, OpenScoreSets) -- for the board of the format
# only (the page shows no other; the owner's call, 2026-11-11). The answer
# is the "OK" of before. The Qt window it opened instead on the way back to
# the Qt panel went in ADR-005 S4ac-3.

class _MainWindow:
    """What the shell asks of the main window (src/Autona.py's Window, which
    cannot be imported: pitfalls #1) and of the shared view's host it
    hands back: the page shown, then the set selection asked, each with
    whether it ran on the GUI thread."""

    def __init__(self):
        from src.Helpers.AutonaQtHelper import in_gui_thread
        self.asked = []
        self.opened = []
        self._inGui = in_gui_thread

    def OpenPanel(self, name):
        self.opened.append((name, self._inGui()))
        return self

    def OpenScoreSets(self, board):
        self.asked.append((board, self._inGui()))


def test_on_the_score_page_the_legacy_open_set_asks_the_page(
        server, autonaApp, monkeypatch):
    from loguru import logger
    from src.AutonaShellOperations import AutonaShellOperations
    from src.core.Actions import AutonaActions
    shell = AutonaShellOperations.instance
    monkeypatch.setattr(WebOps, "openSetSelection", shell.OpenSetSelection)
    autonaApp.ready(1)
    autonaApp._dropBoard(2)
    main = _MainWindow()
    monkeypatch.setattr(shell, "_parent", main)
    assert AutonaActions.instance.ActiveBoard() == 1
    app, socketio = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"

    response = client.get("/scoreboard1-open-set")

    assert (response.status_code, response.get_data(as_text=True)) == (
        200, "OK")
    assert main.opened == [("scoreboard", True)]
    assert main.asked == [(1, True)]

    ws = socketio.test_client(app, flask_test_client=client)
    ws.get_received()
    ws.emit("open_set", json.dumps({"scoreboardNumber": "1"}), callback=True)
    assert [(item["name"], item["args"]) for item in ws.get_received()] == [
        ("open_set", ["OK"])]
    assert main.asked == [(1, True)] * 2
    ws.disconnect()

    # Board 2 while SCORE shows board 1 (1v1): nothing opened -- logged --
    # and the answer of before.
    logged = []
    sink = logger.add(lambda message: logged.append(message.record["message"]),
                      level="INFO")
    try:
        response = client.get("/scoreboard2-open-set")
    finally:
        logger.remove(sink)
    assert (response.status_code, response.get_data(as_text=True)) == (
        200, "OK")
    assert main.asked == [(1, True)] * 2
    assert not AutonaActions.instance.BoardEnsured(2)
    assert any("scoreboard 2" in message and "nothing opened" in message
               for message in logged), logged

    # Its own board on the team format: opened.
    with pytest.MonkeyPatch.context() as active:
        active.setattr(AutonaActions.instance, "ActiveBoard", lambda: 2)
        assert client.get("/scoreboard2-open-set").get_data(as_text=True) == "OK"
    assert main.asked == [(1, True)] * 2 + [(2, True)]

    # The crew board has no set selection: the 500 it always answered.
    assert client.get("/scoreboard3-open-set").status_code == 500
    assert main.asked == [(1, True)] * 2 + [(2, True)]
    autonaApp.settle()


def test_on_the_score_page_the_open_set_from_a_request_thread_is_the_guis(
        autonaApp, monkeypatch):
    # The route's thread waits while the GUI thread asks the window (the
    # shell operation's @gui_thread_sync, as for the Qt window).
    from src.AutonaShellOperations import AutonaShellOperations
    shell = AutonaShellOperations.instance
    monkeypatch.setattr(WebOps, "openSetSelection", shell.OpenSetSelection)
    autonaApp.ready(1)
    main = _MainWindow()
    monkeypatch.setattr(shell, "_parent", main)
    answers = []

    worker = threading.Thread(
        target=lambda: answers.append((WebOps.open_sets("1"), len(main.asked))))
    worker.start()
    deadline = time.monotonic() + 10
    while worker.is_alive() and time.monotonic() < deadline:
        autonaApp.settle()
        time.sleep(0.01)
    worker.join(1)

    assert not worker.is_alive()
    assert answers == [("OK", 1)]
    assert main.asked == [(1, True)]


def test_on_the_score_page_an_open_set_that_raises_still_answers_ok(
        autonaApp, monkeypatch):
    # Opening never failed the request: it was queued until S3e-9 (the
    # request's thread emitted the board's signal), so what it raised was
    # reported and the answer was "OK" -- still. What asking the window
    # raises is logged, reported once, and not the request's. (Asking it
    # which way SCORE was, and the Qt window's own failure, were checked here
    # too until ADR-005 S4ac-3 removed the way back.)
    from loguru import logger
    from src.AutonaShellOperations import AutonaShellOperations
    shell = AutonaShellOperations.instance
    monkeypatch.setattr(WebOps, "openSetSelection", shell.OpenSetSelection)
    autonaApp.ready(1)
    main = _MainWindow()

    def fail(*args):
        raise RuntimeError("the window failed")

    monkeypatch.setattr(main, "OpenScoreSets", fail)
    monkeypatch.setattr(shell, "_parent", main)
    hooked = []
    monkeypatch.setattr(sys, "excepthook",
                        lambda kind, error, trace: hooked.append(error))
    logged = []
    sink = logger.add(lambda message: logged.append(message.record),
                      level="ERROR")
    try:
        assert WebOps.open_sets("1") == "OK"
    finally:
        logger.remove(sink)

    reported = [str(error) for error in hooked] + [
        str(record["exception"].value) for record in logged
        if record["exception"] is not None]
    assert reported == ["the window failed"]


# ── every route and event answers headless (ADR-005 S3e-9) ───────────────
#
# §4.4's completion condition, walked off the route table rather than
# listed, so a route or event added later is walked too. Headless and with
# no tournament loaded, every legacy route, /api/v1 route and Socket.IO
# event is sent what gets it past its own argument checks and guards (the
# Designer window's token and the Figma pairing code included), and what
# comes back is pinned:
#
# - every route's status: 200, but for the answers _NOT_200 lists, each the
#   operation's own (a shell operation's 503, what the crew board does not
#   have, no tournament loaded, a name that names nothing). A route that
#   fell over somewhere new answers something else;
# - every event: no exception in its handler (python-socketio's handler
#   for those, ws_on_error, is swapped for a recorder) but the one
#   _EVENT_RAISES lists, and what it emits back: its own name, but for
#   _EVENT_REPLIES;
# - the shell operations are the only ones refused (503, the UNAVAILABLE
#   ack).
#
# What is not pinned: a 200's body (a legacy route answers its errors as
# 200 strings: "ERROR" for a tag the player DB does not have, ...). The
# 500s are the desktop's too
# (test_what_answers_500_headless_answers_500_on_the_desktop).

BOARD_SHELL_ENDPOINTS = {"open_sets", "get_thumbnail"}
# The match thumbnail's two renders (ADR-005 S4o). Not its other five routes:
# the settings and the preview's file are core's, in both shells.
# The tournament result's two (ADR-005 S4q), and not its other ten, likewise.
SHELL_ENDPOINTS = BOARD_SHELL_ENDPOINTS | {
    "api_v1.thumbnail_preview", "api_v1.thumbnail_generate",
    "api_v1.result_preview", "api_v1.result_generate"}
SHELL_EVENTS = {"open_set"}

# A value for each URL argument of the rules; the board ones are walked.
# A slug, file name, import id and stream channel index that name nothing
# (a well-formed id).
_URL_VALUES = {"team": "1", "player": "1", "member": "1", "caster": "1",
               "color": "ff0000", "fileFormat": "png", "setId": "1", "t": 1,
               "p": 1, "m": 1, "code": "JP", "slug": "x",
               "import_id": "0" * 32,
               "filename": "x", "panel": "shell-check", "slot": 1,
               "kind": "commentary", "feature": "commentary", "index": 99,
               "game": 1, "row": 1, "upload_id": "x" * 22, "asset_id": "x" * 22,
               "job_id": "20261116-000000-zzzz", "no": "1",
               "template_id": "default",
               # The plugins' (ADR-009 D4): well-formed ids naming none.
               "plugin_id": "example.none", "run_id": "20261126-000000-zzzz",
               "folder_id": "0" * 12, "key": "token",
               "install_id": "x" * 22, "on": "match_decided"}
_BOARD_ARGUMENTS = ("scoreboardNumber", "n")

# What a route needs besides its URL to get to its operation rather than
# stop at a missing argument: a query string, or the JSON body of a write.
_QUERIES = {"set_route": "?match=Final", "load_set": "?set=1",
            "load_player_from_tag": "?tag=Nobody",
            "load_commentator_from_tag": "?tag=Nobody",
            "get_states": "?countryCode=JP",
            # A game not scanned: no skins (the archive's colours, A6).
            "api_v1.get_archive_characters": "?game=no_such_game"}
_DISPLAY_OPTION = "show_real_name"
_DESIGN = {"project": make_project("Walk", with_image=False), "assets": {}}
_BODIES = {
    "post_score": {"scoreboardNumber": "1"},
    "post_display_option": {"option": _DISPLAY_OPTION, "value": True},
    "set_team_data": {"gamerTag": "ALPHA"},
    "set_commentary_data": {"gamerTag": "Cast"},
    "set_game": {"codename": "no_such_game"},
    "designer_save_project": _DESIGN,
    "designer_receive_import": _DESIGN,
    "api_v1.score_adjust": {"delta": 1},
    "api_v1.score_set": {"team1": 1, "team2": 0},
    "api_v1.team_color": {"color": "#ff0000"},
    "api_v1.set_update": {"match": "Final"},
    "api_v1.player_update": {"gamerTag": "ALPHA"},
    "api_v1.player_fields_update": {"twitter": "walk"},
    "api_v1.player_character_update": {"en_name": ""},
    "api_v1.match_update": {"match": "Final"},
    "api_v1.player_save": {"gamerTag": "Walk"},
    "api_v1.player_delete": {"key": "Nobody", "confirm": True},
    "api_v1.player_load": {"tag": "Nobody"},
    "api_v1.player_clear": {"confirm": True},
    "api_v1.player_swap": {"first": 1, "second": 2},
    "api_v1.crew_member_update": {"name": "Walk"},
    "api_v1.crew_member_stock_adjust": {"delta": -1},
    "api_v1.display_options_update": {_DISPLAY_OPTION: True},
    "api_v1.clear": {"confirm": True},
    "api_v1.reset_all": {"confirm": True},
    "api_v1.discard_changes": {"confirm": True},
    "api_v1.reset_players": {"confirm": True},
    "api_v1.reset_match": {"confirm": True},
    "api_v1.load_set": {"setId": 1},
    "api_v1.follow": {"type": "stream", "identifier": "Walk"},
    "api_v1.game_set": {"codename": "no_such_game"},
    "api_v1.commentary_update": {"name": "Cast"},
    "api_v1.commentary_reorder": {"order": [str(slot) for slot in
                                            range(12, 0, -1)]},
    "api_v1.commentary_player": {"gamerTag": "Cast"},
    "api_v1.commentary_roster_save": {"name": "Cast"},
    "api_v1.commentary_roster_delete": {"id": "missing", "confirm": True},
    "api_v1.select_layout": {"id": "commentators"},
    "api_v1.colors_update": {"theme": "#123456"},
    "api_v1.select_stats_overlay": {"key": "recent_sets"},
    "api_v1.stream_update": {"title": "Walk"},
    "api_v1.stream_channel_add": {"name": "Walk",
                                  "url": "https://example.invalid/walk"},
    "api_v1.stream_channel_update": {"name": "Walk",
                                     "url": "https://example.invalid/walk"},
    "api_v1.stream_thumbnail_options_update": {"style": "center"},
    "api_v1.thumbnail_update": {"display_phase": False},
    "api_v1.thumbnail_reset": {"confirm": True},
    "api_v1.result_update": {"layout": "vertical"},
    "api_v1.result_player_update": {"name": "Walk"},
    "api_v1.result_team_update": {"name": "Walk"},
    "api_v1.result_reorder": {"kind": "players", "order": [2, 1]},
    "api_v1.result_clear": {"kind": "players", "confirm": True},
    # Not the tournament name: TournamentInfoService keeps the last one it
    # followed in memory (the 表示大会名 rule), which putting the state
    # back would not undo.
    "api_v1.tournament_info_update": {"address": "Walk"},
    "api_v1.colors_tournament_update": {"theme": "#123456"},
    "api_v1.top8_player_update": {"name": "Walk", "country": "JP"},
    "api_v1.top8_update": {"phaseLabel": "Walk"},
    "api_v1.top8_scores_apply": {"wsf1": [2, 0]},
    # The format the walk starts with: an unchanged request, nothing
    # written (the switch itself is tests/test_battle_format.py's).
    "api_v1.battle_format_set": {"format": "singles"},
    # The settings page (ADR-005 S4ae): into the walk's copy of the
    # settings (never saved). The hotkeys' asks for no change, so nothing is
    # re-registered with the OS (tests/test_api_v1_settings.py does that
    # with a stub).
    "api_v1.settings_general_update": {"profanity_filter": True},
    "api_v1.settings_post_template_update": {"templates": {"1": "", "2": "", "3": ""}, "overrides": {}},
    "api_v1.settings_network_update": {"port": 5107},
    "api_v1.settings_language_update": {"program": "default"},
    "api_v1.settings_hotkeys_update": {"keys": {}},
}

# Every route that answers anything but 200 here, by (endpoint, board),
# and what.
_NOT_200 = {
    # The shell operations (ADR-005 S3e-9).
    **{(endpoint, board): 503 for endpoint in BOARD_SHELL_ENDPOINTS
       for board in (1, 2, 3)},
    ("api_v1.thumbnail_preview", None): 503,
    ("api_v1.thumbnail_generate", None): 503,
    ("api_v1.result_preview", None): 503,
    ("api_v1.result_generate", None): 503,
    # What the crew board does not have -- set loading, player slots,
    # statistics: core's ValueError, the legacy routes' 500; /api/v1's
    # 400 INVALID_ARGUMENT (ADR-005 S4w: what it has, board 1 / 2 have the
    # same route for, is open to it; a score of its own is not, its total
    # comes from the stocks).
    **{(endpoint, 3): 500 for endpoint in (
        "load_set", "pull_stream_set", "load_player_from_tag",
        "stats_recent_sets", "stats_upset_factor", "stats_last_sets",
        "stats_history_sets")},
    **{(f"api_v1.{name}", 3): 400 for name in (
        "score_adjust", "score_set", "player_update", "player_load",
        "apply_changes", "stats_refresh", "load_set", "pull_stream",
        "player_clear", "player_swap", "reset_all", "discard_changes",
        "get_scoreboard_follow", "follow", "stop_follow", "start_next",
        # ADR-005 S4z.
        "player_fields_update", "player_character_update",
        "match_update")},
    # ...and a member's routes, the other way round (the X post is every
    # board's since ADR-005 S4x).
    **{(f"api_v1.{name}", board): 400 for board in (1, 2) for name in (
        "crew_member_update", "crew_member_stock_adjust")},
    # A team of one player has no second slot to exchange it with.
    ("api_v1.player_swap", 1): 404, ("api_v1.player_swap", 2): 404,
    # No tournament loaded: the legacy set lookup raises (its provider is
    # None -- the desktop's too), /api/v1 answers 409 NOT_READY.
    ("get_match", None): 500,
    ("api_v1.get_match", None): 409,
    ("api_v1.load_set", 1): 409, ("api_v1.load_set", 2): 409,
    ("api_v1.pull_stream", 1): 409, ("api_v1.pull_stream", 2): 409,
    ("api_v1.follow", 1): 409, ("api_v1.follow", 2): 409,
    # No match prepared: the walk edits boards 1 / 2 / 3 alone.
    ("api_v1.start_next", 1): 409, ("api_v1.start_next", 2): 409,
    ("api_v1.tournament_phases_refresh", None): 409,
    ("api_v1.tournament_sets_refresh", None): 409,
    ("api_v1.tournament_stations_refresh", None): 409,
    ("api_v1.bracket_refresh", None): 409,
    ("api_v1.tournament_media_fetch", None): 409,
    ("api_v1.analysis_refresh", None): 409,
    # Accepted, and run in the background (the set / clear on the main
    # thread).
    ("api_v1.tournament_load", None): 202,
    ("api_v1.tournament_clear", None): 202,
    ("api_v1.stream_thumbnail_generate", None): 202,
    # A name that names nothing: no such file, design, import or game.
    ("file_request", None): 404,
    ("render_asset", None): 404,
    ("designer_load_project", None): 404,
    ("designer_delete_project", None): 404,
    ("designer_get_import", None): 404,
    ("api_v1.game_set", None): 404,
    ("api_v1.stream_channel_update", None): 404,
    ("api_v1.stream_channel_delete", None): 404,
    ("api_v1.player_delete", None): 404,
    ("api_v1.commentary_roster_delete", None): 404,
    ("api_v1.player_load", 1): 404, ("api_v1.player_load", 2): 404,
    # The walk's kind ("commentary") is no stream org asset nor tournament
    # media, and the image uploads are the contract tests'
    # (tests/test_api_v1_stream.py, tests/test_api_v1_tournament.py).
    ("api_v1.stream_org_import", None): 400,
    ("api_v1.tournament_media_import", None): 400,
    ("api_v1.thumbnail_background", None): 400,
    # No render has drawn a preview (none can, headless).
    ("api_v1.get_thumbnail_preview", None): 404,
    ("api_v1.get_result_preview", None): 404,
    # No tournament is loaded in this walk.
    ("api_v1.result_load_standings", None): 409,
    # No Hivee tournament is loaded in this walk (and its body's key is no
    # key's shape).
    ("api_v1.tournament_hivee_key_set", None): 400,
    ("api_v1.tournament_hivee_key_clear", None): 409,
    # The test runtime's layout/ has no commentary design to show or to pick
    # (the catalog was read; the walk puts in the template packages only).
    ("api_v1.get_selected_layout", None): 404,
    ("api_v1.select_layout", None): 400,
    # No target: nothing is shown (never a real file manager in this walk).
    ("api_v1.reveal_board_file", None): 400,
    # The access token is the desktop's shared view's alone (SHELL, ADR-005
    # S-final SF-4a-1): headless makes no shell secret, so nothing reaches
    # them -- the guard's 403, before any operation.
    ("api_v1.get_access_token", None): 403,
    ("api_v1.access_token_regenerate", None): 403,
    # The shell request's ticket, likewise (SHELL, SF-5a-1): never issued
    # headless.
    ("api_v1.get_shell_session", None): 403,
    # The game asset routes but the list, likewise (SHELL, SF-4b-1): no
    # upload, job or reveal headless.
    ("api_v1.get_assets_job", None): 403,
    ("api_v1.upload_assets_zip", None): 403,
    ("api_v1.drop_asset_upload", None): 403,
    ("api_v1.import_assets_zip", None): 403,
    ("api_v1.import_assets_folder", None): 403,
    ("api_v1.install_asset_packs", None): 403,
    ("api_v1.cancel_assets_job", None): 403,
    ("api_v1.reveal_games_folder", None): 403,
    # The layout kit (SHELL, ADR-008 L2), likewise: headless makes no design,
    # hands out no AI text and opens no folder.
    ("api_v1.create_layout", None): 403,
    ("api_v1.get_layout_ai_prompt", None): 403,
    ("api_v1.reveal_layout_folder", None): 403,
    ("api_v1.reveal_layouts_folder", None): 403,
    # The archive clipper's writes, likewise (SHELL, ADR-006 A1): headless
    # starts no job and moves no work folder. Its reads answer (THIS_PC):
    # the URL's job id names none.
    ("api_v1.archive_settings_update", None): 403,
    ("api_v1.archive_job_create", None): 403,
    ("api_v1.archive_job_cancel", None): 403,
    ("api_v1.archive_job_resume", None): 403,
    ("api_v1.archive_job_reanalyze", None): 403,
    ("api_v1.archive_review_update", None): 403,
    ("api_v1.archive_job_export", None): 403,
    # The results' preparation (SHELL, A5), as the job's creation it feeds.
    ("api_v1.archive_results_prepare", None): 403,
    # The title templates' writes, the titles' preview (it starts the
    # worker) and the thumbnails' drawing (A6), likewise. The templates
    # read (THIS_PC): the standard one is there with no file.
    ("api_v1.archive_template_update", None): 403,
    ("api_v1.archive_template_delete", None): 403,
    ("api_v1.archive_template_duplicate", None): 403,
    ("api_v1.archive_titles_preview", None): 403,
    ("api_v1.archive_thumbs_generate", None): 403,
    # The worker's install and its cancel (SHELL, A7): headless installs
    # nothing. Its read answers (THIS_PC), offline here.
    ("api_v1.archive_worker_install", None): 403,
    ("api_v1.archive_worker_cancel", None): 403,
    ("api_v1.get_archive_job", None): 404,
    ("api_v1.get_archive_review", None): 404,
    ("api_v1.get_archive_chapters", None): 404,
    ("api_v1.get_archive_video", None): 404,
    ("api_v1.get_archive_preview", None): 403,
    ("api_v1.get_archive_frame", None): 404,
    ("api_v1.get_archive_thumb", None): 404,
    # The plugins (ADR-009 D4; on the v1 blueprint since bootstrap_core(),
    # which the session's harness ran): all but the list and the icon are
    # SHELL, so headless reaches none (403). The list answers (THIS_PC:
    # the built-in vodsplit), the URL's plugin has no icon.
    **{(endpoint, None): 403 for _r, endpoint, _m in EXPECTED_PLUGIN_ROUTES
       if endpoint not in ("api_v1.get_plugins", "api_v1.get_plugin_icon")},
    ("api_v1.get_plugin_icon", None): 404,
}

# The Socket.IO events' messages (the routes' arguments). "connect" is the
# connection itself; () is an event that takes no message.
_EVENT_MESSAGES = {
    "connect": None,
    "get_comms": (),
    "update_game": {"codename": "no_such_game"},
    "update_team": {"scoreboardNumber": "1", "team": "1", "player": "1",
                    "gamerTag": "ALPHA"},
    "update_commentary": {"commentator": "1", "gamerTag": "Cast"},
    "load_player_from_tag": {"scoreboardNumber": "1", "team": "1",
                             "player": "1", "tag": "Nobody"},
    "load_commentator_from_tag": {"commentator": "1", "tag": "Nobody"},
    "crew_member_stock": {"scoreboardNumber": "3", "team": "1",
                          "member": "1", "change": 1},
    "crew_set_active": {"scoreboardNumber": "3", "team": "1",
                        "member": "1"},
    "states": {"countryCode": "JP"},
    "get_match": {"setId": "1"},
    "load_set": {"scoreboardNumber": "1", "set": "1"},
    "set": {"scoreboardNumber": "1", "match": "Final"},
    "team_color": {"scoreboardNumber": "1", "team": "1",
                   "color": "ff0000"},
}
_EVENT_DEFAULT = {"scoreboardNumber": "1", "team": "1", "player": "1"}

# What an event emits back when it is not one event of its own name.
_EVENT_REPLIES = {
    "current_game": ["get_current_game"],
    "program-state-update": ["program_state_update"],
    # An old slip, kept: the emitted name is the contract.
    "team_color": ["team_scoredown"],
    # Answered as the ack instead.
    "open_set": [],
    "states": [],
    # Raises (_EVENT_RAISES).
    "get_match": [],
}

# The events whose handler raises here: the set lookup with no tournament
# loaded, as its route (500) and on the desktop alike. Logged
# (ws_on_error), nothing acked or emitted.
_EVENT_RAISES = {"get_match": AttributeError}


def _walk_routes(app):
    """(endpoint, board, method, url) for every rule and method the app
    has, the board arguments walked over 1, 2 and 3 (board None: a rule
    that takes none)."""
    for rule in app.url_map.iter_rules():
        boards = [name for name in _BOARD_ARGUMENTS if name in rule.arguments]
        for board in ((1, 2, 3) if boards else (None,)):
            values = {name: _URL_VALUES[name] for name in rule.arguments
                      if name not in _BOARD_ARGUMENTS}
            values.update({name: board for name in boards})
            _, url = rule.build(values)
            for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
                yield (rule.endpoint, board, method,
                       url + _QUERIES.get(rule.endpoint, ""))


def test_every_route_and_event_answers_headless_but_the_shell_operations(
        server, autonaApp, monkeypatch, playerDB, tmp_path):
    from src.AutonaDesignerService import AutonaDesignerService as designer
    from src.AutonaTournamentDataProvider import (
        AutonaTournamentDataProvider)
    from src.core.CountryCatalog import CountryCatalog
    app, socketio = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    # No tournament: nothing reaches start.gg (its routes answer for "none
    # loaded"), and loading "none" changes nothing.
    monkeypatch.setattr(AutonaTournamentDataProvider.instance, "provider",
                        None)
    # The country data, which the window (or a player card) loads: loaded,
    # whatever ran before, and put back afterwards.
    catalog = CountryCatalog.instance
    monkeypatch.setattr(catalog, "_current", catalog._current)
    if not catalog.IsLoaded():
        assert catalog.Load()
    # The Designer's routes past their guards -- the window's token, the
    # Figma plugin's pairing code -- onto designs kept under tmp_path.
    runtime = tmp_path / "designer_runtime"
    runtime.mkdir()
    for name in designer.RUNTIME_FILES:
        (runtime / name).write_bytes(b"/* shared runtime */")
    monkeypatch.setattr(designer, "ROOT", tmp_path / "designs")
    monkeypatch.setattr(designer, "RUNTIME_ROOT", runtime)
    monkeypatch.setattr(designer, "_tokens", set())
    monkeypatch.setattr(designer, "_imports", {})
    monkeypatch.setattr(designer, "_latest_import", None)
    monkeypatch.setattr(designer, "_pairing_failures", 0)
    monkeypatch.setattr(designer, "_pairing_locked_until", 0.0)
    token = designer.issue_token()
    # The web page the routes serve, which the test's runtime has no build
    # of: a stand-in, in the directory they read it from (removed after).
    web = Path(os.path.abspath(".")) / "web"
    assert web.parent == Path(autonaApp.dir) and not web.exists()
    (web / "build").mkdir(parents=True)
    (web / "build" / "index.html").write_text("<!doctype html>",
                                              encoding="utf-8")
    raised = []
    monkeypatch.setattr(socketio, "default_exception_handler", raised.append)
    # The settings the walk writes (a feature colour): in a copy, not saved.
    from src.core.SettingsManager import SettingsManager
    monkeypatch.setattr(SettingsManager, "settings",
                        copy.deepcopy(SettingsManager.settings))
    monkeypatch.setattr(SettingsManager, "SaveSettings", lambda: None)
    kept = {root: copy.deepcopy(value)
            for root, value in _state().state.items() if root != "score"}
    # The tournament media's reset writes Autona's icon to layout/logo.png
    # (the runtime's layout/ is empty): removed afterwards if it was not
    # there.
    logo = Path(os.path.abspath("layout")) / "logo.png"
    hadLogo = logo.exists()
    # The asset packs' list fetches the upstream index: offline here (a
    # failed fetch is still 200), in a service of the walk's own, so the
    # failure it remembers goes with it (ADR-005 S-final SF-3b).
    import requests
    from src.core import AssetPackService as assetPacks

    def offline(*_args, **_kwargs):
        raise requests.ConnectionError("offline in this walk")

    monkeypatch.setattr(assetPacks, "requests", types.SimpleNamespace(
        get=offline, RequestException=requests.RequestException))
    monkeypatch.setattr(assetPacks.AssetPackService, "instance",
                        assetPacks.AssetPackService())
    # The archive clipper's jobs (ADR-006 A1): a service of the walk's own,
    # on the fake worker (the status probes it), its work folder under
    # tmp_path (the writes are the shell's: refused headless).
    from src.core import ArchiveWorker
    from src.core.ArchiveJobService import ArchiveJobService
    fakeWorker = (Path(__file__).resolve().parent / "fixtures"
                  / "fake_vodsplit_worker.py")
    monkeypatch.setenv(ArchiveWorker.ENV_COMMAND,
                       f'"{sys.executable}" "{fakeWorker}"')
    monkeypatch.setenv("FAKE_VODSPLIT_MODE", "ok")
    SettingsManager.settings["archive"] = {
        "work_dir": str(tmp_path / "archive")}
    archiveJobs = ArchiveJobService()
    monkeypatch.setattr(ArchiveJobService, "instance", archiveJobs)
    # The worker's install (ADR-006 A7): its read starts the release check
    # in the background, offline here, in an installer of the walk's own.
    from src.core import ArchiveWorkerInstaller as workerInstall
    monkeypatch.setattr(workerInstall, "requests", types.SimpleNamespace(
        get=offline, RequestException=requests.RequestException))
    monkeypatch.setattr(workerInstall.ArchiveWorkerInstaller, "instance",
                        workerInstall.ArchiveWorkerInstaller())
    _goHeadless(autonaApp, monkeypatch)
    # The shipped template packages (ADR-007 T1), in the runtime's layout/
    # for the walk: the result's layout the walk saves is one of them.
    packages = template_packages.Install(autonaApp.dir / "layout",
                                         template_packages.FOLDERS)
    answers = []
    events = {}
    try:
        for endpoint, board, method, url in _walk_routes(app):
            body = _BODIES.get(endpoint)
            # The pairing code read per request: the walk regenerates it.
            headers = {"X-Autona-Designer-Token": token,
                       designer.PAIRING_HEADER: designer.pairing_code()}
            if body is None and method == "GET":
                response = client.open(url, method=method, headers=headers)
            else:
                response = client.open(url, method=method, json=body or {},
                                       headers=headers)
            answers.append((endpoint, board, method, url,
                            response.status_code,
                            response.get_json(silent=True)))
            response.close()
            autonaApp.settle()

        ws = socketio.test_client(app, flask_test_client=client)
        ws.get_received()
        for event in sorted(socketio.server.handlers["/"]):
            message = _EVENT_MESSAGES.get(event, _EVENT_DEFAULT)
            if message is None:
                continue
            before = len(raised)
            if message == ():
                ack = ws.emit(event, callback=True)
            else:
                ack = ws.emit(event, json.dumps(message), callback=True)
            events[event] = (ack, [item["name"] for item in ws.get_received()],
                             [type(error) for error in raised[before:]])
            autonaApp.settle()
            ws.get_received()
        ws.disconnect()
    finally:
        # The stream thumbnail the walk started (a background job writing
        # stream.thumbnail when it is over): finished before the state is
        # put back.
        from tests.conftest import drain_tasks
        drain_tasks()
        archiveJobs.Shutdown(5.0)
        shutil.rmtree(web)
        for folder in packages:
            remove_tree(folder)
        if not hadLogo and logo.exists():
            logo.unlink()
        _dropHeadlessBoards(autonaApp)
        with _state().SaveBlock():
            for root in set(_state().state) - set(kept) - {"score"}:
                _state().Unset(root)
            for root, value in kept.items():
                if _state().Get(root) != value:
                    _state().Set(root, value)
        autonaApp.settle()

    # Every route and event of the ledger was walked
    # (tests/test_webserver_routes.py: the legacy routes and /api/v1's,
    # the plugins' with them).
    assert {endpoint for endpoint, *_ in answers} == {
        endpoint for _, endpoint, _
        in EXPECTED_ROUTES + EXPECTED_API_V1_ROUTES + EXPECTED_PLUGIN_ROUTES}
    assert set(events) | {"connect"} == set(EXPECTED_EVENTS)
    # The shell operations, and only they, are refused.
    assert [(endpoint, board, method, url, status) for
            endpoint, board, method, url, status, body in answers
            if (status == 503) != (endpoint in SHELL_ENDPOINTS)] == []
    assert [(endpoint, board, body) for endpoint, board, _, _, _, body
            in answers if endpoint in SHELL_ENDPOINTS
            and body != UNAVAILABLE_BODY] == []
    assert sorted(event for event, (ack, _, _) in events.items()
                  if ack == UNAVAILABLE_BODY) == sorted(SHELL_EVENTS)
    # Each route answered what its operation answers.
    assert set(_NOT_200) <= {(endpoint, board)
                             for endpoint, board, *_ in answers}
    assert [(endpoint, board, method, url, status) for
            endpoint, board, method, url, status, _ in answers
            if status != _NOT_200.get((endpoint, board), 200)] == []
    # Each event reached its operation: nothing raised but the set lookup,
    # and each answered as it does.
    assert {event: kinds for event, (_, _, kinds) in events.items()
            if kinds} == {event: [kind]
                          for event, kind in _EVENT_RAISES.items()}
    assert {event: names for event, (_, names, _) in events.items()
            if names != [event]} == _EVENT_REPLIES
    assert events["states"][0] == WebOps.get_states("JP")
    assert events["states"][0]


# The set lookup headless, with a tournament: the route and the event
# reach the provider (the walk above has none, so both stop at it).
def test_the_set_lookup_answers_headless_with_a_tournament(
        server, headless, monkeypatch):
    from src.AutonaTournamentDataProvider import (
        AutonaTournamentDataProvider)
    asked = []
    provider = types.SimpleNamespace(
        GetMatch=lambda setId: asked.append(setId) or {"id": setId})
    monkeypatch.setattr(AutonaTournamentDataProvider.instance, "provider",
                        provider)
    app, socketio = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"

    response = client.get("/get-match-7")
    assert (response.status_code, response.get_json()) == (200, {"id": 7})

    ws = socketio.test_client(app, flask_test_client=client)
    ws.get_received()
    ws.emit("get_match", json.dumps({"setId": "8"}), callback=True)
    assert [(item["name"], item["args"]) for item in ws.get_received()] == [
        ("get_match", [{"id": 8}])]
    ws.disconnect()
    assert asked == [7, 8]


# What answers 500 in the walk is not the headless shell's: the desktop
# answers it alike -- the crew board's checks, and the set lookup has no
# provider in either shell.
def test_what_answers_500_headless_answers_500_on_the_desktop(
        server, autonaApp, monkeypatch, playerDB):
    from src.AutonaTournamentDataProvider import (
        AutonaTournamentDataProvider)
    assert type(WebOps.boardHost) is BoardHost
    monkeypatch.setattr(AutonaTournamentDataProvider.instance, "provider",
                        None)
    app, _ = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    answered = {key for key, status in _NOT_200.items() if status == 500}
    walked = [(endpoint, board, method, url)
              for endpoint, board, method, url in _walk_routes(app)
              if (endpoint, board) in answered]
    assert {(endpoint, board) for endpoint, board, _, _ in walked} \
        == answered

    statuses = []
    for endpoint, board, method, url in walked:
        statuses.append((endpoint, board,
                         client.open(url, method=method).status_code))
        autonaApp.settle()

    assert statuses == [(endpoint, board, 500)
                        for endpoint, board, _, _ in walked]


# ── set_route parses every field before it writes ────────────────────────

def _settledBoard(app):
    app.ready(BOARD)
    _prepare(BOARD)
    app.settle()
    WebOps.apply_changes(BOARD)
    app.settle()
    assert not _state().HasPendingChanges(f"score.{BOARD}")
    return _view(app, BOARD)


def test_a_bad_count_writes_none_of_the_set_fields(autonaApp):
    before = _settledBoard(autonaApp)
    roster = _roster(autonaApp, BOARD)
    with pytest.raises(ValueError):
        WebOps.set_route(BOARD, phase="X", match="GF", players="2",
                         characters="abc")
    autonaApp.settle()
    assert _view(autonaApp, BOARD) == before
    # the player count itself is untouched, not only the match bar
    assert _roster(autonaApp, BOARD) == roster
    assert not _state().HasPendingChanges(f"score.{BOARD}")


def test_a_non_string_losers_writes_none_of_the_set_fields(autonaApp):
    before = _settledBoard(autonaApp)
    with pytest.raises(TypeError):
        WebOps.set_route(BOARD, match="GF", losers=True, team=1)
    autonaApp.settle()
    assert _view(autonaApp, BOARD) == before
    assert not _state().HasPendingChanges(f"score.{BOARD}")


def test_a_bad_count_after_pool_and_match_writes_neither(autonaApp):
    # characters is parsed after pool / match are applied in the old code
    before = _settledBoard(autonaApp)
    with pytest.raises(ValueError):
        WebOps.set_route(BOARD, pool="P", match="M", characters="x")
    autonaApp.settle()
    assert _view(autonaApp, BOARD) == before
    assert not _state().HasPendingChanges(f"score.{BOARD}")


def _legacyClient(server):
    app, _ = server
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    return client


def _assertInvalidArgument(response):
    assert response.status_code == 400
    body = response.get_json()
    assert body["ok"] is False
    assert body["error"]["code"] == "INVALID_ARGUMENT"


@pytest.mark.parametrize("body", [
    b"[1]", b"1", b'{"scoreboard": {}}', b'{"scoreboard": null}', b"{nope"])
def test_a_post_score_that_is_not_readable_is_a_400_and_writes_nothing(
        autonaApp, server, body):
    client = _legacyClient(server)
    before = _settledBoard(autonaApp)
    snapshot = copy.deepcopy(autonaApp.get("score"))

    response = client.post("/score", data=body,
                           content_type="application/json")
    autonaApp.settle()

    _assertInvalidArgument(response)
    assert _view(autonaApp, BOARD) == before
    assert not _state().HasPendingChanges(f"score.{BOARD}")
    assert autonaApp.get("score") == snapshot


@pytest.mark.parametrize("query", [
    "best-of=x", "characters=x", "teamName=A&team=x"])
def test_a_set_route_with_a_bad_number_is_a_400_and_writes_nothing(
        autonaApp, server, query):
    client = _legacyClient(server)
    before = _settledBoard(autonaApp)

    response = client.get(f"/scoreboard{BOARD}-set?phase=X&{query}")
    autonaApp.settle()

    _assertInvalidArgument(response)
    assert _view(autonaApp, BOARD) == before
    assert not _state().HasPendingChanges(f"score.{BOARD}")


def test_a_caster_route_with_a_bad_number_is_a_400_and_writes_nothing(
        autonaApp, server):
    client = _legacyClient(server)
    before = copy.deepcopy(autonaApp.get("commentary"))

    _assertInvalidArgument(
        client.post("/update-commentary-x", json={"gamerTag": "Cast"}))
    _assertInvalidArgument(
        client.get("/load-commentator-from-tag-x?tag=a"))
    autonaApp.settle()

    assert autonaApp.get("commentary") == before


def test_a_bad_team_number_with_a_team_name_writes_no_phase(autonaApp):
    before = _settledBoard(autonaApp)
    with pytest.raises(ValueError):
        WebOps.set_route(BOARD, phase="X", teamName="A", team="x")
    autonaApp.settle()
    assert _view(autonaApp, BOARD) == before
    assert not _state().HasPendingChanges(f"score.{BOARD}")


# ── legacy routes: bad URL numbers, unknown ids, oversized bodies ────────

@pytest.mark.parametrize("path", [
    "/scoreboardx-stats-recent-sets",
    "/scoreboardx-stats-upset-factor",
    "/scoreboardx-stats-last-sets-1",
    "/scoreboardx-stats-history-sets-1",
])
def test_a_stats_route_with_a_bad_board_number_is_a_400(server, path):
    _assertInvalidArgument(_legacyClient(server).get(path))


def test_a_set_lookup_with_a_bad_id_is_a_400_and_asks_nothing(
        server, headless, monkeypatch):
    from src.AutonaTournamentDataProvider import (
        AutonaTournamentDataProvider)
    asked = []
    provider = types.SimpleNamespace(
        GetMatch=lambda setId: asked.append(setId) or {"id": setId})
    monkeypatch.setattr(AutonaTournamentDataProvider.instance, "provider",
                        provider)
    client = _legacyClient(server)

    _assertInvalidArgument(client.get("/get-match-abc"))
    assert asked == []
    response = client.get("/get-match-7")
    assert (response.status_code, response.get_json()) == (200, {"id": 7})
    assert asked == [7]


def test_a_set_lookup_without_a_tournament_is_a_500_whatever_the_id(
        server, headless, monkeypatch):
    from src.AutonaTournamentDataProvider import (
        AutonaTournamentDataProvider)
    monkeypatch.setattr(AutonaTournamentDataProvider.instance, "provider",
                        None)
    client = _legacyClient(server)
    assert client.get("/get-match-abc").status_code == 500


def test_an_unknown_country_code_is_a_400(autonaApp, server):
    client = _legacyClient(server)
    _assertInvalidArgument(client.get("/states?countryCode=ZZ"))
    response = client.get("/states?countryCode=JP")
    assert response.status_code == 200
    assert response.get_json() == WebOps.get_states("JP")


def test_states_before_the_country_data_is_loaded_is_not_a_400(
        server, monkeypatch):
    # Every code reads as unknown until the catalog loads: not a refusal
    # (v1 answers NOT_READY there), so the route is as it was.
    from src.core.CountryCatalog import CountryCatalog
    monkeypatch.setattr(CountryCatalog.instance, "IsLoaded", lambda: False)
    monkeypatch.setattr(WebOps, "get_states", lambda code: None)
    response = _legacyClient(server).get("/states?countryCode=JP")
    assert response.status_code != 400


@pytest.mark.parametrize("path", [
    "/scoreboard3-crew-memberx-1-stockup",
    "/scoreboard3-crew-activex-1",
])
def test_a_crew_route_with_a_bad_number_is_a_400_and_writes_nothing(
        server, headless, path):
    client = _legacyClient(server)
    headless.settle()
    before = copy.deepcopy(headless.get("score.3"))

    _assertInvalidArgument(client.get(path))
    headless.settle()

    assert headless.get("score.3") == before


def test_a_crew_route_off_the_crew_board_reads_nothing(server, headless):
    response = _legacyClient(server).get(
        "/scoreboard1-crew-memberx-1-stockup")
    assert (response.status_code, response.get_data(as_text=True)) \
        == (200, "OK")


def test_a_player_load_with_a_bad_team_number_is_a_400(
        server, headless, playerDB):
    playerDB.players["SP ALPHA"] = dict(_PLAYER)
    client = _legacyClient(server)
    headless.settle()
    before = copy.deepcopy(headless.get("score.1"))

    _assertInvalidArgument(
        client.get("/scoreboard1-load-player-from-tag-x-1?tag=a"))
    headless.settle()

    assert headless.get("score.1") == before


LEGACY_BODY_ROUTES = [
    "/score",
    "/display-option",
    "/scoreboard1-update-team-1-1",
    "/update-commentary-1",
    "/update-game",
]


def _postChunked(client, path, body):
    import io
    return client.post(
        path, input_stream=io.BytesIO(body),
        content_type="application/json",
        headers={"Transfer-Encoding": "chunked"},
        environ_overrides={"wsgi.input_terminated": True})


@pytest.mark.parametrize("chunked", [False, True])
@pytest.mark.parametrize("path", LEGACY_BODY_ROUTES)
def test_a_legacy_body_over_the_limit_is_a_413_and_writes_nothing(
        autonaApp, server, path, chunked):
    from src.AutonaWebServer import LEGACY_MAX_BODY
    client = _legacyClient(server)
    autonaApp.settle()
    before = {root: copy.deepcopy(autonaApp.get(root))
              for root in ("score", "commentary", "game")}
    # A JSON object each route could read, padded past the limit.
    head = b'{"gamerTag": "BIG", "pad": "'
    body = head + b"x" * (LEGACY_MAX_BODY + 1 - len(head) - 2) + b'"}'
    assert len(body) == LEGACY_MAX_BODY + 1

    if chunked:
        response = _postChunked(client, path, body)
    else:
        response = client.post(path, data=body,
                               content_type="application/json")
    autonaApp.settle()

    assert response.status_code == 413
    assert response.headers["Connection"] == "close"
    assert response.get_json() == {
        "ok": False,
        "error": {"code": "PAYLOAD_TOO_LARGE",
                  "message": "the request body is over 1048576 bytes"}}
    assert {root: autonaApp.get(root) for root in before} == before


@pytest.mark.parametrize("chunked", [False, True])
def test_a_legacy_body_at_the_limit_is_read_as_before(
        autonaApp, server, chunked):
    from src.AutonaWebServer import LEGACY_MAX_BODY
    client = _legacyClient(server)
    before = copy.deepcopy(autonaApp.get("commentary.1"))
    head = b'{"gamerTag": "Cast", "pad": "'
    body = head + b"x" * (LEGACY_MAX_BODY - len(head) - 2) + b'"}'
    assert len(body) == LEGACY_MAX_BODY
    try:
        if chunked:
            response = _postChunked(client, "/update-commentary-1", body)
        else:
            response = client.post("/update-commentary-1", data=body,
                                   content_type="application/json")
        autonaApp.settle()

        assert (response.status_code, response.get_data(as_text=True)) \
            == (200, "OK")
        assert autonaApp.get("commentary.1.name") == "Cast"
    finally:
        _state().Set("commentary.1", before)
        autonaApp.settle()


@pytest.mark.parametrize("chunked", [False, True])
@pytest.mark.parametrize("path,op", [
    ("/score", "post_score"),
    ("/update-game", "set_game"),
])
def test_a_legacy_body_at_the_limit_reaches_score_and_game(
        autonaApp, server, monkeypatch, path, op, chunked):
    from src.AutonaWebServer import LEGACY_MAX_BODY
    client = _legacyClient(server)
    got = []
    monkeypatch.setattr(WebOps, op, lambda data: (got.append(data), "OK")[1])
    head = b'{"codename": "x", "pad": "'
    padLength = LEGACY_MAX_BODY - len(head) - 2
    body = head + b"x" * padLength + b'"}'
    assert len(body) == LEGACY_MAX_BODY
    if chunked:
        response = _postChunked(client, path, body)
    else:
        response = client.post(path, data=body,
                               content_type="application/json")

    assert (response.status_code, response.get_data(as_text=True))         == (200, "OK")
    assert len(got) == 1
    # post_score gets the raw body, set_game the parsed JSON.
    if op == "post_score":
        assert got[0] == body
    else:
        assert got[0]["pad"] == "x" * padLength


def test_a_small_legacy_body_still_reaches_its_parser(autonaApp, server):
    # Read once by the limit's check, cached for the handler's own read.
    client = _legacyClient(server)
    _assertInvalidArgument(client.post(
        "/display-option", data=b"{nope", content_type="application/json"))
    _assertInvalidArgument(client.post(
        "/score", data=b"[1]", content_type="application/json"))


_MODS_UNSET = object()


@pytest.mark.parametrize("given,expected", [
    ("false", True), (1, True), ({"a": 1}, True),
    (_MODS_UNSET, False), (0, False), ("", False), (None, False)])
def test_set_game_hands_the_loader_a_real_bool_for_mods_active(
        autonaApp, monkeypatch, given, expected):
    seen = {}
    # setitem on the instance dict: setattr's undo would leave a bound method
    # on the shared instance and hide later class-level patches.
    monkeypatch.setitem(
        vars(WebOps.GameAssetCatalog.instance), "GameCodenames",
        lambda: ["g1"])
    monkeypatch.setattr(
        WebOps, "loadGameByCodename",
        lambda codename, **kwargs: seen.update(kwargs))
    body = {"codename": "g1"}
    if given is not _MODS_UNSET:
        body["mods_active"] = given
    assert WebOps.set_game(body) == "OK"
    assert seen["mods_active"] is expected
