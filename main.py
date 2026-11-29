#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# Disable .pyc generation before any package imports so a stale
# __pycache__ can never shadow freshly-edited source files. Was a
# common debugging footgun: Edit tool would rewrite a .py without
# updating its mtime, Python would reuse the cached bytecode, and
# the running app would execute code that no longer matched disk.
import sys
sys.dont_write_bytecode = True

# Reference point for every "STARTUP phase=..." marker. Taken before any
# real work so the elapsed times are measured from process start.
import time
_STARTUP_T0 = time.perf_counter()

# Select the Qt binding BEFORE `from src import Autona` (which imports qtpy):
# qtpy resolves the binding at import time, and its auto-detection prefers
# PyQt over PySide if both are installed.
# PySide6 (LGPL v3) is required because Autona is distributed under MIT;
# PyQt6 (GPL v3) must not be used.
import os
os.environ["QT_API"] = "pyside6"

# Set the Windows AppUserModelID at the EARLIEST possible point — before
# `from src import Autona`, which assembles the app and (via its many
# imports) may lock the process/window identity Windows uses for the taskbar.
# Setting it here ensures the taskbar groups under our identity and uses the
# window icon (the Autona .ico) instead of the generic / host-exe icon.
if sys.platform == "win32":
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "taguyan.Autona")
    except Exception:
        pass

# Refuse to start while the external update helper (apply_update.ps1) is
# mirroring the new version over this very install dir. The helper relaunches
# the app itself when done; starting manually in that window would run a
# half-copied install and, worse, trigger CleanupUpdateLeftovers, which would
# delete the helper's staging dir mid-robocopy and lose the update (happened
# on the v1.3.0 E2E). The helper holds update_in_progress.lock with an
# exclusive share mode; the same check lives in src/AutonaUpdater.py
# (_UpdateInFlight) — duplicated here because reaching that module means
# `from src import Autona`, which assembles the whole app, and that is
# exactly what must not happen yet. Keep both in sync.
# Windows only: the helper and its lock are Autona.exe's (the macOS headless
# build below has no updater).
if getattr(sys, "frozen", False) and sys.platform == "win32":
    def _update_in_flight():
        base = (os.environ.get("TEMP") or os.environ.get("TMP")
                or r"C:\Windows\Temp")
        lock = os.path.join(base, "autona_update", "update_in_progress.lock")
        if not os.path.exists(lock):
            return False
        try:
            os.remove(lock)   # held share-none by the helper -> OSError
            return False      # deletable = stale lock from a crashed helper
        except OSError:
            return True

    def _focus_install_window():
        """Bring apply_update.ps1's install window to the front. Best-effort:
        the title is the contract between the two (UI_TITLE over there)."""
        try:
            import ctypes
            hwnd = ctypes.windll.user32.FindWindowW(None, "Autona Updater")
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            pass

    if _update_in_flight():
        # Exit immediately, and show NOTHING of our own. This process *is*
        # Autona.exe, and Windows locks a running image against writes, so for
        # as long as we are alive robocopy cannot replace the launcher: the
        # helper fails, restores the old exe, and the user reads that as the
        # updater silently rolling them back. A modal here is the worst case —
        # it kept this process alive for exactly as long as the user took to
        # read it. The helper already owns a visible install window, so just
        # surface that and get out of the way.
        _focus_install_window()
        sys.exit(0)

# `python main.py --headless`: no window -- the core, the tournament provider
# and the web server on a QCoreApplication (ADR-005 S3c, src/headless.py).
# The desktop and the headless shell share the gate below: they would share
# the web server port and the files they write too.
_HEADLESS = "--headless" in sys.argv[1:]
_FROZEN = bool(getattr(sys, "frozen", False))

# The frozen build outside Windows is the macOS headless build
# (packaging/autona-macos-headless.spec): it has no desktop to start (the
# spec leaves the desktop's modules out, and src/AutonaHotkeys.py needs
# Windows to import), so it always runs headless, --headless or not. It is
# started from a terminal in any directory, while everything it reads and
# writes (web/build, layout/, assets/, user_data/, out/, logs/) is relative
# to the working directory (src/Helpers/AutonaDirHelper.py captures it on
# import): move to the folder the executable was unpacked in first.
if _FROZEN and sys.platform != "win32":
    _HEADLESS = True
    # realpath, not abspath: started through a symbolic link, the folder
    # to move to is the link target's, where the unpacked files are.
    os.chdir(os.path.dirname(os.path.realpath(sys.executable)))

# Autona.exe does not run headless (no console to log to or to stop it
# from; the spec and the updater are not set up for it): say so and leave
# BEFORE the gate below -- holding the mutex, even briefly, would make the
# app double-clicked next exit as a second launch, silently.
if _HEADLESS and _FROZEN and sys.platform == "win32":
    from src.headless import refuse_frozen_headless
    refuse_frozen_headless()
    sys.exit(1)

