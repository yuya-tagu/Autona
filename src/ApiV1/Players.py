"""The players: a board's player slots and the player database."""

from ..core.Actions import AutonaActions
from ..core import StateSchema as schema
from ..core import PlayerDirectory
from ..core import PlayerService
from ..core.CountryCatalog import CountryCatalog
from .. import AutonaWebOperations as WebOps
from .Base import (
    ApiError, CONFLICT, INVALID_ARGUMENT, NOT_FOUND, NOT_READY, _is_index,
    _json_body, _require_confirm, _truthy, _validate_team, api_handler,
    api_v1, current_revision, ok, require_player_board, write_op)


@api_v1.route("/players")
@api_handler
def get_players():
    # Every player of the local database, in the order of their keys, with
    # the loaded game's mains and that game's codename (ADR-005 S4m; core's
    # PlayerDirectory): PUT /players takes `game` back with the mains. The
    # database, not state: no revision. Real names in it, so WebAccess has
    # it as PLAYERDB, as /playerdb.
    return ok(data=WebOps.get_players())


@api_v1.route("/players/entrants")
@api_handler
def get_player_entrants():
    # The loaded tournament's entrants, best seed first, each with `seed` and
    # the database's record for its tag; one it does not have is the tag
    # alone, `key` null. [] with no tournament. `game` and PLAYERDB, as
    # /players.
    return ok(data=WebOps.get_player_entrants())


# Player fields the player PATCH accepts: what the Web UI player card sends.
# The operation applies a field only when it is non-empty (an update:
# PlayerService.ApplyData with clear=False), so a blank value leaves the
# current one in place -- same as the legacy update-team route. A sponsor or
# tag that names another player empties the id and the city (ADR-005 S3e-4).
_PLAYER_STRING_FIELDS = (
    "gamerTag", "prefix", "name", "twitter", "custom_textbox",
    "country_code", "state_code",
)
_MAINS_SHAPE = "{gameCodename: [[name: str, skin: int, variant?: str], ...]}"


def _is_main_entry(entry, min_skin=0):
    """[name: str, skin: int >= min_skin, variant?: str]"""
    return (isinstance(entry, list) and 2 <= len(entry) <= 3
            and isinstance(entry[0], str)
            and isinstance(entry[1], int)
            and not isinstance(entry[1], bool)
            and entry[1] >= min_skin
            and (len(entry) == 2 or isinstance(entry[2], str)))


def _validate_mains(mains):
    """`mains` in the one shape SetData reads per game, checked entry by entry.

    SetData (clear=False) looks up the current game's list in the object and
    reads each entry as [en_name, skin, variant]. A malformed entry used to
    raise inside the widget write -- after the other fields had already been
    applied -- so it is refused up front instead. (SetData's other, flat
    ["Mario", skin] form is a legacy single-character payload; v1 does not
    take it.)
    """
    if not isinstance(mains, dict):
        raise ApiError(INVALID_ARGUMENT, f"mains must be {_MAINS_SHAPE}", 400)
    for codename, entries in mains.items():
        if not isinstance(entries, list):
            raise ApiError(
                INVALID_ARGUMENT, f"mains.{codename} must be a list", 400)
        for entry in entries:
            if not _is_main_entry(entry):
                raise ApiError(
                    INVALID_ARGUMENT,
                    f"mains.{codename} entries must be "
                    "[name: str, skin: int >= 0, variant?: str]", 400)


@api_v1.route(
    "/scoreboards/<int:n>/teams/<int:t>/players/<int:p>", methods=["PATCH"])
@write_op("player.update", log_keys_only=True)
def player_update(n, t, p):
    require_player_board(n)
    _validate_team(t)
    if p < 1:
        raise ApiError(INVALID_ARGUMENT, "player must be 1 or greater", 400)
    body = _json_body()
    for key, value in body.items():
        if key in _PLAYER_STRING_FIELDS:
            if value is not None and not isinstance(value, str):
                raise ApiError(INVALID_ARGUMENT, f"{key} must be a string", 400)
        elif key == "mains":
            _validate_mains(value)
        elif key != "savePlayerToDb":
            raise ApiError(INVALID_ARGUMENT, f"unknown player field: {key}", 400)
    if body:
        data = dict(body)
        if "savePlayerToDb" in data:
            data["savePlayerToDb"] = _truthy(data["savePlayerToDb"])
        # The player write of the legacy update-team route without the rest of
        # its set payload (which blanks match_en). Addresses the state team
        # directly (no swap flip). Unlike the legacy route, which logs and
        # answers "OK" whatever happened, the outcome comes back: a slot the
        # state team does not have is a 404 (ADR-005 S3e-4: the state's
        # slots, so headless too), and an exception from the write itself is
        # turned into 500 INTERNAL by write_op. While the subtree is held the
        # revision is the last published one.
        if not WebOps.update_player(n, t, p, data):
            raise ApiError(
                NOT_FOUND, f"team {t} has no player {p}", 404)
    return ok(revision=current_revision())


