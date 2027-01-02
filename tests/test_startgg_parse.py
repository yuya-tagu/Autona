"""Characterization tests for StartGGDataProvider parse functions.

These tests capture the current behavior of ParseMatchDataNewApi,
ParseMatchDataOldApi, and ProcessEntrantData so that refactoring
can be verified against known-good outputs.

Strategy: the provider's own dependencies (player DB, qtpy, ...)
are stubbed via sys.modules while the module is exec'd, so the parse
functions can be exercised as pure data transforms. The stubs are removed
again immediately afterwards -- they are an isolation device for this module
only and must never be visible to another test module (src.* imports
normally these days).

Character and stage lookups are NOT stubbed: since ADR-005 S1b the provider
resolves start.gg ids through the Qt-free core GameAssetCatalog, and these
tests hand it a real one with the synthetic game of
tests/fixtures/game_assets (the S1a golden fixture) loaded. Its start.gg
tables: characters 1 Mario / 2 Luigi / 3 Bowser (4 Ryu exists only in the
other game, 5 in no pack at all), stages 311 Battlefield / 328 Final
Destination (codename "fd") / 484 Smashville.

Neither are country and region lookups (ADR-005 S1c): the provider reads the
Qt-free core CountryCatalog, and these tests hand it a real one loaded from
the shipped assets/ (country names, regions and the city -> region table).
"""
import copy
import json
import os
import re
import shutil
import sys
import threading
import time
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# 1. The real deep_get (no Qt dependency) backs the stubbed dict helper, and
#    the real (Qt-free) game asset catalog is what the provider resolves
#    start.gg ids against
# ---------------------------------------------------------------------------
from src.core.CountryCatalog import CountryCatalog, state_flag_path
from src.core.DictHelper import deep_get
from src.core.GameAssetCatalog import GameAssetCatalog, GameAssetSnapshot
from src.core.StatusService import StatusService
from src.core.TaskExecutor import FANOUT_THREAD_PREFIX, TaskExecutor
from tests.conftest import _link_tree, _unlink_tree

PROJECT_ROOT = Path(__file__).resolve().parent.parent
GAME_ASSETS = PROJECT_ROOT / "tests" / "fixtures" / "game_assets"


# ---------------------------------------------------------------------------
# 2. Build mock module tree so StartGGDataProvider can import
# ---------------------------------------------------------------------------
def _make_mock_module(name, attrs=None, is_package=False):
    mod = types.ModuleType(name)
    if is_package:
        mod.__path__ = []
        mod.__package__ = name
    else:
        mod.__package__ = name.rsplit(".", 1)[0] if "." in name else name
    if attrs:
        for k, v in attrs.items():
            setattr(mod, k, v)
    return mod


# --- AutonaLocaleHelper ---
class _MockAutonaLocaleHelper:
    phaseNames = {"group": "Pool {}"}
    matchNames = {
        "grand_final_reset": "Grand Final Reset",
        "grand_final": "Grand Final",
        "winners_final": "Winners Final",
        "winners_semi_final": "Winners Semi-Final",
        "winners_quarter_final": "Winners Quarter-Final",
        "losers_final": "Losers Final",
        "losers_semi_final": "Losers Semi-Final",
        "losers_quarter_final": "Losers Quarter-Final",
        "winners_round": "Winners Round {}",
        "losers_round": "Losers Round {}",
        "round": "Round {}",
    }


# --- StreamService mock ---
class _MockStreamService:
    """The provider only checks `StreamService.instance is not None`.

    The provider's SetTopEntrants notification is not used here. Pin
    `instance` to None so an instance left behind by another test is never
    picked up.
    """
    instance = None


# --- Minimal QObject mock ---
class _MockQObject:
    def __init__(self, *args, **kwargs):
        pass


# --- TournamentDataProvider base class ---
class _MockTournamentDataProvider(_MockQObject):
    def __init__(self, url=None, tshTdp=None):
        super().__init__()
        self.name = ""
        self.url = url
        self.entrants = []
        self.tournamentData = {}
        self.videogame = None
        self.tshTdp = tshTdp


# --- Pre-populate sys.modules ---
_original_modules = {}
# Names stubbed by _setup_mock_modules (kept after teardown clears the above).
_STUBBED_MODULES = set()

def _setup_mock_modules():
    """Inject mock modules into sys.modules."""
    mocks = {
        "src": _make_mock_module("src", is_package=True),
        "src.Helpers": _make_mock_module("src.Helpers", is_package=True),
        "src.core": _make_mock_module("src.core", is_package=True),
        # The real class: the tests below set its `instance` to a catalog
        # loaded from the shipped assets.
        "src.core.CountryCatalog": _make_mock_module(
            "src.core.CountryCatalog",
            {"CountryCatalog": CountryCatalog},
        ),
        "src.core.DictHelper": _make_mock_module(
            "src.core.DictHelper",
            {"deep_get": deep_get},
        ),
        # The real (Qt-free) class: QueryRequests reads its `stopping`, the
        # entrants fetch is submitted to it (ADR-005 S3f-2), and the
        # requests a fetch makes in parallel go to its fan-out lane (S3f-3;
        # the `fanout` fixture below puts one in place).
        "src.core.TaskExecutor": _make_mock_module(
            "src.core.TaskExecutor",
            {"TaskExecutor": TaskExecutor},
        ),
        # The real class: the tests below set its `instance` to a catalog
        # with the fixture game loaded.
        "src.core.GameAssetCatalog": _make_mock_module(
            "src.core.GameAssetCatalog",
            {"GameAssetCatalog": GameAssetCatalog},
        ),
        # The real (Qt-free) class: the fetches show their status there
        # (ADR-005 S-final SF-2), as codes.
        "src.core.StatusService": _make_mock_module(
            "src.core.StatusService",
            {"StatusService": StatusService},
        ),
        # Only `instance` (always None) is read; see _MockStreamService.
        "src.core.StreamService": _make_mock_module(
            "src.core.StreamService",
            {"StreamService": _MockStreamService},
        ),
        "src.Helpers.AutonaDirHelper": _make_mock_module(
            "src.Helpers.AutonaDirHelper",
            {"AutonaResolve": lambda x: x},
        ),
        "src.Helpers.AutonaQtHelper": _make_mock_module(
            "src.Helpers.AutonaQtHelper",
            {"gui_thread_sync": MagicMock()},
        ),
        "src.Helpers.AutonaLocaleHelper": _make_mock_module(
            "src.Helpers.AutonaLocaleHelper",
            {"AutonaLocaleHelper": _MockAutonaLocaleHelper},
        ),
        "src.AutonaPlayerDB": _make_mock_module(
            "src.AutonaPlayerDB",
            {"AutonaPlayerDB": MagicMock()},
        ),
        # The entrants worker's DB writes (ADR-005 S3e-1); not exercised here.
        "src.core.PlayerDB": _make_mock_module(
            "src.core.PlayerDB",
            {"PlayerDB": MagicMock()},
        ),
        "src.TournamentDataProvider": _make_mock_module(
            "src.TournamentDataProvider", is_package=True,
        ),
        "src.TournamentDataProvider.TournamentDataProvider": _make_mock_module(
            "src.TournamentDataProvider.TournamentDataProvider",
            {"TournamentDataProvider": _MockTournamentDataProvider},
        ),
        # qtpy stubs
        "qtpy": _make_mock_module("qtpy"),
        "qtpy.QtCore": _make_mock_module("qtpy.QtCore", {"QObject": _MockQObject}),
    }

    # Remembered for test_provider_relative_imports_are_stubbed.
    _STUBBED_MODULES.update(mocks.keys())
    for name, mod in mocks.items():
        _original_modules[name] = sys.modules.get(name)
        sys.modules[name] = mod


def _teardown_mock_modules():
    for name, original in _original_modules.items():
        if original is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = original
    _original_modules.clear()


# ---------------------------------------------------------------------------
# 3. Import StartGGDataProvider with mocked dependencies
#    We need proper package context for relative imports to resolve.
# ---------------------------------------------------------------------------
_setup_mock_modules()
try:
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location(
        "src.TournamentDataProvider.StartGGDataProvider",
        PROJECT_ROOT / "src" / "TournamentDataProvider" / "StartGGDataProvider.py",
    )
    _startgg_mod = _ilu.module_from_spec(_spec)
    _startgg_mod.__package__ = "src.TournamentDataProvider"
    _PROVIDER_NAME = "src.TournamentDataProvider.StartGGDataProvider"
    _original_modules[_PROVIDER_NAME] = sys.modules.get(_PROVIDER_NAME)
    sys.modules[_PROVIDER_NAME] = _startgg_mod
    _spec.loader.exec_module(_startgg_mod)
    StartGGDataProvider = _startgg_mod.StartGGDataProvider
finally:
    # None of the stubs may outlive this module's import. Test modules
    # collected after this one import the real qtpy and the real src.*
    # modules, and would otherwise get these mocks handed to them. The
    # provider bound its dependencies (mock QObject, mock asset manager, ...)
    # at exec time, so dropping the sys.modules entries costs nothing here.
    _teardown_mock_modules()


# ---------------------------------------------------------------------------
# 4. Helper: create a provider instance without real network/Qt
# ---------------------------------------------------------------------------
def _make_provider(**kwargs):
    """Create a StartGGDataProvider instance with mock dependencies."""
    p = StartGGDataProvider.__new__(StartGGDataProvider)
    p.name = "StartGG"
    p.url = ""
    p.entrants = []
    p.tournamentData = {}
    p.videogame = None
    p.tshTdp = None
    p.player_seeds = kwargs.get("player_seeds", {})
    p.numEntrants = kwargs.get("numEntrants", 0)
    p._losersOffsets = {}
    return p


def test_provider_relative_imports_are_stubbed():
    """Every relative import of the provider has a stub.

    The provider is exec'd with src / src.core replaced by path-less fake
    packages, so an import missing from the stubs only works when another
    test happened to load the real module first (order-dependent failure).
    """
    import ast

    src = PROJECT_ROOT / "src" / "TournamentDataProvider" / "StartGGDataProvider.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    package = "src.TournamentDataProvider".split(".")
    missing = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or node.level < 1:
            continue
        base = package[: len(package) - (node.level - 1)]
        mod = ".".join(base + ([node.module] if node.module else []))
        if mod not in _STUBBED_MODULES:
            missing.append(mod)
    assert not missing, f"relative imports without a stub: {missing}"


# What a test waits at most for something that must happen, in seconds.
WAIT = 10


@pytest.fixture
def fanout(monkeypatch):
    """A task executor of the test's own as `TaskExecutor.instance`: the
    requests a fetch makes in parallel go to its fan-out lane (ADR-005
    S3f-3). Shut down afterwards."""
    executor = TaskExecutor()
    monkeypatch.setattr(TaskExecutor, "instance", executor)
    try:
        yield executor
    finally:
        executor.shutdown(WAIT)


def _onFanout():
    return threading.current_thread().name.startswith(FANOUT_THREAD_PREFIX)


# ---------------------------------------------------------------------------
# 5. The game asset catalog the provider resolves start.gg ids against
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def _fixtureCatalog(tmp_path_factory):
    """A real GameAssetCatalog with the fixture game "tgame" loaded.

    Built through the production writers (scan, start.gg table, load) under
    the default locale, in a throwaway CWD: they read ./user_data and write
    ./out/css, and the load publishes `game` into the global StateManager,
    which is put back afterwards. Everything the provider asks it later is
    in memory, so the tests themselves need neither.
    """
    from src.core.DictHelper import deep_clone
    from src.core.StateManager import StateManager as SM

    work = tmp_path_factory.mktemp("startgg_catalog")
    (work / "out").mkdir()
    shutil.copytree(GAME_ASSETS / "games", work / "user_data" / "games")
    shutil.copy(GAME_ASSETS / "characters.json",
                work / "user_data" / "characters.json")
    previousDir = os.getcwd()
    with SM.lock:
        saved = (deep_clone(SM.state), deep_clone(SM.lastSavedState),
                 SM.revision, list(SM.changedKeys))
    os.chdir(work)
    try:
        catalog = GameAssetCatalog()
        catalog.ScanGames()
        catalog.ReloadStartGGCharacters()
        assert catalog.SelectGame("tgame") is not None
    finally:
        if SM._export_thread is not None:
            SM._export_thread.join()
        with SM.lock:
            SM.state, SM.lastSavedState, SM.revision, SM.changedKeys = saved
        os.chdir(previousDir)
    return catalog


@pytest.fixture(autouse=True)
def _catalog(_fixtureCatalog, _fixtureCountries, monkeypatch):
    """Every test resolves against the fixture catalogs (put back after)."""
    monkeypatch.setattr(GameAssetCatalog, "instance", _fixtureCatalog)
    monkeypatch.setattr(CountryCatalog, "instance", _fixtureCountries)
    return _fixtureCatalog


@pytest.fixture(scope="module")
def _fixtureCountries(tmp_path_factory):
    """A real CountryCatalog loaded from the shipped country data.

    Loaded in a throwaway CWD with assets/ linked in, because a load also
    guarantees ./user_data/additional_flag. The city -> region table is
    read here as well (FindState reads it on first use); after that every
    answer the provider asks for is in memory.
    """
    work = tmp_path_factory.mktemp("startgg_countries")
    _link_tree(work / "assets", PROJECT_ROOT / "assets")
    previousDir = os.getcwd()
    os.chdir(work)
    try:
        catalog = CountryCatalog()
        assert catalog.Load() is True
        assert catalog.FindState("JP", "Tokyo") == "13"
    finally:
        os.chdir(previousDir)
        # The junction is removed by hand, never followed (see conftest).
        _unlink_tree(work / "assets")
    return catalog


# ===========================================================================
# Test fixtures
# ===========================================================================

def _new_api_set_basic():
    """Minimal valid set for ParseMatchDataNewApi — 1v1 with player data."""
    return {
        "id": 12345,
        "entrant1Score": 2,
        "entrant2Score": 1,
        "fullRoundText": "Winners Final",
        "round": 3,
        "phaseGroup": {
            "phase": {
                "name": "Top 8",
                "bracketType": "DOUBLE_ELIMINATION",
                "groupCount": 1,
            },
            "displayIdentifier": "A",
        },
        "stream": {
            "streamName": "btssmash",
            "streamSource": "TWITCH",
        },
        "station": {"number": 1},
        "event": {"isOnline": False},
        "slots": [
            {
                "entrant": {
                    "name": "TSM | Tweek",
                    "initialSeedNum": 1,
                    "participants": [
                        {
                            "player": {
                                "id": 1001,
                                "prefix": "TSM",
                                "gamerTag": "Tweek",
                                "name": "Gavin",
                                "sets": {"nodes": []},
                            },
                            "user": {
                                "id": 2001,
                                "authorizations": [
                                    {"externalUsername": "tweaborned"}
                                ],
                                "genderPronoun": "He/Him",
                                "images": [
                                    {"url": "https://example.com/tweek.png"}
                                ],
                                "location": {
                                    "country": "United States",
                                    "state": "NJ",
                                    "city": "Hoboken",
                                },
                            },
                        }
                    ],
                }
            },
            {
                "entrant": {
                    "name": "MkLeo",
                    "initialSeedNum": 2,
                    "participants": [
                        {
                            "player": {
                                "id": 1002,
                                "prefix": None,
                                "gamerTag": "MkLeo",
                                "name": "Leonardo",
                                "sets": {"nodes": []},
                            },
                            "user": {
                                "id": 2002,
                                "authorizations": [],
                                "genderPronoun": None,
                                "images": [],
                                "location": {
                                    "country": "Japan",
                                    "state": None,
                                    "city": "Tokyo",
                                },
                            },
                        }
                    ],
                }
            },
        ],
    }


