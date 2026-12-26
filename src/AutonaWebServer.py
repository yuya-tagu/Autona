import functools
import json
import os
import threading
import time
import traceback

import flask
import flask_socketio
from qtpy.QtCore import Qt
from flask import Flask, Response, request, abort, jsonify
from flask_cors import CORS
from flask_socketio import SocketIO
from loguru import logger
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.serving import WSGIRequestHandler

from .core.StateManager import StateManager
from .core.StatusService import StatusService
from .StateManagerBridge import StateManagerBridge
from . import AutonaWebOperations as WebOps
from .core.SettingsManager import SettingsManager, DEFAULT_WEBSERVER_PORT
from .core import WebAccess
from .Helpers import AutonaQtHelper
from .Helpers.AutonaNetworkHelper import GetLocalIPs
from .AutonaDesignerService import AutonaDesignerService
from .WebRoutes import Designer, Files, Legacy

import logging
log = logging.getLogger('socketio.server')
log.setLevel(logging.ERROR)
# werkzeug's per-request access log (OBS polls many times a second). Set
# here, beside the server it belongs to: it used to sit in the web server's
# actions module, which the headless shell never imported (S3c).
logging.getLogger('werkzeug').setLevel(logging.ERROR)

# The body limit of the legacy POST routes that read a body (/score,
# /display-option, /scoreboard<N>-update-team-*, /update-commentary-*,
# /update-game): over it, 413 before anything is parsed
# (WebServer._legacy_body_too_large). Per route: the app sets no
# MAX_CONTENT_LENGTH of its own.
LEGACY_MAX_BODY = 1024 * 1024


class SocketioJson:
    def default(obj):
        if isinstance(obj, type(type(1))):
            return str(obj)
        return obj

    def dumps(*args, **kwargs):
        return json.dumps(*args, **kwargs, default=SocketioJson.default)

    def loads(*args, **kwargs):
        return json.loads(*args, **kwargs)


def _build_web_app():
    """Create the Flask app + SocketIO server and register every route/event.

    This used to run in the WebServer class body, i.e. as an import side
    effect: importing this module built a Flask app and registered ~90
    route/event handlers before main() had decided anything. Step 3e of the
    startup redesign moves it into a factory that WebServer.__init__ calls
    once (idempotently), so import stays cheap and observable.

    What every request and connection passes is here, with the state's own
    route and events (/program-state, connect); the other routes and events
    are src/WebRoutes', registered at the end: the legacy ones, the
    Designer's, and the pages and files. Two event handlers
    (ws_program_state / ws_get_characters) are WebServer attributes, because
    other code reaches them by name. tests/test_webserver_routes.py pins both
    the resulting route/event ledger and that class-attribute contract.

    The handlers call the shared operations (src/AutonaWebOperations.py,
    `WebOps`), the same in both shells (ADR-005 S3c; every one since
    S3e-9). An operation this shell cannot run -- a shell operation it did
    not register, which is the headless shell's set selection window and
    thumbnail -- raises NotAvailable, answered 503 here (the routes) and as
    the event's ack (the Socket.IO events).
    """
    # No Flask static folder (ADR-005 S3a): it served every file below the
    # working directory under /./, beside file_request. file_request is the
    # one file route now, and it serves only WebAccess.StaticPath()'s list.
    app = Flask(__name__, static_folder=None)
    CORS(app)
    socketio = SocketIO(
        app,
        # Any page may still connect and receive the state (OBS loads local
        # files from file:// and http://absolute). What a connection may do
        # beyond reading is decided per connection in ws_connect.
        cors_allowed_origins='*',
        # Uncomment to enable SocketIO logging (As logging is unuseful, we'll make this a dev flag)
        # logger=logger,
        async_mode='threading',
        json=SocketioJson
    )
    app.config['CORS_HEADERS'] = 'Content-Type'

    # Every Socket.IO handler is registered through ws_on() (handed to
    # src/WebRoutes too) rather than socketio.on() (ADR-005 S3a): a WRITE /
    # PLAYERDB event (WebAccess.EVENT_ACCESS) is wrapped in
    # WebServer._ws_guard, which refuses it on a connection that was not let
    # in to write. Read events register unchanged. Every event also answers
    # an operation this shell cannot run with the 503 body as its ack
    # (WebServer._ws_unavailable, ADR-005 S3c). Returns the handler itself,
    # like socketio.on().
    def ws_on(event):
        def register(handler):
            served = WebServer._ws_unavailable(event, handler)
            if WebAccess.EventAccess(event) in WebAccess.GUARDED:
                socketio.on(event)(WebServer._ws_guard(event, served))
            else:
                socketio.on(event)(served)
            return handler
        return register

    @app.before_request
    def log_request():
        # Debug level: OBS / Web UI poll dozens of endpoints per second.
        # At INFO this dominates the log file and stdout, drowning real signal.
        logger.debug(f"[FLASK] → {request.method} {request.path} from {request.remote_addr}")

    # Writes and the player DB need the token from another computer, and a
    # browser page that is not this server's own (ADR-005 S3a). Registered
    # after log_request, so a refused request is still logged as arriving.
    @app.before_request
    def guard_request():
        return WebServer._guard_http_request()

    @app.after_request
    def log_response(response):
        logger.debug(f"[FLASK] ← {request.method} {request.path} [{response.status_code}]")
        return response

    # Shown in no other page's frame (ADR-005 S-final SF-8a review;
    # WebAccess.FRAME_ANCESTORS): every response of this server's own port,
    # refusals included. Not the preview listener's: its pages are the frames
    # the shared view shows. Added, never replacing: a route's own policy, if
    # one ever sets it, is enforced beside it.
    @app.after_request
    def frame_ancestors(response):
        if not WebServer._from_preview():
            response.headers.add(
                "Content-Security-Policy", WebAccess.FRAME_ANCESTORS)
        return response

    # A design's preview gets a process of its own. The preview listener is
    # another origin than the pages' but the same site (the host, whatever the
    # port), and Chromium keeps a site in one process: a layout whose script
    # never ended stopped the page around its frame too -- in the desktop the
    # whole app, which is that page. An origin that asks for its own agent
    # cluster is given its own process (QtWebEngine 6.11, Chromium). It is
    # heeded on this PC's own address only (a secure context), not in a
    # browser on another computer.
    @app.after_request
    def own_process(response):
        if WebServer._from_preview():
            response.headers["Origin-Agent-Cluster"] = "?1"
        return response

    # No redirect of a request that carries the shell's secret but to this
    # origin's /api/v1/ (ADR-005 S-final SF-4a; WebAccess.ShellRedirect
    # Refusal): QtWebEngine sends the next hop, the header with it, before
    # the shared view's interceptor can block it. Any other is sent as
    # SHELL_REDIRECT. Registered last, so it runs before log_response,
    # frame_ancestors and CORS (Flask runs after_request in reverse): the 500
    # is logged and carries the CSP and the CORS headers too. The log names
    # the path and why, never the Location or the header.
    @app.after_request
    def shell_redirect(response):
        if (request.headers.get(WebAccess.SHELL_HEADER) is None
                and request.headers.get(WebAccess.ARCHIVE_HEADER) is None):
            return response
        because = WebAccess.ShellRedirectRefusal(
            response.status_code, response.headers.getlist("Location"),
            request.url)
        if because is None:
            return response
        refusal = WebAccess.SHELL_REDIRECT
        WebServer._log_refusal(
            ("shell_redirect", request.endpoint, because),
            f"a redirect of {request.method} {request.path}", refusal,
            because)
        refused = jsonify(WebAccess.ErrorBody(refusal))
        refused.status_code = refusal.status
        refused.headers["Cache-Control"] = "no-store"
        return refused

    # An operation this shell cannot run (ADR-005 S3c; a shell operation the
    # headless shell did not register, S3e-9): 503 in the /api/v1 error
    # shape, from every legacy route. /api/v1 answers it itself (its
    # wrappers turn every exception into an envelope first).
    @app.errorhandler(WebOps.NotAvailable)
    def not_available(error):
        response = jsonify(WebServer.UnavailableBody(error))
        response.status_code = 503
        return response

    # A legacy route's input the operation cannot read: 400 in the same
    # error shape, instead of werkzeug's 500 page and a traceback in the log.
    # The legacy freeze (WebRoutes/Legacy.py) excepts only this answer; the
    # answers to good input stay as they were. Only InvalidInput comes here:
    # any other ValueError is still a 500.
    @app.errorhandler(WebOps.InvalidInput)
    def invalid_input(error):
        response = jsonify(WebServer.InvalidBody(error))
        response.status_code = 400
        return response

    @app.route('/program-state')
    def program_state():
        return WebOps.program_state()

    @ws_on('program-state-update')
    def ws_program_state_update(message):
        WebServer.ws_emit('program_state_update', {})

    # `message` is the client's `auth` payload here (flask_socketio passes
    # it to the connect handler). The connection is told what it may do
    # once, now: reading always; writing and the player DB only when
    # Authorize lets it in (ADR-005 S3a).
    @ws_on('connect')
    def ws_connect(message):
        WebServer._authorize_ws_connection(message)
        WebServer.ws_program_state(message)
        # What the app is busy with, as the state: to the new connection,
        # then on every change (`status`, ADR-005 S-final SF-2).
        WebServer.ws_emit('status', StatusService.Snapshot())

    # `ws_program_state` cannot become a closure-local: it is also reached
    # through the flusher from on_big_change (the bridge's state_big_change)
    # and called as WebServer.ws_program_state() from _send_deltas /
    # ws_connect.
    # It stays on the class and is registered for the same event here.
    # Same for ws_get_characters (WebRoutes/Legacy.py).
    ws_on('program_state')(WebServer.ws_program_state)

    @socketio.on_error_default
    def ws_on_error(e):
        # Log the first occurrence of each (event, exception, raise site)
        # with its traceback and the repeats at debug: any client can
        # emit a malformed payload in a loop. Payloads are never logged.
        try:
            event = (getattr(request, "event", None) or {}).get("message")
            tb = traceback.extract_tb(e.__traceback__)[-1:]
            site = ((os.path.basename(tb[0].filename), tb[0].lineno)
                    if tb else (None, None))
            key = (event, type(e).__name__) + site
            first = WebServer._ws_errors.First(key)
        except Exception:
            first = True
        if first:
            logger.error(traceback.format_exc())
        else:
            logger.debug(f"webserver: repeated {type(e).__name__} in "
                         f"Socket.IO event {event!r}")

    Legacy.register(app, ws_on, WebServer)
    Designer.register(app, WebServer)
    Files.register(app, WebServer)

    return app, socketio