# The card's fields PATCH .../fields takes (ADR-005 S4z): v1's names (those
# of PATCH players and GET /players) -> the slot's keys.
_PLAYER_FIELD_KEYS = {
    "prefix": schema.PLAYER_SPONSOR_KEY,
    "gamerTag": schema.PLAYER_TAG_KEY,
    "name": schema.PLAYER_REAL_NAME_KEY,
    "twitter": schema.PLAYER_TWITTER_KEY,
    "custom_textbox": schema.PLAYER_NOTE_KEY,
}
_PLAYER_LOCATION_FIELDS = ("country_code", "state_code")

# The seed: a number, not a text (PlayerService.IsSeed).
_PLAYER_SEED_FIELD = "seed"


def _player_slot(n, t, p):
    """A player slot's address (board 1/2, or 11/12), checked (400)."""
    require_player_board(n)
    _validate_team(t)
    if p < 1:
        raise ApiError(INVALID_ARGUMENT, "player must be 1 or greater", 400)


@api_v1.route(
    "/scoreboards/<int:n>/teams/<int:t>/players/<int:p>/fields",
    methods=["PATCH"])
@write_op("player.fields", log_keys_only=True)
def player_fields_update(n, t, p):
    # Some of {"prefix", "gamerTag", "name" (the real name), "twitter",
    # "custom_textbox": str ("" empties it; the note's line breaks are "\n"),
    # "country_code": a code of GET /countries ("" empties it), "state_code":
    # a region of that country -- the one sent, else the one the slot shows
    # ("" empties it), "seed": an integer from 0 (no seed) to
    # PlayerService.SEED_MAX}: the slot of state team `t` as the desktop
    # card's inputs write it (PlayerService.Edit; ADR-005 S4z), in one save
    # cycle. Not PATCH players, which loads what it is sent (a blank field is
    # not carried, the local database is merged in, a new name empties the
    # city): here a field is what it is sent as, and a sponsor or tag that
    # changed re-derives the display name and the images (the online avatar
    # kept) and empties the id, as the card does -- the city and the seed
    # stay. Another seed asks for the upset factor again, and keeps the id
    # and the name. Nothing is written when a field is refused: 400 for an
    # unknown key, a value that is not a string (the seed: not an integer
    # in its range -- a bool, a float and a string are not), a text that
    # breaks PUT /players' rule (_player_text_rule: a line break outside the
    # note, a length; not trimmed here -- the card does not trim), a country
    # or a region the country data does not have; 409 NOT_READY for a
    # country or a region before the country data is loaded; 404 for a slot
    # the team does not have. While the board is held the revision is the
    # last published one.
    _player_slot(n, t, p)
    body = _json_body()
    if not body:
        names = (*_PLAYER_FIELD_KEYS, *_PLAYER_LOCATION_FIELDS,
                 _PLAYER_SEED_FIELD)
        raise ApiError(
            INVALID_ARGUMENT, f"one of {', '.join(names)} is required", 400)
    texts = {}
    location = {}
    seed = PlayerService.NOT_SENT
    for key, value in body.items():
        if key == _PLAYER_SEED_FIELD:
            if not PlayerService.IsSeed(value):
                raise ApiError(
                    INVALID_ARGUMENT,
                    f"seed must be an integer from 0 to "
                    f"{PlayerService.SEED_MAX}", 400)
            seed = value
            continue
        if key not in _PLAYER_FIELD_KEYS and key not in _PLAYER_LOCATION_FIELDS:
            raise ApiError(
                INVALID_ARGUMENT, f"unknown player field: {key}", 400)
        if not isinstance(value, str):
            raise ApiError(INVALID_ARGUMENT, f"{key} must be a string", 400)
        if key in _PLAYER_FIELD_KEYS:
            _player_text_rule(key, value)
            texts[_PLAYER_FIELD_KEYS[key]] = value
        else:
            location[key] = value
    if any(location.values()) and not CountryCatalog.instance.IsLoaded():
        raise ApiError(NOT_READY, "country data is not loaded yet", 409)
    try:
        refused = WebOps.update_player_fields(
            n, t, p, texts,
            location.get("country_code", PlayerService.NOT_SENT),
            location.get("state_code", PlayerService.NOT_SENT), seed)
    except WebOps.NoSuchSlot:
        raise ApiError(NOT_FOUND, f"team {t} has no player {p}", 404)
    # No value in the messages: the route logs keys only (player data), as
    # PUT /players' messages carry none.
    if refused == PlayerService.UNKNOWN_COUNTRY:
        raise ApiError(INVALID_ARGUMENT, "unknown country_code", 400)
    if refused == PlayerService.UNKNOWN_REGION:
        raise ApiError(
            INVALID_ARGUMENT, "state_code is not a region of the country", 400)
    return ok(revision=current_revision())


