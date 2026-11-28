"""The plugin update check (ADR-009 P6, appendix C.4; wiring I7).

What is checked
---------------
Each installed plugin whose install.json source is ``github``
(``GithubInstalls``: the registry's installed rows -- not the built-in, not
a dev folder -- with their record): its repository's
``releases/latest/download/autona-plugin.json`` (``latest(name)``:
GitHubNetwork.LatestDescriptor, no API), read through ParseDescriptor /
CheckDescriptor. A descriptor whose ``id`` is the plugin's and whose
version is above the installed one (install.json's) is an update. Nothing
is installed here (C.4: never automatically); the page's button starts an
install of it (PluginInstalls.StartUpdate).

When (C.4)
----------
Only when asked (``Check``): the page asks when it opens (not forced) and
on its button (forced). Not forced, nothing is read within
UPDATE_CHECK_MIN_INTERVAL_SECONDS (6 hours) of the last check -- across
launches: its time is kept in the file. Forced or not, never twice within
UPDATE_CHECK_FLOOR_SECONDS (60 s) of the last try, never two at a time (a
second asker waits for the one going), never once Autona is ending. Every
check is a TaskExecutor job (ADR-009 E.1); ``Check`` waits for it up to
CHECK_WAIT_SECS on its caller's thread (a request's) and answers what is in
hand after (``checking`` when it is still going).

A check whose every read failed for the network (offline) keeps the last
check's time and its updates: the next page open tries again (the floor
holds it to once a minute). A plugin whose read failed for the network
keeps its last update row. Each plugin's failure is kept by its code
(FAILURE_CODES; never a URL or a value); ``no_source`` (install.json names
no repository) is kept in the file and the log but not answered as failed.
A forced check refused by the floor answers ``throttled``. The rows of a
plugin forgotten while a check reads, or no longer installed when it ends,
are not put back.

What is kept
------------
``user_data/plugins/_updates.json`` (UTF-8, written whole through a
fsynced ``.tmp``, replaced): ``{"checked_at": ISO 8601 | null, "updates":
{id: latest version}, "failed": {id: code}}``. Read at the first use (a
``.tmp`` a crashed write left removed first). An install, an update or a
removal of a plugin forgets its rows (``Forget``: PluginInstalls'
``changed``). What is answered is filtered against the installs now: a row
of a plugin no longer installed from GitHub, or whose installed version
caught up, is not answered (and is dropped at the next check).

Headless: its routes are SHELL (403), so nothing asks; nothing here runs on
its own (no timer, no thread).

Lock: one leaf (the rows, the time, the check going); the file's writes
are serialised by a second lock taken before it, never under it. Nothing
-- ``installed``, ``latest``, the file -- is called under the leaf. Logs:
counts and outcomes, never a path, a URL or a value (E.3).

Nothing is made, read or written on import (pitfalls #1); no Qt.
"""

import dataclasses
import json
import os
import threading
import time
from concurrent.futures import CancelledError, TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Iterable, Mapping, Optional, Tuple

from loguru import logger

from . import ZipSafety
from .PluginInstaller import (NETWORK_FAILED, CheckDescriptor,
                              ParseDescriptor, VersionTuple)
from .PluginRegistry import GITHUB_REPO
from .PluginTypes import (UPDATE_CHECK_FLOOR_SECONDS,
                          UPDATE_CHECK_MIN_INTERVAL_SECONDS, Badge,
                          InstallSourceKind, ZipProblem)

UPDATES_FILE = "_updates.json"
# How long Check waits for the job (each read times out sooner: the
# network's (connect, read) timeouts).
CHECK_WAIT_SECS = 30.0
UPDATES_MAX_BYTES = 1024 * 1024
DESCRIPTOR_INVALID = ZipProblem.DESCRIPTOR_INVALID.value
ID_MISMATCH = ZipProblem.ID_MISMATCH.value
# install.json names no repository to read (a github source without its
# name).
NO_SOURCE = "no_source"
FAILURE_CODES = (NETWORK_FAILED, DESCRIPTOR_INVALID, ID_MISMATCH, NO_SOURCE)
_INSTALLED_BADGES = (Badge.LISTED, Badge.MANUAL)


@dataclass(frozen=True)
class InstalledPlugin:
    """An installed plugin from GitHub: its id, install.json's version and
    its repository's ``owner/name`` (None when the record has none)."""
    id: str
    version: str
    name: Optional[str]


