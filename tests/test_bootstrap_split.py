"""The two-stage composition root (ADR-005 S3c).

bootstrap_core() builds what every shell needs and must run under a bare
QCoreApplication -- the headless shell (main.py --headless) stops there.
bootstrap_gui() adds the desktop's Qt adapters on top. These tests pin:

- every step of each stage -- constructions, the provider / PlayerDB /
  hotkey wirings, the Initialize() loads, the Designer migration -- and
  their order, read from src/bootstrap.py itself (a reorder or a move to the
  other stage has to update the expectation here, next to the ORDER
  CONSTRAINT comment that justifies it);
- that a real bootstrap_core() under QCoreApplication builds no desktop
  singleton, builds the game loader and registers it -- the provider's game
  selector, the web operations' loads and mods-off, the asset packs' scan
  (ADR-005 S-final SF-6c; each shell did it for its adapter's loader until
  then) -- with the provider's game re-applied after a scan ahead of the
  startup restore, on a real scan's end, and that in_gui_thread() answers
  for the QCoreApplication's thread;
- that bootstrap_gui() builds the desktop's adapters, registers the shell
  operations for the web operations (the game loader's registrations stay
  bootstrap_core()'s), still drops the persisted `score` subtree, and makes
  the three boards in its place, boards 1 / 2 held (ADR-005 S4ac-1);
- that a game load's roster, set length, commit and pick are the loader's
  own, in one board operation, and that nothing else commits a load;
- that the wiring both shells make (bootstrap.wire_tournament_data /
  wire_web_server) is what the window and src/headless.py both call, and
  that neither makes those connections itself;
- that the web server, now a plain thread, serves, stops and frees its port,
  and reports a failed start through its callback.

The boots run in a subprocess inside a throwaway working directory: both
stages are guarded against re-entry, and the session harness has already
used them up in this process (tests/conftest.py).
"""
import ast
import json
import os
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.fixtures import template_packages

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MARKER = "<<<AUTONA_BOOT_PROBE>>>"
# The shipped template packages (ADR-007 T1), linked into _runtime()'s
# layout/: the folders of the frozen ids (tests/test_template_packages.py
# holds the copy to the catalog's table).
SHIPPED_TEMPLATE_LINKS = [f"layout/{folder}"
                          for folder in template_packages.FOLDERS]


# ── The steps of each stage, read from the source ───────────────────────


def _dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return None if base is None else f"{base}.{node.attr}"
    return None


def _statements(body):
    # The `if X.instance is None:` guards hold most steps; walk into them in
    # source order. A step that must not stop the launch is in a `try:`
    # (its handler only logs): its body is the step.
    for statement in body:
        if isinstance(statement, ast.If):
            yield from _statements(statement.body)
            yield from _statements(statement.orelse)
        elif isinstance(statement, ast.Try):
            yield from _statements(statement.body)
        else:
            yield statement


def _steps(function_name):
    """Every construction / wiring / load step of a stage, in source order.

    `X()` is a singleton construction (`X.instance = X(...)`), `a.b = c.d`
    an attribute wiring, `f(args)` a call (logging left out).
    """
    tree = ast.parse((PROJECT_ROOT / "src" / "bootstrap.py").read_text(
        encoding="utf-8"))
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == function_name)
    steps = []
    for statement in _statements(function.body):
        if isinstance(statement, ast.Assign):
            target = statement.targets[0]
            if not isinstance(target, ast.Attribute):
                continue
            if target.attr == "instance" and isinstance(target.value, ast.Name):
                steps.append(f"{target.value.id}()")
            elif isinstance(statement.value, ast.Call):
                args = ", ".join(
                    _dotted(arg) or "..." for arg in statement.value.args)
                steps.append(
                    f"{_dotted(target)} = "
                    f"{_dotted(statement.value.func)}({args})")
            else:
                # A constant (a flag) is shown as written.
                steps.append(
                    f"{_dotted(target)} = "
                    f"{_dotted(statement.value) or ast.unparse(statement.value)}")
        elif (isinstance(statement, ast.Expr)
                and isinstance(statement.value, ast.Call)):
            name = _dotted(statement.value.func)
            if name is None or name.startswith("logger."):
                continue
            args = ", ".join(
                _dotted(arg) or "..." for arg in statement.value.args)
            steps.append(f"{name}({args})")
    return steps