def _new_api_set_with_character_selections():
    """Set with character selection data from recent games."""
    base = _new_api_set_basic()
    # Add character selection data to player 1
    base["slots"][0]["entrant"]["participants"][0]["player"]["sets"] = {
        "nodes": [
            {
                "games": [
                    {
                        "selections": [
                            {
                                "selectionValue": 1,  # Mario
                                "entrant": {
                                    "participants": [
                                        {"player": {"id": 1001}}
                                    ]
                                },
                            }
                        ]
                    },
                    {
                        "selections": [
                            {
                                "selectionValue": 1,  # Mario again
                                "entrant": {
                                    "participants": [
                                        {"player": {"id": 1001}}
                                    ]
                                },
                            }
                        ]
                    },
                ]
            }
        ]
    }
    return base


def _new_api_set_empty_slots():
    """Set with empty/null entrant slots."""
    return {
        "id": 99999,
        "entrant1Score": 0,
        "entrant2Score": 0,
        "fullRoundText": "Round 1",
        "round": 1,
        "phaseGroup": {
            "phase": {
                "name": "Pools",
                "bracketType": "DOUBLE_ELIMINATION",
                "groupCount": 4,
            },
            "displayIdentifier": "B",
        },
        "stream": None,
        "station": None,
        "event": {"isOnline": True},
        "slots": [
            {"entrant": None},
            {"entrant": None},
        ],
    }


def _new_api_set_matchmaking():
    """Set with MATCHMAKING bracket type — round name should be empty."""
    base = _new_api_set_basic()
    base["phaseGroup"]["phase"]["bracketType"] = "MATCHMAKING"
    return base


def _old_api_response_basic():
    """Minimal valid response for ParseMatchDataOldApi."""
    return {
        "entities": {
            "sets": {
                "entrant1Id": 5001,
                "entrant2Id": 5002,
                "entrant1Score": 3,
                "entrant2Score": 2,
                "entrant1CharacterIds": [],
                "entrant2CharacterIds": [],
                "bestOf": 5,
                "roundDivision": None,
                "isGF": False,
                "fullRoundText": "Winners Final",
                "wProgressingName": "Winners Final",
                "lProgressingName": "Losers Semi-Final",
            },
            "setTask": [],
        }
    }


def _old_api_response_with_char_selection():
    """Response with character selection from setup_character task."""
    resp = _old_api_response_basic()
    resp["entities"]["setTask"] = [
        {
            "action": "setup_character",
            "active": False,
            "metadata": {
                "charSelections": {
                    "5001": [1],  # Mario
                    "5002": [2],  # Luigi
                }
            },
        }
    ]
    return resp


def _old_api_response_with_report_selections():
    """Response with character selection from report task."""
    resp = _old_api_response_basic()
    resp["entities"]["setTask"] = [
        {
            "action": "report",
            "active": False,
            "metadata": {
                "report": {
                    "winnerId": 5001,
                    "selections": [
                        {
                            "selectionType": "character",
                            "entrantId": 5001,
                            "selectionValue": 3,  # Bowser
                        },
                        {
                            "selectionType": "character",
                            "entrantId": 5002,
                            "selectionValue": 1,  # Mario
                        },
                    ],
                }
            },
        }
    ]
    return resp


def _old_api_response_with_stage_strike():
    """Response with stage strike data."""
    resp = _old_api_response_basic()
    resp["entities"]["setTask"] = [
        {
            "action": "report",
            "active": False,
            "metadata": {
                "report": {
                    "winnerId": 5001,
                }
            },
        },
        {
            "action": "setup_strike",
            "active": False,
            "metadata": {
                "strikeStages": [311, 328, 484],
                "strikeList": {
                    "311": 5001,  # P1 strikes Battlefield
                    "328": 5002,  # P2 strikes Final Destination
                },
                "stageSelection": 484,  # Smashville selected
                "stageWins": {},
                "useDSR": False,
                "useMDSR": False,
            },
        },
    ]
    return resp


def _old_api_response_grand_final():
    """Grand Final set — losers flags should be set."""
    resp = _old_api_response_basic()
    resp["entities"]["sets"]["isGF"] = True
    resp["entities"]["sets"]["fullRoundText"] = "Grand Final"
    return resp


def _old_api_response_grand_final_reset():
    """Grand Final Reset — both losers flags should be True."""
    resp = _old_api_response_basic()
    resp["entities"]["sets"]["isGF"] = True
    resp["entities"]["sets"]["fullRoundText"] = "Grand Final Reset"
    return resp


# ===========================================================================
# Tests: ParseMatchDataNewApi
# ===========================================================================

class TestParseMatchDataNewApi:

    def test_basic_set_metadata(self):
        """Core fields: id, scores, round, phase, bracket type."""
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_basic())

        assert result["id"] == 12345
        assert result["team1score"] == 2
        assert result["team2score"] == 1
        assert result["tournament_phase"] == "Top 8"
        assert result["bracket_type"] == "DOUBLE_ELIMINATION"
        assert result["round"] == 3

    def test_round_name_translation(self):
        """fullRoundText should be translated via AutonaLocaleHelper."""
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_basic())
        assert result["round_name"] == "Winners Final"

    def test_player_names(self):
        """Entrant names extracted correctly."""
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_basic())
        assert result["p1_name"] == "TSM | Tweek"
        assert result["p2_name"] == "MkLeo"

    def test_seeds(self):
        """Initial seed numbers."""
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_basic())
        assert result["p1_seed"] == 1
        assert result["p2_seed"] == 2

    def test_stream_name(self):
        """stream stores the raw streamName (the https://twitch.tv/ URL
        construction was removed; callers build the URL if needed)."""
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_basic())
        assert result["stream"] == "btssmash"

    def test_station(self):
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_basic())
        assert result["station"] == 1

    def test_is_online(self):
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_basic())
        assert result["isOnline"] is False

    def test_pools_phase_name(self):
        """When groupCount > 1, the pool name is a SEPARATE field
        (tournament_pool); tournament_phase stays the phase name only."""
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_empty_slots())
        assert result["tournament_phase"] == "Pools"
        assert result["tournament_pool"] == "Pool B"
        assert result["isPools"] is True

    def test_single_group_has_empty_pool(self):
        """Single-group phases (groupCount <= 1) carry an empty pool name so
        consumers can clear a previously loaded pool."""
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_basic())
        assert result["tournament_pool"] == ""

    def test_matchmaking_round_name_empty(self):
        """MATCHMAKING bracket type => round_name is empty string."""
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_matchmaking())
        assert result["round_name"] == ""

    def test_empty_entrant_slots(self):
        """None entrants should produce empty strings for names."""
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_empty_slots())
        assert result["p1_name"] == ""
        assert result["p2_name"] == ""
        assert result["entrants"] == [[], []]

    def test_entrant_player_data(self):
        """Player details extracted from participants."""
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_basic())
        entrants = result["entrants"]

        assert len(entrants) == 2
        assert len(entrants[0]) == 1  # 1 player on team 1
        p1 = entrants[0][0]
        assert p1["prefix"] == "TSM"
        assert p1["gamerTag"] == "Tweek"
        assert p1["name"] == "Gavin"

    def test_entrant_user_data(self):
        """User profile data: twitter, pronoun, avatar, location."""
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_basic())
        p1 = result["entrants"][0][0]

        assert p1["twitter"] == "tweaborned"
        # pronoun was intentionally removed from the product; the parser no
        # longer extracts genderPronoun, so there is no "pronoun" field.
        assert p1["avatar"] == "https://example.com/tweek.png"
        assert p1["country_code"] == "US"
        assert p1["state_code"] == "NJ"
        assert p1["id"] == [1001, 2001]

    def test_entrant_country_lookup(self):
        """Country name -> code lookup from the country catalog."""
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_basic())
        p2 = result["entrants"][1][0]
        assert p2["country_code"] == "JP"

    def test_entrant_city_infers_the_state(self):
        """City-based state inference is back, now backed by the
        pre-computed assets/city_to_state.json (an O(1) lookup instead of
        the linear scans that got it removed). P2 (Japan, state null,
        city=Tokyo) is the typical Japanese Start.gg user: without this the
        region field stays empty. The raw city is still captured."""
        provider = _make_provider()
        result = provider.ParseMatchDataNewApi(_new_api_set_basic())
        p2 = result["entrants"][1][0]
        assert p2["state_code"] == "13"  # Tokyo, as the state combo keys it
        assert p2["city"] == "Tokyo"

    def test_character_selection_main(self):
        """Character selection from recent sets produces startggMain and mains."""
        provider = _make_provider()
        data = _new_api_set_with_character_selections()
        result = provider.ParseMatchDataNewApi(data)
        p1 = result["entrants"][0][0]
        assert p1.get("startggMain") == 1  # Mario (most common)
        assert p1.get("mains") == "Mario"

    def test_player_seeds_from_provider(self):
        """player_seeds dict is checked, but p{N}_seed in setData takes priority."""
        provider = _make_provider(player_seeds={1001: 5, 1002: 10})
        result = provider.ParseMatchDataNewApi(_new_api_set_basic())
        p1 = result["entrants"][0][0]
        p2 = result["entrants"][1][0]
        # setData has p1_seed=1, p2_seed=2 from initialSeedNum, which overrides player_seeds
        assert p1["seed"] == 1
        assert p2["seed"] == 2

    def test_player_seeds_without_initial_seed(self):
        """When no initialSeedNum, player_seeds dict is used."""
        provider = _make_provider(player_seeds={1001: 5, 1002: 10})
        data = _new_api_set_basic()
        # Remove initialSeedNum
        data["slots"][0]["entrant"]["initialSeedNum"] = None
        data["slots"][1]["entrant"]["initialSeedNum"] = None
        result = provider.ParseMatchDataNewApi(data)
        p1 = result["entrants"][0][0]
        p2 = result["entrants"][1][0]
        assert p1["seed"] == 5
        assert p2["seed"] == 10

    def test_player_seeds_are_not_carried_to_the_next_tournament(self):
        """A provider is made for each tournament loaded: the seeds the
        previous one's entrants fetch recorded are not the next one's
        fallback (they were, in a dict on the class)."""
        assert "player_seeds" not in vars(StartGGDataProvider)
        old = StartGGDataProvider("", None)
        old.player_seeds[1001] = 5
        old.player_seeds[1002] = 10
        new = StartGGDataProvider("", None)
        assert new.player_seeds == {}

        data = _new_api_set_basic()
        data["slots"][0]["entrant"]["initialSeedNum"] = None
        data["slots"][1]["entrant"]["initialSeedNum"] = None
        result = new.ParseMatchDataNewApi(data)
        assert result["entrants"][0][0]["seed"] is None
        assert result["entrants"][1][0]["seed"] is None
        assert old.ParseMatchDataNewApi(data)["entrants"][0][0]["seed"] == 5

    def test_null_stream(self):
        """When stream is None, stream field defaults to "" (not None)."""
        provider = _make_provider()
        data = _new_api_set_basic()
        data["stream"] = None
        result = provider.ParseMatchDataNewApi(data)
        assert result["stream"] == ""

    def test_returns_empty_dict_on_exception(self):
        """Parse errors should return {}."""
        provider = _make_provider()
        # Completely broken input
        result = provider.ParseMatchDataNewApi(None)
        assert result == {}


# ===========================================================================
# Tests: TranslateRoundName / RoundNumberToTopName (TOP-N round naming)
# ===========================================================================