# ── Stage 0: single-instance gate ────────────────────────────────────────
# Autona owns exclusive resources (the web server port, out/ state files,
# global hotkeys, the OBS overlay), so a second launch must not start a
# second process — it hands the running one an "activate" request and exits
# without showing anything. A Win32 named mutex is used rather than a lock
# file because the OS releases it when the process dies, so a crash can
# never leave a stale lock behind that blocks the next launch.
# AUTONA_INSTANCE_TAG suffixes both names, for the tests that start a
# headless process (tests/test_headless_smoke.py) beside an Autona the
# owner may have running: without it, the test would be the second launch.
# Not a way to run two instances for real -- they would still share
# user_data/ unless started in different directories. Read from source only
# (never by Autona.exe), letters, digits and hyphens only:
# src/headless.py instance_tag.
_INSTANCE_TAG = ""
if "AUTONA_INSTANCE_TAG" in os.environ:
    from src.headless import instance_tag
    _INSTANCE_TAG = instance_tag(os.environ, frozen=_FROZEN)
_MUTEX_NAME = "taguyan.Autona.SingleInstance" + (
    f".{_INSTANCE_TAG}" if _INSTANCE_TAG else "")
_IPC_SERVER_NAME = "taguyan.Autona.ipc" + (
    f".{_INSTANCE_TAG}" if _INSTANCE_TAG else "")
_ERROR_ALREADY_EXISTS = 183

# Held for the lifetime of the process on purpose: the mutex lives as long
# as its handle, so this must not be closed or garbage collected.
_instanceMutex = None


def _acquire_single_instance():
    """True when this process is the one and only Autona instance."""
    global _instanceMutex
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        # use_last_error=True makes ctypes snapshot GetLastError() right
        # after the call, so nothing running in between can clobber the
        # ERROR_ALREADY_EXISTS this whole gate hinges on. restype must be
        # spelled out too: the default c_int truncates a 64-bit HANDLE.
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
        err = ctypes.get_last_error()
        if not handle:
            # Cannot arbitrate — start normally rather than refusing to run.
            return True
        if err == _ERROR_ALREADY_EXISTS:
            return False
        _instanceMutex = handle
        return True
    except Exception:
        return True


def _activate_running_instance():
    """Tell the running instance to come to the front, then leave quietly."""
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtNetwork import QLocalSocket
    # QLocalSocket's waitFor* calls need a thread event dispatcher, which
    # only exists once a QCoreApplication has been constructed. This is the
    # cheap non-GUI one and the process exits moments later.
    if QCoreApplication.instance() is None:
        QCoreApplication(sys.argv)
    # The winner may still be between taking the mutex and listening, so
    # retry briefly. If it never answers we still exit silently: the mutex
    # already proved another instance owns this machine, and a dialog here
    # would be noise (same "step aside quietly" rule as the update gate).
    for _ in range(3):
        sock = QLocalSocket()
        sock.connectToServer(_IPC_SERVER_NAME)
        if sock.waitForConnected(500):
            sock.write(b"activate")
            sock.waitForBytesWritten(500)
            sock.disconnectFromServer()
            return
        sock.abort()


if not _acquire_single_instance():
    if _HEADLESS:
        # Nobody to show a window to, and whoever started this wants to know
        # it is not running: say so, and fail.
        sys.stderr.write(
            "Autona is already running (the desktop app or another headless "
            "instance); not starting.\n")
        sys.exit(1)
    _activate_running_instance()
    sys.exit(0)

# ── Stage 0 (cont.): serve activation requests from later launches ───────
# The server is started by each shell below, once it has an application
# object; what an activation does is the shell's.
_ipcServer = None
_onActivate = None


def _on_ipc_connection():
    conn = _ipcServer.nextPendingConnection()
    if conn is None:
        return
    if conn.bytesAvailable() or conn.waitForReadyRead(500):
        if bytes(conn.readAll()).startswith(b"activate"):
            _onActivate()
    conn.disconnectFromServer()
    conn.deleteLater()


def _start_ipc_server(on_activate):
    global _ipcServer, _onActivate
    from PySide6.QtNetwork import QLocalServer
    # A hard kill leaves the named pipe/socket behind; clearing it first
    # keeps listen() from failing after a crash.
    QLocalServer.removeServer(_IPC_SERVER_NAME)
    server = QLocalServer()
    if not server.listen(_IPC_SERVER_NAME):
        # Non-fatal: without it a second launch simply exits without
        # raising this window, which still beats a second process.
        return
    # Published before connecting the signal: the handler reads these.
    _onActivate = on_activate
    _ipcServer = server
    server.newConnection.connect(_on_ipc_connection)