def test_bootstrap_core_steps_and_their_order():
    # Everything here runs under a bare QCoreApplication (see the subprocess
    # test below). The bad-word filter is built right after the locale
    # tables its injected lookups read; the player DB and its db_updated
    # relay come before the provider whose entrants worker writes to it
    # (ADR-005 S3e-1). StartGG's query texts are loaded right above the
    # provider that owns them; the Designer migration is last (before
    # anything can serve or list designs, which the shells start afterwards).
    # The task executor (ADR-005 S3f-1) depends on nothing and comes before
    # everything that can hand it work.
    assert _steps("bootstrap_core") == [
        "SettingsManager.Initialize()",
        # The layout catalog's folder (ADR-007 T1): the directory the app
        # started in, for the services and the renderers alike.
        "LayoutCatalog.SetAppDirectory(...)",
        "AutonaLocaleHelper.Initialize()",
        "BadWordFilter()",
        "BadWordFilter.instance.Initialize()",
        "TaskExecutor()",
        "StateManager.Initialize()",
        "StateManagerBridge()",
        "AutonaActions()",
        "GameAssetCatalog()",
        "GameAssetCatalog.instance.ResetGameState()",
        "PlayerDB()",
        "AutonaPlayerDB.Attach()",
        "StartGGDataProvider.Initialize()",
        "AutonaTournamentDataProvider()",
        "Top8Service.fetcher"
        " = AutonaTournamentDataProvider.instance.RunWithProvider",
        # The match list (ADR-005 S4j): its fetch is the provider's jobs, as
        # the Top 8 import's; before anything can ask for one.
        "AnalysisService()",
        # The set selection's lists (ADR-005 S4v), the same way.
        "SetSelectionService()",
        "StatsService.fetcher = AutonaStatsUtil()",
        # The set follow (ADR-005 S3e-7): after the provider and the
        # statistics' stream queue relay; the board host is read when used.
        "SetFollowService.fetcher = AutonaSetFollowUtil()",
        "SetFollowService.boardHost = AutonaWebOperations.current_board_host",
        "TournamentInfoService()",
        # What the match bar's combos offer (ADR-005 S4x): fed by the
        # provider's two payloads, connected ahead of every board's.
        "MatchNameCandidates()",
        "AutonaTournamentDataProvider.instance.signals.tournament_data_updated"
        ".connect(MatchNameCandidates.instance.FollowTournamentData)",
        "AutonaTournamentDataProvider.instance.signals"
        ".tournament_phases_updated.connect("
        "MatchNameCandidates.instance.FollowPhases)",
        # The tournament's icon / banner and its set / clear (ADR-005 S4f):
        # after the executor, the game asset catalog and the provider they
        # drive; before anything can set a tournament (the shells' restore).
        "TournamentMediaService()",
        "TournamentService()",
        # The 配信設定 operations (ADR-005 S4d): after the state layer,
        # AutonaActions, the executor and the provider; started (following
        # the tournament name and game) before the shells' launch seed.
        "StreamService()",
        "StreamService.instance.Start()",
        # The match thumbnail (ADR-005 S4o): after what it reads and the
        # executor; it reads nothing here (it only removes what the last
        # session left of its own files).
        "ThumbnailService()",
        # The tournament result (ADR-005 S4q): the same, and the provider is
        # there for its standings' import.
        "ResultService()",
        "CountryCatalog()",
        # The settings page's settings (ADR-005 S4ae): they take what this
        # run starts with, before either shell reads it (the locale, the web
        # server).
        "AppSettings()",
        # The game asset packs (ADR-005 S-final SF-3b): after the executor
        # and the catalog.
        "AssetPackService()",
        # The game loader (ADR-005 S-final SF-6c: each shell's adapter built
        # its own until then): after the catalog it loads, the provider
        # whose game follows every scan (the probe below runs a scan's end)
        # and the asset packs whose scan it is; then its registrations, the
        # same in both shells, before the provider can load a tournament or
        # the web server take a request.
        "GameLoader()",
        "AutonaTournamentDataProvider.instance.selectGameFromStartGGId"
        " = GameLoader.instance.SelectGameFromStartGGId",
        "AutonaWebOperations.loadGameByCodename"
        " = GameLoader.instance.LoadGameByCodename",
        # A tournament newly loaded turns the mods off through the same
        # loader (ADR-005 S-final SF-5b-1).
        "AutonaWebOperations.turnModsOff = GameLoader.instance.TurnModsOff",
        # An asset pack's install / import re-scans with the loader's scan,
        # on the import's job (ADR-005 S-final SF-3b).
        "AssetPackService.instance.scan = GameLoader.instance.Scan",
        # The player DB's refresh (the mains normalised, the push) follows a
        # load, queued to the main thread; connected before the web server's
        # push (bootstrap.wire_web_server, the shells'), which follows it.
        "StateManagerBridge.instance.game_loaded.connect("
        "AutonaPlayerDB.SetupModel)",
        # The plugins (ADR-009 E.1): after the settings and the executor,
        # before ArchiveJobService (its vodsplit is the runner's run on
        # PluginJobs' heavy lane), the match log (the hooks' dispatcher goes
        # between) and the shells' web server; in dependency order.
        # Nothing started but the dispatcher's thread, after the scan.
        # The shell's picks (L10) before the settings that resolve them.
        "PluginRunner()",
        "ShellPicks()",
        "PluginSecrets()",
        "PluginSettings()",
        "PluginRegistry()",
        "PluginInputs()",
        "PluginJobs()",
        # The hooks' dispatcher (ADR-009 D5; the desktop's: `headless`
        # makes none, the probes below pin both) over the runs, before the
        # installs that forget and refresh it.
        "PluginHooks()",
        # The installs (P5a, I4): the installer over the runs (its hold),
        # the coordinator the routes drive over the installer.
        "PluginInstaller()",
        # The update check (P6, I7): before the installs, which tell it of
        # an install / update / removal done; making it reads nothing.
        "PluginUpdates()",
        "PluginInstalls()",
        # The listing (P5b, I6): over the installs (its blocked rows) and
        # the registry; making it reads nothing.
        "PluginListing()",
        # Every manifest read at launch (E.2; 10-30 ms), so the list
        # is whole before the web server serves it; a failure only logs.
        # The plugin routes are added by the web server when it is made
        # (WebServer.__init__: flask after the window), not here.
        "PluginRegistry.instance.Scan()",
        "CommentaryDisplay.Refresh(PluginSettings.instance)",
        # The listing in effect (C.5: its copy, else the one shipped; its
        # blocked rows applied through the installs' SetBlocklist), after
        # the scan: a blocked installed plugin is off before anything can
        # start it.
        "PluginListing.instance.LoadLocal()",
        # The enabled hooks read and the dispatcher's thread started, after
        # the scan and the blocklist (a blocked plugin's hooks are off),
        # before the match log hands it candidates.
        "PluginHooks.instance.Start()",
        # The listing's fetches (C.5; the desktop's, `headless` starts
        # none): after LoadLocal and the scan; once now in the background
        # if a plugin is installed, then its 6-hour timer.
        "PluginListing.instance.Start()",
        # The archive clipper's jobs (ADR-006 A1): after the settings and
        # the plugin runner and runs it is given, before the shells' web
        # server; nothing read or probed here.
        "ArchiveJobService()",
        # The installs' leftovers, then the plugin runs a crash left
        # running (E.2), after the work folder it names and the scan; one
        # job: the work folder may be a slow drive (the probe below pins
        # what it is).
        "TaskExecutor.instance.submit(...)",
        # The archive worker's installer (ADR-006 A7): after the jobs it
        # holds still for its swap and the executor its check and install
        # run on; what a crashed install left is cleaned before anything can
        # run the worker. Nothing fetched here.
        "ArchiveWorkerInstaller()",
        "ArchiveWorkerInstaller.instance.CleanLeftovers()",
        # The match log (ADR-006 A2): a state observer, after the state
        # layer's Initialize; started before the shells' launch seed.
        "MatchLogService()",
        "MatchLogService.instance.Start()",
        "AutonaDesignerService.MigrateLegacyProjects()",
    ]


def test_bootstrap_gui_steps_and_their_order():
    # bootstrap_core() first. The relative order of the constructions is the
    # one they had inside the old single bootstrap_core(), and the hotkeys
    # are routed to AutonaActions right after they exist. The web
    # operations' desktop registrations (the shell operations -- ADR-005
    # S3e-9) come after the boards and the shell operations
    # (AutonaShellOperations: the scoreboard dock's until ADR-005 S4y) they
    # point at. The game loader, its registrations and the game load's
    # roster were this stage's -- the desktop's asset adapter
    # (AutonaGameAssetManager) and bootstrap.wire_game_roster -- until
    # ADR-005 S-final SF-6c (bootstrap_core()'s, above). The dock
    # (AutonaScoreboardManager) was built before the boards until ADR-005
    # S4ac-3, which removed the Qt SCORE.
    assert _steps("bootstrap_gui") == [
        "bootstrap_core()",
        "AutonaHotkeys()",
        "AutonaHotkeys.ConnectActions()",
        # A save through the settings page re-registers the hotkeys, on the
        # GUI thread (ADR-005 S4ae; connected once, by its own flag); this
        # shell registers them (`applied`).
        "AutonaHotkeys.ConnectReload("
        "StateManagerBridge.instance.hotkeys_changed)",
        "HotkeyRules.applied = True",
        "AutonaUpdater()",
        # The desktop's boards, made at launch in core and boards 1 / 2 held
        # (ADR-005 S4ac-1; `panel=True` is pinned by the probe below): after
        # bootstrap_core(), before the Window.
        "AutonaActions.instance.MakeBoards()",
        "AutonaShellOperations()",
        # No board host of its own since ADR-005 S4ad (DesktopBoardHost ran
        # the board operations on the GUI thread): the web layer's one.
        "AutonaWebOperations.openSetSelection"
        " = AutonaShellOperations.instance.OpenSetSelection",
        "AutonaWebOperations.renderThumbnail"
        " = AutonaShellOperations.instance.RenderThumbnail",
        "AutonaWebOperations.startImageRender"
        " = AutonaShellOperations.instance.StartImageRender",
        # The plugin side of the shell requests (ADR-009 D4, L10): the
        # picks and the registry, after the shell operations, before the
        # window. (The artifact reveal, _plugin_reveal_file, is pinned by
        # the probe below.)
        "AutonaShellOperations.instance.UsePlugins()",
    ]


# ── The shells' close ───────────────────────────────────────────────────


