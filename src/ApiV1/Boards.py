"""The scoreboards: the battle format, a board's score, set and match, its crew
members, what it shows, loading and following a set."""

from flask import request

from ..core.StateManager import StateManager
from ..core.Actions import AutonaActions
from ..core import StateSchema as schema
from ..core.CrewBattleService import CrewBattleService
from ..core.NextMatchService import NextMatchService
from ..AutonaTournamentDataProvider import AutonaTournamentDataProvider
from .. import AutonaWebOperations as WebOps
from .Base import (
    ApiError, CONFLICT, INVALID_ARGUMENT, NOT_READY, _COLOR_RE, _color_rrggbb,
    _crew_member, _idem, _is_follow_value, _is_index, _json_body,
    _require_confirm, _require_int, _truthy, _validate_team, api_handler,
    api_v1, current_revision, ok, require_board_12, require_player_board,
    validate_edit_board, validate_scoreboard, write_op)


@api_v1.route("/battle-format")
@api_handler
def get_battle_format():
    # {"format": "singles" | "team" | "crew", "board": 1 | 2 | 3,
    # "nextBoard": 11 | 12 | null}: the format in force, the board it shows
    # (health's activeBoard; ADR-005 S4x) and the board its next match is
    # prepared on. A setting, not the state: no revision.
    return ok(data=WebOps.get_battle_format())


@api_v1.route("/battle-format", methods=["PUT"])
@write_op("battle-format.set")
def battle_format_set():
    # {"format": "singles" | "team" | "crew"}: the sidebar's switch
    # (AutonaActions.SetBattleFormat, ADR-005 S4x), under the board lock on
    # this thread; the desktop's window shows the format's board once the
    # notice queued to its GUI thread runs (before this answered until
    # ADR-005 S4ad). The result's layout follows. `changed`: false for the
    # format in force, which writes nothing. The revision covers what the
    # switch wrote to the state (the result's layout).
    fmt = _json_body().get("format")
    if not isinstance(fmt, str) or fmt not in AutonaActions.FORMAT_BOARDS:
        raise ApiError(
            INVALID_ARGUMENT,
            f"format must be one of: {', '.join(AutonaActions.FORMAT_BOARDS)}",
            400)
    changed = WebOps.set_battle_format(fmt)
    data = WebOps.get_battle_format()
    data["changed"] = bool(changed)
    return ok(data=data, revision=current_revision())


@api_v1.route("/scoreboards/<int:n>")
@api_handler
def get_scoreboard(n):
    validate_scoreboard(n)
    data = _board_data(WebOps.get_scoreboard(n))
    # The live swap flag (score.{n}.teamsSwapped -- on boards 1/2, not the
    # committed view above), read through the legacy operation so both routes
    # answer the same. Tolerate a board that cannot answer.
    try:
        data["swapped"] = WebOps.get_swap(n) == "True"
    except Exception:
        pass
    return ok(data=data, revision=current_revision())


def _board_data(board_state):
    return dict(board_state) if isinstance(board_state, dict) else {"state": board_state}


@api_v1.route("/scoreboards/<int:n>/pending")
@api_handler
def get_scoreboard_pending(n):
    # {held, canHold, dirty, board}: what the SCORE page draws its form from
    # (ADR-005 S4u). `board` has the shape of GET /scoreboards/{n} and the live values,
    # 反映 or not; that route, /state and program_state stay the published
    # view (ADR-005 D4). `held`: this board holds its edits back, so they
    # wait for :apply. `canHold`: it can (the desktop's boards 1/2), whether
    # or not the general setting apply_immediately has it do so. `dirty`: some
    # do now. The
    # Socket.IO `scoreboard_pending` tells when to read this again. Guarded,
    # not READ (WebAccess): edits the operator has not published are not for
    # whoever can reach the port. The only read of a next match being prepared
    # (boards 11 / 12): never published, so held, canHold and dirty are false.
    validate_edit_board(n)
    held, canHold, dirty, live, swapped, revision = WebOps.get_pending(n)
    board = _board_data(live)
    board["swapped"] = swapped
    return ok(data={"held": held, "canHold": canHold, "dirty": dirty,
                    "board": board}, revision=revision)


