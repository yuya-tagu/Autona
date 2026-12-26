"""The tournament provider's fetches as jobs of the task executor
(ADR-005 S3f-2).

Until S3f-2 every fetch of the provider adapter (AutonaTournamentDataProvider)
was a Worker on a QThreadPool of its own, answering through the Worker's
signals object. Nothing kept that object alive until the queued answer was
delivered, so the garbage collector could take it first, and the answer was
silently lost. Pinned here:

- every fetch answers once, on the GUI thread, with nothing of the caller's
  kept and a garbage collection in between (the answer is handed to the
  long-lived GUI executor from the job's `then`); the fetch itself runs on
  a job-lane thread, called as the Worker called it (with a progress
  callback and a cancel event);
- (the set list and station loads, and their delivery by load number, went
  with their only consumer, the Qt set selection window: ADR-005 Qt model
  cleanup PR1);
- RunWithProvider runs its job on the job lane with its status shown and
  cleared, and starts nothing without a provider or after the shutdown;
- the provider's own entrants fetch is a job too, and the provider stops
  between requests once the app shuts down (no request, the backoff cut
  short, the entrants neither saved nor announced);
- the player DB relay no longer waits for the GUI thread
  (gui_thread_async), so a job never does;

And since S3f-3, the Start.gg provider's own parallel requests:

- they go to the fan-out lane, so fetches filling every job thread still
  finish (they were Workers on the pool those fetches ran on);
- nothing fetches the sets queued at a station any more: the fetch never
  ran, and nothing showed what it would have answered;
- the provider package has no pool or wait of its own: no
  ThreadPoolExecutor, no as_completed. (Nothing in src/ -- the adapter and
  the EVENT panel included -- names a Worker, a QRunnable or a QThreadPool:
  tests/test_task_executor.py, since ADR-005 S3f-6.)
"""
import ast
import copy
import gc
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.core.TaskExecutor import (
    FANOUT_THREAD_PREFIX, JOB_THREAD_PREFIX, TaskExecutor)

PROJECT_ROOT = Path(__file__).resolve().parents[1]

WAIT = 10  # seconds; what a test waits at most for something that must happen


def _onMain():
    return threading.current_thread() is threading.main_thread()


def _pump(done):
    """Process the GUI thread's events until `done()` (or WAIT seconds)."""
    from qtpy.QtCore import QCoreApplication
    deadline = time.monotonic() + WAIT
    while not done() and time.monotonic() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.001)
    # Anything else already queued (a second answer would be) lands too.
    QCoreApplication.processEvents()


@pytest.fixture
def adapter(autonaApp, monkeypatch):
    """The session's provider adapter, with no provider of the session's
    loaded; every job it started is drained afterwards."""
    from src.AutonaTournamentDataProvider import AutonaTournamentDataProvider
    adapter = AutonaTournamentDataProvider.instance
    monkeypatch.setattr(adapter, "provider", None)
    try:
        yield adapter
    finally:
        assert TaskExecutor.instance.drain(WAIT)
        _pump(lambda: True)


@pytest.fixture
def executor(autonaApp, monkeypatch):
    """Put an executor of the test's own in place of the session's (whose
    jobs are finished first), and shut it down afterwards."""
    assert TaskExecutor.instance.drain(WAIT)
    made = []

    def make(**kwargs):
        made.append(TaskExecutor(**kwargs))
        monkeypatch.setattr(TaskExecutor, "instance", made[-1])
        return made[-1]

    try:
        yield make
    finally:
        for each in made:
            each.shutdown(WAIT)


class _Fetch:
    """A provider method: records how it was called and on which thread,
    and answers `value` once the gate opens."""

    def __init__(self, gate, value, progress=()):
        self.gate = gate
        self.value = value
        self.progress = progress
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append((threading.current_thread().name, kwargs))
        assert self.gate.wait(WAIT)
        for step in self.progress:
            kwargs["progress_callback"](*step)
        return self.value


def _connect(signal, answers, tag):
    def record(*args):
        answers.append((tag, args, _onMain()))
    signal.connect(record)
    return lambda: signal.disconnect(record)


# kind -> (provider method, its answer, the answers the app sees)
FETCHES = {
    "tournament data": (
        "GetTournamentData", {"tournamentName": "T"},
        [("data", ({"tournamentName": "T", "initial_load": False},))]),
    "phases": (
        "GetTournamentPhases", [{"id": 7, "name": "Pools"}],
        [("phases", ([{"id": 7, "name": "Pools"}],))]),
}


def _start(adapter, kind, answers):
    """Ask for `kind` the way the app does, keeping nothing of the call;
    the disconnects."""
    signals = adapter.signals
    if kind == "tournament data":
        undo = [_connect(signals.tournament_data_updated, answers, "data")]
        adapter.GetTournamentData()
    elif kind == "phases":
        undo = [_connect(signals.tournament_phases_updated, answers,
                         "phases")]
        adapter.GetTournamentPhases()
    return undo


@pytest.mark.parametrize("kind", list(FETCHES))
def test_each_fetch_answers_once_on_the_gui_thread_after_a_collection(
        adapter, kind):
    method, value, expected = FETCHES[kind]
    gate = threading.Event()
    # A copy: the adapter completes the tournament data in place.
    fetch = _Fetch(gate, copy.deepcopy(value))
    adapter.provider = SimpleNamespace(**{method: fetch})
    answers = []

    undo = _start(adapter, kind, answers)
    try:
        # The job is in flight and nothing of the call is referenced: what
        # used to carry the answer (a Worker's signals) could go here.
        gc.collect()
        gate.set()
        assert TaskExecutor.instance.drain(WAIT)
        gc.collect()
        assert answers == []  # handed to the GUI thread, not delivered yet
        _pump(lambda: len(answers) >= len(expected))
    finally:
        for disconnect in undo:
            disconnect()

    assert [(tag, args) for tag, args, _main in answers] == expected
    assert all(main for _tag, _args, main in answers)
    [(thread, kwargs)] = fetch.calls
    assert thread.startswith(JOB_THREAD_PREFIX)
    # Called as the Worker called it.
    assert "progress_callback" in kwargs and "cancel_event" in kwargs


