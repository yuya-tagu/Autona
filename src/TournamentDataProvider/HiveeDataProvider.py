"""The Hivee tournament provider: a Hivee event read through its stream
overlay's JSON, read only (core/HiveeUrl.py has the URL and its token).

What the overlay hands out is what is read: the match on stream
(``current``: names, scores, seeds, X handles and avatars, the grand final's
losers flags, the characters of the set, the round's label, the station,
the program and its pool), the matches queued for the stream (``queue``:
the same without the X handles and the avatars -- and the seeds but a
bracket's) and the Top 8 of a double elimination program (``view=top8``).
Nothing is written back to Hivee. A seat not decided yet ("未定") and a
name Hivee hides ("（不明）") are no name.

How it fits what the app asks a provider for:

- the stream follow (core/SetFollowService.py): the event is one stream.
  ``GetStations`` answers one stream row and ``GetStreamMatchId`` the match
  on stream (else the first one queued) whatever the stream is called -- so
  the station dialog's row and the web's pull of the streamer's channel both
  follow it -- and ``GetMatch`` its set, in StartGGDataProvider's set shape
  (Hivee's match id, a uuid string, is the set id). The stream queue is
  ``streamQueue.hivee`` (a fixed key: the event's title is no state key).
- what is remembered of a match across reads, by its id (``_Memory``; per
  event, outside the provider, so a forced reload -- which builds the
  provider again -- keeps it; the newest ``_KEPT`` matches):
  - its sides: the overlay's own swap (Hivee's display-only "左右入れ替え")
    is undone within a match -- the sides a match was first read with stay
    its sides, or a swap in Hivee mid-set would put one player's score
    under the other's name on the next update. A side read with no name is
    filled in once its name comes.
  - its last content: a match that has left the stream and the queue (it
    ended) answers what was read of it last, so a board following it gets
    the score it ended on rather than nothing.
  - each player's characters and their seed, X handle and avatar, as last
    handed out: an update (the follow's tick: SetFollowService
    ._PlayerUpdate) writes a player's characters only when they changed
    since (``selection_changed``; writing them again would put back the
    skin the operator picked), and the seed, X handle and avatar when they
    were filled in since (``filled_in``: a queued match loaded first gets
    them once it is on stream). A value the overlay stops handing out (the
    match back in the queue) is kept. "Since the last read" is the
    provider's, not a board's: two boards following the same match, or a
    v1 GET /sets/{id} in between, see a change once between them.
- the game: Hivee is Super Smash Bros. Ultimate only, so the tournament's
  videogame is start.gg's SSBU id (``SSBU_STARTGG_ID``) and the adapter
  selects it the way it does a start.gg tournament's. The characters are
  Hivee's SSBU codes, mapped to the asset config's character keys
  (``HIVEE_TO_SSBU``; tests/test_hivee_provider.py keeps it whole), under
  the loaded game's codename when it is an SSBU game (a mod of it with its
  own codename included), else the first scanned SSBU game's.
- the Top 8 (core/Top8Service.py): ``GetTop8`` answers the overlay's eleven
  matches in Top8Model.FromBracket's shapes.
- the bracket (``view=bracket``: the programs and every match, with each
  player's participant id, seed and characters): read once per
  ``BRACKET_CACHE_SECS``, it is
  - the entrants (``GetEntrants``): the participants with a name, into the
    player DB and the name candidates the way start.gg's are, and the
    stream title's top entrants. Without their participant id: it names a
    player within this event only, and the DB's record of a tag outlives
    the event (its id is start.gg's, or whichever tournament listed the
    tag last);
  - the phases (the programs), their groups (a program's pools, and its
    bracket outside them) and their sets (``GetTournamentPhases`` /
    ``GetMatches``: the set selection) -- a match chosen there that was
    never queued is a set too (``GetMatch``) -- and the match list
    (``GetAnalysisPhaseGroup``, start.gg's phase group shape);
  - the event's last sets of a player (``GetLastSets``): a board slot's id
    is the participant's, tagged (``PlayerId``), when the player came with
    a set. The adapter does not ask start.gg's statistics for such an id
    once another provider is loaded;
  - what a scoreboard match's players are looked up in, with no request of
    its own: their id, and the seed of a queued match's player (the
    overlay gives a bracket's only), from the last bracket read
    (``_known``), filled in as the seed is once it comes.
  A Hivee from before the bracket view (it answers the scoreboard, not the
  bracket) is told once per provider and not asked again: the entrants are
  the whole player DB, and the phases, sets, match list and last sets
  none -- an empty answer, strict or not, as before the view. A bracket
  that could not be read otherwise is a failure (LookupError when strict),
  kept as long as a read and warned about once until one answers.
- what the overlay does not carry -- standings, players' history across
  events -- answers empty. The head-to-head and the placement history are
  start.gg's only (AutonaStatsUtil.IsStartGG).

The token is a secret: no URL is logged, and a failed request is logged by
its kind alone (a requests exception's text carries the URL). The state and
the READ APIs show the URL masked (TournamentService.PublishedUrl).

Threads: the reads come from jobs of the task executor (the follow, the
Top 8, the tournament's data, the media), several at once, and ``GetMatch``
also from a web request's thread (the legacy /get-match, Socket.IO's
get_match, v1's GET /sets/{id}); the constructor and ``videogame`` are the
adapter's, on the main thread. Nothing here needs the GUI thread or holds a
lock while asking Hivee. The overlay is read once per view and kept for
``CACHE_SECS`` (a read that failed for ``FAILURE_SECS``, so a Hivee that is
down does not hold a job for every read), and reads that ask while a read
of the same view is waiting for Hivee wait for its answer rather than ask
again: the follow's 5-second tick -- the set, the stream queue, the
stream's current set, each board -- makes one request. A transient failure
(a connection error, a 429 or a 5xx) is asked again once after
``RETRY_WAIT_SECS``; a timeout and a 404 are not, nor anything once the
app is stopping. Import side effects: none (pitfalls #1).
"""
import re
import threading
import time
from collections import Counter, OrderedDict

import orjson
import requests
from loguru import logger

from ..AutonaPlayerDB import AutonaPlayerDB
from ..core import HiveeUrl
from ..core import Top8Model as top8
from ..core.GameAssetCatalog import GameAssetCatalog
from ..core.PlayerDB import PlayerDB
from ..core.StreamService import StreamService
from ..core.TaskExecutor import TaskExecutor
from ..Helpers.AutonaLocaleHelper import AutonaLocaleHelper
from .StartGGDataProvider import StartGGDataProvider
from .TournamentDataProvider import TournamentDataProvider

# start.gg's videogame id of Super Smash Bros. Ultimate: what the asset
# config's smashgg_game_id names the game by (GameAssetCatalog
# .GameFromStartGGId).
SSBU_STARTGG_ID = 1386
# The game's codename when no scanned game has that id.
SSBU_CODENAME = "ssbu"

SCOREBOARD = "scoreboard"
TOP8 = "top8"
BRACKET = "bracket"

# A Hivee player's id on a board slot (`score.*.player.*.id`): the
# participant's id, which names them within this event only, tagged so that
# nothing takes it for a start.gg id (the adapter answers start.gg's
# statistics nothing for it). Never in the player DB: the entrants are
# handed to it without one.
PLAYER_ID_PREFIX = "hivee:"

# The phase of the matches that belong to no program.
NO_PROGRAM = "none"

# A match's bracket side, in the order a player goes through them: the
# winners side (or a single bracket's "main"), the losers side, the grand
# final. A player's path never goes back.
_STAGES = {"main": 0, "winners": 0, "losers": 1, "grand_final": 2}

# How many of a player's sets the last sets list (start.gg's query asks 10).
LAST_SETS_KEPT = 10