@api_v1.route("/scoreboards/<int:n>/follow")
@api_handler
def get_scoreboard_follow(n):
    # What the board follows (ADR-005 S4v; core's SetFollowService.Snapshot):
    # {station, poll, pollingEnabled, setId, bestOfKept}. `station` and `poll`
    # come apart:
    # with polling off (the desktop's default) a station followed has no poll,
    # and a set loaded by hand keeps the station. Board 3 has no set loading:
    # 400. Reading builds no board. The Socket.IO `scoreboard_follow` tells
    # when station / poll change, and when a set loaded without a length
    # leaves the board the previous match's (`bestOfKept`); `secondsLeft` runs
    # down without one, and `setId` goes with the board's own writes (GET
    # /scoreboards/{n}/pending's notice). READ, as the legacy
    # /scoreboard{n}-get-set is.
    require_player_board(n)
    return ok(data=WebOps.get_follow(n), revision=current_revision())


@api_v1.route("/scoreboards/<int:n>/post")
@api_handler
def get_scoreboard_post(n):
    # A board's X post, as its button builds it (the crew board's since
    # ADR-005 S4w, boards 1/2's since S4x): {"text", "missing"}, `missing`
    # naming what the button refuses to post without ("team1", "team2",
    # "round"; empty when it can). A page reads this in the click that opens
    # the X window, as GET /result/post. Boards 1/2's button also copies the
    # match thumbnail to the clipboard: not this route's. From the live
    # values, 反映 or not, as the button reads them: guarded as
    # /pending is (PLAYERDB, S4x). Reading builds no board.
    validate_scoreboard(n)
    editor = {} if request.args.get("template") == "1" else None
    data = WebOps.get_board_post(n, editor)
    if editor is not None:
        data["editor"] = editor
    return ok(data=data, revision=current_revision())