@pytest.mark.parametrize("then", ["another tournament", "no tournament"])
def test_the_data_of_a_tournament_no_longer_loaded_is_dropped(
        adapter, executor, then):
    """ADR-005 S4g review M2: a tournament replaced while its data was on
    the way -- by another (or the same URL loaded again by force: a new
    provider either way) whose data has arrived and been applied, or by
    none -- used to have its data delivered late: written over the new
    tournament's tournamentInfo.*, and settling the new one's status
    (TournamentService.PayloadApplied) with the old one's. It is dropped on
    the GUI thread now, ahead of tournament_data_updated -- what both of
    them follow (bootstrap.wire_tournament_data)."""
    jobs = executor(stepped=True)
    gate = threading.Event()
    gate.set()
    old = _Fetch(gate, {"tournamentName": "Old Cup"})
    new = _Fetch(gate, {"tournamentName": "New Cup"})
    answers = []
    undo = _connect(adapter.signals.tournament_data_updated, answers, "data")
    try:
        adapter.provider = SimpleNamespace(GetTournamentData=old)
        adapter.GetTournamentData()
        if then == "no tournament":
            adapter.provider = None
        else:
            adapter.provider = SimpleNamespace(GetTournamentData=new)
            adapter.GetTournamentData()
            # The new tournament's data arrives first and is applied...
            assert jobs.run_next(newest=True)
            _pump(lambda: answers)
        # ...and the old one's comes late.
        assert jobs.run_next()
        _pump(lambda: True)
    finally:
        undo()

    assert old.calls and [args for _tag, args, _main in answers] == (
        [] if then == "no tournament"
        else [({"tournamentName": "New Cup", "initial_load": False},)])


def test_a_load_whose_key_was_refused_keeps_the_tournament_s_information(
        adapter, monkeypatch):
    """The load forced by a Hivee API key saved or removed, refused
    (key_rejected): not applied -- tournamentInfo.* is neither replaced
    nor cleared -- but the load's status settles on it."""
    from src.core.TournamentService import TournamentService
    settled = []
    monkeypatch.setattr(TournamentService, "instance", SimpleNamespace(
        PayloadApplied=lambda data, applied: settled.append(
            (dict(data), applied, _onMain()))))
    answers = []
    undo = _connect(adapter.signals.tournament_data_updated, answers, "data")
    try:
        adapter.provider = SimpleNamespace(
            GetTournamentData=lambda **_kwargs: {"_loadError":
                                                 "key_rejected"})
        adapter.GetTournamentData()
        assert TaskExecutor.instance.drain(WAIT)
        _pump(lambda: settled)
    finally:
        undo()
    assert answers == []
    assert settled == [({"_loadError": "key_rejected"}, False, True)]


@pytest.mark.parametrize("then", ["another tournament", "no tournament"])
def test_the_phases_of_a_tournament_no_longer_loaded_are_dropped(
        adapter, executor, then):
    """The phases, as the data above: a replaced tournament's phases used
    to be delivered late, overwriting the new one's pool names
    (MatchNameCandidates) -- or the [] UnloadTournament emitted."""
    jobs = executor(stepped=True)
    gate = threading.Event()
    gate.set()
    old = _Fetch(gate, [{"id": 1, "name": "Old Pools"}])
    new = _Fetch(gate, [{"id": 2, "name": "New Pools"}])
    answers = []
    undo = _connect(adapter.signals.tournament_phases_updated, answers,
                    "phases")
    try:
        adapter.provider = SimpleNamespace(GetTournamentPhases=old)
        adapter.GetTournamentPhases()
        if then == "no tournament":
            adapter.provider = None
        else:
            adapter.provider = SimpleNamespace(GetTournamentPhases=new)
            adapter.GetTournamentPhases()
            # The new tournament's phases arrive first...
            assert jobs.run_next(newest=True)
            _pump(lambda: answers)
        # ...and the old one's come late.
        assert jobs.run_next()
        _pump(lambda: True)
    finally:
        undo()

    assert old.calls and [args for _tag, args, _main in answers] == (
        [] if then == "no tournament"
        else [([{"id": 2, "name": "New Pools"}],)])


def test_the_statistics_fetches_are_jobs_called_as_the_worker_called_them(
        adapter):
    gate = threading.Event()
    gate.set()
    fetches = {name: _Fetch(gate, None) for name in (
        "GetRecentSets", "GetLastSets", "GetPlayerHistoryStandings")}
    adapter.provider = SimpleNamespace(**fetches)
    answered = []
    callback = SimpleNamespace(emit=answered.append)

    adapter.GetRecentSets(callback, [1, 10], [2, 20], 1386)
    adapter.GetLastSets(callback, [1, 10], 1)
    adapter.GetPlayerHistoryStandings(callback, [1, 10], 2, 1386)
    assert TaskExecutor.instance.drain(WAIT)

    for name, fetch in fetches.items():
        [(thread, kwargs)] = fetch.calls
        assert thread.startswith(JOB_THREAD_PREFIX), name
        assert "progress_callback" in kwargs and "cancel_event" in kwargs
        # The provider answers on what it is handed: the caller's callback
        # (behind the shutdown's check, see the test below).
        kwargs["callback"].emit(name)
    assert answered == list(fetches)
    assert fetches["GetLastSets"].calls[0][1]["playerID"] == 1


def _flush():
    """Process what the GUI thread has queued (nothing is expected)."""
    from qtpy.QtCore import QCoreApplication
    for _ in range(3):
        QCoreApplication.processEvents()


@pytest.mark.parametrize("path", ["the adapter's fetch", "a statistic",
                                  "the set follow's fetch"])
def test_an_answer_made_after_the_stop_is_dropped(adapter, executor, path):
    """The app quits while a fetch runs: the shutdown cut its requests
    short, so it answers {} or an empty list. That is no answer: written,
    it would empty the tournament info, a statistic or the stream queue
    while the shutdown waits (ADR-005 S3f-2 review)."""
    from src.core.SetFollowService import SetFollowService

    jobs = executor()
    entered, gate = threading.Event(), threading.Event()
    answers = []

    def blocking(**kwargs):
        entered.set()
        assert gate.wait(WAIT)
        if "callback" in kwargs:
            kwargs["callback"].emit([])
        return {}

    undo = []
    try:
        if path == "the adapter's fetch":
            adapter.provider = SimpleNamespace(GetTournamentData=blocking)
            undo.append(_connect(adapter.signals.tournament_data_updated,
                                 answers, "data"))
            adapter.GetTournamentData()
        elif path == "a statistic":
            adapter.provider = SimpleNamespace(GetLastSets=blocking)
            adapter.GetLastSets(SimpleNamespace(emit=answers.append),
                                [1, 10], 1)
        else:
            adapter.provider = SimpleNamespace(GetStreamQueue=blocking)
            undo.append(_connect(adapter.signals.stream_queue_loaded,
                                 answers, "queue"))
            assert SetFollowService.fetcher.StreamQueue()
        assert entered.wait(WAIT)
        assert jobs.shutdown(0.05) is False  # stopping; the fetch still runs
        gate.set()
        assert jobs.shutdown(WAIT)           # and now it has answered
        _flush()
    finally:
        for disconnect in undo:
            disconnect()

    assert answers == []


