"""Set loading and following end to end on the desktop: what is fetched,
what is written and published, what the routes answer and what the board
shows, for every way a set is loaded or followed (ADR-005 S3e-7).

Recorded on the last tree before set loading moved into core (41e92c4c:
the board's NewSetSelected / UpdateSetData / ChangeSetData and its two
QTimers, the provider adapter's GetMatch / LoadStationSets workers,
WebServerActions' load_set / post_score) and replayed on the current one.
For every step of a scenario the recording holds

- the provider calls, in order (the tournament provider is faked at its
  own interface, `AutonaTournamentDataProvider.instance.provider`: the
  set fetches, the stream queue, the station / stream lookups -- and the
  statistics' fetches, which a load asks for);
- every StateManager.Set / Unset, in order, with its value as
  program_state.json holds it (orjson: the key order is compared too);
- every published save cycle (the Socket.IO deltas, encoded as a client
  receives them) and the full reloads;
- the route / event answers;
- the local player database's writes;
- what the board shows: the auto-update row (shown, its label) and
  whether 反映 has something to publish. The board widgets went in ADR-005
  S4ac-3: the row's "shown" is compared with what core polls
  (SetFollowService.Following(), what the row showed), its label no longer,
  and what the board's buttons and windows ran is called directly;

and, after the scenario, each board's subtree (its key order included) and
the stream queue. "State key order and deltas, statistics requests, 反映
and the responses unchanged" is this file.

Record (on the pre-S3e-7 tree only):

    AUTONA_RECORD_SET_FOLLOW=1 python -m pytest tests/test_set_follow_flow.py

Determinism: the provider's jobs run one at a time while a scenario runs (a
stepped task executor), so they answer in the order they were started; the
5-second timer is pushed an hour away after every step and ticked by the
test (its `timeout`), never by the clock. Every scenario runs under the
locale the recording ran under, not the machine's (`recordedLocale`).

Not recorded here, because they change on purpose (each has its own test
on the current tree, tests/test_set_follow.py): `pull_stream` (it did
nothing: ADR-005 S3e 論点 3), a single-player `POST /score` addressing
team / player "0" (it wrote another slot: the S3e-4 bug), an answer that
arrives after the board moved on (single-threaded, none does), and a set
load with no tournament loaded (it cleared the board).

The sets queued behind a followed station: the recorded tree asked for
them from the station lookup's own pool thread, whose answer never arrived
(and Start.gg's fetch of them failed before it sent anything), so
`score.{n}.station_queue` stayed `{}`. Since ADR-005 S3f-3 they are not
asked for at all (nothing showed them), so the two station steps that
asked ("station window: station 4", "the station moves on") no longer list
that request (`GetFutureMatchesList`) among their calls; everything else
-- the writes, the deltas, the board -- is replayed exactly.

ADR-005 S4ac-4 removed the game tracker's rows, `score.{n}.stages`. The
recording holds them empty: a best of or a clear wrote `{}` to them (a
write that is gone), and a board published whole carried them (a key that
is gone). _withoutTheRows takes exactly those out of the recording;
everything else is compared as before.

The set follow's 5-second tick no longer rewrites `score.bracket_type` and
`score.{n}.upset_factor` with the value they already hold (an identical Set
still costs a save cycle, and a full-state diff when a held board is dirty).
The recording has those writes; withoutNoOpWrites (tests/fixtures/write_recording.py) takes out exactly the ones
that repeat the key's previous value (the fixture seeds bracket_type with
DOUBLE_ELIMINATION; upset_factor has no seed, so its first write stays). Deltas are
unchanged: an identical write never made one.

A set load fetches its head-to-head once its entrants are in
(StatsService.DeferredHeadToHead), after the second entrant's last sets and
standings rather than between the two entrants' requests. Where
GetRecentSets stands among a step's calls is therefore not compared
(_callsCompared): the head-to-heads are, in order, and so are the other
calls. Every load here starts from a cleared board, so none asked for a
head-to-head that the load superseded.
"""
import copy
import json
import os
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.conftest import HARNESS_GAME
from tests.fixtures.write_recording import (
    encode, encodeDelta, withoutGameWinners, withoutNoOpWrites)

GOLDEN_PATH = Path(__file__).parent / "fixtures" / "set_follow" / "golden.json"
RECORD = os.environ.get("AUTONA_RECORD_SET_FOLLOW") == "1"