# ═══════════════════════════════════════════════════════════════════════
# Safe write operations (spec §6 — op-logged, no confirm)
# ═══════════════════════════════════════════════════════════════════════
@api_v1.route("/scoreboards/<int:n>/teams/<int:t>/score:adjust", methods=["POST"])
@write_op("score.adjust")
def score_adjust(n, t):
    require_player_board(n)
    _validate_team(t)
    body = _json_body()
    if "delta" not in body:
        raise ApiError(INVALID_ARGUMENT, "delta is required", 400)
    delta = _require_int(body.get("delta"), "delta")
    # Cap |delta| at the score span. Stepping one point at a time with a
    # clamp per step ends on the same value as a capped delta: once
    # |delta| >= span, every start in [MIN, MAX] pins to the end it moves
    # toward. This keeps a huge delta from holding the state lock for hours.
    # The start is in [MIN, MAX] because every score writer clamps and
    # startup's ResetScoreRoot seeds the score inside the range.
    span = AutonaActions.SCORE_MAX - AutonaActions.SCORE_MIN
    delta = max(-span, min(span, delta))

    def apply():
        # |delta| single-step adjustments (spec §6.1). Synchronous since
        # headless core Step 3 -- the actions write the state on this thread
        # instead of queueing a Qt signal into a board widget. The response
        # revision below is still the *published* one, which a board 1/2
        # score does not move until 反映 (R-Sync-11).
        if delta >= 0:
            for _ in range(delta):
                WebOps.team_scoreup(n, t)
        else:
            for _ in range(-delta):
                WebOps.team_scoredown(n, t)

    key = request.headers.get("Idempotency-Key")
    if key:
        if _idem.claim(key):
            try:
                apply()
            except Exception:
                _idem.release(key)
                raise
        # else: duplicate key — already applied, skip (spec §2.9)
    else:
        apply()
    # While the subtree is held: the edit is applied but not published, so this
    # revision is the last published one; the client sees the score after 反映 (§14.1a).
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>/score:reset", methods=["POST"])
@write_op("score.reset")
def score_reset(n):
    validate_edit_board(n)
    # Boards 1/2: AutonaActions.ResetScore, applied synchronously. While the
    # board is held it is not published: the revision below is the last
    # published one and does not move until 反映 -- same as score:adjust above.
    # Board 3: every
    # member back to full stocks and nobody playing (the board's Reset Stocks,
    # CrewBattleService.ResetStocks), published at once.
    WebOps.reset_scores(n)
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>/stats:refresh", methods=["POST"])
@write_op("stats.refresh")
def stats_refresh(n):
    # Board 3 (crew) has no statistics, so it is rejected like every other
    # board1/2-only operation rather than silently doing nothing.
    require_board_12(n)
    # Core's (StatsService, ADR-005 S3e-5), in both shells. The start.gg
    # fetches it kicks off are async: the revision here only covers the
    # synchronous part (spec §14.1a) — clients observe the finished stats
    # via the WS delta stream.
    WebOps.refresh_stats(n)
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>:swap-teams", methods=["POST"])
@write_op("swap-teams")
def swap_teams(n):
    # All three boards. On board 3 the crews' colours cross over with them
    # (CrewBattleService.SwapTeams, the board's own swap): spec §6.3.
    validate_edit_board(n)
    WebOps.swap_teams(n)
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>:apply", methods=["POST"])
@write_op("apply")
def apply_changes(n):
    require_board_12(n)
    WebOps.apply_changes(n)  # synchronous core write -> accurate
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>:start-next", methods=["POST"])
@write_op("start-next")
def start_next(n):
    # The match prepared on board 11 / 12 on board 1 / 2, published at once
    # with the board's edits not applied yet, and the preparation board
    # emptied for the next one (NextMatchService): one save cycle, so the
    # revision is accurate. Nothing is written when it is refused: while the
    # prepared set is still being fetched, and with nothing prepared -- a
    # second press.
    require_board_12(n)
    refusal = WebOps.start_next(n)
    if refusal == NextMatchService.LOADING:
        raise ApiError(NOT_READY, "the prepared set is still loading", 409)
    if refusal is not None:
        raise ApiError(CONFLICT, "no match is prepared", 409)
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>/teams/<int:t>/color", methods=["POST"])
@write_op("team.color")
def team_color(n, t):
    validate_edit_board(n)
    _validate_team(t)
    body = _json_body()
    color = body.get("color")
    if not isinstance(color, str) or not _COLOR_RE.match(color):
        raise ApiError(INVALID_ARGUMENT, "color must be a hex string like #FF0000", 400)
    if n == WebOps.CREW_BOARD:
        # As the crew's colour button keeps it, whichever way it was spelled.
        WebOps.crew_team_color(t, _color_rrggbb(color))
    else:
        WebOps.team_color(n, t, color)
    return ok(revision=current_revision())


def _crew_int(body, name, low, high):
    value = body[name]
    if not _is_index(value) or not low <= value <= high:
        raise ApiError(INVALID_ARGUMENT,
                       f"{name} must be an integer from {low} to {high}", 400)
    return value


