"""The plugin listing -- plugins.json's ``listed`` and ``blocked`` rows --
fetched, kept and read (ADR-009 D7, appendix C.2 / C.5; wiring I6).

Where it comes from
-------------------
``LISTING_URL`` (Autona-releases' default branch on
``raw.githubusercontent.com``), fetched through ``fetch()`` (GitHubNetwork's
``GetBytes``, at most LISTING_MAX_BYTES). A fetch that answers a JSON
object whose ``listed`` and ``blocked`` are both lists is the listing
(anything else is a failed fetch): written to
``user_data/plugins/_listing.json``
(through a fsynced ``.tmp``, replaced), its rows put in place of the ones
in memory and its blocked rows handed to ``applyBlocklist``
(PluginInstalls.SetBlocklist). A fetch that fails keeps what is in memory:
what the launch read (``LoadLocal``) -- the previous copy, else the copy
shipped with Autona (BUNDLED_LISTING: the release's CI takes it), else none.
``Snapshot`` says which (``source``: network / copy / bundled / none), when
(``fetched_at``: the fetch's time, the copy's modification time, none for
the bundled one) and whether the last fetch failed.

A listed row (C.2) is kept when it fits: ``kind`` plugin / template / tool;
a plugin's ``id`` a plugin id, its ``repo_id`` a positive integer; another
kind's id LISTING_ID_PATTERN (its repo_id, when there, a positive
integer); every row's ``repo`` ``owner/name``, ``author`` a name,
``summary`` a text (a string or a locale map), ``listed_at`` a date
(YYYY-MM-DD). A ``taguyan.`` plugin row whose repo_id is not one of
OFFICIAL_REPO_IDS is dropped (the reservation, D7), and so is a row whose
id came before. What is dropped is counted in the log, never shown.

When it is fetched (C.5)
------------------------
- At launch (``Start``, the desktop's): once, in the background, when an
  installed (not built-in, not dev) plugin is there; then every
  REFRESH_INTERVAL_SECS (6 hours: a tournament day's launch is long) on a
  small timer thread, which asks again whether one is installed. The timer
  ends with ``Shutdown`` or the task executor's ``stopping``.
- When the page reads the listing with ``refresh`` (``Refresh``).
- Never twice within REFRESH_FLOOR_SECS of the last try (both answer what
  is in hand), never two at a time (a second asker waits for the one
  going), never once Autona is ending.

Every fetch is a TaskExecutor job (ADR-009 E.1); ``Refresh`` waits for it
up to FETCH_WAIT_SECS on its caller's thread (a request's: never a lane's).

Headless: no ``Start`` (the headless shell starts no plugin -- its plugin
routes are SHELL, 403, and it runs no hook --, so it has nothing for the
blocklist to stop and no page to show the listing to): it reads the local
copies at launch and never goes to the network.

Lock: one, a leaf (rows, source, times, the fetch going); nothing is
called under it -- ``fetch``, the file writes, ``applyBlocklist`` and
``hasInstalled`` run outside it. Logs: counts and outcomes, never a path, a
URL with a query or a value (E.3).

Nothing is made, read or written on import (pitfalls #1); no Qt.
"""

import json
import os
import re
import threading
import time
from concurrent.futures import CancelledError, TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence, \
    Tuple

from loguru import logger

from . import ZipSafety
from .PluginInstaller import ParseBlocklist
from .PluginInstalls import LISTING_MAX_BYTES
from .PluginRegistry import GITHUB_REPO
from .PluginTypes import (AUTHOR_MAX_LENGTH, DESCRIPTION_MAX_LENGTH,
                          OFFICIAL_REPO_IDS, PLUGIN_ID_PATTERN,
                          RESERVED_ID_PREFIX, Badge, BlockEntry, Text)

LISTING_URL = ("https://raw.githubusercontent.com/yuya-tagu/Autona-releases/"
               "main/plugins.json")