VIDEOGAME = 1386
HOUR_MS = 3600 * 1000
STREAM = "harness_channel"


# ── the provider ─────────────────────────────────────────────────────────

def _player(tag, pid, seed, character="Mario", skin=0, **extra):
    # Keys out of order on purpose: whatever order a payload carries is
    # part of what is replayed.
    player = {"seed": seed, "gamerTag": tag, "prefix": "SP",
              "id": [pid, pid * 10], "twitter": f"{tag.lower()}_tw",
              "mains": {HARNESS_GAME: [[character, skin]],
                        "other_game": [["Zelda", 2]]},
              "country_code": "JP"}
    player.update(extra)
    return player


SETS = {
    1001: [[_player("ALPHA", 11, 1)], [_player("BRAVO", 22, 4, "Luigi")]],
    1002: [[_player("CHARLIE", 33, 2, "Peach", 1)],
           [_player("DELTA", 44, 3)]],
    1003: [[_player("ALPHA", 11, 1)], [_player("ECHO", 55, 6, "Peach")]],
    2001: [[_player("STREAMER", 66, 5)], [_player("BRAVO", 22, 4)]],
    3001: [[_player("FOXTROT", 77, 7)], [_player("GOLF", 88, 8, "Luigi")]],
    3002: [[_player("HOTEL", 99, 9, "Peach")], [_player("ALPHA", 11, 1)]],
    4001: [[_player("ALPHA", 11, 1), _player("BRAVO", 22, 4, "Luigi")],
           [_player("CHARLIE", 33, 2), _player("DELTA", 44, 3, "Peach")]],
}


def _node(setId, entrants=(1, 2), state=2):
    """A set as the station / stream lookups return it (the raw GraphQL
    node)."""
    return {"id": setId, "state": state, "event": {"id": 9},
            "slots": [{"entrant": {"id": entrants[0]}},
                      {"entrant": {"id": entrants[1]}}]}


class _FakeProvider:
    """The loaded tournament: answers from the tables above and records
    every call. Called on the adapter's worker threads."""

    name = "StartGG"
    url = "https://www.start.gg/tournament/t/event/e"

    def __init__(self):
        self.calls = []
        self._lock = threading.Lock()
        self._fetched = {}
        self.stations = {}
        self.streams = {}
        self.streamQueue = {
            STREAM: {"1": {"id": 2001, "p1_name": "STREAMER",
                           "p2_name": "BRAVO"}},
            "another": {"1": {"id": 1002, "p1_name": "CHARLIE",
                              "p2_name": "DELTA"}}}

    def _record(self, *call):
        with self._lock:
            self.calls.append(json.loads(json.dumps(call, default=str)))

    def GetMatch(self, setId, progress_callback=None, cancel_event=None):
        self._record("GetMatch", setId)
        try:
            number = int(setId)
        except (TypeError, ValueError):
            return {}
        if number not in SETS:
            return {}
        with self._lock:
            fetched = self._fetched[number] = self._fetched.get(number, 0) + 1
        twoA = len(SETS[number][0]) > 1
        return {
            "round_name": f"Round {number}", "id": number,
            "tournament_phase": "Bracket",
            "round_name_en": f"Round {number} EN",
            "tournament_pool": "A" if number % 2 else "",
            "bestOf": 5 if number % 2 else 3,
            "team1score": min(fetched - 1, 2), "team2score": 0,
            "team1losers": False, "team2losers": number % 2 == 0,
            "isOnline": True, "has_selection_data": True,
            "bracket_type": "DOUBLE_ELIMINATION",
            "p1_name": "Team Left" if twoA else "ALPHA",
            "p2_name": "Team Right" if twoA else "BRAVO",
            "entrants": copy.deepcopy(SETS[number]),
        }

    def GetStreamQueue(self, progress_callback=None, cancel_event=None):
        self._record("GetStreamQueue")
        return copy.deepcopy(self.streamQueue)

    def GetStreamMatchId(self, streamName):
        self._record("GetStreamMatchId", streamName)
        return copy.deepcopy(self.streams.get(streamName))

    def GetStationMatchsId(self, stationId):
        self._record("GetStationMatchsId", stationId)
        return copy.deepcopy(self.stations.get(str(stationId), []))

    # The statistics a load asks for: recorded, never answered.
    def GetRecentSets(self, id1, id2, videogame, **kwargs):
        self._record("GetRecentSets", id1, id2, videogame)

    def GetLastSets(self, playerID, playerNumber, **kwargs):
        self._record("GetLastSets", playerID, playerNumber)

    def GetPlayerHistoryStandings(self, playerID, playerNumber, gameType,
                                  **kwargs):
        self._record("GetPlayerHistoryStandings", playerID, playerNumber,
                     gameType)


