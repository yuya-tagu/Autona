"""The plugin listing (ADR-009 P5b, src/core/PluginListing.py).

The fetch is a stand-in callable: nothing here reaches GitHub. Pinned: which
rows are kept (the reservation of taguyan. to the official repositories),
the launch's order (the copy, else the shipped one, else none), a fetch that
parses replacing the copy and the rows and applying its blocked rows, a
failed one keeping what is in hand, the 60-second floor, one fetch at a
time, the launch's / the timer's fetch only when a plugin is installed, and
the timer's stop.
"""
import json
import os
import threading
from concurrent.futures import Future
from pathlib import Path

import pytest

from src.core import PluginListing as listing_module
from src.core.PluginListing import (
    BLOCKED_TEXT, LISTING_URL, ListingRow, ParseListed, ParseListingBytes,
    ParseRow, PluginListing, RowBlocked)
from src.core.PluginTypes import OFFICIAL_REPO_IDS, Badge, BlockEntry

ROOT = Path(__file__).resolve().parents[1]
OFFICIAL = next(iter(OFFICIAL_REPO_IDS))


def _plugin(pluginId="someone.tool", repoId=7, **over):
    row = {"kind": "plugin", "id": pluginId, "repo": "someone/tool",
           "repo_id": repoId, "author": "someone",
           "summary": {"ja": "要約", "en": "A tool"},
           "listed_at": "2026-11-01"}
    row.update(over)
    return row


def _listing(*rows, blocked=()):
    return {"listed": list(rows), "blocked": list(blocked)}


def _bytes(data):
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
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _make(tmp_path, *, fetch=None, bundled=None, copy=None,
          installed=False, executor=None, clock=None, interval=3600):
    copyPath = tmp_path / "user_data" / "plugins" / "_listing.json"
    if copy is not None:
        copyPath.parent.mkdir(parents=True, exist_ok=True)
        copyPath.write_bytes(copy)
    bundledPath = tmp_path / "assets" / "plugins.json"
    if bundled is not None:
        bundledPath.parent.mkdir(parents=True, exist_ok=True)
        bundledPath.write_bytes(bundled)
    applied = []
    made = PluginListing(
        str(copyPath), str(bundledPath), fetch=fetch,
        applyBlocklist=applied.append, hasInstalled=lambda: installed,
        executor=executor or SyncExecutor(),
        monotonic=clock or Clock(), interval=interval,
        sleep=lambda _secs: None)
    return made, applied, copyPath


# ── the rows ────────────────────────────────────────────────────────────

def test_a_fitting_plugin_row_is_kept():
    row = ParseRow(_plugin())
    assert row == ListingRow(kind="plugin", id="someone.tool",
                             repo="someone/tool", repo_id=7,
                             author="someone",
                             summary={"ja": "要約", "en": "A tool"},
                             listed_at="2026-11-01")
    template = ParseRow({"kind": "template", "id": "my-theme",
                         "repo": "me/theme", "author": "me",
                         "summary": "A theme", "listed_at": "2026-10-01"})
    assert template is not None and template.repo_id is None


@pytest.mark.parametrize("over", [
    {"kind": "worker"}, {"id": "NoDots"}, {"id": 3}, {"repo_id": None},
    {"repo_id": 0}, {"repo_id": True}, {"repo_id": "7"},
    {"repo": "someone"}, {"repo": "a/.."}, {"author": ""},
    {"author": "x" * 81}, {"summary": ""}, {"summary": {}},
    {"summary": {"ja": ""}}, {"summary": "x" * 501},
    {"listed_at": "2026/11/01"}, {"listed_at": None},
])
def test_a_row_that_does_not_fit_is_dropped(over):
    assert ParseRow(_plugin(**over)) is None


def test_a_reserved_id_needs_an_official_repository():
    assert ParseRow(_plugin("taguyan.fake", repoId=99)) is None
    assert ParseRow(_plugin("taguyan.real", repoId=OFFICIAL)) is not None
    # The official repository is 1472964788 (Autona-releases is not one).
    assert OFFICIAL_REPO_IDS == frozenset({1472964788})


def test_dropped_rows_are_counted_and_a_repeated_id_is_dropped():
    rows, dropped = ParseListed(_listing(
        _plugin(), _plugin(repoId=8), _plugin("taguyan.fake", repoId=99),
        "not a row", _plugin("other.tool", repoId=9)))
    assert [row.id for row in rows] == ["someone.tool", "other.tool"]
    assert rows[0].repo_id == 7
    assert dropped == 3
    assert ParseListed({"listed": "x"}) == ((), 0)
    assert ParseListed(None) == ((), 0)