REFRESH_INTERVAL_SECS = 6 * 60 * 60
REFRESH_FLOOR_SECS = 60
# How long Refresh waits for the fetch (its requests time out sooner: the
# network's (connect, read) timeouts).
FETCH_WAIT_SECS = 30.0
LISTING_KINDS = ("plugin", "template", "tool")
KIND_PLUGIN = "plugin"
# A template's / tool's row id (PluginLinks.LINK_ID_PATTERN's shape).
LISTING_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
SOURCE_NETWORK = "network"
SOURCE_COPY = "copy"
SOURCE_BUNDLED = "bundled"
SOURCE_NONE = "none"
# A blocked row without a reason (PluginInstalls' words for one).
BLOCKED_TEXT = {"ja": "遮断されています。", "en": "Blocked."}

_PLUGIN_ID = re.compile(PLUGIN_ID_PATTERN)
_ROW_ID = re.compile(LISTING_ID_PATTERN)
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_LOCALE = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")


@dataclass(frozen=True)
class ListingRow:
    """A listed row (C.2). ``repo_id`` None for a template / tool row
    without one."""
    kind: str
    id: str
    repo: str
    repo_id: Optional[int]
    author: str
    summary: Text
    listed_at: str


@dataclass(frozen=True)
class ListingSnapshot:
    """What is in hand: ``source`` (SOURCE_*), ``fetched_at`` (ISO 8601 with
    offset, or None), ``failed`` (the last fetch failed), the rows."""
    source: str
    fetched_at: Optional[str]
    failed: bool
    rows: Tuple[ListingRow, ...]


# ── pure parts ──────────────────────────────────────────────────────────

def _Int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _IsText(value: Any) -> bool:
    def good(text):
        return isinstance(text, str) and 0 < len(text) <= \
            DESCRIPTION_MAX_LENGTH
    if isinstance(value, str):
        return good(value)
    if isinstance(value, dict):
        return bool(value) and all(
            isinstance(key, str) and _LOCALE.fullmatch(key) and good(text)
            for key, text in value.items())
    return False


def _Repo(repo: Any) -> bool:
    return (isinstance(repo, str) and bool(GITHUB_REPO.fullmatch(repo))
            and repo.split("/", 1)[1] not in (".", ".."))


def ParseRow(row: Any, officialRepoIds: Iterable[int] = OFFICIAL_REPO_IDS
             ) -> Optional[ListingRow]:
    """A listed row as ListingRow, or None when it does not fit (the module
    docstring). Pure."""
    if not isinstance(row, Mapping):
        return None
    kind, rowId = row.get("kind"), row.get("id")
    repo, repoId = row.get("repo"), row.get("repo_id")
    author, summary, listedAt = (row.get("author"), row.get("summary"),
                                 row.get("listed_at"))
    if kind not in LISTING_KINDS or not isinstance(rowId, str):
        return None
    if kind == KIND_PLUGIN:
        if not _PLUGIN_ID.fullmatch(rowId) or not (_Int(repoId)
                                                   and repoId > 0):
            return None
        if rowId.startswith(RESERVED_ID_PREFIX) \
                and repoId not in frozenset(officialRepoIds):
            return None
    else:
        if not _ROW_ID.fullmatch(rowId):
            return None
        if repoId is not None and not (_Int(repoId) and repoId > 0):
            return None
    if not _Repo(repo) or not (isinstance(author, str) and author.strip()
                               and len(author) <= AUTHOR_MAX_LENGTH) \
            or not _IsText(summary) \
            or not (isinstance(listedAt, str) and _DATE.fullmatch(listedAt)):
        return None
    return ListingRow(kind=kind, id=rowId, repo=repo, repo_id=repoId,
                      author=author, summary=summary
                      if isinstance(summary, str) else dict(summary),
                      listed_at=listedAt)


def ParseListed(listing: Any,
                officialRepoIds: Iterable[int] = OFFICIAL_REPO_IDS
                ) -> Tuple[Tuple[ListingRow, ...], int]:
    """(the rows kept, how many were dropped) of plugins.json's ``listed``.
    A row whose id an earlier kept row has is dropped. Pure."""
    rows = listing.get("listed") if isinstance(listing, Mapping) else None
    if not isinstance(rows, list):
        return (), 0
    kept, seen, dropped = [], set(), 0
    for raw in rows:
        row = ParseRow(raw, officialRepoIds)
        if row is None or row.id in seen:
            dropped += 1
            continue
        seen.add(row.id)
        kept.append(row)
    return tuple(kept), dropped