def test_run_with_provider_runs_on_the_job_lane_with_its_status(
        adapter, monkeypatch):
    from src.core.StatusService import StatusService
    shown = []
    push, pop = StatusService.Push, StatusService.Pop

    def spyPush(code, *args):
        token = push(code, *args)
        shown.append(("push", code, token))
        return token

    def spyPop(token):
        shown.append(("pop", token))
        pop(token)

    monkeypatch.setattr(StatusService, "Push", spyPush)
    monkeypatch.setattr(StatusService, "Pop", spyPop)
    provider = adapter.provider = SimpleNamespace(name="fake")
    ran = []

    # The status is a code (ADR-005 S-final SF-2), shown while the job runs.
    assert adapter.RunWithProvider(
        lambda given: ran.append((given, threading.current_thread().name)),
        status="top8_import")
    assert TaskExecutor.instance.drain(WAIT)

    [(given, thread)] = ran
    assert given is provider and thread.startswith(JOB_THREAD_PREFIX)
    token = shown[0][-1]
    assert shown == [("push", "top8_import", token), ("pop", token)]
    assert token not in StatusService._jobs


def test_run_with_provider_starts_nothing_without_a_provider_or_after_the_shutdown(
        adapter, executor):
    ran = []
    assert adapter.RunWithProvider(ran.append) is False

    adapter.provider = SimpleNamespace(name="fake")
    executor().shutdown(WAIT)
    assert adapter.RunWithProvider(ran.append) is False
    assert ran == []


# ── the tournament's data again, and the game it names ───────────────────

URL_OF_THE_DATA = "https://www.start.gg/tournament/t/event/e"


def _dataProvider(fetch, videogame=7):
    return SimpleNamespace(url=URL_OF_THE_DATA, videogame=videogame,
                           GetTournamentData=fetch)


@pytest.fixture
def selections(adapter, monkeypatch):
    """What the adapter asked of the shell's selector: (game, done) each."""
    asked = []
    monkeypatch.setattr(
        adapter, "selectGameFromStartGGId",
        lambda gameid, done=None: asked.append((gameid, done)))
    return asked


def test_the_refresh_is_over_once_the_game_it_names_is_loaded(
        adapter, selections):
    """ResultService.LoadStandings fetches the standings after it: a load is
    the loader's, and ends later than the data that asked for it."""
    answers = []
    undo = _connect(adapter.signals.tournament_data_updated, answers, "data")
    dones = []
    try:
        adapter.provider = _dataProvider(
            lambda **_kwargs: {"tournamentName": "T", "_videogame": 7})

        assert adapter.RefreshTournamentData(
            lambda: dones.append((len(answers), _onMain()))) is True

        assert TaskExecutor.instance.drain(WAIT)
        _pump(lambda: selections and selections[-1][1] is not None)

        # The data is in and the game is being loaded: not over yet.
        assert [answer[1][0]["tournamentName"] for answer in answers] == ["T"]
        assert dones == []
        gameid, gameLoaded = selections[-1]
        assert gameid == 7

        # The loader ends the attempt on a thread of its own.
        thread = threading.Thread(target=gameLoaded)
        thread.start()
        thread.join(WAIT)
        _pump(lambda: dones)

        assert dones == [(1, True)]
    finally:
        undo()


@pytest.mark.parametrize("fetch", [
    lambda **_kwargs: {},          # an answer that says nothing
    lambda **_kwargs: 1 / 0,
    # Only why it could not be read (Hivee refused the API key): the
    # tournament's information is not emptied.
    lambda **_kwargs: {"_loadError": "key_rejected"},
])
def test_a_refresh_whose_data_did_not_come_goes_on_to_the_game(
        adapter, selections, fetch):
    answers = []
    undo = _connect(adapter.signals.tournament_data_updated, answers, "data")
    dones = []
    try:
        adapter.provider = _dataProvider(fetch)

        assert adapter.RefreshTournamentData(lambda: dones.append(1)) is True
        assert TaskExecutor.instance.drain(WAIT)
        _pump(lambda: selections)

        # Nothing written over the tournament's name.
        assert answers == []
        assert [gameid for gameid, _done in selections] == [7]
        selections[0][1]()
        _pump(lambda: dones)
        assert dones == [1]
    finally:
        undo()


def test_a_refresh_with_no_game_named_is_over_with_the_data(adapter, selections):
    dones = []
    adapter.provider = _dataProvider(lambda **_kwargs: {"tournamentName": "T"},
                                     videogame=None)

    assert adapter.RefreshTournamentData(
        lambda: dones.append(_onMain())) is True
    assert TaskExecutor.instance.drain(WAIT)
    _pump(lambda: dones)

    assert dones == [True]
    assert selections == []


def test_a_refresh_of_a_tournament_replaced_meanwhile_is_over_having_done_nothing(
        adapter, selections):
    answers = []
    undo = _connect(adapter.signals.tournament_data_updated, answers, "data")
    dones = []
    other = _dataProvider(lambda **_kwargs: {})

    def fetch(**_kwargs):
        adapter.provider = other
        return {"tournamentName": "Old", "_videogame": 7}

    try:
        adapter.provider = _dataProvider(fetch)

        assert adapter.RefreshTournamentData(lambda: dones.append(1)) is True
        assert TaskExecutor.instance.drain(WAIT)
        _pump(lambda: dones)

        assert answers == []
        assert selections == []
        assert dones == [1]
    finally:
        undo()


def test_a_selector_that_raises_does_not_leave_the_refresh_unfinished(
        adapter, monkeypatch):
    def boom(_gameid, done=None):
        raise RuntimeError("no")

    monkeypatch.setattr(adapter, "selectGameFromStartGGId", boom)
    dones = []
    adapter.provider = _dataProvider(lambda **_kwargs: {"tournamentName": "T"})

    assert adapter.RefreshTournamentData(lambda: dones.append(1)) is True
    assert TaskExecutor.instance.drain(WAIT)
    _pump(lambda: dones)

    assert dones == [1]


def test_a_refresh_starts_nothing_without_a_provider_or_after_the_shutdown(
        adapter, executor):
    dones = []
    assert adapter.RefreshTournamentData(lambda: dones.append(1)) is False

    fetched = []
    adapter.provider = _dataProvider(lambda **_kwargs: fetched.append(1))
    executor().shutdown(WAIT)

    assert adapter.RefreshTournamentData(lambda: dones.append(1)) is False
    assert fetched == [] and dones == []