# ── driving the follow timer ────────────────────────────────────────────

def _followTimer(board):
    """Board `board`'s 5-second follow timer, or None. Pre-S3e-7 it was the
    board widget's own `autoUpdateTimer`; since then it is the set follow's
    clock (AutonaSetFollowUtil), one per board."""
    from src.core.SetFollowService import SetFollowService
    fetcher = SetFollowService.fetcher
    timers = getattr(fetcher, "_timers", None) or {}
    return timers.get(board)


def _tick(board):
    timer = _followTimer(board)
    if timer is not None:
        timer.timeout.emit()


def _holdTimer(board):
    # Never the clock's tick: an hour away, after every step.
    timer = _followTimer(board)
    if timer is not None and timer.isActive():
        timer.start(HOUR_MS)


# ── the recorder ────────────────────────────────────────────────────────

class _Recorder:

    def __init__(self, app, fake, saves, boards):
        # `boards`: the numbers of the boards the scenario has.
        self.app = app
        self.fake = fake
        self.saves = saves
        self.boards = boards
        self.steps = []
        self._writes = []
        self._deltas = []
        self._responses = []

    def __enter__(self):
        from src.core.StateManager import StateManager

        real = StateManager.Set
        realUnset = StateManager.Unset

        def spySet(key, value=None, *args, **kwargs):
            if not key.endswith(".game_winners"):  # withoutGameWinners
                self._writes.append(["set", key, encode(value)])
            return real(key, value, *args, **kwargs)

        def spyUnset(key, *args, **kwargs):
            self._writes.append(["unset", key])
            return realUnset(key, *args, **kwargs)

        self._patches = [patch.object(StateManager, "Set", spySet),
                         patch.object(StateManager, "Unset", spyUnset)]
        for patcher in self._patches:
            patcher.start()
        self._subs = (
            (StateManager.observers.state_updated, self._onDelta),
            (StateManager.observers.state_big_change, self._onBig),
        )
        for channel, callback in self._subs:
            channel.subscribe(callback)
        return self

    def __exit__(self, *exc):
        for channel, callback in self._subs:
            channel.unsubscribe(callback)
        for patcher in reversed(self._patches):
            patcher.stop()
        return False

    def _onDelta(self, payload):
        self._deltas.append(encodeDelta(
            withoutGameWinners(payload.get("delta"))))

    def _onBig(self):
        self._deltas.append("BIG")

    def respond(self, *answer):
        self._responses.append(json.loads(json.dumps(answer, default=str)))

    def drain(self):
        """The main thread's queue until it is empty, then the oldest
        provider job, and again, until neither has anything left (see the
        `provider` fixture's stepped executor)."""
        from src.core.TaskExecutor import TaskExecutor

        executor = TaskExecutor.instance
        while True:
            # What one pass posts (a deferred refresh, a card torn down)
            # is run by the next.
            for _ in range(3):
                self.app.settle()
            if not executor.run_next():
                break

    def step(self, label, action):
        from src.core.SetFollowService import SetFollowService
        from src.core.StateManager import StateManager

        callsBefore = len(self.fake.calls)
        savesBefore = len(self.saves)
        self._writes, self._deltas, self._responses = [], [], []
        action()
        self.drain()
        ui = {}
        for number in self.boards:
            _holdTimer(number)
            # The crew board had no auto-update row.
            ui[str(number)] = None if number == 3 else {
                "follow": SetFollowService(number).Following() is not None}
        self.steps.append({
            "step": label,
            "calls": self.fake.calls[callsBefore:],
            "writes": self._writes,
            "deltas": self._deltas,
            "responses": self._responses,
            "db": self.saves[savesBefore:],
            "ui": ui,
            "pending": {str(n): StateManager.HasPendingChanges(f"score.{n}")
                        for n in self.boards},
        })

    def result(self):
        subtrees = {}
        for number in (1, 2, 3):
            subtree = withoutGameWinners(self.app.get(f"score.{number}"))
            subtrees[str(number)] = None if subtree is None else {
                "keys": list(subtree), "state": encode(subtree)}
        return {"steps": self.steps, "boards": subtrees,
                "streamQueue": encode(self.app.get("streamQueue")),
                "currentStream": encode(self.app.get("currentStream"))}