class TestTranslateRoundNameTopN:

    def test_named_rounds_unaffected(self):
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Final", 300) == "Winners Final"
        assert StartGGDataProvider.TranslateRoundName(
            "Grand Final", 300) == "Grand Final"

    def test_no_entrants_keeps_round_number(self):
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 2", 0) == "Winners Round 2"
        assert StartGGDataProvider.TranslateRoundName(
            "Losers Round 3", 0) == "Losers Round 3"

    def test_winners_first_round_uses_entrant_count(self):
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 1", 300) == "Winners TOP300"

    def test_winners_ladder_300_entrants(self):
        # 300 entrants: WR2 enters the 3*2^n ladder below 300 and halves.
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 2", 300) == "Winners TOP192"
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 3", 300) == "Winners TOP96"
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 4", 300) == "Winners TOP48"
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 5", 300) == "Winners TOP24"

    def test_winners_ladder_full_bracket(self):
        # Full 512 bracket: 6 numbered rounds ending at TOP24 before QF.
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 2", 512) == "Winners TOP384"
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 6", 512) == "Winners TOP24"

    def test_winners_deep_rounds_remap_to_named(self):
        # Alive counts 12/6/3 are the true finals regardless of how the
        # event is phased; they come back as the conventional names.
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 6", 300) == "Winners Quarter-Final"
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 7", 300) == "Winners Semi-Final"
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 8", 300) == "Winners Final"

    def test_winners_ladder_exhausted_falls_back(self):
        # Beyond the ladder (values < 3) the plain notation returns.
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 9", 300) == "Winners Round 9"

    def test_losers_ladder(self):
        # LR1 runs before the first elimination, so it is anchored at the
        # entrant count; the alternating 2^n / 3*2^n ladder follows.
        assert StartGGDataProvider.TranslateRoundName(
            "Losers Round 1", 300) == "Losers TOP300"
        assert StartGGDataProvider.TranslateRoundName(
            "Losers Round 2", 300) == "Losers TOP256"
        assert StartGGDataProvider.TranslateRoundName(
            "Losers Round 3", 300) == "Losers TOP192"
        assert StartGGDataProvider.TranslateRoundName(
            "Losers Round 12", 300) == "Losers TOP8"
        # Below 8 alive the rungs land on the conventional names.
        assert StartGGDataProvider.TranslateRoundName(
            "Losers Round 13", 300) == "Losers Quarter-Final"
        assert StartGGDataProvider.TranslateRoundName(
            "Losers Round 14", 300) == "Losers Semi-Final"
        assert StartGGDataProvider.TranslateRoundName(
            "Losers Round 15", 300) == "Losers Final"
        # Ladder exhausted -> fall back to the numbered notation.
        assert StartGGDataProvider.TranslateRoundName(
            "Losers Round 16", 300) == "Losers Round 16"

    def test_losers_full_bracket_ends_at_top8(self):
        # Full 512 bracket: 13 numbered losers rounds ending at TOP8.
        assert StartGGDataProvider.TranslateRoundName(
            "Losers Round 13", 512) == "Losers TOP8"

    def test_presplit_winners_skip_entrant_step(self):
        # Later phase entered pre-split (TOP64 = 32W/32L): the leading losers
        # round eliminates before winners round 1, so WR1 starts one rung
        # down the 3*2^n ladder instead of at TOP{entrants}.
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 1", 64, presplit=True) == "Winners TOP48"
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 2", 64, presplit=True) == "Winners TOP24"
        # TOP96 phase (32W/64L): winners also opens at 96/2 = 48.
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Round 1", 96, presplit=True) == "Winners TOP48"

    def test_presplit_losers_unchanged(self):
        # The losers ladder is anchor-based either way: LR1 is the phase's
        # first elimination round with the full field still alive.
        assert StartGGDataProvider.TranslateRoundName(
            "Losers Round 1", 64, presplit=True) == "Losers TOP64"
        assert StartGGDataProvider.TranslateRoundName(
            "Losers Round 2", 64, presplit=True) == "Losers TOP48"

    def test_named_rounds_convert_in_earlier_phases(self):
        """Start.gg names each phase bracket's deepest rounds WQF/WSF/...
        With the numeric round they convert to the event-wide alive count:
        an early phase's phase-local final becomes its honest TOP-N."""
        # Pool bracket's Winners Semi-Final, round 4 of a 315-entrant event.
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Semi-Final", 315, roundNumber=4) == "Winners TOP48"
        # Pool bracket's Losers Quarter-Final, 6th losers round.
        assert StartGGDataProvider.TranslateRoundName(
            "Losers Quarter-Final", 315, roundNumber=-6) == "Losers TOP64"

    def test_named_rounds_round_trip_in_final_phase(self):
        """True finals sit exactly on the remap values, so converting them
        returns the same conventional name."""
        # TOP8 phase (presplit, anchor 8): WSF is winners round 1.
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Semi-Final", 8, presplit=True,
            roundNumber=1) == "Winners Semi-Final"
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Final", 8, presplit=True,
            roundNumber=2) == "Winners Final"
        assert StartGGDataProvider.TranslateRoundName(
            "Losers Quarter-Final", 8, presplit=True,
            roundNumber=-2) == "Losers Quarter-Final"
        # TOP64 final phase: WQF is winners round 3 (8 left on that side).
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Quarter-Final", 64, presplit=True,
            roundNumber=3) == "Winners Quarter-Final"

    def test_named_rounds_without_round_number_keep_names(self):
        assert StartGGDataProvider.TranslateRoundName(
            "Winners Semi-Final", 315) == "Winners Semi-Final"

    def test_grand_final_never_converts(self):
        assert StartGGDataProvider.TranslateRoundName(
            "Grand Final", 315, roundNumber=3) == "Grand Final"
        assert StartGGDataProvider.TranslateRoundName(
            "Grand Final Reset", 315, roundNumber=4) == "Grand Final Reset"

    def test_generic_round_unaffected(self):
        assert StartGGDataProvider.TranslateRoundName(
            "Round 1", 300) == "Round 1"

    def test_metadata_uses_phase_num_seeds(self):
        """phase.numSeeds anchors the conversion (event fallback unused).
        Being smaller than the event, the phase is pre-split: WR1 opens on
        the ladder (TOP192) and WR2 is one halving further."""
        provider = _make_provider(numEntrants=1000)
        data = _new_api_set_basic()
        data["fullRoundText"] = "Winners Round 2"
        data["phaseGroup"]["phase"]["numSeeds"] = 300
        result = provider.ParseMatchDataNewApi(data)
        assert result["round_name"] == "Winners TOP96"

    def test_metadata_falls_back_to_event_entrants(self):
        provider = _make_provider(numEntrants=300)
        data = _new_api_set_basic()
        data["fullRoundText"] = "Winners Round 2"
        result = provider.ParseMatchDataNewApi(data)
        assert result["round_name"] == "Winners TOP192"

    def test_metadata_smaller_phase_is_presplit(self):
        """A phase smaller than the event (e.g. pools -> TOP64) enters
        pre-split, so its winners round 1 skips the TOP{entrants} step."""
        provider = _make_provider(numEntrants=315)
        data = _new_api_set_basic()
        data["fullRoundText"] = "Winners Round 1"
        data["phaseGroup"]["phase"]["numSeeds"] = 64
        result = provider.ParseMatchDataNewApi(data)
        assert result["round_name"] == "Winners TOP48"

    def test_metadata_full_size_phase_is_not_presplit(self):
        provider = _make_provider(numEntrants=300)
        data = _new_api_set_basic()
        data["fullRoundText"] = "Winners Round 1"
        data["phaseGroup"]["phase"]["numSeeds"] = 300
        result = provider.ParseMatchDataNewApi(data)
        assert result["round_name"] == "Winners TOP300"

    def test_metadata_non_double_elim_keeps_round_number(self):
        provider = _make_provider(numEntrants=300)
        data = _new_api_set_basic()
        data["fullRoundText"] = "Winners Round 2"
        data["phaseGroup"]["phase"]["bracketType"] = "SINGLE_ELIMINATION"
        result = provider.ParseMatchDataNewApi(data)
        assert result["round_name"] == "Winners Round 2"


# ===========================================================================
# Tests: ParseMatchDataOldApi
# ===========================================================================

class TestParseMatchDataOldApi:

    def test_basic_scores(self):
        """Core fields: scores and bestOf."""
        provider = _make_provider()
        result = provider.ParseMatchDataOldApi(_old_api_response_basic())

        assert result["team1score"] == 3
        assert result["team2score"] == 2
        assert result["bestOf"] == 5
        # Progression fields were removed together with the qualifier
        # round-name override (rounds now always use the TOP notation).
        assert "winnerProgression" not in result
        assert "loserProgression" not in result

    def test_no_stage_strike_empty(self):
        """No setTask => empty stage_strike and ruleset."""
        provider = _make_provider()
        result = provider.ParseMatchDataOldApi(_old_api_response_basic())
        assert result["stage_strike"] == {}
        assert result["ruleset"] == {}

    def test_not_grand_final(self):
        """Non-GF set should have both losers flags False."""
        provider = _make_provider()
        result = provider.ParseMatchDataOldApi(_old_api_response_basic())
        assert result["team1losers"] is False
        assert result["team2losers"] is False

    def test_grand_final_losers_flags(self):
        """Grand Final: team2 (from losers) should be True."""
        provider = _make_provider()
        result = provider.ParseMatchDataOldApi(_old_api_response_grand_final())
        assert result["team1losers"] is False
        assert result["team2losers"] is True

    def test_grand_final_reset_losers_flags(self):
        """Grand Final Reset: both teams came through losers."""
        provider = _make_provider()
        result = provider.ParseMatchDataOldApi(
            _old_api_response_grand_final_reset()
        )
        assert result["team1losers"] is True
        assert result["team2losers"] is True

    def test_character_selection_from_setup(self):
        """Characters from setup_character task metadata."""
        provider = _make_provider()
        result = provider.ParseMatchDataOldApi(
            _old_api_response_with_char_selection()
        )
        entrants = result["entrants"]
        # P1 picked Mario (id=1)
        assert entrants[0][0]["mains"] == ["Mario", 0]
        # P2 picked Luigi (id=2)
        assert entrants[1][0]["mains"] == ["Luigi", 0]

    def test_character_selection_from_report(self):
        """Characters from report task selections."""
        provider = _make_provider()
        result = provider.ParseMatchDataOldApi(
            _old_api_response_with_report_selections()
        )
        entrants = result["entrants"]
        # P1: Bowser (id=3), P2: Mario (id=1)
        assert entrants[0][0]["mains"] == ["Bowser", 0]
        assert entrants[1][0]["mains"] == ["Mario", 0]

    def test_stage_strike_data(self):
        """Stage strike state from setup_strike task."""
        provider = _make_provider()
        result = provider.ParseMatchDataOldApi(
            _old_api_response_with_stage_strike()
        )
        ss = result["stage_strike"]
        assert ss["selectedStage"] == "smashville"
        # P1 struck Battlefield, P2 struck Final Destination
        assert "battlefield" in ss["strikedBy"][0]
        assert "fd" in ss["strikedBy"][1]
        assert ss["currGame"] == 5  # 3 + 2

    def test_stage_strike_neutral_stages(self):
        """Ruleset neutral stages from stage strike data."""
        provider = _make_provider()
        result = provider.ParseMatchDataOldApi(
            _old_api_response_with_stage_strike()
        )
        rs = result["ruleset"]
        codenames = [s["codename"] for s in rs["neutralStages"]]
        assert "battlefield" in codenames
        assert "fd" in codenames
        assert "smashville" in codenames
        assert rs["useDSR"] is False
        assert rs["useMDSR"] is False

    def test_empty_char_fallback_to_characterIds(self):
        """When no selection data, fall back to entrantXCharacterIds."""
        resp = _old_api_response_basic()
        resp["entities"]["sets"]["entrant1CharacterIds"] = [2]  # Luigi
        resp["entities"]["sets"]["entrant2CharacterIds"] = [3]  # Bowser
        provider = _make_provider()
        result = provider.ParseMatchDataOldApi(resp)
        entrants = result["entrants"]
        assert entrants[0][0]["mains"] == ["Luigi", 0]
        assert entrants[1][0]["mains"] == ["Bowser", 0]


# ===========================================================================
# Tests: ProcessFutureSet (the next-set preview) -- player locations (S1c)
# ===========================================================================

def _future_player(result, team):
    return result["team"][str(team)]["player"]["1"]


class TestProcessFutureSetLocations:
    """Where a next-set preview's players come from. It used to hand out the
    country table's own region dict with `asset` written into it, so what
    the Web's get_states returned depended on which sets had been looked at
    (ADR-005 S1c)."""

    def test_country_and_region_come_with_their_flags(self):
        catalog = CountryCatalog.instance
        result = _make_provider().ProcessFutureSet(_new_api_set_basic(), "")
        p2 = _future_player(result, 2)

        assert p2["country"] == catalog.BasicCountryInfo("JP")
        assert p2["country"]["code"] == "JP" and p2["country"]["asset"]
        # City "Tokyo" resolves to the region the state combo keys as 13,
        # and the region's flag is resolved on the way out.
        assert p2["state"] == catalog.State("JP", "13")
        assert p2["state"]["original_code"] == "13"
        assert p2["state"]["asset"] == state_flag_path("JP", "13")

    def test_a_raw_region_the_table_does_not_know_is_empty(self):
        """ProcessEntrantData passes an unresolvable Start.gg state through
        verbatim; it is not a key of the region table, so the preview gets
        {} rather than a lookup error or the raw string."""
        _set = _new_api_set_basic()
        location = (_set["slots"][1]["entrant"]["participants"][0]
                    ["user"]["location"])
        location.update({"state": "Atlantis", "city": None})

        p2 = _future_player(_make_provider().ProcessFutureSet(_set, ""), 2)

        assert p2["state"] == {}
        assert p2["country"]["code"] == "JP"

    def test_the_answer_is_a_copy_of_the_catalog(self):
        snap = CountryCatalog.instance.Current()
        provider = _make_provider()
        p2 = _future_player(
            provider.ProcessFutureSet(_new_api_set_basic(), ""), 2)

        assert p2["country"] is not snap.basicInfo["JP"]
        assert p2["state"] is not snap.countries["JP"]["states"]["13"]
        # Nothing was written into the table on the way out...
        assert "asset" not in snap.countries["JP"]["states"]["13"]
        # ...and a caller editing its answer changes no later answer.
        p2["country"]["name"] = "CHANGED"
        p2["state"]["name"] = "CHANGED"
        p2["state"]["extra"] = 1
        again = _future_player(
            provider.ProcessFutureSet(_new_api_set_basic(), ""), 2)
        assert again["country"]["name"] != "CHANGED"
        assert again["state"]["name"] != "CHANGED"
        assert "extra" not in again["state"]


# ===========================================================================
# Tests: ProcessEntrantData
# ===========================================================================

class TestProcessEntrantData:

    def test_basic_player_data(self):
        """Player prefix, gamerTag, name extraction."""
        entrant = {
            "player": {
                "id": 1001,
                "prefix": "TSM",
                "gamerTag": "Tweek",
                "name": "Gavin",
                "sets": {"nodes": []},
            },
            "user": {
                "id": 2001,
                "authorizations": [],
                "genderPronoun": None,
                "images": [],
                "location": None,
            },
        }
        result = StartGGDataProvider.ProcessEntrantData(entrant)
        assert result["prefix"] == "TSM"
        assert result["gamerTag"] == "Tweek"
        assert result["name"] == "Gavin"
        assert result["id"] == [1001, 2001]

    def test_twitter_extraction(self):
        entrant = {
            "player": {"id": 1, "prefix": None, "gamerTag": "P1", "name": None},
            "user": {
                "id": 2,
                "authorizations": [{"externalUsername": "p1twitter"}],
                "images": [],
            },
        }
        result = StartGGDataProvider.ProcessEntrantData(entrant)
        assert result["twitter"] == "p1twitter"

    def test_country_and_state_lookup(self):
        entrant = {
            "player": {"id": 1, "prefix": None, "gamerTag": "P1", "name": None},
            "user": {
                "id": 2,
                "authorizations": [],
                "images": [],
                "location": {
                    "country": "Japan",
                    "state": None,
                    "city": "Tokyo",
                },
            },
        }
        result = StartGGDataProvider.ProcessEntrantData(entrant)
        assert result["country_code"] == "JP"
        # No direct state field, so the city falls back through
        # CountryCatalog.FindState and resolves to the prefecture iso2.
        assert result["state_code"] == "13"

    def test_no_user_gives_zero_id(self):
        """When user is None/falsy, id should be [player_id, 0]."""
        entrant = {
            "player": {"id": 1001, "prefix": None, "gamerTag": "P1", "name": None},
            "user": None,
        }
        result = StartGGDataProvider.ProcessEntrantData(entrant)
        assert result["id"] == [1001, 0]

    def test_mains_from_set_data(self):
        """Character mains from provided set data."""
        entrant = {
            "player": {
                "id": 1001,
                "prefix": None,
                "gamerTag": "P1",
                "name": None,
                "sets": {"nodes": []},
            },
            "user": {
                "id": 2001,
                "authorizations": [],
                "images": [],
            },
        }
        set_data = [
            {
                "games": [
                    {
                        "selections": [
                            {
                                "selectionValue": 2,  # Luigi
                                "entrant": {
                                    "participants": [
                                        {"player": {"id": 1001}}
                                    ]
                                },
                            }
                        ]
                    }
                ]
            }
        ]
        result = StartGGDataProvider.ProcessEntrantData(entrant, set_data)
        assert result.get("startggMains") is not None
        # Most common character = Luigi (id=2)
        assert result["startggMains"][0][0] == 2
        # Resolved through the game asset catalog, keyed by the loaded game
        assert result["mains"] == {"tgame": [["Luigi"]]}


# ===========================================================================
# Tests: _parse_sets_to_rounds (shared by GetTournamentPhaseGroup /
# GetAnalysisPhaseGroup — pure transform, no network)
# ===========================================================================

def _set_node(id, round, **kw):
    return {
        "id": id,
        "round": round,
        "identifier": kw.get("identifier", "A"),
        "entrant1Score": kw.get("e1", 0),
        "entrant2Score": kw.get("e2", 0),
        "state": kw.get("state", 1),
        "fullRoundText": kw.get("frt", "Round"),
        "slots": kw.get("slots", []),
    }


