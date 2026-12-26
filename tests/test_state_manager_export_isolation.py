"""The state export thread must only ever walk private data.

SaveState() diffs the *live* state and then hands what changed to a
background thread that writes ./out. The diff used to hold references straight
into StateManager.state, so the export thread was walking dicts the GUI thread
was still writing to, and died with "dictionary changed size during iteration"
partway through the batch.

That failure is close to invisible in production. The dying thread's
traceback does land in the log (the frozen build routes stderr to
./logs/tsh-error.log as ERROR), but nothing surfaces it to the GUI and no
caller reacts to it: what the operator sees is a handful of ./out files that
quietly never got written -- an OBS overlay stuck on the previous score. It
was found the first time the widget harness ran.

The fix reads values out of the snapshot instead, by path, and what the
export is handed (StateDiff.Paths) holds nothing but paths. These tests pin
both.
"""
import os
import shutil
import threading
from pathlib import Path

import pytest

from src.core import StateDiff
from src.core.StateManager import StateManager as SM

_ORIGINAL_CWD = os.getcwd()


def _diff(old, live):
    """What SaveState hands the export for a write of `probe`."""
    return StateDiff.Paths(StateDiff.Compare(old, live, [("probe",)]))


@pytest.fixture(scope="module")
def _workDir(tmp_path_factory):
    """A throwaway ./out root, cleaned up by pytest.

    Module-scoped via tmp_path_factory rather than tempfile.mkdtemp() at
    import time: mkdtemp leaves its directory behind on every run, and these
    tests had accumulated a pile of them in %TEMP%.
    """
    directory = tmp_path_factory.mktemp("autona_export")
    (directory / "out").mkdir()
    return directory


@pytest.fixture(autouse=True)
def _in_work_dir(_workDir):
    # ExportText writes ./out relative to the process CWD.
    os.chdir(_workDir)
    yield
    os.chdir(_ORIGINAL_CWD)


@pytest.fixture
def exported(_workDir):
    """Path to a file the export should have written."""
    def _exported(*parts):
        return Path(_workDir, "out", *parts)
    return _exported


def test_changed_values_are_read_from_the_snapshot(exported):
    """The snapshot wins over the diff, because only it is private.

    Pre-fix this wrote "live" -- the value the diff was still pointing at.
    Now the diff has no value to point with.
    """
    old = {"probe": {"leaf": "old"}}
    # What the GUI thread has moved on to. The export thread must not read
    # this object at all.
    live = {"probe": {"leaf": "live"}}
    diff = _diff(old, live)
    # The private copy SaveState hands over, taken under the lock.
    snapshot = {"probe": {"leaf": "snapshot"}}

    SM.ExportText(old, diff, snapshot)

    assert exported("probe", "leaf.txt").read_text(encoding="utf-8") == "snapshot"


def test_added_keys_are_read_from_the_snapshot(exported):
    """Characterization, not a regression: the added-keys branch already read
    the snapshot. Pinned so the shared lookup keeps behaving that way."""
    old = {"probe": {}}
    live = {"probe": {"added": "live"}}
    diff = _diff(old, live)
    snapshot = {"probe": {"added": "snapshot"}}

    SM.ExportText(old, diff, snapshot)

    assert exported("probe", "added.txt").read_text(encoding="utf-8") == "snapshot"


@pytest.mark.parametrize("old, new", [
    ([], [1]), ([1], [1, 2]), ([1, 2], [1]), ([1, 2], [2, 1]), ([1], []),
    ([{"a": 1}], [{"a": 1, "b": 2}]), ([{"a": 1, "b": 2}], [{"a": 1}])])
def test_a_list_that_changed_is_written_whole(exported, old, new):
    """One file for the list (score.N.game_winners), not one per item: what
    changed in it is told item by item."""
    SM.CreateFilesDict("probe/items", old)
    diff = _diff({"probe": {"items": old}}, {"probe": {"items": new}})

    SM.ExportText({"probe": {"items": old}}, diff, {"probe": {"items": new}})

    assert exported("probe", "items.txt").read_text(
        encoding="utf-8") == str(new)
    assert not exported("probe", "items").exists()