_PLAYER_CHARACTER_FIELDS = ("en_name", "skin", "variant", "game")


@api_v1.route(
    "/scoreboards/<int:n>/teams/<int:t>/players/<int:p>/characters/<int:row>",
    methods=["PATCH"])
@write_op("player.character")
def player_character_update(n, t, p, row):
    # Some of {"en_name": a character of GET /characters ("" empties the
    # row), "skin": its row in GET /characters' skins (an integer from 0;
    # any for a character without skins), "variant": a variant of GET
    # /variants ("" or null: none), "game": the codename of the game whose
    # list it was picked on (optional)}: character row `row` (1-based) of the
    # slot of state team `t`, as the desktop card's three combos pick it
    # (PlayerService.EditCharacter; ADR-005 S4z). Another character takes
    # its first skin (none without skins) unless a skin is sent; the variant
    # stays unless one is sent. Nothing is written when a field is refused:
    # 400 for an unknown key, a value of another type, a character, a skin
    # or a variant the loaded game does not have; 404 for a slot the team
    # does not have, or a row the slot does not have; 409 CONFLICT for a
    # "game" that is not the game loaded (a list from before a switch).
    # While the board is held the revision is the last published one.
    _player_slot(n, t, p)
    if row < 1:
        raise ApiError(INVALID_ARGUMENT, "row must be 1 or greater", 400)
    body = _json_body()
    unknown = sorted(k for k in body if k not in _PLAYER_CHARACTER_FIELDS)
    if unknown:
        raise ApiError(
            INVALID_ARGUMENT, f"unknown character field: {', '.join(unknown)}",
            400)
    if not set(body) & set(_PLAYER_CHARACTER_FIELDS[:3]):
        raise ApiError(
            INVALID_ARGUMENT,
            f"one of {', '.join(_PLAYER_CHARACTER_FIELDS[:3])} is required",
            400)
    picks = {}
    if "en_name" in body:
        if not isinstance(body["en_name"], str):
            raise ApiError(INVALID_ARGUMENT, "en_name must be a string", 400)
        picks["character"] = body["en_name"]
    if "skin" in body:
        if not _is_index(body["skin"]) or body["skin"] < 0:
            raise ApiError(
                INVALID_ARGUMENT, "skin must be an integer from 0", 400)
        picks["skin"] = body["skin"]
    if "variant" in body:
        if body["variant"] is not None and not isinstance(body["variant"], str):
            raise ApiError(
                INVALID_ARGUMENT, "variant must be a string or null", 400)
        picks["variant"] = body["variant"]
    game = body.get("game")
    if "game" in body and not isinstance(game, str):
        raise ApiError(INVALID_ARGUMENT, "game must be a string", 400)
    try:
        refused = WebOps.update_player_character(
            n, t, p, row, game=game, **picks)
    except WebOps.NoSuchSlot:
        raise ApiError(NOT_FOUND, f"team {t} has no player {p}", 404)
    if refused == PlayerService.NO_SUCH_ROW:
        raise ApiError(
            NOT_FOUND, f"player {p} has no character row {row}", 404)
    if refused == PlayerService.UNKNOWN_CHARACTER:
        raise ApiError(
            INVALID_ARGUMENT,
            f"no character {body['en_name']} in the loaded game", 400)
    if refused == PlayerService.UNKNOWN_SKIN:
        raise ApiError(INVALID_ARGUMENT, f"no skin {body['skin']} for that "
                       "character", 400)
    if refused == PlayerService.UNKNOWN_VARIANT:
        raise ApiError(
            INVALID_ARGUMENT,
            f"no variant {body['variant']} in the loaded game", 400)
    if refused == PlayerService.OTHER_GAME:
        raise ApiError(
            CONFLICT,
            f"the character was picked for the game {game!r}, not the "
            "loaded one", 409)
    return ok(revision=current_revision())


