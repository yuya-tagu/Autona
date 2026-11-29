# -*- mode: python ; coding: utf-8 -*-
#
# The macOS headless build: a trial build of `--headless` (the state, the
# tournament provider and the web server, no window) for Apple Silicon.
# Built by .github/workflows/build_macos_headless.yml on a macOS runner;
# never published, never auto-updated (the updater is Autona.exe's).
# packaging/autona.spec is the Windows build and is not touched by this one.
#
# onedir, no .app bundle: dist/Autona/Autona (a console executable, started
# from Terminal) and dist/Autona/_internal/. The frozen build outside Windows
# always runs headless and moves to its own folder first (main.py), so
# web/build, layout/, assets/ and user_data/ are shipped next to the
# executable by the workflow, as gen_release.ps1 ships them next to
# Autona.exe. What is read through AutonaResolve's _MEIPASS fallback
# (assets/versions.json, src/i18n, the start.gg queries, the plugins' sample
# inputs, the plugin listing) is collected below, as in autona.spec.

import os

block_cipher = None

# The plugin listing (ADR-009 C.5), as in autona.spec: the workflow runs
# scripts/fetch_plugins_listing.py first.
_LISTING = os.path.join(SPECPATH, '..', 'assets', 'plugins.json')
_listing_datas = ([('../assets/plugins.json', 'assets')]
                  if os.path.isfile(_LISTING) else [])

a = Analysis(
    ['../main.py'],
    pathex=[],
    binaries=[],
    hiddenimports=[
        'loguru',
        'engineio.async_drivers.threading'
    ],
    datas=[
        ('../assets/versions.json', 'assets'),
        ('../src/i18n/tournament_term/*.json', 'src/i18n/tournament_term'),
        ('../src/i18n/*.json', 'src/i18n'),
        ('../src/i18n/*.qm', 'src/i18n'),
        ('../src/TournamentDataProvider/*.txt', 'src/TournamentDataProvider'),
        ('../docs/plugins/inputs/*', 'docs/plugins/inputs')
    ] + _listing_datas,
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        # autona.spec's, for the same reasons (see there).
        'pandas',
        'numpy',
        'openpyxl',
        'pytest',
        '_pytest',
        'pluggy',
        'iniconfig',
        'cryptography',
        'pydantic',
        'pydantic_core',
        'annotated_types',
        'redis',
        'PySide6.QtQuick',
        'PySide6.QtQml',
        'PySide6.QtQuickWidgets',
        'PySide6.QtPositioning',
        'PySide6.QtUiTools',
        'PySide6.QtDataVisualization',
        'PySide6.QtOpenGL',
        'PySide6.QtOpenGLWidgets',
        # The desktop's modules. main.py imports src.Autona statically (the
        # desktop branch) and bootstrap_gui() imports the hotkeys, the
        # updater and the shell operations in its body, so PyInstaller
        # would follow them into QtWebEngine; the frozen build outside
        # Windows never reaches them (it always runs headless: main.py).
        # A headless run imports none of them (tests/test_headless.py pins
        # that it imports no src module defining a QWidget subclass).
        'src.Autona',
        'src.AutonaHotkeys',
        'src.AutonaShellOperations',
        'src.AutonaUpdater',
        'src.AutonaWebPanelHost',
        'src.AutonaWebPageLifecycle',
        'src.AutonaDesignerWindow',
        'src.AutonaOffscreenRenderer',
        'src.AutonaWindowState',
        'src.thumbnail',
        'src.result',
        'src.autona_splash',
        'src.ui_constants',
        'src.Helpers.AutonaTitleBar',
        'src.Helpers.AutonaWindowsShortcut',
        'qdarktheme',
        # What only those modules import: the WebEngine (thumbnails,
        # results, the shared view, the Designer window) and what it
        # brings (QWebEngineView imports QtPrintSupport, QtWebChannel and
        # QtNetwork; qdarktheme QtSvg). QtNetwork stays: main.py's single-
        # instance IPC server is a QLocalServer.
        # Kept: QtCore, and QtGui / QtWidgets, which modules every headless
        # run imports do import (src/AutonaWebServer.py,
        # src/AutonaTournamentDataProvider.py, src/Helpers/
        # AutonaLocaleHelper.py: `from qtpy.QtGui import *` and the like)
        # -- the run makes no GUI application and no widget, but the
        # imports fail without them.
        'PySide6.QtWebEngineCore',
        'PySide6.QtWebEngineWidgets',
        'PySide6.QtWebEngineQuick',
        'PySide6.QtWebChannel',
        'PySide6.QtPrintSupport',
        'PySide6.QtSvg',
        'PySide6.QtSvgWidgets',
        'PySide6.QtPdf',
        'PySide6.QtPdfWidgets',
    ],
    cipher=block_cipher,
    noarchive=False
)

pyz = PYZ(
    a.pure,
    a.zipped_data,
    cipher=block_cipher
)
# A console executable: the headless shell logs to the terminal and stops on
# Ctrl+C there. Ad-hoc signed by PyInstaller (codesign_identity=None), which
# Apple Silicon requires of any arm64 code; not notarized (README-macOS.txt
# says how to clear the quarantine). target_arch=None: the runner's own
# (arm64 on macos-latest).
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Autona',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='Autona'
)