# Hivee's SSBU character codes (Hivee's src/lib/ssbu/characters.ts) -> the
# character's key in the asset config (character_to_codename: its en_name).
# Hivee's nameEn is the config's key for every fighter; the config's
# "Random" has no Hivee code.
HIVEE_TO_SSBU = {
    "mario": "Mario",
    "donkey_kong": "Donkey Kong",
    "link": "Link",
    "samus": "Samus",
    "dark_samus": "Dark Samus",
    "yoshi": "Yoshi",
    "kirby": "Kirby",
    "fox": "Fox",
    "pikachu": "Pikachu",
    "luigi": "Luigi",
    "ness": "Ness",
    "captain_falcon": "Captain Falcon",
    "jigglypuff": "Jigglypuff",
    "peach": "Peach",
    "daisy": "Daisy",
    "bowser": "Bowser",
    "ice_climbers": "Ice Climbers",
    "sheik": "Sheik",
    "zelda": "Zelda",
    "dr_mario": "Dr. Mario",
    "pichu": "Pichu",
    "falco": "Falco",
    "marth": "Marth",
    "lucina": "Lucina",
    "young_link": "Young Link",
    "ganondorf": "Ganondorf",
    "mewtwo": "Mewtwo",
    "roy": "Roy",
    "chrom": "Chrom",
    "mr_game_and_watch": "Mr. Game & Watch",
    "meta_knight": "Meta Knight",
    "pit": "Pit",
    "dark_pit": "Dark Pit",
    "zero_suit_samus": "Zero Suit Samus",
    "wario": "Wario",
    "snake": "Snake",
    "ike": "Ike",
    "pokemon_trainer": "Pokémon Trainer",
    "diddy_kong": "Diddy Kong",
    "lucas": "Lucas",
    "sonic": "Sonic",
    "king_dedede": "King Dedede",
    "olimar": "Olimar",
    "lucario": "Lucario",
    "rob": "R.O.B.",
    "toon_link": "Toon Link",
    "wolf": "Wolf",
    "villager": "Villager",
    "mega_man": "Mega Man",
    "wii_fit_trainer": "Wii Fit Trainer",
    "rosalina_and_luma": "Rosalina & Luma",
    "little_mac": "Little Mac",
    "greninja": "Greninja",
    "mii_brawler": "Mii Brawler",
    "mii_swordfighter": "Mii Swordfighter",
    "mii_gunner": "Mii Gunner",
    "palutena": "Palutena",
    "pac_man": "Pac-Man",
    "robin": "Robin",
    "shulk": "Shulk",
    "bowser_jr": "Bowser Jr.",
    "duck_hunt": "Duck Hunt",
    "ryu": "Ryu",
    "ken": "Ken",
    "cloud": "Cloud",
    "corrin": "Corrin",
    "bayonetta": "Bayonetta",
    "inkling": "Inkling",
    "ridley": "Ridley",
    "simon": "Simon",
    "richter": "Richter",
    "king_k_rool": "King K. Rool",
    "isabelle": "Isabelle",
    "incineroar": "Incineroar",
    "piranha_plant": "Piranha Plant",
    "joker": "Joker",
    "hero": "Hero",
    "banjo_and_kazooie": "Banjo & Kazooie",
    "terry": "Terry",
    "byleth": "Byleth",
    "min_min": "Min Min",
    "steve": "Steve",
    "sephiroth": "Sephiroth",
    "pyra_mythra": "Pyra / Mythra",
    "kazuya": "Kazuya",
    "sora": "Sora",
}

# Hivee names a double elimination's rounds as start.gg does, but without
# the hyphen ("Winners Semi Final"); the round names are translated from
# start.gg's spelling (StartGGDataProvider.TranslateRoundName).
_UNHYPHENATED = re.compile(r" (Semi|Quarter) Final$")
# Hivee's single elimination round labels (決勝 / 準決勝 / 準々決勝 / R{n})
# and its round robin's.
_SINGLE_ELIMINATION = re.compile(r"^(決勝|準決勝|準々決勝|R\d+)$")
_ROUND_ROBIN_LABEL = "総当たり（リーグ戦）"

# What the overlay puts for a seat not decided yet and for a name it hides
# (Hivee's src/lib/overlay/payload.ts nameOf): no name.
_NO_NAMES = ("未定", "（不明）")

# The stream queue's one stream (streamQueue.<this>).
STREAM_NAME = "hivee"

# The matches remembered per event (the newest ones), and the events.
_KEPT = 32
_EVENTS_KEPT = 4

# The character codes the table does not know, warned about once each.
_unknownCodes = set()
_unknownLock = threading.Lock()


def Characters(codes):
    """Hivee's character codes as the asset config's keys, in order; codes
    the table does not know are left out (and logged, once a code)."""
    if not isinstance(codes, list):
        return []
    names = []
    for code in codes:
        name = HIVEE_TO_SSBU.get(code) if isinstance(code, str) else None
        if name is None:
            key = code if isinstance(code, str) else repr(code)
            with _unknownLock:
                first = key not in _unknownCodes
                _unknownCodes.add(key)
            if first:
                logger.warning(f"Hivee: unknown character code {code!r}")
            continue
        names.append(name)
    return names


def Mains(codes, codename):
    """A player's `mains` (PlayerService.ApplyData's dict form) for the
    characters `codes`: {codename: [[key, skin 0], ...]}; {} when none."""
    names = Characters(codes)
    if not names:
        return {}
    return {codename: [[name, 0] for name in names]}


def RoundName(label):
    """The board's round name for a Hivee round label: translated where it
    is start.gg's (the double elimination's), the label itself otherwise."""
    if not isinstance(label, str) or not label:
        return ""
    if not AutonaLocaleHelper.matchNames:
        # The round names are not loaded (a test, a shell that did not
        # load them): nothing to translate with.
        return label
    translated = StartGGDataProvider.TranslateRoundName(
        _UNHYPHENATED.sub(r" \1-Final", label))
    return translated or label


def RoundNameEn(label):
    """The English round text (match_en): the double elimination's label in
    start.gg's spelling; "" for one that is not English."""
    if not isinstance(label, str) or not label.isascii():
        return ""
    return _UNHYPHENATED.sub(r" \1-Final", label)


def BracketType(match):
    """start.gg's bracketType a Hivee match stands for, as far as its
    bracket and round label tell; "" when they do not."""
    bracket = match.get("bracket")
    label = match.get("roundLabel") or ""
    if bracket in ("losers", "grand_final") or label.startswith(
            ("Winners ", "Losers ", "Grand Final")):
        return "DOUBLE_ELIMINATION"
    if _SINGLE_ELIMINATION.match(label):
        return "SINGLE_ELIMINATION"
    if label == _ROUND_ROBIN_LABEL:
        return "ROUND_ROBIN"
    return ""


def PoolName(match):
    """The pool's name (tournament_pool) of a match in a program split in
    pools; "" otherwise."""
    number = match.get("poolNumber")
    if number is None:
        return ""
    template = AutonaLocaleHelper.phaseNames.get("group") \
        if isinstance(AutonaLocaleHelper.phaseNames, dict) else None
    try:
        return (template or "Pool {0}").format(number)
    except (IndexError, KeyError, ValueError):
        return f"Pool {number}"


def _Player(side):
    return side if isinstance(side, dict) else {}


def _Name(side):
    """A seat's name; "" when it has none (undecided, hidden)."""
    name = _Player(side).get("name")
    if not isinstance(name, str) or name in _NO_NAMES:
        return ""
    return name


def _Codes(side):
    """A seat's character codes as a tuple (what is compared across reads)."""
    codes = _Player(side).get("characters")
    return tuple(codes) if isinstance(codes, list) else ()