def _calls_in_order(path, name):
    tree = ast.parse((PROJECT_ROOT / path).read_text(encoding="utf-8"))
    function = next(node for node in ast.walk(tree)
                    if isinstance(node, ast.FunctionDef) and node.name == name)
    calls = sorted((node for node in ast.walk(function)
                    if isinstance(node, ast.Call)),
                   key=lambda node: (node.lineno, node.col_offset))
    return [(ast.unparse(node.func), [ast.unparse(arg) for arg in node.args])
            for node in calls]


@pytest.mark.parametrize("path, function, grace", [
    ("src/Autona.py", "closeEvent",
     "float(SHUTDOWN_GRACE_SECONDS['desktop'])"),
    ("src/headless.py", "Shutdown",
     "float(SHUTDOWN_GRACE_SECONDS['headless'])"),
])
def test_both_shells_stop_the_plugin_runs_at_the_archive_s_place(
        path, function, grace):
    # ADR-009 E.2: after the web server (no request starts a run any more)
    # and the archive's worker, before the tasks; the desktop's grace 5 s,
    # the headless shell's 2 s. The runner after the runs' owners: it ends
    # what is left at once (a dev plugin's describe) and refuses launches.
    calls = _calls_in_order(path, function)
    names = [name for name, _args in calls]

    def at(name):
        found = [i for i, (call, _args) in enumerate(calls) if call == name]
        assert len(found) == 1, (name, names)
        return found[0]

    jobs, runner = (at("PluginJobs.instance.Shutdown"),
                    at("PluginRunner.instance.Shutdown"))
    assert at("self.webserver.stop") < at(
        "ArchiveJobService.instance.Shutdown") < jobs < runner < at(
        "TaskExecutor.instance.shutdown")
    assert calls[jobs][1] == [grace]
    assert calls[runner][1] == ["0.0"]


@pytest.mark.parametrize("path, function", [
    ("src/Autona.py", "closeEvent"),
    ("src/headless.py", "Shutdown"),
])
def test_both_shells_stop_the_listing_s_timer_before_the_tasks(
        path, function):
    # ADR-009 C.5 (P5b): the timer stopped after the web server (no refresh
    # asked any more), before the executor's shutdown (its fetch is a job,
    # ended by the executor's stopping). The headless shell started none;
    # stopping it there is a no-op kept for symmetry.
    calls = [name for name, _args in _calls_in_order(path, function)]
    assert calls.count("PluginListing.instance.Shutdown") == 1
    assert calls.index("self.webserver.stop") < calls.index(
        "PluginListing.instance.Shutdown") < calls.index(
        "TaskExecutor.instance.shutdown")


def test_the_desktop_stops_the_hooks_before_the_plugin_runs():
    # ADR-009 D.7 / E.2: the dispatcher stopped (what is pending dropped)
    # after the web server, before the runs are cancelled -- the archive's
    # and PluginJobs' -- so the close starts no hook. The headless shell has
    # none to stop (bootstrap_core(headless=True) makes none).
    calls = [name for name, _args in _calls_in_order("src/Autona.py",
                                                     "closeEvent")]
    assert calls.count("PluginHooks.instance.Shutdown") == 1
    assert calls.index("self.webserver.stop") < calls.index(
        "PluginHooks.instance.Shutdown") < calls.index(
        "ArchiveJobService.instance.Shutdown") < calls.index(
        "PluginJobs.instance.Shutdown")
    headless = [name for name, _args in _calls_in_order("src/headless.py",
                                                        "Shutdown")]
    assert not any("PluginHooks" in name for name in headless)
    tree = ast.parse((PROJECT_ROOT / "src" / "headless.py").read_text(
        encoding="utf-8"))
    assert any(isinstance(node, ast.Call)
               and ast.unparse(node.func) == "bootstrap_core"
               and [ast.unparse(k) for k in node.keywords] == ["headless=True"]
               for node in ast.walk(tree))


# ── The wiring both shells make ─────────────────────────────────────────

# The connections that used to be the window's alone. Each is made by one
# shared function now, so the desktop and the headless shell cannot drift.
_SHARED_WIRING = {
    # Forgetting the selected game on a clear is core's
    # TournamentService.ClearTournament since ADR-005 S4f, for every clear --
    # no longer a slot of tournament_url_update.
    "wire_tournament_data": [
        "signals.tournament_data_updated.connect(apply)",
    ],
    # The loader's notifications are the bridge's, the same for both shells
    # (ADR-005 S-final SF-6c; each shell passed its loader adapter's signals
    # until then).
    "wire_web_server": [
        "bridge.game_loaded.connect(webserver.ws_game_changed)",
        # The game list's notice (ADR-005 S-final SF-3a).
        "bridge.games_scanned.connect(webserver.on_games_change)",
        "AutonaPlayerDB.signals.db_updated.connect("
        "webserver.on_playerdb_change)",
    ],
}


def test_the_shared_wiring_steps():
    for name, steps in _SHARED_WIRING.items():
        assert _steps(name) == steps, name


def test_a_game_load_s_roster_and_commit_are_the_loader_s_own():
    """A game load's roster (the game's players per team, the default
    characters per player: AutonaActions.ApplyGameRoster) and set length,
    their commit (in a finally) and the pick are the loader's own, on its
    thread (core's GameLoader._Publish, both shells'), as one board
    operation through the board host, inside the recording of what the load
    writes; the load is told after its save cycle closes (ADR-005 S-final
    SF-6c: bootstrap.wire_game_roster ran the roster on the shells'
    gameLoaded, inside the load's save cycle on the main thread, until then;
    the roster was each built board's onLoad handler until ADR-005 S3e-6, so
    the headless shell's boards never followed a load)."""
    loader = ast.parse((PROJECT_ROOT / "src" / "core" / "GameLoader.py")
                       .read_text(encoding="utf-8"))
    method = next(node for node in ast.walk(loader)
                  if isinstance(node, ast.FunctionDef)
                  and node.name == "_Publish")
    assert "self._runOnBoard(publish, atShutdown=True)" in [
        ast.unparse(node) for node in ast.walk(method)
        if isinstance(node, ast.Call)]
    publish = next(node for node in ast.walk(method)
                   if isinstance(node, ast.FunctionDef)
                   and node.name == "publish")
    # What the load writes, recorded around it, so that the commit publishes
    # that and leaves everyone else's edits behind 反映 (the fix of
    # 2026-11-12; its behaviour: test_scoreboard_operations'
    # test_a_game_load_publishes_only_what_it_wrote).
    recording, = publish.body
    assert isinstance(recording, ast.With)
    assert [ast.unparse(item) for item in recording.items] == [
        "StateManager.RecordHeldWrites() as written"]
    closing, = recording.body
    # The load's save cycle closed whatever the steps did.
    assert isinstance(closing, ast.Try) and not closing.handlers
    assert [ast.unparse(statement) for statement in closing.finalbody] == [
        "cycle.Release()"]
    roster, pick = closing.body
    # Each step isolated as the shells' slots were (logged; the load goes
    # on), and the commit in a finally: a roster that raises leaves nothing
    # of the load behind 反映 (the ADR-005 S4ad review; its behaviour:
    # test_scoreboard_operations' test_a_game_load_whose_roster_raises_
    # still_commits).
    assert isinstance(roster, ast.Try) and roster.handlers
    guarded, = roster.body
    assert isinstance(guarded, ast.Try) and not guarded.handlers
    assert [ast.unparse(statement) for statement in guarded.body] == [
        "actions.ApplyGameRoster(replaced)", "actions.RepublishBestOfs()"]
    assert [ast.unparse(statement) for statement in guarded.finalbody] == [
        "actions.CommitGameLoad(written)"]
    assert isinstance(pick, ast.Try) and pick.handlers
    assert [ast.unparse(statement) for statement in pick.body] == [
        "self.PersistSelectedGame()"]
    # Told once the board operation is over -- outside the board host's lock
    # and the load's recording -- unless the app is going away.
    after = [ast.unparse(statement) for statement in method.body
             if not isinstance(statement, ast.FunctionDef)]
    run = after.index("self._runOnBoard(publish, atShutdown=True)")
    told = after[run + 1:]
    assert told[0] == "reason = self._unavailable()"
    assert "self.loaded.notify(snapshot)" in told
    # The board host is the web layer's one, read when used.
    bootstrap = ast.parse((PROJECT_ROOT / "src" / "bootstrap.py")
                          .read_text(encoding="utf-8"))
    make = next(node for node in bootstrap.body
                if isinstance(node, ast.FunctionDef)
                and node.name == "make_game_loader")
    assert "AutonaWebOperations.current_board_host().Run(op, **kwargs)" in \
        ast.unparse(make)
    # Nothing else commits a load, and the shells' wiring of it is gone.
    assert [call for call in _calls("src/core/GameLoader.py")
            if "CommitGameLoad" in call] == [
        "actions.CommitGameLoad(written)"]
    for path in ("src/headless.py", "src/Autona.py", "src/bootstrap.py"):
        assert not [call for call in _calls(path)
                    if "CommitGameLoad" in call
                    or "ApplyGameRoster" in call
                    or call.startswith("wire_game_roster(")], path
    assert not [node for node in ast.walk(bootstrap)
                if isinstance(node, ast.FunctionDef)
                and node.name == "wire_game_roster"]
    assert not (PROJECT_ROOT / "src" / "AutonaGameAssetManager.py").exists()