def _crew_set_fields(body):
    """PATCH set's body on the crew board, checked before anything is written:
    a value the board's own inputs could not hold is refused, not rounded, and
    `characters` / `losers` (what this board does not have) are refused, not
    ignored -- answering OK for them would say something was done."""
    if not body:
        raise ApiError(INVALID_ARGUMENT, "nothing to set", 400)
    fields = {}
    for key, value in body.items():
        if key in schema.SCORE_MATCH_FIELDS:
            if not isinstance(value, str):
                raise ApiError(INVALID_ARGUMENT, f"{key} must be a string", 400)
            fields[key] = value
        elif key == "bestOf":
            fields[key] = _crew_int(
                body, key, 0, CrewBattleService.BEST_OF_MAX)
        elif key == "players":
            fields[key] = _crew_int(
                body, key, 1, CrewBattleService.MAX_MEMBERS)
        elif key == "teamName":
            team = value.get("team") if isinstance(value, dict) else None
            name = value.get("value") if isinstance(value, dict) else None
            # Nothing else in it either, as in the body itself.
            if not _is_index(team) or team not in (1, 2) \
                    or not isinstance(name, str) \
                    or set(value) - {"team", "value"}:
                raise ApiError(
                    INVALID_ARGUMENT,
                    "teamName must be {team: 1 or 2, value: a string}", 400)
            fields[key] = (team, name)
        else:
            raise ApiError(
                INVALID_ARGUMENT, f"the crew board has no field {key}", 400)
    return fields


@api_v1.route("/scoreboards/<int:n>/set", methods=["PATCH"])
@write_op("set.update", log_redact=("teamName",))
def set_update(n):
    validate_edit_board(n)
    body = _json_body()
    if n == WebOps.CREW_BOARD:
        WebOps.crew_update_set(_crew_set_fields(body))
        return ok(revision=current_revision())
    kwargs = {}
    if "bestOf" in body:
        kwargs["bestOf"] = _require_int(body["bestOf"], "bestOf")
    if "phase" in body:
        kwargs["phase"] = body["phase"]
    if "pool" in body:
        kwargs["pool"] = body["pool"]
    if "match" in body:
        kwargs["match"] = body["match"]
    if "players" in body:
        kwargs["players"] = _require_int(body["players"], "players")
    if "characters" in body:
        kwargs["characters"] = _require_int(body["characters"], "characters")
    losers = None
    if "losers" in body:
        flag = body["losers"]
        if not isinstance(flag, dict):
            raise ApiError(INVALID_ARGUMENT, "losers must be an object {team,value}", 400)
        losers = (_validate_team(flag.get("team")), _truthy(flag.get("value")))
    team_name = None
    if "teamName" in body:
        named = body["teamName"]
        if not isinstance(named, dict):
            raise ApiError(INVALID_ARGUMENT, "teamName must be an object {team,value}", 400)
        named_team = _validate_team(named.get("team"))
        value = named.get("value")
        if not isinstance(value, str):
            raise ApiError(INVALID_ARGUMENT, "teamName.value must be a string", 400)
        team_name = (named_team, value)

    def apply():
        # Every v1 team parameter names the *state* team (the column the
        # operator sees), as score:adjust and color do. The losers flag is
        # therefore set_team_losers (AutonaActions.SetTeamLosers, plus what
        # the old set-shaped write did besides -- see there), not
        # set_route's losers, which SetLoadService.ApplyLosers runs through
        # DisplayTeam() and which had to be flipped back here on a swapped
        # board until ADR-005 S2b. teamName needs nothing: set_route writes
        # it into the literal team{N}column.
        #
        # Applied in the order the legacy queries apply them: the rest, then
        # the losers flag, then the team name. That order is why the name
        # goes in a call of its own. One task through the board host, so no
        # other board operation (a swap, a clear, another PATCH set) lands
        # between the calls: under its re-entrant lock, in both shells since
        # ADR-005 S4ad (the calls inside run there again; the desktop ran
        # it on the GUI thread until then). Core-direct writes
        # (score:adjust, a colour) are not board operations and can land in
        # between, as they always could.
        #
        # And one save cycle: the calls' blocks nest in this one, so a face
        # that is not held never publishes a half-applied set.
        with StateManager.SaveBlock():
            if kwargs or (losers is None and team_name is None):
                WebOps.set_route(n, **kwargs)  # synchronous -> revision accurate
            if losers is not None:
                WebOps.set_team_losers(n, *losers)
            if team_name is not None:
                WebOps.set_route(n, team=team_name[0], teamName=team_name[1])

    WebOps.boardHost.Run(apply)
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>/match", methods=["PATCH"])
@write_op("match.update")
def match_update(n):
    # Some of {"phase", "pool", "match": str ("" empties it), "bestOf": an
    # integer 0..99 (0 included)}: board 1/2's match bar as its own inputs
    # write it (AutonaActions.SetMatchField / SetBestOf; ADR-005 S4z), in one
    # save cycle. Not PATCH set, which reads them as a set's payload does
    # (SetLoadService.ApplyMatchInfo: a blank phase or match is "not
    # carried", bestOf 0 too, and match_en is emptied): match_en is not
    # touched here. Checked as the crew board's PATCH set is: an empty body,
    # an unknown key or a value of another type is 400, nothing written.
    # While the board is held the revision is the last published one.
    require_player_board(n)
    body = _json_body()
    if not body:
        raise ApiError(INVALID_ARGUMENT, "nothing to set", 400)
    fields = {}
    for key, value in body.items():
        if key in schema.SCORE_MATCH_FIELDS:
            if not isinstance(value, str):
                raise ApiError(INVALID_ARGUMENT, f"{key} must be a string", 400)
            fields[key] = value
        elif key == "bestOf":
            fields[key] = _crew_int(body, key, 0, AutonaActions.BEST_OF_MAX)
        else:
            raise ApiError(
                INVALID_ARGUMENT, f"the match bar has no field {key}", 400)
    WebOps.update_match(n, fields)
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>/score:set", methods=["POST"])
@write_op("score.set")
def score_set(n):
    require_player_board(n)
    body = _json_body()
    for key in ("team1", "team2"):
        if key not in body:
            raise ApiError(INVALID_ARGUMENT, f"{key} is required", 400)
    team1 = _require_int(body["team1"], "team1")
    team2 = _require_int(body["team2"], "team2")
    # The v1 counterpart of the legacy POST /score (Web UI migration,
    # ADR-001 Addendum 2026-10-21), but not its action: post_score is a
    # set-shaped write that flips the teams on a swapped board, obeys
    # general.disable_scoreupdate and blanks match_en. This writes the two
    # *state* teams (AutonaActions.SetScore), clamped, in one save cycle.
    WebOps.set_scores(n, team1, team2)
    # Held subtree, like score:adjust: the revision is the last published one.
    return ok(revision=current_revision())