def _IsSsbu(game):
    """Whether a game config is SSBU: start.gg's SSBU id is its own or an
    alternate version's (GameAssetCatalog.GameFromStartGGId's test)."""
    if not isinstance(game, dict):
        return False
    ids = [game.get("smashgg_game_id")] + [
        alternate.get("smashgg_game_id")
        for alternate in game.get("alternate_versions") or []
        if isinstance(alternate, dict)]
    return str(SSBU_STARTGG_ID) in {str(i) for i in ids if i is not None}


# ── the bracket view (view=bracket) ──────────────────────────────────────

def PlayerId(participantId):
    """A participant's id as a board slot's id (PLAYER_ID_PREFIX); "" for
    none."""
    if not isinstance(participantId, str) or not participantId:
        return ""
    return PLAYER_ID_PREFIX + participantId


def ParticipantOf(playerId):
    """The participant id in a slot's id made by PlayerId; None for any
    other id (a start.gg one, a local one)."""
    if isinstance(playerId, str) and playerId.startswith(PLAYER_ID_PREFIX):
        return playerId[len(PLAYER_ID_PREFIX):] or None
    return None


def _Pid(side):
    pid = _Player(side).get("participantId")
    return pid if isinstance(pid, str) and pid else None


def _Seed(side):
    seed = _Player(side).get("seed")
    if isinstance(seed, int) and not isinstance(seed, bool) and seed > 0:
        return seed
    return None


def _Round(match):
    number = match.get("round")
    if isinstance(number, int) and not isinstance(number, bool):
        return number
    return 0


def _Number(match):
    number = match.get("matchNumber")
    if isinstance(number, int) and not isinstance(number, bool):
        return number
    return 0


def _Progress(match):
    """Where a match sits on a player's way through a program: its side
    (_STAGES), round and number."""
    return (_STAGES.get(match.get("bracket"), 0), _Round(match),
            _Number(match))


def _PhaseId(match):
    return match.get("programId") or NO_PROGRAM


def GroupId(match):
    """The phase group a bracket match is in: its program's pool, or the
    program's bracket outside its pools."""
    pool = match.get("poolNumber")
    return f"{_PhaseId(match)}#{'' if pool is None else pool}"


def _Completed(match):
    return match.get("state") == "completed" and match.get("winner") in (0, 1)


def Scores(match):
    """A match's [a, b]: the scores entered; a decided match whose scores
    do not say who won (a DQ, nothing entered) as start.gg answers one --
    the DQ'd side -1 against 0, else 1-0 to the winner. A score not
    entered is None."""
    raw = [_Player(match.get(key)).get("score")
           for key in ("playerA", "playerB")]
    scores = [s if isinstance(s, int) and not isinstance(s, bool) else None
              for s in raw]
    if not _Completed(match):
        return scores
    winner = match.get("winner")
    if None not in scores and scores[winner] > scores[1 - winner]:
        return scores
    dq = match.get("dq")
    loserDq = isinstance(dq, list) and len(dq) == 2 and bool(dq[1 - winner])
    decided = [None, None]
    decided[winner] = 0 if loserDq else 1
    decided[1 - winner] = -1 if loserDq else 0
    return decided


def BracketMatches(payload):
    """The bracket view's matches (dicts with a matchId)."""
    matches = (payload or {}).get("matches")
    if not isinstance(matches, list):
        return []
    return [m for m in matches if isinstance(m, dict) and m.get("matchId")]


def _Programs(payload):
    programs = (payload or {}).get("programs")
    if not isinstance(programs, list):
        return []
    return [p for p in programs if isinstance(p, dict) and p.get("id")]


def _ProgramRank(payload):
    """{program id: its place in time}: the programs by startedAt (one not
    started after those that did), the event page's order between equals;
    the matches of a program the list does not have, last."""
    programs = _Programs(payload)
    ordered = sorted(
        range(len(programs)),
        key=lambda i: (not isinstance(programs[i].get("startedAt"), str),
                       programs[i].get("startedAt") or "", i))
    return {programs[i]["id"]: rank for rank, i in enumerate(ordered)}


def KnownIndex(payload):
    """What a scoreboard match's players are looked up in, once a bracket
    was read: {"matches": {match id: match}, "players": {(program name,
    name): (participant id, seed)}}. A name two participants of a program
    share names neither."""
    matches = {}
    players = {}
    shared = set()
    for match in BracketMatches(payload):
        matches[str(match["matchId"]).lower()] = match
        for key in ("playerA", "playerB"):
            side = match.get(key)
            name, pid = _Name(side), _Pid(side)
            if not name or pid is None:
                continue
            at = (match.get("programName") or "", name)
            known = players.get(at)
            if known is not None and known[0] != pid:
                shared.add(at)
            players[at] = (pid, _Seed(side) or (known or (None, None))[1])
    for at in shared:
        players.pop(at, None)
    return {"matches": matches, "players": players}


def Entrants(payload, codename):
    """The participants of every match, once each (by participant id, those
    with a name only), for the player DB and the stream title: (players,
    top entrants). A player is {"gamerTag", "seed", "mains"} -- no id (a
    participant's names them in this event only) and nothing the DB keeps
    of its own (prefix, X handle) to be overwritten; "seed" and "mains"
    only when they have one. Their seed is their
    first program's that gives one (the event page's order), their mains
    the characters they played, most played first, as start.gg's
    (one-element rows: the DB keeps its skin)."""
    order = {p["id"]: i for i, p in enumerate(_Programs(payload))}
    found = {}
    for match in sorted(BracketMatches(payload),
                        key=lambda m: order.get(m.get("programId"),
                                                len(order))):
        for key in ("playerA", "playerB"):
            side = match.get(key)
            name, pid = _Name(side), _Pid(side)
            if not name or pid is None:
                continue
            entry = found.setdefault(
                pid, {"name": name, "seed": None, "codes": Counter()})
            if entry["seed"] is None:
                entry["seed"] = _Seed(side)
            for code in _Player(side).get("characters") or []:
                if isinstance(code, str):
                    entry["codes"][code] += 1
    players, top = [], []
    for entry in found.values():
        names = Characters([code for code, _ in entry["codes"].most_common()])
        player = {"gamerTag": entry["name"]}
        if entry["seed"] is not None:
            # No key for none: the merge would put None over a seed.
            player["seed"] = entry["seed"]
        if names:
            player["mains"] = {codename: [[name] for name in names]}
        players.append(player)
        top.append({"seed": entry["seed"] or 999999,
                    "gamerTag": entry["name"]})
    top.sort(key=lambda e: e["seed"])
    return players, top


def Phases(payload):
    """The programs as start.gg's phases: each program's matches in groups
    -- its pools by number, then its bracket outside them -- with the
    groups' bracket type. A program with no match yet has no group; the
    matches of no program (or of one the list does not have) come last."""
    matches = BracketMatches(payload)
    phases = []
    seen = set()
    for program in _Programs(payload):
        seen.add(program["id"])
        phases.append({"id": program["id"],
                       "name": program.get("title") or "", "groups": []})
    for match in matches:
        phaseId = _PhaseId(match)
        if phaseId not in seen:
            seen.add(phaseId)
            phases.append({"id": phaseId,
                           "name": match.get("programName") or "",
                           "groups": []})
    byPhase = {phase["id"]: phase for phase in phases}
    groups = {}
    for match in matches:
        groupId = GroupId(match)
        group = groups.get(groupId)
        if group is None:
            group = groups[groupId] = {
                "id": groupId, "name": PoolName(match), "bracketType": "",
                "_pool": match.get("poolNumber")}
            byPhase[_PhaseId(match)]["groups"].append(group)
        if not group["bracketType"]:
            group["bracketType"] = BracketType(match)
    for phase in phases:
        phase["groups"].sort(key=lambda g: (
            g["_pool"] is None,
            g["_pool"] if isinstance(g["_pool"], int) else 0))
        for group in phase["groups"]:
            del group["_pool"]
    return phases