def _calls(path):
    tree = ast.parse((PROJECT_ROOT / path).read_text(encoding="utf-8"))
    return [ast.unparse(node) for node in ast.walk(tree)
            if isinstance(node, ast.Call)]


def test_both_shells_make_the_shared_wiring_and_only_through_it():
    for shell in ("src/Autona.py", "src/headless.py"):
        calls = _calls(shell)
        for name in _SHARED_WIRING:
            assert sum(call.startswith(f"{name}(") for call in calls) == 1, (
                f"{shell} must call {name}() exactly once")
        # What they connect is theirs only: no shell reaches the payload
        # writer, the forgetting or the web server's pushes on its own (the
        # window's readers of tournamentInfo.* stay its own business).
        for call in calls:
            for target in ("ApplyProviderPayload", "ApplyTournamentData",
                           "ForgetSelection", "ws_program_state",
                           "ws_get_characters", "ws_game_changed",
                           "on_playerdb_change"):
                assert target not in call, f"{shell}: {call}"


# ── Real boots in a subprocess ──────────────────────────────────────────


@contextmanager
def _runtime(tmp_path):
    """A throwaway working directory shaped like the app's (see conftest):
    the isolated launch of the headless smoke test, the browser E2E
    (web/e2e/headless_server.py) and the probes here. Its layout/ has the
    shipped template packages, linked like assets/ (SHIPPED_TEMPLATE_LINKS):
    an install always has them, and the result's and the thumbnail's lists
    are the layout catalog's packages (ADR-007 T1)."""
    from tests.conftest import (_LINKED_TREES, _RUNTIME_DIRS, _link_tree,
                                _unlink_tree, isolated_settings)

    links = _LINKED_TREES + SHIPPED_TEMPLATE_LINKS
    for relative in links:
        link = tmp_path / relative
        link.parent.mkdir(parents=True, exist_ok=True)
        _link_tree(link, PROJECT_ROOT / relative)
    for relative in _RUNTIME_DIRS:
        (tmp_path / relative).mkdir(parents=True, exist_ok=True)
    # The archive's work folder inside it (the launch's plugin sweep reads
    # and rewrites it). A launch that writes its own settings.json merges
    # isolated_settings() into it.
    (tmp_path / "user_data" / "settings.json").write_text(
        json.dumps(isolated_settings(tmp_path)), encoding="utf-8")
    try:
        yield tmp_path
    finally:
        # Break the junctions before tmp cleanup can descend through them
        # into the real assets/, src/ and layout/ trees (see
        # tests/conftest.py).
        for relative in reversed(links):
            link = tmp_path / relative
            try:
                _unlink_tree(link)
            except OSError:
                pass