@api_v1.route(
    "/scoreboards/<int:n>/teams/<int:t>/members/<int:m>", methods=["PATCH"])
@write_op("crew.member.update", log_keys_only=True)
def crew_member_update(n, t, m):
    # Some of {"name": a string ("" empties the slot), "stock": 0..99 (the
    # board's spinbox), "active": true (this member, one the board shows, is
    # playing, in place of whoever was) or false (this member no longer is:
    # a member the state has moved on from leaves the marker where it is)},
    # in one save cycle: the
    # crew board's member row (ADR-005 S4w). The state team, as every v1 team
    # number; a swap moves the crews, not the columns. A name is logged by key
    # only, as the player PATCH's are.
    _crew_member(n, t, m)
    body = _json_body()
    if not body:
        raise ApiError(
            INVALID_ARGUMENT, "one of name, stock, active is required", 400)
    fields = {}
    for key, value in body.items():
        if key == "name":
            if not isinstance(value, str):
                raise ApiError(INVALID_ARGUMENT, "name must be a string", 400)
        elif key == "stock":
            value = _crew_int(body, key, 0, CrewBattleService.STOCK_MAX)
        elif key == "active":
            if not isinstance(value, bool):
                raise ApiError(
                    INVALID_ARGUMENT, "active must be true or false", 400)
        else:
            raise ApiError(
                INVALID_ARGUMENT, f"unknown member field: {key}", 400)
        fields[key] = value
    # Only a member the board shows can be marked as playing: Qt hides the
    # rows past the count, radio button and all. The rest (a name, a stock,
    # `active: false` for a marker a lowered count left behind) goes to any
    # row. Read before the write, not under its lock: a count lowered in
    # between leaves what marking first and lowering after leaves (the two
    # writes commute), as Qt can.
    if fields.get("active") is True:
        shown = WebOps.crew_member_count()
        if m > shown:
            raise ApiError(
                INVALID_ARGUMENT,
                f"member {m} is not shown (the crew has {shown}): only a "
                "shown member can be playing", 400)
    WebOps.crew_update_member(t, m, fields)
    return ok(revision=current_revision())