def test_only_a_json_object_of_the_cap_is_a_listing():
    assert ParseListingBytes(b'\xef\xbb\xbf{"listed": [], "blocked": []}') \
        == {"listed": [], "blocked": []}
    # listed and blocked both lists, or it is not a listing.
    for content in (b'{"listed": []}', b'{"blocked": []}', b"{}",
                    b'{"listed": {}, "blocked": []}',
                    b'{"listed": [], "blocked": null}'):
        assert ParseListingBytes(content) is None, content
    assert ParseListingBytes(b"[]") is None
    assert ParseListingBytes(b"{") is None
    assert ParseListingBytes(None) is None
    assert ParseListingBytes(
        b" " * (listing_module.LISTING_MAX_BYTES + 1)) is None


def test_a_listed_plugin_is_blocked_by_what_is_known_before_its_download():
    row = ParseRow(_plugin())
    byRepo = BlockEntry(reason="r", since="", repo_id=7)
    byId = BlockEntry(reason="r", since="", id="someone.tool", versions="*")
    byVersion = BlockEntry(reason="r", since="", id="someone.tool",
                           versions="<1.2.0")
    bySha = BlockEntry(reason="r", since="", sha256="a" * 64)
    assert RowBlocked(row, (byRepo,)) is byRepo
    assert RowBlocked(row, (byId,)) is byId
    # A version / a zip is the install's to judge, once it is known.
    assert RowBlocked(row, (byVersion, bySha)) is None


def test_a_row_s_state_is_the_installed_one_s_else_the_row_s():
    from types import SimpleNamespace as NS

    row = ParseRow(_plugin())
    template = ParseRow({"kind": "template", "id": "my-theme",
                         "repo": "me/theme", "author": "me",
                         "summary": "A theme", "listed_at": "2026-10-01"})

    class Listing:
        def RowBlockedReason(self, row):
            return "row's"

    class Installs:
        def BlockedReason(self, pluginId, version):
            return f"installed {version}"

    def registry(badge, manifest=True):
        plugin = NS(badge=badge, report=NS(
            manifest=NS(version="1.2.0") if manifest else None))
        return NS(Get=lambda pluginId: plugin)

    listing, installs = Listing(), Installs()
    assert listing_module.ListingRowState(
        row, listing, registry(Badge.MANUAL), installs) == (
        "1.2.0", "installed 1.2.0")
    # The built-in: installed, blocked by the row.
    assert listing_module.ListingRowState(
        row, listing, registry(Badge.BUILTIN), installs) == ("1.2.0", "row's")
    # A dev folder's is not installed.
    assert listing_module.ListingRowState(
        row, listing, registry(Badge.DEV), installs) == (None, "row's")
    assert listing_module.ListingRowState(
        row, listing, registry(Badge.LISTED, manifest=False), installs) == (
        "", "installed ")
    assert listing_module.ListingRowState(
        row, listing, NS(Get=lambda pluginId: None), installs) == (
        None, "row's")
    assert listing_module.ListingRowState(template, listing) == (None, None)


def test_the_url_is_the_contract_s():
    contract = json.loads((ROOT / "docs" / "plugins" / "contract_1.json")
                          .read_text(encoding="utf-8"))
    assert LISTING_URL == contract["manifest_paths"]["listing_url"]


# ── the launch's local copies ───────────────────────────────────────────

def test_the_launch_reads_the_copy_before_the_shipped_one(tmp_path):
    blocked = {"id": "bad.tool", "reason": "unsafe", "since": "2026-11-01"}
    made, applied, _copy = _make(
        tmp_path, copy=_bytes(_listing(_plugin(), blocked=[blocked])),
        bundled=_bytes(_listing(_plugin("shipped.tool"))))
    assert made.LoadLocal() == "copy"
    snapshot = made.Snapshot()
    assert snapshot.source == "copy" and snapshot.failed is False
    assert snapshot.fetched_at is not None  # the copy's file time
    assert [row.id for row in snapshot.rows] == ["someone.tool"]
    assert [entry.id for entry in applied[-1]] == ["bad.tool"]
    assert made.Repo("someone.tool") == "someone/tool"
    assert made.ListedRepoId("someone.tool") == 7


def test_the_shipped_one_when_the_copy_is_missing_or_broken(tmp_path):
    made, applied, _copy = _make(
        tmp_path, copy=b"{broken",
        bundled=_bytes(_listing(_plugin("shipped.tool", repoId=5))))
    assert made.LoadLocal() == "bundled"
    snapshot = made.Snapshot()
    assert snapshot.fetched_at is None
    assert [row.id for row in snapshot.rows] == ["shipped.tool"]
    assert applied == [()]