@api_v1.route(
    "/scoreboards/<int:n>/teams/<int:t>/players/<int:p>:load", methods=["POST"])
@write_op("player.load", log_keys_only=True)
def player_load(n, t, p):
    # {"tag"} or {"key"}: load a player of the local database into the slot,
    # clearing it first (ADR-005 S4m; the legacy -load-player-from-tag-
    # route's operation, and the player list's "set to P1 / P2"). `tag` is a
    # gamer tag (ignoring case; no sponsor): the first record that has it.
    # `key` is a record's own key (GET /players' `key`: the sponsor and the
    # tag, PlayerDB.PlayerTag), matched exactly: that record (ADR-005 S4z),
    # whatever `tag` says besides. Unlike PATCH players, `t` is the set's
    # team: after a swap team 1 lands on state team 2, as the legacy
    # route's. An unknown tag or key, or a slot the team does not have: 404,
    # with no tag in the message.
    _player_slot(n, t, p)
    body = _json_body()
    if "key" in body:
        key = body["key"]
        if not isinstance(key, str) or not key:
            raise ApiError(
                INVALID_ARGUMENT, "key must be a non-empty string", 400)
        load, missing = (lambda: WebOps.load_player_from_key(n, key, t, p),
                         "no player with that key")
    else:
        tag = body.get("tag")
        if not isinstance(tag, str) or not tag:
            raise ApiError(
                INVALID_ARGUMENT, "tag must be a non-empty string", 400)
        load, missing = (lambda: WebOps.load_player_from_tag(n, tag, t, p),
                         "no player with that tag")
    try:
        result = load()
    except WebOps.NoSuchSlot:
        raise ApiError(NOT_FOUND, f"team {t} has no player {p}", 404)
    if result != "OK":
        raise ApiError(NOT_FOUND, missing, 404)
    return ok(revision=current_revision())


@api_v1.route(
    "/scoreboards/<int:n>/teams/<int:t>/players/<int:p>:clear", methods=["POST"])
@write_op("player.clear")
def player_clear(n, t, p):
    # {"confirm": true}: empty the slot of state team `t`, as the card's clear
    # button does (ADR-005 S4u). 404 when the team has no such slot.
    require_player_board(n)
    _validate_team(t)
    if p < 1:
        raise ApiError(INVALID_ARGUMENT, "player must be 1 or greater", 400)
    _require_confirm(_json_body())
    if not WebOps.clear_player(n, t, p):
        raise ApiError(NOT_FOUND, f"team {t} has no player {p}", 404)
    return ok(revision=current_revision())


@api_v1.route(
    "/scoreboards/<int:n>/teams/<int:t>/players:swap", methods=["POST"])
@write_op("player.swap")
def player_swap(n, t):
    # {"first", "second"}: exchange two slots of state team `t`, as a card's
    # move up / down does (ADR-005 S4u). Two different slots, both of which
    # the team has (404 otherwise: nothing moves).
    require_player_board(n)
    _validate_team(t)
    body = _json_body()
    slots = [body.get("first"), body.get("second")]
    if any(isinstance(slot, bool) or not isinstance(slot, int) or slot < 1
           for slot in slots):
        raise ApiError(
            INVALID_ARGUMENT, "first and second must be 1 or greater", 400)
    if slots[0] == slots[1]:
        raise ApiError(
            INVALID_ARGUMENT, "first and second must be different slots", 400)
    if not WebOps.swap_players(n, t, slots[0], slots[1]):
        raise ApiError(
            NOT_FOUND, f"team {t} does not have both players", 404)
    return ok(revision=current_revision())


# What PUT /players answers for each of PlayerDirectory.Save's refusals. Fixed
# messages: a refused value can be a person's.
_PLAYER_SAVE_REFUSALS = {
    PlayerDirectory.NO_TAG:
        (INVALID_ARGUMENT, "gamerTag is required", 400),
    PlayerDirectory.UNKNOWN_COUNTRY:
        (INVALID_ARGUMENT, "unknown country_code", 400),
    PlayerDirectory.UNKNOWN_STATE:
        (INVALID_ARGUMENT, "state_code is not a region of country_code", 400),
    PlayerDirectory.UNKNOWN_CHARACTER:
        (INVALID_ARGUMENT, "mains names a character the loaded game does "
                           "not have", 400),
    PlayerDirectory.UNKNOWN_SKIN:
        (INVALID_ARGUMENT, "mains names a skin its character does not have",
         400),
    PlayerDirectory.UNKNOWN_VARIANT:
        (INVALID_ARGUMENT, "mains names a variant the loaded game does not "
                           "have", 400),
    PlayerDirectory.OTHER_GAME:
        (CONFLICT, "the mains are not of the loaded game (another one was "
                   "named, or none is loaded)", 409),
    PlayerDirectory.SUPERSEDED:
        (CONFLICT, "a newer save of this player came first; nothing was "
                   "saved", 409),
}