class TestParseSetsToRounds:

    def test_groups_by_round_key(self):
        sets = [_set_node("1", 1), _set_node("2", -1), _set_node("3", 1)]
        result = StartGGDataProvider._parse_sets_to_rounds(sets)
        assert set(result.keys()) == {"1", "-1"}
        assert len(result["1"]) == 2
        assert len(result["-1"]) == 1

    def test_entry_fields_and_slots(self):
        slot = {"prereqType": "set", "prereqId": "p1",
                "prereqPlacement": 2, "seed": {"seedNum": 5}}
        sets = [_set_node("99", 3, e1=2, e2=1, state=3, slots=[slot])]
        entry = StartGGDataProvider._parse_sets_to_rounds(sets)["3"][0]
        assert entry["id"] == "99"
        assert entry["identifier"] == "A"
        assert entry["score"] == [2, 1]
        assert entry["finished"] is True
        assert entry["slots"][0] == {
            "prereqType": "set", "prereqId": "p1",
            "prereqPlacement": 2, "seedNum": 5,
        }

    def test_round_name_adds_the_full_round_text(self):
        without = StartGGDataProvider._parse_sets_to_rounds(
            [_set_node("1", 1, frt="Winners Final")])
        assert "fullRoundText" not in without["1"][0]
        named = StartGGDataProvider._parse_sets_to_rounds(
            [_set_node("1", 1, frt="Winners Final")],
            round_name=lambda node: f"named {node['fullRoundText']}")
        assert named["1"][0]["fullRoundText"] == "named Winners Final"

    def test_not_finished(self):
        result = StartGGDataProvider._parse_sets_to_rounds(
            [_set_node("1", 1, state=1)])
        assert result["1"][0]["finished"] is False

    def test_preview_sort_by_trailing_segment(self):
        # preview ids sort by the trailing numeric segment, not lexically
        sets = [
            _set_node("preview_1_1_2", 1),
            _set_node("preview_1_1_11", 1),
            _set_node("preview_1_1_1", 1),
        ]
        ids = [e["id"] for e in
               StartGGDataProvider._parse_sets_to_rounds(sets)["1"]]
        assert ids == ["preview_1_1_1", "preview_1_1_2", "preview_1_1_11"]

    def test_skips_null_round(self):
        result = StartGGDataProvider._parse_sets_to_rounds(
            [_set_node("1", 1), _set_node("2", None)])
        assert list(result.keys()) == ["1"]

    def test_empty_and_none_input(self):
        assert StartGGDataProvider._parse_sets_to_rounds([]) == {}
        assert StartGGDataProvider._parse_sets_to_rounds(None) == {}


# ===========================================================================
# Tests: what the set selection takes from the provider
# ===========================================================================

class TestSetSelectionAnswers:
    """What the set selection's lists (core's SetSelectionService, ADR-005 S4v)
    take from the real provider: the strict stations, and the rows of what the
    real parse answers."""

    def _provider(self, answer):
        provider = _make_provider()
        provider.url = "https://www.start.gg/tournament/t/event/e"
        provider.QueryRequests = answer
        return provider

    @pytest.mark.parametrize("answer", [
        {}, {"data": {}}, {"data": None}, {"data": {"event": None}}])
    def test_no_answer_on_the_stations_raises_when_strict(self, answer):
        provider = self._provider(lambda *a, **kw: answer)
        with pytest.raises(LookupError):
            provider.GetStations(strict=True)
        assert provider.GetStations() == []    # what the station window has

    def test_what_a_stations_request_raised_is_raised_when_strict(self):
        def fake(*a, **kw):
            raise ConnectionError("probe")

        provider = self._provider(fake)
        with pytest.raises(ConnectionError):
            provider.GetStations(strict=True)
        assert provider.GetStations() == []

    @pytest.mark.parametrize("event", [
        {"stations": {"nodes": []}, "tournament": {"streamQueue": []}},
        {"stations": None, "tournament": None}])
    def test_an_event_with_no_stations_answers_empty_when_strict(self, event):
        provider = self._provider(lambda *a, **kw: {"data": {"event": event}})
        assert provider.GetStations(strict=True) == []

    def test_the_rows_of_the_stations(self):
        from src.core.SetSelectionService import StationRows

        provider = self._provider(lambda *a, **kw: {"data": {"event": {
            "stations": {"nodes": [
                {"id": 77, "number": 4, "streamId": 5},
                {"id": 78, "number": 5, "streamId": None}]},
            "tournament": {"streamQueue": [
                {"stream": {"id": 5, "streamName": "channel"}}]}}}})
        answer = provider.GetStations(strict=True)
        assert answer == provider.GetStations()
        assert StationRows(answer) == [
            {"type": "station", "id": 77, "identifier": 4, "stream": "channel"},
            {"type": "station", "id": 78, "identifier": 5, "stream": ""},
            {"type": "stream", "id": 5, "identifier": "channel", "stream": ""}]

    def test_a_row_of_a_parsed_set_has_nothing_of_the_person(self):
        """The parse puts the real name, the handle and the location in what
        it answers; the list, a READ, is the bracket's public names."""
        from src.core.SetSelectionService import SetRow

        parsed = _make_provider().ParseMatchDataNewApi(_new_api_set_basic())
        side = parsed["entrants"][0][0]
        assert side["name"] == "Gavin" and side["twitter"] == "tweaborned"

        row = SetRow(parsed)
        assert row["id"] == 12345
        assert row["round"] == parsed["round_name"]
        assert row["phase"] == "Top 8" and row["pool"] == parsed["tournament_pool"]
        assert row["stream"] == "btssmash" and row["station"] == "1"
        assert row["p1"] == {"name": parsed["p1_name"], "members": ["Tweek"]}
        text = json.dumps(row)
        for private in ("Gavin", "tweaborned", "Hoboken", "He/Him", "tweek.png"):
            assert private not in text


# ===========================================================================
# Tests: _split_gf_reset (pure, in-place grand-final reset split)
# ===========================================================================

class TestSplitGfReset:

    def test_splits_when_no_progressions(self):
        finalSets = {"1": [{"id": "a"}], "2": [{"id": "gf"}, {"id": "reset"}]}
        StartGGDataProvider._split_gf_reset(finalSets, [])
        assert finalSets["2"] == [{"id": "gf"}]
        assert finalSets["3"] == [{"id": "reset"}]

    def test_no_split_when_progressions_present(self):
        finalSets = {"2": [{"id": "gf"}, {"id": "reset"}]}
        StartGGDataProvider._split_gf_reset(finalSets, [123])
        assert finalSets["2"] == [{"id": "gf"}, {"id": "reset"}]
        assert "3" not in finalSets

    def test_no_split_when_single_set(self):
        finalSets = {"2": [{"id": "gf"}]}
        StartGGDataProvider._split_gf_reset(finalSets, None)
        assert finalSets["2"] == [{"id": "gf"}]
        assert "3" not in finalSets

    def test_ignores_negative_rounds(self):
        # GF detection only looks at positive rounds; losers bracket untouched
        finalSets = {"-1": [{"id": "l1"}, {"id": "l2"}], "1": [{"id": "w"}]}
        StartGGDataProvider._split_gf_reset(finalSets, [])
        assert "2" not in finalSets
        assert finalSets["-1"] == [{"id": "l1"}, {"id": "l2"}]


# ===========================================================================
# Tests: GetMatches (parallel paginated set fetch)
# ===========================================================================

@pytest.mark.usefixtures("fanout")
class TestGetMatchesPagination:

    def _paged_response(self, ids, totalPages):
        nodes = []
        for i in ids:
            node = _new_api_set_basic()
            node["id"] = i
            nodes.append(node)
        return {"data": {"event": {"sets": {
            "pageInfo": {"totalPages": totalPages},
            "nodes": nodes,
        }}}}

    def _provider(self):
        p = _make_provider()
        p.url = "https://www.start.gg/tournament/t/event/e"
        return p

    def test_pages_assembled_in_order_with_dedupe(self):
        """Pages land out of order (parallel fetch) but assemble by page
        number; a set drifting across a page boundary mid-fetch appears
        once."""
        provider = self._provider()
        pages = {
            1: self._paged_response([11, 12], 3),
            2: self._paged_response([13, 12], 3),  # 12 repeats (page shift)
            3: self._paged_response([14], 3),
        }
        provider.QueryRequests = lambda *a, **kw: pages[
            kw["jsonParams"]["variables"]["page"]]
        result = provider.GetMatches()
        assert [s["id"] for s in result] == [11, 12, 13, 14]

    def test_the_list_looks_up_a_few_groups_cancellably(self):
        """Named losers rounds of groups the list's numbered rounds do not
        tell: _OffsetLookups.LIMIT lookups, each with the list's cancel
        event; the rest keep their names."""
        provider = self._provider()
        provider.numEntrants = 28
        cancel = threading.Event()
        lookups = []
        nodes = []
        for group in range(20, 26):
            node = _new_api_set_basic()
            node["id"] = group
            node["round"] = -8
            node["fullRoundText"] = "Losers Quarter-Final"
            node["phaseGroup"]["id"] = group
            node["phaseGroup"]["phase"]["numSeeds"] = 28
            nodes.append(node)

        def fake(*a, **kw):
            params = kw["jsonParams"]
            if params["operationName"] == "PhaseGroupSetsQuery":
                lookups.append((params["variables"]["id"],
                                kw.get("cancel_event")))
                return _PagedPhaseGroup(_fixture_sets(), [])(*a, **kw)
            return {"data": {"event": {"sets": {
                "pageInfo": {"totalPages": 1},
                "nodes": copy.deepcopy(nodes)}}}}

        provider.QueryRequests = fake
        result = provider.GetMatches(cancel_event=cancel)
        assert lookups == [(20, cancel), (21, cancel), (22, cancel)]
        assert [s["round_name"] for s in result] \
            == ["Losers Quarter-Final"] * 6

    def test_failed_page_gets_second_chance(self):
        """A page whose query exhausted its retries ({}) is re-fetched once
        after the burst instead of silently dropping its sets."""
        provider = self._provider()
        page2Calls = []

        def fake(*a, **kw):
            page = kw["jsonParams"]["variables"]["page"]
            if page == 2:
                page2Calls.append(True)
                if len(page2Calls) == 1:
                    return {}
                return self._paged_response([22], 2)
            return self._paged_response([21], 2)

        provider.QueryRequests = fake
        result = provider.GetMatches()
        assert sorted(s["id"] for s in result) == [21, 22]
        assert len(page2Calls) == 2

    def test_a_page_that_raised_gets_the_same_second_chance(self):
        """A page whose request raised -- not only one that came back empty
        -- is re-fetched once after the burst: on the fan-out lane its
        exception is the lane's to log, and _FetchPages hands the page on as
        failed (None). An intentional change of S3f-3: until then the
        exception came out of the per-call pool's future, and the whole
        list was []."""
        provider = self._provider()
        page2Calls = []

        def fake(*a, **kw):
            page = kw["jsonParams"]["variables"]["page"]
            if page == 2:
                page2Calls.append(_onFanout())
                if len(page2Calls) == 1:
                    raise ConnectionError("probe")
                return self._paged_response([22], 2)
            return self._paged_response([21], 2)

        provider.QueryRequests = fake
        result = provider.GetMatches()
        assert sorted(s["id"] for s in result) == [21, 22]
        # The burst on the lane, the second chance on the calling thread.
        assert page2Calls == [True, False]

    def test_single_page_event(self):
        provider = self._provider()
        provider.QueryRequests = lambda *a, **kw: self._paged_response(
            [31], 1)
        result = provider.GetMatches()
        assert [s["id"] for s in result] == [31]

    def test_empty_event(self):
        provider = self._provider()
        provider.QueryRequests = lambda *a, **kw: self._paged_response([], 0)
        assert provider.GetMatches() == []

    # -- strict: the set selection's fetch tells them apart (ADR-005 S4v) ----

    def test_strict_raises_when_the_first_page_never_answers(self):
        provider = self._provider()
        provider.QueryRequests = lambda *a, **kw: {}
        with pytest.raises(LookupError):
            provider.GetMatches(strict=True)
        assert provider.GetMatches() == []    # what the set window has

    def test_strict_raises_what_a_request_raised(self):
        provider = self._provider()

        def fake(*a, **kw):
            raise ConnectionError("probe")

        provider.QueryRequests = fake
        with pytest.raises(ConnectionError):
            provider.GetMatches(strict=True)
        assert provider.GetMatches() == []

    def test_strict_answers_an_event_with_no_sets(self):
        provider = self._provider()
        provider.QueryRequests = lambda *a, **kw: self._paged_response([], 0)
        missing = []
        assert provider.GetMatches(
            strict=True, failed_pages=missing.append) == []
        assert missing == []

    def test_strict_counts_the_pages_that_stayed_failed(self):
        provider = self._provider()

        def fake(*a, **kw):
            page = kw["jsonParams"]["variables"]["page"]
            if page in (2, 4):
                return {}
            return self._paged_response([page], 4)

        provider.QueryRequests = fake
        missing = []
        result = provider.GetMatches(strict=True, failed_pages=missing.append)
        assert [s["id"] for s in result] == [1, 3]
        assert missing == [2]

    def test_strict_counts_nothing_for_a_page_its_retry_brought_back(self):
        provider = self._provider()
        calls = []

        def fake(*a, **kw):
            page = kw["jsonParams"]["variables"]["page"]
            calls.append(page)
            if page == 2 and calls.count(2) == 1:
                return {}
            return self._paged_response([page], 2)

        provider.QueryRequests = fake
        missing = []
        result = provider.GetMatches(strict=True, failed_pages=missing.append)
        assert sorted(s["id"] for s in result) == [1, 2]
        assert missing == []

    def test_strict_counts_the_pages_a_late_first_page_did_not_ask_for(self):
        """The first page answering only on its retry says how many there are
        too late to ask for them: its sets are all there is, and the rest are
        missing. The set window has the same list, and says nothing of it."""
        provider = self._provider()

        def fake(calls):
            def answer(*a, **kw):
                page = kw["jsonParams"]["variables"]["page"]
                calls.append(page)
                if len(calls) == 1:
                    return {}
                return self._paged_response([page], 3)
            return answer

        calls = []
        provider.QueryRequests = fake(calls)
        missing = []
        result = provider.GetMatches(strict=True, failed_pages=missing.append)
        assert [s["id"] for s in result] == [1]
        assert missing == [2]
        assert calls == [1, 1]

        # Not strict: the same list.
        calls = []
        provider.QueryRequests = fake(calls)
        assert [s["id"] for s in provider.GetMatches()] == [1]
        assert calls == [1, 1]

    def test_the_pages_after_the_first_go_to_the_fan_out_lane(self):
        """Page 1 on the calling thread (it says how many there are), the
        rest on the executor's fan-out lane (ADR-005 S3f-3; a pool of its own
        per call before). The progress moves page by page as each lands,
        reported on the calling thread."""
        provider = self._provider()
        onLane = {}

        def fake(*a, **kw):
            page = kw["jsonParams"]["variables"]["page"]
            onLane[page] = _onFanout()
            return self._paged_response([page * 10], 5)

        provider.QueryRequests = fake
        progress = []
        result = provider.GetMatches(
            progress_callback=lambda done, total: progress.append(
                (done, total, _onFanout())))

        assert [s["id"] for s in result] == [10, 20, 30, 40, 50]
        assert onLane == {1: False, 2: True, 3: True, 4: True, 5: True}
        assert progress == [(done, 5, False) for done in range(1, 6)]

    def test_at_most_four_pages_are_in_flight(self):
        """One list asks for no more pages at a time than its own pool of
        four used to (the fan-out lane has eight threads): the burst start.gg
        sees is unchanged, and the lane keeps room for the other fetches."""
        provider = self._provider()
        lock = threading.Lock()
        inFlight = [0]
        most = [0]
        four = threading.Event()
        release = threading.Event()

        def fake(*a, **kw):
            page = kw["jsonParams"]["variables"]["page"]
            if page == 1:
                return self._paged_response([1], 10)
            with lock:
                inFlight[0] += 1
                most[0] = max(most[0], inFlight[0])
                if inFlight[0] == 4:
                    four.set()
            try:
                release.wait(WAIT)
            finally:
                with lock:
                    inFlight[0] -= 1
            return self._paged_response([page], 10)

        provider.QueryRequests = fake
        result = []
        fetching = threading.Thread(
            target=lambda: result.extend(provider.GetMatches()))
        fetching.start()
        try:
            assert four.wait(WAIT)
            time.sleep(0.2)  # room for a fifth, were there no limit
            assert most[0] == 4
        finally:
            release.set()
            fetching.join(WAIT)

        assert [s["id"] for s in result] == list(range(1, 11))
        assert most[0] == 4

    def test_a_cancel_returns_at_the_next_page_without_waiting_for_the_rest(
            self):
        """The set window asks again while the list loads: the fetch stops
        at the next page that lands and abandons the requests in flight, as
        it did with its own pool."""
        provider = self._provider()
        cancel = threading.Event()
        stuck = threading.Event()
        requested = []

        def fake(*a, **kw):
            page = kw["jsonParams"]["variables"]["page"]
            requested.append(page)
            if page == 1:
                return self._paged_response([1], 10)
            if page == 2:
                cancel.set()
                return self._paged_response([2], 10)
            stuck.wait(WAIT)  # in flight until the test ends
            return self._paged_response([page], 10)

        provider.QueryRequests = fake
        try:
            started = time.monotonic()
            assert provider.GetMatches(cancel_event=cancel) == []
            assert time.monotonic() - started < WAIT / 2
        finally:
            stuck.set()
        # Nothing was asked for after the cancel: the first window only.
        assert set(requested) <= {1, 2, 3, 4, 5}


