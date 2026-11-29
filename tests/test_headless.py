"""The headless shell's assembly (src/headless.py, ADR-005 S3c).

src/headless.Assemble() run for real in a subprocess -- a bare
QCoreApplication in a throwaway working directory, a game pack installed
there, the web server on a free port -- with the start.gg download (the
network) stubbed out. Pinned:

- the registrations the desktop makes in bootstrap_gui() have headless
  counterparts: the game selector the tournament provider loads its game
  through (S3c-1 review: a missing one means a tournament's game never
  loads, with only a warning in the log), the game loader the web
  operations use; the board host is the one of both shells (ADR-005 S4ad:
  the desktop registered its own until then); no desktop adapter is built;
- what the run makes and imports (ADR-005 S3f-6): no GUI application
  object, no widget, and none of the src modules that define a QWidget
  subclass (found by AST) -- in place of "no QtGui / QtWidgets", which
  qtpy rules out (importing it loads both) -- and nothing the macOS
  headless build leaves out (packaging/autona-macos-headless.spec);
- the games follow the desktop's startup: the scan, the provider's game
  re-applied after every scan (selector first), the last pick restored once
  -- loaded through the catalog, with the pick persisted and the web
  server's / player DB's listeners told; the player DB's refresh normalises
  the loaded game's mains as the desktop's does (the Qt model clean-up's
  PR3): /playerdb, its push and local_players.json match the golden the
  desktop is held to (tests/fixtures/player_db/normalised_golden.json);
- the shared wiring is live: a tournament payload is written, a cleared URL
  forgets the selected game;
- the shutdown stops the server, stops the task executor (running jobs told
  to stop, queued ones cancelled; ADR-005 S3f-1) and writes
  user_data/state.json.

And in this process: the stop handlers come before the assembly (a stop
asked for during it ends the run once assembled, with no loop), the
shutdown stops the server, then the task executor, then writes, and
removes the console handler last; main.py's
launch checks -- AUTONA_INSTANCE_TAG (read from source only; letters,
digits and hyphens) and Autona.exe refusing --headless before its
single-instance gate (simulated: sys.frozen set, the message box answered),
while the frozen build elsewhere (the macOS headless build; simulated:
sys.platform set too) always runs headless, in its own folder.

The real process -- main.py --headless, its single-instance gate and its
stop on Ctrl+Break -- is tests/test_headless_smoke.py.
"""
import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_bootstrap_split import _PRELUDE, _free_port, _probe

PROJECT_ROOT = Path(__file__).resolve().parents[1]
NORMALISED_GOLDEN = (PROJECT_ROOT / "tests" / "fixtures" / "player_db"
                     / "normalised_golden.json")