class PreviewGate:
    """The preview listener's WSGI app (ADR-005 S-final SF-8a): the server's
    own app, with every request marked as having arrived there.

    The shared view's design previews load the overlay from this second
    port: another origin than the pages', so a layout's script cannot reach
    the shared view nor pass as one of this server's own pages. The mark is
    all the gate does; what the port serves is decided by the guards
    (WebServer._guard_http_request, _authorize_ws_connection, the Designer's)
    before anything else, from WebAccess.PreviewServes. A client cannot set
    the mark: its headers reach the environ as HTTP_* keys only.
    """

    ENVIRON_KEY = "autona.preview"

    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        environ[PreviewGate.ENVIRON_KEY] = True
        return self.app(environ, start_response)

    @staticmethod
    def Marked(environ):
        return environ.get(PreviewGate.ENVIRON_KEY) is True


class WebSocketHandover:
    """Both listeners' WSGI app around the server's own: when a Socket.IO
    WebSocket has taken werkzeug's connection over and ended, werkzeug is
    told the connection is gone instead of answering HTTP on it.

    In threading mode python-engineio upgrades the WebSocket transport with
    simple-websocket on werkzeug's own socket (environ["werkzeug.socket"]):
    the 101 and every frame go out on that socket directly, never through
    start_response. When the WebSocket ends, the app returns [] without
    having called start_response (engineio tells only gunicorn, with
    StopIteration). werkzeug then asserted "write() before start_response"
    (logged as an error at every disconnect) and wrote a 500 response onto
    the same TCP connection, after the WebSocket's close frame: a browser
    still reading it fails the socket with "Invalid frame header". Raising
    one of werkzeug's connection-dropped errors makes it write nothing --
    what Flask-Sock does on werkzeug -- and WebServerRequestHandler then
    closes the connection.
    """

    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        started = False

        def recording_start_response(status, headers, exc_info=None):
            nonlocal started
            started = True
            return start_response(status, headers, exc_info)

        result = self.app(environ, recording_start_response)
        if (not started and "werkzeug.socket" in environ
                and environ.get("HTTP_UPGRADE", "").lower() == "websocket"):
            close = getattr(result, "close", None)
            if close is not None:
                close()
            raise ConnectionError("the WebSocket ended on this connection")
        return result


class WebServerRequestHandler(WSGIRequestHandler):
    """werkzeug's request handler for both listeners, closing a connection
    that was dropped (WebSocketHandover's end of a WebSocket among them).

    werkzeug leaves close_connection as the request set it, and an upgrade
    request is HTTP/1.1 without "Connection: close": the handler would wait
    for another request on a socket the WebSocket has finished with (its own
    close is deferred while werkzeug's reader holds it), and the client
    would get no FIN until it gave up waiting for one.
    """

    def connection_dropped(self, error, environ=None):
        self.close_connection = True