if _HEADLESS:
    # No splash, no QApplication, no window: a QCoreApplication (no GUI
    # application object) runs the event loop the core's Qt plumbing needs
    # -- the state bridge, the GUI executor, the IPC server.
    from PySide6.QtCore import QCoreApplication
    App = QCoreApplication(sys.argv)

    def _log_activation():
        # A second launch of the desktop app while this runs: it has been
        # told to step aside (the gate above), there is nothing to raise.
        from loguru import logger
        logger.info(
            "headless: another launch was refused (Autona is already "
            "running headless)")

    _start_ipc_server(_log_activation)
    # src/headless.py is side-effect free to import; run() is the assembly.
    from src import headless
    sys.exit(headless.run(App))

# Imports no Qt and starts nothing (src/autona_splash.py).
from src import autona_splash

autona_splash.set_startup_t0(_STARTUP_T0)
autona_splash.log_startup_phase("gate")

# ── Stage 1: early feedback ──────────────────────────────────────────────
# The splash goes up HERE, right after the gate and before even PySide6 is
# imported: from now until the window is shown, this thread imports PySide6,
# builds the QApplication and assembles the whole app (`from src import
# Autona`: bootstrap_core() and bootstrap_gui() construct every singleton),
# which takes seconds (tens of them on a cold start), and a dead screen after
# a double click is what drove users to click again (and start a second
# process). The splash is a native window animated by a thread of its own,
# so it keeps moving while this one is busy. Windows only; it is kept alive
# by autona_splash.ACTIVE_SPLASH, and Window._BuildUi finish()es it once the
# window is shown.
autona_splash.create_splash()
autona_splash.log_startup_phase("splash")
# A start that fails (`from src import Autona` or the window raising) leaves
# no window to finish the splash: take it down on the way out rather than
# leave it animating over the traceback. A no-op once finished.
import atexit
atexit.register(autona_splash.active_splash().finish)

# The QApplication is built before `from src import Autona` too: the IPC
# server below needs an application object, and QWebEngineView needs
# AA_ShareOpenGLContexts set before the QApplication exists.
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
App = QApplication(sys.argv)

# ── Stage 0 (cont.): activation, for the desktop ──────────────────────────
_activationPending = False
_activationTarget = None


def _bring_to_front(window):
    window.showNormal()      # undo a minimized state
    window.raise_()
    window.activateWindow()


def _request_activation():
    global _activationPending
    if _activationTarget is None:
        # A second launch can land while the main window is still being
        # built; remember it and honour it once there is a window.
        _activationPending = True
        return
    _bring_to_front(_activationTarget)


def _set_activation_target(window):
    global _activationTarget, _activationPending
    _activationTarget = window
    if _activationPending:
        _activationPending = False
        _bring_to_front(window)


_start_ipc_server(_request_activation)

# The heavy import: `src` itself is an empty package (importing it does
# nothing), so the application assembly module is named explicitly. This line
# is where logger configuration, bootstrap_core() and the Window definition
# actually run — keep it after the gate and the splash.
from src import Autona
autona_splash.log_startup_phase("import-src")

import multiprocessing
import signal
from src.Helpers.AutonaWindowsShortcut import ensure_appid_shortcut


def _close_on_stop_signals(window):
    """SIGINT / SIGTERM close the window -- its closeEvent is the shutdown --
    where the platform delivers them to Python (not Windows: qasync's
    add_signal_handler, which did this until ADR-005 S3f-6, raised
    NotImplementedError there, so the desktop never had it on Windows).

    A Python signal handler runs only between bytecodes, never while the
    event loop waits in Qt: a timer wakes the interpreter to let it run (the
    headless shell's heartbeat, src/headless.py). The close is queued onto
    the event loop rather than run inside the handler."""
    if sys.platform == "win32":
        return
    from PySide6.QtCore import QTimer

    def onSignal(signum, frame):
        QTimer.singleShot(0, window.close)

    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(signum, onSignal)
        except (ValueError, OSError):
            pass
    heartbeat = QTimer(window)
    heartbeat.timeout.connect(lambda: None)
    heartbeat.start(250)


if __name__ == '__main__':
    # Pyinstaller fix
    multiprocessing.freeze_support()

    # Register the AppID-tagged Start Menu shortcut so Win11 resolves the
    # taskbar icon authoritatively (the window HICON alone is an unreliable
    # fallback). Must run before any window is shown; runs only in the real
    # main process (after freeze_support, inside __main__).
    ensure_appid_shortcut()

    window = Autona.Window()
    # From here on a second launch can be answered with a real window.
    _set_activation_target(window)
    _close_on_stop_signals(window)

    # The Qt event loop, until the window's closeEvent quits it (ADR-005
    # S3f-6: qasync ran this same loop around a coroutine that only built
    # the window and waited for aboutToQuit; nothing used asyncio). The
    # process exits 0 whatever the loop returns, as it did under qasync:
    # the loop's code is not meant as one -- the updater's restart message
    # box quits it with the button it was closed by (its finished signal is
    # connected to QApplication.exit). An exception building the window
    # still ends the process with its traceback (1). The interpreter's
    # exit then joins what still writes -- the task executor's threads,
    # the ./out export and user_data/state.json.
    App.exec()
    sys.exit(0)