@api_v1.route(
    "/scoreboards/<int:n>/teams/<int:t>/members/<int:m>/stock:adjust",
    methods=["POST"])
@write_op("crew.member.stock")
def crew_member_stock_adjust(n, t, m):
    # {"delta"}: take stocks from / give them to one member, kept to 0..99
    # (ADR-005 S4w). A relative operation, so an Idempotency-Key is applied
    # once, as score:adjust's (spec §2.9). 0 changes nothing, and builds nothing.
    _crew_member(n, t, m)
    body = _json_body()
    delta = body.get("delta")
    if not _is_index(delta):
        raise ApiError(INVALID_ARGUMENT, "delta must be an integer", 400)

    def apply():
        if delta != 0:
            WebOps.crew_member_stock(n, t, m, delta)

    key = request.headers.get("Idempotency-Key")
    if key:
        if _idem.claim(key):
            try:
                apply()
            except Exception:
                _idem.release(key)
                raise
    else:
        apply()
    return ok(revision=current_revision())


@api_v1.route("/display-options", methods=["PATCH"])
@write_op("display-options.update")
def display_options_update():
    body = _json_body()
    if not body:
        raise ApiError(
            INVALID_ARGUMENT, "at least one display option is required", 400)
    # Validate every key and value before applying any, so a bad entry
    # changes nothing. Values are JSON booleans only: the legacy route's
    # bool() made the string "false" switch an option *on*.
    unknown = sorted(k for k in body if k not in schema.DISPLAY_OPTION_KEYS)
    if unknown:
        raise ApiError(
            INVALID_ARGUMENT, f"unknown display option: {', '.join(unknown)}", 400)
    notBool = sorted(k for k, v in body.items() if not isinstance(v, bool))
    if notBool:
        raise ApiError(
            INVALID_ARGUMENT,
            f"display option values must be true or false: {', '.join(notBool)}",
            400)
    for key, value in body.items():
        result = WebOps.set_display_option({"option": key, "value": value})
        if result != "OK":
            raise ApiError(INVALID_ARGUMENT, str(result), 400)
    # display_options is not held: the write is published synchronously.
    return ok(revision=current_revision())


# ── Destructive (confirm required, spec §7.2) ──
@api_v1.route("/scoreboards/<int:n>:clear", methods=["POST"])
@write_op("clear")
def clear(n):
    # Board 3: the reset of :reset-match, one member a crew, every row emptied
    # (the crews' names and colours stay).
    validate_edit_board(n)
    _require_confirm(_json_body())
    WebOps.clear_all(n)
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>:discard", methods=["POST"])
@write_op("discard")
def discard_changes(n):
    require_board_12(n)
    _require_confirm(_json_body())
    WebOps.discard_changes(n)
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>:reset-all", methods=["POST"])
@write_op("reset-all")
def reset_all(n):
    # The desktop's すべての入力値をリセット (AutonaActions.ClearBoard, ADR-005
    # S4u). Not :clear, which puts the counts back to one and keeps the team
    # names: this empties the team names too and leaves the counts.
    require_player_board(n)
    _require_confirm(_json_body())
    WebOps.reset_all(n)
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>:reset-players", methods=["POST"])
@write_op("reset-players")
def reset_players(n):
    # Board 3: every member row emptied, the count stays (ClearCrew).
    validate_edit_board(n)
    _require_confirm(_json_body())
    WebOps.reset_players(n)
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>:reset-match", methods=["POST"])
@write_op("reset-match")
def reset_match(n):
    # Board 3: full stocks and nobody playing, the match bar and the best of.
    validate_edit_board(n)
    _require_confirm(_json_body())
    WebOps.reset_match(n)
    return ok(revision=current_revision())