def _GroupMatches(payload, groupIds=None):
    """The bracket's matches, of the groups `groupIds` (None: all), in the
    order of their phases and groups, then each group's progress."""
    phases = Phases(payload)
    place = {group["id"]: (i, j) for i, phase in enumerate(phases)
             for j, group in enumerate(phase["groups"])}
    wanted = None if groupIds is None else {str(g) for g in groupIds}
    chosen = [m for m in BracketMatches(payload)
              if wanted is None or GroupId(m) in wanted]
    return sorted(chosen, key=lambda m: (place.get(GroupId(m), (0, 0)),
                                         _Progress(m)))


def AnalysisGroup(payload, groupId):
    """One group's matches as StartGGDataProvider.GetAnalysisPhaseGroup's
    {entrants, sets, progressionsOut} (core.Bracket's input): the rounds
    keyed as start.gg's (the winners side or a single bracket positive, the
    losers side negative, the grand final -- and its reset -- after the
    last winners round), each round's matches by number, the round's name
    Hivee's label. A set's sides are the players' seeds (an entrant
    number past the seeds for a player with none; no side for a hidden
    one). In an elimination bracket each set is wired to where its players
    went next -- a player's next match, which the overlay does not say, is
    found by their id -- so that the match list's numbers that follow the
    bracket (where a loser places, a losers run) can be worked out."""
    matches = _GroupMatches(payload, [groupId])
    if not matches:
        return {"entrants": [], "sets": {}, "progressionsOut": []}

    # The entrant numbers: the seeds, then the players with none.
    numbers = {}
    taken = set()
    for match in matches:
        for key in ("playerA", "playerB"):
            side = match.get(key)
            pid, seed = _Pid(side), _Seed(side)
            if pid is not None and pid not in numbers and seed is not None \
                    and seed not in taken:
                numbers[pid] = seed
                taken.add(seed)
    following = max(taken, default=0)
    names = {}
    for match in matches:
        for key in ("playerA", "playerB"):
            side = match.get(key)
            pid = _Pid(side)
            if pid is None:
                continue
            if pid not in numbers:
                following += 1
                numbers[pid] = following
            names.setdefault(pid, _Name(side))
    entrants = [{} for _ in range(max(numbers.values(), default=0))]
    for pid, number in numbers.items():
        entrants[number - 1] = {"players": [{"gamerTag": names[pid]}]}

    upper = max((_Round(m) for m in matches
                 if _STAGES.get(m.get("bracket"), 0) == 0), default=0)

    def roundKey(match):
        stage = _STAGES.get(match.get("bracket"), 0)
        number = _Round(match) or 1
        if stage == 1:
            return -number
        if stage == 2:
            return upper + number
        return number

    slots = {}
    for match in matches:
        slots[match["matchId"]] = [
            {"prereqType": "seed", "prereqId": None, "prereqPlacement": None,
             "seedNum": numbers.get(_Pid(match.get(key)))}
            for key in ("playerA", "playerB")]
    bracketType = next((group["bracketType"] for phase in Phases(payload)
                        for group in phase["groups"]
                        if group["id"] == str(groupId)), "")
    if bracketType in ("DOUBLE_ELIMINATION", "SINGLE_ELIMINATION"):
        paths = {}
        for match in matches:
            for index, key in enumerate(("playerA", "playerB")):
                pid = _Pid(match.get(key))
                if pid is not None:
                    paths.setdefault(pid, []).append((match, index))
        for path in paths.values():
            path.sort(key=lambda step: _Progress(step[0]))
            for (match, index), (after, seat) in zip(path, path[1:]):
                if not _Completed(match):
                    continue
                slot = slots[after["matchId"]][seat]
                slot["prereqType"] = "set"
                slot["prereqId"] = match["matchId"]
                slot["prereqPlacement"] = \
                    1 if match.get("winner") == index else 2

    # In their progress (_GroupMatches): a round's sets by number.
    sets = {}
    for match in matches:
        sets.setdefault(str(roundKey(match)), []).append({
            "id": match["matchId"],
            "identifier": None,
            "score": Scores(match),
            "finished": _Completed(match),
            "slots": slots[match["matchId"]],
            "fullRoundText": RoundName(match.get("roundLabel") or ""),
        })
    return {"entrants": entrants, "sets": sets, "progressionsOut": []}


def LastSets(payload, participantId):
    """A participant's decided sets, the latest first (the programs by
    when they started, then each one's progress), in
    StartGGDataProvider.GetLastSets' rows: the participant is player 1."""
    rank = _ProgramRank(payload)
    played = []
    for match in BracketMatches(payload):
        if not _Completed(match):
            continue
        sides = [match.get("playerA"), match.get("playerB")]
        pids = [_Pid(side) for side in sides]
        if participantId not in pids:
            continue
        played.append((match, pids.index(participantId)))
    played.sort(key=lambda step: (
        rank.get(step[0].get("programId"), len(rank)), _Progress(step[0])),
        reverse=True)
    rows = []
    for match, index in played[:LAST_SETS_KEPT]:
        sides = [_Player(match.get("playerA")), _Player(match.get("playerB"))]
        scores = Scores(match)
        pool = match.get("poolNumber")
        row = {"phase_id": "" if pool is None else str(pool),
               "phase_name": match.get("programName") or "",
               "round_name": RoundName(match.get("roundLabel") or "")}
        for number, seat in (("1", index), ("2", 1 - index)):
            row[f"player{number}_score"] = scores[seat] \
                if scores[seat] is not None else "0"
            # 0 for none, as start.gg's (a None is no delta row).
            row[f"player{number}_seed"] = _Seed(sides[seat]) or 0
            row[f"player{number}_team"] = ""
            row[f"player{number}_name"] = _Name(sides[seat])
        rows.append(row)
    return rows


class _Memory:
    """What is remembered of one event's matches (see the module
    docstring): {match id: record}, the newest _KEPT. A record's keys:
    "sides" (the two names, as first read and filled in), "match" (the last
    content read) and "players" ({name: what was handed out of them:
    "codes", and "seed" / "twitter" / "avatar" once known})."""

    def __init__(self):
        self.lock = threading.Lock()
        self.matches = OrderedDict()

    def Record(self, matchId):
        """Match `matchId`'s record, made when there is none. The caller
        holds the lock."""
        key = str(matchId).lower()
        record = self.matches.get(key)
        if record is None:
            record = self.matches[key] = {}
            while len(self.matches) > _KEPT:
                self.matches.popitem(last=False)
        else:
            self.matches.move_to_end(key)
        return record

    def Find(self, matchId):
        """Match `matchId`'s record, or None. The caller holds the lock."""
        return self.matches.get(str(matchId).lower())


class _Flight:
    """One read of a view asking Hivee: the reads that come meanwhile wait
    for its answer."""

    def __init__(self):
        self.done = threading.Event()
        self.payload = None