_ASSEMBLY_SCRIPT = _PRELUDE + r'''
import os
import time
import urllib.request

port = int(sys.argv[2])

# The settings a headless operator would have written, and a game pack
# (the harness's synthetic one, tests/conftest.py loadCharacters).
os.makedirs("user_data/games/probe_game/base_files/icon", exist_ok=True)
with open("user_data/settings.json", "w", encoding="utf-8") as f:
    json.dump({"general": {"webserver_port": port,
                           "webserver_listen_lan": False},
               # The work folder inside the throwaway directory (the
               # launch's plugin sweep reads it): tests/conftest.py
               # isolated_settings.
               "archive": {"work_dir": os.path.abspath("work")},
               "SELECTED_GAME_CODENAME": "probe_game"}, f)
with open("user_data/games/probe_game/base_files/config.json", "w",
          encoding="utf-8") as f:
    json.dump({"name": "Probe Game", "smashgg_game_id": 1386,
               "character_to_codename": {"Mario": {"codename": "mario"}}}, f)
with open("user_data/games/probe_game/base_files/icon/config.json", "w",
          encoding="utf-8") as f:
    json.dump({"type": ["icon"], "prefix": "", "postfix": "_"}, f)
from PIL import Image
Image.new("RGBA", (8, 8), (200, 30, 30, 255)).save(
    "user_data/games/probe_game/base_files/icon/mario_0.png")
# A player DB whose probe_game mains are stored the old ways (the skin a
# string, no variant slot): tests/fixtures/player_db/normalised_golden.json,
# which the desktop's refresh is held to as well (tests/test_player_db.py).
with open(os.path.join(sys.argv[1], "tests", "fixtures", "player_db",
                       "normalised_golden.json"), encoding="utf-8") as f:
    normalised = json.load(f)
with open("user_data/local_players.json", "w", encoding="utf-8") as f:
    f.write(normalised["local_players"])
# An asset upload an earlier run left (ADR-005 S-final SF-4b-1): the first
# scan removes it.
os.makedirs("user_data/.autona-uploads", exist_ok=True)
with open("user_data/.autona-uploads/upload-left.zip", "wb") as f:
    f.write(b"PK" * 64)

from qtpy.QtCore import QCoreApplication
app = QCoreApplication([])

from src.core.GameAssetCatalog import GameAssetCatalog
GameAssetCatalog.DownloadStartGGCharacters = lambda self: None  # network

from src import headless
shell = headless.Assemble(app)

from src import AutonaWebOperations as WebOps
from src.AutonaPlayerDB import AutonaPlayerDB
from src.AutonaTournamentDataProvider import AutonaTournamentDataProvider
from src.StateManagerBridge import StateManagerBridge
from src.core.GameLoader import GameLoader
from src.core.SettingsManager import SettingsManager
from src.core.StateManager import StateManager
from src.core.StatePersistence import StatePersistence

provider = AutonaTournamentDataProvider.instance
# bootstrap_core()'s, the desktop's too (ADR-005 S-final SF-6c; the shell's
# HeadlessGames held one until then).
loader = GameLoader.instance
catalog = GameAssetCatalog.instance
events = []
StateManagerBridge.instance.game_loaded.connect(
    lambda: events.append("game_loaded"))
AutonaPlayerDB.signals.db_updated.connect(lambda: events.append("db_updated"))

def built(module, name):
    # Looked up, not imported: the modules the run imports are pinned
    # (below), so the probe imports nothing the shell does not.
    cls = getattr(sys.modules.get(module), name, None)
    return cls is not None and cls.instance is not None

def pump(done, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if done():
            return True
        time.sleep(0.02)
    return False

result = {
    "app_type": type(QCoreApplication.instance()).__name__,
    # The loader is core's GameLoader (ADR-005 S-final SF-6b), registered by
    # bootstrap_core() (SF-6c).
    "selector": provider.selectGameFromStartGGId
        == loader.SelectGameFromStartGGId,
    "loader": WebOps.loadGameByCodename == loader.LoadGameByCodename,
    # A tournament newly loaded turns the mods off through the same loader
    # (ADR-005 S-final SF-5b-1).
    "mods_off": WebOps.turnModsOff == loader.TurnModsOff,
    "board_host": type(WebOps.boardHost).__name__,
    # The shell operations (ADR-005 S3e-9): the desktop's alone.
    "shell_operations": [WebOps.openSetSelection is not None,
                         WebOps.renderThumbnail is not None,
                         WebOps.startImageRender is not None],
    "desktop": [name for module, name in (
        ("src.AutonaHotkeys", "AutonaHotkeys"),
        ("src.AutonaUpdater", "AutonaUpdater"))
        if built(module, name)],
    "seeded": {key: isinstance(StateManager.Get(key), dict)
               for key in ("score.1", "score.2", "score.3",
                           "tournamentInfo", "commentary")},
}

# The startup scan, then the restore of the last pick: a real load.
result["restored"] = pump(
    lambda: StateManager.Get("game.codename") == "probe_game"
    and "db_updated" in events)
result["persisted"] = SettingsManager.Get("SELECTED_GAME_CODENAME")
result["events"] = events[:]
result["uploads_after_scan"] = os.listdir("user_data/.autona-uploads")

# The load's player DB refresh normalised the loaded game's mains, as the
# desktop's does (the Qt model clean-up's PR3; the headless shell kept them
# as stored until then): what the push sends, and the next save's file.
from src.core.PlayerDB import PlayerDB
result["playerdb_push"] = json.dumps(WebOps.get_playerdb())
PlayerDB.instance.SaveDB()
with open("user_data/local_players.json", encoding="utf-8") as f:
    result["local_players"] = f.read()

# Served by the thread.
with urllib.request.urlopen(
        f"http://127.0.0.1:{port}/api/v1/health", timeout=5) as response:
    result["health"] = response.status
with urllib.request.urlopen(
        f"http://127.0.0.1:{port}/playerdb", timeout=5) as response:
    result["playerdb_http"] = json.loads(response.read())

# The settings page's (ADR-005 S4ae): no hotkeys object here, so the page is
# told they are not applied; a save still reaches settings.json, as this
# PC's own request (THIS_PC). The server's binding is what it listens on.
def v1(method, path, body=None):
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/v1{path}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.status, json.loads(response.read())

status, body = v1("GET", "/settings")
result["settings"] = {
    "status": status,
    "applied": body["data"]["hotkeys"]["applied"],
    "listening": body["data"]["network"]["listening"],
    "restartPending": body["data"]["network"]["restartPending"],
}
status, body = v1("PATCH", "/settings/hotkeys",
                  {"keys": {"load_set": "alt+ctrl+o"}})
result["settings"]["hotkey_save"] = status
result["settings"]["saved"] = SettingsManager.Get("hotkeys.load_set")

# The game asset routes but the list are the desktop's shared view's alone
# (SHELL, ADR-005 S-final SF-4b-1): no secret is issued headless, so this
# PC's own request -- with a made-up secret, too -- is refused before a
# byte of the upload is written.
def refused(method, path, data, headers):
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/v1{path}", method=method, data=data,
        headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code

shellLike = {"Sec-Fetch-Site": "same-origin", "X-Autona-Shell": "x" * 43}
result["asset_routes"] = [
    refused("POST", "/assets/uploads", b"PK" * 64,
            dict(shellLike, **{"Content-Type": "application/zip"})),
    refused("GET", "/assets/job", None, shellLike),
    refused("POST", "/assets/job:cancel", b'{"revision": 1}',
            {"Content-Type": "application/json"}),
]
result["uploads_after_refusal"] = os.listdir("user_data/.autona-uploads")

# Every later scan re-applies the provider's game through the selector;
# the last pick is restored on the first scan only.
order = []
loader.LoadGameByCodename = (
    lambda codename, **kwargs: order.append(codename))
class FakeProvider:
    url = "https://www.start.gg/tournament/x/event/y"
    videogame = 1386
provider.provider = FakeProvider()
rescan = threading.Thread(target=loader.Scan)
rescan.start()
rescan.join()
pump(lambda: order)
pump(lambda: False, timeout=0.3)
result["rescan_order"] = order[:]
provider.provider = None

# The shared wiring (the payload writer), and core's clear (ADR-005 S4f),
# which forgets the selected game.
provider.signals.tournament_data_updated.emit({"tournamentName": "Probe Cup"})
result["tournament_name"] = StateManager.Get("tournamentInfo.tournamentName")

# The stream title is core's (ADR-005 S4d): made from the tournament and
# the game (1386: SSBU) with no panel, and from the top entrants the
# provider hands over when its entrants fetch has them.
result["stream_title"] = pump(
    lambda: StateManager.Get("stream.title") == "Probe Cup - SSBU")
from src.core.StreamService import StreamService
StreamService.instance.SetTopEntrants(
    [{"seed": 1, "gamerTag": "Ada"}, {"seed": 2, "gamerTag": "Bob"}])
pump(lambda: StateManager.Get("stream.title") != "Probe Cup - SSBU",
     timeout=5)
result["stream_title_entrants"] = StateManager.Get("stream.title")
result["selected_before_clear"] = catalog.Current().codename
from src.core.TournamentService import TournamentService
TournamentService.instance.ClearTournament()
result["selected_after_clear"] = catalog.Current().codename
result["url_after_clear"] = TournamentService.TournamentUrl()

# Jobs queued behind a full job lane when the shell stops (ADR-005 S3f-1):
# the running ones are told to stop, the queued ones never run.
from src.core.TaskExecutor import TaskExecutor
executor = TaskExecutor.instance
started = threading.Semaphore(0)
def blocking():
    started.release()
    executor.stopping.wait(30)
    return "stopped"
ran = []
running = [executor.submit(blocking, task_name=f"probe-running-{i}")
           for i in range(TaskExecutor.JOB_WORKERS)]
# Every lane thread busy before the next submits, so those are queued.
lane_full = all([started.acquire(timeout=10) for _ in running])
queued = [executor.submit(lambda: ran.append("queued"),
                          task_name=f"probe-{i}")
          for i in range(2)]

shell.Shutdown()
result["stopped"] = shell.stopped.is_set()
result["state_json"] = os.path.isfile(StatePersistence.Path() or "")
result["executor"] = {
    "lane_full": lane_full,
    "stopping": executor.stopping.is_set(),
    "running": [f.result(5) for f in running],
    "queued_ran": ran,
    "queued_cancelled": sum(f.cancelled() for f in queued),
    "after": executor.submit(lambda: None, task_name="late").cancelled(),
}

# What the whole run made and imported (ADR-005 S3f-6). qtpy loads
# PySide6.QtGui and PySide6.QtWidgets whatever the shell does, so those
# are looked up, not asked for.
import gc
qtgui = sys.modules.get("PySide6.QtGui")
qtwidgets = sys.modules.get("PySide6.QtWidgets")
result["qt"] = {
    "gui_application": qtgui is not None and isinstance(
        QCoreApplication.instance(), qtgui.QGuiApplication),
    "widgets": 0 if qtwidgets is None else sum(
        isinstance(o, qtwidgets.QWidget) for o in gc.get_objects()),
}
result["src_modules"] = sorted(
    name for name in sys.modules if name == "src" or name.startswith("src."))
result["qt_modules"] = sorted(
    name for name in sys.modules
    if name.split(".")[0] in ("PySide6", "qdarktheme"))
report(result)
'''