# ── the Start.gg provider ────────────────────────────────────────────────


URL = "https://www.start.gg/tournament/t/event/e"


@pytest.fixture
def startgg(autonaApp):
    from src.TournamentDataProvider.StartGGDataProvider import (
        StartGGDataProvider)
    return StartGGDataProvider(URL, None)


def test_the_entrants_fetch_is_a_job(startgg, executor, monkeypatch):
    jobs = executor(stepped=True)
    calls = []
    monkeypatch.setattr(startgg, "GetEntrantsWorker", lambda **kwargs: calls.append(
        (threading.current_thread().name, kwargs)))

    startgg.GetEntrants()
    assert jobs.queued() == 1 and calls == []
    assert jobs.run_next()

    [(thread, kwargs)] = calls
    assert thread.startswith(JOB_THREAD_PREFIX)
    assert kwargs == {"eventSlug": "tournament/t/event/e",
                      "progress_callback": None, "cancel_event": None}


def test_no_request_is_made_once_the_app_shuts_down(startgg, executor):
    executor().shutdown(WAIT)
    requests = []

    assert startgg.QueryRequests(
        "https://example.invalid", type=lambda *a, **k: requests.append(a)) \
        == {}
    assert requests == []


def test_the_shutdown_cuts_the_retry_backoff_short(startgg, executor):
    jobs = executor()
    requests = []

    def failing(*args, **kwargs):
        requests.append(args)
        jobs.shutdown(WAIT)  # the app quits while this request fails
        raise ConnectionError("down")

    started = time.monotonic()
    assert startgg.QueryRequests("https://example.invalid", type=failing) == {}

    assert len(requests) == 1
    # The first backoff alone is a second when nothing stops it.
    assert time.monotonic() - started < 0.9


@pytest.mark.parametrize("when", ["between pages", "during a request",
                                  "another tournament was loaded",
                                  "never (the control)"])
def test_the_entrants_fetch_stops_without_saving_or_announcing(
        startgg, executor, monkeypatch, when):
    from src.AutonaPlayerDB import AutonaPlayerDB
    from src.core.PlayerDB import PlayerDB
    from src.core.StatusService import StatusService

    jobs = executor()
    done = []
    monkeypatch.setattr(PlayerDB.instance, "AddPlayers",
                        lambda players, deferRefresh=False: None)
    monkeypatch.setattr(PlayerDB.instance, "SaveDB",
                        lambda: done.append("save"))
    monkeypatch.setattr(PlayerDB.instance, "NotifyChanged",
                        lambda: done.append("announce"))
    monkeypatch.setattr(
        AutonaPlayerDB, "SetTournamentPlayers",
        lambda tags, cancel_event=None: done.append(("tags", cancel_event)))
    popped = []
    pop = StatusService.Pop
    monkeypatch.setattr(StatusService, "Pop",
                        lambda token: (popped.append(token), pop(token)))
    pages = []
    cancel = threading.Event()

    def query(*args, **kwargs):
        pages.append(kwargs["jsonParams"]["variables"]["page"])
        if when == "another tournament was loaded":
            cancel.set()  # the adapter's, on the GUI thread
        elif when != "never (the control)":
            jobs.shutdown(WAIT)
        if when == "during a request":
            return {}  # what QueryRequests answers once it is stopped
        return {"data": {"event": {"entrants": {
            "pageInfo": {"totalPages": 2}, "nodes": []}}}}

    monkeypatch.setattr(startgg, "QueryRequests", query)
    startgg.GetEntrantsWorker("tournament/t/event/e", None, cancel)

    assert len(popped) == 1  # the status is cleared either way
    if when == "never (the control)":
        assert pages == [1, 2]
        # The tags go with the fetch's cancel event: the GUI thread drops
        # them if another tournament was loaded by then (test below).
        assert done == ["save", ("tags", cancel), "announce"]
    else:
        assert pages == [1]
        assert done == []


def _entrantsPages(startgg, monkeypatch, query):
    """GetEntrantsWorker with `query(page)` as start.gg, for the pages of an
    event (`_entrantsPage`). What it hands over, by what takes it."""
    from src.AutonaPlayerDB import AutonaPlayerDB
    from src.core.PlayerDB import PlayerDB

    given = {"added": [], "saves": 0, "tags": None, "announced": 0}

    def count(what):
        given[what] += 1

    monkeypatch.setattr(
        PlayerDB.instance, "AddPlayers",
        lambda players, deferRefresh=False: given["added"].extend(
            player["gamerTag"] for player in players))
    monkeypatch.setattr(PlayerDB.instance, "SaveDB", lambda: count("saves"))
    monkeypatch.setattr(PlayerDB.instance, "NotifyChanged",
                        lambda: count("announced"))
    monkeypatch.setattr(
        AutonaPlayerDB, "SetTournamentPlayers",
        lambda tags, cancel_event=None: given.update(tags=set(tags)))
    monkeypatch.setattr(
        startgg, "QueryRequests",
        lambda *args, jsonParams=None, **kwargs: query(
            jsonParams["variables"]["page"]))
    return given


def _entrantsPage(page, pages):
    """Two entrants of `page`: "P<page>a" and "P<page>b"."""
    return {"data": {"event": {"entrants": {
        "pageInfo": {"totalPages": pages},
        "nodes": [{"initialSeedNum": page * 10 + place, "participants": [{
            "player": {"id": page * 10 + place, "gamerTag": f"P{page}{name}"},
            "user": {"id": page * 100 + place}}]}
            for place, name in enumerate("ab")]}}}}


def test_the_entrants_pages_are_asked_for_three_at_a_time(
        startgg, executor, monkeypatch):
    """The first page alone (it says how many there are), then the others
    together, a set list's beside them leaving the lane a thread; what they
    answer is taken in the pages' order, whichever landed first."""
    jobs = executor()
    assert (startgg._ENTRANTS_FETCH_WORKERS + startgg._SETS_FETCH_WORKERS
            < jobs.FANOUT_WORKERS)
    lock = threading.Lock()
    three = threading.Barrier(3)
    running, most = 0, 0

    def query(page):
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
            alone = page == 1 and running == 1
        try:
            if page == 1:
                assert alone
            elif page <= 4:
                three.wait(WAIT)  # breaks unless three are asked at once
                time.sleep((5 - page) * 0.02)  # the last one lands first
            return _entrantsPage(page, 7)
        finally:
            with lock:
                running -= 1

    given = _entrantsPages(startgg, monkeypatch, query)
    startgg.GetEntrantsWorker("tournament/t/event/e", None, None)

    names = [f"P{page}{name}" for page in range(1, 8) for name in "ab"]
    assert most == 3
    assert given["added"] == names
    assert len(given["tags"]) == len(names)
    assert [entrant["gamerTag"] for entrant in startgg.top_entrants] == names
    assert (given["saves"], given["announced"]) == (1, 1)


