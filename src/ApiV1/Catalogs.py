"""What the pages choose from: the games, their characters, the countries, the
match names."""

import traceback

from flask import request
from loguru import logger

from ..core.GameAssetCatalog import GameAssetCatalog
from ..core.CountryCatalog import CountryCatalog
from ..Helpers import AutonaQtHelper
from .. import AutonaWebOperations as WebOps
from .Base import (
    ApiError, CONFLICT, INVALID_ARGUMENT, NOT_FOUND, NOT_READY, _heavy,
    _json_body, _truthy, api_handler, api_v1, ok, validate_edit_board,
    write_op)


@api_v1.route("/games")
@api_handler
def get_games():
    return ok(data=WebOps.get_games())


@api_v1.route("/games/current")
@api_handler
def get_current_game():
    return ok(data=WebOps.get_current_game())


@api_v1.route("/match-names")
@api_handler
def get_match_names():
    return ok(data=WebOps.get_match_names())


@api_v1.route("/match-names/candidates")
@api_handler
def get_match_name_candidates():
    # What a board's editable combos offer: {"phase", "pool", "match"}, lists
    # in their order (ADR-005 S4w). `?board=1|2|3` (S4x): boards 1/2 add the
    # loaded tournament's pools and entrant rounds ahead of the terms, as
    # their combos do (11/12, their next match's boards, answer the same);
    # the crew board and no board are the terms alone.
    # /match-names is the terms as they are, by key and with their
    # templates: the ladder of round names is not in it.
    # Exactly the number: int() takes " 1", "+1" and a full-width "１" as
    # well (ADR-005 S4x review).
    board = request.args.get("board")
    if board is not None:
        if board not in ("1", "2", "3", "11", "12"):
            raise ApiError(
                INVALID_ARGUMENT, "scoreboard must be 1, 2, 3, 11 or 12", 400)
        board = validate_edit_board(int(board))
    return ok(data=WebOps.get_match_name_candidates(board))


@api_v1.route("/characters")
@api_handler
def get_characters():
    return ok(data=WebOps.get_characters())


@api_v1.route("/variants")
@api_handler
def get_variants():
    return ok(data=WebOps.get_variants())


@api_v1.route("/countries/<code>/states")
@api_handler
def get_country_states(code):
    # Country data is keyed by upper-case ISO code ("JP"). It is loaded while
    # the window is built (headless: as it starts), so before that
    # every code would read as unknown -- answer NOT_READY rather than a
    # misleading 404.
    if not CountryCatalog.instance.IsLoaded():
        raise ApiError(NOT_READY, "country data is not loaded yet", 409)
    code = code.upper()
    # The legacy /states?countryCode= answers an unknown code with None,
    # which Flask turns into a 500; here it is a 404.
    states = WebOps.get_states(code)
    if states is None:
        raise ApiError(NOT_FOUND, f"unknown country code: {code}", 404)
    return ok(data=states)


@api_v1.route("/countries")
@api_handler
def get_countries():
    # The country combo's rows (ADR-005 S4i; the Top 8 page picks from
    # them): every country in the program's locale, then the custom flags
    # (user_data/additional_flag), each with its `code` -- what PATCH
    # /top8/players/<slot> takes -- its flag `asset`, its `label` and
    # whether it is `custom`. Not state, so no revision. NOT_READY until
    # the country data is loaded, as /countries/<code>/states.
    if not CountryCatalog.instance.IsLoaded():
        raise ApiError(NOT_READY, "country data is not loaded yet", 409)
    return ok(data=WebOps.get_countries())


@api_v1.route("/game", methods=["POST"])
@write_op("game.set")
def game_set():
    body = _json_body()
    codename = body.get("codename")
    if not codename or not isinstance(codename, str):
        raise ApiError(INVALID_ARGUMENT, "codename is required", 400)
    mods_active = _truthy(body.get("modsActive", False))
    if codename not in GameAssetCatalog.instance.GameCodenames():
        raise ApiError(NOT_FOUND, f"unknown game codename: {codename}", 404)
    if not _heavy.try_begin("game"):
        raise ApiError(CONFLICT, "game load already in progress", 409)

    def _release():
        _heavy.end("game")

    def _run():
        # Loaded by codename, not by its position in the scan: the position
        # was read here and the load ran later, so a rescan in between could
        # load another game. `done` releases the flag once the attempt is
        # over whichever way it went -- loaded, skipped by the catalog (the
        # codename was dropped by a rescan meanwhile) or failed. It used to
        # wait for onLoad, which only a load that happened emits, so the
        # other two held it for the guard's full TTL (and a UI-started load
        # finishing meanwhile released it early).
        try:
            # The loader (ADR-005 S3c): core's GameLoader, bootstrap_core()'s
            # for both shells since S-final SF-6c.
            WebOps.load_game(codename, mods_active=mods_active, done=_release)
        except Exception:
            logger.error(traceback.format_exc())
            _release()

    try:
        # The sync set_game action waits for a synchronous load
        # (async_mode=False). For 202 we start the async load path instead,
        # dispatched fire-and-forget via the GUI executor (spec §14.3). That
        # was where the desktop's loader QThread had to be created (its
        # parent lived there); the load is a TaskExecutor job since ADR-005
        # S3f-4, which any thread may start, and the dispatch is kept as is.
        AutonaQtHelper.gui_executor(_run)
    except Exception:
        _heavy.end("game")
        raise
    return ok(data={"accepted": True, "operation": "game.set"}, status=202)