def test_nothing_when_there_is_no_copy(tmp_path):
    made, applied, _copy = _make(tmp_path)
    assert made.LoadLocal() == "none"
    assert made.Snapshot().rows == ()
    assert applied == [()]
    assert made.Row("x") is None and made.Row(3) is None
    assert made.ListedRepoId("x") is None


def test_a_template_row_has_no_listed_repo_id(tmp_path):
    made, _applied, _copy = _make(tmp_path, bundled=_bytes(_listing(
        {"kind": "template", "id": "my-theme", "repo": "me/theme",
         "repo_id": 11, "author": "me", "summary": "A theme",
         "listed_at": "2026-10-01"})))
    made.LoadLocal()
    assert made.ListedRepoId("my-theme") is None
    assert made.Repo("my-theme") == "me/theme"


def test_a_row_s_block_reason(tmp_path):
    made, _applied, _copy = _make(tmp_path, bundled=_bytes(_listing(
        _plugin(), _plugin("other.tool", repoId=9),
        blocked=[{"repo_id": 7, "reason": {"en": "Unsafe"}, "since": ""},
                 {"id": "other.tool"}])))
    made.LoadLocal()
    assert made.RowBlockedReason(made.Row("someone.tool")) == {"en": "Unsafe"}
    # A row without a reason has the default words.
    assert made.RowBlockedReason(made.Row("other.tool")) == dict(BLOCKED_TEXT)


# ── fetching ────────────────────────────────────────────────────────────

def test_a_fetch_replaces_the_copy_and_the_rows(tmp_path):
    fetched = _bytes(_listing(_plugin("new.tool", repoId=3),
                              blocked=[{"repo_id": 3}]))
    made, applied, copyPath = _make(
        tmp_path, fetch=lambda: fetched,
        bundled=_bytes(_listing(_plugin())))
    made.LoadLocal()
    snapshot = made.Refresh()
    assert snapshot.source == "network" and snapshot.failed is False
    assert snapshot.fetched_at is not None
    assert [row.id for row in snapshot.rows] == ["new.tool"]
    assert copyPath.read_bytes() == fetched
    assert not os.path.exists(str(copyPath) + ".tmp")
    assert [entry.repo_id for entry in applied[-1]] == [3]


def test_a_failed_fetch_keeps_what_is_in_hand(tmp_path):
    def fetch():
        raise OSError("offline")

    made, applied, copyPath = _make(
        tmp_path, fetch=fetch, bundled=_bytes(_listing(_plugin())))
    made.LoadLocal()
    snapshot = made.Refresh()
    assert snapshot.failed is True and snapshot.source == "bundled"
    assert [row.id for row in snapshot.rows] == ["someone.tool"]
    assert not copyPath.exists()
    assert len(applied) == 1  # the launch's only


def test_a_fetch_that_is_not_a_listing_is_a_failure(tmp_path):
    made, _applied, copyPath = _make(tmp_path, fetch=lambda: b"<html>")
    made.LoadLocal()
    assert made.Refresh().failed is True
    assert not copyPath.exists()


@pytest.mark.parametrize("fetched", [
    b"{}", b'{"listed": []}', b'{"listed": [], "blocked": {}}'])
def test_a_reshaped_fetch_keeps_the_copy_and_the_blocklist(tmp_path,
                                                           fetched):
    copy = _bytes(_listing(_plugin(), blocked=[{"repo_id": 5}]))
    made, applied, copyPath = _make(tmp_path, fetch=lambda: fetched,
                                    copy=copy)
    made.LoadLocal()
    snapshot = made.Refresh()
    assert snapshot.failed is True and snapshot.source == "copy"
    assert [row.id for row in snapshot.rows] == ["someone.tool"]
    assert copyPath.read_bytes() == copy
    # Applied once, at launch: an empty blocklist never replaced it.
    assert len(applied) == 1 and applied[0][0].repo_id == 5


def test_the_launch_removes_a_crashed_write_s_leftover(tmp_path):
    made, _applied, copyPath = _make(tmp_path, copy=_bytes(_listing()))
    leftover = tmp_path / "user_data" / "plugins" / "_listing.json.tmp"
    leftover.write_bytes(b"half")
    made.LoadLocal()
    assert not leftover.exists() and copyPath.exists()