# ===========================================================================
# Tests: GetMatch (the two APIs in parallel)
# ===========================================================================

_MATCH_NEW = {"id": 5, "isOnline": False, "bestOf": 5, "p1_name": "A",
              "entrants": [[{"gamerTag": "A"}], [{"gamerTag": "B"}]]}
_MATCH_OLD = {"bestOf": 3, "team1score": 2,
              "entrants": [[{"mains": ["Mario", 0]}], [{"mains": []}]]}


@pytest.mark.usefixtures("fanout")
class TestGetMatchInParallel:

    def _provider(self, old, new):
        provider = _make_provider()
        onLane = []

        def half(answer):
            def fetch(setId, progress_callback, cancel_event):
                onLane.append(_onFanout())
                return answer()
            return fetch

        provider._GetMatchTasks = half(old)
        provider._GetMatchNewApi = half(new)
        return provider, onLane

    def test_the_two_halves_merge_as_before(self):
        provider, onLane = self._provider(
            lambda: copy.deepcopy(_MATCH_OLD),
            lambda: copy.deepcopy(_MATCH_NEW))

        result = provider.GetMatch(5)

        # The new API's keys, the legacy half's over them, then the
        # entrants of the new API with the legacy mains (offline: no bestOf).
        assert list(result) == ["id", "isOnline", "bestOf", "p1_name",
                                "entrants", "team1score",
                                "has_selection_data"]
        assert result == {
            "id": 5, "isOnline": False, "bestOf": None, "p1_name": "A",
            "entrants": [[{"gamerTag": "A", "mains": ["Mario", 0]}],
                         [{"gamerTag": "B"}]],
            "team1score": 2, "has_selection_data": True,
        }
        assert onLane == [True, True]

    def test_a_half_that_has_not_answered_in_time_is_empty(self):
        gate = threading.Event()

        def late():
            gate.wait(WAIT)
            return copy.deepcopy(_MATCH_OLD)

        provider, _onLane = self._provider(
            late, lambda: copy.deepcopy(_MATCH_NEW))
        provider._request_timeout_secs = 0.2
        try:
            started = time.monotonic()
            result = provider.GetMatch(5)
            assert time.monotonic() - started < WAIT / 2
        finally:
            gate.set()

        assert result == {
            "id": 5, "isOnline": False, "bestOf": None, "p1_name": "A",
            "entrants": [[{"gamerTag": "A"}], [{"gamerTag": "B"}]],
        }


# ===========================================================================
# Tests: the shutdown (ADR-005 S3f-3)
# ===========================================================================

class _Answer:
    def __init__(self, payload):
        self.status_code = 200
        self.text = json.dumps(payload)


@pytest.mark.parametrize("fetch", ["set", "set list", "recent sets"])
def test_after_the_shutdown_a_fetch_answers_at_once_and_asks_nothing(
        fanout, monkeypatch, fetch):
    """Once the executor stops, the parallel requests not started are
    cancelled and the fetch takes their default at once (not at its
    timeout), and QueryRequests sends nothing more."""
    provider = _make_provider()
    provider.url = "https://www.start.gg/tournament/t/event/e"
    sent = []

    def post(url, **kwargs):
        sent.append(kwargs["json"]["variables"])
        if fetch == "set list":
            # The first page says there are five; the app quits now.
            fanout.shutdown(WAIT)
            return _Answer({"data": {"event": {"sets": {
                "pageInfo": {"totalPages": 5}, "nodes": []}}}})
        raise AssertionError("a request after the shutdown")

    monkeypatch.setattr(_startgg_mod.requests, "post", post)
    monkeypatch.setattr(_startgg_mod.requests, "get", post)
    if fetch != "set list":
        fanout.shutdown(WAIT)

    started = time.monotonic()
    if fetch == "set":
        result = provider.GetMatch(5)
        assert result == {"entrants": []}
    elif fetch == "set list":
        assert provider.GetMatches() == []
    else:
        # Every page cancelled: no head-to-head to answer (and nothing
        # would deliver one now).
        answers = []
        provider.GetRecentSets([1, 10], [2, 20], 1386,
                               types.SimpleNamespace(emit=answers.append),
                               7, None, None)
        assert answers == []
    assert time.monotonic() - started < 2

    assert len(sent) == (1 if fetch == "set list" else 0)


@pytest.mark.parametrize("fetch", ["set", "set list", "recent sets"])
def test_without_a_task_executor_a_fetch_fails_loudly_and_asks_nothing(
        monkeypatch, fetch):
    """No executor (bootstrap_core() has not run) was an AttributeError
    that the fetch's own error handling turned into an empty answer -- a
    set with no entrants, an empty list, a head-to-head of no sets. Now the
    fetch raises, saying what is missing, before any request (S3f-3
    review)."""
    monkeypatch.setattr(TaskExecutor, "instance", None)
    provider = _make_provider()
    provider.url = "https://www.start.gg/tournament/t/event/e"
    sent = []
    provider.QueryRequests = lambda *a, **kw: sent.append(kw) or {}
    answers = []

    with pytest.raises(RuntimeError, match="no TaskExecutor.instance"):
        if fetch == "set":
            provider.GetMatch(5)
        elif fetch == "set list":
            provider.GetMatches()
        else:
            provider.GetRecentSets([1, 10], [2, 20], 1386,
                                   types.SimpleNamespace(emit=answers.append),
                                   7, None, None)

    assert sent == [] and answers == []


# ===========================================================================
# Tests: unknown character ids in the legacy half (LIVE-BUG-3)
# ===========================================================================

# Neither the fixture's start.gg table nor any installed pack knows this id,
# so it is an unknown character by construction.
_UNKNOWN_CHARACTER_ID = 9999


class TestOldApiUnknownCharacterIds:
    """A character the installed assets do not know must cost only itself.

    CharacterFromStartGGId returns None for any start.gg character id no
    installed game pack maps -- no pack installed at all, a modded roster, a
    character start.gg added since the pack was built.
    _build_entrants_old_api subscripted that None with [0], so one
    unrecognised id raised TypeError out of the whole legacy parse; the
    caller logs it and hands back {}, which silently costs the set its
    bestOf, stage_strike, striked stages, losers flags and currPlayer.
    Nothing about that failure mentions characters, and it only happens on a
    machine with no assets installed -- which is every fresh install.
    """

    def test_an_unknown_selection_keeps_the_rest_of_the_set(self):
        resp = _old_api_response_with_char_selection()
        resp["entities"]["setTask"][0]["metadata"]["charSelections"] = {
            "5001": [_UNKNOWN_CHARACTER_ID],
            "5002": [2],  # Luigi
        }
        provider = _make_provider()

        result = provider.ParseMatchDataOldApi(resp)

        # The fields the exception used to take down with it.
        assert result["bestOf"] == 5
        assert result["team1score"] == 3
        assert result["team2score"] == 2
        assert result["team1losers"] is False
        assert result["team2losers"] is False
        assert "currPlayer" in result
        # ...and the entrant that *was* recognised still has its character.
        assert result["entrants"][1][0]["mains"] == ["Luigi", 0]

    def test_the_unknown_character_is_skipped_not_faked(self):
        resp = _old_api_response_with_char_selection()
        resp["entities"]["setTask"][0]["metadata"]["charSelections"] = {
            "5001": [_UNKNOWN_CHARACTER_ID],
            "5002": [_UNKNOWN_CHARACTER_ID],
        }
        provider = _make_provider()

        result = provider.ParseMatchDataOldApi(resp)

        # No entry at all rather than one holding None: the player widget
        # reads mains[0] as a character name straight out of this.
        assert result["entrants"] == [[], []]

    def test_a_known_and_an_unknown_selection_for_one_entrant(self):
        resp = _old_api_response_with_char_selection()
        resp["entities"]["setTask"][0]["metadata"]["charSelections"] = {
            "5001": [1, _UNKNOWN_CHARACTER_ID, 3],  # Mario, ???, Bowser
            "5002": [2],
        }
        provider = _make_provider()

        result = provider.ParseMatchDataOldApi(resp)

        assert [e["mains"] for e in result["entrants"][0]] == [
            ["Mario", 0], ["Bowser", 0]]

    def test_an_unknown_id_in_the_characterIds_fallback(self):
        """The same guard on the fallback path, which had a bare except.

        There the TypeError was caught, so the set survived -- but the
        entrant ended up silently without mains and the log showed a
        traceback rather than the character id that was not recognised.
        """
        resp = _old_api_response_basic()
        resp["entities"]["sets"]["entrant1CharacterIds"] = [
            _UNKNOWN_CHARACTER_ID]
        resp["entities"]["sets"]["entrant2CharacterIds"] = [3]  # Bowser
        provider = _make_provider()

        result = provider.ParseMatchDataOldApi(resp)

        assert result["entrants"][0] == []
        assert result["entrants"][1][0]["mains"] == ["Bowser", 0]
        assert result["bestOf"] == 5


# Not a stage of the fixture game.
_UNKNOWN_STAGE_ID = 9999


class TestOldApiUnknownStageIds:
    """The same guard for the stages an entrant already won on.

    _scan_stage_strike_tasks subscripted StageFromStartGGId(...) with [1]
    for every stageWins id, so one stage the loaded game does not know took
    the legacy half down exactly as an unknown character did.
    """

    def test_an_unknown_stage_win_keeps_the_rest_of_the_set(self):
        resp = _old_api_response_with_stage_strike()
        resp["entities"]["setTask"][1]["metadata"]["stageWins"] = {
            "5001": [311, _UNKNOWN_STAGE_ID],  # Battlefield, ???
            "5002": [_UNKNOWN_STAGE_ID],
        }
        provider = _make_provider()

        result = provider.ParseMatchDataOldApi(resp)

        assert result["bestOf"] == 5
        assert result["team1losers"] is False
        assert "currPlayer" in result
        ss = result["stage_strike"]
        # Skipped, not faked: the known win stays, the unknown ones go.
        assert ss["stagesWon"] == [["battlefield"], []]
        assert ss["selectedStage"] == "smashville"
        assert ss["strikedBy"] == [["battlefield"], ["fd"]]
        assert [s["codename"] for s in result["ruleset"]["neutralStages"]] \
            == ["battlefield", "fd", "smashville"]


# ===========================================================================
# Tests: one parse, one game asset snapshot (ADR-005 S1b)
# ===========================================================================

@pytest.fixture
def loadLandsMidParse(_catalog, monkeypatch):
    """A game load lands right after the first start.gg id lookup.

    Both resolvers are wrapped so that every lookup, once answered, replaces
    the catalog's current snapshot with an empty one -- what a load of
    another game does to a parse running on a start.gg worker thread. A
    lookup that went back to Current() instead of the snapshot its parse
    took would come back None from then on.
    """
    for name in ("CharacterFromStartGGId", "StageFromStartGGId"):
        real = getattr(GameAssetCatalog, name)

        def swapping(self, smashgg_id, snapshot=None, _real=real):
            result = _real(self, smashgg_id, snapshot)
            self._current = GameAssetSnapshot()
            return result

        monkeypatch.setattr(GameAssetCatalog, name, swapping)
    # Registers the loaded snapshot for restoring at teardown: the fixture
    # catalog is shared by the whole module.
    monkeypatch.setattr(_catalog, "_current", _catalog.Current())


class TestOneSnapshotPerParse:

    def test_the_old_api_parse(self, loadLandsMidParse):
        resp = _old_api_response_with_stage_strike()
        resp["entities"]["setTask"][1]["metadata"]["charSelections"] = {
            "5001": [1],  # Mario
            "5002": [2],  # Luigi
        }

        result = _make_provider().ParseMatchDataOldApi(resp)

        ss = result["stage_strike"]
        assert ss["selectedStage"] == "smashville"
        assert ss["strikedBy"] == [["battlefield"], ["fd"]]
        assert [s["codename"] for s in result["ruleset"]["neutralStages"]] \
            == ["battlefield", "fd", "smashville"]
        assert [e["mains"] for team in result["entrants"] for e in team] \
            == [["Mario", 0], ["Luigi", 0]]

    def test_the_new_api_parse(self, loadLandsMidParse):
        data = _new_api_set_with_character_selections()
        data["slots"][1]["entrant"]["participants"][0]["player"]["sets"] = {
            "nodes": [{"games": [{"selections": [{
                "selectionValue": 2,  # Luigi
                "entrant": {"participants": [{"player": {"id": 1002}}]},
            }]}]}]}

        result = _make_provider().ParseMatchDataNewApi(data)

        assert [team[0].get("mains") for team in result["entrants"]] \
            == ["Mario", "Luigi"]

    def test_an_entrant(self, loadLandsMidParse):
        entrant = {
            "player": {"id": 1001, "prefix": None, "gamerTag": "P1",
                       "name": None},
            "user": {"id": 2001, "authorizations": [], "images": []},
        }
        selections = [
            {"selectionValue": value,
             "entrant": {"participants": [{"player": {"id": 1001}}]}}
            for value in (1, 1, 3)]  # Mario twice, Bowser once
        setData = [{"games": [{"selections": selections}]}]

        result = StartGGDataProvider.ProcessEntrantData(entrant, setData)

        # The game the mains are keyed under and the mains themselves come
        # from the same snapshot.
        assert result["mains"] == {"tgame": [["Mario"], ["Bowser"]]}