def test_a_page_s_seeds_are_known_before_the_last_page_lands(
        startgg, executor, monkeypatch):
    """A set loaded while the entrants are on their way takes its players'
    seeds from the pages there are."""
    executor()
    seen = []

    def query(page):
        if page == 2:
            seen.append(dict(startgg.player_seeds))
        return _entrantsPage(page, 2)

    _entrantsPages(startgg, monkeypatch, query)
    startgg.GetEntrantsWorker("tournament/t/event/e", None, None)

    assert seen == [{10: 10, 11: 11}]
    assert startgg.player_seeds == {10: 10, 11: 11, 20: 20, 21: 21}


@pytest.mark.parametrize("failure", [
    {}, {"data": {"event": {"entrants": {"nodes": None}}}}],
    ids=["no answer", "no nodes"])
def test_an_entrants_page_that_failed_is_asked_for_once_more(
        startgg, executor, monkeypatch, failure):
    """Page 2 answers the second time, page 3 not at all: it costs its own
    entrants, not the pages after it nor the save."""
    executor()
    asked = []

    def query(page):
        asked.append(page)
        if page == 3 or (page == 2 and asked.count(2) == 1):
            return failure
        return _entrantsPage(page, 4)

    given = _entrantsPages(startgg, monkeypatch, query)
    startgg.GetEntrantsWorker("tournament/t/event/e", None, None)

    assert sorted(asked[:4]) == [1, 2, 3, 4] and asked[4:] == [2, 3]
    assert given["added"] == ["P1a", "P1b", "P2a", "P2b", "P4a", "P4b"]
    assert (given["saves"], given["announced"]) == (1, 1)


@pytest.mark.parametrize("ends", ["another tournament", "the app"])
def test_entrants_pages_in_flight_are_dropped_when_the_fetch_ends(
        startgg, executor, monkeypatch, ends):
    """Another tournament loaded, or the app quit, while the later pages are
    on their way: none of the entrants is taken, not even the first page's."""
    jobs = executor()
    cancel = threading.Event()

    def query(page):
        if page == 1:
            return _entrantsPage(page, 9)
        if ends == "the app":
            jobs.stopping.set()
        else:
            cancel.set()
        return {}  # what QueryRequests answers once it is stopped

    given = _entrantsPages(startgg, monkeypatch, query)
    startgg.GetEntrantsWorker("tournament/t/event/e", None, cancel)

    assert given == {"added": [], "saves": 0, "tags": None, "announced": 0}


def _fetchEntrants(startgg, monkeypatch, cancel, done, onTags=lambda: None,
                   onAnnounce=lambda: None):
    """GetEntrantsWorker over one page of three entrants (seeds 2, none, 1),
    with what it does to the player database recorded in `done`. `onTags`
    runs where the tournament can change: past the job's last check, before it
    hands the entrants over."""
    from src.AutonaPlayerDB import AutonaPlayerDB
    from src.core.PlayerDB import PlayerDB

    def setTournamentPlayers(tags, cancel_event=None):
        done.append("tags")
        onTags()

    def announce():
        done.append("announce")
        onAnnounce()

    monkeypatch.setattr(PlayerDB.instance, "AddPlayers",
                        lambda players, deferRefresh=False: None)
    monkeypatch.setattr(PlayerDB.instance, "SaveDB",
                        lambda: done.append("save"))
    monkeypatch.setattr(PlayerDB.instance, "NotifyChanged", announce)
    monkeypatch.setattr(AutonaPlayerDB, "SetTournamentPlayers",
                        setTournamentPlayers)
    monkeypatch.setattr(
        type(startgg), "ProcessEntrantData",
        staticmethod(lambda participant, setData=[]: {
            "id": [participant["gamerTag"]],
            "gamerTag": participant["gamerTag"]}))

    def query(*args, **kwargs):
        return {"data": {"event": {"entrants": {
            "pageInfo": {"totalPages": 1},
            "nodes": [{"initialSeedNum": seed, "participants": [
                {"gamerTag": f"seed {seed}"}]} for seed in (2, None, 1)],
        }}}}

    monkeypatch.setattr(startgg, "QueryRequests", query)
    startgg.GetEntrantsWorker("tournament/t/event/e", None, cancel)


def test_the_entrants_are_core_s_before_the_player_db_is_announced(
        startgg, executor, monkeypatch):
    """A page re-reads the entrants on the `playerdb_changed` the announcement
    makes (GET /api/v1/players/entrants, ADR-005 S4m), so they have to be
    there by then: sorted, and with the fetch's cancel event, as before."""
    from src.core.StreamService import StreamService

    executor()
    done = []
    entrants = []

    def setTopEntrants(given, cancelled=None):
        entrants.append([entrant["seed"] for entrant in given])
        done.append(("entrants", cancelled))

    monkeypatch.setattr(StreamService, "instance", SimpleNamespace(
        SetTopEntrants=setTopEntrants))
    cancel = threading.Event()

    _fetchEntrants(startgg, monkeypatch, cancel, done)

    assert done == ["save", "tags", ("entrants", cancel), "announce"]
    assert entrants == [[1, 2, 999999]]


def test_the_real_service_has_the_entrants_at_the_announcement(
        startgg, executor, monkeypatch):
    from src.core.StreamService import StreamService

    executor()
    service = StreamService(later=lambda run: None)
    monkeypatch.setattr(StreamService, "instance", service)
    read = []

    _fetchEntrants(startgg, monkeypatch, threading.Event(), [],
                   onAnnounce=lambda: read.extend(service.TopEntrants()))

    assert [entrant["gamerTag"] for entrant in read] == [
        "seed 1", "seed 2", "seed None"]


def test_a_fetch_cancelled_past_its_last_check_leaves_the_real_service_alone(
        startgg, executor, monkeypatch):
    """The tournament changed after the job's last check: the real
    SetTopEntrants checks once more, under the lock the emptying takes, and
    what a page reads on the announcement is not the old tournament's."""
    from src.core.StreamService import StreamService

    executor()
    service = StreamService(later=lambda run: None)
    service.SetTopEntrants([{"seed": 1, "gamerTag": "The next tournament's"}])
    monkeypatch.setattr(StreamService, "instance", service)
    cancel = threading.Event()
    done = []

    _fetchEntrants(startgg, monkeypatch, cancel, done, onTags=cancel.set)

    assert [entrant["gamerTag"] for entrant in service.TopEntrants()] == [
        "The next tournament's"]
    assert done == ["save", "tags", "announce"]


