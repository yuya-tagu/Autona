"""The plugin update check (ADR-009 P6, appendix C.4; wiring I7):
src/core/PluginUpdates.py.

The release descriptor's read is a stand-in callable: nothing here reaches
GitHub. Pinned: which installs are checked (installed from GitHub only),
what is an update (the same id, a higher version), the 6 hours (kept across
launches in _updates.json), the force and its 60-second floor, one check at
a time, a failure kept per plugin by its code, an offline check keeping the
last one, the file written whole and read back, and the rows forgotten on
an install / update / removal or once the installed version caught up.
"""

import json
import threading
from concurrent.futures import Future

import pytest

from src.core.PluginTypes import (UPDATE_CHECK_FLOOR_SECONDS,
                                  UPDATE_CHECK_MIN_INTERVAL_SECONDS, Badge,
                                  InstallRecord, InstallSource, ListEntry,
                                  PluginState)
from src.core.PluginUpdates import (CHECK_WAIT_SECS, DESCRIPTOR_INVALID,
                                    ID_MISMATCH, NO_SOURCE, InstalledPlugin,
                                    PluginUpdates, ReadDescriptor,
                                    GithubInstalls, UpdateRow)

PLUGIN = "someone.tool"
OTHER = "else.tool"
SHA = "a" * 64


def _descriptor(pluginId=PLUGIN, version="1.2.0", **over):
    data = {"autona_plugin": 1, "id": pluginId, "version": version,
            "tag": f"v{version}", "protocol": [1], "min_autona": "2.6.0",
            "zip": {"name": f"{pluginId}-{version}.zip", "size": 10,
                    "sha256": SHA}}
    data.update(over)
    return json.dumps(data).encode("utf-8")


class SyncExecutor:
    """TaskExecutor: runs a job at once (or holds it, ``hold``)."""

    def __init__(self, hold=False):
        self.stopping = threading.Event()
        self.hold = hold
        self.submitted = []
        self.held = []

    def submit(self, fn, *, task_name):
        self.submitted.append(task_name)
        future = Future()
        if self.hold:
            self.held.append((fn, future))
            return future
        try:
            future.set_result(fn())
        except Exception as error:
            future.set_exception(error)
        return future

    def release(self):
        for fn, future in self.held:
            future.set_result(fn())
        self.held = []


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class Env:
    def __init__(self, tmp_path, executor=None):
        self.path = tmp_path / "user_data" / "plugins" / "_updates.json"
        self.installed = [InstalledPlugin(PLUGIN, "1.0.0", "someone/tool"),
                          InstalledPlugin(OTHER, "2.0.0", "else/tool")]
        # repository name -> bytes or an exception to raise
        self.releases = {"someone/tool": _descriptor(),
                         "else/tool": _descriptor(OTHER, "2.0.0")}
        self.reads = []
        self.clock = Clock()
        self.monotonic = Clock(500.0)
        self.executor = executor or SyncExecutor()
        self.updates = self.Make()

    def latest(self, name):
        self.reads.append(name)
        answer = self.releases[name]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def Make(self):
        return PluginUpdates(str(self.path),
                             installed=lambda: list(self.installed),
                             latest=self.latest, executor=self.executor,
                             clock=self.clock, monotonic=self.monotonic,
                             sleep=lambda _secs: None)

    def Pass(self, seconds):
        self.clock.now += seconds
        self.monotonic.now += seconds


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


# ── the pure parts ──────────────────────────────────────────────────────