# ── golden ───────────────────────────────────────────────────────────────

FIELDS = ("calls", "writes", "deltas", "responses", "db", "ui", "pending")


def _followRow(ui):
    """The auto-update rows as compared since ADR-005 S4ac-3: shown or not
    (the label was the widget's)."""
    return {number: None if row is None else {"follow": row["follow"]}
            for number, row in ui.items()}


def _withoutTheRows(recording):
    """The recording without the game tracker's empty rows (ADR-005
    S4ac-4): their writes, the key in a published board (a delta row that
    carries the whole board) and the key in each board subtree."""
    def isRowsWrite(write):
        key = write[1].split(".")
        return (write == ["set", write[1], "{}"] and len(key) == 3
                and key[0] == "score" and key[2] == "stages")

    steps = [dict(step,
                  writes=[w for w in step["writes"] if not isRowsWrite(w)],
                  deltas=[d.replace(', "stages": {}', "")
                          for d in step["deltas"]])
             for step in recording["steps"]]
    boards = {number: None if board is None else {
        "keys": [key for key in board["keys"] if key != "stages"],
        "state": board["state"].replace(',"stages":{}', "")}
        for number, board in recording["boards"].items()}
    return dict(recording, steps=steps, boards=boards)


def _callsCompared(calls):
    """A step's provider calls as compared: the head-to-heads in order, and
    the others in order -- not where the head-to-head stands among them."""
    return {"headToHead": [c for c in calls if c[0] == "GetRecentSets"],
            "others": [c for c in calls if c[0] != "GetRecentSets"]}


def _check(name, recorded):
    if RECORD:
        golden = {}
        if GOLDEN_PATH.exists():
            golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
        golden[name] = recorded
        GOLDEN_PATH.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN_PATH.write_text(
            json.dumps(golden, ensure_ascii=False, indent=1),
            encoding="utf-8")
        return
    golden = withoutNoOpWrites(_withoutTheRows(
        json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))[name]))
    expectedSteps = golden["steps"]
    actualSteps = recorded["steps"]
    assert [s["step"] for s in actualSteps] == \
        [s["step"] for s in expectedSteps]
    expectedSteps = [dict(step, ui=_followRow(step["ui"]),
                          calls=_callsCompared(step["calls"]))
                     for step in expectedSteps]
    actualSteps = [dict(step, calls=_callsCompared(step["calls"]))
                   for step in actualSteps]
    differ = [f"{expected['step']!r}: {field}"
              for expected, actual in zip(expectedSteps, actualSteps)
              for field in FIELDS if actual[field] != expected[field]]
    if differ:
        expected, actual = next(
            (expected, actual)
            for expected, actual in zip(expectedSteps, actualSteps)
            if any(actual[field] != expected[field] for field in FIELDS))
        pytest.fail(f"{name}: differs at\n  " + "\n  ".join(differ)
                    + f"\nfirst step recorded: {json.dumps(expected)[:4000]}"
                    + f"\nfirst step now: {json.dumps(actual)[:4000]}")
    for key in ("boards", "streamQueue", "currentStream"):
        assert recorded[key] == golden[key], key


# ── fixtures ─────────────────────────────────────────────────────────────

# The locale the golden was recorded under: the recording machine's first
# UI language, which LoadLocale() falls back to when the settings name none.
RECORDED_LOCALE = "ja-Jpan-JP"
LOCALE_SETTINGS = ("program_language", "game_asset_language",
                   "fg_term_language")