def test_a_submit_that_fails_does_not_hold_the_floor(tmp_path):
    class Refusing(SyncExecutor):
        def submit(self, fn, *, task_name):
            if not self.submitted:
                self.submitted.append(task_name)
                raise RuntimeError("full")
            return super().submit(fn, task_name=task_name)

    executor = Refusing()
    made, _applied, _copy = _make(
        tmp_path, fetch=lambda: _bytes(_listing(_plugin())),
        executor=executor)
    assert made.Refresh().source == "none"
    # Not tried: the next ask, at once, fetches.
    assert made.Refresh().source == "network"
    assert len(executor.submitted) == 2


def test_a_copy_not_written_still_puts_the_fetch_in_place(tmp_path,
                                                         monkeypatch):
    made, _applied, _copy = _make(
        tmp_path, fetch=lambda: _bytes(_listing(_plugin())))

    def refuse(_content):
        raise OSError("disk full")

    monkeypatch.setattr(made, "_WriteCopy", refuse)
    snapshot = made.Refresh()
    assert snapshot.source == "network"
    assert [row.id for row in snapshot.rows] == ["someone.tool"]


def test_a_fetch_within_the_floor_answers_what_is_in_hand(tmp_path):
    calls = []
    clock = Clock()

    def fetch():
        calls.append(clock.now)
        return _bytes(_listing(_plugin()))

    made, _applied, _copy = _make(tmp_path, fetch=fetch, clock=clock)
    made.Refresh()
    clock.now += listing_module.REFRESH_FLOOR_SECS - 1
    made.Refresh()
    assert len(calls) == 1
    clock.now += 1
    made.Refresh()
    assert len(calls) == 2


def test_one_fetch_at_a_time(tmp_path):
    executor = SyncExecutor(hold=True)
    made, _applied, _copy = _make(
        tmp_path, fetch=lambda: _bytes(_listing(_plugin())),
        executor=executor)
    first = made._Begin()
    assert made._Begin() is first
    assert executor.submitted == ["plugin listing"]
    executor.release()
    assert made.Snapshot().source == "network"


def test_no_fetch_once_autona_is_ending(tmp_path):
    executor = SyncExecutor()
    executor.stopping.set()
    made, _applied, _copy = _make(
        tmp_path, fetch=lambda: _bytes(_listing(_plugin())),
        executor=executor)
    assert made.Refresh().source == "none"
    assert executor.submitted == []


# ── the launch's fetch and the timer ────────────────────────────────────

def test_the_launch_fetches_only_when_a_plugin_is_installed(tmp_path):
    executor = SyncExecutor()
    made, _applied, _copy = _make(
        tmp_path, fetch=lambda: _bytes(_listing(_plugin())),
        executor=executor)
    made.Start()
    try:
        assert executor.submitted == []
    finally:
        made.Shutdown(1.0)
    executor = SyncExecutor()
    made, _applied, _copy = _make(
        tmp_path / "2", fetch=lambda: _bytes(_listing(_plugin())),
        executor=executor, installed=True)
    made.Start()
    try:
        assert executor.submitted == ["plugin listing"]
        assert made.Snapshot().source == "network"
    finally:
        made.Shutdown(1.0)


def test_the_timer_asks_again_and_stops(tmp_path):
    executor = SyncExecutor()
    clock = Clock()
    ticked = threading.Event()
    state = {"installed": False, "asked": 0}

    def hasInstalled():
        state["asked"] += 1
        clock.now += listing_module.REFRESH_FLOOR_SECS
        if state["asked"] >= 2:
            ticked.set()
        return state["installed"]

    made = PluginListing(
        str(tmp_path / "_listing.json"), None,
        fetch=lambda: _bytes(_listing(_plugin())),
        hasInstalled=hasInstalled, executor=executor, monotonic=clock,
        interval=0.01, sleep=lambda _secs: None)
    made.Start()
    made.Start()  # once
    try:
        assert ticked.wait(5.0)
    finally:
        made.Shutdown(1.0)
    assert not made._thread.is_alive()
    assert made._thread.name == "AutonaPluginListing" and made._thread.daemon
    assert executor.submitted == []


def test_the_installs_unreadable_is_no_fetch(tmp_path):
    executor = SyncExecutor()

    def broken():
        raise OSError("x")

    made = PluginListing(str(tmp_path / "_listing.json"), None,
                         fetch=lambda: b"{}", hasInstalled=broken,
                         executor=executor)
    made._Due()
    assert executor.submitted == []


def test_making_one_reads_and_starts_nothing(tmp_path):
    before = {t.name for t in threading.enumerate()}
    made, applied, copyPath = _make(tmp_path, fetch=lambda: 1 / 0)
    assert applied == [] and not copyPath.parent.exists()
    assert {t.name for t in threading.enumerate()} == before
    assert made.Snapshot().source == "none"
