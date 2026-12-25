"""What every v1 route is built on: the blueprint (``api_v1``), the error codes
and envelopes, the parsing helpers, the wrappers (``api_handler`` /
``write_op``), the idempotency cache and the heavy-operation guard. Spec:
docs/architecture/external-control-api.md §2."""

import functools
import json
import re
import threading
import time
import traceback
from collections import OrderedDict

from flask import Blueprint, jsonify, request
from loguru import logger
from werkzeug.exceptions import ClientDisconnected, RequestEntityTooLarge

from ..core.StateManager import StateManager
from ..core.Actions import AutonaActions
from ..core import HiveeUrl
from ..core.CrewBattleService import CrewBattleService
from ..core.SettingsManager import SettingsUnreadable
from ..Helpers.AutonaDirHelper import AutonaResolve
from .. import AutonaWebOperations as WebOps
from ..AutonaWebOperations import NotAvailable


# ── Blueprint ────────────────────────────────────────────────────────────
# Register the one src/AutonaApiV1.py exports: importing that module is what
# puts the routes on it.
api_v1 = Blueprint("api_v1", __name__, url_prefix="/api/v1")

# Dedicated logger for write operations (spec §2.7 / D7 A-1). Reads are not
# logged here. Bound so the channel can be filtered downstream.
_oplog = logger.bind(channel="api_v1_ops")
_version_cache = None

# ── Error model (spec §2.6) ──────────────────────────────────────────────
INVALID_ARGUMENT = "INVALID_ARGUMENT"        # 400
NOT_FOUND = "NOT_FOUND"                       # 404
CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"  # 409
CONFLICT = "CONFLICT"                         # 409
NOT_READY = "NOT_READY"                       # 409
UPSTREAM_TIMEOUT = "UPSTREAM_TIMEOUT"         # 504
INTERNAL = "INTERNAL"                         # 500

# A request body over its route's limit (write_op's max_body: the image
# uploads, the stream org's (ADR-005 S4e) and the tournament's (S4g)).
PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"       # 413

# A file there is but of a type the route does not serve (ADR-006 A3: an
# archive job's video the preview cannot play -- .flv / .ts and the like).
UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"  # 415

# An operation this shell cannot run (ADR-005 S3c): the server runs, the
# operation needs what the shell does not have. Not retryable. In v1, only
# starting a match thumbnail's render does (ADR-005 S4o): the off-screen view
# is the desktop's.
UNAVAILABLE = "UNAVAILABLE"                   # 503