# A player's texts (PUT /players, PATCH .../fields). Far over any real value:
# they keep what a client sends out of the file and of every row that reads
# it, not a name out of the file.
_PLAYER_LINE_MAX = 256
_PLAYER_NOTE_MAX = 4096


def _player_text_rule(key, value):
    """400 for a player's text that breaks the rule PUT /players and PATCH
    .../fields share (ADR-005 S4z review): the note (custom_textbox) has
    lines; the others are one line -- no line break anywhere -- and each is
    at most its length. No value in the messages: a refused one can be a
    person's."""
    if key == "custom_textbox":
        if len(value) > _PLAYER_NOTE_MAX:
            raise ApiError(
                INVALID_ARGUMENT,
                f"{key} must be at most {_PLAYER_NOTE_MAX} characters", 400)
        return
    if "".join(value.splitlines()) != value:
        raise ApiError(INVALID_ARGUMENT, f"{key} must be one line", 400)
    if len(value) > _PLAYER_LINE_MAX:
        raise ApiError(
            INVALID_ARGUMENT,
            f"{key} must be at most {_PLAYER_LINE_MAX} characters", 400)


def _player_save_text(key, value):
    """A text of PUT /players as it is saved: a one-line text is trimmed (a
    space pasted around a tag would be another database key), then held to
    _player_text_rule."""
    if key != "custom_textbox":
        value = value.strip()
    _player_text_rule(key, value)
    return value


@api_v1.route("/players", methods=["PUT"])
@write_op("player.save", log_keys_only=True)
def player_save():
    # Save a player into the local database (ADR-005 S4m; core's
    # PlayerDirectory.Save, the state untouched). The texts of PATCH players;
    # a text that is missing is empty, but country_code / state_code stay as
    # stored unless sent ("" clears). `mains`, a list of [en_name, skin,
    # variant?], replace the loaded game's only, and come with the `game` they
    # were picked for (GET /players' `game`, null for none); without them no
    # game's change. An entry the player already has goes unchecked: -1 is a
    # skin here for that. Answers the database key and whether it is a new one.
    body = _json_body()
    fields = {}
    for key, value in body.items():
        if key in _PLAYER_STRING_FIELDS or key == "game":
            if value is not None and not isinstance(value, str):
                raise ApiError(INVALID_ARGUMENT, f"{key} must be a string", 400)
            if value is not None and key != "game":
                value = _player_save_text(key, value)
        elif key == "mains":
            if not isinstance(value, list) \
                    or len(value) > AutonaActions.MAX_CHARACTERS_PER_PLAYER \
                    or not all(_is_main_entry(entry, min_skin=-1)
                               for entry in value):
                raise ApiError(
                    INVALID_ARGUMENT,
                    "mains must be at most "
                    f"{AutonaActions.MAX_CHARACTERS_PER_PLAYER} "
                    "[name: str, skin: int >= -1, variant?: str]", 400)
        else:
            raise ApiError(INVALID_ARGUMENT, f"unknown player field: {key}", 400)
        fields[key] = value
    if "mains" in fields and "game" not in fields:
        raise ApiError(
            INVALID_ARGUMENT, "game is required with mains (GET /players has "
                              "it, null with no game)", 400)
    if (fields.get("country_code") or fields.get("state_code")) \
            and not CountryCatalog.instance.IsLoaded():
        raise ApiError(NOT_READY, "country data is not loaded yet", 409)
    result = WebOps.save_player(fields)
    if isinstance(result, str):
        raise ApiError(*_PLAYER_SAVE_REFUSALS[result])
    return ok(data=result)


@api_v1.route("/players:delete", methods=["POST"])
@write_op("player.delete", log_keys_only=True)
def player_delete():
    # {"key", "confirm": true}: delete the player stored under `key` (a
    # row's, GET /players) from the local database (ADR-005 S4m). The
    # database, not state: no revision. 404 when it has no such key.
    body = _json_body()
    _require_confirm(body)
    key = body.get("key")
    if not isinstance(key, str) or not key:
        raise ApiError(INVALID_ARGUMENT, "key must be a non-empty string", 400)
    if not WebOps.delete_player(key):
        raise ApiError(NOT_FOUND, "no player with that key", 404)
    return ok()