@pytest.fixture(autouse=True)
def recordedLocale(autonaApp):
    """Every scenario under the recording's locale, whatever the machine's.

    The harness loads the locale as the app does -- with no language in the
    settings, the OS's UI language -- and two things recorded here follow
    it: the follow row's label is translated ("自動更新" / "Auto update")
    and a loaded player's country carries its names in the program and
    export locales ("日本" / "Japan"). The golden was recorded on a Japanese
    Windows; an English runner replayed every step with the other label and
    every load with the other names. Pinned the way the harness loads it at
    start-up (LoadLocale, LoadRoundNames), with the countries reloaded under
    it (the first card built loads them under whatever locale is current);
    afterwards all three are loaded again under the harness's own settings.
    No board is built on either side: autonaApp drops them after every
    test, and `provider` drops them before this is undone.
    """
    from src.core.SettingsManager import SettingsManager
    from src.core.CountryCatalog import CountryCatalog
    from src.Helpers.AutonaLocaleHelper import AutonaLocaleHelper

    def load():
        AutonaLocaleHelper.LoadLocale()
        AutonaLocaleHelper.LoadRoundNames()
        CountryCatalog.instance.Load()
        autonaApp.settle()

    realGet = SettingsManager.Get
    with patch.object(SettingsManager, "Get", lambda key, default=None: (
            RECORDED_LOCALE if key in LOCALE_SETTINGS
            else realGet(key, default))):
        load()
    try:
        yield
    finally:
        load()


@pytest.fixture
def settings(monkeypatch):
    """The settings a set load reads, as the test sets them (nothing is
    written to the harness's file): polling off as the desktop leaves it
    (SetFollowService.TurnOffPolling), overwriting on, the
    streamer's channel."""
    from src.core.SettingsManager import SettingsManager

    values = {"general.disable_autoupdate": True,
              "general.disable_overwrite": False,
              "twitch_username": STREAM}
    realGet = SettingsManager.Get
    monkeypatch.setattr(SettingsManager, "Get", lambda key, default=None: (
        values[key] if key in values else realGet(key, default)))
    return values


@pytest.fixture
def provider(autonaApp, monkeypatch):
    """The fake tournament on the real adapter, its jobs one at a time, and
    the state the loads read; undone afterwards.

    The jobs run on a stepped task executor (TaskExecutor(stepped=True), in
    place of TaskExecutor.instance): a job is queued, and `run_next()` runs
    the oldest one on a thread of its own once the main thread has nothing
    left to do (the recorder's drain). One schedule, the same on every run:
    with the real lanes, a job's answer landed before or after what the
    main thread was doing meanwhile (a statistics refresh the clear queued,
    say, against the stream queue's answer).

    On the tree this was recorded on, the jobs ran on the adapter's
    QThreadPool, stepped the same way by a stand-in that also kept every
    Worker alive until the scenario ended: a fetch answered through its own
    Worker's signals, which the garbage collector could take before the
    main thread delivered the queued answer (the set load then did
    nothing). Nothing needs keeping now: the answers cross through objects
    that live as long as the app (AutonaSetFollowUtil, the GUI executor;
    tests/test_provider_jobs.py pins it).
    """
    from src.AutonaTournamentDataProvider import AutonaTournamentDataProvider
    from src.core.StateManager import StateManager
    from src.core.TaskExecutor import TaskExecutor

    adapter = AutonaTournamentDataProvider.instance
    fake = _FakeProvider()
    assert TaskExecutor.instance.drain(10)
    stepped = TaskExecutor(stepped=True)
    monkeypatch.setattr(TaskExecutor, "instance", stepped)
    monkeypatch.setattr(adapter, "provider", fake)

    # The same starting point whatever ran before: no board built, the
    # bracket type ahead of every board's subtree, both stream queue keys
    # present.
    autonaApp.dropAllBoards()
    with StateManager.SaveBlock():
        for n in (1, 2, 3):
            StateManager.Unset(f"score.{n}")
        StateManager.Unset("score.bracket_type")
        StateManager.Set("score.bracket_type", "DOUBLE_ELIMINATION")
    StateManager.Set("provider_videogame", {"id": VIDEOGAME, "name": "G"})
    StateManager.Set("streamQueue", {})
    StateManager.Set("currentStream", "")
    autonaApp.loadCharacters()
    autonaApp.settle()
    try:
        yield fake
    finally:
        for board in (1, 2, 3):
            timer = _followTimer(board)
            if timer is not None:
                timer.stop()
        assert stepped.drain(30)
        autonaApp.settle()
        autonaApp.dropAllBoards()
        for key in ("provider_videogame", "score.bracket_type",
                    "streamQueue", "currentStream"):
            StateManager.Unset(key)
        autonaApp.settle()
        # What the last answers queued is dropped, as the stand-in pool
        # dropped it.
        stepped.shutdown(5)