def test_a_subtree_mutated_during_the_walk_cannot_break_the_export(exported):
    """The original crash, made deterministic.

    `live` mutates itself the moment anything iterates it -- exactly what a
    concurrent GUI-thread write looked like to the export thread. Reading
    values from the snapshot means the export never touches it.
    """
    class _ConcurrentlyWritten(dict):
        def items(self):
            # Stand-in for another thread writing a new player key mid-walk.
            dict.__setitem__(self, f"racy{len(self)}", "x")
            return dict.items(self)

    old = {"probe": {"team": {"a": "1"}}}
    live = {"probe": {"team": _ConcurrentlyWritten({"a": "2"})}}
    diff = _diff(old, live)
    snapshot = {"probe": {"team": {"a": "2"}}}

    SM.ExportText(old, diff, snapshot)

    assert exported("probe", "team", "a.txt").read_text(encoding="utf-8") == "2"


def test_a_folder_is_made_once_and_again_after_it_is_deleted(
        exported, monkeypatch):
    """Making a folder that is there costs as much as writing a small file,
    and a row has many leaves to a folder. Whether it is there is asked each
    time: the operator can empty ./out while the app runs."""
    made = []
    makedirs = os.makedirs
    monkeypatch.setattr(os, "makedirs", lambda path, *args, **kwargs: (
        made.append(path), makedirs(path, *args, **kwargs))[1])
    slot = {"name": "Alpha", "team": "T", "mains": {"1": "Fox", "2": "Falco"}}

    SM.CreateFilesDict("folders/slot", slot)
    assert made == ["./out/folders", "./out/folders/slot",
                    "./out/folders/slot/mains"]
    SM.CreateFilesDict("folders/slot", {**slot, "name": "Bravo"})
    assert len(made) == 3
    assert exported("folders", "slot", "name.txt").read_text() == "Bravo"

    shutil.rmtree(exported("folders"))
    SM.CreateFilesDict("folders/slot/mains/1", "Wolf")
    assert exported("folders", "slot", "mains", "1.txt").read_text() == "Wolf"


def test_a_full_save_cycle_never_kills_the_export_thread():
    """End to end: keep writing while saves run, and watch for a dead thread.

    A net rather than a proof -- whether the export thread is still running
    when the next write lands depends on timing, so this does not reproduce
    the bug on demand the way the two tests above do. It is kept because it
    is the shape the crash was first seen in, and because threading.excepthook
    is the only place that failure ever surfaced: the exception never reached
    the GUI thread, which is why it went unnoticed for so long.

    Since the export moved to a single long-lived writer, an export failure
    is caught and logged so the writer survives it -- the same exception now
    arrives as an ERROR record rather than through the hook. Both are
    watched: the hook still catches anything that escapes the writer.
    """
    from loguru import logger

    failures = []
    previousHook = threading.excepthook
    threading.excepthook = lambda args: failures.append(args)
    logged = []
    sink = logger.add(logged.append, level="ERROR")

    try:
        for i in range(25):
            with SM.SaveBlock():
                for player in range(1, 6):
                    SM.Set(f"exportprobe.team.1.player.{player}",
                           {"name": f"P{player}-{i}", "score": i})
            # Interleave more writes into the same subtree while the export
            # thread started by the block above is still running.
            for player in range(1, 6):
                SM.Set(f"exportprobe.team.1.player.{player}.extra", i)

    finally:
        SM.Unset("exportprobe")
        # Join last: Unset triggers one more save cycle, and a straggler
        # thread writing after pytest has torn down its capture streams turns
        # into unrelated noise in the run.
        if SM._export_thread is not None:
            SM._export_thread.join()
        threading.excepthook = previousHook
        logger.remove(sink)

    assert failures == [], (
        "the export thread died: "
        + "; ".join(f"{f.exc_type.__name__}: {f.exc_value}" for f in failures))
    assert logged == [], (
        "the export failed: " + "; ".join(str(m) for m in logged))