class HiveeDataProvider(TournamentDataProvider):
    _request_timeout_secs = 10.0
    # How long an overlay read answers the reads after it, and a read that
    # failed (nothing is asked of Hivee meanwhile).
    CACHE_SECS = 2.0
    FAILURE_SECS = 5.0
    # The bracket view (every match of the event) is kept longer -- a read
    # that failed too: the set selection opened again, a player loaded after
    # another, the match list, a follow of a match no read has do not each
    # ask Hivee for it. Short enough that the set selection's refresh shows
    # what was reported since (the provider cannot tell a refresh from an
    # opening).
    BRACKET_CACHE_SECS = 10.0
    # What a Hivee from before the bracket view answers it (while it answers
    # the scoreboard): an unknown view's status, or another view's payload.
    _NO_BRACKET_STATUSES = frozenset({400, 404})
    # A transient failure is asked again once, after this wait (tests set
    # it to 0). The statuses that count as transient:
    RETRY_WAIT_SECS = 1.0
    _RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})

    # {(origin, event id): _Memory}: outside the instances, which a forced
    # reload replaces (see the module docstring).
    _memories = OrderedDict()
    _memoriesLock = threading.Lock()

    def __init__(self, url, tshTdp) -> None:
        super().__init__(url, tshTdp)
        self.name = "Hivee"
        self.target = HiveeUrl.Parse(url)
        # {view: (monotonic time, payload or None)}, and the reads asking
        # Hivee now ({view: _Flight}); the lock guards these two only.
        self._cache = {}
        self._flights = {}
        self._lock = threading.Lock()
        self._memory = self._MemoryOf(self.target)
        # The last bracket read that answered, as KnownIndex gives it: what
        # a scoreboard match's players' ids and missing seeds are looked up
        # in (SetData), with no request of its own. This provider's only,
        # so a tournament replaced (or loaded again by force) drops it with
        # the provider. Guarded by `_lock`.
        self._known = None
        # Set once this Hivee is found to have no bracket view (it answers
        # the scoreboard but not the bracket): the bracket is not asked for
        # again by this provider, and what is read of it is none -- the set
        # selection and the match list empty, as before the view.
        self._noBracket = False
        # The views whose failure was warned about, until one answers: a
        # bracket that keeps failing is warned about once.
        self._warned = set()

    @classmethod
    def _MemoryOf(cls, target):
        if target is None:
            return _Memory()
        key = (target.origin, target.eventId)
        with cls._memoriesLock:
            memory = cls._memories.get(key)
            if memory is None:
                memory = cls._memories[key] = _Memory()
                while len(cls._memories) > _EVENTS_KEPT:
                    cls._memories.popitem(last=False)
            else:
                cls._memories.move_to_end(key)
            return memory

    @classmethod
    def ForgetMemories(cls):
        """Drop what is remembered of every event's matches (tests)."""
        with cls._memoriesLock:
            cls._memories.clear()

    # ── the overlay ──────────────────────────────────────────────────────

    def _Overlay(self, view):
        """The overlay's payload for `view` (a dict), or None when it could
        not be read. Logged without the URL. Hivee is asked by one read at
        a time per view, with no lock held: a read that comes meanwhile
        waits for that read's answer."""
        if self.target is None:
            logger.error("Hivee: the tournament URL is not a Hivee overlay "
                         "URL")
            return None
        with self._lock:
            if view == BRACKET and self._noBracket:
                return None
            cached = self._cache.get(view)
            if cached is not None:
                at, payload = cached
                if view == BRACKET:
                    kept = self.BRACKET_CACHE_SECS
                elif payload is None:
                    kept = self.FAILURE_SECS
                else:
                    kept = self.CACHE_SECS
                if time.monotonic() - at < kept:
                    return payload
            flight = self._flights.get(view)
            leading = flight is None
            if leading:
                flight = self._flights[view] = _Flight()
        if not leading:
            # The leader's worst case: a first attempt that fails fast, the
            # retry wait, then a second attempt whose connect and read can
            # each take the whole timeout (a timeout is not retried, so a
            # slow first attempt is not followed by a second one).
            if not flight.done.wait(2 * self._request_timeout_secs
                                    + self.RETRY_WAIT_SECS + 2):
                logger.warning(f"Hivee: the overlay ({view}) read under way "
                               "did not answer in time")
                return None
            return flight.payload
        payload = None
        try:
            payload, status = self._Request(view)
            if payload is not None and view == SCOREBOARD:
                self._Remember(payload)
            if view == BRACKET:
                payload = self._BracketRead(payload, status)
            if payload is not None:
                self._warned.discard(view)
        finally:
            with self._lock:
                self._cache[view] = (time.monotonic(), payload)
                self._flights.pop(view, None)
            flight.payload = payload
            flight.done.set()
        return payload

    def _BracketRead(self, payload, status):
        """What a bracket read answered (`status`: the HTTP status, None
        with no answer): the payload, its players looked up from then on
        (`_known`); or None. A Hivee from before the bracket view -- an
        unknown view's status, or another view's payload, while the
        scoreboard reads -- is told once and not asked again
        (`_noBracket`); a failure otherwise is a failure."""
        if payload is not None and isinstance(payload.get("matches"), list):
            known = KnownIndex(payload)
            with self._lock:
                self._known = known
            return payload
        if payload is None and status not in self._NO_BRACKET_STATUSES:
            return None
        if self._Overlay(SCOREBOARD) is None:
            # Hivee itself cannot be read (or the token is wrong): not the
            # bracket view missing.
            return None
        with self._lock:
            first = not self._noBracket
            self._noBracket = True
        if first:
            logger.warning("Hivee: this Hivee has no bracket view; the set "
                           "selection and the match list stay empty")
        return None

    def _Warn(self, view, message):
        """A failed read's warning: a bracket that keeps failing is warned
        about once (debug until it answers again)."""
        if view == BRACKET:
            if view in self._warned:
                logger.debug(message)
                return
            self._warned.add(view)
        logger.warning(message)

    def _Request(self, view):
        """The overlay's payload for `view`, or None, and the last answer's
        HTTP status (None: no answer). A transient failure is asked again
        once after RETRY_WAIT_SECS, unless the app is stopping (the wait
        ends early when it starts to)."""
        payload, retryable, status = self._RequestOnce(view)
        if not retryable:
            return payload, status
        executor = TaskExecutor.instance
        if executor is not None:
            if executor.stopping.is_set():
                return None, status
            logger.info(f"Hivee: the overlay ({view}) retrying once")
            if executor.stopping.wait(self.RETRY_WAIT_SECS):
                return None, status
        else:
            logger.info(f"Hivee: the overlay ({view}) retrying once")
            threading.Event().wait(self.RETRY_WAIT_SECS)
        payload, _, status = self._RequestOnce(view)
        return payload, status

    def _RequestOnce(self, view):
        """One request: (the payload or None, whether a failure is worth
        asking again -- a connection error or a transient status only --,
        the HTTP status or None)."""
        executor = TaskExecutor.instance
        if executor is not None and executor.stopping.is_set():
            return None, False, None
        params = {"token": self.target.token, "view": view}
        if view == TOP8 and self.target.program:
            params["program"] = self.target.program
        try:
            response = requests.get(
                f"{self.target.origin}/api/events/{self.target.eventId}"
                "/overlay",
                params=params, timeout=self._request_timeout_secs)
        except Exception as e:
            # Not the exception's text: it carries the URL and its token.
            self._Warn(view, f"Hivee: the overlay ({view}) could not be "
                             f"read ({type(e).__name__})")
            # A timeout has already taken up to the whole timeout: not
            # asked again. Checked first: requests.ConnectTimeout is both a
            # Timeout and a ConnectionError.
            if isinstance(e, requests.Timeout):
                return None, False, None
            return None, isinstance(e, requests.ConnectionError), None
        status = response.status_code
        if status == 404:
            self._Warn(view, f"Hivee: the overlay ({view}) answered 404 -- "
                             "no such event, or the token is wrong or was "
                             "reissued")
            return None, False, status
        if status != 200:
            self._Warn(view, f"Hivee: the overlay ({view}) answered "
                             f"{status}")
            return None, status in self._RETRY_STATUSES, status
        try:
            payload = orjson.loads(response.content)
        except Exception as e:
            self._Warn(view, f"Hivee: the overlay ({view}) did not answer "
                             f"JSON ({type(e).__name__})")
            return None, False, status
        if not isinstance(payload, dict):
            self._Warn(view, f"Hivee: the overlay ({view}) did not answer "
                             "an object")
            return None, False, status
        return payload, False, status

    def _Remember(self, payload):
        """Each match of a scoreboard read as its last content."""
        with self._memory.lock:
            for match in self._Matches(payload):
                self._memory.Record(match.get("matchId"))["match"] = match

    @staticmethod
    def _Matches(payload):
        """The match on stream, then the ones queued, as they come."""
        matches = []
        current = payload.get("current")
        if isinstance(current, dict) and current.get("matchId"):
            matches.append(current)
        queue = payload.get("queue")
        if isinstance(queue, list):
            matches += [m for m in queue
                        if isinstance(m, dict) and m.get("matchId")]
        return matches

    def _StreamName(self, payload=None):
        """What the event's one stream is called on the station row: the
        event's title."""
        event = (payload or {}).get("event")
        title = event.get("title") if isinstance(event, dict) else None
        return title if isinstance(title, str) and title else "Hivee"

    @staticmethod
    def _Codename():
        """The codename the characters go under: the loaded game's when it
        is SSBU, else the first scanned SSBU game's, else "ssbu"."""
        catalog = GameAssetCatalog.instance
        if catalog is None:
            return SSBU_CODENAME
        snapshot = catalog.Current()
        if snapshot.codename and _IsSsbu(snapshot.game):
            return snapshot.codename
        return catalog.GameFromStartGGId(SSBU_STARTGG_ID) or SSBU_CODENAME

    @staticmethod
    def _Orient(record, match):
        """(player a, player b) of `match` on the sides it was first read
        with: a match whose names come back the other way round (Hivee's
        swap turned on or off since) is swapped back. A side first read
        with no name takes its name once it comes. The memory's lock is
        held."""
        a, b = _Player(match.get("playerA")), _Player(match.get("playerB"))
        names = (_Name(a), _Name(b))
        first = record.get("sides")
        if first is None:
            record["sides"] = names
            return a, b
        # A name known on one side that is now on the other.
        swapped = any(
            first[i] and first[i] == names[1 - i] and first[i] != names[i]
            for i in (0, 1))
        if swapped:
            a, b = b, a
            names = (names[1], names[0])
        record["sides"] = tuple(known or name
                                for known, name in zip(first, names))
        return a, b

    @staticmethod
    def _Handed(record, side, known=("", None)):
        """What a seat's player is handed out as -- their seed, X handle and
        avatar, and their id (PlayerId), the ones known since when the
        overlay no longer gives them -- and what changed since the last
        read: whether their characters did, and the fields filled in.
        `known`: the (id, seed) the bracket gives them (SetData), the seed
        for when the overlay gives none. The memory's lock is held."""
        name = _Name(side)
        codes = _Codes(side)
        seed = side.get("seed")
        given = {"seed": seed if seed is not None else known[1],
                 "twitter": side.get("xHandle") or "",
                 "avatar": side.get("avatarUrl") or "",
                 "id": known[0] or ""}
        if not name:
            # No one to remember it of.
            return given, bool(codes), {}
        players = record.setdefault("players", {})
        known = players.get(name)
        changed = bool(codes) if known is None else codes != known["codes"]
        if known is None:
            known = players[name] = {}
        known["codes"] = codes
        filled = {}
        for key, value in given.items():
            if value in (None, ""):
                continue
            if known.get(key) != value:
                filled[key] = value
                known[key] = value
        handed = {key: known.get(key, value) for key, value in given.items()}
        return handed, changed, filled

    # ── the tournament ───────────────────────────────────────────────────

    def GetTournamentData(self, progress_callback=None, cancel_event=None):
        payload = self._Overlay(SCOREBOARD)
        if payload is None:
            return {}
        event = payload.get("event") if isinstance(
            payload.get("event"), dict) else {}
        self.videogame = SSBU_STARTGG_ID
        return {
            "_videogame": SSBU_STARTGG_ID,
            "tournamentName": event.get("title") or "",
        }

    def GetIconURL(self, strict=False):
        """The organising group's icon (the overlay's event.logoUrl); None
        when it has none. A read that failed: None, or LookupError when
        `strict` (TournamentMediaService tells the two apart)."""
        payload = self._Overlay(SCOREBOARD)
        if payload is None:
            if strict:
                raise LookupError("Hivee: the overlay could not be read") \
                    from None
            return None
        event = payload.get("event")
        logo = event.get("logoUrl") if isinstance(event, dict) else None
        return logo if isinstance(logo, str) and logo else None

    def GetBannerURL(self, strict=False):
        # Hivee has no banner.
        return None

    def GetEntrants(self, cancel_event=None):
        """The event's participants as the name candidates, as start.gg's
        entrants are (StartGGDataProvider.GetEntrantsWorker): the tournament
        filter a tournament loaded before set is dropped at once (queued to
        the GUI thread, ahead of any later tournament's) -- the whole player
        DB is the candidates until the bracket is read, and stays them when
        it cannot be -- then a job reads the bracket (_EntrantsJob)."""
        if cancel_event is not None and cancel_event.is_set():
            return
        AutonaPlayerDB.ClearTournamentPlayers()
        executor = TaskExecutor.instance
        if executor is None:
            return
        executor.submit(self._EntrantsJob, cancel_event=cancel_event,
                        task_name="Hivee entrants")

    def _EntrantsJob(self, cancel_event=None):
        """The bracket's participants (Entrants) into the player DB -- no id
        and nothing the DB keeps of its own but the mains, merged as
        start.gg's are -- saved, made the name candidates, and handed to the
        stream title. Nothing once another tournament is loaded
        (`cancel_event`) or the app is stopping. A job of the task
        executor."""
        def stopped():
            executor = TaskExecutor.instance
            return (cancel_event is not None and cancel_event.is_set()) or (
                executor is not None and executor.stopping.is_set())

        if stopped():
            return
        payload = self._Overlay(BRACKET)
        if payload is None or stopped():
            return
        codename = self._Codename()
        players, top = Entrants(payload, codename)
        db = PlayerDB.instance
        if db is None:
            return
        tags = {PlayerDB.PlayerTag(player) for player in players}
        with db.lock:
            for player, tag in zip(players, map(PlayerDB.PlayerTag, players)):
                if not db.Contains(tag):
                    continue
                # The merge cannot take a stored string's mains apart.
                db.KeepStoredMains(tag)
                record = db.Get(tag)
                stored = PlayerDB.ParseMains(
                    record.get("mains") if isinstance(record, dict) else None)
                if stored.get(codename):
                    # The DB's own mains of the game stay: this event's
                    # characters only fill in a player with none.
                    player.pop("mains", None)
            db.AddPlayers(players, deferRefresh=True)
        db.SaveDB()
        AutonaPlayerDB.SetTournamentPlayers(tags, cancel_event=cancel_event)
        if StreamService.instance is not None:
            StreamService.instance.SetTopEntrants(top,
                                                  cancelled=cancel_event)
        db.NotifyChanged()
        logger.info(f"Hivee: {len(players)} entrants")

    # ── the stream follow ────────────────────────────────────────────────

    def GetStations(self, progress_callback=None, cancel_event=None,
                    strict=False):
        """The event's one stream, as a stream row (the station dialog's).
        A read that failed: [] (LookupError when `strict`)."""
        payload = self._Overlay(SCOREBOARD)
        if payload is None:
            if strict:
                raise LookupError("Hivee: the overlay could not be read") \
                    from None
            return []
        name = self._StreamName(payload)
        return [{"type": "stream", "id": None, "identifier": name,
                 "stream": name}]

    def GetStreamMatchId(self, streamName):
        """The match on stream -- else the first one queued -- as a set node
        ({"id"}), whatever `streamName` is: the event is one stream. None
        when there is none (or the overlay could not be read)."""
        payload = self._Overlay(SCOREBOARD)
        if payload is None:
            return None
        matches = self._Matches(payload)
        if not matches:
            return None
        return {"id": matches[0].get("matchId")}

    def GetStationMatchsId(self, stationId):
        # No stations: the event is one stream.
        return []

    def GetMatch(self, setId, progress_callback=None, cancel_event=None):
        """The set of match `setId` -- on stream or queued, else as it was
        last read (a match that ended has left both), else as the bracket
        has it (a match chosen in the set selection that was never queued)
        -- in StartGGDataProvider.GetMatch's shape; {} when the overlay
        could not be read or no read has the match."""
        payload = self._Overlay(SCOREBOARD)
        if payload is None:
            return {}
        wanted = str(setId).lower()
        for match in self._Matches(payload):
            if str(match.get("matchId")).lower() == wanted:
                return self.SetData(match)
        with self._memory.lock:
            record = self._memory.Find(setId)
            last = record.get("match") if record is not None else None
        if last is not None:
            logger.debug(f"Hivee: match {setId} has left the stream; its "
                         "last read answers")
            return self.SetData(last)
        bracket = self._Overlay(BRACKET)
        for match in BracketMatches(bracket):
            if str(match.get("matchId")).lower() == wanted:
                return self.SetData(match)
        logger.info(f"Hivee: match {setId} is neither on stream, queued nor "
                    "in the bracket")
        return {}

    def _KnownPlayer(self, match, side):
        """(PlayerId, seed) of a seat's player: a bracket match's own
        participant, else looked up in the last bracket read -- the same
        match's seat of that name, else the program's player of that name.
        ("", None) when none is known."""
        pid = _Pid(side)
        if pid is not None:
            return PlayerId(pid), _Seed(side)
        name = _Name(side)
        with self._lock:
            known = self._known
        if not name or known is None:
            return "", None
        same = known["matches"].get(str(match.get("matchId")).lower())
        for key in ("playerA", "playerB"):
            seat = (same or {}).get(key)
            if _Name(seat) == name and _Pid(seat) is not None:
                return PlayerId(_Pid(seat)), _Seed(seat)
        found = known["players"].get((match.get("programName") or "", name))
        if found is None:
            return "", None
        return PlayerId(found[0]), found[1]

    def SetData(self, match):
        """A Hivee match as a set (StartGGDataProvider.GetMatch's keys that
        the board reads), each player with what changed since the last read
        (see the module docstring)."""
        sides = (_Player(match.get("playerA")), _Player(match.get("playerB")))
        known = {_Name(side): self._KnownPlayer(match, side)
                 for side in sides if _Name(side)}
        with self._memory.lock:
            record = self._memory.Record(match.get("matchId"))
            a, b = self._Orient(record, match)
            handed = [self._Handed(record, side,
                                   known.get(_Name(side), ("", None)))
                      for side in (a, b)]
        return self._Set(match, a, b, handed, self._Codename())

    @staticmethod
    def _Set(match, a, b, handed, codename):
        """The set of `match` with player a and b handed out as `handed`
        (_Handed's (given, characters changed, filled in) each)."""
        label = match.get("roundLabel") or ""

        def entrant(side, read):
            given, changed, filled = read
            player = {
                "gamerTag": _Name(side),
                "prefix": "",
                "twitter": given["twitter"],
                "avatar": given["avatar"],
                "seed": given["seed"],
                # What an update writes (SetFollowService._PlayerUpdate).
                "selection_changed": changed,
            }
            if given.get("id"):
                # The board slot's id: the event's last sets of this
                # player (GetLastSets).
                player["id"] = given["id"]
            mains = Mains(side.get("characters"), codename)
            if mains:
                player["mains"] = mains
            if filled:
                player["filled_in"] = filled
            return player

        entrants = [[entrant(a, handed[0])], [entrant(b, handed[1])]]
        return {
            "id": match.get("matchId"),
            "team1score": a.get("score"),
            "team2score": b.get("score"),
            "round_name": RoundName(label),
            "round_name_en": RoundNameEn(label),
            "tournament_phase": match.get("programName") or "",
            "tournament_pool": PoolName(match),
            "bracket_type": BracketType(match),
            "p1_name": _Name(a),
            "p2_name": _Name(b),
            "p1_seed": handed[0][0]["seed"],
            "p2_seed": handed[1][0]["seed"],
            "stream": "",
            "station": match.get("stationName") or "",
            "isOnline": False,
            "isPools": match.get("poolNumber") is not None,
            "round": match.get("round"),
            "team1losers": bool(a.get("losers")),
            "team2losers": bool(b.get("losers")),
            "bestOf": None,
            "entrants": entrants,
            # An update writes characters only when a player's changed.
            "has_selection_data": handed[0][1] or handed[1][1],
        }

    def GetStreamQueue(self, streamName=None, progress_callback=None,
                       cancel_event=None):
        """The match on stream and the ones queued, as the stream queue
        (StartGGDataProvider.GetStreamQueue's shape) of STREAM_NAME; {}
        when the overlay could not be read."""
        payload = self._Overlay(SCOREBOARD)
        if payload is None:
            return {}
        queue = {}
        for index, match in enumerate(self._Matches(payload)):
            queue[str(index + 1)] = self._FutureSet(match)
        return {STREAM_NAME: queue}

    @staticmethod
    def _FutureSet(match):
        """A queued match as StartGGDataProvider.ProcessFutureSet's set."""
        teams = {}
        for index, key in enumerate(("playerA", "playerB")):
            side = _Player(match.get(key))
            name = _Name(side)
            teams[str(index + 1)] = {
                "teamName": "",
                "losers": bool(side.get("losers")),
                "seed": side.get("seed"),
                "player": {"1": {
                    "country": {},
                    "state": {},
                    "name": name,
                    "team": "",
                    "mergedName": name,
                    "real_name": "",
                    "online_avatar": side.get("avatarUrl") or "",
                    "twitter": side.get("xHandle") or "",
                }},
            }
        return {
            "id": match.get("matchId"),
            "match": RoundName(match.get("roundLabel") or ""),
            "phase": match.get("programName") or "",
            "pool": PoolName(match),
            "best_of": 0,
            "best_of_text": "",
            "state": None,
            "team": teams,
            "station": match.get("stationName") or "",
            "event": "",
            "isCurrentEvent": True,
        }

    # ── the Top 8 ────────────────────────────────────────────────────────

    def GetTop8(self):
        """The overlay's Top 8 as Top8Model.FromBracket answers one --
        (players, matches) -- or None when there is none to import (the
        overlay could not be read, or the program is not a double
        elimination Top 8)."""
        payload = self._Overlay(TOP8)
        if payload is None:
            return None
        data = payload.get("top8")
        if not isinstance(data, dict):
            logger.info("Hivee: the overlay has no Top 8")
            return None
        if data.get("status") != "ok":
            logger.info(f"Hivee: no Top 8 ({data.get('status')})")
            return None
        return Top8FromCards(data.get("cards"), self._Codename())

    # ── the bracket: phases, sets, the match list, the last sets ─────────

    def _Bracket(self, strict):
        """The bracket view's payload; an empty one when this Hivee has no
        bracket view (nothing to list: as before the view, not a failure);
        None when it could not be read (LookupError when `strict`)."""
        payload = self._Overlay(BRACKET)
        if payload is None and self._noBracket:
            return {"programs": [], "matches": []}
        if payload is None and strict:
            raise LookupError("Hivee: the bracket could not be read") \
                from None
        return payload

    def GetTournamentPhases(self, progress_callback=None, cancel_event=None,
                            strict=False):
        """The programs as phases, their pools as groups (Phases). A read
        that failed: [] (LookupError when `strict`)."""
        payload = self._Bracket(strict)
        if payload is None:
            return []
        return Phases(payload)

    def GetMatches(self, getFinished=False, phaseGroupIds=None,
                   progress_callback=None, cancel_event=None, strict=False,
                   failed_pages=None):
        """The bracket's matches of the groups `phaseGroupIds` (None:
        every one; a group the bracket does not have: none) as sets, the
        ones decided only when `getFinished`, the ones with neither seat
        filled never (start.gg's hideEmpty). A set is SetData's shape, read
        as it is -- nothing remembered of it (the set selection lists
        them; choosing one is GetMatch). One read, no pages. A read that
        failed: [] (LookupError when `strict`)."""
        payload = self._Bracket(strict)
        if payload is None:
            return []
        codename = self._Codename()
        sets = []
        for match in _GroupMatches(payload, phaseGroupIds):
            if match.get("state") == "completed" and not getFinished:
                continue
            a = _Player(match.get("playerA"))
            b = _Player(match.get("playerB"))
            if not a and not b:
                continue
            handed = [({"seed": _Seed(side), "twitter": "", "avatar": "",
                        "id": PlayerId(_Pid(side))}, False, {})
                      for side in (a, b)]
            sets.append(self._Set(match, a, b, handed, codename))
        if progress_callback is not None:
            progress_callback(1, 1)
        return sets

    def GetAnalysisPhaseGroup(self, id, progress_callback=None,
                              cancel_event=None, strict=False):
        """One group's matches as the match list reads a start.gg phase
        group (AnalysisGroup). A read that failed: that shape, empty
        (LookupError when `strict`)."""
        payload = self._Bracket(strict)
        if payload is None:
            return {"entrants": [], "sets": {}, "progressionsOut": []}
        return AnalysisGroup(payload, id)

    def GetLastSets(self, playerID=None, playerNumber=None, callback=None,
                    progress_callback=None, cancel_event=None):
        """The event's last sets of the player whose slot holds `playerID`
        (a PlayerId: a Hivee player loaded with a set), from the bracket's
        decided matches (LastSets). None -- with no request for an id that
        is no Hivee player's -- when the bracket could not be read, so the
        board's are emptied as for a start.gg player with none."""
        rows = []
        participant = ParticipantOf(playerID)
        if participant is not None:
            payload = self._Overlay(BRACKET)
            if payload is not None:
                rows = LastSets(payload, participant)
        if callback is not None:
            callback.emit({"playerNumber": playerNumber, "last_sets": rows})

    # ── what the overlay does not carry ──────────────────────────────────

    def GetTournamentPhaseGroup(self, id, progress_callback=None,
                                cancel_event=None):
        return {}

    def GetStandings(self, playerNumber, progress_callback=None,
                     cancel_event=None):
        return []