def test_with_no_stream_service_the_fetch_still_announces(
        startgg, executor, monkeypatch):
    from src.core.StreamService import StreamService

    executor()
    monkeypatch.setattr(StreamService, "instance", None)
    done = []

    _fetchEntrants(startgg, monkeypatch, threading.Event(), done)

    assert done == ["save", "tags", "announce"]


def test_the_parallel_requests_finish_with_the_job_lane_full(
        startgg, executor, monkeypatch):
    """Every job thread runs a fetch that makes requests in parallel (a
    set's two APIs, a head-to-head's ten pages), and they all finish: the
    requests go to the fan-out lane (ADR-005 S3f-3). Until then they were
    Workers queued on the pool the fetches themselves ran on, which a full
    pool never ran -- and the head-to-head waited for them with no bound."""
    jobs = executor()
    full = threading.Barrier(TaskExecutor.JOB_WORKERS, timeout=WAIT)
    sentFrom = []

    def query(url=None, type=None, headers=None, jsonParams=None, params=None,
              **kwargs):
        sentFrom.append(threading.current_thread().name)
        return {}

    monkeypatch.setattr(startgg, "QueryRequests", query)
    answers = []

    def fetch(kind):
        full.wait()  # every job thread is one of these fetches now
        if kind == "set":
            return startgg.GetMatch(setId=1)
        startgg.GetRecentSets([1, 10], [2, 20], 1386,
                              SimpleNamespace(emit=answers.append), 7,
                              None, None)

    kinds = ["set", "recent sets"] * (TaskExecutor.JOB_WORKERS // 2)
    futures = [jobs.submit(fetch, kind, task_name=f"test {kind}")
               for kind in kinds]
    assert jobs.drain(WAIT)

    assert [future.exception() for future in futures] == [None] * len(kinds)
    assert all(isinstance(future.result(), dict)
               for future, kind in zip(futures, kinds) if kind == "set")
    assert answers == [
        {"sets": [], "request_time": 7, "answered": False}] * kinds.count(
            "recent sets")
    assert len(sentFrom) == 2 * kinds.count("set") \
        + 10 * kinds.count("recent sets")
    assert all(name.startswith(FANOUT_THREAD_PREFIX) for name in sentFrom)


def test_a_cancel_stops_the_retries_at_the_next_attempt(startgg, executor):
    """QueryRequests passes its cancel event on: once it is set, the backoff
    is cut short and no further attempt is made."""
    executor()
    cancel = threading.Event()
    attempts = []

    def failing(*args, **kwargs):
        attempts.append(args)
        cancel.set()  # whoever asked has given up on the answer
        raise ConnectionError("down")

    started = time.monotonic()
    assert startgg.QueryRequests("https://example.invalid", type=failing,
                                 cancel_event=cancel) == {}

    assert len(attempts) == 1
    # The first backoff alone is a second when nothing stops it.
    assert time.monotonic() - started < 0.9


def test_the_request_headers_are_a_new_dict_each_time(startgg, executor):
    """The fixed headers go into a dict of the request's own: neither the
    caller's nor a shared default is written to (the fan-out lane sends
    several requests at once)."""
    from src.TournamentDataProvider.StartGGDataProvider import (
        StartGGDataProvider)

    executor()
    sent = []

    def answering(*args, headers=None, **kwargs):
        sent.append(headers)
        return SimpleNamespace(status_code=200, text="{}")

    assert not any(isinstance(value, dict) for value
                   in StartGGDataProvider.QueryRequests.__defaults__)
    startgg.QueryRequests("https://example.invalid", type=answering)
    startgg.QueryRequests("https://example.invalid", type=answering)
    given = {"Authorization": "Bearer x", "client-version": "1"}
    startgg.QueryRequests("https://example.invalid", type=answering,
                          headers=given)

    fixed = {"client-version", "Content-Type", "User-Agent"}
    assert [set(headers) for headers in sent[:2]] == [fixed, fixed]
    assert sent[0] is not sent[1]
    assert given == {"Authorization": "Bearer x", "client-version": "1"}
    assert set(sent[2]) == fixed | {"Authorization"}
    # The fixed ones win, as before.
    assert sent[2]["client-version"] == "20"
    assert sent[2]["Authorization"] == "Bearer x"


def test_the_requests_a_fetch_gave_up_on_stop_retrying(
        startgg, executor, monkeypatch):
    """A set's two API requests run past the fan-out deadline: GetMatch
    answers without them, and the requests stop at their next attempt
    instead of holding fan-out threads through the whole backoff (five
    attempts, 1 + 2 + 4 + 8 s)."""
    jobs = executor()
    monkeypatch.setattr(startgg, "_request_timeout_secs", 0.3)
    attempts = []

    def failing(*args, **kwargs):
        attempts.append(args)
        raise ConnectionError("slow tonight")

    real = startgg.QueryRequests
    monkeypatch.setattr(
        startgg, "QueryRequests",
        lambda *args, **kwargs: real(*args, **dict(kwargs, type=failing)))

    assert isinstance(startgg.GetMatch(setId=1), dict)

    assert jobs.drain(3)
    assert len(attempts) == 2  # one per API, none after the deadline


def test_the_set_fetch_releases_its_requests_once_answered(
        startgg, executor, monkeypatch):
    """The cancel event GetMatch hands its two requests is set once
    map_fanout has returned -- not before (their answers are used)."""
    executor()
    seen = []

    def half(name):
        def run(setId, progress_callback, cancel_event):
            seen.append((name, cancel_event, cancel_event.is_set()))
            return {}
        return run

    monkeypatch.setattr(startgg, "_GetMatchTasks", half("old"))
    monkeypatch.setattr(startgg, "_GetMatchNewApi", half("new"))

    startgg.GetMatch(setId=1)

    assert sorted(name for name, _, _ in seen) == ["new", "old"]
    assert [wasSet for _, _, wasSet in seen] == [False, False]
    assert seen[0][1] is seen[1][1]
    assert seen[0][1].is_set()


def test_the_head_to_head_releases_its_requests_once_answered(
        startgg, executor, monkeypatch):
    executor()
    seen = []

    def worker(id1, id2, page, videogame, inverted, progress_callback,
               cancel_event):
        seen.append((cancel_event, cancel_event.is_set()))
        return [], True

    monkeypatch.setattr(startgg, "GetRecentSetsWorker", worker)
    answers = []

    startgg.GetRecentSets([1, 10], [2, 20], 1386,
                          SimpleNamespace(emit=answers.append), 7, None, None)

    assert answers == [{"sets": [], "request_time": 7, "answered": True}]
    assert len(seen) == 10
    assert [wasSet for _, wasSet in seen] == [False] * 10
    assert len({id(event) for event, _ in seen}) == 1
    assert seen[0][0].is_set()


def test_the_set_list_pages_get_the_fetch_s_cancel(
        startgg, executor, monkeypatch):
    executor()
    cancel = threading.Event()
    given = []

    def query(*args, cancel_event=None, **kwargs):
        given.append(cancel_event)
        return {"data": {"event": {"sets": {
            "pageInfo": {"totalPages": 2}, "nodes": []}}}}

    monkeypatch.setattr(startgg, "QueryRequests", query)

    assert startgg.GetMatches(cancel_event=cancel) == []
    assert given == [cancel, cancel]


def test_the_entrants_pages_get_the_fetch_s_cancel(
        startgg, executor, monkeypatch):
    """The page request itself stops retrying once another tournament is
    loaded, freeing its job lane -- not only the paging between requests."""
    from src.core.PlayerDB import PlayerDB

    executor()
    monkeypatch.setattr(PlayerDB.instance, "AddPlayers",
                        lambda players, deferRefresh=False: None)
    monkeypatch.setattr(PlayerDB.instance, "SaveDB", lambda: None)
    monkeypatch.setattr(PlayerDB.instance, "NotifyChanged", lambda: None)
    monkeypatch.setattr(
        "src.AutonaPlayerDB.AutonaPlayerDB.SetTournamentPlayers",
        lambda tags, cancel_event=None: None)
    cancel = threading.Event()
    given = []

    def query(*args, cancel_event=None, **kwargs):
        given.append(cancel_event)
        return {"data": {"event": {"entrants": {
            "pageInfo": {"totalPages": 2}, "nodes": []}}}}

    monkeypatch.setattr(startgg, "QueryRequests", query)
    startgg.GetEntrantsWorker("tournament/t/event/e", None, cancel)

    assert len(given) == 2 and all(event is cancel for event in given)


@pytest.mark.parametrize("call", [
    lambda provider, cancel: provider.GetTournamentData(cancel_event=cancel),
    lambda provider, cancel: provider.GetTournamentPhases(
        cancel_event=cancel),
    lambda provider, cancel: provider.GetStations(cancel_event=cancel),
    lambda provider, cancel: provider.GetAnalysisPhaseGroup(
        1, cancel_event=cancel),
], ids=["data", "phases", "stations", "analysis phase group"])
def test_the_tournament_requests_get_the_fetch_s_cancel(
        startgg, executor, monkeypatch, call):
    """A replaced tournament's request stops retrying on the cancel event
    its fetch was given, freeing its job lane (up to five attempts of 20
    seconds otherwise, for an answer dropped anyway)."""
    executor()
    cancel = threading.Event()
    given = []

    def query(*args, cancel_event=None, **kwargs):
        given.append(cancel_event)
        return {}

    monkeypatch.setattr(startgg, "QueryRequests", query)

    call(startgg, cancel)
    assert given == [cancel]


def test_loading_another_tournament_cancels_the_entrants_fetch(
        adapter, executor, monkeypatch):
    """Each tournament's entrants fetch has a cancel event of its own, set
    once another tournament, the same one forced again, or none is loaded
    (ADR-005 S3f-2 review: a replaced tournament's fetch kept paging and
    finally installed its players over the new tournament's filter, or
    over the cleared one). Nothing is fetched: the jobs stay queued on a
    stepped executor."""
    from src.TournamentDataProvider.StartGGDataProvider import (
        StartGGDataProvider)

    executor(stepped=True)
    asked = []
    monkeypatch.setattr(StartGGDataProvider, "GetEntrants",
                        lambda self, cancel_event=None: asked.append(
                            cancel_event))
    # What core's TournamentService asks the adapter for (ADR-005 S4f).
    assert adapter.LoadTournament(URL) is True
    assert adapter.LoadTournament(URL) is False  # the same one: nothing
    assert adapter.LoadTournament(URL, force=True) is True
    adapter.LoadTournament("https://www.start.gg/tournament/t/event/f")
    adapter.UnloadTournament()

    assert len(asked) == 3
    assert all(event.is_set() for event in asked)


class _Recording:
    """A start.gg provider put in place by LoadTournament: each request
    records (provider, what, cancel event) and answers at once -- what a
    cancelled request answers."""

    asked = None

    def __init__(self, url, parent):
        self.url = url
        self.videogame = None

    def _Ask(self, what, cancel_event):
        self.asked.append((self, what, cancel_event))

    def GetTournamentData(self, progress_callback=None, cancel_event=None):
        self._Ask("data", cancel_event)
        return {}

    def GetTournamentPhases(self, progress_callback=None, cancel_event=None):
        self._Ask("phases", cancel_event)
        return []

    def GetEntrants(self, cancel_event=None):
        self._Ask("entrants", cancel_event)


@pytest.fixture
def recording(adapter, monkeypatch):
    """LoadTournament builds _Recording providers; what they were asked,
    in order. Nothing of the match list or set selection is forgotten."""
    asked = []
    monkeypatch.setattr(_Recording, "asked", asked)
    monkeypatch.setattr("src.AutonaTournamentDataProvider.StartGGDataProvider",
                        _Recording)
    for name in ("_ForgetAnalysis", "_ForgetSetSelection"):
        monkeypatch.setattr(adapter, name, lambda: None)
    monkeypatch.setattr(adapter, "_loaded", None)
    return asked


OTHER_URL = "https://www.start.gg/tournament/t/event/f"


def test_a_replaced_tournament_s_data_phases_and_entrants_are_cancelled(
        adapter, executor, recording):
    """Every request of the tournament replaced is told to stop -- its data
    and phases too, not only its entrants: one event per provider, set once
    another tournament (or none) is loaded. The new one's is not."""
    jobs = executor(stepped=True)

    adapter.LoadTournament(URL)
    first = adapter.provider
    adapter.LoadTournament(OTHER_URL)
    second = adapter.provider
    assert jobs.queued() == 4
    assert jobs.run_next() and jobs.run_next()   # the first one's data, phases

    of = {provider: {what: event for asker, what, event in recording
                     if asker is provider}
          for provider in (first, second)}
    assert set(of[first]) == {"data", "phases", "entrants"}
    assert len({id(event) for event in of[first].values()}) == 1
    assert all(event.is_set() for event in of[first].values())
    [secondEvent] = of[second].values()           # its entrants
    assert secondEvent is not of[first]["data"]
    assert not secondEvent.is_set()

    adapter.UnloadTournament()
    assert secondEvent.is_set()
    assert jobs.run_next() and jobs.run_next()   # the second one's
    assert {what for asker, what, event in recording
            if asker is second and event is secondEvent} == {
        "data", "phases", "entrants"}
    assert adapter._loaded is None


def test_a_refresh_of_a_replaced_tournament_is_cancelled_and_over(
        adapter, executor, recording):
    """RefreshTournamentData's fetch gets the loaded provider's event: once
    the tournament is replaced, it stops, and the refresh is still over
    (done(), on the GUI thread)."""
    jobs = executor(stepped=True)
    adapter.LoadTournament(URL)
    first = adapter.provider
    dones = []
    assert adapter.RefreshTournamentData(
        lambda: dones.append(_onMain())) is True
    adapter.LoadTournament(OTHER_URL)

    for _ in range(3):                             # data, phases, the refresh
        assert jobs.run_next()
    _pump(lambda: dones)

    events = [event for asker, what, event in recording
              if asker is first and what == "data"]
    assert len(events) == 2                        # the load's, the refresh's
    assert events[0] is events[1] and events[1].is_set()
    assert dones == [True]
    adapter.UnloadTournament()


def test_a_replaced_tournaments_players_are_dropped_on_the_gui_thread(
        autonaApp, monkeypatch):
    """The fetch handed its tags over before its cancel event was set: the
    GUI thread, where the event is set, drops them."""
    from src.AutonaPlayerDB import AutonaPlayerDB
    from src.core.PlayerDB import PlayerDB

    installed = []
    monkeypatch.setattr(PlayerDB.instance, "SetTournamentTags",
                        installed.append)
    cancel = threading.Event()
    cancel.set()
    AutonaPlayerDB.SetTournamentPlayers({"A"}, cancel_event=cancel)
    assert installed == []

    AutonaPlayerDB.SetTournamentPlayers({"B"}, cancel_event=threading.Event())
    assert installed == [{"B"}]


# ── the player DB relay ──────────────────────────────────────────────────


def _decorators(path, cls):
    tree = ast.parse((PROJECT_ROOT / path).read_text(encoding="utf-8"))
    klass = next(node for node in ast.walk(tree)
                 if isinstance(node, ast.ClassDef) and node.name == cls)
    return {node.name: [ast.unparse(d) for d in node.decorator_list]
            for node in klass.body if isinstance(node, ast.FunctionDef)}


def test_the_player_db_relay_never_waits_for_the_gui_thread():
    """A job (the entrants fetch, a web save) calls these: none of them may
    wait for the GUI thread, which never answers once the event loop has
    stopped -- and the interpreter's exit joins the job (S3f-2 decision 4).
    The waiting behaviour is pinned in test_player_db.py."""
    decorators = _decorators("src/AutonaPlayerDB.py", "AutonaPlayerDB")
    for name in ("SetupModel", "SetTournamentPlayers",
                 "ClearTournamentPlayers"):
        assert decorators[name] == ["staticmethod", "gui_thread_async"], name
    tree = ast.parse((PROJECT_ROOT / "src" / "AutonaPlayerDB.py").read_text(
        encoding="utf-8"))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    names |= {alias.name for node in ast.walk(tree)
              if isinstance(node, ast.ImportFrom) for alias in node.names}
    assert "gui_thread_sync" not in names


# ── no pool of the provider's own ────────────────────────────────────────


def _names(path):
    """Every name, attribute and imported name or module part in `path`."""
    tree = ast.parse((PROJECT_ROOT / path).read_text(encoding="utf-8"))
    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used.add(node.id)
        elif isinstance(node, ast.Attribute):
            used.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            used.update((node.module or "").split("."))
            used.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                used.update(alias.name.split("."))
    return used


# The provider package has no pool of its own: the requests a fetch makes
# in parallel go to the task executor's fan-out lane (ADR-005 S3f-3). What
# no file of src/ may name (a Worker, a QThreadPool...) is pinned by
# tests/test_task_executor.py; these are the provider's own (the executor
# itself is a ThreadPoolExecutor, so they are not banned everywhere).
PROVIDER_FORBIDDEN = {"ThreadPoolExecutor", "as_completed",
                      "getStationMatchesThreadPool"}


@pytest.mark.parametrize("path", sorted(
    path.relative_to(PROJECT_ROOT).as_posix()
    for path in (PROJECT_ROOT / "src" / "TournamentDataProvider").glob("*.py")))
def test_the_provider_package_has_no_worker_or_pool(path):
    assert not _names(path) & PROVIDER_FORBIDDEN


# The sets queued behind a station's current one are not fetched (ADR-005
# S3f-3): the fetch never ran, and nothing showed what it would have
# answered (`score.{n}.station_queue` stays {}), so making it work only
# added start.gg requests. It went with its callers and its query.
FUTURE_SETS = {"FutureSets", "GetFutureMatchesList", "GetFutureMatch",
               "FutureSetQuery"}


def test_nothing_fetches_the_sets_queued_at_a_station():
    """No file of src/ calls, defines or sends (as an operation name) the
    future-set fetch, and its query file is gone."""
    named = set()
    for path in sorted((PROJECT_ROOT / "src").rglob("*.py")):
        relative = path.relative_to(PROJECT_ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        defined = {node.name for node in ast.walk(tree)
                   if isinstance(node, (ast.FunctionDef,
                                        ast.AsyncFunctionDef, ast.ClassDef))}
        strings = {node.value for node in ast.walk(tree)
                   if isinstance(node, ast.Constant)
                   and isinstance(node.value, str)}
        if (_names(relative) | defined | strings) & FUTURE_SETS:
            named.add(relative)
    assert named == set()
    assert not (PROJECT_ROOT / "src" / "TournamentDataProvider"
                / "StartGGFutureSetQuery.txt").exists()


def test_what_the_app_reads_on_the_adapter_exists(autonaApp):
    """Every `AutonaTournamentDataProvider.instance.<name>` in src/ names
    something the adapter has. The set selection window still read the
    removed `setLoadingWorker` after S3f-2 -- an AttributeError on every set
    picked -- and its test's stub, which had one, hid it (review)."""
    from src.AutonaTournamentDataProvider import AutonaTournamentDataProvider
    adapter = AutonaTournamentDataProvider.instance
    missing = set()
    for path in sorted((PROJECT_ROOT / "src").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Attribute)
                    and ast.unparse(node.value)
                    == "AutonaTournamentDataProvider.instance"
                    and not hasattr(adapter, node.attr)):
                missing.add(f"{path.relative_to(PROJECT_ROOT)}: {node.attr}")
    assert not missing