@pytest.fixture
def playerDB(monkeypatch):
    """The local player database: what the loads read ({DB tag: record})
    and what they save (the returned list, recorded per step)."""
    from src.core.PlayerDB import PlayerDB
    instance = PlayerDB.instance
    players = {}
    saves = []
    monkeypatch.setattr(instance, "database", players)
    monkeypatch.setattr(
        instance, "AddPlayers",
        lambda records, overwrite=False, deferRefresh=False: saves.append(
            json.loads(json.dumps([records, overwrite], default=str))))
    monkeypatch.setattr(instance, "SaveDB", lambda: None)
    monkeypatch.setattr(instance, "NotifyChanged", lambda: None)
    return players, saves


@pytest.fixture
def web(autonaApp, monkeypatch):
    """The legacy routes, /api/v1 and Socket.IO, as the app registers them;
    requests run on the test thread (the GUI thread)."""
    from src import AutonaApiV1
    from src.AutonaApiV1 import api_v1
    from src.AutonaWebServer import WebServer, _build_web_app

    app, socketio = _build_web_app()
    app.register_blueprint(api_v1)
    if hasattr(autonaApp, "actions"):
        # The recording tree (before ADR-005 S3e-9) handed the server the
        # board's actions object; the current one has none to hand.
        actions = autonaApp.actions()
        monkeypatch.setattr(WebServer, "actions", actions, raising=False)
        monkeypatch.setattr(AutonaApiV1, "_actions", actions, raising=False)
        monkeypatch.setattr(AutonaApiV1, "_initialized", True, raising=False)
    monkeypatch.setattr(WebServer, "socketio", socketio)
    client = app.test_client()
    client.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    ws = socketio.test_client(app, flask_test_client=client)
    ws.get_received()
    return client, ws


def _get(rec, client, path):
    response = client.get(path)
    rec.respond(path, response.status_code, response.get_data(as_text=True))


def _post(rec, client, path, body):
    response = client.post(path, data=body)
    rec.respond(path, response.status_code, response.get_data(as_text=True))


def _v1(rec, client, path, body=None):
    response = client.post(path, json=body or {})
    payload = response.get_json(silent=True) or {}
    rec.respond(path, response.status_code, payload.get("ok"),
                (payload.get("error") or {}).get("code"))


def _event(rec, ws, event, message):
    ws.emit(event, json.dumps(message))
    rec.respond(event, [[e["name"], e["args"]] for e in ws.get_received()])


# ── scenarios ────────────────────────────────────────────────────────────

def test_loading_sets_from_the_web(autonaApp, settings, provider, playerDB,
                                   web):
    """Polling off (as the board leaves it): the legacy route, the
    Socket.IO event and /api/v1's load-set, the same set again, a clear in
    between, the database merge of general.disable_overwrite, the team
    board, and the boards that have no set to load."""
    client, ws = web
    players, saves = playerDB
    for number in (1, 2, 3):
        autonaApp.ready(number)
    autonaApp.settle()

    with _Recorder(autonaApp, provider, saves, (1, 2, 3)) as rec:
        rec.step("legacy load-set 1001", lambda: _get(
            rec, client, "/scoreboard1-load-set?set=1001"))
        rec.step("the same set again (Socket.IO)", lambda: _event(
            rec, ws, "load_set", {"scoreboardNumber": "1", "set": "1001"}))
        rec.step("v1 load-set 1002 without mains", lambda: _v1(
            rec, client, "/api/v1/scoreboards/1:load-set",
            {"setId": 1002, "noMains": True}))
        rec.step("legacy load-set without a set", lambda: _get(
            rec, client, "/scoreboard1-load-set"))
        rec.step("get-set", lambda: _get(rec, client, "/scoreboard1-get-set"))
        rec.step("legacy reset-players", lambda: _get(
            rec, client, "/scoreboard1-reset-players"))
        rec.step("get-set after the clear", lambda: _get(
            rec, client, "/scoreboard1-get-set"))
        rec.step("1002 again, legacy no-mains", lambda: _get(
            rec, client, "/scoreboard1-load-set?set=1002&no-mains"))

        def merged():
            settings["general.disable_overwrite"] = True
            players["SP ECHO"] = {"gamerTag": "ECHO", "prefix": "SP",
                                  "twitter": "echo_db", "pronoun": "they",
                                  "id": [55, 550]}
            _get(rec, client, "/scoreboard1-load-set?set=1003")
        rec.step("disable_overwrite: 1003 merged with the database", merged)

        def overwriting():
            settings["general.disable_overwrite"] = False
            _event(rec, ws, "load_set", {"scoreboardNumber": "1",
                                         "set": 1001, "no-mains": True})
        rec.step("Socket.IO load_set with a number", overwriting)
        rec.step("apply", lambda: _v1(
            rec, client, "/api/v1/scoreboards/1:apply"))
        rec.step("team board 4001", lambda: _get(
            rec, client, "/scoreboard2-load-set?set=4001"))
        rec.step("crew board", lambda: (
            _get(rec, client, "/scoreboard3-load-set?set=1001"),
            _v1(rec, client, "/api/v1/scoreboards/3:load-set",
                {"setId": 1001})))
        rec.step("a board that is not one", lambda: _get(
            rec, client, "/scoreboard4-load-set?set=1001"))
        rec.step("v1 without a set id", lambda: _v1(
            rec, client, "/api/v1/scoreboards/1:load-set", {}))
    _check("web loads", rec.result())