# ── the Top 8 ────────────────────────────────────────────────────────────

def _Card(cards, matchId):
    card = cards.get(matchId)
    return card if isinstance(card, dict) else None


def _Seats(card):
    """The card's two seats: {"name", "characters", ...} or None each."""
    players = (card or {}).get("players")
    if not isinstance(players, list) or len(players) != 2:
        return [None, None]
    return [p if isinstance(p, dict) and _Name(p) else None for p in players]


def _Loser(card):
    """The name of the card's loser, or None while it is undecided."""
    winner = (card or {}).get("winner")
    if winner not in (0, 1):
        return None
    seat = _Seats(card)[1 - winner]
    return _Name(seat) if seat else None


def _Holds(card, name):
    return name is not None and any(
        seat is not None and _Name(seat) == name for seat in _Seats(card))


def _Aligned(cards):
    """Hivee's eleven cards on Top8Model's matches. Hivee orders its losers
    quarter finals by the losers semi final's seats and feeds lr1a -> lqf1,
    lr1b -> lqf2; Top8Model's fixed cross sends WSF1's loser to lqf2 and
    WSF2's to lqf1. The overlay does not say where a WSF loser goes: it is
    found by name, once a WSF is decided (Hivee's order otherwise)."""
    aligned = {mid: _Card(cards, mid) for mid in top8.MATCH_IDS}
    wsf1, wsf2 = _Loser(aligned["wsf1"]), _Loser(aligned["wsf2"])
    lqf1, lqf2 = aligned["lqf1"], aligned["lqf2"]
    swap = _Holds(lqf1, wsf1) or _Holds(lqf2, wsf2)
    if not swap and not (_Holds(lqf2, wsf1) or _Holds(lqf1, wsf2)):
        logger.info("Hivee: Top 8 losers' routing not known yet, "
                    "taking Hivee's order")
    if swap:
        aligned["lqf1"], aligned["lqf2"] = lqf2, lqf1
        aligned["lr1a"], aligned["lr1b"] = aligned["lr1b"], aligned["lr1a"]
    return aligned