# ===========================================================================
# Tests: the head-to-head asks both players' events (ADR-005 S3e-5 review)
# ===========================================================================

@pytest.mark.usefixtures("fanout")
class TestRecentSets:

    def test_both_directions_are_waited_for_and_read(self, fanout,
                                                      monkeypatch):
        """The workers of the first direction (the first player's events)
        were started but neither waited for nor read: the list was the last
        loop's, so the sets only that player's events held were missing. A
        set both directions found keeps the second's entry, as before.

        All ten pages are one wait on the fan-out lane, bounded by the
        request timeout (ADR-005 S3f-3; Workers on a pool, waited for with
        no bound, before)."""
        mapped = []
        mapFanout = fanout.map_fanout

        def spy(calls, timeout, **kwargs):
            mapped.append((len(calls), timeout))
            return mapFanout(calls, timeout, **kwargs)

        monkeypatch.setattr(fanout, "map_fanout", spy)
        found = {
            (False, 1): [{"id": "A", "timestamp": 300, "seen": "first"},
                         {"id": "B", "timestamp": 100, "seen": "first"}],
            (True, 1): [{"id": "B", "timestamp": 100, "seen": "second"},
                        {"id": "C", "timestamp": 200, "seen": "second"}],
        }
        asked = []

        def worker(id1, id2, page, videogame, inverted, progress_callback,
                   cancel_event):
            asked.append((id1, id2, page, inverted, _onFanout()))
            return found.get((inverted, page), []), True

        provider = _make_provider()
        provider.GetRecentSetsWorker = worker
        answers = []

        provider.GetRecentSets(
            [1, 10], [2, 20], 1386,
            types.SimpleNamespace(emit=answers.append), 7, None, None)

        assert answers == [{"request_time": 7, "sets": [
            {"id": "A", "timestamp": 300, "seen": "first"},
            {"id": "C", "timestamp": 200, "seen": "second"},
            {"id": "B", "timestamp": 100, "seen": "second"},
        ], "answered": True}]
        assert mapped == [(10, provider._request_timeout_secs)]
        assert sorted(asked) == sorted(
            [(["1", "10"], ["2", "20"], page, False, True)
             for page in range(1, 6)]
            + [(["2", "20"], ["1", "10"], page, True, True)
               for page in range(1, 6)])

    def test_a_page_that_does_not_answer_leaves_it_unanswered(self):
        """The head-to-head waited for its pages with no bound: one that
        never answered held the statistic -- and a pool thread -- for good.
        Now it is given up at the request timeout (ADR-005 S3f-3) -- and
        then nothing is answered, as for a fetch that raised: the others'
        sets alone would read as the whole head-to-head (S3f-3 review). The
        statistic stays as its request left it until it is asked again."""
        gate = threading.Event()

        def worker(id1, id2, page, videogame, inverted, progress_callback,
                   cancel_event):
            if (inverted, page) == (False, 1):
                gate.wait(WAIT)  # has not answered by the timeout
                return [{"id": "late", "timestamp": 300}], True
            if (inverted, page) == (True, 1):
                return [{"id": "C", "timestamp": 200}], True
            return [], True

        provider = _make_provider()
        provider.GetRecentSetsWorker = worker
        provider._request_timeout_secs = 0.3
        answers = []
        errors = []
        sink = _startgg_mod.logger.add(
            lambda message: errors.append(str(message)), level="ERROR")
        try:
            started = time.monotonic()
            provider.GetRecentSets(
                [1, 10], [2, 20], 1386,
                types.SimpleNamespace(emit=answers.append), 7, None, None)
            assert time.monotonic() - started < WAIT / 2
        finally:
            _startgg_mod.logger.remove(sink)
            gate.set()

        assert answers == []
        assert [line for line in errors
                if "1 of 10 pages did not answer" in line]

    @pytest.mark.parametrize("foundBy", ["10", "20"],
                             ids=["player 1's events", "player 2's events"])
    @pytest.mark.parametrize("slots", [(1, 2), (2, 1)],
                             ids=["player 1 first", "player 2 first"])
    @pytest.mark.parametrize("won", [1, 2],
                             ids=["player 1 won", "player 2 won"])
    def test_the_score_and_the_winner_name_the_same_side(
            self, won, slots, foundBy):
        """A set start.gg has no score for is a W and an L. They came out
        the wrong way round when the player whose events were asked for was
        in the second slot and had won, while `winner` was right."""
        def startggSet(id_, scores):
            return {
                "id": id_, "fullRoundText": "Round 1",
                "phaseGroup": {"displayIdentifier": "1",
                               "phase": {"name": "Bracket"}},
                # Entrant 101 is player 1, 102 player 2.
                "slots": [{"entrant": {"id": 100 + player, "participants": [
                    {"id": 1000 + player, "player": {"id": player}}]}}
                    for player in slots],
                "entrant1Score": scores and scores[slots[0]],
                "entrant2Score": scores and scores[slots[1]],
                "winnerId": 100 + won}

        points = {won: 3, 3 - won: 1}
        event = {"name": "E", "isOnline": False, "startAt": 100,
                 "tournament": {"name": "T"},
                 "sets": {"nodes": [startggSet("no score", None),
                                    startggSet("scored", points)]}}

        def answer(*_args, jsonParams, **_kwargs):
            asked = jsonParams["variables"]
            found = asked["uid1"] == foundBy and asked["page"] == 1
            return {"data": {"user": {"events": {
                "nodes": [event] if found else []}}}}

        provider = _make_provider()
        provider.QueryRequests = answer
        answers = []
        provider.GetRecentSets(
            [1, 10], [2, 20], 1386,
            types.SimpleNamespace(emit=answers.append), 7, None, None)

        assert {s["id"]: (s["score"], s["winner"])
                for s in answers[0]["sets"]} == {
            "no score": (["W", "L"] if won == 1 else ["L", "W"], won - 1),
            "scored": ([points[1], points[2]], won - 1)}

    @pytest.mark.parametrize("scores", [(None, None), (1, 2)],
                             ids=["no score", "a score so far"])
    def test_a_set_with_no_winner_yet_is_left_out(self, scores):
        """A set still being played (or not started) has no winner. It was
        listed, and counted, as player 1's win."""
        def startggSet(id_, winnerId, scores):
            return {
                "id": id_, "winnerId": winnerId,
                "slots": [{"entrant": {"id": 100 + player, "participants": [
                    {"id": 1000 + player, "player": {"id": player}}]}}
                    for player in (1, 2)],
                "entrant1Score": scores[0], "entrant2Score": scores[1]}

        event = {"name": "E", "startAt": 100, "sets": {"nodes": [
            startggSet("playing", None, scores),
            startggSet("decided", 102, (0, 3))]}}
        provider = _make_provider()
        provider.QueryRequests = lambda *a, **k: {
            "data": {"user": {"events": {"nodes": [event]}}}}
        answers = []
        provider.GetRecentSets(
            [1, 10], [2, 20], 1386,
            types.SimpleNamespace(emit=answers.append), 7, None, None)

        assert [(s["id"], s["winner"]) for s in answers[0]["sets"]] == [
            ("decided", 1)]


class TestGetMatchNewApiNullAnswers:
    """A GraphQL error ({"data": null}) or a missing set is a quiet {}."""

    @staticmethod
    def _levels(provider):
        levels = []
        sink = _startgg_mod.logger.add(
            lambda m: levels.append(m.record["level"].name), level="DEBUG")
        try:
            result = provider._GetMatchNewApi("123", None, None)
        finally:
            _startgg_mod.logger.remove(sink)
        return result, levels

    @pytest.mark.parametrize("answer", [{"data": None}, {"data": {"set": None}}])
    def test_null_answer_warns_without_error(self, answer):
        provider = _make_provider()
        provider.QueryRequests = lambda *a, **k: answer
        result, levels = self._levels(provider)
        assert result == {}
        assert levels.count("ERROR") == 0
        assert levels.count("WARNING") == 1

    def test_empty_answer_keeps_defaults(self):
        provider = _make_provider()
        provider.QueryRequests = lambda *a, **k: {}
        result, levels = self._levels(provider)
        assert result == provider.ParseMatchDataNewApi({})
        assert levels.count("ERROR") == 0


@pytest.mark.usefixtures("fanout")
class TestNullTolerantParsing:
    """A null or omitted field in one row must not empty the whole answer."""

    def test_recent_sets_without_a_timestamp_are_left_out(self):
        found = {(False, 1): [{"id": "N", "timestamp": None},
                              {"id": "S", "timestamp": "x"},
                              {"id": "A", "timestamp": 300},
                              {"id": "B", "timestamp": 100}]}

        def worker(id1, id2, page, videogame, inverted, progress_callback,
                   cancel_event):
            return found.get((inverted, page), []), True

        provider = _make_provider()
        provider.GetRecentSetsWorker = worker
        answers = []
        provider.GetRecentSets(
            [1, 10], [2, 20], 1386,
            types.SimpleNamespace(emit=answers.append), 7, None, None)

        assert [s["id"] for s in answers[0]["sets"]] == ["A", "B"]

    def test_history_standings_absorb_rows_one_by_one(self):
        def standing(event):
            return {"placement": 1, "entrant": {"event": event}}

        nodes = [
            {"placement": 2, "entrant": None},
            standing({"name": "E1", "numEntrants": 8, "startAt": 111,
                      "tournament": {"name": "T1", "images": []}}),
            standing({"name": "E2", "numEntrants": 16,
                      "tournament": {"name": "T2", "startAt": 222,
                                     "images": [{"url": "http://x/p.png"}]}}),
            standing({"name": "E3", "startAt": 333, "tournament": None}),
        ]
        provider = _make_provider()
        provider.QueryRequests = lambda *a, **k: {
            "data": {"player": {"recentStandings": nodes}}}
        answers = []
        errors = []
        sink = _startgg_mod.logger.add(
            lambda message: errors.append(str(message)), level="ERROR")
        try:
            provider.GetPlayerHistoryStandings(
                5, 1, 1386, types.SimpleNamespace(emit=answers.append),
                None, None)
        finally:
            _startgg_mod.logger.remove(sink)

        rows = answers[0]["history_sets"]
        assert [r["event_name"] for r in rows] == ["E1", "E2", "E3"]
        assert [r["event_date"] for r in rows] == [111, 222, 333]
        assert rows[0]["tournament_picture"] is None
        assert rows[1]["tournament_picture"] == "http://x/p.png"
        assert errors == []

    @pytest.mark.parametrize("answer, answered", [
        ({"data": {"player": {"recentStandings": []},
                   "event": {"sets": {"nodes": []}},
                   "user": {"events": {"nodes": []}}}}, True),
        # The retries are spent (or the app is quitting).
        ({}, False),
        ({"data": None, "errors": [{"message": "no"}]}, False),
        # Partial: what is missing reads as "no sets".
        ({"data": {"player": None, "event": None, "user": None},
          "errors": [{"message": "query complexity is too high"}]}, False),
    ], ids=["no sets", "no answer", "refused", "partial"])
    def test_the_statistics_say_whether_start_gg_answered(
            self, answer, answered):
        """All four read as "no sets" / "no standings"; `answered` tells a
        player with none from a fetch that failed."""
        provider = _make_provider()
        provider.url = "https://www.start.gg/tournament/t/event/e"
        provider.QueryRequests = lambda *a, **k: copy.deepcopy(answer)
        answers = []
        callback = types.SimpleNamespace(emit=answers.append)

        provider.GetLastSets(1, "1", callback, None, None)
        provider.GetPlayerHistoryStandings(1, "1", 1386, callback, None, None)
        provider.GetRecentSets([1, 10], [2, 20], 1386, callback, 7, None,
                               None)

        assert answers == [
            {"playerNumber": "1", "last_sets": [], "answered": answered},
            {"playerNumber": "1", "history_sets": [], "answered": answered},
            {"sets": [], "request_time": 7, "answered": answered}]

    def test_one_failed_page_is_a_head_to_head_not_answered(self):
        provider = _make_provider()
        provider.QueryRequests = lambda *a, **k: (
            {} if k["jsonParams"]["variables"]["page"] == 3
            else {"data": {"user": {"events": {"nodes": []}}}})
        answers = []

        provider.GetRecentSets(
            [1, 10], [2, 20], 1386,
            types.SimpleNamespace(emit=answers.append), 7, None, None)

        assert answers == [{"sets": [], "request_time": 7, "answered": False}]

    def test_phase_group_with_a_seed_without_seednum(self):
        def seed(num, name):
            return {"seedNum": num, "entrant": {
                "name": name, "participants": [
                    {"id": 1, "player": {"id": 1, "gamerTag": name},
                     "requiredConnections": []}]}}

        data = {"data": {"phaseGroup": {
            "seeds": {"nodes": [seed(2, "B"), seed(None, "X"), seed(1, "A")]},
            "sets": {"nodes": [_set_node("1", 1)]},
            "progressionsOut": []}}}
        provider = _make_provider()
        provider.QueryRequests = lambda *a, **k: data
        result = provider.GetTournamentPhaseGroup(1)

        assert len(result["entrants"]) == 2
        assert result["sets"]


# ===========================================================================
# Tests: a phase group's sets page by page, and start.gg's refusals
# (the Top 8 import and the match list asked for perPage 9999, which start.gg
# refuses with "query complexity is too high": no sets at all)
# ===========================================================================

PHASE_GROUP_FIXTURE = (PROJECT_ROOT / "tests" / "fixtures"
                       / "startgg_phase_group" / "double_elim_28_sets.json")
COMPLEXITY_REFUSAL = {
    "data": {"phaseGroup": {"seeds": {"nodes": []}, "sets": None,
                            "progressionsOut": []}},
    "errors": [{"message": "Your query complexity is too high. A maximum of "
                           "5000 objects may be returned by each request. "
                           "(actual: 9999)",
                "path": ["phaseGroup", "sets"]}]}


# The 28-entrant group's rounds as the board names them (the set list's
# TOP-N), the rounds with byes alone left out: the set list's and the match
# list's alike.
REAL_GROUP_ROUND_NAMES = {
    1: {"Winners TOP28"}, 2: {"Winners TOP24"},
    3: {"Winners Quarter-Final"}, 4: {"Winners Semi-Final"},
    5: {"Winners Final"}, 6: {"Grand Final", "Grand Final Reset"},
    -3: {"Losers TOP28"}, -4: {"Losers TOP24"}, -5: {"Losers TOP16"},
    -6: {"Losers TOP12"}, -7: {"Losers TOP8"},
    -8: {"Losers Quarter-Final"}, -9: {"Losers Semi-Final"},
    -10: {"Losers Final"}}