def test_the_headless_shell_assembles_and_runs(tmp_path):
    port = _free_port()
    result = _probe(tmp_path, _ASSEMBLY_SCRIPT, str(port))

    assert result["app_type"] == "QCoreApplication"
    # The registrations (S3c-1 review: the selector's must not go missing).
    assert result["selector"] is True
    assert result["loader"] is True
    assert result["mods_off"] is True
    assert result["board_host"] == "BoardHost"
    assert result["shell_operations"] == [False, False, False]
    assert result["desktop"] == []
    assert all(result["seeded"].values()), result["seeded"]

    # The games: scanned, the last pick restored and loaded via the catalog.
    assert result["restored"] is True, result
    assert result["persisted"] == "probe_game"
    # The upload an earlier run left, removed by the first scan (SF-4b-1).
    assert result["uploads_after_scan"] == []
    # Told through the bridge (ADR-005 S-final SF-6c; the shell's
    # gameChanged until then), the player DB's refresh first.
    assert "game_loaded" in result["events"]
    assert "db_updated" in result["events"]
    assert result["events"].index("db_updated") < result["events"].index(
        "game_loaded")
    # ...and the player DB followed it as the desktop's does: the same
    # normalised mains in /playerdb, its push and local_players.json, key
    # order included (the golden is the desktop's model build's).
    golden = json.loads(NORMALISED_GOLDEN.read_text(encoding="utf-8"))
    assert golden["codename"] == "probe_game"
    assert result["playerdb_push"] == golden["after"]["playerdb"]
    assert result["local_players"] == golden["after"]["local_players"]
    assert result["playerdb_http"] == json.loads(golden["after"]["playerdb"])

    assert result["health"] == 200
    # The settings page (ADR-005 S4ae): the headless shell registers no
    # hotkeys and says so; the save is kept for the desktop.
    assert result["settings"] == {
        "status": 200, "applied": False,
        "listening": {"port": port, "lan": False}, "restartPending": False,
        "hotkey_save": 200, "saved": "Ctrl+Alt+O"}
    # The asset routes but the list: the shell's alone (SF-4b-1), nothing
    # written.
    assert result["asset_routes"] == [403, 403, 403]
    assert result["uploads_after_refusal"] == []
    # A rescan re-applies the provider's game, and only that.
    assert result["rescan_order"] == ["probe_game"]

    assert result["tournament_name"] == "Probe Cup"
    # The stream title, generated headless (ADR-005 S4d): before S4d only
    # the 配信設定 panel made it, so a headless run never had one.
    assert result["stream_title"] is True, result
    assert result["stream_title_entrants"] == (
        "Probe Cup ft. Ada Bob ... and more! - SSBU")
    assert result["selected_before_clear"] == "probe_game"
    assert result["selected_after_clear"] is None
    assert result["url_after_clear"] == ""

    assert result["stopped"] is True
    assert result["state_json"] is True
    # The shutdown stopped the task executor: the running jobs were told to
    # stop and finished, the queued ones were cancelled, and a later submit
    # is cancelled at once (ADR-005 S3f-1).
    executor = result["executor"]
    assert executor["lane_full"] is True
    assert executor["stopping"] is True
    assert executor["running"] == ["stopped"] * len(executor["running"])
    assert executor["queued_ran"] == []
    assert executor["queued_cancelled"] == 2
    assert executor["after"] is True

    # No GUI application object, no widget, no module of the desktop's
    # widgets (ADR-005 S3f-6).
    assert result["qt"] == {"gui_application": False, "widgets": 0}
    imported = set(result["src_modules"])
    assert "src.headless" in imported and "src.AutonaWebServer" in imported
    widgetModules = _widget_modules()
    assert imported.isdisjoint(widgetModules), sorted(
        imported & widgetModules)
    # The macOS headless build leaves the desktop's modules and the
    # WebEngine out (packaging/autona-macos-headless.spec): a headless run
    # that imports one would fail there only. The Qt modules autona.spec
    # excludes too are qtpy's tries (tests/test_release_bundle.py).
    macExcludes = _spec_excludes(MACOS_HEADLESS_SPEC)
    assert {name for name in imported
            if _excluded(name, macExcludes)} == set()
    qtTried = set(_spec_excludes(WINDOWS_SPEC))
    assert {name for name in result["qt_modules"]
            if _excluded(name, set(macExcludes) - qtTried)} == set()