def _Score(card):
    """A decided card's score [a, b]: its own when it says who won, else
    (a DQ, no score entered) 1-0 to the winner."""
    winner = card.get("winner")
    scores = card.get("scores")
    if isinstance(scores, list) and len(scores) == 2 and all(
            isinstance(s, int) and not isinstance(s, bool) for s in scores) \
            and scores[winner] > scores[1 - winner]:
        return list(scores)
    return [1, 0] if winner == 0 else [0, 1]


def Top8FromCards(cards, codename):
    """Hivee's Top 8 cards ({slot id: card or None}) as
    Top8Model.FromBracket's (players, matches): the 8 starting seats as the
    players (1/2 = WSF1, 3/4 = WSF2, 5/6 = LR1A, 7/8 = LR1B; each with the
    characters of their latest set that has some), and every decided card's
    score oriented to Top8Model's slots. None when `cards` is not a
    mapping. A player is known by their name (the overlay has no ids)."""
    if not isinstance(cards, dict):
        logger.warning("Hivee: the Top 8 has no cards")
        return None
    aligned = _Aligned(cards)

    def mains(name):
        # The latest match first.
        for matchId in reversed(top8.MATCH_IDS):
            for seat in _Seats(aligned[matchId]):
                if seat is not None and _Name(seat) == name:
                    found = Mains(seat.get("characters"), codename)
                    if found:
                        return found
        return {}

    players = {}
    slotOf = {}
    ambiguous = set()
    for matchId, slots in top8.INITIAL_SLOTS.items():
        for seat, slot in zip(_Seats(aligned[matchId]), slots):
            name = _Name(seat) if seat else ""
            players[str(slot)] = {"name": name, "sponsor": "",
                                  "country_code": None,
                                  "mains": mains(name) if name else {}}
            if not name:
                continue
            if name in slotOf:
                ambiguous.add(name)
            slotOf[name] = slot
    for name in ambiguous:
        logger.warning("Hivee: two Top 8 players share a name; their sets "
                       "are not scored")
        slotOf.pop(name, None)

    matches = top8.Recompute(
        {mid: top8.DefaultMatch(mid) for mid in top8.MATCH_IDS})
    for matchId in top8.MATCH_IDS:
        card = aligned[matchId]
        if card is None or card.get("winner") not in (0, 1):
            continue
        score = _Score(card)
        ours = matches[matchId]["slots"]
        theirs = [slotOf.get(_Name(seat), top8.TBD) if seat else top8.TBD
                  for seat in _Seats(card)]
        if top8.TBD in ours or top8.TBD in theirs:
            logger.warning(f"Top8: participants unresolved for {matchId} "
                           f"(ours={ours}, hivee={theirs}), skipping its "
                           "score")
            continue
        if theirs == ours[::-1]:
            score = score[::-1]
        elif theirs != ours:
            logger.warning(f"Top8: participant mismatch for {matchId} "
                           f"(ours={ours}, hivee={theirs}), skipping its "
                           "score")
            continue
        matches[matchId]["score"] = score
        matches[matchId]["finished"] = True
        matches = top8.Recompute(matches)
    return players, matches