def test_only_the_plugins_installed_from_github_are_checked():
    def entry(pluginId, badge):
        return ListEntry(id=pluginId, name=pluginId, author="a",
                         version="9.9.9", state=PluginState.READY,
                         badge=badge, size_bytes=0, has_icon=False)

    records = {
        "a.listed": InstallRecord(InstallSource("github", 7, "o/a"),
                                  "1.0.0", SHA, "d"),
        "b.manual": InstallRecord(InstallSource("manual"), "1.0.0", SHA,
                                  "d"),
        "c.matched": InstallRecord(InstallSource("github", 8, "o/c"),
                                   "0.1.0", SHA, "d"),
        "me.dev": InstallRecord(InstallSource("github", 9, "o/d"),
                                "1.0.0", SHA, "d"),
    }
    entries = [entry("a.listed", Badge.LISTED), entry("b.manual",
                                                      Badge.MANUAL),
               entry("c.matched", Badge.MANUAL), entry("me.dev", Badge.DEV),
               entry("taguyan.vodsplit", Badge.BUILTIN),
               entry("d.norecord", Badge.MANUAL)]
    # The version is install.json's (what the installer compares), not
    # the list's.
    assert GithubInstalls(entries, records.get) == (
        InstalledPlugin("a.listed", "1.0.0", "o/a"),
        InstalledPlugin("c.matched", "0.1.0", "o/c"))


@pytest.mark.parametrize("content,expected", [
    (_descriptor(version="1.2.0"), ("1.2.0", None)),
    (_descriptor(version="1.0.0"), (None, None)),
    (_descriptor(version="0.9.9"), (None, None)),
    (_descriptor(version="1.0.10"), ("1.0.10", None)),
    (_descriptor(OTHER, "9.0.0"), (None, ID_MISMATCH)),
    (_descriptor(version="1.2"), (None, DESCRIPTOR_INVALID)),
    (_descriptor(tag="v1/../x"), (None, DESCRIPTOR_INVALID)),
    (b"<html>not found</html>", (None, DESCRIPTOR_INVALID)),
    (b"[]", (None, DESCRIPTOR_INVALID)),
])
def test_an_update_is_the_same_id_at_a_higher_version(content, expected):
    plugin = InstalledPlugin(PLUGIN, "1.0.0", "someone/tool")
    assert ReadDescriptor(plugin, content) == expected


# ── checking ────────────────────────────────────────────────────────────

def test_a_check_finds_the_updates_and_keeps_them(env):
    snapshot = env.updates.Check()
    assert env.reads == ["someone/tool", "else/tool"]
    assert env.executor.submitted == ["plugin updates"]
    assert snapshot.updates == (UpdateRow(PLUGIN, "1.0.0", "1.2.0"),)
    assert snapshot.failed == () and snapshot.checking is False
    assert snapshot.checked_at is not None
    data = json.loads(env.path.read_text(encoding="utf-8"))
    assert data == {"checked_at": snapshot.checked_at,
                    "updates": {PLUGIN: "1.2.0"}, "failed": {}}
    assert env.updates.Latest(PLUGIN) == "1.2.0"
    assert env.updates.Latest(OTHER) is None
    assert not env.path.with_name("_updates.json.tmp").exists()


def test_nothing_is_read_within_six_hours_unless_forced(env):
    env.updates.Check()
    env.Pass(UPDATE_CHECK_MIN_INTERVAL_SECONDS - 1)
    env.updates.Check()
    assert len(env.reads) == 2
    # Forced: read now.
    env.updates.Check(force=True)
    assert len(env.reads) == 4
    env.Pass(UPDATE_CHECK_MIN_INTERVAL_SECONDS)
    env.updates.Check()
    assert len(env.reads) == 6


def test_a_forced_check_is_still_one_a_minute(env):
    assert env.updates.Check(force=True).throttled is False
    env.Pass(UPDATE_CHECK_FLOOR_SECONDS - 1)
    env.releases["someone/tool"] = _descriptor(version="1.3.0")
    snapshot = env.updates.Check(force=True)
    # Not read: what is in hand, and said so.
    assert len(env.reads) == 2
    assert snapshot.updates[0].latest == "1.2.0"
    assert snapshot.throttled is True
    # Not forced, the floor is not news (the 6 hours hold it anyway).
    assert env.updates.Check().throttled is False
    env.Pass(1)
    snapshot = env.updates.Check(force=True)
    assert snapshot.updates[0].latest == "1.3.0"
    assert snapshot.throttled is False
    assert len(env.reads) == 4