WINDOWS_SPEC = PROJECT_ROOT / "packaging" / "autona.spec"
MACOS_HEADLESS_SPEC = (PROJECT_ROOT / "packaging"
                       / "autona-macos-headless.spec")


def _spec_excludes(spec):
    """The `excludes` of a PyInstaller spec's Analysis, by AST."""
    tree = ast.parse(spec.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "excludes":
            return [element.value for element in node.value.elts]
    raise AssertionError(f"no excludes in {spec}")


def _excluded(module, excludes):
    """Whether PyInstaller leaves `module` out: it, or a package it is in,
    is excluded."""
    return any(module == name or module.startswith(name + ".")
               for name in excludes)


def test_the_macos_headless_spec_keeps_what_the_headless_shell_needs():
    # Kept: what every headless run imports (main.py's IPC server is
    # QtNetwork's; the assembly test above pins the rest), and the data
    # AutonaResolve falls back to _MEIPASS for, as autona.spec collects it.
    excludes = _spec_excludes(MACOS_HEADLESS_SPEC)
    for module in ("PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets",
                   "PySide6.QtNetwork", "src.headless", "src.bootstrap",
                   "src.AutonaWebServer", "src.core"):
        assert not _excluded(module, excludes), module
    # Everything autona.spec excludes stays out here too.
    assert set(_spec_excludes(WINDOWS_SPEC)) <= set(excludes)
    spec = MACOS_HEADLESS_SPEC.read_text(encoding="utf-8")
    windows = WINDOWS_SPEC.read_text(encoding="utf-8")
    for data in ("('../assets/versions.json', 'assets')",
                 "('../src/i18n/*.json', 'src/i18n')",
                 "('../src/TournamentDataProvider/*.txt', "
                 "'src/TournamentDataProvider')",
                 "('../docs/plugins/inputs/*', 'docs/plugins/inputs')",
                 "[('../assets/plugins.json', 'assets')]"):
        assert data in windows and data in spec, data
    # A console executable, no Windows-only options.
    assert "console=True" in spec
    assert ".ico" not in spec and "win_" not in spec


def _widget_modules():
    """The src modules that define a QWidget subclass, by AST: a class
    whose base is one of PySide6.QtWidgets' widget classes, or (closed
    over) a src class that is one. A base is matched by its last name
    (`QDialog`, `QtWidgets.QDialog`, a src widget class's)."""
    from PySide6 import QtWidgets
    widgets = {name for name in dir(QtWidgets)
               if isinstance(getattr(QtWidgets, name), type)
               and issubclass(getattr(QtWidgets, name), QtWidgets.QWidget)}
    classes = []
    for path in sorted((PROJECT_ROOT / "src").rglob("*.py")):
        parts = list(path.relative_to(PROJECT_ROOT).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases = {base.id if isinstance(base, ast.Name) else base.attr
                         for base in node.bases
                         if isinstance(base, (ast.Name, ast.Attribute))}
                classes.append((".".join(parts), node.name, bases))
    found = set()
    while True:
        more = {(module, name) for module, name, bases in classes
                if bases & widgets and (module, name) not in found}
        if not more:
            break
        found |= more
        widgets |= {name for _, name in more}
    modules = {module for module, _ in found}
    # The derivation finds what is known to be a widget's module.
    assert {"src.Autona", "src.AutonaWebPanelHost",
            "src.AutonaDesignerWindow"} <= modules, modules
    return modules


def _assemble_steps():
    """The calls and registrations of headless.Assemble, in source order."""
    tree = ast.parse((PROJECT_ROOT / "src" / "headless.py").read_text(
        encoding="utf-8"))
    function = next(node for node in tree.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == "Assemble")
    steps = []
    for statement in function.body:
        if isinstance(statement, ast.Assign):
            steps.append(ast.unparse(statement.targets[0]) + " =")
        elif (isinstance(statement, ast.Expr)
                and isinstance(statement.value, ast.Call)):
            steps.append(ast.unparse(statement.value.func) + "()")
    return steps


def test_the_registrations_come_before_anything_can_use_them():
    # The provider loads a tournament from UiMounted() (its game through the
    # selector), the scan's re-apply goes through the selector too, and the
    # web server takes requests once started: each registration must be in
    # place first. The game loader's (the selector, the loads, the mods-off,
    # the scan) are bootstrap_core()'s since ADR-005 S-final SF-6c
    # (tests/test_bootstrap_split.py; this shell made them here for its
    # HeadlessGames until then).
    steps = _assemble_steps()
    for registration in ("bootstrap_core()", "wire_tournament_data()"):
        for user in ("provider.UiMounted()", "GameLoader.instance.Start()",
                     "webserver.start()"):
            assert steps.index(registration) < steps.index(user), (
                registration, user, steps)
    assert steps.index("wire_web_server()") < steps.index("webserver.start()")
    # Nothing registered here: what Assemble assigns is its own.
    assert [step for step in steps if step.endswith(" =")] == [
        "provider =", "webserver =", "shell.webserver ="], steps


# ── stopping ─────────────────────────────────────────────────────────────

class _FakeMeta:
    """headless.QMetaObject, recording the queued quit."""
    calls = []

    @staticmethod
    def invokeMethod(target, name, connection):
        _FakeMeta.calls.append((target, name, connection))


def test_a_stop_request_quits_the_loop_queued_and_is_kept(monkeypatch):
    from qtpy.QtCore import Qt
    from src import headless
    monkeypatch.setattr(_FakeMeta, "calls", [])
    monkeypatch.setattr(headless, "QMetaObject", _FakeMeta)
    app = object()
    shell = headless.HeadlessShell(app)

    shell.RequestStop()

    # Queued (a direct quit() before the loop runs is dropped), and kept
    # for run() in case the loop is not running yet.
    assert _FakeMeta.calls == [
        (app, "quit", Qt.ConnectionType.QueuedConnection)]
    assert shell.stopRequested.is_set()


def _fake_run(monkeypatch, stop_while_assembling):
    from src import headless
    events = []
    monkeypatch.setattr(_FakeMeta, "calls", [])
    monkeypatch.setattr(headless, "QMetaObject", _FakeMeta)
    monkeypatch.setattr(headless, "_ConfigureLogging", lambda: None)
    monkeypatch.setattr(headless, "_InstallStopHandlers",
                        lambda shell: events.append("handlers"))

    def assemble(app, shell):
        events.append("assemble")
        if stop_while_assembling:
            shell.RequestStop()   # Ctrl+Break on a slow start
        return shell

    monkeypatch.setattr(headless, "Assemble", assemble)
    monkeypatch.setattr(headless.HeadlessShell, "Shutdown",
                        lambda self: events.append("shutdown"))

    class App:
        def exec(self):
            events.append("exec")
            return 7

    return headless.run(App()), events


def test_the_stop_handlers_come_before_the_assembly(monkeypatch):
    code, events = _fake_run(monkeypatch, stop_while_assembling=False)

    assert events == ["handlers", "assemble", "exec", "shutdown"]
    assert code == 7


def test_a_stop_asked_for_while_assembling_ends_without_a_loop(monkeypatch):
    code, events = _fake_run(monkeypatch, stop_while_assembling=True)

    # Through the same shutdown, once assembled: no loop is started.
    assert events == ["handlers", "assemble", "shutdown"]
    assert code == 0


class _FakeExecutor:
    """TaskExecutor.instance, recording its shutdown (the session's real
    one must stay usable for the tests after this one)."""

    def __init__(self, order, finished=True, raises=False):
        self.order = order
        self.finished = finished
        self.raises = raises

    def shutdown(self, timeout):
        self.order.append(("tasks", timeout))
        if self.raises:
            raise RuntimeError("probe")
        return self.finished


class _FakeMatchLog:
    """MatchLogService.instance, recording its close (the session's real
    one must keep following for the tests after this one)."""

    def __init__(self, order):
        self.order = order

    def Shutdown(self, timeout):
        self.order.append(("match log", timeout))
        return True


class _FakePluginPart:
    """PluginJobs.instance / PluginRunner.instance, recording their close
    (the session's real ones must stay open for the tests after this
    one)."""

    def __init__(self, order, name):
        self.order = order
        self.name = name

    def Shutdown(self, grace):
        self.order.append((self.name, grace))


def _record_the_flush(monkeypatch, order):
    from src.core.MatchLogService import MatchLogService
    from src.core.PluginJobs import PluginJobs
    from src.core.PluginRunner import PluginRunner
    from src.core.StateManager import StateManager
    from src.core.StatePersistence import StatePersistence
    monkeypatch.setattr(MatchLogService, "instance", _FakeMatchLog(order))
    monkeypatch.setattr(PluginJobs, "instance",
                        _FakePluginPart(order, "plugin runs"))
    monkeypatch.setattr(PluginRunner, "instance",
                        _FakePluginPart(order, "plugin runner"))
    monkeypatch.setattr(StateManager, "JoinExports", staticmethod(
        lambda timeout=None: order.append("out") or True))
    monkeypatch.setattr(StatePersistence, "Flush", staticmethod(
        lambda timeout=None: order.append("state.json") or True))


def test_the_shutdown_writes_first_and_removes_the_console_handler_last(
        monkeypatch):
    from src import headless
    from src.core.TaskExecutor import TaskExecutor
    order = []
    _record_the_flush(monkeypatch, order)
    monkeypatch.setattr(TaskExecutor, "instance", _FakeExecutor(order))

    class Server:
        def stop(self, timeout):
            order.append("server")

    shell = headless.HeadlessShell(app=None, webserver=Server())
    shell._removeConsoleHandler = (
        lambda: order.append(("handler removed", shell.stopped.is_set())))

    shell.Shutdown()

    # The background tasks after the server (no request can queue one any
    # more) and before the flush (ADR-005 S3f-1), with a short wait: a
    # console close leaves about five seconds in all. The match log after
    # both, which can still publish a change it records (ADR-006 A2). The
    # plugin runs after the server and before the tasks, their runner
    # last of them (ADR-009 E.2).
    assert order == ["server", ("plugin runs", 2.0), ("plugin runner", 0.0),
                     ("tasks", 1.0), ("match log", 1.0), "out",
                     "state.json", ("handler removed", False)]
    assert shell.stopped.is_set()
    assert shell._removeConsoleHandler is None


def test_a_shutdown_before_the_web_server_was_made_still_writes(monkeypatch):
    # An assembly that failed early, or a stop before the server exists.
    from src import headless
    from src.core.TaskExecutor import TaskExecutor
    order = []
    _record_the_flush(monkeypatch, order)
    monkeypatch.setattr(TaskExecutor, "instance", _FakeExecutor(order))

    shell = headless.HeadlessShell(app=None)
    shell.Shutdown()

    assert order == [("plugin runs", 2.0), ("plugin runner", 0.0),
                     ("tasks", 1.0), ("match log", 1.0), "out", "state.json"]
    assert shell.stopped.is_set()


@pytest.mark.parametrize("executor", [
    "none", "still running", "raises"])
def test_the_flush_runs_whatever_the_task_executor_does(monkeypatch, executor):
    # Not built (a bootstrap that failed before it), tasks that did not stop
    # in time, or an error: ./out and state.json are written all the same.
    from src import headless
    from src.core.TaskExecutor import TaskExecutor
    order = []
    _record_the_flush(monkeypatch, order)
    monkeypatch.setattr(TaskExecutor, "instance", {
        "none": None,
        "still running": _FakeExecutor(order, finished=False),
        "raises": _FakeExecutor(order, raises=True),
    }[executor])

    shell = headless.HeadlessShell(app=None)
    shell.Shutdown()

    assert order[-2:] == ["out", "state.json"]
    assert shell.stopped.is_set()


# ── the launch checks (main.py, before its single-instance gate) ─────────

@pytest.mark.parametrize("value", [
    "pytest-0123456789abcdef", "A", "a-b-C-9"])
def test_an_instance_tag_of_letters_digits_and_hyphens_is_used(value):
    from src import headless

    assert headless.instance_tag(
        {"AUTONA_INSTANCE_TAG": value}, frozen=False) == value


@pytest.mark.parametrize("value", [
    "two words", "a/b", "a\\b", "a.b", "a_b", "tag\n", "タグ", "a:b"])
def test_any_other_instance_tag_is_ignored_with_a_warning(value):
    from loguru import logger
    from src import headless
    messages = []
    sink = logger.add(lambda message: messages.append(str(message)),
                      level="WARNING")
    try:
        tag = headless.instance_tag(
            {"AUTONA_INSTANCE_TAG": value}, frozen=False)
    finally:
        logger.remove(sink)

    assert tag == ""
    assert any("AUTONA_INSTANCE_TAG ignored" in message
               for message in messages)


def test_no_instance_tag_is_none():
    from src import headless

    assert headless.instance_tag({}, frozen=False) == ""
    assert headless.instance_tag({"AUTONA_INSTANCE_TAG": ""},
                                 frozen=False) == ""


def test_autona_exe_never_reads_the_instance_tag():
    from src import headless

    class Unreadable(dict):
        def get(self, *args):
            raise AssertionError("read in a frozen build")

        def __getitem__(self, key):
            raise AssertionError("read in a frozen build")

    assert headless.instance_tag(
        Unreadable(AUTONA_INSTANCE_TAG="pytest-x"), frozen=True) == ""


def test_the_frozen_refusal_says_to_run_from_source():
    from src import headless
    shown = []

    headless.refuse_frozen_headless(
        message_box=lambda *args: shown.append(args))

    (owner, text, title, flags), = shown
    assert owner is None
    assert title == "Autona"
    assert "Autona.exe" in text
    assert "python main.py --headless" in text


_FROZEN_LAUNCH_SCRIPT = r'''
import ctypes
import os
import runpy
import sys

root = sys.argv[1]
main = os.path.join(root, "main.py")
sys.path.insert(0, root)

# The message box Autona.exe would show, answered here.
def message_box(owner, text, title, flags):
    sys.stdout.write("MESSAGE_BOX " + title + " | "
                     + text.replace("\n", " ") + "\n")
    sys.stdout.flush()
    return 1
ctypes.windll.user32.MessageBoxW = message_box

# The single-instance gate (main.py _acquire_single_instance) takes its mutex
# through ctypes.WinDLL: reaching it is the failure, and must not go on to
# start an app. Only that caller -- loguru's dependencies load kernel32 too.
real_windll = ctypes.WinDLL
def guarded(name, *args, **kwargs):
    if sys._getframe(1).f_code.co_name == "_acquire_single_instance":
        sys.stdout.write("GATE_REACHED\n")
        sys.stdout.flush()
        os._exit(3)
    return real_windll(name, *args, **kwargs)
ctypes.WinDLL = guarded

sys.frozen = True   # what PyInstaller sets in Autona.exe
sys.argv = [main, "--headless"]
runpy.run_path(main, run_name="__main__")
'''


@pytest.mark.skipif(sys.platform != "win32",
                    reason="the refusal is a Windows message box")
def test_autona_exe_refuses_headless_before_the_gate(tmp_path):
    env = dict(os.environ)
    env.update({
        # The frozen update gate looks for the helper's lock in %TEMP%.
        "TEMP": str(tmp_path), "TMP": str(tmp_path),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    env.pop("AUTONA_INSTANCE_TAG", None)

    result = subprocess.run(
        [sys.executable, "-B", "-c", _FROZEN_LAUNCH_SCRIPT,
         str(PROJECT_ROOT)],
        cwd=str(tmp_path), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60)

    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "GATE_REACHED" not in result.stdout
    assert ("MESSAGE_BOX Autona | Autona.exe does not run headless"
            in result.stdout), result.stdout
    assert "python main.py --headless" in result.stdout
    # Nothing else started: no log, no state, no output files.
    assert not (tmp_path / "logs").exists()
    assert not (tmp_path / "user_data").exists()
    assert not (tmp_path / "out").exists()


_FROZEN_ELSEWHERE_SCRIPT = r'''
import json
import os
import runpy
import sys

root, app_dir = sys.argv[1], sys.argv[2]
args = json.loads(sys.argv[3])
main = os.path.join(root, "main.py")
sys.path.insert(0, root)

# Everything main.py imports on the way to the headless shell, imported
# under the real platform first (PySide6 finds its libraries by it).
from PySide6.QtCore import QCoreApplication
from PySide6 import QtNetwork
from src import headless

# No real local server: its name is the installed app's.
class FakeLocalServer:
    @staticmethod
    def removeServer(name):
        pass

    def listen(self, name):
        return False
QtNetwork.QLocalServer = FakeLocalServer

# main.py must move to the unpacked folder before any src module is
# imported (AutonaDirHelper captures the working directory on import).
HELPER = "src.Helpers.AutonaDirHelper"
loaded_at_chdir = []
real_chdir = os.chdir

def spy_chdir(path):
    loaded_at_chdir.append(HELPER in sys.modules)
    real_chdir(path)
os.chdir = spy_chdir

def run(app):
    from src.Helpers import AutonaDirHelper
    sys.stdout.write("HEADLESS_RUN " + json.dumps({
        "cwd": os.getcwd(),
        "helper_dir": str(AutonaDirHelper.current_dir),
        "helper_loaded_at_chdir": loaded_at_chdir,
        "app_type": type(app).__name__,
        "desktop_modules": sorted(
            name for name in ("src.Autona", "src.autona_splash")
            if name in sys.modules),
    }) + "\n")
    sys.stdout.flush()
    return 0
headless.run = run

sys.frozen = True                                  # what PyInstaller sets
sys.executable = os.path.join(app_dir, "Autona")   # the unpacked build's
sys.platform = "darwin"
sys.argv = [main, *args]
runpy.run_path(main, run_name="__main__")
'''


@pytest.mark.parametrize("args", [[], ["--headless"]])
def test_the_frozen_build_outside_windows_always_runs_headless(
        tmp_path, args):
    # The macOS headless build (packaging/autona-macos-headless.spec):
    # started from a terminal in another directory, with or without
    # --headless, it runs the headless shell in the folder it was unpacked
    # in -- no refusal, no desktop.
    app_dir = tmp_path / "Autona-macos"
    app_dir.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    env = dict(os.environ)
    env.update({"PYTHONIOENCODING": "utf-8",
                "PYTHONDONTWRITEBYTECODE": "1"})
    env.pop("AUTONA_INSTANCE_TAG", None)

    result = subprocess.run(
        [sys.executable, "-B", "-c", _FROZEN_ELSEWHERE_SCRIPT,
         str(PROJECT_ROOT), str(app_dir), json.dumps(args)],
        cwd=str(elsewhere), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60)

    assert result.returncode == 0, (result.stdout, result.stderr)
    lines = [line for line in result.stdout.splitlines()
             if line.startswith("HEADLESS_RUN ")]
    assert len(lines) == 1, (result.stdout, result.stderr)
    run = json.loads(lines[0][len("HEADLESS_RUN "):])
    assert Path(run["cwd"]).resolve() == app_dir.resolve()
    # What the data paths are built from is the unpacked folder, and it was
    # captured after main.py moved there (no src import before the chdir).
    assert Path(run["helper_dir"]).resolve() == app_dir.resolve()
    assert run["helper_loaded_at_chdir"] == [False]
    assert run["app_type"] == "QCoreApplication"
    assert run["desktop_modules"] == []
    assert "does not run headless" not in result.stdout + result.stderr


def test_the_frozen_build_outside_windows_follows_a_symbolic_link(tmp_path):
    # Started through a symbolic link, the folder to move to is the link
    # target's (os.path.realpath), not the link's.
    app_dir = tmp_path / "Autona-macos"
    app_dir.mkdir()
    link_dir = tmp_path / "links"
    link_dir.mkdir()
    try:
        os.symlink(app_dir, link_dir / "Autona-macos")
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are not available")
    env = dict(os.environ)
    env.update({"PYTHONIOENCODING": "utf-8",
                "PYTHONDONTWRITEBYTECODE": "1"})
    env.pop("AUTONA_INSTANCE_TAG", None)

    result = subprocess.run(
        [sys.executable, "-B", "-c", _FROZEN_ELSEWHERE_SCRIPT,
         str(PROJECT_ROOT), str(link_dir / "Autona-macos"), "[]"],
        cwd=str(tmp_path), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60)

    assert result.returncode == 0, (result.stdout, result.stderr)
    lines = [line for line in result.stdout.splitlines()
             if line.startswith("HEADLESS_RUN ")]
    assert len(lines) == 1, (result.stdout, result.stderr)
    run = json.loads(lines[0][len("HEADLESS_RUN "):])
    assert Path(run["cwd"]).resolve() == app_dir.resolve()