def test_following_a_set_a_station_and_a_stream(autonaApp, settings,
                                                provider, playerDB, web):
    """Polling on: the set window's set, the ticks, a clear while
    following, the station window's station (the queue behind it, the
    station moving on, emptying), the stream, a set loaded while following
    the stream, the cancel button."""
    client, ws = web
    _, saves = playerDB
    settings["general.disable_autoupdate"] = False
    from src.core.SetFollowService import SetFollowService
    board = autonaApp.ready(1)
    follow = SetFollowService(board)
    autonaApp.settle()
    provider.stations["77"] = [_node(3001), _node(3002, (3, 4))]
    provider.streams[STREAM] = _node(2001, (5, 6), state=1)
    station = {"type": "station", "id": 77, "identifier": "4",
               "stream": ""}
    stream = {"type": "stream", "id": 5, "identifier": STREAM}

    # What the board's set and station windows and its cancel button ran
    # (they went in ADR-005 S4ac-3): its set follow's LoadSet /
    # FollowStation / StopFollowing(forget=True).
    with _Recorder(autonaApp, provider, saves, (1,)) as rec:
        rec.step("set window: 1001", lambda: follow.LoadSet(
            {"id": 1001, "p1_name": "ALPHA", "p2_name": "BRAVO",
             "auto_update": "set"}))
        rec.step("tick", lambda: _tick(board))
        rec.step("tick again", lambda: _tick(board))
        rec.step("web reset-players while following", lambda: _get(
            rec, client, "/scoreboard1-reset-players"))
        rec.step("tick after the clear", lambda: _tick(board))
        rec.step("station window: station 4",
                 lambda: follow.FollowStation(
                     copy.deepcopy(station)))
        rec.step("tick on the station", lambda: _tick(board))
        rec.step("web clear-all while following the station", lambda: _get(
            rec, client, "/scoreboard1-clear-all"))
        rec.step("tick after the clear: the station's set again",
                 lambda: _tick(board))

        def movedOn():
            provider.stations["77"] = [_node(3002, (3, 4)), _node(1003)]
            _tick(board)
        rec.step("the station moves on", movedOn)

        def emptied():
            provider.stations["77"] = []
            _tick(board)
        rec.step("the station empties", emptied)
        rec.step("stream window: the channel",
                 lambda: follow.FollowStation(
                     copy.deepcopy(stream)))
        rec.step("tick on the stream", lambda: _tick(board))
        rec.step("set window while following the stream",
                 lambda: follow.LoadSet(
                     {"id": 1002, "auto_update": "set"}))
        rec.step("tick on the set", lambda: _tick(board))
        rec.step("cancel", lambda: follow.StopFollowing(forget=True))
        rec.step("tick after cancelling", lambda: _tick(board))
        rec.step("get-set", lambda: _get(rec, client, "/scoreboard1-get-set"))
        rec.step("web load-set while polling", lambda: _get(
            rec, client, "/scoreboard1-load-set?set=1003"))
        rec.step("tick on the web's set", lambda: _tick(board))
        rec.step("cancel again", lambda: follow.StopFollowing(forget=True))
    _check("following", rec.result())