class WebServer:
    """The Flask/SocketIO server, served from a plain Python thread.

    It used to be a QThread running socketio.run(), which could not be
    stopped -- the window hard-killed its accept loop with
    QThread.terminate() on close (TerminateThread, which can catch the
    thread holding the GIL or a CRT / interpreter lock and hang the exit;
    requests themselves ran on werkzeug's daemon request threads). It is
    shell-agnostic now (ADR-005 S3c): start() serves werkzeug's threaded server -- the one
    socketio.run() builds in threading mode -- from a threading.Thread, stop()
    shuts it down cleanly, and a start failure is reported to the
    `on_start_failed(error: str)` callback, called on the server thread (the
    shell marshals it where it needs to: the desktop to its GUI thread for a
    dialog, the headless shell only logs).
    """

    # Built by _build_web_app() on the first instantiation (Step 3e). Class
    # level access -- WebServer.app / WebServer.socketio -- keeps working for
    # every existing caller once __init__ has run.
    app = None
    socketio = None

    def __init__(self, on_start_failed=None) -> None:
        self._on_start_failed = on_start_failed
        self._serve_lock = threading.Lock()
        self._server = None
        self._thread = None
        # The preview listener (ADR-005 S-final SF-8a) and its thread.
        self._preview_server = None
        self._preview_thread = None
        self._stopping = False

        # Idempotent, same shape as the existing singleton guards: the Flask
        # app and its route/event handlers are registered exactly once, no
        # matter how many WebServer instances get built. Must run before the
        # blueprint registration below, which needs WebServer.app.
        if WebServer.app is None:
            WebServer.app, WebServer.socketio = _build_web_app()

        # The server knows no shell: what differs between the desktop and
        # the headless shell is registered on AutonaWebOperations by the
        # shell (the game loader, the shell operations; ADR-005 S3c / S3e-9;
        # the board host too until S4ad), so both build it the same way.

        # The deltas and the big changes, in revision order (connect_state).
        WebServer.connect_state()
        # The same delivery for what the board's pending values did (S4u).
        StateManagerBridge.instance.held_state_updated.connect(
            WebServer.on_held_change)
        StateManagerBridge.instance.held_dirty_changed.connect(
            WebServer.on_held_change)
        # And for what a board follows (S4v).
        StateManagerBridge.instance.follow_changed.connect(
            WebServer.on_follow_change)
        # And for the battle format (ADR-005 S4z).
        StateManagerBridge.instance.battle_format_changed.connect(
            WebServer.on_battle_format_change)
        # And for what the app is busy with (ADR-005 S-final SF-2).
        StateManagerBridge.instance.status_changed.connect(
            WebServer.on_status_change)

        # External Control API (/api/v1/). Added as a thin Blueprint that
        # reuses the same operations (AutonaWebOperations); existing
        # routes/events are untouched (ADR-001 D3 /
        # docs/architecture/external-control-api.md §1). Imported lazily here to
        # keep singleton init order intact (pitfalls #2). Nothing to
        # hand it: it calls the operations the shell registered on, and no
        # request can reach it before start() (ADR-005 S3e-9).
        from .AutonaApiV1 import api_v1

        # The plugin routes (ADR-009 D4; AutonaPluginApi) onto the v1
        # blueprint. ORDER CONSTRAINT: before the blueprint's first
        # register_blueprint (a rule added later never reaches an app, and
        # RegisterPluginRoutes refuses it), and here rather than in
        # bootstrap_core() so flask is still imported after the window is
        # shown (ADR-003). The parts are what the bootstrap made
        # (bootstrap.plugin_api_deps); a second server made in one process
        # only hands its routes the new parts. Their access classes are
        # WebAccess.ROUTE_ACCESS's (the list and the icon THIS_PC, the rest
        # SHELL); none is in the API catalogue. A failure here is logged and
        # the server goes on without them (the plugins page then answers
        # 404): the scoreboard does not depend on the plugins.
        try:
            from . import bootstrap
            from .AutonaPluginApi import RegisterPluginRoutes
            RegisterPluginRoutes(api_v1, bootstrap.plugin_api_deps())
        except Exception:
            logger.opt(exception=True).error(
                "Plugins: the plugin routes could not be added")
        if "api_v1" not in WebServer.app.blueprints:
            WebServer.app.register_blueprint(api_v1)

        # Issue the access token on the first launch (saved to settings.json),
        # so API Settings and "ブラウザ版を開く" have it before anyone asks
        # (ADR-005 S3a). Later launches just read it.
        WebAccess.Token()

        # LAN exposure is opt-in (ADR-001 D5 revisit): default to loopback so
        # a fresh install never exposes the control surface to the LAN.
        self.listen_lan = SettingsManager.Get("general.webserver_listen_lan", False)
        self.host_name = "0.0.0.0" if self.listen_lan else "127.0.0.1"
        self.port = SettingsManager.Get("general.webserver_port", DEFAULT_WEBSERVER_PORT)

    # ── Delta coalescing ─────────────────────────────────────────
    # Without throttling, every StateManager.Set outside a SaveBlock
    # broadcasts a websocket event. Loading a set / phase group can
    # generate dozens of small deltas in quick succession; the per-emit
    # serialization + flush cost adds up and competes with OBS for
    # network/CPU. Coalesce on an adaptive interval — short for small
    # bursts (snappy UI), longer for large bursts (CPU breathing room).
    #
    # The batches go out from one flusher thread, started with the server
    # and joined by stop() (ADR-005 S3f-5; it was one threading.Timer per
    # batch, never cancelled). on_program_state_update only queues and
    # notifies -- the main thread runs it in revision order
    # (connect_state) -- so it never waits on the flusher, and the flusher
    # never holds the lock below while it sends.
    # (bind host, port, LAN exposed) of the running server, else None.
    _listening = None

    @staticmethod
    def _plain(text):
        """A text answer that is never parsed as HTML: a route that echoes a
        piece of its URL would otherwise run it as a script in this origin."""
        response = Response(text, mimetype="text/plain")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @staticmethod
    def Listening():
        """(port, listen_lan) the server is really bound with, or None while
        none runs (tests, before start())."""
        bound = WebServer._listening
        return None if bound is None else (bound[1], bound[2])

    # The port of the preview listener while it serves (ADR-005 S-final
    # SF-8a), else None.
    _preview_port = None

    @staticmethod
    def PreviewPort():
        """The port the design previews load from (the preview listener,
        PreviewGate) while it serves, else None: no server runs, or that
        port could not be bound -- the previews are then not shown, never
        loaded from the pages' own origin. On the address the server is
        bound to, which the OS picks at each start (/api/v1/health's
        previewPort)."""
        return WebServer._preview_port

    @staticmethod
    def Serving():
        """(port, listen_lan) every URL and note that names this server
        gives: what it is bound with (Listening()), the settings only while
        none runs (what its next start binds). A port or LAN access saved in
        the settings takes effect at the next start, so until then the
        address is still the bound one.

        The one reader (ADR-005 S4af): the shared view's browser scoreboard
        URL, the Stats Display Settings page's Companion URL, LocalUrl, the
        API / OBS / integration guides and GetWebServerHost read this. Until
        then three had a copy of the fallback and the rest read the settings
        alone, showing a saved port nothing listened on yet. LAN access
        undecided (None: the desktop asks at its start) is off, bound or
        not."""
        bound = WebServer.Listening()
        if bound is not None:
            return (bound[0], bool(bound[1]))
        return (SettingsManager.Get("general.webserver_port",
                                    DEFAULT_WEBSERVER_PORT),
                bool(SettingsManager.Get("general.webserver_listen_lan",
                                         None)))

    @staticmethod
    def LanOnAtRestart():
        """Whether LAN access is saved as on while the running server is not
        exposed: it takes effect at the next start, and the guides say so
        rather than "enable it" (ADR-005 S4af). False while none runs
        (Serving() reads the saved value then)."""
        bound = WebServer.Listening()
        return (bound is not None and not bound[1]
                and SettingsManager.Get("general.webserver_listen_lan",
                                        None) is True)

    _delta_lock = threading.Lock()
    _delta_cond = threading.Condition(_delta_lock)
    _delta_pending = []          # list of merged delta-flat-dicts
    _delta_pending_revision = -1 # latest revision in batch (Design.md §3.2.3 R-Sync-6)
    # First revision in the batch. StateManager bumps the revision on every
    # state_updated emit, so a coalesced payload spans the contiguous range
    # [first_revision, revision]. Clients validate continuity against that
    # range; without it every coalesced batch looked like a revision gap and
    # triggered a spurious full-snapshot refetch (Design.md §3.2.3 R-Sync-8).
    _delta_pending_first_revision = -1
    _delta_due = None            # _delta_clock() the open batch goes out at
    _delta_last_flush_ts = 0.0   # _delta_clock() of the last flush
    # What waits for the open batch to go out (_after_pending_deltas): run
    # by the flusher right after it sends that batch, in arrival order.
    _delta_after = []
    # The boards whose pending (未反映) values changed since the last flush:
    # the `scoreboard_pending` notices that flush sends (on_held_change).
    _held_notices = set()
    _held_notice_ts = 0.0        # _delta_clock() of the last notices sent
    # The boards whose follow changed since the last flush: its
    # `scoreboard_follow` notices (on_follow_change).
    _follow_notices = set()
    # Whether the battle format changed since the last flush: its
    # `battle_format` notice (on_battle_format_change).
    _battle_format_notice = False
    # Whether what the app is busy with changed since the last flush: its
    # `status` (on_status_change).
    _status_notice = False
    _status_notice_ts = 0.0      # _delta_clock() of the last status sent
    # Whether the game list was scanned since the last flush: its
    # `games_changed` notice (on_games_change).
    _games_notice = False
    # Whether the player DB changed since the last flush: its
    # `playerdb_changed` notice (on_playerdb_change).
    _playerdb_notice = False
    # The clock of the schedule; tests swap it for a fake one.
    _delta_clock = time.monotonic
    # Deltas are taken only while the flusher runs (start() .. stop()):
    # before start() no client can be connected, and after stop() there is
    # no thread to send them.
    _delta_running = False
    _delta_thread = None         # the flusher thread
    _delta_owner = None          # the WebServer whose start() started it
    _delta_generation = None     # the token of the current flusher
    # What stop() leaves the flusher for its final batch at least, however
    # long the server took to stop (a send normally takes milliseconds).
    DELTA_STOP_MIN_SEC = 0.5

    @staticmethod
    def _adaptive_debounce_sec(pending_count: int) -> float:
        # < 10 deltas: keep latency low for real-time feel.
        # 10-99 deltas: medium burst (typical SetFromSet path).
        # 100+ deltas: large burst (full reload) — let the OS catch up.
        if pending_count < 10:
            return 0.05
        if pending_count < 100:
            return 0.1
        return 0.2

    @staticmethod
    def _flush_pending_deltas():
        """Send the open batch now, then run what waited for it (the test
        driver's step; the flusher takes and sends in two parts, see
        _run_delta_flusher)."""
        with WebServer._delta_cond:
            payload = WebServer._take_pending_deltas()
            after = WebServer._take_after_deltas()
            notices = WebServer._take_held_notices()
            follows = WebServer._take_follow_notices()
            battleFormat = WebServer._take_battle_format_notice()
            status = WebServer._take_status_notice()
            games = WebServer._take_games_notice()
            playerdb = WebServer._take_playerdb_notice()
        if payload is not None:
            WebServer._send_deltas(payload)
        WebServer._run_after_deltas(after)
        WebServer._send_held_notices(notices)
        WebServer._send_follow_notices(follows)
        WebServer._send_battle_format_notice(battleFormat)
        WebServer._send_status_notice(status)
        WebServer._send_games_notice(games)
        WebServer._send_playerdb_notice(playerdb)

    @staticmethod
    def _after_pending_deltas(fn):
        """Run `fn()` once the deltas queued so far have gone out: on the
        flusher, right after it sends the open batch -- which goes out now,
        without waiting out its window -- or here and now while no flusher
        runs (before start(), after stop()).

        For a send that must follow those deltas on the socket (ADR-005
        S3f-4 review): the full state of a game change carries revision
        R+1, and sent ahead of the R+1 delta still waiting in the batch it
        would reach every client first. One sender thread keeps the order.
        Queues and notifies only, like on_program_state_update."""
        with WebServer._delta_cond:
            if WebServer._delta_running:
                WebServer._delta_after.append(fn)
                now = WebServer._delta_clock()
                if WebServer._delta_due is None or WebServer._delta_due > now:
                    WebServer._delta_due = now
                WebServer._delta_cond.notify_all()
                return
        WebServer._run_after_deltas([fn])

    @staticmethod
    def _take_after_deltas():
        """What waited for the batch just taken. Called holding
        _delta_cond."""
        after = WebServer._delta_after
        WebServer._delta_after = []
        return after

    @staticmethod
    def _run_after_deltas(after):
        # Outside the lock, like a send.
        for fn in after:
            try:
                fn()
            except Exception:
                logger.error(traceback.format_exc())

    @staticmethod
    def _take_pending_deltas():
        """Close the open batch and return its payload (None when nothing is
        pending). Called holding _delta_cond."""
        WebServer._delta_due = None
        if not WebServer._delta_pending:
            return None
        # Emit both `revision` (canonical) and `delta_index` (legacy
        # alias) so old OBS templates / not-yet-rebuilt clients keep
        # working (Design.md §3.2.3 R-Sync-6).
        payload = {
            'revision': WebServer._delta_pending_revision,
            'delta_index': WebServer._delta_pending_revision,
            'first_revision': WebServer._delta_pending_first_revision,
            'delta': WebServer._delta_pending,
        }
        WebServer._delta_pending = []
        WebServer._delta_pending_revision = -1
        WebServer._delta_pending_first_revision = -1
        WebServer._delta_last_flush_ts = WebServer._delta_clock()
        return payload

    @staticmethod
    def _send_deltas(payload):
        # Outside the lock: the send can block on a slow client, and the
        # writers queueing behind it may hold StateManager.lock.
        try:
            WebServer.ws_emit('program_state_update', payload)
        except TypeError:
            logger.warning("Unserializable program state update")
            # The full state may hold the same unserializable value: a
            # second TypeError here must not leave the flusher thread.
            try:
                WebServer.ws_program_state()
            except Exception:
                logger.error(traceback.format_exc())
        except Exception:
            logger.error(traceback.format_exc())

    # Whether connect_state has connected the two channels.
    _stateConnected = False

    @staticmethod
    def connect_state():
        """Connect the state's two revision-carrying channels -- the deltas
        (state_updated) and the big changes (state_big_change) -- to the
        flusher, always queued to the main thread (WebServer() calls this
        once).

        A batch is the rows of its arrivals in arrival order, from the first
        arrival's revision to the highest (on_program_state_update), and a
        client applies it as one contiguous run of revisions. So the
        arrivals have to come in revision order, and the bridge's
        AutoConnection does not keep it: a write on the main thread reached
        the flusher at once, while a write on any other thread (a request
        thread, a job) was queued behind whatever the main thread was doing.
        A set load showed it: the load's clear (revision R, the request
        thread) reached the flusher after the fetched set the main thread
        applied (R+1), in the same batch, and a client whose full state fell
        inside the batch's range applied the clear over the set for good --
        players blank, score 0-0, the new round. Queued from every thread,
        every arrival is posted inside the save cycle that numbers it
        (SaveState notifies under StateManager.lock), and the main thread
        runs them in that order.

        Still through the bridge rather than the core channels: its
        Signal(dict) hands the flusher a copy of the payload, not
        references into the state. The main thread runs the handlers from
        its event loop, as it already did for every write off it; they
        still only queue and notify.

        The delay this costs: while the main thread is not back in its event
        loop, no write's delta reaches the flusher, the main thread's own
        included (the order is never inverted; everything is late together).
        What is still queued when stop() runs, because the main thread did
        not return to its event loop before it, is not in the last batch.
        Idempotent: the connection is made once (_stateConnected)."""
        if WebServer._stateConnected:
            return
        bridge = StateManagerBridge.instance
        bridge.state_updated.connect(
            WebServer.on_program_state_update,
            Qt.ConnectionType.QueuedConnection)
        bridge.state_big_change.connect(
            WebServer.on_big_change, Qt.ConnectionType.QueuedConnection)
        WebServer._stateConnected = True

    @staticmethod
    def disconnect_state():
        """The reverse of connect_state (tests; the server itself keeps the
        connection for the life of the process)."""
        if not WebServer._stateConnected:
            return
        WebServer._stateConnected = False
        bridge = StateManagerBridge.instance
        for signal, handler in (
                (bridge.state_updated, WebServer.on_program_state_update),
                (bridge.state_big_change, WebServer.on_big_change)):
            try:
                signal.disconnect(handler)
            except Exception:
                pass

    def on_program_state_update(changes):
        if not changes:
            return

        delta = changes.get('delta') or []
        # Prefer `revision` (Design.md §3.2.3) and fall back to legacy
        # `delta_index` so this stays compatible with older payloads.
        rev = changes.get('revision', changes.get('delta_index', -1))

        # Queues and notifies only: this can run under StateManager.lock
        # (pitfalls #17), and the flusher never holds _delta_cond
        # while it sends, so nothing here waits on another thread.
        with WebServer._delta_cond:
            if not WebServer._delta_running:
                return
            was_empty = not WebServer._delta_pending
            WebServer._delta_pending.extend(delta)
            if was_empty:
                WebServer._delta_pending_first_revision = rev
            if rev > WebServer._delta_pending_revision:
                WebServer._delta_pending_revision = rev

            if WebServer._delta_due is None:
                # Leading-edge flush: a delta arriving after a quiet period
                # (>= 50ms since the last flush) goes out immediately, so a
                # single operation (score +1 etc.) is not held back by the
                # debounce. Bursts keep the adaptive trailing debounce and
                # the large-burst path (100+ -> 200ms, R-Sync-10) unchanged.
                # The window is fixed here: what arrives while it is open
                # joins it without moving it.
                now = WebServer._delta_clock()
                quiet = (now - WebServer._delta_last_flush_ts) >= 0.05
                if was_empty and quiet:
                    interval = 0.0
                else:
                    interval = WebServer._adaptive_debounce_sec(
                        len(WebServer._delta_pending))
                WebServer._delta_due = now + interval
                WebServer._delta_cond.notify_all()

    def on_big_change(message=None):
        """A wholesale change (state_big_change: a save cycle whose delta
        is over 100 rows): every client gets the full state.

        Through the flusher (_after_pending_deltas): it sends the batch it
        has open first, then the full state, outside StateManager.lock --
        GetFullState's copy and the send to every connection, which can
        block on a slow client, the way _send_deltas keeps them out of it.
        Sent from here instead, it overtook the deltas still waiting in that
        batch. While no flusher runs (before start(), after stop(): the
        launch's LoadState among them), _after_pending_deltas sends it here
        and now, as before.

        Queues and notifies only under _delta_cond, so it may be called
        holding StateManager.lock (SaveState notifies inside it, pitfalls
        #17). The bridge queues it to the main thread behind the deltas
        published before it (connect_state)."""
        WebServer._after_pending_deltas(WebServer.ws_program_state)

    # ── The pending values' notice (ADR-005 S4u) ─────────────────────
    # `scoreboard_pending` {board, dirty} tells a client that a held board's
    # live values changed; the values themselves are read back with GET
    # /api/v1/scoreboards/{n}/pending. A notice carries no value, so there is
    # no second stream of values to keep in step with that answer, and nothing
    # to reorder: every write is told after it is made, so the answer to a GET
    # started after the last notice has them all.
    #
    # One flusher, one socket order: the notices go out with the batch, after
    # its deltas, and a burst of edits makes one notice per board per window.
    # `dirty` is read when it is sent, as the board reads it on
    # held_dirty_changed: a queued notification can be older than the state.
    # The deltas' own schedule is not touched: a notice's quiet spell is its
    # own, and a flush with notices only is not a flush of deltas
    # (_delta_last_flush_ts). A notice's window is shared, though: a delta
    # that arrives while one is open joins it, so it goes up to 50 ms later
    # than its leading edge would have sent it, or earlier than its own
    # debounce would have.

    @staticmethod
    def on_held_change(prefix, dirty=None):
        """held_state_updated / held_dirty_changed of a board. Queues and
        notifies only, like on_program_state_update: both are told inside a
        held cycle, under StateManager.lock (pitfalls #17)."""
        parts = str(prefix).split(".")
        if len(parts) != 2 or parts[0] != "score" or not parts[1].isdigit():
            return
        with WebServer._delta_cond:
            if not WebServer._delta_running:
                return
            WebServer._held_notices.add(int(parts[1]))
            if WebServer._delta_due is None:
                now = WebServer._delta_clock()
                quiet = (now - WebServer._held_notice_ts) >= 0.05
                WebServer._delta_due = now if quiet else (
                    now + WebServer._adaptive_debounce_sec(0))
                WebServer._delta_cond.notify_all()

    @staticmethod
    def _take_held_notices():
        """The boards to tell about in this flush. Called holding
        _delta_cond."""
        notices = WebServer._held_notices
        if notices:
            WebServer._held_notices = set()
            WebServer._held_notice_ts = WebServer._delta_clock()
        return notices

    @staticmethod
    def _send_held_notices(boards):
        # Outside _delta_cond, like a send. To the connections that may read
        # the pending values (the rooms of the player DB; the route is guarded
        # the same way): a notice is of no use to any other.
        #
        # The flag is peeked, not read under StateManager.lock: this thread
        # sends every client's deltas, and must not stop behind a save cycle.
        # It can be a moment old and that is enough: `dirty` is a cue carrying
        # no value, and whatever changes it is told again after the change, so
        # the next notice has it. What a client draws comes from the GET.
        for board in sorted(boards):
            try:
                WebServer.ws_emit(
                    'scoreboard_pending',
                    {'board': board,
                     'dirty': StateManager.PeekPendingChanges(f"score.{board}")},
                    to=WebServer._ws_trusted_rooms())
            except Exception:
                logger.error(traceback.format_exc())

    # ── What a board follows' notice (ADR-005 S4v) ───────────────────
    # `scoreboard_follow` {board}: the station, the poll or the kept set length
    # of a board changed (SetFollowService.changes); GET
    # /api/v1/scoreboards/{n}/follow reads them.
    # As the notice above: no value, so nothing to keep in step and nothing to
    # reorder, sent by the one flusher after the batch's deltas. To everyone: the
    # route is READ. Not debounced: an operator's action or a load starts it,
    # one at a time, and a board's several in one flush are one notice.

    @staticmethod
    def on_follow_change(board):
        """StateManagerBridge.follow_changed. Queues and notifies only: it can
        be told where the board's operations run, possibly under
        StateManager.lock (pitfalls #17)."""
        with WebServer._delta_cond:
            if not WebServer._delta_running:
                return
            WebServer._follow_notices.add(int(board))
            if WebServer._delta_due is None:
                WebServer._delta_due = WebServer._delta_clock()
                WebServer._delta_cond.notify_all()

    @staticmethod
    def _take_follow_notices():
        """The boards to tell about in this flush. Called holding
        _delta_cond."""
        notices = WebServer._follow_notices
        if notices:
            WebServer._follow_notices = set()
        return notices

    @staticmethod
    def _send_follow_notices(boards):
        # Outside _delta_cond, like a send.
        for board in sorted(boards):
            try:
                WebServer.ws_emit('scoreboard_follow', {'board': board})
            except Exception:
                logger.error(traceback.format_exc())

    # ── The battle format's notice (ADR-005 S4z) ─────────────────────
    # `battle_format` {}: the battle format changed (AutonaActions
    # .SetBattleFormat's battleFormatChanges, which a switch to the format in
    # force does not notify); GET /api/v1/battle-format reads it. As the
    # follow's notice: no value, sent by the one flusher after the batch's
    # deltas and the other notices, to everyone (the route is READ), not
    # debounced, several in one flush are one notice. S4x decided against a
    # notice ("the format is a setting"); the React SCORE page shows the
    # format's board and has to follow a switch made elsewhere (the sidebar,
    # another client, a hotkey), so S4z adds this one.

    @staticmethod
    def on_battle_format_change(_fmt=None):
        """StateManagerBridge.battle_format_changed. Queues and notifies
        only, like on_follow_change: a switch is told on whichever thread
        made it."""
        with WebServer._delta_cond:
            if not WebServer._delta_running:
                return
            WebServer._battle_format_notice = True
            if WebServer._delta_due is None:
                WebServer._delta_due = WebServer._delta_clock()
                WebServer._delta_cond.notify_all()

    @staticmethod
    def _take_battle_format_notice():
        """Whether to tell about the format in this flush. Called holding
        _delta_cond."""
        notice = WebServer._battle_format_notice
        WebServer._battle_format_notice = False
        return notice

    @staticmethod
    def _send_battle_format_notice(notice):
        # Outside _delta_cond, like a send.
        if not notice:
            return
        try:
            WebServer.ws_emit('battle_format', {})
        except Exception:
            logger.error(traceback.format_exc())

    # ── What the app is busy with (ADR-005 S-final SF-2) ─────────────
    # `status` {"revision", "jobs"}: core's StatusService changed (a
    # start.gg fetch, the game asset load, a provider job; what the
    # desktop's footer shows). Unlike the notices above it carries the
    # value, StatusService.Snapshot() read when it is sent -- the latest,
    # however many changes the flush took in: progress ticks come quickly,
    # and a cue would make every client ask GET /api/v1/status for each.
    # Its `revision` grows on every change, so a reader keeps the newer of
    # an answer and an event. A new connection gets one at once (ws_connect).
    # Sent by the one flusher after the batch's deltas and the other notices,
    # to everyone (the route is READ: codes and counts, a game's codename).
    # A burst (the asset load's progress) makes one per window, the way a
    # board's pending notices do: its quiet spell is its own
    # (_status_notice_ts), and its window is shared with the deltas.

    @staticmethod
    def on_status_change():
        """StateManagerBridge.status_changed. Queues and notifies only,
        like on_battle_format_change: it is told on the reporting thread,
        possibly under the game catalog's writer lock."""
        with WebServer._delta_cond:
            if not WebServer._delta_running:
                return
            WebServer._status_notice = True
            if WebServer._delta_due is None:
                now = WebServer._delta_clock()
                quiet = (now - WebServer._status_notice_ts) >= 0.05
                WebServer._delta_due = now if quiet else (
                    now + WebServer._adaptive_debounce_sec(0))
                WebServer._delta_cond.notify_all()

    @staticmethod
    def _take_status_notice():
        """Whether to send the status in this flush. Called holding
        _delta_cond."""
        notice = WebServer._status_notice
        if notice:
            WebServer._status_notice = False
            WebServer._status_notice_ts = WebServer._delta_clock()
        return notice

    @staticmethod
    def _send_status_notice(notice):
        # Outside _delta_cond, like a send.
        if not notice:
            return
        try:
            WebServer.ws_emit('status', StatusService.Snapshot())
        except Exception:
            logger.error(traceback.format_exc())

    # ── The game list's notice (ADR-005 S-final SF-3a) ───────────────
    # `games_changed` {}: the game list was scanned again (a game's assets
    # imported, a rescan), so what GET /api/v1/games answers may have
    # changed; a page that shows the list reads it again. `games` is taken
    # (the request / answer event of the full list), hence the name. As the
    # battle format's notice: no value, sent by the one flusher after the
    # batch's deltas and the other notices, to everyone (the route is
    # READ), not debounced, several scans in one flush are one notice. Told
    # by the bridge's games_scanned (core's GameLoader.scanned, connected by
    # bootstrap.wire_web_server in both shells; the shells' onLoadAssets /
    # gamesScanned until ADR-005 S-final SF-6c): emitted from the scan job,
    # a Qt signal connected to this plain function arrives queued on the
    # main thread. Queued under _delta_cond, so it is safe on any thread.

    @staticmethod
    def on_games_change(*_args):
        """The shell's "the games were scanned". Queues and notifies only,
        like on_battle_format_change."""
        with WebServer._delta_cond:
            if not WebServer._delta_running:
                return
            WebServer._games_notice = True
            if WebServer._delta_due is None:
                WebServer._delta_due = WebServer._delta_clock()
                WebServer._delta_cond.notify_all()

    @staticmethod
    def _take_games_notice():
        """Whether to tell about the game list in this flush. Called
        holding _delta_cond."""
        notice = WebServer._games_notice
        WebServer._games_notice = False
        return notice

    @staticmethod
    def _send_games_notice(notice):
        # Outside _delta_cond, like a send.
        if not notice:
            return
        try:
            WebServer.ws_emit('games_changed', {})
        except Exception:
            logger.error(traceback.format_exc())

    # ── The player DB's notice ───────────────────────────────────────
    # `playerdb_changed` {}: what the `playerdb` event answers (and GET
    # /playerdb, /api/v1/players, /api/v1/players/entrants) may have
    # changed. No value, sent by the one flusher after the other notices,
    # not debounced, several changes in one flush are one notice -- as the
    # game list's, but only to the connections let in to read the DB. Until
    # 2026-12 every change sent them the whole DB (some 700 KB for 2,500
    # players) from the main thread, whatever page they showed. Told by
    # AutonaPlayerDB.signals.db_updated (bootstrap.wire_web_server).

    @staticmethod
    def on_playerdb_change():
        """The player DB changed. Queues and notifies only, like
        on_games_change."""
        with WebServer._delta_cond:
            if not WebServer._delta_running:
                return
            WebServer._playerdb_notice = True
            if WebServer._delta_due is None:
                WebServer._delta_due = WebServer._delta_clock()
                WebServer._delta_cond.notify_all()

    @staticmethod
    def _take_playerdb_notice():
        """Whether to tell about the player DB in this flush. Called
        holding _delta_cond."""
        notice = WebServer._playerdb_notice
        WebServer._playerdb_notice = False
        return notice

    @staticmethod
    def _send_playerdb_notice(notice):
        # Outside _delta_cond, like a send.
        if not notice:
            return
        try:
            WebServer.ws_emit(
                'playerdb_changed', {}, to=WebServer._ws_trusted_rooms())
        except Exception:
            logger.error(traceback.format_exc())

    @staticmethod
    def _run_delta_flusher(generation):
        """The flusher thread: send each batch when it is due, and the one
        still open when stop() asks it to finish.

        `generation` is the token its start() set. Every pass checks it, and
        takes the batch, under one hold of _delta_cond: once a later start()
        has set another (stop() gave up on this one, stuck in a send), this
        one returns without touching a batch -- they are the new flusher's.
        """
        cond = WebServer._delta_cond
        dueNow = False
        while True:
            with cond:
                if WebServer._delta_generation is not generation:
                    return
                running = WebServer._delta_running
                if running and not dueNow:
                    if WebServer._delta_due is None:
                        cond.wait()
                        continue
                    remaining = WebServer._delta_due - WebServer._delta_clock()
                    if remaining > 0:
                        # Only stop() (or a later start()) or a send waiting
                        # for the batch (_after_pending_deltas, which makes
                        # it due now) wakes this early: an arrival that
                        # joins the open batch does not notify. Timed out =
                        # due, whatever the clock's resolution says.
                        dueNow = not cond.wait(remaining)
                        continue
                # Due -- or stopping: then the open batch goes out at once,
                # the way the old Timer still sent it after stop().
                dueNow = False
                payload = WebServer._take_pending_deltas()
                after = WebServer._take_after_deltas()
                notices = WebServer._take_held_notices()
                follows = WebServer._take_follow_notices()
                battleFormat = WebServer._take_battle_format_notice()
                status = WebServer._take_status_notice()
                games = WebServer._take_games_notice()
                playerdb = WebServer._take_playerdb_notice()
            # Each send catches its own failures; this is the backstop. A
            # flusher that died here would leave _delta_running set, and
            # every later batch would queue up with nobody to send it.
            try:
                if payload is not None:
                    WebServer._send_deltas(payload)
                WebServer._run_after_deltas(after)
                WebServer._send_held_notices(notices)
                WebServer._send_follow_notices(follows)
                WebServer._send_battle_format_notice(battleFormat)
                WebServer._send_status_notice(status)
                WebServer._send_games_notice(games)
                WebServer._send_playerdb_notice(playerdb)
            except Exception:
                logger.error(traceback.format_exc())
            if not running:
                return

    def _start_delta_flusher(self):
        """Start the flusher (start()). Only one runs in the process."""
        with WebServer._delta_cond:
            if WebServer._delta_thread is not None:
                return
            # A fresh queue: anything left is a batch a flusher stop() gave
            # up on did not get to, from before this start() -- dropped like
            # every delta outside start() .. stop(). What waited for that
            # batch (_after_pending_deltas: a game change's full state) is
            # kept and goes out first, at once: the deltas it waited for are
            # gone, and the full state it sends covers them (ADR-005 S3f-4
            # review; it was dropped too).
            WebServer._delta_pending = []
            WebServer._delta_pending_revision = -1
            WebServer._delta_pending_first_revision = -1
            WebServer._held_notices = set()
            WebServer._follow_notices = set()
            WebServer._battle_format_notice = False
            WebServer._status_notice = False
            WebServer._games_notice = False
            WebServer._playerdb_notice = False
            WebServer._delta_due = (
                WebServer._delta_clock() if WebServer._delta_after else None)
            generation = object()
            WebServer._delta_generation = generation
            WebServer._delta_running = True
            WebServer._delta_owner = self
            # Daemon, like the server thread: a server never stopped (a
            # crash, a test) cannot keep the process alive.
            WebServer._delta_thread = threading.Thread(
                target=WebServer._run_delta_flusher, args=(generation,),
                name="AutonaWebServerDeltas", daemon=True)
            WebServer._delta_thread.start()

    def _stop_delta_flusher(self, timeout: float) -> bool:
        """Stop taking deltas, send the open batch at once and join the
        flusher for up to `timeout` seconds (stop()). True when it is gone,
        or when this server did not start it."""
        with WebServer._delta_cond:
            thread = WebServer._delta_thread
            if thread is None or WebServer._delta_owner is not self:
                return True
            WebServer._delta_running = False
            WebServer._delta_cond.notify_all()
        thread.join(timeout)
        with WebServer._delta_cond:
            if WebServer._delta_thread is thread:
                WebServer._delta_thread = None
                WebServer._delta_owner = None
        if thread.is_alive():
            logger.warning(
                f"web server delta flusher still sending after {timeout}s")
            return False
        return True

    # ── SocketIO handlers that are also referenced by name ───────────
    # These two are registered on the socketio server by _build_web_app() and
    # WebRoutes/Legacy.py, but they cannot live there as closures: each is additionally reached
    # through a name -- WebServer.ws_program_state() internally and from
    # on_big_change, and ws_get_characters from ws_game_changed below.
    # Keeping them as plain class-body functions preserves that access.
    def ws_program_state(message=None):
        WebServer.ws_emit('program_state', WebOps.program_state())

    def ws_get_characters(message):
        WebServer.ws_emit('characters', WebOps.get_characters(), json=True)

    def ws_game_changed(message=None):
        """A game was loaded: every client gets the full state and the new
        character list, in that order. On the bridge's game_loaded (core's
        GameLoader.loaded; bootstrap.wire_web_server, both shells), queued
        to the main thread (ADR-005 S-final SF-6c: the shells' onLoad /
        gameChanged until then, and the desktop relayed it through the
        window's GameChanged until SF-6b).

        Sent once what is written is published, and after its delta
        (ADR-005 S3f-4 review), which a full state carrying those writes
        and revision R+1 must not overtake: WhenPublished waits for an open
        cycle -- a cycle another thread holds open (the next load's, on rapid
        switching) still delays the publish; the last block to close
        publishes, on its thread -- and the push then goes back to the main
        thread (GuiExecutor.later) before it queues for the flusher
        (_after_pending_deltas, which sends it after the deltas queued so
        far). A publish on any thread queues its delta to the main
        thread (connect_state: the bridge's state_updated, emitted inside
        the publish, before the WhenPublished callbacks run), so the push
        lands behind it. Queued for the flusher straight from the closing
        thread, it went out ahead of that delta: the full state at the new
        revision, then its delta (ADR-005 S-final SF-6c review).
        Never waited for: the callback may run inside StateManager.lock
        (pitfalls #17)."""
        def push():
            WebServer.ws_program_state()
            WebServer.ws_get_characters(None)

        def queue():
            WebServer._after_pending_deltas(push)

        StateManager.WhenPublished(
            lambda: AutonaQtHelper.gui_executor.later(queue))

    # Don't override the QObject emit() method
    def ws_emit(event, *args, **kwargs):
        # flask_socketio doesn't know how to broadcast things outside the context
        # of a flask request. But since we're potentially broadcasting state changes
        # that don't originate from a request, we can handle both cases transparently
        # here.
        if flask.has_request_context():
            flask_socketio.emit(event, *args, **kwargs)
        else:
            # socketio.emit() doesn't know about the json parameter.
            if 'json' in kwargs:
                del kwargs['json']
            WebServer.socketio.emit(event, *args, **kwargs)

    # ── Operations this shell cannot run (ADR-005 S3c / S3e-9) ────────

    @staticmethod
    def UnavailableBody(error=None):
        """The 503 body, in the /api/v1 error shape (WebAccess.ErrorBody)."""
        message = getattr(error, "message", None) or WebOps.NOT_AVAILABLE_MESSAGE
        return {"ok": False,
                "error": {"code": "UNAVAILABLE", "message": message}}

    @staticmethod
    def _legacy_body_too_large():
        """None when the legacy POST's body is within LEGACY_MAX_BODY; the
        413 answer otherwise. As /api/v1's write_op: a Content-Length over
        the limit is read to its end and dropped unparsed (_over_limit); a
        body without one (chunked) is read with the request's limit set
        just past LEGACY_MAX_BODY, so no more than that is held. The body
        read here is cached: the handler's get_data / get_json read it
        again as before."""
        from .ApiV1.Base import _over_limit
        if not _over_limit(LEGACY_MAX_BODY):
            request.max_content_length = LEGACY_MAX_BODY + 1
            try:
                if len(request.get_data()) <= LEGACY_MAX_BODY:
                    return None
            except RequestEntityTooLarge:
                pass
        from .ApiV1.Base import payload_too_large
        return payload_too_large(LEGACY_MAX_BODY)

    @staticmethod
    def InvalidBody(error):
        """The 400 body for WebOps.InvalidInput, in the same error shape."""
        return {"ok": False,
                "error": {"code": "INVALID_ARGUMENT",
                          "message": error.message}}

    @staticmethod
    def _ws_unavailable(event, handler):
        """``handler`` answering NotAvailable with the 503 body as the
        event's ack (ws_on) -- python-socketio sends a handler's return
        value to the client's callback, as for _ws_guard's refusals."""
        @functools.wraps(handler)
        def served(*args):
            try:
                return handler(*args)
            except WebOps.NotAvailable as error:
                logger.debug(
                    f"webserver: Socket.IO event {event!r} is not available "
                    "in this shell")
                return WebServer.UnavailableBody(error)
        return served

    # ── Access guard (ADR-005 S3a) ───────────────────────────────────
    # The policy is src/core/WebAccess.py; these only feed it the request.
    # Kept on the class next to the Designer guards below.

    # Where a Socket.IO connection's verdict is kept: in its environ, which
    # python-socketio keeps for the connection's lifetime and hands back as
    # flask.request.environ for each of its events -- so it goes away with
    # the connection, no disconnect handler needed.
    WS_GRANT_KEY = "autona.ws_grant"
    WS_REFUSAL_KEY = "autona.ws_refusal"
    # The rooms told that the player DB changed: connections let in without a
    # token (loopback, this server's own page) and those let in with the
    # current token. A regenerated token starts a new room, so connections
    # that proved the old one stop receiving it.
    WS_AMBIENT_ROOM = "autona:trusted"

    _refusals = WebAccess.RefusalLog()
    # Separate logs: a flood of missing files must not push real refusals
    # out of _refusals' bounded memory.
    _missing = WebAccess.RefusalLog()
    _ws_errors = WebAccess.RefusalLog()
    # This PC's LAN addresses: a request from one of them is from this PC,
    # and a page under one of them is this server's own (OwnOrigins). Looked
    # up on first use and kept (an address that appears later is not one).
    _lan_hosts = None

    @staticmethod
    def _ws_token_room(generation):
        return f"autona:token:{generation}"

    @staticmethod
    def _ws_trusted_rooms():
        return [WebServer.WS_AMBIENT_ROOM,
                WebServer._ws_token_room(WebAccess.TokenGeneration())]

    @staticmethod
    def _local_addresses():
        if WebServer._lan_hosts is None:
            WebServer._lan_hosts = GetLocalIPs()
        return WebServer._lan_hosts

    @staticmethod
    def _from_preview():
        """Whether the current request / connection arrived on the preview
        listener (PreviewGate; ADR-005 S-final SF-8a)."""
        return PreviewGate.Marked(request.environ)

    @staticmethod
    def _authorize(auth=None):
        """WebAccess.Authorize() for the current request / connection."""
        # Never for the preview listener's (ADR-005 S-final SF-8a): its
        # SERVER_PORT is that port, and OwnOrigins() of it would make its
        # pages this server's own. The guards refuse it before this; this
        # keeps any other caller from asking.
        if WebServer._from_preview():
            return None, WebAccess.PREVIEW_ONLY
        localAddresses = WebServer._local_addresses()
        # SERVER_PORT is the port the server listens on (not the client's
        # Host header, which is checked against it): what this server's own
        # pages have as their origin.
        return WebAccess.Authorize(
            remoteAddr=request.remote_addr,
            tokens=WebAccess.SuppliedTokens(request.headers, request.args, auth),
            origin=request.headers.get("Origin"),
            fetchSite=request.headers.get("Sec-Fetch-Site"),
            host=request.headers.get("Host"),
            ownOrigins=WebAccess.OwnOrigins(
                request.environ.get("SERVER_PORT"), localAddresses),
            localAddresses=localAddresses,
            forwarded=WebAccess.IsForwarded(request.headers),
        )

    @staticmethod
    def _log_refusal(key, what, refusal, because=None):
        # The path only, never the query string: it may hold the token.
        message = (f"webserver: refused {what} from {request.remote_addr}: "
                   f"{refusal.reason}")
        if because:
            message += f" ({because})"
        if WebServer._refusals.First(key):
            logger.warning(message)
        else:
            logger.debug(message)

    # Asked for by browsers and tools on their own, not by a layout: a
    # refusal of these is not worth a warning.
    _QUIET_STATIC = ("favicon.ico", ".well-known/")

    @staticmethod
    def _log_static_refusal(filename):
        message = (f"webserver: not serving {filename!r} to "
                   f"{request.remote_addr} (outside the served folders)")
        folded = filename.replace("\\", "/").lstrip("/").lower()
        if folded.startswith(WebServer._QUIET_STATIC):
            logger.debug(message)
        elif WebServer._refusals.First(("static", filename.lower())):
            logger.warning(message)
        else:
            logger.debug(message)

    @staticmethod
    def _log_missing_static(filename):
        message = (f"webserver: {filename!r} not found "
                   f"(requested by {request.remote_addr})")
        folded = filename.replace("\\", "/").lstrip("/").lower()
        if folded.startswith(WebServer._QUIET_STATIC):
            logger.debug(message)
        elif WebServer._missing.First(filename.lower()):
            logger.warning(message)
        else:
            logger.debug(message)

    @staticmethod
    def _guard_http_request():
        """None to let the request through, else the refusal to send.

        Only WRITE / PLAYERDB / THIS_PC / SHELL endpoints are checked. A
        preflight (OPTIONS) passes: it carries no token and runs no handler.
        An unmatched URL (endpoint None) is left to Flask's 404 / 405.

        The preview listener's requests come first and never reach
        Authorize (ADR-005 S-final SF-8a): served only when
        WebAccess.PreviewServes says so, every other one -- a preflight, an
        unmatched URL, a write with the token -- refused.

        Then, on this server's own port, a request for its response in
        another page's frame (WebAccess.FramedElsewhere: a preview's frame
        navigated here, a frame a layout made) is refused, whatever it asks
        for -- a file, a page, an unmatched URL (the SF-8a review).
        """
        if WebServer._from_preview():
            return WebServer._guard_preview_request()
        framed = WebServer._guard_framed_request()
        if framed is not None:
            return framed
        if request.method == "OPTIONS" or request.endpoint is None:
            return None
        access = WebAccess.RouteAccess(request.endpoint)
        if access not in WebAccess.GUARDED:
            return None
        grant, refusal = WebServer._authorize()
        because = None
        if access == WebAccess.THIS_PC and grant != WebAccess.GRANT_AMBIENT:
            # One answer to all of them; the log keeps what kept this from being
            # this PC's own request (or that a token let it past the rest).
            because = refusal.reason if refusal else "token"
            refusal = WebAccess.THIS_PC_ONLY
        if access == WebAccess.SHELL:
            # The same, and the shell's secret too (ADR-005 S-final SF-4a).
            # The log names what was missing, never the header's value.
            because = WebAccess.ShellRefusalReason(
                grant, refusal, request.headers.get("Sec-Fetch-Site"),
                request.headers.get(WebAccess.SHELL_HEADER),
                endpoint=request.endpoint,
                archiveEditor=request.headers.get(WebAccess.ARCHIVE_HEADER))
            if because is not None:
                refusal = WebAccess.SHELL_ONLY
        if refusal is None:
            return None
        WebServer._log_refusal(
            (request.endpoint, request.remote_addr, refusal.reason, because),
            f"{request.method} {request.path}", refusal, because)
        response = jsonify(WebAccess.ErrorBody(refusal))
        response.status_code = refusal.status
        if refusal.status == 401:
            response.headers["WWW-Authenticate"] = 'Bearer realm="Autona"'
        return response

    @staticmethod
    def _guard_preview_request():
        """None when the preview listener serves the current request, else
        the 403 to send (WebAccess.PREVIEW_ONLY), token or not."""
        filename = (request.view_args or {}).get("filename")
        if WebAccess.PreviewServes(request.endpoint, request.method, filename):
            return None
        refusal = WebAccess.PREVIEW_ONLY
        WebServer._log_refusal(
            ("preview", request.endpoint, request.method),
            f"{request.method} {request.path} on the preview listener",
            refusal)
        response = jsonify(WebAccess.ErrorBody(refusal))
        response.status_code = refusal.status
        return response

    # The Sec-Fetch-Site values named in the log; anything else is "other".
    _FETCH_SITES = ("same-site", "cross-site")

    @staticmethod
    def _guard_framed_request():
        """None, else the 403 for a request asking for this server's response
        in another page's frame (WebAccess.FRAMED_ELSEWHERE): token or not,
        and itself shown in no frame (WebAccess.REFUSED_FRAME_POLICY)."""
        site = request.headers.get("Sec-Fetch-Site")
        if not WebAccess.FramedElsewhere(
                request.headers.get("Sec-Fetch-Dest"), site):
            return None
        refusal = WebAccess.FRAMED_ELSEWHERE
        site = site.strip().lower()
        site = site if site in WebServer._FETCH_SITES else "other"
        WebServer._log_refusal(
            ("framed", request.remote_addr, site),
            f"{request.method} {request.path} in a frame", refusal,
            f"Sec-Fetch-Site {site}")
        response = jsonify(WebAccess.ErrorBody(refusal))
        response.status_code = refusal.status
        response.headers["Content-Security-Policy"] = (
            WebAccess.REFUSED_FRAME_POLICY)
        return response

    @staticmethod
    def _authorize_ws_connection(auth):
        """Record what a new Socket.IO connection may do (see ws_connect).

        Every connection is accepted and receives the state. One that
        Authorize lets in also gets the guarded events and the player DB
        notice; any other is read-only, and _ws_guard refuses its writes.
        """
        if WebServer._from_preview():
            # A preview's layout (ADR-005 S-final SF-8a): it reads the state
            # like any overlay, and writes nothing, token or not. No trusted
            # room: neither the player DB nor the pending notices.
            request.environ[WebServer.WS_GRANT_KEY] = None
            request.environ[WebServer.WS_REFUSAL_KEY] = WebAccess.PREVIEW_ONLY
            logger.debug(
                f"webserver: Socket.IO connection from {request.remote_addr} "
                "on the preview listener is read-only")
            return
        # Read before authorizing: if the token is regenerated meanwhile, the
        # grant carries the old generation and fails closed. A connection that
        # qualifies without the token gets the ambient grant even when it
        # also sent the token (Authorize), so regenerating does not cut off
        # this PC's own pages -- only the token was keeping the others in.
        generation = WebAccess.TokenGeneration()
        grant, refusal = WebServer._authorize(
            auth if isinstance(auth, dict) else None)
        environ = request.environ
        if grant == WebAccess.GRANT_TOKEN:
            environ[WebServer.WS_GRANT_KEY] = (grant, generation)
            flask_socketio.join_room(WebServer._ws_token_room(generation))
        elif grant == WebAccess.GRANT_AMBIENT:
            environ[WebServer.WS_GRANT_KEY] = (grant, None)
            flask_socketio.join_room(WebServer.WS_AMBIENT_ROOM)
        else:
            # Normal for OBS on another PC and for file:// overlays, which
            # only read; their writes are what gets logged (_ws_guard).
            environ[WebServer.WS_GRANT_KEY] = None
            environ[WebServer.WS_REFUSAL_KEY] = refusal
            logger.debug(
                f"webserver: Socket.IO connection from {request.remote_addr} "
                f"is read-only ({refusal.reason})")

    @staticmethod
    def _ws_guard(event, handler):
        """``handler`` behind the connection's verdict (ws_on)."""
        @functools.wraps(handler)
        def guarded(*args):
            grant = request.environ.get(WebServer.WS_GRANT_KEY)
            if WebAccess.GrantStillValid(grant):
                return handler(*args)
            refusal = (request.environ.get(WebServer.WS_REFUSAL_KEY)
                       or WebAccess.TOKEN_REPLACED)
            WebServer._log_refusal(
                ("ws", event, request.remote_addr, refusal.reason),
                f"Socket.IO event {event!r}", refusal)
            # Returned as the event's ack (python-socketio sends a handler's
            # return value to the client's callback), in the v1 error shape.
            return WebAccess.ErrorBody(refusal)
        return guarded

    # Called by the /api/designer/* routes (WebRoutes/Designer.py); kept on the
    # class so the guard has one obvious home next to the rest of the state.
    @staticmethod
    def _authorize_designer_request():
        # Not on the preview listener, whatever it carries (ADR-005 S-final
        # SF-8a; _guard_http_request refuses it there first).
        if WebServer._from_preview():
            abort(403, "Desktop Designer authorization required")
        token = request.headers.get("X-Autona-Designer-Token")
        if not AutonaDesignerService.is_authorized(token, request.remote_addr):
            abort(403, "Desktop Designer authorization required")

    # The pairing code while settings.json could not be read at launch and
    # still cannot be opened (SettingsUnreadable): unknown, none issued.
    _PAIRING_UNKNOWN_MESSAGE = (
        "設定ファイル（user_data/settings.json）を読み込めないため、"
        "ペアリングコードを確認できません。ほかのアプリがファイルを開いて"
        "いないか確認してください。")

    @staticmethod
    def _pairing_unknown():
        return jsonify({"error": WebServer._PAIRING_UNKNOWN_MESSAGE,
                        "reason": "pairing_unavailable"}), 409

    @staticmethod
    def _authorize_designer_import_request():
        """None if the Figma import may go ahead, else the refusal to return.

        403: not this computer, or not a page the plugin runs in. 401: no
        or a wrong pairing code. 429: locked after repeated wrong codes.
        409: the pairing code is unknown (settings.json cannot be opened).
        A preflight carries no code, so it stops after the Origin check.
        Returned, not raised: see the comment on the import route.
        """
        # Not on the preview listener (ADR-005 S-final SF-8a;
        # _guard_http_request refuses it there first).
        if WebServer._from_preview():
            return jsonify({
                "error": "Figma import is not allowed from this page"
            }), 403
        if not AutonaDesignerService.is_loopback(request.remote_addr):
            return jsonify({
                "error": "Figma import is only allowed from this computer"
            }), 403
        origin = request.headers.get("Origin")
        if not AutonaDesignerService.is_import_origin_allowed(origin):
            logger.warning(
                "designer: refused a Figma import from origin {!r}", origin)
            return jsonify({
                "error": "Figma import is not allowed from this page"
            }), 403
        if request.method == "OPTIONS":
            return None
        status, retry_after = AutonaDesignerService.check_import_pairing(
            request.headers.get(AutonaDesignerService.PAIRING_HEADER))
        if status == "locked":
            return jsonify({
                "error": "ペアリングコードの誤りが続いたため、"
                         "Figmaインポートを一時的に停止しています。",
                "reason": "pairing_locked",
                "retryAfter": retry_after,
            }), 429, {"Retry-After": str(retry_after)}
        if status == "missing":
            return jsonify({
                "error": "ペアリングコードがありません。",
                "reason": "pairing_required",
            }), 401
        if status == "unavailable":
            return WebServer._pairing_unknown()
        if status != "ok":
            return jsonify({
                "error": "ペアリングコードが正しくありません。",
                "reason": "pairing_invalid",
            }), 401
        return None

    # ── Serving thread ───────────────────────────────────────────

    def start(self):
        """Start serving on a daemon thread, and the delta flusher beside
        it. Returns immediately.

        Daemon, so a server that is never stopped (a crash, a test) cannot
        keep the process alive; the shells stop it on the way out anyway.
        A second call, or a call after stop(), does nothing.
        """
        with self._serve_lock:
            if self._thread is not None or self._stopping:
                return
            # First, so the deltas of the first requests are taken.
            self._start_delta_flusher()
            self._thread = threading.Thread(
                target=self._Serve, name="AutonaWebServer", daemon=True)
            self._thread.start()

    def _Serve(self):
        # What socketio.run() does in threading mode, minus what only a
        # command-line dev server wants (the banner, .env loading, the
        # reloader's WERKZEUG_SERVER_FD): Flask.run() -> werkzeug's
        # run_simple() -> make_server(threaded=True).serve_forever(). The
        # Socket.IO middleware is already wrapped around app.wsgi_app, and
        # simple-websocket upgrades the WebSocket transport on this server,
        # so the wire behaviour is the same -- but for the end of a
        # WebSocket, which socketio.run() let werkzeug answer with a 500 on
        # the WebSocket's own connection (_MakeListener). Building the server
        # ourselves is what makes it stoppable: serve_forever() returns on
        # shutdown().
        from werkzeug.serving import make_server
        preview = None
        try:
            try:
                server = WebServer._MakeListener(
                    make_server, self.host_name, self.port, self.app)
            except SystemExit as exit_:
                # werkzeug reports a bind failure by printing the OSError to
                # stderr and calling sys.exit(1) -- from this thread that
                # never reached the old `except Exception`, so the failure
                # was silent. The OSError is the exit's context.
                reason = exit_.__context__ or exit_
                raise OSError(
                    f"could not listen on {self.host_name}:{self.port}: "
                    f"{reason}") from None
            # The preview listener (ADR-005 S-final SF-8a), only once this
            # one is up: a server that cannot listen shows no previews.
            preview = self._MakePreviewServer(make_server)
            with self._serve_lock:
                if self._stopping:
                    server.server_close()
                    if preview is not None:
                        preview.server_close()
                    return
                self._server = server
                # What is really bound (the settings take effect on the
                # next start): the Stats Display Settings page's Companion
                # URL is built from it (ADR-005 S4l).
                WebServer._listening = (self.host_name, self.port,
                                        self.listen_lan)
                if preview is not None:
                    self._preview_server = preview
                    self._preview_thread = threading.Thread(
                        target=preview.serve_forever,
                        name="AutonaWebServerPreview", daemon=True)
                    self._preview_thread.start()
                    WebServer._preview_port = preview.server_port
            logger.info(
                f"Web server listening on {self.host_name}:{self.port}")
            if preview is not None:
                logger.info(
                    f"Web server preview listener on "
                    f"{self.host_name}:{preview.server_port} (read-only)")
            server.serve_forever()
        except Exception as e:
            logger.error(traceback.format_exc())
            self._DropPreview(preview)
            with self._serve_lock:
                stopping = self._stopping
            if stopping or self._on_start_failed is None:
                return
            try:
                self._on_start_failed(str(e))
            except Exception:
                logger.opt(exception=True).error(
                    "web server start-failure callback raised")

    @staticmethod
    def _MakeListener(make_server, host, port, app):
        """werkzeug's threaded server for the WSGI app ``app`` on
        ``host``:``port`` -- this server's and the preview listener's alike,
        so the two serve the WebSocket transport the same way: through
        WebSocketHandover and WebServerRequestHandler, which end a WebSocket
        without werkzeug writing a 500 onto its connection."""
        return make_server(host, port, WebSocketHandover(app), threaded=True,
                           request_handler=WebServerRequestHandler)

    def _MakePreviewServer(self, make_server):
        """The preview listener's server (ADR-005 S-final SF-8a), or None.

        Same host as this server (the LAN setting decides both), a port the
        OS picks, every request marked by PreviewGate. None when it cannot
        bind: the pages then show no preview rather than one on this
        server's own origin -- a warning, not a start failure.
        """
        try:
            return WebServer._MakeListener(
                make_server, self.host_name, 0, PreviewGate(self.app))
        except (Exception, SystemExit) as error:
            # werkzeug's bind failure is a SystemExit (see _Serve).
            reason = error.__context__ or error
            logger.warning(
                f"webserver: no preview listener on {self.host_name}: "
                f"{reason}; the pages show no layout previews")
            return None

    # How long _DropPreview waits for the preview listener's thread.
    PREVIEW_DROP_SEC = 5.0

    def _DropPreview(self, preview):
        """Stop and close the preview listener ``preview`` (_MakePreviewServer's,
        or None) after this server's own loop failed: the previews are no use
        without it (the pages, the API), and PreviewPort() must not name a
        port nothing behind which answers for this server. stop() closes it
        instead once it has begun (it took the listener then), so the two never
        both do."""
        if preview is None:
            return
        with self._serve_lock:
            if self._stopping:
                return
            thread = None
            if self._preview_server is preview:
                thread = self._preview_thread
                self._preview_server = None
                self._preview_thread = None
                WebServer._preview_port = None
        # shutdown() waits for serve_forever() to return, so only on a
        # listener whose loop runs (or is about to: its thread is alive).
        if thread is not None and thread.is_alive():
            try:
                preview.shutdown()
            except Exception:
                logger.opt(exception=True).warning(
                    "error stopping the preview listener")
            thread.join(WebServer.PREVIEW_DROP_SEC)
        try:
            preview.server_close()
        except Exception:
            logger.opt(exception=True).warning(
                "error closing the preview listener's socket")

    def stop(self, timeout: float = 10.0) -> bool:
        """Stop serving and wait up to `timeout` seconds for the threads.

        Returns True when the server thread and the delta flusher are gone
        (or never started). Connections already being handled run on
        werkzeug's daemon request threads and are not drained -- the server
        is local, and the process is on its way out (the old terminate() did
        not drain them either: it only killed the accept loop).

        The flusher goes last: the delta batch still open then is sent at
        once rather than at the end of its window -- to the connections
        werkzeug leaves open -- and later deltas are not sent. It gets what
        is left of `timeout`, but at least DELTA_STOP_MIN_SEC, so a server
        that used the whole timeout up does not cost the final batch (stop()
        can then take up to timeout + DELTA_STOP_MIN_SEC). Not to be called
        holding StateManager.lock (the flusher's full-state fallback reads
        the state).

        The preview listener (ADR-005 S-final SF-8a) stops with it, in the
        same timeout: both shutdowns run at once.
        """
        with self._serve_lock:
            self._stopping = True
            server = self._server
            thread = self._thread
            preview = self._preview_server
            previewThread = self._preview_thread
            if WebServer._listening is not None and server is not None:
                WebServer._listening = None
            if preview is not None:
                WebServer._preview_port = None
        deadline = time.monotonic() + timeout
        # shutdown() blocks until serve_forever() has returned; run it on a
        # helper so a wedged loop cannot hold the caller (the window's
        # close) beyond the timeout.
        stoppers = []
        for running in (server, preview):
            if running is None:
                continue
            stopper = threading.Thread(
                target=running.shutdown, name="AutonaWebServerStop",
                daemon=True)
            stopper.start()
            stoppers.append(stopper)
        for stopper in stoppers:
            stopper.join(max(0.0, deadline - time.monotonic()))
        for running in (thread, previewThread):
            if running is not None:
                running.join(max(0.0, deadline - time.monotonic()))
        for running in (server, preview):
            if running is None:
                continue
            try:
                running.server_close()
            except Exception:
                logger.opt(exception=True).warning(
                    "error closing the web server socket")
        stopped = all(
            running is None or not running.is_alive()
            for running in (thread, previewThread))
        if not stopped:
            logger.warning(f"web server thread still alive after {timeout}s")
        flushed = self._stop_delta_flusher(max(
            deadline - time.monotonic(), WebServer.DELTA_STOP_MIN_SEC))
        return stopped and flushed
