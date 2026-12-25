"""StateManager.KeepUnpublished: a subtree no output ever has.

The boards a next match is prepared on (AutonaActions.NEXT_BOARDS) live in
the state beside the boards shown. Not a hold: nothing under them is ever
pending, and nothing commits it.

SaveState exports relative to the CWD, so every test runs in a throwaway
directory.
"""
import os

import orjson
import pytest

import src.core.StateManager as module
from src.core.StateManager import StateManager as SM
from src.core.StatePersistence import StatePersistence

_ORIGINAL_CWD = os.getcwd()

ROOT = "unpub"
KEPT = f"{ROOT}.11"
SHOWN = f"{ROOT}.1"


def _joinExport():
    if SM._export_thread is not None:
        SM._export_thread.join()


@pytest.fixture(scope="module")
def workDir(tmp_path_factory):
    directory = tmp_path_factory.mktemp("autona_unpublished")
    (directory / "out").mkdir()
    (directory / "user_data").mkdir()
    return directory


@pytest.fixture(autouse=True)
def _kept(workDir):
    os.chdir(workDir)
    SM.Initialize()
    _joinExport()
    SM.KeepUnpublished(KEPT)
    try:
        SM.Set(f"{SHOWN}.name", "shown")
        yield
    finally:
        with SM.lock:
            SM.heldPrefixes.discard(SHOWN)
            SM.heldKeys.pop(SHOWN, None)
        SM.Unset(ROOT)
        with SM.lock:
            SM.unpublished.pop(KEPT, None)
        _joinExport()
        os.chdir(_ORIGINAL_CWD)


@pytest.fixture
def told():
    """What the state layer told: ("delta", rows) / ("big",) / ("held",
    prefix) / ("dirty", prefix, value)."""
    events = []
    observers = SM.observers
    subs = [
        (observers.state_updated,
         lambda payload: events.append(("delta", str(payload["delta"])))),
        (observers.state_big_change, lambda: events.append(("big",))),
        (observers.held_state_updated,
         lambda prefix: events.append(("held", prefix))),
        (observers.held_dirty_changed,
         lambda prefix, dirty: events.append(("dirty", prefix, dirty)))]
    for channel, callback in subs:
        channel.subscribe(callback)
    yield events
    for channel, callback in subs:
        channel.unsubscribe(callback)


def _published(full):
    return list(full["state"][ROOT])


def test_a_write_is_live_and_told_and_nothing_else(told):
    revision = SM.revision
    SM.Set(f"{KEPT}.name", "secret")

    assert SM.Get(f"{KEPT}.name") == "secret"
    assert told == [("held", KEPT)]
    assert SM.revision == revision
    assert SM.changedKeys == [] and SM.heldKeys.get(KEPT) is None
    assert SM.HasPendingChanges(KEPT) is False
    assert KEPT not in SM.heldPrefixes


def test_a_block_of_writes_is_told_once(told):
    with SM.SaveBlock():
        SM.Set(f"{KEPT}.name", "secret")
        SM.Set(f"{KEPT}.score", 3)
        SM.Unset(f"{KEPT}.score")
        assert told == []
    assert told == [("held", KEPT)]


def test_no_full_state_has_it():
    SM.Set(f"{KEPT}.name", "secret")
    for full in (SM.GetFullState(), SM.GetFullState(include_pending=True)):
        assert "secret" not in str(full)
        assert _published(full) == ["1"]
    # The live state still does: the view is a copy.
    assert SM.Get(f"{KEPT}.name") == "secret"


def test_the_committed_value_is_the_default():
    SM.Set(f"{KEPT}.name", "secret")
    missing = object()
    assert SM.GetCommitted(f"{KEPT}.name", missing) is missing
    assert SM.GetCommitted(KEPT, missing) is missing
    assert SM.GetCommitted(ROOT) == {"1": {"name": "shown"}}


def test_no_file_has_it(workDir):
    SM.Set(f"{KEPT}.name", "secret")
    SM.Set(f"{SHOWN}.name", "published after it")
    _joinExport()
    assert StatePersistence.Flush(30)

    exported = (workDir / "out" / "program_state.json").read_bytes()
    assert b"published after it" in exported and b"secret" not in exported
    assert not (workDir / "out" / ROOT / "11").exists()
    store = StatePersistence.Path()
    assert store is not None
    with open(store, "rb") as file:
        saved = file.read()
    assert orjson.loads(saved)
    assert b"published after it" in saved and b"secret" not in saved


def test_a_write_of_the_whole_parent_leaks_nothing(told):
    SM.Set(ROOT, {"1": {"name": "again"}, "11": {"name": "secret"}})
    assert SM.Get(f"{KEPT}.name") == "secret"
    assert "secret" not in str(told) and "again" in str(told)

    del told[:]
    SM.Unset(ROOT)
    assert SM.Get(KEPT) is None
    assert "secret" not in str(told)


def test_beside_a_held_board_neither_reaches_the_other(told):
    SM.HoldSubtree(SHOWN)
    SM.Set(f"{SHOWN}.name", "an edit")
    SM.Set(f"{KEPT}.name", "secret")
    # A publish with the held board masked: the clone's own path.
    SM.Set(f"{ROOT}.other", "published")
    assert "secret" not in str(told) and "an edit" not in str(told)

    del told[:]
    SM.CommitHeld(KEPT)
    assert told == [] and SM.HasPendingChanges(SHOWN)
    SM.CommitHeld(SHOWN)
    assert "an edit" in str(told) and "secret" not in str(told)
    assert SM.Get(f"{KEPT}.name") == "secret"


def test_a_prefix_is_matched_whole(told):
    SM.Set(f"{ROOT}.111", "published")
    assert [event[0] for event in told] == ["delta"]


@pytest.mark.parametrize("held", [False, True])
def test_a_publish_clones_no_more_for_it(monkeypatch, held):
    if held:
        SM.HoldSubtree(SHOWN)
        SM.Set(f"{SHOWN}.name", "an edit")

    def clones():
        real, calls = module.deep_clone, []
        with monkeypatch.context() as patched:
            patched.setattr(module, "deep_clone",
                            lambda value: calls.append(1) or real(value))
            SM.Set(f"{ROOT}.other", SM.Get(f"{ROOT}.other", 0) + 1)
        return len(calls)

    without = clones()
    SM.Set(f"{KEPT}.name", "secret")
    assert clones() == without