def test_post_score(autonaApp, settings, provider, playerDB, web):
    """POST /score and the Socket.IO score event: a set's entrants, one
    player (saved to the database), a payload with neither, the bracket
    type, the team and crew boards, and what each answers."""
    client, ws = web
    _, saves = playerDB
    for number in (1, 2, 3):
        autonaApp.ready(number)
    autonaApp.settle()

    def score(body):
        return json.dumps(body)

    with _Recorder(autonaApp, provider, saves, (1, 2, 3)) as rec:
        rec.step("entrants", lambda: _post(rec, client, "/score", score({
            "team1score": 2, "round_name": "Winners Final",
            "overwrite": True, "bestOf": 5, "tournament_phase": "Top 8",
            "bracket_type": "SINGLE_ELIMINATION",
            "entrants": copy.deepcopy(SETS[1001])})))
        rec.step("mains only", lambda: _post(rec, client, "/score", score({
            "scoreboard": "1", "has_selection_data": True,
            "entrants": copy.deepcopy(SETS[1002])})))
        rec.step("entrants without mains", lambda: _post(
            rec, client, "/score", score({
                "scoreboard": 1, "overwrite": True, "no_mains": True,
                "team2score": 1, "entrants": copy.deepcopy(SETS[1003])})))
        rec.step("one player, saved", lambda: _post(
            rec, client, "/score", score({
                "team": "2", "player": "1", "data": {
                    "gamerTag": "SAVED", "prefix": "DB", "twitter": "s_tw",
                    "id": [5, 50], "savePlayerToDb": True,
                    "mains": {HARNESS_GAME: [["Peach", 2]]}}})))
        rec.step("one player and a bracket type", lambda: _post(
            rec, client, "/score", score({
                "team": 1, "player": 1, "data": {"gamerTag": "ONLY"},
                "bracket_type": "DOUBLE_ELIMINATION", "team1score": 1})))
        rec.step("a team the board does not have", lambda: _post(
            rec, client, "/score", score({
                "team": "3", "player": "1", "data": {"gamerTag": "NOPE"},
                "round_name": "Losers Final"})))
        rec.step("a player the team does not have", lambda: _post(
            rec, client, "/score", score({
                "team": "1", "player": "2", "data": {"gamerTag": "NOPE"}})))
        rec.step("neither entrants nor a player", lambda: _post(
            rec, client, "/score", score({
                "round_name": "Grand Final", "bracket_type": "ROUND_ROBIN",
                "team1losers": True})))
        rec.step("a board number that is not one", lambda: _post(
            rec, client, "/score", score({
                "scoreboard": "abc", "team2score": 2})))
        rec.step("no entrant at all", lambda: _post(
            rec, client, "/score", score({"overwrite": True,
                                          "entrants": [[], []]})))
        rec.step("entrants again after none", lambda: _post(
            rec, client, "/score", score({
                "overwrite": True, "entrants": copy.deepcopy(SETS[1001])})))
        rec.step("Socket.IO score", lambda: _event(rec, ws, "score", {
            "scoreboard": "1", "team1score": 3, "round_name": "From WS"}))
        rec.step("team board", lambda: _post(rec, client, "/score", score({
            "scoreboard": "2", "overwrite": True,
            "bracket_type": "DOUBLE_ELIMINATION",
            "p1_name": "Team Left", "p2_name": "Team Right",
            "entrants": copy.deepcopy(SETS[4001])})))
        rec.step("crew board", lambda: _post(rec, client, "/score", score({
            "scoreboard": "3", "round_name": "Crew Final", "bestOf": 3,
            "team1score": 2, "entrants": copy.deepcopy(SETS[1001])})))
        rec.step("a board that is not one", lambda: _post(
            rec, client, "/score", score({"scoreboard": "4"})))
        rec.step("a null board", lambda: _post(
            rec, client, "/score", score({"scoreboard": None})))
        rec.step("not JSON", lambda: _post(rec, client, "/score", "{nope"))
    _check("post_score", rec.result())