def _probe(tmp_path, script, *args, timeout=180):
    env = dict(os.environ)
    env.update({
        "QT_API": "pyside6",
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    with _runtime(tmp_path) as cwd:
        result = subprocess.run(
            [sys.executable, "-B", "-c", script, str(PROJECT_ROOT), *args],
            cwd=str(cwd), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout)
    lines = [line for line in result.stdout.splitlines()
             if line.startswith(MARKER)]
    assert result.returncode == 0 and lines, (
        f"probe failed (exit {result.returncode})\nstdout:\n{result.stdout}"
        f"\nstderr:\n{result.stderr}")
    return json.loads(lines[-1][len(MARKER):])


_PRELUDE = r'''
import json
import sys
import threading

sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
MARKER = "<<<AUTONA_BOOT_PROBE>>>"

def report(result):
    sys.stdout.write(MARKER + json.dumps(result) + "\n")
    sys.stdout.flush()

def on_worker(fn):
    box = {}
    thread = threading.Thread(target=lambda: box.update(value=fn()))
    thread.start()
    thread.join()
    return box["value"]

def state_subscribers():
    """Who follows the state's publishes, by qualified name."""
    from src.core.StateManager import StateManager
    return {name: sorted(
                getattr(callback, "__qualname__", repr(callback))
                for callback in getattr(StateManager.observers, name)._callbacks)
            for name in ("state_updated", "state_big_change")}
'''


_CORE_SCRIPT = _PRELUDE + r'''
from qtpy.QtCore import QCoreApplication

app = QCoreApplication([])

from src.bootstrap import bootstrap_core
# As the headless shell runs it (src/headless.py): no plugin hook (ADR-009
# D.7).
bootstrap_core(headless=True)

from src import AutonaWebOperations
from src.AutonaHotkeys import AutonaHotkeys
from src.AutonaPlayerDB import AutonaPlayerDB
from src.AutonaShellOperations import AutonaShellOperations
from src.AutonaTournamentDataProvider import AutonaTournamentDataProvider
from src.AutonaUpdater import AutonaUpdater
from src.Helpers.AutonaQtHelper import in_gui_thread
from src.StateManagerBridge import StateManagerBridge
from src.core.Actions import AutonaActions
from src.core.AnalysisService import AnalysisService
from src.core.AppSettings import AppSettings
from src.core.ArchiveJobService import ArchiveJobService
from src.core.ArchiveWorkerInstaller import ArchiveWorkerInstaller
from src.core import HotkeyRules
from src.core.AssetPackService import AssetPackService
from src.core.BadWordFilter import BadWordFilter
from src.core.CountryCatalog import CountryCatalog
from src.core.GameAssetCatalog import GameAssetCatalog
from src.core.GameLoader import GameLoader
from src.core.MatchLogService import MatchLogService
from src.core.PlayerDB import PlayerDB
from src.core.SetSelectionService import SetSelectionService
from src.core.StateManager import StateManager
from src.core.StreamService import StreamService
from src.core.TaskExecutor import TaskExecutor
from src.core.TournamentInfoService import TournamentInfoService
from src.Helpers import AutonaQtHelper
from src.Helpers.AutonaLocaleHelper import AutonaLocaleHelper

# The filter reads the program locale through the injected callable, at
# censor time: a locale loaded after the bootstrap is the one it sees.
AutonaLocaleHelper.programLocale = "ja"
filter_locale = BadWordFilter.instance._programLocale()

# The stream title is core's (ADR-005 S4d): with no window and no panel, a
# tournament name written to the state becomes stream.title once the event
# loop runs the refresh the observer queued (through the GUI executor, made
# before the bootstrap by both shells -- here after it, as the harness does).
AutonaQtHelper.init_gui_executor()
StateManager.Set("tournamentInfo.tournamentName", "Core Cup")
title_before_loop = StateManager.Get("stream.title", "")
app.processEvents()
stream_title = StateManager.Get("stream.title", "")

# The game loader's registrations, as bootstrap_core() made them (ADR-005
# S-final SF-6c), read before the probe below replaces the selector.
provider = AutonaTournamentDataProvider.instance
loader = GameLoader.instance
registrations = {
    "selector": provider.selectGameFromStartGGId
        == loader.SelectGameFromStartGGId,
    "loads": AutonaWebOperations.loadGameByCodename
        == loader.LoadGameByCodename,
    "mods_off": AutonaWebOperations.turnModsOff == loader.TurnModsOff,
    "scan": AssetPackService.instance.scan == loader.Scan,
}

# The provider re-applies its game on every scan, through the selector --
# and it does so before the loader's startup restore, which the loader's
# Start() (the shells' UiMounted / Assemble) arms for the first scan. What
# the scan's end runs on the main thread (the loader's _OnScanned, ADR-005
# S-final SF-6b; until then the provider's and the desktop adapter's slots
# on onLoadAssets, in connection order) is the real one, with the
# provider's SetGameFromProvider as bootstrap_core() gave it (bootstrap_gui()
# until SF-6c); only what they end up calling is recorded.
order = []
provider.selectGameFromStartGGId = (
    lambda videogame: order.append(f"provider:{videogame}"))
restore = loader._RestoreSelectedGame
def recordRestore():
    order.append("restore")
    restore()
loader._RestoreSelectedGame = recordRestore
loader._pendingRestore = True  # what Start() arms

class FakeProvider:
    url = "https://www.start.gg/tournament/x/event/y"
    videogame = 1386

provider.provider = FakeProvider()
loader._OnScanned()
provider.provider = None

# The plugins (ADR-009 E.1): the parts, and the deps the shells' web server
# hands the routes when it is made. Neither flask nor the routes are
# imported by the bootstrap (ADR-003: flask after the window).
flask_at_bootstrap = "flask" in sys.modules
api_at_bootstrap = "src.AutonaPluginApi" in sys.modules
import os
from src import bootstrap
from src.core.PluginHooks import PluginHooks
from src.core.PluginInputs import PluginInputs
from src.core.PluginInstaller import PluginInstaller
from src.core.PluginInstalls import PluginInstalls
from src.core.PluginJobs import PluginJobs
from src.core.PluginListing import PluginListing
from src.core.PluginRegistry import PluginRegistry
from src.core.PluginRunner import PluginRunner
from src.core.PluginSecrets import PluginSecrets
from src.core.PluginSettings import PluginSettings
from src.core.PluginUpdates import PluginUpdates
from src.core.ShellPicks import ShellPicks
from src.core.SettingsManager import SettingsManager

deps = bootstrap.plugin_api_deps()
picked = ShellPicks.instance.Hold("folder", os.path.abspath("picked"))
plugins = {
    "parts": [PluginRunner.instance is not None,
              ShellPicks.instance is not None,
              PluginSecrets.instance is not None,
              PluginSettings.instance is not None,
              PluginRegistry.instance is not None,
              PluginInputs.instance is not None,
              PluginJobs.instance is not None,
              PluginInstaller.instance is not None,
              PluginInstalls.instance is not None,
              PluginListing.instance is not None,
              PluginUpdates.instance is not None],
    "flask_at_bootstrap": flask_at_bootstrap,
    "api_at_bootstrap": api_at_bootstrap,
    # The work folder is the throwaway one (_runtime's settings.json), so
    # the sweep read nothing of this PC's.
    "work_dir": SettingsManager.Get("archive.work_dir")
        == os.path.abspath("work"),
    # Scanned at launch: the built-in vodsplit is listed (its folder is not
    # in this throwaway directory: size 0).
    "listed": [entry.id for entry in PluginRegistry.instance.Entries()],
    "deps": [deps.registry is PluginRegistry.instance,
             deps.settings is PluginSettings.instance,
             deps.secrets is PluginSecrets.instance,
             deps.inputs is PluginInputs.instance,
             deps.jobs is PluginJobs.instance,
             deps.installs is PluginInstalls.instance,
             deps.listing is PluginListing.instance,
             deps.updates is PluginUpdates.instance],
    # Not this shell's: the reveal and the hooks are the desktop's (D.7:
    # no dispatcher, the match log and the installs told nothing).
    "later": [deps.revealFile, deps.hooks],
    "no_hooks": [PluginHooks.instance is None,
                 MatchLogService.instance._hooks is None,
                 PluginInstaller.instance._hooks is None,
                 PluginInstalls.instance._hooks is None,
                 not any(t.name == "AutonaPluginHooks"
                         for t in threading.enumerate())],
    # The installs hold the runs' starts; nothing blocked (no listing copy
    # in this throwaway directory, none shipped in a source checkout).
    "installs": [PluginInstaller.instance._jobs is PluginJobs.instance,
                 PluginInstalls.instance._installer
                 is PluginInstaller.instance,
                 PluginInstalls.instance.Blocklist() == ()],
    # The listing (P5b): this shell starts no fetch (no timer thread, no
    # job); what it holds is a local copy or nothing, never the network's.
    "listing": [PluginListing.instance.Snapshot().source != "network",
                not any(t.name == "AutonaPluginListing"
                        for t in threading.enumerate())],
    # The update check (P6): told by the installs; nothing read or written
    # at launch (no _updates.json), never checked.
    "updates": [PluginInstalls.instance._changed
                == PluginUpdates.instance.Forget,
                not os.path.exists(os.path.join("user_data", "plugins",
                                                "_updates.json")),
                PluginUpdates.instance.Snapshot().checked_at is None],
    # One pick resolver, the shell's picks (L10): the settings', the
    # routes' (a folder field, a run's params, the dev folder to add).
    "pick": [deps.resolvePick("folder", picked) == os.path.abspath("picked"),
             deps.resolvePick("file", picked), deps.resolvePick("folder", "x")],
    "same_pick": PluginSettings.instance._resolvePick == deps.resolvePick
        == ShellPicks.instance.Resolve,
    "user_data": [PluginSecrets.instance.userDataDir
                  == PluginSettings.instance.userDataDir
                  == PluginJobs.instance._userDataDir
                  == os.path.abspath("user_data")],
    "api_url": bootstrap._plugin_api_url(),
}

report({
    "app_type": type(QCoreApplication.instance()).__name__,
    "core": {
        "StateManagerBridge": StateManagerBridge.instance is not None,
        "AutonaActions": AutonaActions.instance is not None,
        "BadWordFilter": BadWordFilter.instance is not None,
        "GameAssetCatalog": GameAssetCatalog.instance is not None,
        "PlayerDB": PlayerDB.instance is not None,
        "AutonaTournamentDataProvider":
            AutonaTournamentDataProvider.instance is not None,
        "TournamentInfoService": TournamentInfoService.instance is not None,
        "CountryCatalog": CountryCatalog.instance is not None,
        "TaskExecutor": TaskExecutor.instance is not None,
        "StreamService": StreamService.instance is not None,
        "AnalysisService": AnalysisService.instance is not None,
        "SetSelectionService": SetSelectionService.instance is not None,
        "AppSettings": AppSettings.instance is not None,
        "GameLoader": GameLoader.instance is not None,
        "ArchiveJobService": ArchiveJobService.instance is not None,
        "ArchiveWorkerInstaller":
            ArchiveWorkerInstaller.instance is not None,
        "MatchLogService": MatchLogService.instance is not None,
    },
    "registrations": registrations,
    "plugins": plugins,
    "slot_order": order,
    "stream_title": [title_before_loop, stream_title],
    "state_subscribers": state_subscribers(),
    # Made; its first submit is the plugins' sweep (one job lane
    # thread), nothing else.
    "executor_threads": [t.name for t in threading.enumerate()
                         if t.name.startswith(("AutonaJob", "AutonaFanout"))],
    "bad_words_loaded": bool(BadWordFilter.instance.patterns),
    "filter_locale": filter_locale,
    "filter_country_languages":
        BadWordFilter.instance._countryLanguages("JP"),
    "filter_country_continent":
        BadWordFilter.instance._countryContinent("BR"),
    # The relay is the core stage's: the headless shell's web push needs it.
    "player_db_relay": AutonaPlayerDB._attachedTo is PlayerDB.instance
        and PlayerDB.instance.changed.subscriber_count() == 1,
    "gui": {
        "AutonaHotkeys": AutonaHotkeys.instance is not None,
        "AutonaUpdater": AutonaUpdater.instance is not None,
        "AutonaShellOperations": AutonaShellOperations.instance is not None,
        # No shell registers hotkeys with the OS here (ADR-005 S4ae).
        "hotkeys_applied": HotkeyRules.applied,
    },
    "board_host": type(AutonaWebOperations.boardHost).__name__,
    "shell_operations": [AutonaWebOperations.openSetSelection is not None,
                         AutonaWebOperations.renderThumbnail is not None,
                         AutonaWebOperations.startImageRender is not None],
    "in_gui_thread_main": in_gui_thread(),
    "in_gui_thread_worker": on_worker(in_gui_thread),
})
'''


# Everything that follows the state's publishes once the shells are built:
# the Qt adapter (every widget connects to it, never to the channels), and
# the core services allowed to subscribe (ADR-005 S4d: process-long, with
# Stop(), and they only read and queue inside the observer -- see
# .claude/rules/state-and-webserver.md): the stream title's and the match
# log's (ADR-006 A2). A new subscriber is a decision to make there, not
# here.
STATE_SUBSCRIBERS = {
    "state_updated": ["MatchLogService._OnStatePublished",
                      "StateManagerBridge._onStateUpdated",
                      "StreamService._OnStatePublished"],
    "state_big_change": ["MatchLogService._OnStatePublished",
                         "StateManagerBridge._onStateBigChange",
                         "StreamService._OnStatePublished"],
}


def test_bootstrap_core_runs_under_a_bare_qcoreapplication(tmp_path):
    result = _probe(tmp_path, _CORE_SCRIPT)

    assert result["app_type"] == "QCoreApplication"
    assert all(result["core"].values()), result["core"]
    assert not any(result["gui"].values()), result["gui"]
    # The plugins' sweep (the installs' and the runs': ADR-009 E.2) is the
    # executor's one job at
    # launch: a lane thread for it, no fan-out.
    assert len(result["executor_threads"]) == 1, result["executor_threads"]
    assert result["executor_threads"][0].startswith("AutonaJob")
    # The plugins (ADR-009 E.1): every part, every plugin route on the v1
    # blueprint added by the shells' web server (not the bootstrap: flask
    # stays after the window), the registry scanned, the routes' deps the
    # parts themselves -- the reveal and the hooks left to the desktop /
    # I5 -- and one pick resolver, the shell's picks.
    plugins = result["plugins"]
    assert all(plugins["parts"]), plugins
    assert plugins["flask_at_bootstrap"] is False
    assert plugins["api_at_bootstrap"] is False
    assert plugins["work_dir"] is True
    assert plugins["listed"] == ["taguyan.vodsplit", "taguyan.commentary"]
    assert all(plugins["deps"]), plugins
    assert plugins["later"] == [None, None]
    assert plugins["no_hooks"] == [True] * 5
    assert plugins["installs"] == [True, True, True]
    assert plugins["listing"] == [True, True]
    assert plugins["updates"] == [True, True, True]
    assert plugins["pick"] == [True, None, None]
    assert plugins["same_pick"] is True
    assert plugins["user_data"] == [True]
    assert plugins["api_url"].startswith("http://127.0.0.1:")
    assert plugins["api_url"].endswith("/api/v1")
    # The game loader is this stage's, registered for both shells (ADR-005
    # S-final SF-6c: the provider had no selector, and the web operations
    # no loader, until a shell registered its adapter's), and the provider's
    # game follows a scan ahead of the startup restore.
    assert result["registrations"] == {
        "selector": True, "loads": True, "mods_off": True, "scan": True}
    assert result["slot_order"] == ["provider:1386", "restore"]
    # The web operations' defaults: the web layer's board host, no shell
    # operation (the desktop's alone, ADR-005 S3e-9).
    assert result["board_host"] == "BoardHost"
    assert result["shell_operations"] == [False, False, False]
    # The core bad-word filter got AutonaLocaleHelper's locale and country
    # tables (ADR-005 S3e-1), and the player DB its db_updated relay.
    assert result["bad_words_loaded"] is True
    assert result["filter_locale"] == "ja"
    assert result["filter_country_languages"] == ["ja"]
    assert result["filter_country_continent"] == "SA"
    assert result["player_db_relay"] is True
    # The stream title follows the tournament with no panel (ADR-005 S4d),
    # written from the event loop, never from inside the publish.
    assert result["stream_title"] == ["", "Core Cup"]
    assert result["state_subscribers"] == STATE_SUBSCRIBERS
    # The QCoreApplication's thread is "the GUI thread" for GuiExecutor's
    # purposes: the headless shell's event loop runs there.
    assert result["in_gui_thread_main"] is True
    assert result["in_gui_thread_worker"] is False


_GUI_SCRIPT = _PRELUDE + r'''
from qtpy.QtWidgets import QApplication

app = QApplication([])

from src.bootstrap import bootstrap_core, bootstrap_gui
bootstrap_core()

from src.core.StateManager import StateManager
# A score subtree left over from the previous run, as LoadState() restores
# it: bootstrap_gui() must still drop it (AutonaActions.MakeBoards, ADR-005
# S4ac-1; the scoreboard dock's constructor until then).
StateManager.Set("score.1.team.1.player.1.name", "yesterday")
StateManager.Set("score.4.team.1.teamName", "stale board")
before = StateManager.Get("score")

bootstrap_gui()
bootstrap_gui()  # idempotent

from src import AutonaWebOperations
from src.AutonaHotkeys import AutonaHotkeys
from src.AutonaShellOperations import AutonaShellOperations
from src.AutonaTournamentDataProvider import AutonaTournamentDataProvider
from src.Helpers.AutonaQtHelper import in_gui_thread
from src.core import HotkeyRules
from src.core.Actions import AutonaActions
from src.core.GameLoader import GameLoader

provider = AutonaTournamentDataProvider.instance
loader = GameLoader.instance


def hooks_wiring():
    from src import bootstrap
    from src.core.MatchLogService import MatchLogService
    from src.core.PluginHooks import PluginHooks
    from src.core.PluginInstaller import PluginInstaller
    from src.core.PluginInputs import PluginInputs
    from src.core.PluginInstalls import PluginInstalls
    from src.core.PluginJobs import PluginJobs
    from src.core.PluginTypes import (
        JobState, Lane, Trigger, TriggerKind, RunRecord, HookEvent)
    from src.core.ResultService import ResultService
    hooks = PluginHooks.instance
    told = []
    hooks.RunEnded = lambda *args: told.append(("ended", args[0], args[1]))
    hooks.LaneFreed = lambda: told.append(("freed",))
    hooks.ResultImageSaved = lambda path: told.append(("image", path))
    record = lambda kind: RunRecord(
        run_id="r", plugin="a.b", job="j",
        trigger=Trigger(kind, event=HookEvent.MATCH_DECIDED,
                        hook="j/match_decided")
        if kind is TriggerKind.HOOK else Trigger(kind),
        lane=Lane.LIGHT, state=JobState.DONE, started_at="")
    PluginJobs.instance._onRunEnded(record(TriggerKind.HOOK))
    PluginJobs.instance._onRunEnded(record(TriggerKind.MANUAL))
    PluginJobs.instance._onLaneFreed(Lane.LIGHT)
    PluginJobs.instance._onLaneFreed(Lane.HEAVY)
    ResultService.instance._saved("/x.png")
    del hooks.RunEnded, hooks.LaneFreed, hooks.ResultImageSaved
    return {
        "made": hooks is not None,
        "started": any(t.name == "AutonaPluginHooks"
                       for t in threading.enumerate()),
        "given": [MatchLogService.instance._hooks is hooks,
                  PluginInstaller.instance._hooks is hooks,
                  PluginInstalls.instance._hooks is hooks,
                  bootstrap.plugin_api_deps().hooks is hooks],
        # The golden inputs a sample run hands (D.6), the same folder the
        # input sources take a sample image from.
        "samples": [hooks._samplesDir == PluginInputs.instance.samplesDir,
                    hooks._samplesDir.replace("\\", "/")
                    .endswith("/docs/plugins/inputs")],
        "told": told,
    }

# The boards as the bootstrap left them, before anything below writes.
with StateManager.lock:
    launch_boards = {
        "score_after": StateManager.Get("score"),
        "published": StateManager.lastSavedState.get("score"),
        "held": sorted(StateManager.heldPrefixes),
        "pending": [StateManager.HasPendingChanges(f"score.{n}")
                    for n in (1, 2, 3)],
    }

report({
    "score_before": before is not None,
    **launch_boards,
    "hotkeys": AutonaHotkeys.instance is not None,
    "actions_connected": AutonaHotkeys._actions_connected,
    "hotkeys_applied": HotkeyRules.applied,
    "board_host": type(AutonaWebOperations.boardHost).__name__,
    # bootstrap_core()'s registrations, which this stage leaves as they are
    # (ADR-005 S-final SF-6c: it registered its asset adapter's loader until
    # then).
    "selector": provider.selectGameFromStartGGId
        == loader.SelectGameFromStartGGId,
    "game_loader": AutonaWebOperations.loadGameByCodename
        == loader.LoadGameByCodename,
    "mods_off": AutonaWebOperations.turnModsOff == loader.TurnModsOff,
    # The desktop's shell operations are AutonaShellOperations' (ADR-005 S4y:
    # the dock's until then). It holds no window since ADR-005 S4ac-3 (the
    # Qt set selection / station windows went with the Qt SCORE).
    "shell_operations": [
        AutonaWebOperations.openSetSelection
        == AutonaShellOperations.instance.OpenSetSelection,
        AutonaWebOperations.renderThumbnail
        == AutonaShellOperations.instance.RenderThumbnail,
        AutonaWebOperations.startImageRender
        == AutonaShellOperations.instance.StartImageRender],
    # Every board is made by the bootstrap (AutonaActions.MakeBoards, ADR-005
    # S4ac-1). None was until then: the window's CreateScoreboard made the
    # one it showed (AutonaActions.EnsureBoard, ADR-005 S4y).
    "boards_ensured": [AutonaActions.instance.BoardEnsured(n)
                       for n in (1, 2, 3)],
    # The plugin routes' artifact reveal is the desktop's (ADR-009 D4), and
    # so is the plugin side of the shell requests (L10).
    "plugin_reveal": __import__("src.bootstrap", fromlist=["x"])
        .plugin_api_deps().revealFile.__name__,
    "plugin_shell": [
        AutonaShellOperations.instance._picks
        is __import__("src.core.ShellPicks", fromlist=["x"])
        .ShellPicks.instance,
        AutonaShellOperations.instance._registry
        is __import__("src.core.PluginRegistry", fromlist=["x"])
        .PluginRegistry.instance],
    # The hooks' dispatcher is the desktop's (ADR-009 D5 / E.1): made by
    # bootstrap_core() and started, given to the match log, the installs,
    # the routes; the runs' ends and the result images reach it.
    "hooks": hooks_wiring(),
    "state_subscribers": state_subscribers(),
    "in_gui_thread_main": in_gui_thread(),
    "in_gui_thread_worker": on_worker(in_gui_thread),
})
'''


def test_bootstrap_gui_builds_the_adapters_and_resets_the_score_root(
        tmp_path):
    result = _probe(tmp_path, _GUI_SCRIPT)

    assert result["score_before"] is True
    # The restored subtree is gone, the stale board with it, and the three
    # boards are made in its place (ADR-005 S4ac-1): published as written,
    # boards 1 / 2 behind their 反映 button, nothing pending. With them the
    # boards their next match is prepared on, 11 / 12, never published.
    score = result["score_after"]
    assert set(score) == {"1", "2", "3", "11", "12"}
    assert "yesterday" not in json.dumps(score)
    assert score["1"]["team"]["1"]["color"] and score["2"]["team"]["1"]["color"]
    assert set(score["3"]["team"]["1"]["player"]) == {
        str(member) for member in range(1, 10)}
    assert result["published"] == {
        board: score[board] for board in ("1", "2", "3")}
    assert [p for p in result["held"] if p.startswith("score.")] == [
        "score.1", "score.2"]
    assert result["pending"] == [False, False, False]
    assert result["hotkeys"] and result["actions_connected"]
    assert result["hotkeys_applied"] is True
    # The web layer's own board host, as headless (ADR-005 S4ad).
    assert result["board_host"] == "BoardHost"
    assert result["selector"] is True
    assert result["game_loader"] is True
    assert result["mods_off"] is True
    assert result["shell_operations"] == [True, True, True]
    assert result["boards_ensured"] == [True, True, True]
    assert result["plugin_reveal"] == "_reveal_plugin_file"
    assert result["plugin_shell"] == [True, True]
    hooks = result["hooks"]
    assert hooks["made"] and hooks["started"], hooks
    assert hooks["given"] == [True] * 4
    assert hooks["samples"] == [True, True]
    # A hook's run's end (not a manual one's), the light lane (not the
    # heavy one), each result image saved.
    assert hooks["told"] == [["ended", "a.b", "j/match_decided"], ["freed"],
                             ["image", "/x.png"]]
    assert result["state_subscribers"] == STATE_SUBSCRIBERS
    assert result["in_gui_thread_main"] is True
    assert result["in_gui_thread_worker"] is False


# ── The web server thread ───────────────────────────────────────────────


_WEBSERVER_SCRIPT = _PRELUDE + r'''
import socket
import time
import urllib.error
import urllib.request

port = int(sys.argv[2])

from qtpy.QtWidgets import QApplication
app = QApplication([])

from src.bootstrap import bootstrap_core, bootstrap_gui
bootstrap_core()
bootstrap_gui()
from src.Helpers import AutonaQtHelper
AutonaQtHelper.init_gui_executor()

from src.core.SettingsManager import SettingsManager
SettingsManager.Set("general.webserver_port", port)
SettingsManager.Set("general.webserver_listen_lan", False)

from src.AutonaWebServer import WebServer

failures = []
server = WebServer(on_start_failed=failures.append)
server.start()

health = None
preview_port = None
deadline = time.monotonic() + 30
while time.monotonic() < deadline:
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/v1/health", timeout=2) as resp:
            data = json.loads(resp.read())["data"]
            health = (resp.status, data["status"])
            preview_port = data["previewPort"]
            break
    except Exception:
        time.sleep(0.1)

# The preview listener (ADR-005 S-final SF-8a): its own port, what a layout
# reads, and a write refused there even from this PC.
def preview_answer(path, method="GET"):
    request = urllib.request.Request(
        f"http://127.0.0.1:{preview_port}{path}", method=method)
    try:
        with urllib.request.urlopen(request, timeout=5) as resp:
            return [resp.status, None]
    except urllib.error.HTTPError as error:
        return [error.code, json.loads(error.read())["error"]["code"]]

preview_health = preview_answer("/api/v1/health")
preview_write = preview_answer("/api/v1/scoreboards/1/score:reset", "POST")
preview_threads = [t.name for t in threading.enumerate()
                   if t.name == "AutonaWebServerPreview"]

# The delta flusher runs beside the server (ADR-005 S3f-5).
flusher_while_serving = [t.name for t in threading.enumerate()
                         if t.name == "AutonaWebServerDeltas"]

# What a board's pending values did reaches the clients through the Bridge
# (ADR-005 S4u), both channels, from __init__.
from src.StateManagerBridge import StateManagerBridge
notices = []
real_emit = WebServer.ws_emit
WebServer.ws_emit = staticmethod(
    lambda event, *args, **kwargs: notices.append([event, args[0]]))
StateManagerBridge.instance.held_dirty_changed.emit("score.1", False)
StateManagerBridge.instance.held_state_updated.emit("score.2")
# What a board follows (ADR-005 S4v): core's channel, from __init__ too.
from src.core.SetFollowService import SetFollowService
SetFollowService.changes.notify(1)
# The battle format (ADR-005 S4z): core's channel, from __init__ too.
from src.core.Actions import AutonaActions
AutonaActions.battleFormatChanges.notify("team")
# What the app is busy with (ADR-005 S-final SF-2): core's channel, from
# __init__ too; the notice carries the status as it is when sent.
from src.core.StatusService import StatusService
status_token = StatusService.Push("top8_import")
status_snapshot = StatusService.Snapshot()
deadline = time.monotonic() + 10
while len(notices) < 5 and time.monotonic() < deadline:
    time.sleep(0.02)
WebServer.ws_emit = real_emit
StatusService.Pop(status_token)

started = time.monotonic()
stopped = server.stop(10.0)
stop_seconds = time.monotonic() - started

try:
    socket.create_connection(("127.0.0.1", port), timeout=2).close()
    after_stop = "accepted"
except OSError:
    after_stop = "refused"
try:
    socket.create_connection(("127.0.0.1", preview_port), timeout=2).close()
    preview_after_stop = "accepted"
except OSError:
    preview_after_stop = "refused"
preview_port_after_stop = WebServer.PreviewPort()

server.start()  # no restart after stop()
time.sleep(0.3)
try:
    socket.create_connection(("127.0.0.1", port), timeout=2).close()
    after_restart = "accepted"
except OSError:
    after_restart = "refused"

# 192.0.2.1 (TEST-NET-1) is never a local address: the bind fails.
failing = WebServer(on_start_failed=failures.append)
failing.host_name = "192.0.2.1"
failing.start()
deadline = time.monotonic() + 15
while not failures and time.monotonic() < deadline:
    time.sleep(0.05)
failing_thread_gone = failing.stop(5.0)

report({
    "health": health,
    "preview_port": preview_port,
    "preview_health": preview_health,
    "preview_write": preview_write,
    "preview_threads": preview_threads,
    "preview_after_stop": preview_after_stop,
    "preview_port_after_stop": preview_port_after_stop,
    "flusher_while_serving": flusher_while_serving,
    "notices": notices,
    "status_snapshot": status_snapshot,
    "stopped": stopped,
    "stop_seconds": stop_seconds,
    "after_stop": after_stop,
    "after_restart": after_restart,
    "failures": failures,
    "failing_thread_gone": failing_thread_gone,
    "server_threads": [t.name for t in threading.enumerate()
                       if t.name.startswith("AutonaWebServer")],
})
'''


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_web_server_thread_serves_stops_and_reports_a_failed_start(
        tmp_path):
    port = _free_port()
    result = _probe(tmp_path, _WEBSERVER_SCRIPT, str(port))

    assert result["health"] == [200, "ok"]
    # The preview listener (ADR-005 S-final SF-8a): another port, read-only,
    # stopped with the server (its thread is in server_threads below).
    assert isinstance(result["preview_port"], int)
    assert result["preview_port"] != port
    assert result["preview_health"] == [200, None]
    assert result["preview_write"] == [403, "FORBIDDEN"]
    assert result["preview_threads"] == ["AutonaWebServerPreview"]
    assert result["preview_after_stop"] == "refused"
    assert result["preview_port_after_stop"] is None
    assert result["flusher_while_serving"] == ["AutonaWebServerDeltas"]
    assert result["notices"] == [
        ["scoreboard_pending", {"board": 1, "dirty": False}],
        ["scoreboard_pending", {"board": 2, "dirty": False}],
        ["scoreboard_follow", {"board": 1}],
        ["battle_format", {}],
        ["status", result["status_snapshot"]]]
    assert [job["code"] for job in result["status_snapshot"]["jobs"]] == [
        "top8_import"]
    # stop() joins the delta flusher too: no AutonaWebServer* thread is
    # left below (server_threads).
    assert result["stopped"] is True
    # werkzeug's serve_forever polls every 0.5 s; anything near the 10 s
    # grace period means shutdown() did not reach the loop.
    assert result["stop_seconds"] < 5
    assert result["after_stop"] == "refused"
    assert result["after_restart"] == "refused"
    assert len(result["failures"]) == 1
    assert "could not listen on 192.0.2.1" in result["failures"][0]
    assert result["failing_thread_gone"] is True
    assert result["server_threads"] == []