# ── Board overwrite (confirm recommended, spec §7.1) ──
@api_v1.route("/scoreboards/<int:n>:load-set", methods=["POST"])
@write_op("load-set")
def load_set(n):
    require_player_board(n)
    body = _json_body()
    set_id = body.get("setId")
    if set_id is None:
        raise ApiError(INVALID_ARGUMENT, "setId is required", 400)
    no_mains = _truthy(body.get("noMains", False))
    # Core's since ADR-005 S3e-7 (SetFollowService), in both shells. With
    # no tournament there is nothing to load, and the board is left as it
    # is (the legacy route answers "OK").
    if AutonaTournamentDataProvider.instance.GetProvider() is None:
        raise ApiError(NOT_READY, "no tournament loaded", 409)
    WebOps.load_set(n, str(set_id), no_mains=no_mains)
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>:pull-stream", methods=["POST"])
@write_op("pull-stream")
def pull_stream(n):
    # The streamer's channel's next set, followed (ADR-005 S3e-7 論点 3:
    # it did nothing). Without a tournament or a channel there is nothing
    # to follow -- NOT_READY here, where the legacy route answers "OK".
    require_player_board(n)
    if AutonaTournamentDataProvider.instance.GetProvider() is None:
        raise ApiError(NOT_READY, "no tournament loaded", 409)
    if WebOps.stream_channel() is None:
        raise ApiError(NOT_READY, "twitch_username is not set", 409)
    WebOps.pull_stream_set(n)
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>:follow", methods=["POST"])
@write_op("follow")
def follow(n):
    # A row of GET /tournament/stations: {"type": "station", "id", "identifier"
    # (optional: what the board shows it as)} or {"type": "stream",
    # "identifier": the channel, "id" (optional)}. As the station window's row
    # (ADR-005 S4v; SetFollowService.FollowStation): its current set is looked
    # up and loaded, whatever the board shows -- a set it has none of leaves the
    # board as it is. It is not checked against the list: the board follows
    # what it is told, as :pull-stream follows the setting's channel. With no
    # tournament there is nothing to follow.
    require_player_board(n)
    body = _json_body()
    kind = body.get("type")
    if kind not in ("station", "stream"):
        raise ApiError(
            INVALID_ARGUMENT, 'type must be "station" or "stream"', 400)
    stationId, identifier = body.get("id"), body.get("identifier")
    if kind == "station" and stationId is None:
        raise ApiError(INVALID_ARGUMENT, "a station needs its id", 400)
    if kind == "stream" and not isinstance(identifier, str):
        raise ApiError(
            INVALID_ARGUMENT, "a stream needs its identifier, a string", 400)
    for name, value in (("id", stationId), ("identifier", identifier)):
        if value is not None and not _is_follow_value(value):
            raise ApiError(INVALID_ARGUMENT,
                           f"{name} must be a number or a string", 400)
    if AutonaTournamentDataProvider.instance.GetProvider() is None:
        raise ApiError(NOT_READY, "no tournament loaded", 409)
    WebOps.follow_station(
        n, {"type": kind, "id": stationId, "identifier": identifier})
    return ok(revision=current_revision())


@api_v1.route("/scoreboards/<int:n>:stop-follow", methods=["POST"])
@write_op("stop-follow")
def stop_follow(n):
    # The board's timer row's cancel button (ADR-005 S4v): the poll stopped,
    # the station and the followed set forgotten. What the board shows stays.
    require_player_board(n)
    WebOps.stop_follow(n)
    return ok(revision=current_revision())