def ParseListingBytes(content: Any) -> Optional[Mapping[str, Any]]:
    """plugins.json's object (UTF-8, a BOM accepted, at most
    LISTING_MAX_BYTES) whose ``listed`` and ``blocked`` are both lists, or
    None. Anything else (an error page, a truncated or reshaped file) is
    not a listing: a fetch of it fails, keeping the copy and the blocklist
    in hand."""
    if not isinstance(content, (bytes, bytearray)) \
            or len(content) > LISTING_MAX_BYTES:
        return None
    try:
        data = json.loads(bytes(content).decode("utf-8-sig"))
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("listed"), list) \
            or not isinstance(data.get("blocked"), list):
        return None
    return data


def RowBlocked(row: ListingRow, blocklist: Sequence[BlockEntry]
               ) -> Optional[BlockEntry]:
    """The blocked row a listed plugin that is not installed matches, by
    what is known before it is downloaded: its repo_id, or its id with
    ``versions`` ``*`` (a row naming versions is the install's to judge,
    once the version is known; a SHA-256 likewise). Pure."""
    if row.kind != KIND_PLUGIN:
        return None
    for entry in blocklist:
        if entry.repo_id is not None and entry.repo_id == row.repo_id:
            return entry
        if entry.id is not None and entry.id == row.id and (
                entry.versions is None or entry.versions.strip() == "*"):
            return entry
    return None


def ListingRowState(row: ListingRow, listing, registry=None, installs=None
                    ) -> Tuple[Optional[str], Optional[Text]]:
    """(the installed version or None, the block or None) of a listed row:
    installed is a plugin of the row's id in ``registry`` (PluginRegistry's
    ``Get``; the built-in included, a dev folder's not; its version "" when
    its manifest is unread); the block is the installed one's
    (``installs.BlockedReason`` by its version and install.json) for an
    installed non-built-in, else the row's own (``listing.RowBlockedReason``).
    One rule for the listing route's row and openPluginLink's refusal."""
    version, blocked = None, None
    if row.kind != KIND_PLUGIN:
        return None, None
    plugin = registry.Get(row.id) if registry is not None else None
    if plugin is not None and plugin.badge != Badge.DEV:
        manifest = plugin.report.manifest
        version = manifest.version if manifest is not None else ""
    if version is not None and plugin.badge != Badge.BUILTIN \
            and installs is not None:
        blocked = installs.BlockedReason(row.id, version)
    else:
        blocked = listing.RowBlockedReason(row)
    return version, blocked or None


# ── the listing ─────────────────────────────────────────────────────────