def _fixture_sets():
    return json.loads(PHASE_GROUP_FIXTURE.read_text(encoding="utf-8"))["nodes"]


def _fixture_seeds(count=28):
    # Made-up entrants, one per seed of the fixture's group.
    return [{"seedNum": num, "entrant": {
        "name": f"Player {num:02d}", "participants": [
            {"player": {"id": 500 + num, "gamerTag": f"Player {num:02d}"}}]}}
        for num in range(1, count + 1)]


class _PagedPhaseGroup:
    """QueryRequests answering a phase group the way start.gg pages it:
    the group's query is page 1 (with the seeds), PhaseGroupSetsQuery the
    others, `perPage` sets a page with pageInfo.totalPages. `refuse`:
    {page: answer} given instead. `phase`: the group's phase on page 1
    (its numSeeds and bracketType), when given. Records what was asked."""

    def __init__(self, sets, seeds, refuse=None, pageInfo=True, phase=None):
        self.sets = sets
        self.seeds = seeds
        self.phase = phase
        self.refuse = refuse or {}
        self.pageInfo = pageInfo
        self.asked = []

    def __call__(self, *args, **kwargs):
        params = kwargs["jsonParams"]
        variables = params["variables"]
        page = variables.get("page", 1)
        perPage = variables["perPage"]
        self.asked.append((params["operationName"], page, perPage))
        if page in self.refuse:
            return copy.deepcopy(self.refuse[page])
        nodes = self.sets[(page - 1) * perPage:page * perPage]
        sets = {"nodes": copy.deepcopy(nodes)}
        if self.pageInfo:
            sets["pageInfo"] = {
                "totalPages": -(-len(self.sets) // perPage)}
        group = {"sets": sets}
        if page == 1 and params["operationName"] != "PhaseGroupSetsQuery":
            group.update({"seeds": {"nodes": copy.deepcopy(self.seeds)},
                          "seedMap": None, "progressionsOut": []})
            if self.phase is not None:
                group["phase"] = copy.deepcopy(self.phase)
        return {"data": {"phaseGroup": group}}


class TestPhaseGroupPages:

    def test_the_real_group_needs_one_request(self):
        provider = _make_provider()
        provider.QueryRequests = _PagedPhaseGroup(
            _fixture_sets(), _fixture_seeds())
        result = provider.GetTournamentPhaseGroup(3)

        assert provider.QueryRequests.asked == [
            ("TournamentPhaseGroupQuery", 1,
             StartGGDataProvider.PHASE_GROUP_SETS_PER_PAGE)]
        assert sum(len(s) for s in result["sets"].values()) == 95
        assert len(result["entrants"]) == 28
        # The page size stays under start.gg's limit (5000 objects).
        assert StartGGDataProvider.PHASE_GROUP_SETS_PER_PAGE < 5000

    @pytest.mark.parametrize("pageInfo", [True, False],
                             ids=["totalPages", "no pageInfo"])
    def test_every_page_is_fetched(self, monkeypatch, pageInfo):
        """Pages until totalPages, or -- without it -- until one comes back
        short; a set moved across a page boundary counted once."""
        monkeypatch.setattr(StartGGDataProvider, "PHASE_GROUP_SETS_PER_PAGE",
                            40)
        sets = _fixture_sets()
        provider = _make_provider()
        provider.QueryRequests = _PagedPhaseGroup(
            sets + [sets[0]], _fixture_seeds(), pageInfo=pageInfo)
        result = provider.GetTournamentPhaseGroup(3)

        assert provider.QueryRequests.asked == [
            ("TournamentPhaseGroupQuery", 1, 40),
            ("PhaseGroupSetsQuery", 2, 40),
            ("PhaseGroupSetsQuery", 3, 40)]
        ids = [s["id"] for rnd in result["sets"].values() for s in rnd]
        assert sorted(ids) == sorted(s["id"] for s in sets)

    def test_the_analysis_group_pages_too(self, monkeypatch):
        monkeypatch.setattr(StartGGDataProvider, "PHASE_GROUP_SETS_PER_PAGE",
                            50)
        provider = _make_provider()
        provider.QueryRequests = _PagedPhaseGroup(
            _fixture_sets(), _fixture_seeds())
        result = provider.GetAnalysisPhaseGroup(3, strict=True)

        assert [a[0] for a in provider.QueryRequests.asked] == [
            "AnalysisPhaseGroupQuery", "PhaseGroupSetsQuery"]
        assert sum(len(s) for s in result["sets"].values()) == 95
        assert result["sets"]["-8"][0]["fullRoundText"] \
            == "Losers Quarter-Final"

    def test_the_analysis_group_names_the_rounds_as_the_set_list(self):
        """The match list's rounds (the Statistics page) by the set list's
        rule (RoundNameOf): TOP-N, the group's phase anchoring it, the
        losers offset read off the group's own sets -- no lookup."""
        provider = _make_provider(numEntrants=28)
        provider.QueryRequests = _PagedPhaseGroup(
            _fixture_sets(), _fixture_seeds(),
            phase={"numSeeds": 28, "bracketType": "DOUBLE_ELIMINATION"})
        result = provider.GetAnalysisPhaseGroup(3, strict=True)

        assert [a[0] for a in provider.QueryRequests.asked] == [
            "AnalysisPhaseGroupQuery"]
        names = {}
        for roundKey, sets in result["sets"].items():
            for entry in sets:
                if any(slot.get("prereqType") == "bye"
                       for slot in entry["slots"]):
                    continue
                # The reset split off the grand final's round (6 -> 7).
                key = min(int(roundKey), 6)
                names.setdefault(key, set()).add(entry["fullRoundText"])
        assert names == REAL_GROUP_ROUND_NAMES
        assert {s["fullRoundText"] for s in result["sets"]["7"]} \
            == {"Grand Final Reset"}

    def test_a_matchmaking_group_keeps_start_ggs_text(self):
        """No board name (a matchmaking group's is ""): the match list
        shows start.gg's text, as before, not a name Bracket.GetRoundName
        works out of an empty one."""
        provider = _make_provider(numEntrants=28)
        provider.QueryRequests = _PagedPhaseGroup(
            _fixture_sets(), _fixture_seeds(),
            phase={"numSeeds": 28, "bracketType": "MATCHMAKING"})
        result = provider.GetAnalysisPhaseGroup(3, strict=True)

        raw = {node["id"]: node["fullRoundText"] for node in _fixture_sets()}
        named = [(entry["id"], entry["fullRoundText"])
                 for sets in result["sets"].values() for entry in sets]
        assert len(named) == 95
        assert named == [(id_, raw[id_]) for id_, _ in named]

    @pytest.mark.parametrize("page", [1, 2], ids=["first", "second"])
    def test_a_refused_page_is_a_failure_not_fewer_sets(self, monkeypatch,
                                                         page):
        """start.gg's errors (a 200 whose sets are null) used to read as a
        group with no sets: rounds=0, "too small", nothing said."""
        monkeypatch.setattr(StartGGDataProvider, "PHASE_GROUP_SETS_PER_PAGE",
                            50)
        errors = []
        sink = _startgg_mod.logger.add(
            lambda message: errors.append(str(message)), level="ERROR")
        try:
            provider = _make_provider()
            provider.QueryRequests = _PagedPhaseGroup(
                _fixture_sets(), _fixture_seeds(),
                refuse={page: COMPLEXITY_REFUSAL})
            assert provider.GetTournamentPhaseGroup(3) == {}
            assert provider.GetAnalysisPhaseGroup(3) == {
                "entrants": [], "sets": {}, "progressionsOut": []}
            with pytest.raises(LookupError, match="complexity is too high"):
                provider.GetTournamentPhaseGroup(3, strict=True)
            with pytest.raises(LookupError, match="complexity is too high"):
                provider.GetAnalysisPhaseGroup(3, strict=True)
        finally:
            _startgg_mod.logger.remove(sink)
        assert any("complexity is too high" in line for line in errors)

    @pytest.mark.parametrize("page", [1, 2], ids=["first", "second"])
    def test_null_sets_without_errors_are_a_failure(self, monkeypatch, page):
        """A page whose sets are null is no page, `errors` or not."""
        monkeypatch.setattr(StartGGDataProvider, "PHASE_GROUP_SETS_PER_PAGE",
                            50)
        nullSets = {"data": {"phaseGroup": {
            "seeds": {"nodes": []}, "sets": None, "progressionsOut": []}}}
        provider = _make_provider()
        provider.QueryRequests = _PagedPhaseGroup(
            _fixture_sets(), _fixture_seeds(), refuse={page: nullSets})
        assert provider.GetTournamentPhaseGroup(3) == {}
        with pytest.raises(LookupError, match="no sets"):
            provider.GetTournamentPhaseGroup(3, strict=True)
        with pytest.raises(LookupError, match="no sets"):
            provider.GetAnalysisPhaseGroup(3, strict=True)
        assert provider._losersOffsets == {}

    @pytest.mark.parametrize("answer", [{}, {"data": {"phaseGroup": None}}],
                             ids=["no answer", "no phase group"])
    def test_no_answer_is_a_failure(self, answer):
        provider = _make_provider()
        provider.QueryRequests = lambda *a, **k: copy.deepcopy(answer)
        assert provider.GetTournamentPhaseGroup(3) == {}
        with pytest.raises(LookupError):
            provider.GetTournamentPhaseGroup(3, strict=True)

    def test_the_real_group_makes_a_top8(self):
        """The scenario's symptom end to end: the fetched group wires into a
        bracket with its rounds, and a Top 8 is made of it."""
        from src.core import Top8Model
        from src.core.Bracket import Bracket
        provider = _make_provider()
        provider.QueryRequests = _PagedPhaseGroup(
            _fixture_sets(), _fixture_seeds())
        data = provider.GetTournamentPhaseGroup(3)
        bracket = Bracket(data)
        assert len(bracket.rounds) >= 16
        extracted = Top8Model.FromBracket(bracket, data["entrants"])
        assert extracted is not None
        players, _matches = extracted
        assert all(players[slot]["name"].startswith("Player ")
                   for slot in Top8Model.PLAYER_SLOTS)


# ===========================================================================
# Tests: the losers side's offset (named losers rounds, TOP-N)
# ===========================================================================

def _node(round_, text, group=None):
    node = {"round": round_, "fullRoundText": text}
    if group is not None:
        node["phaseGroup"] = {"id": group}
    return node


# start.gg's round shapes seen on real groups (ids made up): the losers
# side opens with rounds of byes alone, each also named "Losers Round 1".
# An 18-entrant pool of a 1215-entrant event (progressing 4): -1 .. -3 byes
# only, -4 partly; LR1 is -4.
POOL_18 = [_node(-1, "Losers Round 1"), _node(-2, "Losers Round 1"),
           _node(-3, "Losers Round 1"), _node(-4, "Losers Round 1"),
           _node(-5, "Losers Round 2"), _node(-6, "Losers Round 3"),
           _node(-7, "Losers Round 4"), _node(-8, "Losers Quarter-Final"),
           _node(1, "Winners Round 1"), _node(4, "Winners Semi-Final")]
# The Top 8 phase of the same event (8 seeds, pre-split 4W / 4L).
TOP8_PHASE = [_node(-1, "Losers Round 1"), _node(-2, "Losers Round 1"),
              _node(-3, "Losers Round 1"), _node(-4, "Losers Quarter-Final"),
              _node(-5, "Losers Semi-Final"), _node(-6, "Losers Final"),
              _node(1, "Winners Semi-Final"), _node(2, "Winners Final"),
              _node(3, "Grand Final")]


class TestLosersRoundOffset:

    def test_offsets_of_the_real_shapes(self):
        assert StartGGDataProvider.LosersRoundOffset(_fixture_sets()) == 2
        assert StartGGDataProvider.LosersRoundOffset(POOL_18) == 3
        assert StartGGDataProvider.LosersRoundOffset(TOP8_PHASE) == 2

    def test_no_numbered_losers_round_is_no_offset(self):
        assert StartGGDataProvider.LosersRoundOffset(
            [_node(-3, "Losers Final"), _node(1, "Winners Round 1")]) is None
        assert StartGGDataProvider.LosersRoundOffset([]) is None

    def _set(self, round_, text, group=3, numSeeds=28):
        data = _new_api_set_basic()
        data["round"] = round_
        data["fullRoundText"] = text
        data["phaseGroup"]["id"] = group
        data["phaseGroup"]["phase"]["numSeeds"] = numSeeds
        return data

    def test_the_real_groups_names_have_no_duplicate_losers_final(self):
        """Every set of the 28-entrant group through the set list's parse:
        the numbered rounds by their number, the named ones by their round
        less the offset (2) -- the Losers Quarter-Final is no longer a
        third "Losers Final"."""
        provider = _make_provider(numEntrants=28)
        provider.QueryRequests = _PagedPhaseGroup(_fixture_sets(), [])
        names = {}
        for node in _fixture_sets():
            if any(slot.get("prereqType") == "bye"
                   for slot in node["slots"]):
                continue
            data = self._set(node["round"], node["fullRoundText"])
            names.setdefault(node["round"], set()).add(
                provider.ParseMatchDataNewApi(
                    data, _startgg_mod._OffsetLookups())["round_name"])
        assert names == REAL_GROUP_ROUND_NAMES
        # One lookup for the group, remembered for the rest.
        assert provider.QueryRequests.asked == [
            ("PhaseGroupSetsQuery", 1,
             StartGGDataProvider.PHASE_GROUP_SETS_PER_PAGE)]

    def test_a_set_list_teaches_the_offset_without_a_lookup(self):
        provider = _make_provider(numEntrants=28)
        provider.QueryRequests = MagicMock(
            side_effect=AssertionError("no lookup expected"))
        provider._LearnLosersOffsets(
            [self._set(-5, "Losers Round 3"), self._set(-8, "Losers Quarter-Final")])
        assert provider.ParseMatchDataNewApi(
            self._set(-8, "Losers Quarter-Final"))["round_name"] \
            == "Losers Quarter-Final"

    def test_the_stream_queue_names_with_the_offset(self):
        provider = _make_provider(numEntrants=28)
        provider._losersOffsets["3"] = 2
        data = self._set(-10, "Losers Final")
        data["totalGames"] = 0
        data["slots"] = []
        assert provider.ProcessFutureSet(data, "")["match"] == "Losers Final"
        data = self._set(-8, "Losers Quarter-Final")
        data["totalGames"] = 0
        data["slots"] = []
        assert provider.ProcessFutureSet(data, "")["match"] \
            == "Losers Quarter-Final"

    def test_an_unknown_offset_keeps_the_name(self):
        """A failed lookup is not guessed at (the raw round put the Losers
        Quarter-Final on "Losers Final"), nor remembered: the next list
        asks again."""
        provider = _make_provider(numEntrants=28)
        asked = []

        def fail(*a, **k):
            asked.append(1)
            return {}
        provider.QueryRequests = fail
        for _ in range(2):
            assert provider.ParseMatchDataNewApi(
                self._set(-8, "Losers Quarter-Final"),
                _startgg_mod._OffsetLookups())["round_name"] \
                == "Losers Quarter-Final"
        assert provider._losersOffsets == {}
        assert len(asked) == 2
        # No phase group id (an older answer): no lookup at all.
        data = self._set(-9, "Losers Semi-Final")
        del data["phaseGroup"]["id"]
        provider.QueryRequests = MagicMock(
            side_effect=AssertionError("no lookup expected"))
        assert provider.ParseMatchDataNewApi(
            data, _startgg_mod._OffsetLookups())["round_name"] \
            == "Losers Semi-Final"

    def test_a_sets_own_fetch_never_looks_the_offset_up(self):
        """The set load and the follow's polling (GetMatch, no lookups):
        the offset remembered, else the name as start.gg gives it -- no
        request beside the set's own."""
        provider = _make_provider(numEntrants=28)
        provider.QueryRequests = MagicMock(
            side_effect=AssertionError("no lookup expected"))
        assert provider.ParseMatchDataNewApi(
            self._set(-8, "Losers Quarter-Final"))["round_name"] \
            == "Losers Quarter-Final"
        data = self._set(-10, "Losers Final")
        data["totalGames"] = 0
        data["slots"] = []
        assert provider.ProcessFutureSet(data, "")["match"] == "Losers Final"
        assert provider._losersOffsets == {}
        provider._losersOffsets["3"] = 2
        assert provider.ParseMatchDataNewApi(
            self._set(-7, "Losers Round 5"))["round_name"] == "Losers TOP8"

    def test_a_set_list_looks_up_a_few_groups_at_most(self):
        """One list looks up _OffsetLookups.LIMIT groups; the others keep
        their names until a later list."""
        provider = _make_provider(numEntrants=28)
        provider.QueryRequests = _PagedPhaseGroup(_fixture_sets(), [])
        lookups = _startgg_mod._OffsetLookups()
        names = [provider.ParseMatchDataNewApi(
            self._set(-8, "Losers Quarter-Final", group=group),
            lookups)["round_name"] for group in range(10, 15)]
        limit = _startgg_mod._OffsetLookups.LIMIT
        assert len(provider.QueryRequests.asked) == limit == 3
        assert sorted(provider._losersOffsets) == ["10", "11", "12"]
        assert names == ["Losers Quarter-Final"] * 5
        # A later list carries on with the rest.
        provider.ParseMatchDataNewApi(
            self._set(-8, "Losers Quarter-Final", group=13),
            _startgg_mod._OffsetLookups())
        assert "13" in provider._losersOffsets

    def test_a_cancelled_list_looks_nothing_up_and_cancels_the_lookup(self):
        provider = _make_provider(numEntrants=28)
        cancel = threading.Event()
        seen = []

        def ask(*a, **k):
            seen.append(k.get("cancel_event"))
            return _PagedPhaseGroup(_fixture_sets(), [])(*a, **k)
        provider.QueryRequests = ask
        provider.ParseMatchDataNewApi(
            self._set(-8, "Losers Quarter-Final", group=10),
            _startgg_mod._OffsetLookups(cancel))
        assert seen == [cancel]
        cancel.set()
        provider.ParseMatchDataNewApi(
            self._set(-8, "Losers Quarter-Final", group=11),
            _startgg_mod._OffsetLookups(cancel))
        assert seen == [cancel]

    def test_no_numbered_losers_round_is_remembered_as_the_answer(self):
        """A group whose sets (all of them) have no numbered losers round
        answers None: remembered, not asked again. A set list's None (some
        of the sets) is not an answer."""
        provider = _make_provider(numEntrants=28)
        provider._LearnLosersOffsets([self._set(-3, "Losers Final")])
        assert provider._losersOffsets == {}
        onlyNamed = [{**_node(-3, "Losers Final"), "id": 1, "slots": []},
                     {**_node(1, "Winners Final"), "id": 2, "slots": []}]
        provider.QueryRequests = _PagedPhaseGroup(onlyNamed, [])
        for _ in range(3):
            assert provider.ParseMatchDataNewApi(
                self._set(-3, "Losers Final"),
                _startgg_mod._OffsetLookups())["round_name"] == "Losers Final"
        assert len(provider.QueryRequests.asked) == 1
        assert provider._losersOffsets == {"3": None}
        # A set list that later shows a numbered round still teaches it.
        provider._LearnLosersOffsets([self._set(-5, "Losers Round 3")])
        assert provider._losersOffsets == {"3": 2}

    def test_the_top8_phase_round_trips(self):
        """The pre-split Top 8 phase (anchor 8): its LQF / LSF / LF at -4 /
        -5 / -6 with offset 2 land on 6 / 4 / 3 alive -- their own names."""
        provider = _make_provider(numEntrants=1215)
        provider._losersOffsets["9"] = StartGGDataProvider.LosersRoundOffset(
            TOP8_PHASE)
        for round_, text in ((-3, "Losers Round 1"),
                             (-4, "Losers Quarter-Final"),
                             (-5, "Losers Semi-Final"), (-6, "Losers Final"),
                             (1, "Winners Semi-Final"), (2, "Winners Final")):
            data = self._set(round_, text, group=9, numSeeds=8)
            expected = "Losers TOP8" if round_ == -3 else text
            assert provider.ParseMatchDataNewApi(data)["round_name"] \
                == expected, text

    def test_an_earlier_pools_named_round_converts_from_its_real_round(self):
        """The 18-entrant pool's Losers Quarter-Final (-8, offset 3) is its
        5th real losers round: the phase's (1215) TOP-N there, as a
        "Losers Round 5" would be."""
        provider = _make_provider(numEntrants=1215)
        provider._losersOffsets["7"] = StartGGDataProvider.LosersRoundOffset(
            POOL_18)
        named = provider.ParseMatchDataNewApi(self._set(
            -8, "Losers Quarter-Final", group=7, numSeeds=1215))["round_name"]
        numbered = provider.ParseMatchDataNewApi(self._set(
            -8, "Losers Round 5", group=7, numSeeds=1215))["round_name"]
        assert named == numbered == "Losers TOP384"

    def test_the_last_sets_name_the_rounds_as_the_set_list(self):
        """A player's last sets (the Statistics page's, the board's
        last_sets) by the set list's rule, as a set's own fetch: the
        offset remembered, never looked up. The 18-entrant pool of a
        1215-entrant phase: its Losers Quarter-Final keeps its name until
        the offset (3) is known, then converts from its real round (5) as
        a "Losers Round 5" would."""
        provider = _make_provider(numEntrants=1215)
        provider.url = "https://www.start.gg/tournament/t/event/e"

        def node(id_, round_, text):
            data = self._set(round_, text, group=7, numSeeds=1215)
            data.update({"id": id_, "winnerId": 1, "slots": [
                {"entrant": {"initialSeedNum": seed, "participants": [
                    {"player": {"id": pid, "prefix": "",
                                "gamerTag": f"Player {pid}"}}]}}
                for pid, seed in ((1, 1), (2, 5))]})
            data["phaseGroup"]["displayIdentifier"] = "1"
            return data
        nodes = [node(1, -7, "Losers Round 4"),
                 node(2, -8, "Losers Quarter-Final")]
        asked = []

        def query(*a, **k):
            asked.append(k["jsonParams"]["operationName"])
            return {"data": {"event": {"sets": {
                "nodes": copy.deepcopy(nodes)}}}}
        provider.QueryRequests = query
        answered = []
        callback = types.SimpleNamespace(emit=answered.append)

        provider.GetLastSets(1, "1", callback, None, None)
        assert [row["round_name"] for row in answered[-1]["last_sets"]] \
            == ["Losers TOP512", "Losers Quarter-Final"]
        provider._losersOffsets["7"] = StartGGDataProvider.LosersRoundOffset(
            POOL_18)
        assert provider._losersOffsets["7"] == 3
        provider.GetLastSets(1, "1", callback, None, None)
        assert [row["round_name"] for row in answered[-1]["last_sets"]] \
            == ["Losers TOP512", "Losers TOP384"]
        assert asked == ["PlayerLastSetsQuery"] * 2


def _losers_ladder(entrants):
    return [entrants] + [v for v in StartGGDataProvider.LosersTopLadder
                         if v < entrants]


@pytest.mark.parametrize("offset", [0, 2, 3])
@pytest.mark.parametrize("entrants",
                         [8, 12, 16, 24, 28, 32, 48, 64, 96, 100, 128, 192,
                          256, 300])
def test_a_final_brackets_losers_side_names_each_round_once(entrants, offset):
    """A final double elimination of `entrants` (2^n and not), its losers
    side as start.gg numbers it: `offset` rounds of byes alone, then one
    real round per rung of the alive-count ladder, the last three named
    LQF / LSF / LF. Every round gets its own name -- the numbered ones
    their TOP-N, the named ones their own (round trip) -- whatever the
    offset."""
    provider = _make_provider(numEntrants=entrants)
    provider._losersOffsets["5"] = offset
    real = len(_losers_ladder(entrants))
    named = {real - 2: "Losers Quarter-Final", real - 1: "Losers Semi-Final",
             real: "Losers Final"}
    names = []
    for index in range(1, real + 1):
        data = _new_api_set_basic()
        data["round"] = -(index + offset)
        data["fullRoundText"] = named.get(index, f"Losers Round {index}")
        data["phaseGroup"]["id"] = 5
        data["phaseGroup"]["phase"]["numSeeds"] = entrants
        names.append(provider.ParseMatchDataNewApi(data)["round_name"])
    assert names[-3:] == ["Losers Quarter-Final", "Losers Semi-Final",
                          "Losers Final"]
    assert len(set(names)) == len(names), names
    for index, name in enumerate(names[:-3], start=1):
        assert name == StartGGDataProvider.TranslateRoundName(
            f"Losers Round {index}", entrants)


# The fields the board's round name is made of (RoundNameOf): a query
# without them names its rounds as start.gg does, and nothing says so.
_QUERY_DIR = PROJECT_ROOT / "src" / "TournamentDataProvider"


def _query_text(name):
    return " ".join(
        (_QUERY_DIR / name).read_text(encoding="utf-8").split())


def test_the_analysis_query_asks_for_the_groups_phase():
    text = _query_text("StartGGAnalysisPhaseGroupQuery.txt")
    phase = re.search(r"phaseGroup\(id: \$id\) \{ phase \{ ([^{}]*) \}", text)
    assert phase is not None
    assert {"numSeeds", "bracketType"} <= set(phase.group(1).split())


def test_the_last_sets_query_asks_for_the_round_and_its_phase():
    text = _query_text("StartGGPlayerLastSetsQuery.txt")
    nodes = re.search(r"sets\([^)]*\) \{ nodes \{ (.*) \} \} \} \}$", text)
    assert nodes is not None
    # The set's own fields: its slots' nested braces taken out.
    fields = nodes.group(1)
    while re.search(r"\{[^{}]*\}", fields):
        fields = re.sub(r"(\w+) \{[^{}]*\}", r"\1", fields, count=1)
    assert {"round", "fullRoundText", "phaseGroup"} <= set(fields.split())
    group = re.search(r"phaseGroup \{ ([^{}]*) phase \{ ([^{}]*) \}", text)
    assert group is not None
    assert "id" in group.group(1).split()
    assert {"numSeeds", "bracketType"} <= set(group.group(2).split())


# ---------------------------------------------------------------------------
# The tournament's place in short (tournamentInfo.location)
# ---------------------------------------------------------------------------
def _event(online=False, **tournament):
    return {"isOnline": online, "tournament": tournament}


@pytest.mark.parametrize("event, location", [
    (_event(city="Shibuya", addrState="Tokyo", countryCode="JP"),
     "Shibuya, Tokyo (Japan)"),
    # A part start.gg leaves out goes with its separator.
    (_event(city="Shibuya", countryCode="JP"), "Shibuya (Japan)"),
    (_event(addrState="CA", countryCode="US"), "CA (United States)"),
    (_event(city="Shibuya", addrState="Tokyo"), "Shibuya, Tokyo"),
    (_event(countryCode="JP"), "Japan"),
    (_event(city=None, addrState="", countryCode=None), ""),
    # The same city and state, once.
    (_event(city="Tokyo", addrState="tokyo", countryCode="JP"),
     "Tokyo (Japan)"),
    # A code the country data does not know is said as it is.
    (_event(city="Somewhere", countryCode="ZZ"), "Somewhere (ZZ)"),
    (_event(True, city="Shibuya", addrState="Tokyo", countryCode="JP"),
     "Online"),
    (None, ""),
    ({}, ""),
])
def test_the_place_is_the_tournaments_city_state_and_country(event, location):
    assert _startgg_mod.TournamentLocation(event) == location


def test_the_tournament_query_asks_for_the_place():
    text = _query_text("StartGGTournamentDataQuery.txt")
    tournament = re.search(r"tournament \{ ([^{}]*) \}", text)
    assert tournament is not None
    assert {"venueAddress", "city", "addrState", "countryCode"} <= set(
        tournament.group(1).split())
    assert "isOnline" in text.split()


# ---------------------------------------------------------------------------
# The result's standings, a page at a time
# ---------------------------------------------------------------------------
def _standing(placement):
    return {"placement": placement, "entrant": {
        "id": placement, "name": f"P{placement}",
        "participants": [{"player": {"id": placement,
                                     "gamerTag": f"P{placement}"}}],
        "paginatedSets": {"nodes": []}}}


def _standingsProvider(total, asked):
    """A provider whose start.gg has `total` standings; what each request
    asked for goes in `asked`."""
    provider = _make_provider()
    provider.url = "https://www.start.gg/tournament/t/event/e"

    def answer(*args, jsonParams=None, **kwargs):
        variables = jsonParams["variables"]
        asked.append((variables["page"], variables["perPage"]))
        first = (variables["page"] - 1) * variables["perPage"]
        nodes = [_standing(placement) for placement in range(
            first + 1, min(total, first + variables["perPage"]) + 1)]
        return {"data": {"event": {"standings": {"nodes": nodes}}}}

    provider.QueryRequests = answer
    return provider


@pytest.mark.parametrize("wanted, total, pages, placements", [
    (8, 100, [(1, 8)], 8),
    (16, 100, [(1, 16)], 16),
    (64, 100, [(1, 16), (2, 16), (3, 16), (4, 16)], 64),
    (40, 100, [(1, 16), (2, 16), (3, 16)], 40),
    # An event with fewer: the short page is the last asked for.
    (64, 20, [(1, 16), (2, 16)], 20),
    (64, 32, [(1, 16), (2, 16), (3, 16)], 32),
])
def test_the_standings_are_asked_for_sixteen_at_a_time(
        wanted, total, pages, placements):
    asked = []
    standings = _standingsProvider(total, asked).GetStandings(wanted)

    assert asked == pages
    assert [standing["placement"] for standing in standings] \
        == list(range(1, placements + 1))


def test_a_page_with_no_answer_fails_the_standings():
    provider = _standingsProvider(64, [])
    answer = provider.QueryRequests
    provider.QueryRequests = lambda *args, jsonParams=None, **kwargs: (
        {} if jsonParams["variables"]["page"] == 2
        else answer(jsonParams=jsonParams))

    with pytest.raises(LookupError):
        provider.GetStandings(64)


def test_the_standings_query_takes_its_page():
    text = _query_text("StartGGTournamentStandingsQuery.txt")
    assert "standings(query: {page: $page, perPage: $perPage})" in text