def test_a_plugin_not_read_this_time_keeps_its_update(env):
    env.updates.Check()
    env.Pass(UPDATE_CHECK_MIN_INTERVAL_SECONDS)
    env.releases["someone/tool"] = OSError("reset")
    env.releases["else/tool"] = _descriptor(OTHER, "2.1.0")
    snapshot = env.updates.Check()
    assert snapshot.updates == (UpdateRow(OTHER, "2.0.0", "2.1.0"),
                                UpdateRow(PLUGIN, "1.0.0", "1.2.0"))
    assert snapshot.failed == (PLUGIN,)


def test_a_plugin_forgotten_or_removed_while_it_reads_is_not_put_back(
        env):
    def read(name):
        if name == "someone/tool":
            # Updated while the check reads: its rows are forgotten.
            env.updates.Forget(PLUGIN)
            raise OSError("reset")
        # Removed while the check reads.
        env.installed.pop()
        return _descriptor(OTHER, "9.0.0")

    env.updates._latest = read
    snapshot = env.updates.Check()
    assert snapshot.updates == () and snapshot.failed == ()
    data = json.loads(env.path.read_text(encoding="utf-8"))
    assert data["updates"] == {} and data["failed"] == {}


def test_the_six_hours_are_kept_across_launches(env):
    env.updates.Check()
    env.Pass(60 * 60)
    # A new launch: the monotonic floor is gone, the time is the file's.
    again = env.Make()
    snapshot = again.Check()
    assert len(env.reads) == 2
    assert snapshot.updates == (UpdateRow(PLUGIN, "1.0.0", "1.2.0"),)
    assert again.Latest(PLUGIN) == "1.2.0"
    env.Pass(UPDATE_CHECK_MIN_INTERVAL_SECONDS)
    again.Check()
    assert len(env.reads) == 4


def test_a_time_ahead_of_the_clock_is_due(env):
    env.updates.Check()
    env.clock.now -= 24 * 60 * 60  # the clock was set back
    env.monotonic.now += 120
    env.updates.Check()
    assert len(env.reads) == 4


def test_a_check_going_is_waited_for_not_doubled(tmp_path):
    env = Env(tmp_path, executor=SyncExecutor(hold=True))
    future, throttled = env.updates._Begin(False)
    assert throttled is False
    assert env.updates.Snapshot().checking is True
    # A second asker gets the same check.
    assert env.updates._Begin(True) == (future, False)
    assert env.executor.submitted == ["plugin updates"]
    env.executor.release()
    assert env.updates.Snapshot().checking is False
    assert env.updates.Latest(PLUGIN) == "1.2.0"


def test_a_check_that_outlasts_the_wait_answers_checking(tmp_path,
                                                         monkeypatch):
    env = Env(tmp_path, executor=SyncExecutor(hold=True))
    waited = []

    def result(self, timeout=None):
        waited.append(timeout)
        from concurrent.futures import TimeoutError as FutureTimeout
        raise FutureTimeout()

    monkeypatch.setattr(Future, "result", result)
    snapshot = env.updates.Check(force=True)
    assert waited == [CHECK_WAIT_SECS]
    assert snapshot.checking is True and snapshot.checked_at is None


def test_each_failure_is_kept_by_its_plugin(env):
    env.installed.append(InstalledPlugin("no.name", "1.0.0", None))
    env.installed.append(InstalledPlugin("bad.desc", "1.0.0", "o/bad"))
    env.releases["else/tool"] = OSError("connection reset")
    env.releases["o/bad"] = _descriptor("not.this", "9.9.9")
    snapshot = env.updates.Check()
    assert snapshot.updates == (UpdateRow(PLUGIN, "1.0.0", "1.2.0"),)
    # install.json naming no repository is the file's and the log's only.
    assert snapshot.failed == ("bad.desc", OTHER)
    data = json.loads(env.path.read_text(encoding="utf-8"))
    assert data["failed"] == {"bad.desc": ID_MISMATCH,
                              OTHER: "network_failed", "no.name": NO_SOURCE}
    # Never a URL or a repository name in the file.
    assert "else/tool" not in env.path.read_text(encoding="utf-8")