class PluginListing:
    """``copyPath``: user_data/plugins/_listing.json. ``bundledPath``: the
    copy shipped with Autona (resolved). ``fetch()``: the listing's bytes
    (None: never fetched). ``applyBlocklist(entries)``: the blocked rows in
    effect (PluginInstalls.SetBlocklist). ``hasInstalled()``: whether an
    installed plugin is there. ``executor``: a TaskExecutor (``submit``,
    ``stopping``); TaskExecutor.instance at use when None. ``clock`` /
    ``monotonic`` / ``sleep``: time.time / time.monotonic / time.sleep."""

    # The one bootstrap_core() makes (ADR-009 E.1); None until then.
    instance = None

    def __init__(self, copyPath: str, bundledPath: Optional[str], *,
                 fetch: Optional[Callable[[], bytes]] = None,
                 applyBlocklist: Optional[
                     Callable[[Sequence[BlockEntry]], None]] = None,
                 hasInstalled: Callable[[], bool] = lambda: False,
                 executor=None,
                 officialRepoIds: Iterable[int] = OFFICIAL_REPO_IDS,
                 interval: float = REFRESH_INTERVAL_SECS,
                 clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self._copyPath = copyPath
        self._bundledPath = bundledPath
        self._fetch = fetch
        self._applyBlocklist = applyBlocklist or (lambda _entries: None)
        self._hasInstalled = hasInstalled
        self._executor = executor
        self._officialRepoIds = frozenset(officialRepoIds)
        self._interval = interval
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._lock = threading.Lock()
        self._rows: Tuple[ListingRow, ...] = ()
        self._byId: dict = {}
        self._blocklist: Tuple[BlockEntry, ...] = ()
        self._source = SOURCE_NONE
        self._fetchedAt: Optional[str] = None
        self._failed = False
        self._lastTry: Optional[float] = None
        self._going = None
        # A submit in flight (between the floor's check and _going set).
        self._submitting = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ── shared ─────────────────────────────────────────────────────────

    def _Executor(self):
        if self._executor is not None:
            return self._executor
        from .TaskExecutor import TaskExecutor
        return TaskExecutor.instance

    def _Stopping(self) -> bool:
        executor = self._Executor()
        return executor is None or executor.stopping.is_set()

    def _Iso(self, when: float) -> str:
        return datetime.fromtimestamp(when).astimezone().isoformat(
            timespec="seconds")

    def _Put(self, data: Mapping[str, Any], source: str,
             fetchedAt: Optional[str]) -> None:
        """The listing ``data`` in place of the one in memory, its blocked
        rows applied (outside the lock)."""
        rows, dropped = ParseListed(data, self._officialRepoIds)
        blocklist = ParseBlocklist(data)
        if dropped:
            logger.info(f"Plugin listing: {dropped} listed row(s) dropped "
                        f"(not fitting)")
        with self._lock:
            self._rows = rows
            self._byId = {row.id: row for row in rows}
            self._blocklist = blocklist
            self._source = source
            self._fetchedAt = fetchedAt
        logger.info(f"Plugin listing: {len(rows)} listed, "
                    f"{len(blocklist)} blocked ({source})")
        self._applyBlocklist(blocklist)

    # ── the local copies ───────────────────────────────────────────────

    def _ReadFile(self, path: Optional[str]) -> Optional[Mapping[str, Any]]:
        if not path:
            return None
        try:
            with open(path, "rb") as file:
                content = file.read(LISTING_MAX_BYTES + 1)
        except OSError:
            return None
        data = ParseListingBytes(content)
        if data is None:
            logger.warning("Plugin listing: a local copy is not a listing; "
                           "skipped")
        return data

    def LoadLocal(self) -> str:
        """At launch: the previous copy, else the bundled one, else none --
        its rows in memory and its blocked rows applied (an installed
        plugin it blocks is turned off before anything starts it). Answers
        the source. A ``.tmp`` a crashed write left is removed first."""
        try:
            os.remove(self._copyPath + ".tmp")
        except FileNotFoundError:
            pass
        except OSError as error:
            logger.warning(f"Plugin listing: a leftover could not be removed "
                           f"({type(error).__name__})")
        data = self._ReadFile(self._copyPath)
        if data is not None:
            try:
                fetchedAt = self._Iso(os.path.getmtime(self._copyPath))
            except OSError:
                fetchedAt = None
            self._Put(data, SOURCE_COPY, fetchedAt)
            return SOURCE_COPY
        data = self._ReadFile(self._bundledPath)
        if data is not None:
            self._Put(data, SOURCE_BUNDLED, None)
            return SOURCE_BUNDLED
        self._Put({}, SOURCE_NONE, None)
        return SOURCE_NONE

    def _WriteCopy(self, content: bytes) -> None:
        """_listing.json through a fsynced ``.tmp`` (removed when a step
        fails). Raises OSError."""
        folder = os.path.dirname(self._copyPath)
        if folder:
            os.makedirs(folder, exist_ok=True)
        temporary = self._copyPath + ".tmp"
        try:
            with open(temporary, "wb") as file:
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
            ZipSafety.Replace(temporary, self._copyPath, sleep=self._sleep)
        except BaseException:
            try:
                os.remove(temporary)
            except OSError:
                pass
            raise

    # ── reading ────────────────────────────────────────────────────────

    def Snapshot(self) -> ListingSnapshot:
        with self._lock:
            return ListingSnapshot(source=self._source,
                                   fetched_at=self._fetchedAt,
                                   failed=self._failed, rows=self._rows)

    def Row(self, rowId: Any) -> Optional[ListingRow]:
        if not isinstance(rowId, str):
            return None
        with self._lock:
            return self._byId.get(rowId)

    def Repo(self, rowId: Any) -> Optional[str]:
        """openPluginLink's listingRepo: a row's ``owner/name`` (any
        kind)."""
        row = self.Row(rowId)
        return row.repo if row is not None else None

    def ListedRepoId(self, pluginId: Any) -> Optional[int]:
        """The registry's listedRepoId: the plugin row's repo_id."""
        row = self.Row(pluginId)
        return row.repo_id if row is not None and row.kind == KIND_PLUGIN \
            else None

    def Blocklist(self) -> Tuple[BlockEntry, ...]:
        with self._lock:
            return self._blocklist

    def RowBlockedReason(self, row: ListingRow) -> Optional[Text]:
        """A listed plugin's block reason while it is not installed
        (RowBlocked), the default words for a row without one."""
        entry = RowBlocked(row, self.Blocklist())
        if entry is None:
            return None
        return entry.reason or dict(BLOCKED_TEXT)

    # ── fetching ───────────────────────────────────────────────────────

    def _Begin(self):
        """The fetch going (a Future), a new one submitted, or None (not
        due: within the floor, no fetch, ending). Never under the lock."""
        if self._fetch is None or self._Stopping():
            return None
        with self._lock:
            if self._going is not None and not self._going.done():
                return self._going
            now = self._monotonic()
            if self._submitting or (
                    self._lastTry is not None
                    and now - self._lastTry < REFRESH_FLOOR_SECS):
                return None
            previous, self._lastTry = self._lastTry, now
            self._submitting = True
        future = None
        try:
            future = self._Executor().submit(self._Fetch,
                                             task_name="plugin listing")
        except Exception as error:
            logger.warning(f"Plugin listing: the fetch could not be started "
                           f"({type(error).__name__})")
        finally:
            with self._lock:
                self._submitting = False
                if future is None:
                    # Not tried: the floor does not hold the next asker.
                    self._lastTry = previous
                else:
                    self._going = future
        return future

    def _Fetch(self) -> None:
        """The job: fetch, check, write the copy, put it in place."""
        try:
            content = self._fetch()
            data = ParseListingBytes(content)
            if data is None:
                raise ValueError("not a listing")
        except Exception as error:
            with self._lock:
                self._failed = True
            logger.info(f"Plugin listing: the fetch failed "
                        f"({type(error).__name__}); the one in hand is kept")
            return
        try:
            self._WriteCopy(bytes(content))
        except OSError as error:
            logger.warning(f"Plugin listing: the copy was not written "
                           f"({type(error).__name__})")
        with self._lock:
            self._failed = False
        self._Put(data, SOURCE_NETWORK, self._Iso(self._clock()))

    def Refresh(self) -> ListingSnapshot:
        """Fetch now unless one went within REFRESH_FLOOR_SECS (one going is
        waited for), waiting up to FETCH_WAIT_SECS; what is in hand
        after."""
        future = self._Begin()
        if future is not None:
            try:
                future.result(timeout=FETCH_WAIT_SECS)
            except (CancelledError, FutureTimeout):
                pass
            except Exception as error:
                logger.warning(f"Plugin listing: the fetch broke "
                               f"({type(error).__name__})")
        return self.Snapshot()

    # ── the launch's fetch and the timer ───────────────────────────────

    def _Due(self) -> None:
        """The launch's / the timer's turn: a fetch (not waited for) when an
        installed plugin is there."""
        try:
            installed = bool(self._hasInstalled())
        except Exception as error:
            logger.warning(f"Plugin listing: the installs could not be read "
                           f"({type(error).__name__})")
            return
        if installed:
            self._Begin()

    def Start(self) -> None:
        """The desktop's launch: the first fetch (when due) and the timer.
        Once."""
        if self._thread is not None:
            return
        self._Due()
        self._thread = threading.Thread(target=self._Tick,
                                        name="AutonaPluginListing",
                                        daemon=True)
        self._thread.start()

    def _Tick(self) -> None:
        while not self._stop.wait(self._interval):
            if self._Stopping():
                return
            self._Due()

    def Shutdown(self, timeout: float = 1.0) -> None:
        """The timer stopped (a fetch going ends with the executor's)."""
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