class ApiError(Exception):
    """Raised by handlers; converted to an error envelope by the wrappers.
    ``reason``: core's fixed code for the refusal (``error.reason``; the
    asset routes', ADR-005 S-final SF-4b-1), None for none."""

    def __init__(self, code, message, status, reason=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.reason = reason


# ── Response envelopes (spec §2.4 / §2.5) ────────────────────────────────
def ok(data=None, revision=None, status=200):
    """Success envelope: ``{"ok": true, "data": ..., "revision": ...}``.

    ``data`` / ``revision`` are omitted when None.
    """
    body = {"ok": True}
    if data is not None:
        body["data"] = data
    if revision is not None:
        body["revision"] = revision
    resp = jsonify(body)
    resp.status_code = status
    return resp


def err(code, message, status, reason=None):
    """Error envelope: ``{"ok": false, "error": {"code", "message"}}``, and
    ``error.reason`` when given (core's fixed code: added, so a client that
    reads only ``code`` reads the same)."""
    error = {"code": code, "message": message}
    if reason is not None:
        error["reason"] = reason
    resp = jsonify({"ok": False, "error": error})
    resp.status_code = status
    return resp


def payload_too_large(limit):
    """The 413 answer for a body over `limit` bytes (None: the route has no
    limit of its own), closing the connection. Shared with the legacy POST
    routes (WebServer._legacy_body_too_large)."""
    resp = err(PAYLOAD_TOO_LARGE,
               "the request body is over the limit" if limit is None
               else f"the request body is over {limit} bytes", 413)
    resp.headers["Connection"] = "close"
    return resp


# ── Validation / parsing helpers ─────────────────────────────────────────
# The boards the next match of boards 1 / 2 is prepared on.
_NEXT_BOARDS = tuple(AutonaActions.NEXT_BOARDS.values())


def validate_scoreboard(n):
    """What is published: scoreboard number must be 1, 2 or 3 (spec §2.12).
    The boards a next match is prepared on (11 / 12) are not: 400 too, saying
    where they are read.

    Pre-validating here prevents the most common downstream failure:
    GetScoreboard(n)=None followed by an AttributeError (spec §14.2).
    """
    if n in _NEXT_BOARDS:
        raise ApiError(
            INVALID_ARGUMENT,
            f"scoreboard {n} is a match being prepared, which is not "
            "published: it does not support this operation (read it with "
            f"GET /scoreboards/{n}/pending)", 400)
    if n not in (1, 2, 3):
        raise ApiError(INVALID_ARGUMENT, "scoreboard must be 1, 2 or 3", 400)
    return n


def require_board_12(n):
    """Board 1 (1v1) and 2 (team) only: what a crew board has no such thing
    for (spec §2.12), and a match being prepared neither (反映, statistics).
    Rejected rather than crashing.
    """
    validate_scoreboard(n)
    if n == WebOps.CREW_BOARD:
        raise ApiError(
            INVALID_ARGUMENT,
            "crew board (3) does not support this operation",
            400,
        )
    return n


def validate_edit_board(n):
    """Edits: a scoreboard, or one a next match is prepared on (11 / 12)."""
    if n not in (1, 2, 3) + _NEXT_BOARDS:
        raise ApiError(
            INVALID_ARGUMENT, "scoreboard must be 1, 2, 3, 11 or 12", 400)
    return n


def require_player_board(n):
    """An edit, a set load or a follow of a board with player cards: 1 / 2,
    or 11 / 12, where their next match is prepared. Rejected on board 3."""
    validate_edit_board(n)
    return n if n in _NEXT_BOARDS else require_board_12(n)


def require_crew_board(n):
    """Board 3 only: a roster of members with stocks (ADR-005 S4w). Boards
    1/2 have none, and are rejected as board 3 is from their operations."""
    validate_scoreboard(n)
    if n != WebOps.CREW_BOARD:
        raise ApiError(
            INVALID_ARGUMENT, "only the crew board (3) has this operation", 400)
    return n


def _crew_member(n, t, m):
    """A member's address: the crew board, team 1 or 2, member 1..MAX_MEMBERS.
    All nine rows exist whatever the member count is, which only decides how
    many are shown and counted; past them there is no such member."""
    require_crew_board(n)
    _validate_team(t)
    if m < 1:
        raise ApiError(INVALID_ARGUMENT, "member must be 1 or greater", 400)
    if m > CrewBattleService.MAX_MEMBERS:
        raise ApiError(NOT_FOUND, f"team {t} has no member {m}", 404)


def _validate_team(t):
    if t not in (1, 2):
        raise ApiError(INVALID_ARGUMENT, "team must be 1 or 2", 400)
    return t


def _require_int(value, name):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise ApiError(INVALID_ARGUMENT, f"{name} must be an integer", 400)


def _json_body():
    """Parse the JSON request body as an object (or {} when absent).

    ``force=True`` parses the body even without a ``Content-Type:
    application/json`` header — integration clients (e.g. the OBS Advanced
    Scene Switcher HTTP action) don't always send one reliably.
    """
    data = request.get_json(force=True, silent=True)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ApiError(INVALID_ARGUMENT, "request body must be a JSON object", 400)
    return data


def _truthy(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?$")


def _color_rrggbb(color):
    """A colour `_COLOR_RE` took (#RGB / #RRGGBB, either case) as the
    settings and the state keep one: "#rrggbb", what the Qt colour dialog
    saved (QColor.name()) and the overlays and the pages' colour inputs
    read (S4g review L13)."""
    digits = color[1:]
    if len(digits) == 3:
        digits = "".join(digit * 2 for digit in digits)
    return "#" + digits.lower()


def current_revision():
    """Best-effort current state revision (spec §14.1 / §14.1a)."""
    return StateManager.revision


def _app_version():
    # Through AutonaResolve, as the window title reads it: a release has
    # assets/versions.json only under _internal/ (sys._MEIPASS), not next to
    # the exe -- read from the working directory, /health said "?" there.
    global _version_cache
    if _version_cache is None:
        try:
            with open(AutonaResolve("./assets/versions.json"),
                      encoding="utf-8") as f:
                _version_cache = json.load(f).get("program", "?")
        except Exception:
            _version_cache = "?"
    return _version_cache


def _require_confirm(body):
    if not _truthy(body.get("confirm")):
        raise ApiError(
            CONFIRMATION_REQUIRED, "this operation requires confirm:true", 409
        )


def _is_follow_value(value):
    # What start.gg names a station, a stream or a phase by: a positive number
    # or a string. A bool is neither, though Python counts it as a number.
    return (_is_index(value) and value > 0) or (
        isinstance(value, str) and bool(value))


def _is_index(value):
    return isinstance(value, int) and not isinstance(value, bool)


# ── Handler wrappers ─────────────────────────────────────────────────────
def api_handler(fn):
    """Read endpoints: convert ApiError / unexpected exceptions to envelopes."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ApiError as e:
            return err(e.code, e.message, e.status, e.reason)
        except NotAvailable as e:
            return err(UNAVAILABLE, e.message, 503)
        except Exception:
            logger.error(traceback.format_exc())
            return err(INTERNAL, "internal error", 500)

    return wrapper


def _safe_params(keys_only=False, redact=()):
    # Most write bodies carry only small scalar params (no PII / secrets).
    # Truncate defensively all the same. Bodies that can carry personal data
    # (the player PATCH: tag, real name, social handle) are logged by key
    # only (spec §2.7: no PII in the op log).
    body = request.get_json(force=True, silent=True)
    if not body:
        return {}
    if keys_only:
        if isinstance(body, dict):
            return repr(sorted(body.keys()))
        return "<non-object body>"
    # Top-level keys in `redact` keep their name but lose their value (team /
    # crew names, stream titles built from player tags).
    if isinstance(body, dict) and redact:
        body = {k: ("<redacted>" if k in redact else v)
                for k, v in body.items()}
    # An old Hivee overlay URL's token (core/HiveeUrl.py; one may still be
    # pasted): masked before the cut, which could leave half of it.
    text = HiveeUrl.Mask(repr(body))
    return text if len(text) <= 300 else text[:300] + "…"


# A refused body is read in pieces of this size and dropped.
_DRAIN_CHUNK = 1024 * 1024


def _over_limit(max_body):
    """Whether the request's Content-Length is over `max_body`; if it is,
    the body is read to its end and dropped first. Without a
    Content-Length it is False here: the body is judged by its length as
    read, at most max_body + 1 bytes (see write_op).

    Answering without reading it would leave the body unread on the socket.
    werkzeug's development server drains it on its own after the answer
    (up to 10 GB, but only while the next data arrives within 10 ms), so a
    client that sends steadily still gets the 413 and a very slow one may
    see a connection reset instead; reading it here does that drain in the
    route, to its end, rather than leaving it to the server's policy.
    A body without a Content-Length (chunked) is read up to max_body + 1
    bytes (request.max_content_length, which write_op sets after this
    check) and judged by the length read: more than max_body is 413."""
    length = request.content_length
    if length is None or length <= max_body:
        return False
    stream = request.stream
    try:
        while stream.read(_DRAIN_CHUNK):
            pass
    except (ClientDisconnected, OSError):
        # Gone before the end (or the body is shorter than it said): no
        # one is left to read the answer, or all of it was read.
        pass
    return True


# write_op's ``body``: the JSON body logged as params (read by _safe_params),
# or none read at all (the route reads its raw body itself: an upload).
BODY_JSON = "json"
BODY_NONE = "none"

# The view args the op log cuts to their first 6 characters (an upload's /
# an install's id names what only the shared view's page may import, drop or
# consent to: the line keeps enough to tell requests apart).
_REDACTED_VIEW_ARGS = ("upload_id", "install_id")
_REDACTED_KEEP = 6


def _logged_path():
    path = request.path
    for name in _REDACTED_VIEW_ARGS:
        value = (request.view_args or {}).get(name)
        if isinstance(value, str) and len(value) > _REDACTED_KEEP:
            path = path.replace(value, value[:_REDACTED_KEEP] + "…")
    return path


def _raw_params():
    # A body the route reads itself: its size alone, never a byte of it.
    length = request.content_length
    return "<no body>" if length is None else f"<{length} bytes>"


def write_op(operation, log_keys_only=False, max_body=None, body=BODY_JSON,
             log_redact=()):
    """Write endpoints: exception->envelope conversion plus an INFO op-log
    line recording IP / method / path / params / result (spec §2.7).

    ``max_body``: this route's request body limit in bytes, answered 413
    PAYLOAD_TOO_LARGE when the Content-Length is over it, the body dropped
    rather than parsed (_over_limit). A body without a Content-Length
    (chunked) is cut at the same limit (request.max_content_length, set for
    this request only) and answered 413 too. The app sets no limit of its
    own (no MAX_CONTENT_LENGTH), so the other routes are as they were.

    ``log_redact``: top-level body keys whose values are logged as
    <redacted> (spec §2.7: no PII in the op log).

    ``body``: BODY_JSON (the default) logs the JSON body's params
    (_safe_params, which reads the body). BODY_NONE reads no byte of it --
    the route reads its raw body itself (the asset upload, ADR-005 S-final
    SF-4b-1), or refuses it unread -- and logs its Content-Length alone.
    An unread body is then werkzeug's: its server closes every connection
    (it sends ``Connection: close`` on every answer) and, after the answer,
    reads the rest of the body and drops it while it keeps arriving (up to
    10 GB), so the client gets the answer rather than a reset -- nothing is
    written, the request's thread is held that long. Every error answer
    also says ``Connection: close`` itself: under werkzeug a repeat, for a
    server that would keep the connection and read the unread body as the
    next request. Every line cuts the path's _REDACTED_VIEW_ARGS to their
    first 6 characters."""
    if body not in (BODY_JSON, BODY_NONE):
        raise ValueError(f"write_op body: {body!r}")

    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            path = _logged_path()

            def too_large(path):
                # max_body is None for a route with no limit of its own
                # (a RequestEntityTooLarge raised from elsewhere).
                limit = ("the limit" if max_body is None
                         else f"{max_body} bytes")
                _oplog.info(
                    f"{request.remote_addr} {request.method} {path} "
                    f"op={operation} params=<over {limit}> -> 413 "
                    f"{PAYLOAD_TOO_LARGE}"
                )
                return payload_too_large(max_body)

            # Before anything reads the body: _safe_params below does (and
            # caches it for the handler's read).
            if max_body is not None and _over_limit(max_body):
                return too_large(path)
            if max_body is not None:
                # After _over_limit: setting it first would make a body
                # over its Content-Length raise as the stream is made, before
                # the drain. It cuts a chunked body (no Content-Length) too.
                # werkzeug's LimitedStream(is_max) stops a whole-body read
                # (get_data) at the limit without raising, so one byte more
                # than max_body is let in: a body that long is over it.
                request.max_content_length = max_body + 1
            try:
                if body == BODY_NONE:
                    params = _raw_params()
                else:
                    params = _safe_params(keys_only=log_keys_only,
                                         redact=log_redact)
                    if (max_body is not None
                            and len(request.get_data()) > max_body):
                        return too_large(path)
            except RequestEntityTooLarge:
                return too_large(path)

            def refused(resp):
                # werkzeug's server says it on every answer already (a
                # repeat there); for one that would read the unread body as
                # the next request.
                if body == BODY_NONE:
                    resp.headers["Connection"] = "close"
                return resp

            try:
                resp = fn(*args, **kwargs)
                status = getattr(resp, "status_code", 200)
                _oplog.info(
                    f"{request.remote_addr} {request.method} {path} "
                    f"op={operation} params={params} -> {status}"
                )
                return resp
            except RequestEntityTooLarge:
                return too_large(path)
            except ApiError as e:
                _oplog.info(
                    f"{request.remote_addr} {request.method} {path} "
                    f"op={operation} params={params} -> {e.status} {e.code}"
                    + (f" ({e.reason})" if e.reason else "")
                )
                return refused(err(e.code, e.message, e.status, e.reason))
            except NotAvailable as e:
                _oplog.info(
                    f"{request.remote_addr} {request.method} {path} "
                    f"op={operation} params={params} -> 503 {UNAVAILABLE}"
                )
                return refused(err(UNAVAILABLE, e.message, 503))
            except SettingsUnreadable:
                # A core operation that changes what settings.json holds
                # (PrepareWrite / SetMany) while it could not be read at
                # launch and still cannot be opened: nothing was changed.
                _oplog.info(
                    f"{request.remote_addr} {request.method} {path} "
                    f"op={operation} params={params} -> 409 {NOT_READY}"
                )
                return refused(err(NOT_READY,
                                   "settings.json could not be read: nothing "
                                   "was saved", 409))
            except Exception:
                logger.error(traceback.format_exc())
                _oplog.info(
                    f"{request.remote_addr} {request.method} {path} "
                    f"op={operation} params={params} -> 500 INTERNAL"
                )
                return refused(err(INTERNAL, "internal error", 500))

        return wrapper

    return deco


# ── Idempotency cache (spec §2.9 / §2.10) ────────────────────────────────
class _IdempotencyCache:
    """Process-local, Lock-protected short-lived cache of applied keys.

    Relative ops (score:adjust) are not idempotent; a repeated Idempotency-Key
    is applied only once. Bounded by item count and TTL.
    """

    def __init__(self, max_items=256, ttl=60.0):
        self._lock = threading.Lock()
        self._store = OrderedDict()  # key -> monotonic timestamp
        self._max = max_items
        self._ttl = ttl

    def claim(self, key):
        """Atomically claim ``key``. True if first time, False if already seen."""
        with self._lock:
            self._evict()
            if key in self._store:
                return False
            self._store[key] = time.monotonic()
            self._store.move_to_end(key)
            while len(self._store) > self._max:
                self._store.popitem(last=False)
            return True

    def release(self, key):
        with self._lock:
            self._store.pop(key, None)

    def _evict(self):
        now = time.monotonic()
        stale = [k for k, t in self._store.items() if now - t > self._ttl]
        for k in stale:
            self._store.pop(k, None)


_idem = _IdempotencyCache()


# ── Heavy-op in-progress guard (spec §2.8 / §2.10) ───────────────────────
class _HeavyOpGuard:
    """Rejects concurrent duplicate heavy operations with 409 CONFLICT.

    The flag is held until the operation's own task clears it when it is
    over, whichever way it went (the GUI-thread task for the tournament,
    the asset loader's ``done`` for the game), and auto-expires
    after ``ttl`` as a safety net so a missed completion never sticks the
    flag forever. Completion is authoritatively observed by clients via WS
    revision progress (spec §2.8).

    ``ttl`` is a generous backstop, not the primary clear: a full game asset
    reload can take ~60-70s, so it must comfortably exceed the slowest heavy
    op or the flag would expire mid-operation and the completion (the
    loader's ``done``, for the game) would never be the effective clear.

    Not the bracket refresh's: since ADR-005 S3e-8 the Top 8 import keeps
    its own in-progress flag in core (Top8Service), shared by every way in.
    """

    def __init__(self, ttl=120.0):
        self._lock = threading.Lock()
        self._inflight = {}  # op key -> start monotonic
        self._ttl = ttl

    def try_begin(self, op):
        with self._lock:
            now = time.monotonic()
            started = self._inflight.get(op)
            if started is not None and (now - started) < self._ttl:
                return False
            self._inflight[op] = now
            return True

    def end(self, op):
        with self._lock:
            self._inflight.pop(op, None)


_heavy = _HeavyOpGuard()


# ── no-store answers ─────────────────────────────────────────────────────
def _no_store(resp):
    # This PC's paths: kept out of the browser's caches.
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _no_store_answers(fn):
    # Every answer of the route no-store, its refusals included (outside
    # write_op, which turns them into envelopes).
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return _no_store(fn(*args, **kwargs))

    return wrapper