def test_an_offline_check_keeps_the_last_one(env):
    first = env.updates.Check()
    env.Pass(UPDATE_CHECK_MIN_INTERVAL_SECONDS)
    for name in env.releases:
        env.releases[name] = OSError("offline")
    snapshot = env.updates.Check()
    assert snapshot.checked_at == first.checked_at
    assert snapshot.updates == first.updates
    assert snapshot.failed == (OTHER, PLUGIN)
    # Still due: the next open tries again once the floor passed.
    env.Pass(UPDATE_CHECK_FLOOR_SECONDS)
    env.updates.Check()
    assert len(env.reads) == 6


def test_with_nothing_from_github_a_check_reads_nothing(env):
    env.installed.clear()
    snapshot = env.updates.Check()
    assert env.reads == [] and snapshot.updates == ()
    assert snapshot.checked_at is not None


def test_nothing_is_checked_while_ending_or_without_a_network(env,
                                                              tmp_path):
    env.executor.stopping.set()
    assert env.updates.Check(force=True).checked_at is None
    assert env.executor.submitted == []
    bare = PluginUpdates(str(tmp_path / "u.json"), executor=SyncExecutor())
    assert bare.Check(force=True).checked_at is None


def test_a_check_cut_by_the_ending_keeps_nothing(env):
    def stopAfter(name):
        env.executor.stopping.set()
        return _descriptor()

    env.updates._latest = stopAfter
    env.updates.Check()
    assert not env.path.exists()
    assert env.updates.Snapshot().checked_at is None


# ── what is answered ───────────────────────────────────────────────────

def test_an_update_caught_up_or_gone_is_not_answered(env):
    env.updates.Check()
    # Updated (by hand, by the installs): the installed version caught up.
    env.installed[0] = InstalledPlugin(PLUGIN, "1.2.0", "someone/tool")
    assert env.updates.Snapshot().updates == ()
    env.installed[0] = InstalledPlugin(PLUGIN, "1.0.0", "someone/tool")
    assert env.updates.Latest(PLUGIN) == "1.2.0"
    # Removed, or reinstalled from a manual zip: not from GitHub now.
    env.installed.pop(0)
    assert env.updates.Latest(PLUGIN) is None


def test_an_install_update_or_removal_forgets_its_rows(env):
    env.releases["else/tool"] = OSError("reset")
    env.updates.Check()
    env.updates.Forget(PLUGIN)
    env.updates.Forget(OTHER)
    snapshot = env.updates.Snapshot()
    assert snapshot.updates == () and snapshot.failed == ()
    data = json.loads(env.path.read_text(encoding="utf-8"))
    assert data["updates"] == {} and data["failed"] == {}
    # The check's time stays: a forget is not a check.
    assert data["checked_at"] == snapshot.checked_at is not None
    # Read back by a new launch.
    assert env.Make().Snapshot().updates == ()


def test_a_forget_of_nothing_writes_nothing(env):
    env.updates.Forget(PLUGIN)
    env.updates.Forget(None)
    assert not env.path.exists()


@pytest.mark.parametrize("content", [
    b"not json", b"[]", json.dumps({"checked_at": "nope",
                                    "updates": {PLUGIN: "x"},
                                    "failed": {OTHER: "whatever"}}).encode(),
])
def test_a_damaged_file_reads_as_never_checked(env, content):
    env.path.parent.mkdir(parents=True)
    env.path.write_bytes(content)
    snapshot = env.updates.Snapshot()
    assert snapshot.checked_at is None and snapshot.updates == ()
    assert snapshot.failed == ()
    # So the next open checks.
    env.updates.Check()
    assert len(env.reads) == 2


def test_a_leftover_temporary_file_is_removed_at_the_first_use(env):
    env.path.parent.mkdir(parents=True)
    leftover = env.path.with_name("_updates.json.tmp")
    leftover.write_bytes(b"{")
    env.updates.Snapshot()
    assert not leftover.exists()


def test_making_it_touches_no_file(tmp_path):
    PluginUpdates(str(tmp_path / "user_data" / "plugins" / "_updates.json"),
                  latest=lambda name: b"")
    assert list(tmp_path.iterdir()) == []