@dataclass(frozen=True)
class UpdateRow:
    """An update: the installed version and the latest release's."""
    id: str
    version: str
    latest: str


@dataclass(frozen=True)
class UpdatesSnapshot:
    """``checked_at`` (ISO 8601 with offset, or None: never checked),
    ``checking`` (a check is going), the updates and the ids whose last
    read failed -- both of plugins installed from GitHub now --, and
    ``throttled`` (a forced check not read: within the floor)."""
    checked_at: Optional[str]
    checking: bool
    updates: Tuple[UpdateRow, ...]
    failed: Tuple[str, ...]
    throttled: bool = False


# ── pure parts ──────────────────────────────────────────────────────────

def _RepoName(name: Any) -> bool:
    return (isinstance(name, str) and bool(GITHUB_REPO.fullmatch(name))
            and name.split("/", 1)[1] not in (".", ".."))


def GithubInstalls(entries: Iterable[Any],
                   readRecord: Callable[[str], Any]
                   ) -> Tuple[InstalledPlugin, ...]:
    """The installed plugins from GitHub: of ``entries`` (the registry's
    ListEntry rows) the installed ones (LISTED / MANUAL badge) whose
    ``readRecord(id)`` (PluginInstaller.ReadInstallRecord) says source
    github."""
    out = []
    for entry in entries:
        if entry.badge not in _INSTALLED_BADGES:
            continue
        record = readRecord(entry.id)
        if record is None \
                or record.source.kind != InstallSourceKind.GITHUB.value:
            continue
        out.append(InstalledPlugin(id=entry.id, version=record.version,
                                   name=record.source.name))
    return tuple(out)


def ReadDescriptor(plugin: InstalledPlugin, content: Any
                   ) -> Tuple[Optional[str], Optional[str]]:
    """(the latest version when it is above the installed one, else None;
    the failure's code or None) of a plugin's release descriptor bytes.
    Pure."""
    descriptor = ParseDescriptor(content)
    if descriptor is None or CheckDescriptor(descriptor):
        return None, DESCRIPTOR_INVALID
    if descriptor["id"] != plugin.id:
        return None, ID_MISMATCH
    latest, installed = (VersionTuple(descriptor["version"]),
                         VersionTuple(plugin.version))
    if installed is None or latest > installed:
        return descriptor["version"], None
    return None, None


def _Newer(latest: Any, version: Any) -> bool:
    left, right = VersionTuple(latest), VersionTuple(version)
    return left is not None and (right is None or left > right)


# ── the check ───────────────────────────────────────────────────────────

class PluginUpdates:
    """``path``: user_data/plugins/_updates.json. ``installed()``: the
    installed plugins from GitHub now (GithubInstalls). ``latest(name)``:
    a repository's latest release descriptor's bytes (None: never read).
    ``executor``: a TaskExecutor (``submit``, ``stopping``);
    TaskExecutor.instance at use when None. ``clock`` / ``monotonic`` /
    ``sleep``: time.time / time.monotonic / time.sleep."""

    # The one bootstrap_core() makes (ADR-009 E.1); None until then.
    instance = None

    def __init__(self, path: str, *,
                 installed: Callable[[], Iterable[InstalledPlugin]]
                 = lambda: (),
                 latest: Optional[Callable[[str], bytes]] = None,
                 executor=None,
                 clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self._path = path
        self._installed = installed
        self._latest = latest
        self._executor = executor
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._lock = threading.Lock()
        self._fileLock = threading.Lock()
        self._loaded = False
        self._checkedAt: Optional[float] = None
        # id -> the latest version (above the installed one when read).
        self._updates: dict = {}
        # id -> a FAILURE_CODES code.
        self._failed: dict = {}
        self._lastTry: Optional[float] = None
        self._going = None
        self._submitting = False
        # Ids forgotten while the check going reads (its rows of them are
        # not put back).
        self._forgotten: set = set()

    # ── shared ─────────────────────────────────────────────────────────

    def _Executor(self):
        if self._executor is not None:
            return self._executor
        from .TaskExecutor import TaskExecutor
        return TaskExecutor.instance

    def _Stopping(self) -> bool:
        executor = self._Executor()
        return executor is None or executor.stopping.is_set()

    @staticmethod
    def _Iso(when: float) -> str:
        return datetime.fromtimestamp(when).astimezone().isoformat(
            timespec="seconds")

    @staticmethod
    def _Time(text: Any) -> Optional[float]:
        if not isinstance(text, str):
            return None
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return None
        return parsed.timestamp()

    # ── the file ───────────────────────────────────────────────────────

    def _Read(self) -> Tuple[Optional[float], dict, dict]:
        try:
            os.remove(self._path + ".tmp")
        except FileNotFoundError:
            pass
        except OSError as error:
            logger.warning(f"Plugin updates: a leftover could not be removed "
                           f"({type(error).__name__})")
        try:
            with open(self._path, "rb") as file:
                content = file.read(UPDATES_MAX_BYTES + 1)
        except FileNotFoundError:
            return None, {}, {}
        except OSError as error:
            logger.warning(f"Plugin updates: the file could not be read "
                           f"({type(error).__name__})")
            return None, {}, {}
        try:
            data = json.loads(content.decode("utf-8-sig")) \
                if len(content) <= UPDATES_MAX_BYTES else None
        except ValueError:
            data = None
        if not isinstance(data, dict):
            logger.warning("Plugin updates: the file is not readable; "
                           "skipped")
            return None, {}, {}
        updates = data.get("updates")
        failed = data.get("failed")
        updates = {key: value for key, value in updates.items()
                   if isinstance(key, str) and VersionTuple(value)} \
            if isinstance(updates, Mapping) else {}
        failed = {key: value for key, value in failed.items()
                  if isinstance(key, str) and value in FAILURE_CODES} \
            if isinstance(failed, Mapping) else {}
        return self._Time(data.get("checked_at")), updates, failed

    def _EnsureLoaded(self) -> None:
        with self._lock:
            if self._loaded:
                return
        checkedAt, updates, failed = self._Read()
        with self._lock:
            if self._loaded:
                return
            self._checkedAt = checkedAt
            self._updates = updates
            self._failed = failed
            self._loaded = True

    def _Save(self) -> None:
        """_updates.json as it is in memory now (the writes serialised, the
        newest wins). A failed write is logged: what is in memory stays."""
        with self._fileLock:
            with self._lock:
                data = {"checked_at": self._Iso(self._checkedAt)
                        if self._checkedAt is not None else None,
                        "updates": dict(sorted(self._updates.items())),
                        "failed": dict(sorted(self._failed.items()))}
            content = json.dumps(data, ensure_ascii=False,
                                 indent=2).encode("utf-8")
            temporary = self._path + ".tmp"
            try:
                folder = os.path.dirname(self._path)
                if folder:
                    os.makedirs(folder, exist_ok=True)
                with open(temporary, "wb") as file:
                    file.write(content)
                    file.flush()
                    os.fsync(file.fileno())
                ZipSafety.Replace(temporary, self._path, sleep=self._sleep)
            except OSError as error:
                logger.warning(f"Plugin updates: the file was not written "
                               f"({type(error).__name__})")
                try:
                    os.remove(temporary)
                except OSError:
                    pass

    # ── reading ────────────────────────────────────────────────────────

    def _Now(self) -> Tuple[InstalledPlugin, ...]:
        try:
            return tuple(self._installed())
        except Exception as error:
            logger.warning(f"Plugin updates: the installs could not be read "
                           f"({type(error).__name__})")
            return ()

    def Snapshot(self) -> UpdatesSnapshot:
        """What is in hand, filtered against the installs now."""
        self._EnsureLoaded()
        plugins = {plugin.id: plugin for plugin in self._Now()}
        with self._lock:
            checkedAt = self._checkedAt
            updates = dict(self._updates)
            failed = dict(self._failed)
            checking = self._submitting or (
                self._going is not None and not self._going.done())
        rows = tuple(UpdateRow(id=pluginId, version=plugins[pluginId].version,
                               latest=latest)
                     for pluginId, latest in sorted(updates.items())
                     if pluginId in plugins
                     and _Newer(latest, plugins[pluginId].version))
        return UpdatesSnapshot(
            checked_at=self._Iso(checkedAt) if checkedAt is not None
            else None,
            checking=checking, updates=rows,
            failed=tuple(sorted(pluginId for pluginId, code in failed.items()
                                if pluginId in plugins
                                and code != NO_SOURCE)))

    def Latest(self, pluginId: Any) -> Optional[str]:
        """The latest version of an update of that plugin, or None (no
        update known, or not installed from GitHub now)."""
        if not isinstance(pluginId, str):
            return None
        for row in self.Snapshot().updates:
            if row.id == pluginId:
                return row.latest
        return None

    def Forget(self, pluginId: Any) -> None:
        """An install, an update or a removal of the plugin: its rows
        dropped (and the file written when there were any)."""
        if not isinstance(pluginId, str):
            return
        self._EnsureLoaded()
        with self._lock:
            self._forgotten.add(pluginId)
            had = self._updates.pop(pluginId, None) is not None
            had = self._failed.pop(pluginId, None) is not None or had
        if had:
            self._Save()

    # ── checking ───────────────────────────────────────────────────────

    def _Begin(self, force: bool):
        """(the check going (a Future), a new one submitted, or None -- not
        due: within the floor or, not forced, the interval; no network;
        ending --, whether a forced check was refused by the floor). Never
        under the lock."""
        if self._latest is None or self._Stopping():
            return None, False
        self._EnsureLoaded()
        with self._lock:
            if self._going is not None and not self._going.done():
                return self._going, False
            now = self._monotonic()
            if self._submitting:
                return None, False
            if self._lastTry is not None \
                    and now - self._lastTry < UPDATE_CHECK_FLOOR_SECONDS:
                return None, force
            if not force and self._checkedAt is not None:
                age = self._clock() - self._checkedAt
                # A time ahead of the clock (it was set back) is due.
                if 0 <= age < UPDATE_CHECK_MIN_INTERVAL_SECONDS:
                    return None, False
            previous, self._lastTry = self._lastTry, now
            self._submitting = True
        future = None
        try:
            future = self._Executor().submit(self._Run,
                                             task_name="plugin updates")
        except Exception as error:
            logger.warning(f"Plugin updates: the check could not be started "
                           f"({type(error).__name__})")
        finally:
            with self._lock:
                self._submitting = False
                if future is None:
                    # Not tried: the floor does not hold the next asker.
                    self._lastTry = previous
                else:
                    self._going = future
        return future, False

    def _Run(self) -> None:
        """The job: each installed plugin from GitHub read, the results put
        in place and written."""
        with self._lock:
            self._forgotten = set()
        plugins = self._Now()
        updates, failed = {}, {}
        tried = read = 0
        for plugin in plugins:
            if self._Stopping():
                logger.info("Plugin updates: the check stopped (ending)")
                return
            if not _RepoName(plugin.name):
                failed[plugin.id] = NO_SOURCE
                continue
            tried += 1
            try:
                content = self._latest(plugin.name)
            except Exception as error:
                failed[plugin.id] = NETWORK_FAILED
                logger.info(f"Plugin updates: {plugin.id}: the release could "
                            f"not be read ({type(error).__name__})")
                continue
            read += 1
            latest, code = ReadDescriptor(plugin, content)
            if code is not None:
                failed[plugin.id] = code
            elif latest is not None:
                updates[plugin.id] = latest
        if self._Stopping():
            logger.info("Plugin updates: the check stopped (ending)")
            return
        offline = tried > 0 and read == 0
        # What is installed now (a removal / an install while it read).
        now = {plugin.id for plugin in self._Now()}
        with self._lock:
            for pluginId, code in failed.items():
                # Not read this time: its last row stands.
                if code == NETWORK_FAILED and pluginId in self._updates:
                    updates[pluginId] = self._updates[pluginId]
            gone = self._forgotten
            updates = {key: value for key, value in updates.items()
                       if key in now and key not in gone}
            failed = {key: value for key, value in failed.items()
                      if key in now and key not in gone}
            if not offline:
                self._updates = updates
                self._checkedAt = self._clock()
            self._failed = failed
        logger.info(f"Plugin updates: {len(plugins)} checked, "
                    f"{len(updates)} update(s), {len(failed)} failed"
                    + (" (offline: the last check kept)" if offline else ""))
        self._Save()

    def Check(self, force: bool = False) -> UpdatesSnapshot:
        """Check now when due (``force``: the 6 hours not waited; the floor
        still holds), waiting up to CHECK_WAIT_SECS; what is in hand
        after."""
        future, throttled = self._Begin(bool(force))
        if future is not None:
            try:
                future.result(timeout=CHECK_WAIT_SECS)
            except (CancelledError, FutureTimeout):
                pass
            except Exception as error:
                logger.warning(f"Plugin updates: the check broke "
                               f"({type(error).__name__})")
        snapshot = self.Snapshot()
        return dataclasses.replace(snapshot, throttled=True) \
            if throttled else snapshot
