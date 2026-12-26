from collections import Counter, deque
import functools
import queue
import re
import requests
import threading
import time
import traceback
from loguru import logger
from ..core.CountryCatalog import CountryCatalog
from ..core.DictHelper import deep_get
from ..Helpers.AutonaDirHelper import AutonaResolve
from ..core.GameAssetCatalog import GameAssetCatalog
from ..AutonaPlayerDB import AutonaPlayerDB
from ..core.PlayerDB import PlayerDB
from ..core.StatusService import StatusService
from ..core.StreamService import StreamService
from ..core.TaskExecutor import TaskExecutor
from .TournamentDataProvider import TournamentDataProvider
import orjson
from ..Helpers.AutonaLocaleHelper import AutonaLocaleHelper


class StartGGDataProvider(TournamentDataProvider):
    EntrantsQuery = None
    HistorySetsQuery = None
    LastSetsQuery = None
    RecentSetsQuery = None
    SetQuery = None
    SetsQuery = None
    StationsQuery = None
    StationSetsQuery = None
    StreamSetsQuery = None
    StreamQueueQuery = None
    TournamentDataQuery = None
    TournamentPhasesQuery = None
    TournamentPhaseGroupQuery = None
    AnalysisPhaseGroupQuery = None
    PhaseGroupSetsQuery = None
    TournamentStandingsQuery = None
    TournamentSlugQuery = None
    ArchiveSetsQuery = None
    _request_timeout_secs = 20.0
    _initialized = False

    @staticmethod
    def Initialize():
        """Read the GraphQL query files into the class attributes above.

        Used to run at import time; it is now called explicitly from
        src/bootstrap.py so that importing this module has no side effect.
        Idempotent: the query files ship with the program and never change
        at runtime.

        AutonaResolve() resolves against the cwd captured when
        Helpers/AutonaDirHelper was imported, not against the cwd at call
        time, so moving these reads later resolves to exactly the same
        paths as the old module tail did.
        """
        if StartGGDataProvider._initialized:
            return
        StartGGDataProvider._initialized = True

        queryDir = AutonaResolve('src/TournamentDataProvider')

        def readQueryFile(filename):
            with open(f"{queryDir}/StartGG{filename}Query.txt", "r") as f:
                return f.read()

        StartGGDataProvider.EntrantsQuery = readQueryFile("Entrants")
        StartGGDataProvider.HistorySetsQuery = readQueryFile(
            "PlayerTournamentHistory")
        StartGGDataProvider.LastSetsQuery = readQueryFile("PlayerLastSets")
        StartGGDataProvider.RecentSetsQuery = readQueryFile("RecentSets")
        StartGGDataProvider.SetQuery = readQueryFile("Set")
        StartGGDataProvider.SetsQuery = readQueryFile("Sets")
        StartGGDataProvider.StationsQuery = readQueryFile("Stations")
        StartGGDataProvider.StationSetsQuery = readQueryFile("StationSets")
        StartGGDataProvider.StreamQueueQuery = readQueryFile("StreamQueue")
        StartGGDataProvider.StreamSetsQuery = readQueryFile("StreamSets")
        StartGGDataProvider.TournamentDataQuery = readQueryFile(
            "TournamentData")
        StartGGDataProvider.TournamentPhasesQuery = readQueryFile(
            "TournamentPhases")
        StartGGDataProvider.TournamentPhaseGroupQuery = readQueryFile(
            "TournamentPhaseGroup")
        StartGGDataProvider.AnalysisPhaseGroupQuery = readQueryFile(
            "AnalysisPhaseGroup")
        StartGGDataProvider.PhaseGroupSetsQuery = readQueryFile(
            "PhaseGroupSets")
        StartGGDataProvider.TournamentStandingsQuery = readQueryFile(
            "TournamentStandings")
        StartGGDataProvider.TournamentSlugQuery = readQueryFile(
            "TournamentSlug")
        StartGGDataProvider.ArchiveSetsQuery = readQueryFile("ArchiveSets")

    def __init__(self, url, tshTdp) -> None:
        super().__init__(url, tshTdp)
        self.name = "StartGG"
        # In-memory cache of entrants sorted by initialSeedNum for the current
        # event, populated by GetEntrantsWorker. Each item: {"seed": int, "gamerTag": str}.
        self.top_entrants = []
        # Event headcount cached by GetTournamentData; anchors the TOP-N
        # round naming when a set's phase doesn't report numSeeds.
        self.numEntrants = 0
        # Player id -> initialSeedNum, filled by GetEntrantsWorker. Per
        # instance: a provider is made for each tournament loaded, and a
        # class-level dict carried the previous tournament's seeds over to
        # the next one's players (_parse_participant_new_api's fallback).
        self.player_seeds = {}
        # Phase group id (str) -> how far start.gg's raw losers `round`
        # runs ahead of the side's round count (LosersRoundOffset), learnt
        # from the sets seen or looked up (_GroupLosersOffset). Plain dict
        # reads and writes: atomic, and every writer stores the same truth.
        self._losersOffsets = {}

    # Queries the provided URL until a proper 200 status code has been provided back
    #
    # This should work fine in theory unless an API restriction is added
    def QueryRequests(self, url=None, type=None, headers=None, jsonParams=None,
                      params=None, cancel_event=None):
        return _QueryRequests(url, type, headers, jsonParams, params,
                              self._request_timeout_secs,
                              cancel_event=cancel_event)

    @staticmethod
    def _StopEvent():
        """The task executor's `stopping` event, set once the app shuts down
        (ADR-005 S3f-2); None when there is no executor (a provider built
        on its own, in a test)."""
        executor = TaskExecutor.instance
        return None if executor is None else executor.stopping

    # ── requests in parallel (ADR-005 S3f-3) ─────────────────────────────
    #
    # The requests one fetch makes in parallel -- a set's two APIs, the
    # pages of the set list and of the entrants, a head-to-head's ten pages
    # -- run on the task
    # executor's fan-out lane, and the fetch waits for them. The fetch is a
    # job (or runs on a thread of its own: a web request, a test), and a
    # job may wait on the fan-out lane: it always drains (TaskExecutor).
    # Until S3f-3 they were Workers queued on
    # the pool the job itself ran on and polled with Worker.wait_for_all;
    # with enough of those fetches running at once, every thread of the
    # pool was a fetch waiting for requests queued behind it. Once the
    # executor stops, the requests not started are cancelled (their answer
    # is the default) and the ones running stop between attempts
    # (QueryRequests).

    @staticmethod
    def _FanOut():
        """The task executor whose fan-out lane takes the requests one
        fetch makes in parallel. With none (bootstrap_core() has not run: a
        script, a test that made none) the fetch fails here, before it asks
        anything: read inside the fetch's own error handling, the missing
        executor came back as an empty answer (S3f-3 review)."""
        executor = TaskExecutor.instance
        if executor is None:
            raise RuntimeError(
                "StartGGDataProvider: no TaskExecutor.instance "
                "(bootstrap_core() has not run): the parallel requests have "
                "nowhere to run")
        return executor

    # How many of one set list's pages are requested at a time: a
    # browser-like burst the internal GQL endpoint sees from normal site
    # usage (the official API allows 80 req/min, which even a 10-page fetch
    # stays well under). Per list, and below the size of the fan-out lane,
    # so a long list neither bursts wider than it did before S3f-3 nor takes
    # the whole lane from the other fetches' requests.
    _SETS_FETCH_WORKERS = 4
    # The entrants' pages likewise. They come with a tournament's load, when
    # its set list may be on its way too: the two together leave a thread of
    # the lane to a set's load and the statistics.
    _ENTRANTS_FETCH_WORKERS = 3

    @staticmethod
    def _FetchPages(executor, pages, fetch, onPage, cancel_event, task_name,
                    deadline=None, workers=_SETS_FETCH_WORKERS):
        """Request `fetch(page)` for every page of `pages` on `executor`'s
        fan-out lane, at most `workers` at a time, and hand each answer to
        `onPage(page, answer)` on this thread as it lands (in the order
        they land; None for a request that raised or that the shutdown
        cancelled). Once `cancel_event` is set it returns at the next
        answer: nothing more is requested, and the requests in flight are
        abandoned (their answers dropped) rather than waited for -- one deep
        in its retry backoff would hold this thread for tens of seconds.
        With a `deadline` (a time.monotonic() value), no answer is waited
        for past it: it sets `cancel_event` (when there is one) and returns,
        the requests in flight abandoned the same way.

        A sliding window, not map_fanout over every page: the progress
        moves page by page and a cancel is seen at the next page, as with
        the per-call pool it replaces, and no fan-out thread waits for a
        slot. The answers are waited for through done callbacks, not
        concurrent.futures.as_completed, which a cancellation by the
        shutdown does not wake (see TaskExecutor)."""
        waiting = deque(pages)
        landed = queue.SimpleQueue()
        inFlight = 0
        while True:
            while waiting and inFlight < workers:
                page = waiting.popleft()
                future = executor.submit_fanout(
                    fetch, page, task_name=f"{task_name}[{page}]")
                future.add_done_callback(
                    lambda done, page=page: landed.put((page, done)))
                inFlight += 1
            if inFlight == 0:
                return
            if deadline is None:
                page, future = landed.get()
            else:
                try:
                    page, future = landed.get(
                        timeout=max(0.0, deadline - time.monotonic()))
                except queue.Empty:
                    if cancel_event is not None:
                        cancel_event.set()
                    return
            inFlight -= 1
            failed = future.cancelled() or future.exception() is not None
            onPage(page, None if failed else future.result())
            if cancel_event is not None and cancel_event.is_set():
                return

    def GetTournamentData(self, progress_callback=None, cancel_event=None):
        finalData = {}

        try:
            data = self.QueryRequests(
                "https://www.start.gg/api/-/gql",
                type=requests.post,
                jsonParams={
                    "operationName": "TournamentDataQuery",
                    "variables": {
                        "eventSlug": self.url.split("start.gg/")[1]
                    },
                    "query": StartGGDataProvider.TournamentDataQuery
                },
                # A replaced tournament's request stops retrying.
                cancel_event=cancel_event,
            )

            videogame = deep_get(data, "data.event.videogame.id", None)
            if videogame:
                self.videogame = videogame
                # Store videogame in return data so caller can emit
                # game_changed on the main thread (not from worker thread)
                finalData["_videogame"] = videogame

            finalData["tournamentName"] = deep_get(
                data, "data.event.tournament.name", "")
            finalData["eventName"] = deep_get(
                data, "data.event.name", "")
            finalData["numEntrants"] = deep_get(
                data, "data.event.numEntrants", 0)
            self.numEntrants = finalData["numEntrants"] or 0
            finalData["address"] = deep_get(
                data, "data.event.tournament.venueAddress", "")
            finalData["location"] = TournamentLocation(
                deep_get(data, "data.event", None))
            finalData["shortLink"] = deep_get(
                data, "data.event.tournament.shortSlug", "")
            finalData["startAt"] = deep_get(
                data, "data.event.tournament.startAt", "")
            finalData["endAt"] = deep_get(
                data, "data.event.tournament.endAt", "")
            finalData["eventStartAt"] = deep_get(
                data, "data.event.startAt", "")
            finalData["eventEndAt"] = deep_get(
                data, "data.event.endAt", "")
        except Exception:
            logger.error(traceback.format_exc())

        return finalData

    def GetIconURL(self, strict=False):
        """The tournament's icon (start.gg's "profile" image) URL; None when
        it has none. A lookup that failed (start.gg did not answer, or
        answered no event): None too, or LookupError when `strict` -- how
        the media fetch tells it from a tournament with no icon (ADR-005
        S4f)."""
        return self._TournamentImageURL(
            "TournamentIconQuery", "profile", strict)

    def GetBannerURL(self, strict=False):
        """The tournament's banner URL; None when it has none. A failed
        lookup: as GetIconURL."""
        return self._TournamentImageURL(
            "TournamentBannerQuery", "banner", strict)

    def _TournamentImageURL(self, operationName, imageType, strict):
        try:
            data = self.QueryRequests(
                "https://www.start.gg/api/-/gql",
                type=requests.post,
                jsonParams={
                    "operationName": operationName,
                    "variables": {
                        "eventSlug": self.url.split("start.gg/")[1]
                    },
                    "query": f'''
                        query {operationName}($eventSlug: String!) {{
                            event(slug: $eventSlug) {{
                                tournament{{
                                    images(type: "{imageType}") {{
                                        type
                                        url
                                    }}
                                }}
                            }}
                        }}
                    '''
                }
            )
            # QueryRequests answers {} once its retries are spent (or the
            # app is stopping); an unknown slug answers a null event.
            if not isinstance(deep_get(data, "data.event", None), dict):
                raise LookupError(
                    f"start.gg answered no event to {operationName}")
            images = deep_get(data, "data.event.tournament.images", None) or []
            return images[0]["url"] if len(images) > 0 else None
        except LookupError as error:
            if strict:
                raise
            logger.warning(str(error))
        except Exception:
            if strict:
                raise
            logger.error(traceback.format_exc())
        return None

    def GetTournamentPhases(self, progress_callback=None, cancel_event=None,
                            strict=False):
        """The event's phases, each with its phase groups. A request that
        failed (start.gg did not answer, answered no event, or answered
        something that could not be read): [] -- or, when `strict`, it
        raises (LookupError for no answer), how the match list tells it
        from an event with no phase (ADR-005 S4j review M1)."""
        phases = []

        try:
            data = self.QueryRequests(
                "https://www.start.gg/api/-/gql",
                type=requests.post,
                jsonParams={
                    "operationName": "TournamentPhasesQuery",
                    "variables": {
                        "eventSlug": self.url.split("start.gg/")[1]
                    },
                    "query": StartGGDataProvider.TournamentPhasesQuery
                },
                # A replaced tournament's request stops retrying.
                cancel_event=cancel_event,
            )
            # QueryRequests answers {} once its retries are spent (or the
            # app is stopping); an unknown slug answers a null event.
            if strict and not isinstance(
                    deep_get(data, "data.event", None), dict):
                raise LookupError(
                    "start.gg answered no event to TournamentPhasesQuery")

            logger.info(
                f"Phases loaded: {len(deep_get(data, 'data.event.phases', []) or [])} items")

            for phase in deep_get(data, "data.event.phases", []):
                phaseObj = {
                    "id": phase.get("id"),
                    "name": phase.get("name"),
                    "groups": []
                }

                for phaseGroup in deep_get(phase, "phaseGroups.nodes", []):
                    phaseObj["groups"].append({
                        "id": phaseGroup.get("id"),
                        "name": AutonaLocaleHelper.phaseNames.get("group").format(phaseGroup.get('displayIdentifier')),
                        "bracketType": phaseGroup.get("bracketType")
                    })

                phases.append(phaseObj)
        except Exception:
            if strict:
                raise
            logger.error(traceback.format_exc())

        return phases

    @staticmethod
    def _parse_sets_to_rounds(sets, round_name=None):
        """Group Start.gg sets by round key into the bracket's column structure.

        Shared by GetTournamentPhaseGroup and GetAnalysisPhaseGroup. The round
        key is the authoritative column assignment (positive = winners, negative
        = losers, max = grand final, max+1 = reset). Raw slot prereq info is
        preserved so the Bracket can wire winNext/loseNext without re-deriving
        topology. round_name (set node -> text) adds the fullRoundText field
        with what it answers: the match list's round name (RoundNameOf, the
        scoreboard's); the Top 8 import's Bracket needs none.
        """
        sets = sets or []

        # Preview IDs cannot be sorted normally. They follow the format
        # preview_2004442_1_5, where
        # preview_2004442_1_1 < preview_2004442_1_11 < preview_2004442_1_2
        isPreview = any("preview" in str(s.get("id")) for s in sets)

        if not isPreview:
            sets.sort(key=lambda s: (abs(int(s.get("round") or 0)), s.get("id")))
        else:
            sets.sort(key=lambda s: (abs(int(s.get("round") or 0)),
                      int(str(s.get("id")).split("_")[-1])))

        finalSets = {}
        for s in sets:
            try:
                round = int(s.get("round"))
            except (TypeError, ValueError):
                continue

            if str(round) not in finalSets:
                finalSets[str(round)] = []

            slots = []
            for slot in s.get("slots", []) or []:
                slots.append({
                    "prereqType": slot.get("prereqType"),
                    "prereqId": slot.get("prereqId"),
                    "prereqPlacement": slot.get("prereqPlacement"),
                    "seedNum": deep_get(slot, "seed.seedNum"),
                })

            entry = {
                "id": s.get("id"),
                "identifier": s.get("identifier"),
                "score": [s.get("entrant1Score"), s.get("entrant2Score")],
                "finished": s.get("state", 0) == 3,
                "slots": slots,
            }
            if round_name is not None:
                entry["fullRoundText"] = round_name(s)

            finalSets[str(round)].append(entry)

        return finalSets

    @staticmethod
    def _split_gf_reset(finalSets, progressionsOut):
        """Split a bundled grand-final + reset into separate rounds, in-place.

        Start.gg returns the grand final reset as an extra set at the highest
        round key when a phase group has no progressions out. Separate it so the
        UI can render GF and GF Reset as distinct columns.
        """
        if not progressionsOut:
            positiveRounds = [int(r) for r in finalSets.keys() if int(r) > 0]
            if positiveRounds:
                lastRound = max(positiveRounds)
                if len(finalSets[str(lastRound)]) > 1:
                    gfsReset = finalSets[str(lastRound)].pop()
                    finalSets[str(lastRound + 1)] = [gfsReset]

    # ── a phase group's sets, page by page ───────────────────────────────
    #
    # start.gg refuses a request whose list may return 5000 objects or more
    # ("Your query complexity is too high. A maximum of 5000 objects may be
    # returned by each request"), as an HTTP 200 with `errors` and no data:
    # the phase group queries asked for perPage 9999 and came back with no
    # sets at all, which read as a bracket with no matches. The sets are
    # asked for PHASE_GROUP_SETS_PER_PAGE at a time instead: the first page
    # with the group's query (its seeds and progressions), the others with
    # PhaseGroupSetsQuery. A double elimination group's sets, byes included,
    # are about 3.5 per entrant (95 for 28, 148 for 64), so one request
    # covers a group of up to ~140 entrants and a 512-entrant one takes 4.
    # Sequential: few pages, and the first says how many there are.
    PHASE_GROUP_SETS_PER_PAGE = 500
    # A page count past which the answer is taken as broken rather than
    # followed (a page that keeps answering a full page with no pageInfo).
    _PHASE_GROUP_PAGES_MAX = 40
    # The result's standings a request asks for (GetStandings): the sixteen
    # it always asked for at most in one, each with its entrant's sets.
    STANDINGS_PAGE = 16

    def _FetchPhaseGroup(self, id, operation, query, cancel_event=None):
        """Phase group `id` as `query` (`operation`) answers it, with every
        page of its sets in ``sets.nodes`` (a set that moved across a page
        boundary in a live bracket once). Raises LookupError when start.gg
        did not answer a page, answered no phase group or no sets (null), or
        refused it (`errors`): a missing page is a failure, never fewer
        matches."""
        perPage = StartGGDataProvider.PHASE_GROUP_SETS_PER_PAGE

        def ask(operationName, text, variables):
            answer = self.QueryRequests(
                "https://www.start.gg/api/-/gql",
                type=requests.post,
                jsonParams={
                    "operationName": operationName,
                    "variables": variables,
                    "query": text,
                },
                # A replaced tournament's request stops retrying.
                cancel_event=cancel_event,
            )
            return _PhaseGroupOf(answer, operationName, id)

        group = ask(operation, query, {"id": id, "perPage": perPage})
        pages = [group["sets"]["nodes"]]
        totalPages = deep_get(group, "sets.pageInfo.totalPages", None)
        while _MorePages(len(pages), totalPages, len(pages[-1]), perPage):
            more = ask("PhaseGroupSetsQuery",
                       StartGGDataProvider.PhaseGroupSetsQuery,
                       {"id": id, "page": len(pages) + 1,
                        "perPage": perPage})
            pages.append(more["sets"]["nodes"])
            if not isinstance(totalPages, int):
                totalPages = deep_get(more, "sets.pageInfo.totalPages", None)

        nodes = []
        seen = set()
        for page in pages:
            for node in page:
                if not isinstance(node, dict):
                    continue
                setId = node.get("id")
                if setId is not None:
                    if setId in seen:
                        continue
                    seen.add(setId)
                nodes.append(node)
        group["sets"] = {"nodes": nodes}
        # All of the group's sets: what they say is the answer, "no
        # numbered losers round" (None) included.
        self._RememberLosersOffset(id, StartGGDataProvider.LosersRoundOffset(
            nodes), complete=True)
        return group

    def GetTournamentPhaseGroup(self, id, progress_callback=None,
                                cancel_event=None, strict=False):
        """Phase group `id` for the Top 8 import: its entrants (by seed),
        sets (by round), progressions. A request that failed (no answer, no
        phase group, a page start.gg refused, an answer that could not be
        read): {} -- or, when `strict`, it raises (LookupError for no
        answer), how the Top 8 import tells it from a group it cannot make a
        Top 8 of."""
        finalData = {}
        status_token = StatusService.Push("startgg_bracket")

        try:
            group = self._FetchPhaseGroup(
                id, "TournamentPhaseGroupQuery",
                StartGGDataProvider.TournamentPhaseGroupQuery, cancel_event)

            seeds = deep_get(group, "seeds.nodes", []) or []
            seeds.sort(key=lambda s: s.get("seedNum") or 0)

            seedMap: list = deep_get(group, "seedMap.1")

            if seedMap:
                seedMap = [s if s != "bye" else -1 for s in seedMap]
                finalData["seedMap"] = seedMap

            # Seed the team list by seedNum, padding gaps with placeholders
            # so teams[seedNum-1] always matches that seed's data. Start.gg
            # can return non-contiguous seed numbers (e.g. in progression
            # pools where some seeds didn't qualify), and bracket sets
            # reference players by seedNum — a position-based list would
            # misalign slot.{N} data with the bracket's player IDs.
            teams = []
            for seed in seeds:
                seedNum = seed.get("seedNum")
                if seedNum is None:
                    continue
                while len(teams) < seedNum - 1:
                    teams.append({})

                team = {}
                participants = deep_get(seed, "entrant.participants")

                if participants is not None:
                    if len(participants) > 1:
                        team["name"] = deep_get(seed, "entrant.name")

                    team["players"] = []

                    for entrant in participants:
                        team["players"].append(StartGGDataProvider.ProcessEntrantData(
                            entrant, deep_get(seed, "entrant.paginatedSets.nodes")))

                teams.append(team)

            finalData["entrants"] = teams

            finalData["sets"] = StartGGDataProvider._parse_sets_to_rounds(
                deep_get(group, "sets.nodes", []))

            finalData["progressionsIn"] = []

            for s in seeds:
                originPhaseId = deep_get(
                    s, "progressionSource.originPhaseGroup.id")
                if originPhaseId:
                    finalData["progressionsIn"].append(originPhaseId)

            finalData["progressionsOut"] = deep_get(
                group, "progressionsOut")

            StartGGDataProvider._split_gf_reset(
                finalData["sets"], finalData["progressionsOut"])
        except LookupError as error:
            if strict:
                raise
            logger.error(f"GetTournamentPhaseGroup ({id}): {error}")
            finalData = {}
        except Exception:
            if strict:
                raise
            logger.error(traceback.format_exc())
            # Half a group is no group: the Top 8 would be made of it.
            finalData = {}
        finally:
            StatusService.Pop(status_token)

        return finalData

    def GetAnalysisPhaseGroup(self, id, progress_callback=None,
                              cancel_event=None, strict=False):
        """Lightweight variant of GetTournamentPhaseGroup for the match list
        (core.AnalysisService). Strips user/authorization/image/main-
        character fields to keep responses well under the 1 MB timeout risk
        and fetches only what the Bracket topology + seed-table need.

        Output shape is a subset of GetTournamentPhaseGroup's return value
        so Bracket() can consume it directly:
            {"entrants": [...], "sets": {...}, "progressionsOut": [...]}
        Each set's ``fullRoundText`` is the round's name on the board
        (RoundNameOf: the TOP-N notation of the set list), not start.gg's.

        A request that failed (no answer, no phase group, a page start.gg
        refused, an answer that could not be read): that shape, empty -- or,
        when `strict`, it raises (LookupError for no answer), how the match
        list tells a failed group from one with no sets (ADR-005 S4j review
        M1). The sets come page by page (_FetchPhaseGroup).
        """
        finalData = {"entrants": [], "sets": {}, "progressionsOut": []}

        try:
            group = self._FetchPhaseGroup(
                id, "AnalysisPhaseGroupQuery",
                StartGGDataProvider.AnalysisPhaseGroupQuery, cancel_event)

            seeds = deep_get(group, "seeds.nodes", []) or []
            seeds.sort(key=lambda s: s.get("seedNum") or 0)

            teams = []
            for seed in seeds:
                seedNum = seed.get("seedNum")
                if seedNum is None:
                    continue
                while len(teams) < seedNum - 1:
                    teams.append({})

                team = {}
                participants = deep_get(seed, "entrant.participants") or []

                if len(participants) > 1:
                    team["name"] = deep_get(seed, "entrant.name")

                team["players"] = []
                for p in participants:
                    player = (p or {}).get("player") or {}
                    team["players"].append({
                        "gamerTag": player.get("gamerTag"),
                    })

                teams.append(team)

            finalData["entrants"] = teams

            # The rounds named as the set list names them (RoundNameOf): the
            # sets carry no phase of their own here, the group's is theirs.
            # The group's losers offset is known (_FetchPhaseGroup read all
            # of its sets), so nothing more is asked. No name (a matchmaking
            # group's): start.gg's text, as before -- an empty one would make
            # Bracket.GetRoundName work out a name of its own.
            phaseGroup = {"id": id, "phase": group.get("phase") or {}}
            finalData["sets"] = StartGGDataProvider._parse_sets_to_rounds(
                deep_get(group, "sets.nodes", []) or [],
                round_name=lambda node: self.RoundNameOf(
                    {**node, "phaseGroup": phaseGroup})
                or node.get("fullRoundText"))
            finalData["progressionsOut"] = deep_get(
                group, "progressionsOut") or []

            StartGGDataProvider._split_gf_reset(
                finalData["sets"], finalData["progressionsOut"])
        except LookupError as error:
            if strict:
                raise
            logger.error(f"GetAnalysisPhaseGroup ({id}): {error}")
            finalData = {"entrants": [], "sets": {}, "progressionsOut": []}
        except Exception:
            if strict:
                raise
            logger.error(traceback.format_exc())
            finalData = {"entrants": [], "sets": {}, "progressionsOut": []}

        return finalData

    def GetMatch(self, setId, progress_callback=None, cancel_event=None):
        executor = self._FanOut()
        finalResult = None
        status_token = StatusService.Push("startgg_set")

        try:
            result = {}

            # Both APIs at once on the fan-out lane, `_request_timeout_secs`
            # each from when it starts (the lane's queue time is not
            # counted); a half that failed, ran past that or never started
            # (the cap) is {} (ADR-005 S3f-3). A half map_fanout gave up on
            # stops retrying once `abandon` is set, instead of holding a
            # fan-out thread through its whole backoff.
            abandon = threading.Event()
            try:
                old, new = executor.map_fanout(
                    [functools.partial(self._GetMatchTasks, setId=setId,
                                       progress_callback=None,
                                       cancel_event=abandon),
                     functools.partial(self._GetMatchNewApi, setId=setId,
                                       progress_callback=None,
                                       cancel_event=abandon)],
                    self._request_timeout_secs, task_name="start.gg set",
                    default={})
            finally:
                # map_fanout returns once every half is done or given up
                # on, so this stops only the abandoned ones.
                abandon.set()

            result.update({"new": new})
            result.update({"old": old})

            logger.debug(result)

            finalResult = {}
            finalResult.update(result["new"])
            finalResult.update(result["old"])

            if result.get("new", {}).get("isOnline") == False:  # noqa: E712 -- stored value may be 0/1 as well as a bool; == keeps the exact semantics
                finalResult["bestOf"] = None

            finalResult["entrants"] = result.get("new", {}).get("entrants", [])

            if result.get("old", {}).get("entrants", []) is not None:
                for t, team in enumerate(result.get("old", {}).get("entrants", [])):
                    for p, player in enumerate(team):
                        if player["mains"]:
                            try:
                                finalResult["entrants"][t][p]["mains"] = player["mains"]
                                finalResult["has_selection_data"] = True
                            except Exception:
                                logger.debug(traceback.format_exc())

            logger.debug(f"Final result: {finalResult}")

        except Exception:
            logger.error(traceback.format_exc())
        finally:
            StatusService.Pop(status_token)
        return finalResult

    def _GetMatchTasks(self, setId, progress_callback, cancel_event):
        if "preview" in str(setId):
            return self.ParseMatchDataOldApi({})

        try:
            data = self.QueryRequests(
                f'https://www.start.gg/api/-/gg_api./set/{setId};bustCache=true;expand=["setTask"];fetchMostRecentCached=true',
                type=requests.get,
                params={
                    "extensions": {"cacheControl": {"version": 1, "noCache": True}},
                    "cacheControl": {"version": 1, "noCache": True},
                    "Cache-Control": "no-cache",
                    "Pragma": "no-cache"
                },
                cancel_event=cancel_event
            )
            return self.ParseMatchDataOldApi(data)
        except Exception:
            logger.error(traceback.format_exc())
            return {}

    def _GetMatchNewApi(self, setId, progress_callback, cancel_event):
        try:
            data = self.QueryRequests(
                "https://www.start.gg/api/-/gql",
                type=requests.post,
                jsonParams={
                    "operationName": "SetQuery",
                    "variables": {
                        "id": setId
                    },
                    "query": StartGGDataProvider.SetQuery
                },
                cancel_event=cancel_event
            )
            # GraphQL errors arrive as 200 {"data": null, "errors": [...]}; a
            # deleted/unknown set gives {"set": null}. Neither is a crash.
            inner = data.get("data") if isinstance(data, dict) else None
            if data and not isinstance(inner, dict):
                logger.warning(f"start.gg answered no set to SetQuery ({setId})")
                return {}
            _set = inner.get("set", {}) if isinstance(inner, dict) else {}
            if _set is None:
                logger.warning(f"start.gg answered no set to SetQuery ({setId})")
                return {}
            logger.debug(_set)
            return self.ParseMatchDataNewApi(_set)
        except Exception:
            logger.error(traceback.format_exc())
            return {}

    def GetMatches(self, getFinished=False, phaseGroupIds=None, progress_callback=None, cancel_event=None,
                   strict=False, failed_pages=None):
        """The event's sets. A request that fails drops its page's sets, and
        with every page gone (or an error while reading) the answer is what
        it has -- an empty list -- like an event with no sets.

        `strict` (the set selection's fetch, ADR-005 S4v) tells them apart:
        the first page failing or an error raises, and `failed_pages(n)` says
        how many pages are missing from the answer -- those that still failed
        after their retry, and those of a first page that only answered on
        its retry: the other pages are not asked for then (below)."""
        executor = self._FanOut()
        status_token = StatusService.Push("startgg_sets")
        final_data = []
        try:
            logger.info(f"Get matches (getFinished={getFinished})")
            states = [1, 6, 2]

            if getFinished:
                states.append(3)

            # Limit the fetch to specific pools (phase groups) so large
            # events don't page through every set of the whole bracket.
            filters = {
                "state": states,
                "hideEmpty": True
            }
            if phaseGroupIds:
                filters["phaseGroupIds"] = phaseGroupIds

            def fetchPage(page):
                return self.QueryRequests(
                    "https://www.start.gg/api/-/gql",
                    type=requests.post,
                    jsonParams={
                        "operationName": "EventMatchListQuery",
                        "variables": {
                            "filters": filters,
                            "eventSlug": self.url.split("start.gg/")[1],
                            "page": page,
                            "perPage": 64
                        },
                        "query": StartGGDataProvider.SetsQuery
                    },
                    # A page still retrying when the fetch is cancelled
                    # stops at its next attempt: its answer is dropped.
                    cancel_event=cancel_event
                )

            def report(done, totalPages):
                if progress_callback:
                    progress_callback(done, totalPages)
                StatusService.Update(
                    status_token, "startgg_sets_page",
                    {"page": done, "pages": totalPages},
                    done=done, total=totalPages)

            logger.info("Fetching sets")

            # Page 1 synchronously to learn the page count. nodes None (as
            # opposed to []) marks a failed page — QueryRequests returns {}
            # once its own retries are exhausted.
            data = fetchPage(1)
            totalPages = deep_get(
                data, "data.event.sets.pageInfo.totalPages", 0)
            pageNodes = {1: deep_get(data, "data.event.sets.nodes", None)}
            report(1, totalPages)

            # Remaining pages concurrently, on the fan-out lane
            # (_FetchPages). Network only there; parsing stays on this
            # thread. On cancel, the requests in flight are abandoned.
            if totalPages > 1 and (cancel_event is None or not cancel_event.is_set()):
                done = 1

                def landed(page, answer):
                    nonlocal done
                    pageNodes[page] = deep_get(
                        answer, "data.event.sets.nodes", None)
                    done += 1
                    report(done, totalPages)

                self._FetchPages(executor, range(2, totalPages + 1),
                                 fetchPage, landed, cancel_event,
                                 "start.gg set list page")

            if cancel_event is not None and cancel_event.is_set():
                return final_data

            # One sequential retry round for failed pages: a transient
            # throttle during the burst would otherwise silently drop their
            # sets (the old sequential loop had the same blind spot).
            pagesKnown = totalPages
            for page in [p for p, nodes in pageNodes.items() if nodes is None]:
                retried = fetchPage(page)
                pageNodes[page] = deep_get(
                    retried, "data.event.sets.nodes", None)
                if page == 1:
                    # The first page answering only now says how many there
                    # are: too late for the fan-out above, so they are missing.
                    pagesKnown = deep_get(
                        retried, "data.event.sets.pageInfo.totalPages", 0) or 0
            if cancel_event is not None and cancel_event.is_set():
                # Cancelled during the retry round: a page it cut short is no
                # failure to report (the answer is dropped, as above).
                return final_data
            stillFailed = sorted(
                p for p, nodes in pageNodes.items() if nodes is None)
            if strict:
                if pageNodes.get(1) is None:
                    raise LookupError(
                        "start.gg answered no first page to EventMatchListQuery")
                missing = len(stillFailed) + max(
                    0, pagesKnown - len(pageNodes))
                if missing and failed_pages is not None:
                    failed_pages(missing)
            if stillFailed:
                logger.error(
                    f"GetMatches: pages {stillFailed} of {totalPages} failed;"
                    " their sets are missing from the list")
                StatusService.Update(
                    status_token, "startgg_sets_failed",
                    {"failed": len(stillFailed), "pages": totalPages})

            # The groups' losers offsets the list's numbered rounds tell,
            # before any named one is translated (RoundForTopName): no
            # lookup for a group whose numbered rounds are listed.
            self._LearnLosersOffsets(
                [node for page in pageNodes.values() for node in page or ()])

            # The groups whose offset the list did not tell: a few looked
            # up, cancellable with the list (_OffsetLookups).
            lookups = _OffsetLookups(cancel_event)

            # Assemble in page order. Live brackets can shift sets across
            # page boundaries mid-fetch, so dedupe by set id.
            seenIds = set()
            for page in sorted(pageNodes):
                for _set in (pageNodes[page] or []):
                    setId = _set.get("id")
                    if setId is not None:
                        if setId in seenIds:
                            continue
                        seenIds.add(setId)
                    final_data.append(
                        self.ParseMatchDataNewApi(_set, lookups))
            return final_data
        except Exception:
            if strict:
                raise
            logger.error(traceback.format_exc())
            return final_data
        finally:
            StatusService.Pop(status_token)

    def GetStations(self, progress_callback=None, cancel_event=None,
                    strict=False):
        """The event's stations and its streams. A request that failed: []
        -- or, when `strict`, it raises (LookupError for no answer), how the
        set selection tells it from an event with neither (ADR-005 S4v)."""
        try:
            logger.info("Get stations")

            final_data = []

            logger.info("Fetching stations")

            data = self.QueryRequests(
                "https://www.start.gg/api/-/gql",
                type=requests.post,
                jsonParams={
                    "operationName": "Stations",
                    "variables": {
                        "eventSlug": self.url.split("start.gg/")[1],
                    },
                    "query": StartGGDataProvider.StationsQuery
                },
                # A replaced tournament's request stops retrying.
                cancel_event=cancel_event,
            )
            # QueryRequests answers {} once its retries are spent (or the
            # app is stopping); an unknown slug answers a null event.
            if strict and not isinstance(
                    deep_get(data, "data.event", None), dict):
                raise LookupError("start.gg answered no event to Stations")

            stations = deep_get(data, "data.event.stations.nodes", [])
            queues = deep_get(data, "data.event.tournament.streamQueue", [])

            if stations is not None:
                for station in stations:
                    stream = ""

                    if queues is not None:
                        stream = next((deep_get(s, "stream.streamName", None) for s in queues if str(
                            deep_get(s, "stream.id", None)) == str(station.get("streamId"))), "")

                    final_data.append({
                        "id": station.get("id"),
                        "identifier": station.get("number"),
                        "type": "station",
                        "stream": stream
                    })

            if queues is not None:
                for queue in queues:
                    if queue.get("stream") is not None:
                        stream = queue.get("stream")
                        final_data.append({
                            "id": stream.get("id"),
                            "identifier": stream.get("streamName"),
                            "type": "stream"
                        })

            return (final_data)
        except Exception:
            if strict:
                raise
            logger.error(traceback.format_exc())
            return (final_data)

    # Descending "players still alive" ladder for numbered losers rounds:
    # the 2^n and 3*2^n series interleaved, one step per round, extended below
    # 8 so the deepest rounds land on the conventional names (6 -> LQF,
    # 4 -> LSF, 3 -> LF via TOP_NAME_REMAP). Values above 8 must stay in sync
    # with the match combo candidates (AutonaLocaleHelper.LOSERS_TOP_TOTALS
    # plus Losers TOP8; the sub-8 values surface as the named finals, which
    # are combo candidates already).
    LosersTopLadder = sorted(
        {2 ** n for n in range(2, 14)} | {3 * 2 ** n for n in range(0, 12)},
        reverse=True)

    # Alive-count values that correspond to the conventional round names.
    # The invariant "N = 1.5x the winners-side headcount" makes these
    # phase-independent: the true quarter-final always happens at 12 alive
    # (8W/4L) no matter how the event is split into phases, so a phase-local
    # "Winners Quarter-Final" from an earlier phase converts to its honest
    # TOP-N while the genuinely-final rounds round-trip back to their names.
    WINNERS_TOP_NAME_REMAP = {
        12: ("winners_quarter_final", "Winners Quarter-Final"),
        6: ("winners_semi_final", "Winners Semi-Final"),
        3: ("winners_final", "Winners Final"),
    }
    LOSERS_TOP_NAME_REMAP = {
        8: ("losers_top8", "Losers TOP8"),
        6: ("losers_quarter_final", "Losers Quarter-Final"),
        4: ("losers_semi_final", "Losers Semi-Final"),
        3: ("losers_final", "Losers Final"),
    }

    def RoundNumberToTopName(roundNumber, numEntrants, losers=False,
                             presplit=False):
        """Map a numbered double-elimination round to 'Winners TOP{N}' /
        'Losers TOP{N}', where N is the players still alive when the round
        starts, anchored at the real entrant count: with 300 entrants the
        winners side runs TOP300 -> TOP192 -> TOP96 -> ... and the losers
        side TOP300 -> TOP256 -> TOP192 -> ...

        presplit marks a later phase whose field enters already split between
        the winners and losers sides (a TOP64 phase seeds 32W/32L, a TOP96
        phase 32W/64L). There the leading losers rounds eliminate before the
        winners side ever plays, so winners round 1 skips the TOP{entrants}
        step and starts one rung down the 3*2^n ladder: TOP64 -> Winners
        TOP48, TOP96 -> Winners TOP48. The losers ladder is unaffected — its
        round 1 is the phase's first elimination either way.

        Alive counts that correspond to the true finals come back as the
        conventional names instead of TOP-N (see *_TOP_NAME_REMAP): Winners
        12/6/3 -> WQF/WSF/WF, Losers 8/6/4/3 -> TOP8/LQF/LSF/LF.

        Returns None when the notation can't be derived (unknown entrant
        count, non-numeric round, or the walk runs past the last rung)."""
        try:
            round_ = int(roundNumber)
            entrants = int(numEntrants or 0)
        except (TypeError, ValueError):
            return None
        if round_ <= 0 or entrants < 8:
            return None

        if losers:
            # Losers round 1 starts before anyone is out: its players carry a
            # single loss, so the whole field is still alive. Anchor the ladder
            # at the entrant count like the winners side rather than starting a
            # step in.
            ladder = [entrants] + [v for v in StartGGDataProvider.LosersTopLadder
                                   if v < entrants]
            if round_ > len(ladder):
                return None
            value = ladder[round_ - 1]
            remap = StartGGDataProvider.LOSERS_TOP_NAME_REMAP.get(value)
            # ladder[0] is the raw entrant count, not an alive-count rung on
            # the 1.5x-winners invariant — never remap it to a named round.
            if remap and round_ > 1:
                return AutonaLocaleHelper.matchNames.get(*remap)
            if value == 8:
                return AutonaLocaleHelper.matchNames.get(
                    "losers_top8", "Losers TOP8")
            return AutonaLocaleHelper.matchNames.get(
                "losers_top_n", "Losers TOP{0}").format(value)

        if round_ == 1 and not presplit:
            return AutonaLocaleHelper.matchNames.get(
                "winners_top_n", "Winners TOP{0}").format(entrants)
        # Largest 3*2^n strictly below the entrant count, halved once per
        # later round (presplit: winners round 1 already sits on the ladder).
        value = 3
        while value * 2 < entrants:
            value *= 2
        value >>= (round_ - 1) if presplit else (round_ - 2)
        if value < 3:
            return None
        remap = StartGGDataProvider.WINNERS_TOP_NAME_REMAP.get(value)
        if remap:
            return AutonaLocaleHelper.matchNames.get(*remap)
        return AutonaLocaleHelper.matchNames.get(
            "winners_top_n", "Winners TOP{0}").format(value)

    def TranslateRoundName(name: str, numEntrants: int = 0,
                           presplit: bool = False, roundNumber=None):
        """Translate a Start.gg fullRoundText. Pass the double-elimination
        bracket's headcount as numEntrants to render numbered rounds in the
        TOP-N notation (0 keeps the plain 'Winners Round {N}' fallback);
        presplit as in RoundNumberToTopName.

        roundNumber is the set's round counted from its side's first real
        round, as the numbered names count (negative = losers side): the
        set's ``round`` on the winners side, which start.gg starts at 1;
        on the losers side the ``round`` less its group's losers offset
        (start.gg starts the losers side with rounds of byes alone:
        LosersRoundOffset; RoundForTopName does the subtraction). None for
        a losers round whose offset is not known: the name is kept.
        Start.gg names the deepest rounds of EVERY phase bracket
        WQF/WSF/WF/LQF/..., so an early phase's "Winners Semi-Final" is only
        phase-local. With roundNumber those named rounds are pushed through
        the same alive-count conversion as numbered ones: phase-local finals
        become their honest TOP-N while the event's true finals land on the
        remap values and round-trip back to the conventional names. Grand
        Final (Reset) only exists in the last phase and stays named."""
        if name is None:
            return ""

        roundMapping = {
            "Grand Final Reset": "grand_final_reset",
            "Grand Final": "grand_final",
            "Winners Final": "winners_final",
            "Winners Semi-Final": "winners_semi_final",
            "Winners Quarter-Final": "winners_quarter_final",
            "Losers Final": "losers_final",
            "Losers Semi-Final": "losers_semi_final",
            "Losers Quarter-Final": "losers_quarter_final"
        }

        if name in roundMapping:
            if roundNumber and not name.startswith("Grand Final"):
                topName = StartGGDataProvider.RoundNumberToTopName(
                    abs(roundNumber), numEntrants,
                    losers=roundNumber < 0, presplit=presplit)
                if topName:
                    return topName
            return AutonaLocaleHelper.matchNames.get(roundMapping.get(name))

        try:
            roundNumber = name.rsplit(" ")[-1]

            if "Winners" in name:
                topName = StartGGDataProvider.RoundNumberToTopName(
                    roundNumber, numEntrants, presplit=presplit)
                if topName:
                    return topName
                return AutonaLocaleHelper.matchNames.get("winners_round").format(roundNumber)
            elif "Losers" in name:
                topName = StartGGDataProvider.RoundNumberToTopName(
                    roundNumber, numEntrants, losers=True)
                if topName:
                    return topName
                return AutonaLocaleHelper.matchNames.get("losers_round").format(roundNumber)
            elif name.startswith("Round "):
                return AutonaLocaleHelper.matchNames.get("round").format(roundNumber)
        except Exception:
            logger.error(traceback.format_exc())

        return name

    # ── the losers side's offset ─────────────────────────────────────────
    #
    # start.gg opens a double elimination's losers side with rounds of
    # byes alone and numbers its names from the first round that has a
    # real set: a 28-entrant bracket's losers `round`s run -1 .. -10, with
    # -1 and -2 byes only, "Losers Round 1" at -3 and the Losers
    # Quarter-Final at -8 -- its 6th real round, not its 8th. The numbered
    # rounds are converted by the number in their name; a named one has
    # only its `round`, so the offset (2 there; 3 in an 18-entrant pool,
    # whose -3 holds byes only as well) is taken off first. The winners
    # side starts at round 1 in every group (a pool, a pre-split phase
    # alike: its round 1 is what start.gg calls Winners Round 1, or a
    # Winners Semi-Final in a Top 8).
    LOSERS_NAMED_ROUNDS = ("Losers Quarter-Final", "Losers Semi-Final",
                           "Losers Final")
    _LOSERS_NUMBERED = re.compile(r"^Losers Round (\d+)$")

    @staticmethod
    def LosersRoundOffset(sets):
        """How far start.gg's losers ``round`` runs ahead of the side's real
        round count, read off `sets` (nodes with ``round`` and
        ``fullRoundText``): the largest ``-round - N`` of a "Losers Round
        N" -- the rounds of byes alone are named "Losers Round 1" too, and
        come before (a smaller value). None when no numbered losers round
        is among them."""
        offset = None
        for node in sets or ():
            if not isinstance(node, dict):
                continue
            named = StartGGDataProvider._LOSERS_NUMBERED.match(
                str(node.get("fullRoundText") or ""))
            try:
                raw = int(node.get("round"))
            except (TypeError, ValueError):
                continue
            if named is None or raw >= 0:
                continue
            candidate = -raw - int(named.group(1))
            if candidate >= 0 and (offset is None or candidate > offset):
                offset = candidate
        return offset

    def _RememberLosersOffset(self, groupId, offset, complete=False):
        """Remember group `groupId`'s `offset`. None from some of a group's
        sets (a set list's) says nothing; from all of them (`complete`) it
        is the answer -- the group has no numbered losers round -- and is
        remembered as such (a key holding None): it is not asked again."""
        if groupId is None:
            return
        key = str(groupId)
        if offset is None:
            if complete and key not in self._losersOffsets:
                self._losersOffsets[key] = None
            return
        known = self._losersOffsets.get(key)
        if known is None or offset > known:
            self._losersOffsets[key] = offset

    def _LearnLosersOffsets(self, sets):
        """The offsets `sets` (set nodes with ``phaseGroup.id``) say, group
        by group: the numbered rounds of a set list, a stream queue."""
        byGroup = {}
        for node in sets or ():
            groupId = deep_get(node, "phaseGroup.id") \
                if isinstance(node, dict) else None
            if groupId is not None:
                byGroup.setdefault(str(groupId), []).append(node)
        for groupId, nodes in byGroup.items():
            self._RememberLosersOffset(
                groupId, StartGGDataProvider.LosersRoundOffset(nodes))

    def _GroupLosersOffset(self, groupId, lookups=None):
        """Group `groupId`'s losers offset: remembered (None remembered: the
        group has no numbered losers round), else -- only with `lookups`
        (an _OffsetLookups the set list hands in) that still has one to
        spend -- read off its sets (PhaseGroupSetsQuery, page by page;
        usually one request) and remembered. None when it is not known: no
        id, no lookup allowed, a failed request (not remembered: a later
        set list asks again), no numbered losers round."""
        if groupId is None:
            return None
        key = str(groupId)
        if key in self._losersOffsets:
            return self._losersOffsets[key]
        if lookups is None or not lookups.Take():
            return None
        try:
            group = self._FetchPhaseGroup(
                groupId, "PhaseGroupSetsQuery",
                StartGGDataProvider.PhaseGroupSetsQuery,
                cancel_event=lookups.cancel_event)
        except LookupError as error:
            logger.warning(f"The losers offset of phase group {groupId} is "
                           f"unknown: {error}")
            return None
        except Exception:
            logger.error(traceback.format_exc())
            return None
        offset = StartGGDataProvider.LosersRoundOffset(
            deep_get(group, "sets.nodes", []))
        if offset is None:
            logger.info(f"Phase group {groupId} has no numbered losers "
                        "round: its named ones keep their names")
        return offset

    def RoundForTopName(self, _set, topAnchor, lookups=None):
        """The ``roundNumber`` TranslateRoundName takes for set node `_set`:
        its ``round``, less its group's losers offset when it is a named
        losers round, and only for a bracket the TOP-N notation applies to
        (`topAnchor` 8 or more). The offset is the one remembered; it is
        looked up only with `lookups` (the set list's: _GroupLosersOffset).
        None when that offset is not known, or the ``round`` is not a
        number: the name is kept."""
        try:
            raw = int(_set.get("round"))
        except (TypeError, ValueError):
            return None
        if raw >= 0 or _set.get("fullRoundText") \
                not in StartGGDataProvider.LOSERS_NAMED_ROUNDS:
            return raw
        if not topAnchor or topAnchor < 8:
            return None
        offset = self._GroupLosersOffset(deep_get(_set, "phaseGroup.id"),
                                         lookups)
        if offset is None or -raw - offset <= 0:
            return None
        return raw + offset

    def RoundNameOf(self, _set, lookups=None):
        """The board's round name for set node `_set` of the loaded event
        (``fullRoundText``, ``round``, ``phaseGroup.id`` and
        ``phaseGroup.phase.{bracketType, numSeeds}``): the set list's, the
        set load's, the match list's and the last sets' one rule. `lookups`:
        RoundForTopName's (the set list's; a set's own fetch -- the load,
        the follow's polling -- passes none and asks nothing more)."""
        bracket_type = deep_get(_set, "phaseGroup.phase.bracketType", "")
        if bracket_type == "MATCHMAKING":
            return ""

        # TOP-N anchor: the headcount of this set's own phase when the query
        # provides it (correct after pools), else the whole event. Only
        # meaningful for double elimination. A phase smaller than the event
        # is a later (progression) phase whose field enters pre-split between
        # the winners and losers sides.
        topAnchor = 0
        presplit = False
        if bracket_type == "DOUBLE_ELIMINATION":
            phaseSeeds = deep_get(_set, "phaseGroup.phase.numSeeds") or 0
            topAnchor = phaseSeeds or self.numEntrants
            presplit = 0 < phaseSeeds < self.numEntrants

        return StartGGDataProvider.TranslateRoundName(
            _set.get("fullRoundText"), topAnchor, presplit=presplit,
            roundNumber=self.RoundForTopName(_set, topAnchor, lookups))

    def _build_set_metadata(self, _set, p1, p2, lookups=None):
        """Extract set-level metadata from a new API response. `lookups`:
        RoundForTopName's (the set list's; a set's own fetch -- the load,
        the follow's polling -- passes none and asks nothing more)."""
        phase_name = deep_get(_set, "phaseGroup.phase.name")
        bracket_type = deep_get(_set, "phaseGroup.phase.bracketType", "")
        round_name = self.RoundNameOf(_set, lookups)

        # Pool (phase group) name is kept SEPARATE from the phase name:
        # `tournament_phase` is the phase only and `tournament_pool` the
        # localized group name ("" when the phase has a single group).
        # Consumers that want the legacy combined text join them for display.
        isPools = deep_get(_set, "phaseGroup.phase.groupCount", 0) > 1
        pool_name = ""
        if isPools:
            pool_name = AutonaLocaleHelper.phaseNames.get(
                "group").format(deep_get(_set, "phaseGroup.displayIdentifier"))

        return {
            "id": _set.get("id"),
            "team1score": _set.get("entrant1Score", 0),
            "team2score": _set.get("entrant2Score", 0),
            "round_name": round_name,
            "round_name_en": _set.get("fullRoundText") or "",
            "tournament_phase": phase_name,
            "tournament_pool": pool_name,
            "bracket_type": bracket_type,
            "p1_name": p1.get("entrant", {}).get("name", "") if p1 and p1.get("entrant") is not None else "",
            "p2_name": p2.get("entrant", {}).get("name", "") if p2 and p2.get("entrant") is not None else "",
            "p1_seed": p1.get("entrant", {}).get("initialSeedNum", None) if p1 and p1.get("entrant") else None,
            "p2_seed": p2.get("entrant", {}).get("initialSeedNum", None) if p2 and p2.get("entrant") else None,
            "stream": deep_get(_set, "stream.streamName") or "",
            "station": _set.get("station", {}).get("number", "") if _set.get("station", {}) is not None else "",
            "isOnline": deep_get(_set, "event.isOnline"),
            "isPools": isPools,
            "round": _set.get("round")
        }

    def _parse_participant_new_api(self, entrant, teamIndex, setData, snap):
        """Parse a single participant from a new API entrant dict.

        `snap` is the game asset snapshot the whole set resolves against
        (ParseMatchDataNewApi takes it once)."""
        player = entrant.get("player")
        user = entrant.get("user")

        playerData = {}

        if player:
            playerData["prefix"] = player.get("prefix")
            playerData["gamerTag"] = player.get("gamerTag")
            playerData["name"] = player.get("name")

            # Main character
            playerSelections = Counter()

            sets = deep_get(player, "sets.nodes", [])
            playerId = player.get("id")
            if len(sets) > 0:
                games = sets[0].get("games", [])
                if games and len(games) > 0:
                    for game in games:
                        selections = game.get("selections", [])
                        if selections:
                            for selection in selections:
                                participants = selection.get(
                                    "entrant", {}).get("participants", [])
                                if len(participants) > 0:
                                    participantId = participants[0].get(
                                        "player", {}).get("id", None)
                                    if participantId and participantId == playerId:
                                        playerSelections[selection.get(
                                            "selectionValue")] += 1

            main = playerSelections.most_common(1)

            if len(main) > 0:
                playerData["startggMain"] = main[0][0]

        if user:
            if user.get("authorizations"):
                if len(user.get("authorizations", [])) > 0:
                    playerData["twitter"] = user.get("authorizations", [])[
                        0].get("externalUsername")

            if user.get("images") and len(user.get("images")) > 0:
                playerData["avatar"] = user.get("images")[
                    0].get("url")

            if user.get("id"):
                playerData["id"] = [
                    player.get("id"),
                    user.get("id")
                ]

            if user.get("location"):
                # Country to country code
                if user.get("location").get("country"):
                    countryCode = CountryCatalog.instance.CountryCodeFromEnName(
                        user.get("location").get("country"))
                    if countryCode is not None:
                        playerData["country_code"] = countryCode

                # State. The city fallback is back, now that it costs an
                # O(1) lookup in the pre-computed table
                # (assets/city_to_state.json, lazily loaded once) instead of
                # a linear scan over the country's state/city tables per
                # entrant. It matters because the typical Japanese user has
                # state null and the region in city ("Tokyo", "Shibuya-ku").
                # The direct field goes through the same table so that a
                # name ("Tokyo") is normalized to the iso2 the state combo
                # boxes match on.
                state_raw = user.get("location").get("state")
                city_raw = user.get("location").get("city")
                country = playerData.get("country_code")
                if state_raw:
                    # A state Start.gg does know still goes through the table,
                    # so a name ("Tokyo") becomes the iso2 the state combo
                    # matches on. When it resolves to nothing -- a region this
                    # dataset has no entry for -- the city gets a turn before
                    # the raw string is published as a last resort.
                    resolved = CountryCatalog.instance.FindState(
                        country, state_raw) or (
                        CountryCatalog.instance.FindState(country, city_raw)
                        if city_raw else None)
                    playerData["state_code"] = resolved or state_raw
                elif city_raw and country:
                    resolved = CountryCatalog.instance.FindState(country, city_raw)
                    if resolved:
                        playerData["state_code"] = resolved
                if city_raw:
                    playerData["city"] = city_raw

            if playerData.get("startggMain"):
                main = GameAssetCatalog.instance.CharacterFromStartGGId(
                    playerData.get("startggMain"), snap)
                if main:
                    playerData["mains"] = main[0]

        if "id" not in playerData:
            playerData["id"] = [
                player.get("id"),
                0
            ]
        if playerData.get("id") and len(playerData.get("id")) > 0:
            if playerData["id"][0] is not None:
                playerData["seed"] = self.player_seeds.get(
                    playerData["id"][0])

        if setData.get(f"p{teamIndex+1}_seed"):
            playerData["seed"] = setData.get(f"p{teamIndex+1}_seed")

        return playerData

    def ParseMatchDataNewApi(self, _set, lookups=None):
        try:
            slots = deep_get(_set, "slots", [])
            p1 = slots[0] if len(slots) > 0 else {}
            p2 = slots[1] if len(slots) > 1 else {}

            setData = self._build_set_metadata(_set, p1, p2, lookups)

            # One game asset snapshot for every lookup of this set: a game
            # load landing mid-parse must not mix two games (ADR-005 S1b).
            snap = GameAssetCatalog.instance.Current()

            players = [[], []]

            entrants = [
                p1.get(
                    "entrant", {}).get("participants", []) if p1.get(
                    "entrant", {}) is not None else [],
                p2.get(
                    "entrant", {}).get("participants", []) if p2.get(
                    "entrant", {}) is not None else [],
            ]

            for i, team in enumerate(entrants):
                for j, entrant in enumerate(team):
                    playerData = self._parse_participant_new_api(
                        entrant, i, setData, snap)
                    players[i].append(playerData)

            setData["entrants"] = players

            return setData
        except Exception:
            logger.error(traceback.format_exc())
            return {}

    @staticmethod
    def _extract_char_selections(tasks, entrant1Id, entrant2Id):
        """Extract character selections from set tasks (old API format).

        Returns selectedChars as [[p1_chars], [p2_chars]].
        """
        selectedCharMap = {}

        for task in reversed(tasks):
            if task.get("action") in ["setup_character", "setup_strike", "setup_ban"]:
                selectedCharMap = task.get(
                    "metadata", {}).get("charSelections", {})
                if len(selectedCharMap) > 0:
                    break
            elif task.get("action") in ["report"]:
                allSelections = task.get("metadata", {}).get(
                    "report", {}).get("selections", [])

                if isinstance(allSelections, list):
                    for selection in allSelections:
                        if selection.get("selectionType") == "character":
                            selectedCharMap[str(selection.get("entrantId"))] = [
                                selection.get("selectionValue")]
                    if len(selectedCharMap) > 0:
                        break

        logger.debug(f"selectedCharMap: {selectedCharMap}")
        selectedChars = [[], []]

        for char in selectedCharMap.items():
            if str(char[0]) == entrant1Id:
                selectedChars[0] = char[1]
            if str(char[0]) == entrant2Id:
                selectedChars[1] = char[1]

        return selectedChars

    @staticmethod
    def _find_latest_winner(tasks):
        """Find the latest winner ID from set tasks (old API format)."""
        for task in reversed(tasks):
            if len(task.get("metadata", [])) == 0:
                continue
            if task.get("active"):
                continue
            if task.get("metadata", {}).get("report", {}).get("winnerId", None) is not None:
                return int(task.get("metadata", {}).get(
                    "report", {}).get("winnerId"))
        return None

    @staticmethod
    def _parse_stage_strike(tasks, entrant1Id, entrant2Id, latestWinner, scores, snap):
        """Parse stage strike state from set tasks (old API format).

        Thin orchestrator: compute the last-winner slot, reverse-scan the tasks
        for raw strike state, then resolve IDs and build the result dicts.
        Every stage id resolves against `snap`, the set's one game asset
        snapshot (ParseMatchDataOldApi takes it).

        Returns (stageStrikeState, rulesetState, strikedBy, currPlayer, lastWinnerSlot).
        """
        lastWinnerSlot = None
        if latestWinner:
            if str(latestWinner) == entrant1Id:
                lastWinnerSlot = 0
            if str(latestWinner) == entrant2Id:
                lastWinnerSlot = 1

        (allStages, strikedStages, selectedStage, stageWins, dsr, mdsr,
         strikedBy, currPlayer) = StartGGDataProvider._scan_stage_strike_tasks(
            tasks, entrant1Id, entrant2Id, latestWinner, snap)

        stageStrikeState, rulesetState, strikedBy, currPlayer = \
            StartGGDataProvider._build_stage_strike_dicts(
                allStages, strikedStages, selectedStage, stageWins, dsr, mdsr,
                strikedBy, currPlayer, lastWinnerSlot, scores, snap)

        return stageStrikeState, rulesetState, strikedBy, currPlayer, lastWinnerSlot

    @staticmethod
    def _scan_stage_strike_tasks(tasks, entrant1Id, entrant2Id, latestWinner, snap):
        """Reverse-scan set tasks to extract raw stage-strike state.

        Returns (allStages, strikedStages, selectedStage, stageWins, dsr, mdsr,
        strikedBy, currPlayer).
        """
        catalog = GameAssetCatalog.instance
        allStages = None
        strikedStages = None
        strikedBy = [[], []]
        selectedStage = None
        currPlayer = 0
        dsr = False
        mdsr = False
        stageWins = [[], []]

        for task in reversed(tasks):
            if task.get("action") in ["setup_strike", "setup_stage", "setup_character", "setup_ban", "report"]:
                if len(task.get("metadata", [])) == 0:
                    continue

                base = task.get("metadata", {})

                if task.get("action") == "report":
                    base = base.get("report", {})

                if base.get("strikeStages", None) is not None:
                    allStages = base.get("strikeStages")
                elif base.get("banStages", None) is not None:
                    allStages = base.get("banStages")

                if base.get("strikeList", None) is not None:
                    strikedStages = base.get("strikeList")
                elif base.get("banList", None) is not None:
                    strikedStages = base.get("banList")

                if base.get("stageSelection", None) is not None:
                    selectedStage = base.get("stageSelection")
                elif base.get("stageId", None) is not None:
                    selectedStage = base.get("stageId")

                # Stages previously won in
                if base.get("stageWins"):
                    stageWins = [[], []]
                    for entrantId, stageCodes in base.get("stageWins").items():
                        stages = []

                        for stageCode in stageCodes:
                            # A stage the loaded game does not know costs
                            # only itself: subscripting the None raised
                            # TypeError out of the whole legacy parse, which
                            # the caller turns into {} (the LIVE-BUG-3 shape).
                            stage = catalog.StageFromStartGGId(
                                int(stageCode), snap)
                            if stage is None:
                                logger.warning(
                                    f"No loaded stage matches start.gg id"
                                    f" {stageCode}; skipping its stage win")
                                continue
                            stages.append(stage[1].get("codename"))

                        if str(entrantId) == entrant1Id:
                            stageWins[0] = stages
                        if str(entrantId) == entrant2Id:
                            stageWins[1] = stages

                if base.get("useMDSR"):
                    mdsr = True
                if base.get("useDSR"):
                    dsr = True

                if base.get("strikeList"):
                    for stage_code, entrant in base.get("strikeList").items():
                        stage = catalog.StageFromStartGGId(
                            int(stage_code), snap)

                        if stage:
                            codename = stage[1].get("codename")

                            if str(entrant) == entrant1Id:
                                strikedBy[0].append(codename)
                            if str(entrant) == entrant2Id:
                                strikedBy[1].append(codename)
                else:
                    banPlayer = 0

                    if str(latestWinner) == entrant1Id:
                        banPlayer = 0
                    if str(latestWinner) == entrant2Id:
                        banPlayer = 1

                    if base.get("banList", None) is not None:
                        for stage_code in base.get("banList"):
                            if stage_code is None:
                                continue
                            stage = catalog.StageFromStartGGId(
                                int(stage_code), snap)
                            if stage:
                                codename = stage[1].get("codename")
                                strikedBy[banPlayer].append(codename)

                if latestWinner:
                    lastLoserSlot = 0

                    if str(latestWinner) == entrant1Id:
                        lastLoserSlot = 1
                    if str(latestWinner) == entrant2Id:
                        lastLoserSlot = 0

                    currPlayer = lastLoserSlot
                elif base.get("turn"):
                    for entrant, value in base.get("turn").items():
                        if str(entrant) == entrant1Id and value == True:  # noqa: E712 -- stored value may be 0/1 as well as a bool; == keeps the exact semantics
                            currPlayer = 1
                        if str(entrant) == entrant2Id and value == True:  # noqa: E712 -- stored value may be 0/1 as well as a bool; == keeps the exact semantics
                            currPlayer = 0

                if allStages is None and strikedStages is None and selectedStage is None:
                    continue

                if allStages is None:
                    continue

                break

        return allStages, strikedStages, selectedStage, stageWins, dsr, mdsr, strikedBy, currPlayer

    @staticmethod
    def _build_stage_strike_dicts(allStages, strikedStages, selectedStage, stageWins, dsr, mdsr, strikedBy, currPlayer, lastWinnerSlot, scores, snap):
        """Resolve stage IDs to codenames and build the stage-strike and ruleset
        dicts. On any resolution error, reset the strike state to empty.

        Returns (stageStrikeState, rulesetState, strikedBy, currPlayer).
        """
        catalog = GameAssetCatalog.instance
        try:
            allStagesFinal = []
            for st in allStages:
                stage = catalog.StageFromStartGGId(st, snap)
                if stage:
                    allStagesFinal.append(stage[1])

            striked = []
            if strikedStages is not None:
                for stage in strikedStages:
                    stage = catalog.StageFromStartGGId(stage, snap)
                    if stage:
                        striked.append(stage[1].get("codename"))

            selected = ""
            if selectedStage is not None:
                selectedStage = catalog.StageFromStartGGId(
                    int(selectedStage), snap)
                if selectedStage:
                    selected = selectedStage[1].get("codename")

            stageStrikeState = {
                "strikedBy": strikedBy,
                "strikedStages": [striked],
                "stagesWon": stageWins,
                "selectedStage": selected,
                "currPlayer": currPlayer,
                "lastWinner": lastWinnerSlot,
                "currGame": scores[0] + scores[1]
            }

            rulesetState = {
                "neutralStages": allStagesFinal,
                "useDSR": dsr,
                "useMDSR": mdsr,
            }
        except Exception:
            logger.info("No Stage Strike Info Found")
            strikedBy = [[], []]
            currPlayer = 0
            stageStrikeState = {}
            rulesetState = {}

        return stageStrikeState, rulesetState, strikedBy, currPlayer

    @staticmethod
    def _build_entrants_old_api(selectedChars, sets, snap):
        """Build entrant character data from old API char selections.

        Every character id resolves against `snap` (see _parse_stage_strike).
        """
        entrants = [[], []]

        def mainFor(char):
            """["<character key>", skin] for a start.gg character id, or None.

            CharacterFromStartGGId returns None for every id the installed
            game assets do not know -- no asset pack installed, a modded
            roster, a character start.gg added since. Subscripting that None
            raised TypeError out of the whole legacy half, and the caller
            swallows it into an empty dict: one unrecognised character cost
            the set its bestOf, stage_strike, losers flags and currPlayer too.
            """
            character = GameAssetCatalog.instance.CharacterFromStartGGId(
                char, snap)
            if character is None:
                logger.warning(
                    f"No installed character matches start.gg id {char};"
                    " skipping its selection")
                return None
            return [character[0], 0]

        for i, entrantChars in enumerate(selectedChars):
            for char in entrantChars:
                main = mainFor(char)
                if main is not None:
                    entrants[i].append({"mains": main})

        # If we don't have mains from the selection data, fallback to the characterIds attribute
        for i in [0, 1]:
            if len(entrants[i]) == 0:
                characterIds = deep_get(
                    sets, f"entrant{i+1}CharacterIds", []) or []

                for char in characterIds:
                    try:
                        main = mainFor(char)
                        if main is not None:
                            entrants[i] = [{"mains": main}]
                    except Exception:
                        logger.error(traceback.format_exc())

        return entrants

    def ParseMatchDataOldApi(self, respTasks):
        entities = respTasks.get("entities", {})
        sets = entities.get("sets", {})
        tasks = entities.get("setTask", [])

        entrant1Id = str(sets.get("entrant1Id"))
        entrant2Id = str(sets.get("entrant2Id"))

        selectedChars = self._extract_char_selections(tasks, entrant1Id, entrant2Id)
        latestWinner = self._find_latest_winner(tasks)

        # One game asset snapshot for every stage and character id of this
        # set: a game load landing mid-parse must not mix two games into the
        # result (ADR-005 S1b).
        snap = GameAssetCatalog.instance.Current()

        scores = (sets.get("entrant1Score", 0), sets.get("entrant2Score", 0))
        stageStrikeState, rulesetState, strikedBy, currPlayer, lastWinnerSlot = \
            self._parse_stage_strike(
                tasks, entrant1Id, entrant2Id, latestWinner, scores, snap)

        entrants = self._build_entrants_old_api(selectedChars, sets, snap)

        team1losers = False
        team2losers = False

        if sets.get("isGF", False):
            if "Reset" not in sets.get("fullRoundText", ""):
                team1losers = False
                team2losers = True
            else:
                team1losers = True
                team2losers = True

        logger.info("Team 1 Score - OLD API: " + str(sets.get("entrant1Score", 0)))
        logger.info("Team 2 Score - OLD API: " + str(sets.get("entrant2Score", 0)))

        return ({
            "stage_strike": stageStrikeState,
            "ruleset": rulesetState,
            "strikedBy": strikedBy,
            "entrants": entrants,
            "team1score": sets.get("entrant1Score",  0),
            "team2score": sets.get("entrant2Score", 0),
            "bestOf": sets.get("bestOf", None),
            "team1losers": team1losers,
            "team2losers": team2losers,
            "currPlayer": currPlayer
        })

    def ProcessFutureSet(self, _set, eventSlug):
        # Same phase/pool separation as _build_set_metadata.
        phase_name = deep_get(_set, "phaseGroup.phase.name")
        pool_name = ""
        if deep_get(_set, "phaseGroup.phase.groupCount") > 1:
            pool_name = AutonaLocaleHelper.phaseNames.get(
                "group").format(deep_get(_set, "phaseGroup.displayIdentifier"))

        frt = _set.get("fullRoundText", "")
        total_games = _set.get("totalGames", 0)
        seteventSlug = deep_get(_set, "event.slug", "")

        # TOP-N anchor (see _build_set_metadata). The cached event headcount
        # only applies to sets from the currently loaded event, and so does
        # the pre-split (later phase) detection.
        topAnchor = 0
        presplit = False
        if deep_get(_set, "phaseGroup.phase.bracketType") == "DOUBLE_ELIMINATION":
            topAnchor = deep_get(_set, "phaseGroup.phase.numSeeds") or 0
            if seteventSlug == eventSlug:
                presplit = 0 < topAnchor < self.numEntrants
                if not topAnchor:
                    topAnchor = self.numEntrants

        setData = {
            "id": _set.get("id"),
            "match": StartGGDataProvider.TranslateRoundName(
                frt, topAnchor, presplit=presplit,
                roundNumber=self.RoundForTopName(_set, topAnchor)),
            "phase": phase_name,
            "pool": pool_name,
            "best_of": total_games,
            "best_of_text": AutonaLocaleHelper.matchNames.get("best_of").format(total_games) if total_games > 0 else "",
            "state": _set.get("state"),
            "team": {},
            "station": deep_get(_set, "station.number", -1),
            "event": seteventSlug,
            "isCurrentEvent": seteventSlug == eventSlug
        }

        for teamIndex, slot in enumerate(_set.get("slots", [])):
            entrant = slot.get("entrant", None)
            if entrant:

                losers = False
                if "Gran" in frt:
                    if teamIndex == 1 or "Reset" in frt:
                        losers = True

                teamData = {
                    "teamName": entrant.get("name", ""),
                    "losers": losers,
                    "seed": entrant.get("initialSeed", 889977666),
                    "player": {}
                }

                # TODO : pull the state data

                for playerIndex, participant in enumerate(entrant.get("participants", [])):
                    playerData = StartGGDataProvider.ProcessEntrantData(
                        participant)
                    playerName = playerData.get("gamerTag", "")
                    team = playerData.get("prefix", "")

                    countryCode = playerData.get(
                        "country_code", "")
                    stateCode = playerData.get("state_code", "")
                    # A new dict with its flag `asset` resolved, or {} --
                    # state_code can be a raw Start.gg string the country's
                    # region table has no entry for (ProcessEntrantData
                    # publishes the raw value when FindState cannot resolve
                    # it). This used to hand out the shared region dict
                    # itself, with `asset` written into it (ADR-005 S1c).
                    stateData = CountryCatalog.instance.State(
                        countryCode, stateCode)

                    playerData = {
                        "country": CountryCatalog.instance.BasicCountryInfo(countryCode),
                        "state": stateData,
                        "name": playerName,
                        "team": team,
                        "mergedName": team + "|" + playerName if isinstance(team, str) and team != "" else playerName,
                        "real_name": playerData.get("name", ""),
                        "online_avatar": playerData.get("avatar", ""),
                        "twitter":  playerData.get("twitter", "")
                    }

                    teamData["player"][str(
                        playerIndex + 1)] = playerData

                setData["team"][str(teamIndex + 1)] = teamData
        return setData

    def GetStreamQueue(self, progress_callback=None, cancel_event=None):
        try:
            data = self.QueryRequests(
                "https://www.start.gg/api/-/gql",
                type=requests.post,
                jsonParams={
                    "operationName": "StreamQueueQuery",
                    "variables": {
                        "slug": self.url.split("start.gg/")[1]
                    },
                    "query": StartGGDataProvider.StreamQueueQuery
                }
            )
            logger.info("Stream queue loaded from StartGG")

            eventSlug = deep_get(data, "data.event.slug", "")
            queues = deep_get(data, "data.event.tournament.streamQueue", [])

            finalData = {}

            if not queues:
                logger.info("(No stream queue was found)")
                return finalData

            self._LearnLosersOffsets(
                [s for q in queues for s in (q.get("sets") or [])])
            for q in queues:
                streamName = q.get("stream", {}).get("streamName", "")
                queueData = {}
                for setIndex, _set in enumerate(q.get("sets", [])):

                    setData = self.ProcessFutureSet(_set, eventSlug)

                    queueData[str(setIndex + 1)] = setData

                finalData[streamName] = queueData

            return finalData

        except Exception:
            logger.error(traceback.format_exc())

        return {}

    def GetStreamMatchId(self, streamName):
        streamSet = None

        try:
            data = self.QueryRequests(
                "https://www.start.gg/api/-/gql",
                type=requests.post,
                jsonParams={
                    "operationName": "StreamSetsQuery",
                    "variables": {
                        "eventSlug": self.url.split("start.gg/")[1]
                    },
                    "query": StartGGDataProvider.StreamSetsQuery
                }
            )

            eventId = deep_get(data, "data.event.id", None)

            queues = deep_get(data, "data.event.tournament.streamQueue", [])

            if queues:
                lStreamName = streamName.lower()  # """performance"""
                queue = next(
                    (q for q in queues if q and q.get("stream", {}).get(
                        "streamName", "").lower() == lStreamName),
                    None
                )

                if queue and len(queue.get("sets")) > 0:
                    queueSets = [s for s in queue.get("sets") if deep_get(
                        s, "event.id") == eventId]
                    if len(queueSets) > 0:
                        streamSet = queueSets[0]
        except Exception:
            logger.error(traceback.format_exc())

        return streamSet

    def GetStationMatchsId(self, stationId):
        sets = None

        try:
            data = self.QueryRequests(
                "https://www.start.gg/api/-/gql",
                type=requests.post,
                jsonParams={
                    "operationName": "StationSetsQuery",
                    "variables": {
                        "eventSlug": self.url.split("start.gg/")[1],
                        "filters": {
                            "state": [1, 2, 4, 5, 6],
                            "hideEmpty": True
                        }
                    },
                    "query": StartGGDataProvider.StationSetsQuery
                }
            )

            sets = deep_get(data, "data.event.sets.nodes", [])

            sets = [s for s in sets if str(deep_get(
                s, "station.id", "-1")) == str(stationId)]

        except Exception:
            logger.error(traceback.format_exc())

        return sets

    def GetEntrants(self, cancel_event=None):
        # A job of the core executor (ADR-005 S3f-2), as the adapter's own
        # fetches; nothing answers it (the DB's change does).
        # `cancel_event`: set once another tournament is loaded (the
        # adapter's), the fetch stops and leaves the tournament filter alone.
        TaskExecutor.instance.submit(
            self.GetEntrantsWorker,
            eventSlug=self.url.split("start.gg/")[1],
            progress_callback=None, cancel_event=cancel_event,
            task_name="start.gg entrants")

    def GetLastSets(self, playerID, playerNumber, callback, progress_callback, cancel_event):
        try:
            data = self.QueryRequests(
                "https://www.start.gg/api/-/gql",
                type=requests.post,
                jsonParams={
                    "operationName": "PlayerLastSetsQuery",
                    "variables": {
                        "eventSlug": self.url.split("start.gg/")[1],
                        "playerID": playerID
                    },
                    "query": StartGGDataProvider.LastSetsQuery
                }
            )

            sets = deep_get(
                data, "data.event.sets.nodes", [])

            set_data = []

            for set in sets:
                if not set:
                    continue
                if not set.get("winnerId"):
                    continue
                if len(set.get("slots", [])) < 2:
                    continue

                phaseName = ""
                phaseIdentifier = ""

                # This is because a display identifier at a major (Ex. Pools C12) will return C12,
                # otherwise startgg will just return a string containing "1"
                if deep_get(set, "phaseGroup.displayIdentifier") != "1":
                    phaseIdentifier = deep_get(
                        set, "phaseGroup.displayIdentifier")
                phaseName = deep_get(set, "phaseGroup.phase.name")

                player1Info = set.get("slots", [{}])[0].get("entrant", {}).get(
                    "participants", [{}])[0].get("player", {})
                player1Seed = set.get(
                    "slots", [{}])[0].get("initialSeedNum", 0)

                player2Info = set.get("slots", [{}, {}])[1].get("entrant", {}).get(
                    "participants", [{}])[0].get("player", {})
                player2Seed = set.get(
                    "slots", [{}])[1].get("initialSeedNum", 0)

                players = ["1", "2"]

                if player1Info.get("id") != playerID:
                    players.reverse()

                player_set = {
                    "phase_id": phaseIdentifier,
                    "phase_name": phaseName,
                    # The board's name for the round (the set list's TOP-N),
                    # as a set's own fetch names it: no offset lookup.
                    "round_name": self.RoundNameOf(set),
                    f"player{players[0]}_score": set.get("entrant1Score") if set.get("entrant1Score") is not None else "0",
                    f"player{players[0]}_seed": player1Seed,
                    f"player{players[0]}_team": player1Info.get("prefix"),
                    f"player{players[0]}_name": player1Info.get("gamerTag"),
                    f"player{players[1]}_score": set.get("entrant2Score") if set.get("entrant2Score") is not None else "0",
                    f"player{players[1]}_seed": player2Seed,
                    f"player{players[1]}_team": player2Info.get("prefix"),
                    f"player{players[1]}_name": player2Info.get("gamerTag")
                }

                set_data.append(player_set)

            callback.emit(
                {"playerNumber": playerNumber, "last_sets": set_data,
                 "answered": _WasAnswered(data)})
        except Exception:
            logger.error(traceback.format_exc())
            callback.emit({"playerNumber": playerNumber, "last_sets": [],
                           "answered": False})

    def GetPlayerHistoryStandings(self, playerID, playerNumber, gameType, callback, progress_callback, cancel_event):
        try:
            data = self.QueryRequests(
                "https://www.start.gg/api/-/gql",
                type=requests.post,
                jsonParams={
                    "operationName": "TournamentHistoryDataQuery",
                    "variables": {
                        "playerID": playerID,
                        "gameID": gameType
                    },
                    "query": StartGGDataProvider.HistorySetsQuery
                }
            )

            sets = deep_get(
                data, "data.player.recentStandings", [])

            set_data = []

            for set in sets:
                if not set:
                    continue
                if not set.get("placement"):
                    continue

                event = deep_get(set, "entrant.event")
                if not isinstance(event, dict):
                    continue
                tournament = event.get("tournament")
                if not isinstance(tournament, dict):
                    tournament = {}

                images = tournament.get("images") or []
                tournamentPicture = (
                    images[0].get("url")
                    if images and isinstance(images[0], dict) else None)

                player_history = {
                    "placement": set.get("placement"),
                    "event_name": event.get("name"),
                    "tournament_name": tournament.get("name"),
                    "tournament_picture": tournamentPicture,
                    "entrants": event.get("numEntrants"),
                    "event_date": (
                        event.get("startAt") or tournament.get("startAt"))
                }

                set_data.append(player_history)

            callback.emit({"playerNumber": playerNumber,
                          "history_sets": set_data,
                          "answered": _WasAnswered(data)})
        except Exception:
            logger.error(traceback.format_exc())
            callback.emit({"playerNumber": playerNumber, "history_sets": [],
                           "answered": False})

    def GetRecentSets(self, id1, id2, videogame, callback, requestTime, progress_callback, cancel_event):
        executor = self._FanOut()
        try:
            id1 = [str(id1[0]), str(id1[1])]
            id2 = [str(id2[0]), str(id2[1])]

            logger.info("Get recent sets start")

            # Five pages per direction (each player's events), all ten at
            # once on the fan-out lane, `_request_timeout_secs` each from
            # when it starts (ADR-005 S3f-3; there was no bound before: a
            # page that never answered held the statistic for good). A page
            # map_fanout gave up on stops retrying once `abandon` is set.
            pages = 5
            abandon = threading.Event()
            calls = [
                functools.partial(
                    self.GetRecentSetsWorker, id1=_id1, id2=_id2,
                    page=page + 1, inverted=inverted, videogame=videogame,
                    progress_callback=None, cancel_event=abandon)
                for _id1, _id2, inverted in [[id1, id2, False],
                                             [id2, id1, True]]
                for page in range(pages)]
            try:
                answers = executor.map_fanout(
                    calls, self._request_timeout_secs,
                    task_name="start.gg recent sets")
            finally:
                # map_fanout returns once every page is done or given up
                # on, so this stops only the abandoned ones.
                abandon.set()
            missing = [index for index, answer in enumerate(answers)
                       if answer is None]
            if missing:
                # A page that did not answer (ran past its deadline, never
                # started, was cancelled): the sets of the others would read
                # as the whole head-to-head. No answer instead, as for a
                # fetch that raised: the statistic is left as its request
                # left it until it is asked for again (S3f-3 review). At
                # the shutdown that is expected (the pages not started were
                # cancelled), and nothing would deliver an answer anyway.
                log = (logger.info if executor.stopping.is_set()
                       else logger.error)
                log(f"GetRecentSets: {len(missing)} of {len(answers)} pages "
                    "did not answer; the head-to-head is not answered")
                return

            # Both directions' pages: only the second's used to be waited
            # for and read (the list was the last loop's), so the sets only
            # the first player's events held were dropped (ADR-005 S3e-5
            # review).
            directions = [answers[:pages], answers[pages:]]

            def results(pageAnswers):
                for sets, _answered in pageAnswers:
                    yield from sets

            # The second direction's sets as before -- a set both found
            # keeps its entry and its place among the sets of one date --
            # then those only the first found.
            byId = {_set.get("id"): _set for _set in results(directions[1])}
            for _set in results(directions[0]):
                byId.setdefault(_set.get("id"), _set)
            # A set whose event has no start time is left out: the layouts
            # draw timestamp * 1000 as a date (1970 for None).
            recentSets = [
                s for s in byId.values()
                if isinstance(s.get("timestamp"), (int, float))
                and not isinstance(s.get("timestamp"), bool)]
            recentSets.sort(key=lambda s: s["timestamp"], reverse=True)
            logger.info("Recent sets size: " + str(len(recentSets)))
            callback.emit({"sets": recentSets, "request_time": requestTime,
                           "answered": all(answered
                                           for _sets, answered in answers)})
        except Exception:
            logger.error(traceback.format_exc())
            callback.emit({"sets": [], "request_time": requestTime,
                           "answered": False})

    def GetRecentSetsWorker(self, id1, id2, page, videogame, inverted, progress_callback, cancel_event):
        """One page of GetRecentSets: (its sets, whether start.gg answered
        it -- a page that failed has no sets either)."""
        try:
            recentSets = []

            data = self.QueryRequests(
                "https://www.start.gg/api/-/gql",
                type=requests.post,
                jsonParams={
                    # "operationName": "RecentSetsQuery",
                    "variables": {
                        "pid1": id1[0],
                        "uid1": id1[1],
                        "pid2": id2[0],
                        "uid2": id2[1],
                        "page": page,
                        "videogameId": videogame
                    },
                    "query": StartGGDataProvider.RecentSetsQuery
                },
                cancel_event=cancel_event
            )

            events = deep_get(data, "data.user.events.nodes", [])

            for event in events:
                if not event:
                    continue
                if not event.get("sets"):
                    continue

                sets = deep_get(event, "sets.nodes")

                for _set in sets:
                    phaseName = ""
                    phaseIdentifier = ""

                    # This is because a display identifier at a major (Ex. Pools C12) will return C12,
                    # otherwise startgg will just return a string containing "1"
                    if deep_get(_set, "phaseGroup.displayIdentifier") != "1":
                        phaseIdentifier = deep_get(
                            _set, "phaseGroup.displayIdentifier")
                    phaseName = deep_get(_set, "phaseGroup.phase.name")

                    p1id = _set.get("slots", [{}, {}])[0].get("entrant", {}).get(
                        "participants", [{}])[0].get("player", {}).get("id")
                    p2id = _set.get("slots", [{}, {}])[1].get("entrant", {}).get(
                        "participants", [{}])[0].get("player", {}).get("id")

                    p1id = str(p1id)
                    p2id = str(p2id)

                    if p1id not in [id1[0], id2[0]] or p2id not in [id1[0], id2[0]]:
                        continue

                    if _set.get("entrant1Score") == -1 or _set.get("entrant2Score") == -1:
                        continue

                    playerToEntrant = {}

                    playerToEntrant[id1[0]] = str(_set.get("slots", [{}])[
                        0].get("entrant", {}).get("id"))
                    playerToEntrant[id2[0]] = str(_set.get("slots", [{}])[
                        1].get("entrant", {}).get("id"))

                    winner = 0

                    winner = 0 if str(_set.get("winnerId")
                                      ) == playerToEntrant[p1id] else 1

                    score = [0, 0]

                    if _set.get("entrant1Score") is not None and _set.get("entrant2Score") is not None:
                        if p1id == id1[0]:
                            score = [_set.get("entrant1Score") if _set.get("entrant1Score") is not None else "0",
                                     _set.get("entrant2Score") if _set.get("entrant2Score") is not None else "0"]
                        else:
                            score = [_set.get("entrant2Score") if _set.get("entrant2Score") is not None else "0",
                                     _set.get("entrant1Score") if _set.get("entrant1Score") is not None else "0"]
                    else:
                        if (p1id == id1[0] and winner == 0) or (p1id == id1[1] and winner == 1):
                            score = ["W", "L"]
                        else:
                            score = ["L", "W"]

                    if inverted:
                        score.reverse()
                        if winner == 1:
                            winner = 0
                        elif winner == 0:
                            winner = 1

                    entry = {
                        "id": _set.get("id"),
                        "tournament": deep_get(event, "tournament.name"),
                        "event": event.get("name"),
                        "online": event.get("isOnline"),
                        "score": score,
                        "timestamp": event.get("startAt"),
                        "winner": winner,
                        "round": StartGGDataProvider.TranslateRoundName(_set.get("fullRoundText")),
                        "phase_name": phaseName,
                        "phase_id": phaseIdentifier
                    }
                    recentSets.append(entry)
            return recentSets, _WasAnswered(data)
        except Exception:
            logger.error(traceback.format_exc())
            return [], False

    def GetEntrantsWorker(self, eventSlug, progress_callback, cancel_event):
        executor = self._FanOut()
        status_token = StatusService.Push("startgg_entrants")
        try:
            # Reset top_entrants cache at the start of a fresh fetch
            self.top_entrants = []
            # DB tags of every participant, handed to the player DB at
            # the end so completers only offer this tournament's players.
            # The previous tournament's set stays active until then.
            entrant_tags = set()
            stopping = StartGGDataProvider._StopEvent()

            def stopped():
                # The app is shutting down, or another tournament was loaded
                # (ADR-005 S3f-2): no further page (the page requests in
                # flight also stop, via cancel_event), saving and
                # announcing nothing -- what the old pool thread did when the process
                # ended mid-fetch. A replaced tournament's fetch kept paging
                # and installed its players over the new tournament's.
                if stopping is not None and stopping.is_set():
                    logger.info("Entrants fetch stopped: shutting down")
                    return True
                if cancel_event is not None and cancel_event.is_set():
                    logger.info("Entrants fetch stopped: another tournament "
                                "was loaded")
                    return True
                return False

            def report(done, pages):
                # The page counted is the one being waited for.
                page = min(done + 1, pages)
                logger.info(f"{page}/{pages}")
                StatusService.Update(
                    status_token, "startgg_entrants_page",
                    {"page": page, "pages": pages},
                    done=done, total=pages)

            def fetchPage(page):
                return self.QueryRequests(
                    "https://www.start.gg/api/-/gql",
                    type=requests.post,
                    jsonParams={
                        "operationName": "EventEntrantsListQuery",
                        "variables": {
                            "eventSlug": eventSlug,
                            "page": page,
                        },
                        "query": StartGGDataProvider.EntrantsQuery
                    },
                    # A replaced tournament's request stops retrying too,
                    # freeing its lane, instead of only between pages.
                    cancel_event=cancel_event,
                )

            def nodesOf(answer):
                """An answer's entrants; None for a page that failed
                (QueryRequests answers {} once its retries are spent)."""
                return deep_get(answer, "data.event.entrants.nodes", None)

            def read(answer):
                """The players of a page, and its teams for the stream's
                title. Their seeds are known from here on: a set loaded
                meanwhile takes them (player_seeds)."""
                players = []
                teams = []
                entrants = nodesOf(answer) or []
                logger.info("Entrants: " + str(len(entrants)))

                for team in entrants:
                    seed = team.get("initialSeedNum", 0)
                    first = None
                    for entrant in team.get("participants", []):
                        playerData = StartGGDataProvider.ProcessEntrantData(
                            entrant)
                        playerData["seed"] = seed
                        self.player_seeds[playerData["id"]
                                          [0]] = playerData["seed"]
                        players.append(playerData)
                        first = first or playerData
                    # Capture entry-level info for stream title generation
                    # (one record per team/entrant, using first participant's
                    # gamerTag without sponsor prefix)
                    if first:
                        gamerTag = first.get("gamerTag") or first.get("name") or ""
                        teams.append({
                            "seed": seed if seed else 999999,
                            "gamerTag": gamerTag
                        })
                return players, teams

            if stopped():
                return
            report(0, 1)
            # The first page says how many there are; the others are asked
            # for several at a time, as the set list's are.
            data = fetchPage(1)
            totalPages = deep_get(
                data, "data.event.entrants.pageInfo.totalPages", 0)
            pages = {1: read(data)}
            failed = []
            if stopped():
                return
            if totalPages > 1:
                report(1, totalPages)

                def landed(page, answer):
                    if nodesOf(answer) is None:
                        failed.append(page)
                    pages[page] = read(answer)
                    report(len(pages), totalPages)

                self._FetchPages(executor, range(2, totalPages + 1),
                                 fetchPage, landed, cancel_event,
                                 "start.gg entrants page",
                                 workers=self._ENTRANTS_FETCH_WORKERS)

            # The pages that failed once more, one at a time: a throttle
            # during the burst would otherwise cost their entrants (as in
            # GetMatches).
            for page in sorted(failed):
                if stopped():
                    return
                data = fetchPage(page)
                if nodesOf(data) is None:
                    logger.error(f"Entrants: page {page} of {totalPages} "
                                 "failed; its entrants are missing")
                pages[page] = read(data)

            # A request the shutdown or the cancel cut short answers {} (no
            # entrants), as one start.gg did not answer does: save nothing.
            if stopped():
                return

            # In the pages' order, whatever order they landed in: the new
            # players go into the database in it.
            for page in sorted(pages):
                players, teams = pages[page]
                entrant_tags.update(map(PlayerDB.PlayerTag, players))
                self.top_entrants.extend(teams)
                # Defer SaveDB / the change announcement per page — each is
                # O(full DB), and made once for all pages below.
                PlayerDB.instance.AddPlayers(players, deferRefresh=True)

            # Persist once for the whole fetch. The entrant set is installed
            # first so the rebuilt completer proxy filters correctly from
            # the start.
            PlayerDB.instance.SaveDB()
            # Dropped on the GUI thread if another tournament was loaded by
            # then (its cancel event is set there, first).
            AutonaPlayerDB.SetTournamentPlayers(
                entrant_tags, cancel_event=cancel_event)

            # Sort by seed (ascending); unseeded entries fall to the bottom
            self.top_entrants.sort(key=lambda e: e["seed"])
            # The stream title is core's (ADR-005 S4d): hand it the
            # entrants, unless another tournament was loaded meanwhile
            # (checked under the service's lock, against the emptying the
            # tournament change makes).
            if StreamService.instance is not None:
                StreamService.instance.SetTopEntrants(
                    self.top_entrants, cancelled=cancel_event)

            # Announce (model rebuild, db_updated) once for the whole fetch,
            # with the entrants already core's: a page that re-reads on the
            # `playerdb_changed` notice this makes reads them (GET
            # /api/v1/players/entrants, ADR-005 S4m).
            PlayerDB.instance.NotifyChanged()
        except Exception:
            logger.error(traceback.format_exc())
        finally:
            StatusService.Pop(status_token)

    def ProcessEntrantData(entrant, setData=[]):
        player = entrant.get("player")
        user = entrant.get("user")

        playerData = {}

        if player:
            playerData["prefix"] = player.get("prefix")
            playerData["gamerTag"] = player.get("gamerTag")
            playerData["name"] = player.get("name")

            # Main character
            playerSelections = Counter()

            sets = []

            if not setData:
                sets = deep_get(player, "sets.nodes", [])
            else:
                sets = setData

            playerId = player.get("id")

            if len(sets) > 0:
                for _set in sets:
                    games = _set.get("games", [])
                    if games and len(games) > 0:
                        for game in games:
                            selections = game.get("selections", [])
                            if selections:
                                for selection in selections:
                                    participants = selection.get(
                                        "entrant", {}).get("participants", [])
                                    if len(participants) > 0:
                                        participantId = participants[0].get(
                                            "player", {}).get("id", None)
                                        if participantId and participantId == playerId:
                                            playerSelections[selection.get(
                                                "selectionValue")] += 1

            mains = playerSelections.most_common()

            if len(mains) > 0:
                playerData["startggMains"] = mains

        if user:
            playerData["id"] = [
                player.get("id"),
                user.get("id")
            ]

            if user.get("authorizations"):
                if len(user.get("authorizations", [])) > 0:
                    playerData["twitter"] = user.get("authorizations", [])[
                        0].get("externalUsername")

            if len(user.get("images", [])) > 0:
                playerData["avatar"] = user.get("images")[
                    0].get("url")

            if user.get("location"):
                # Country to country code
                if user.get("location").get("country"):
                    countryCode = CountryCatalog.instance.CountryCodeFromEnName(
                        user.get("location").get("country"))
                    if countryCode is not None:
                        playerData["country_code"] = countryCode

                # State — same table-backed resolution as above. This call
                # site never published "city", so it still doesn't.
                state_raw = user.get("location").get("state")
                city_raw = user.get("location").get("city")
                country = playerData.get("country_code")
                if state_raw:
                    resolved = CountryCatalog.instance.FindState(
                        country, state_raw) or (
                        CountryCatalog.instance.FindState(country, city_raw)
                        if city_raw else None)
                    playerData["state_code"] = resolved or state_raw
                elif city_raw and country:
                    resolved = CountryCatalog.instance.FindState(country, city_raw)
                    if resolved:
                        playerData["state_code"] = resolved

            if playerData.get("startggMains"):
                # One snapshot: the codename the mains are keyed under and
                # the mains themselves come from the same game (ADR-005 S1b).
                catalog = GameAssetCatalog.instance
                snap = catalog.Current()
                if snap.game:
                    gameCodename = snap.game.get("codename")

                    mains = []

                    for sggmain in playerData.get("startggMains"):
                        main = catalog.CharacterFromStartGGId(
                            sggmain[0], snap)
                        if main:
                            mains.append([main[0]])

                    playerData["mains"] = {
                        gameCodename: mains
                    }
                else:
                    playerData["mains"] = {}
        if "id" not in playerData:
            playerData["id"] = [
                player.get("id"),
                0
            ]

        return (playerData)

    def GetStandings(self, playerNumber, progress_callback=None,
                     cancel_event=None):
        """The event's first `playerNumber` standings, asked for
        STANDINGS_PAGE at a time (each standing asks for its entrant's sets
        too: a page of 64 of them is past what start.gg answers one query),
        one page after another until there are `playerNumber` or a page comes
        short. A request that failed (start.gg did not answer, answered no
        event, or answered something that could not be read) raises
        (LookupError for no answer), how the result's import tells it from an
        event with no standings yet, which is []."""
        perPage = max(1, min(playerNumber, self.STANDINGS_PAGE))
        standings = []
        page = 1
        while len(standings) < playerNumber:
            data = self.QueryRequests(
                "https://www.start.gg/api/-/gql",
                type=requests.post,
                jsonParams={
                    "operationName": "TournamentStandingsQuery",
                    "variables": {
                        "page": page,
                        "perPage": perPage,
                        "eventSlug": self.url.split("start.gg/")[1]
                    },
                    "query": StartGGDataProvider.TournamentStandingsQuery
                },
                cancel_event=cancel_event
            )

            # QueryRequests answers {} once its retries are spent (or the
            # app is stopping); an unknown slug answers a null event.
            if not isinstance(deep_get(data, "data.event", None), dict):
                raise LookupError(
                    "start.gg answered no event to TournamentStandingsQuery")
            nodes = deep_get(data, "data.event.standings.nodes", []) or []
            standings += nodes
            if len(nodes) < perPage:
                break
            page += 1
        standings = standings[:playerNumber]

        teams = []

        for standing in standings:
            team = {}

            team["placement"] = deep_get(standing, "placement", None)

            participants = deep_get(standing, "entrant.participants")

            if len(participants) > 1:
                team["name"] = deep_get(standing, "entrant.name")

            team["players"] = []

            for entrant in participants:
                team["players"].append(StartGGDataProvider.ProcessEntrantData(
                    entrant, deep_get(standing, "entrant.paginatedSets.nodes")))

            teams.append(team)
        return teams


def TournamentLocation(event) -> str:
    """The venue's place in short, for a result's picture
    (tournamentInfo.location): "Online" for an online event, else
    "{city}, {addrState} ({the country's English name})" of the event's
    tournament, a part start.gg has not left out with its separator (a city
    and a state that are the same, once). "" when it has none. The country's
    name is CountryCatalog's en_name, its code when the catalog does not know
    it."""
    if not isinstance(event, dict):
        return ""
    if event.get("isOnline"):
        return "Online"
    tournament = event.get("tournament")
    tournament = tournament if isinstance(tournament, dict) else {}

    def text(key):
        value = tournament.get(key)
        return value.strip() if isinstance(value, str) else ""

    places = []
    for part in (text("city"), text("addrState")):
        if part and part.lower() not in (p.lower() for p in places):
            places.append(part)
    code = text("countryCode")
    country = ""
    if code:
        catalog = CountryCatalog.instance
        info = catalog.BasicCountryInfo(code.upper()) \
            if catalog is not None else {}
        country = info.get("en_name") or code
    place = ", ".join(places)
    if place and country:
        return f"{place} ({country})"
    return place or country


def _QueryRequests(url, type, headers, jsonParams, params, timeout,
                   cancel_event=None):
    """StartGGDataProvider.QueryRequests: `url` asked with `type`
    (requests.post / get) until it answers 200 -- its JSON -- retried with
    exponential backoff; {} once the retries are spent or the app is
    stopping, or `cancel_event` is set (seen between attempts, and within
    the backoff). A function, so a request needs no provider (a QObject):
    ResolveEventUrl."""
    # A new dict per call: the caller's (or a shared default) is not
    # written to by requests running on several threads at once.
    headers = {
        **(headers or {}),
        "client-version": "20",
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Linux; Android 6.0; Nexus 5 Build/MRA58N) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Mobile Safari/537.36"
    }

    # Retry on transient failures (timeouts, connection errors, non-200)
    # with exponential backoff. Start.gg's heavy queries (phaseGroup
    # with seeds+sets) occasionally take longer than the per-request
    # timeout; a short wait before retrying gives the server time to
    # settle instead of immediately hammering it again.
    max_attempts = 5
    stopping = StartGGDataProvider._StopEvent()
    for attempt in range(max_attempts):
        # The app is shutting down: no further request (ADR-005 S3f-2).
        # The shutdown waits for the running jobs, and the interpreter's
        # exit joins them, so a job still retrying would keep the process
        # alive through the whole backoff.
        if stopping is not None and stopping.is_set():
            logger.info("QueryRequests: shutting down, request skipped")
            return {}
        if cancel_event is not None and cancel_event.is_set():
            logger.info("QueryRequests: cancelled, request skipped")
            return {}
        try:
            data = type(
                url,
                timeout=timeout,
                headers=headers,
                json=jsonParams,
                params=params,
            )
            if data.status_code == 200:
                return orjson.loads(data.text)
            logger.warning(
                f"QueryRequests non-200 ({data.status_code}) on attempt {attempt+1}/{max_attempts}")
        except Exception as e:
            logger.warning(
                f"QueryRequests exception on attempt {attempt+1}/{max_attempts}: {e}")

        if attempt < max_attempts - 1:
            # 1s, 2s, 4s, 8s — doubles each retry (cut short by a
            # shutdown or a cancel, which the next attempt then sees).
            if cancel_event is not None:
                _WaitUnless(2 ** attempt, stopping, cancel_event)
            elif stopping is not None:
                stopping.wait(2 ** attempt)
            else:
                time.sleep(2 ** attempt)

    logger.error("QueryRequests: all retries exhausted")
    return {}


def _WaitUnless(seconds, stopping, cancel_event):
    """Wait `seconds`, cut short once `cancel_event` or `stopping` (when
    there is one) is set; `stopping` is looked at every quarter second."""
    end = time.monotonic() + seconds
    while True:
        remaining = end - time.monotonic()
        if remaining <= 0 or cancel_event.wait(min(remaining, 0.25)):
            return
        if stopping is not None and stopping.is_set():
            return


_ADMIN_URL = re.compile(".*start.gg/admin/tournament/[^/]*/brackets/([^/]*)")


def ResolveEventUrl(url):
    """The event URL a start.gg admin/brackets URL stands for (a start.gg
    request, blocking: TournamentService's job, never the GUI thread), or
    `url` itself when it is not one or could not be resolved. A function,
    not a provider method: the job thread builds no QObject (ADR-005 S4f
    review)."""
    matches = _ADMIN_URL.match(url) if isinstance(url, str) else None
    if not matches:
        return url
    try:
        data = _BracketsSlugAnswer(matches.group(1))
    except Exception:
        logger.error(traceback.format_exc())
        return url
    slug = deep_get(data, "data.event.slug", None)
    if not isinstance(slug, str) or not slug:
        logger.error(
            f"start.gg answered no event for the brackets id "
            f"{matches.group(1)} in {url}")
        return url
    return "https://www.start.gg/" + slug


def _BracketsSlugAnswer(bracketsId, cancel_event=None):
    """start.gg's answer to the event slug of an admin / brackets id
    (QueryRequests': {} when it did not answer). The cancel is passed only
    when there is one: ResolveEventUrl asks as it always has."""
    cancel = {} if cancel_event is None else {"cancel_event": cancel_event}
    return _QueryRequests(
        "https://www.start.gg/api/-/gql", requests.post, {},
        {
            "operationName": "TournamentSlugQuery",
            "variables": {"id": bracketsId},
            "query": StartGGDataProvider.TournamentSlugQuery,
        },
        None, StartGGDataProvider._request_timeout_secs, **cancel)


# ── An event's completed sets, for the archive clipper (ADR-006 A5) ──────
#
# Functions, as ResolveEventUrl: the request's thread asks (the v1 route
# results:prepare, through core's ArchiveResults.Prepare) and builds no
# QObject. Any event, not the loaded tournament's.

_EVENT_SLUG = re.compile(r"(tournament/[^/?#]+/event/[^/?#]+)")

# A page of an event's sets: about 27 objects a set with its games and their
# selections, under start.gg's 1000 objects a query.
ARCHIVE_SETS_PER_PAGE = 32
# The whole fetch of an event's sets, at most (seconds): well under the
# page's wait for the answer (ArchivePage's PREPARE_TIMEOUT_MS), so the page
# hears start.gg failed rather than giving up on its own.
ARCHIVE_FETCH_DEADLINE_SECS = 120
# start.gg's selection type of a character (a game's selection may be
# something else).
CHARACTER_SELECTION = "CHARACTER"


def _StripSponsor(name):
    # start.gg entrant names may carry a sponsor prefix: "TEAM | name"
    # (vodsplit's results._strip_sponsor).
    return name.split(" | ")[-1].strip()


class _OffsetLookups:
    """How many groups' losers offsets one set list may still look up
    (StartGGDataProvider._GroupLosersOffset), and the list's cancel event,
    which the lookups' requests stop at.

    At most LIMIT a list: a lookup is one request for a group of up to
    ~140 entrants (PHASE_GROUP_SETS_PER_PAGE), made on the list's own
    thread after its pages, so a few keep the list quick and well inside
    start.gg's 80 requests a minute however many pools it shows. Most
    groups need none -- their numbered rounds in the list tell the offset
    (_LearnLosersOffsets) -- and an answer, "none" included, is remembered:
    the groups left over keep their names until a later list (or a fetch
    of the group) tells theirs."""

    LIMIT = 3

    def __init__(self, cancel_event=None, limit=None):
        self.cancel_event = cancel_event
        self.remaining = self.LIMIT if limit is None else limit

    def Take(self) -> bool:
        """Whether one more lookup may be made (and count it)."""
        if self.remaining <= 0 or (self.cancel_event is not None
                                   and self.cancel_event.is_set()):
            return False
        self.remaining -= 1
        return True


def _WasAnswered(answer):
    """Whether start.gg answered a request at all: not QueryRequests' {}
    (its retries are spent), nor a refusal (`errors`, with data null or
    partial). The statistics' answers carry it as `answered`, which tells a
    player with no sets from a fetch that failed (StatsService keeps only
    the first across a swap)."""
    return (isinstance(answer, dict)
            and isinstance(answer.get("data"), dict)
            and not answer.get("errors"))


def _PhaseGroupOf(answer, operation, id):
    """`answer`'s ``data.phaseGroup``. LookupError when start.gg did not
    answer (QueryRequests' {} once its retries are spent), refused the
    request (`errors`: a 200 whose data is null or partial -- the sets'
    "query complexity is too high" came back beside the seeds), answered
    no phase group, or a phase group without its list of sets."""
    if not isinstance(answer, dict) or not answer:
        raise LookupError(f"start.gg did not answer {operation} ({id})")
    errors = answer.get("errors")
    if errors:
        messages = [error.get("message") if isinstance(error, dict)
                    else error for error in
                    (errors if isinstance(errors, list) else [errors])]
        raise LookupError(
            f"start.gg refused {operation} ({id}): {messages}")
    group = deep_get(answer, "data.phaseGroup", None)
    if not isinstance(group, dict):
        raise LookupError(
            f"start.gg answered no phase group to {operation} ({id})")
    # No sets (null) is no page of them, with or without `errors`: never
    # read as a group with no matches.
    if not isinstance(deep_get(group, "sets.nodes", None), list):
        raise LookupError(
            f"start.gg answered no sets to {operation} ({id})")
    return group


def _MorePages(fetched, totalPages, lastCount, perPage):
    """Whether a phase group's sets go on past the `fetched` pages: up to
    `totalPages` when start.gg said it, else while a page comes back full
    (`lastCount` sets of `perPage`). Never past _PHASE_GROUP_PAGES_MAX."""
    if fetched >= StartGGDataProvider._PHASE_GROUP_PAGES_MAX:
        logger.warning(f"A phase group's sets stop at page {fetched}: "
                       f"start.gg said {totalPages!r} pages")
        return False
    if isinstance(totalPages, int) and not isinstance(totalPages, bool):
        return fetched < totalPages
    return lastCount >= perPage


def _ArchiveSetNodes(answer):
    """A page's sets, or None when the page did not answer (QueryRequests'
    {} once its retries are spent, a GraphQL error, no event)."""
    if not isinstance(answer, dict) or answer.get("errors"):
        return None
    nodes = deep_get(answer, "data.event.sets.nodes", None)
    return nodes if isinstance(nodes, list) else None


def _ArchiveSet(node):
    """One completed set as the archive's results take it, or None: not
    completed, a DQ or a score not reported (a score null or below 0), not
    two entrants with a name."""
    if not isinstance(node, dict) or node.get("state") not in (3, None):
        return None
    ident = node.get("id")
    if isinstance(ident, bool) or not isinstance(ident, (int, str)):
        return None
    scores = (node.get("entrant1Score"), node.get("entrant2Score"))
    if not all(isinstance(score, int) and not isinstance(score, bool)
               and score >= 0 for score in scores):
        return None
    slots = node.get("slots")
    if not isinstance(slots, list) or len(slots) != 2:
        return None
    entrants = [slot.get("entrant") if isinstance(slot, dict) else None
                for slot in slots]
    if not all(isinstance(entrant, dict)
               and isinstance(entrant.get("name"), str)
               and _StripSponsor(entrant["name"]) for entrant in entrants):
        return None
    sides = {str(entrant.get("id")): side
             for side, entrant in enumerate(entrants, 1)
             if entrant.get("id") is not None}
    games = [game for game in node.get("games") or []
             if isinstance(game, dict)]
    # In the order played; a game with no number keeps its place after the
    # numbered ones.
    games.sort(key=lambda game: (not isinstance(game.get("orderNum"), int),
                                 game.get("orderNum")
                                 if isinstance(game.get("orderNum"), int)
                                 else 0))
    picked = []
    for game in games:
        chosen = {1: None, 2: None}
        for selection in game.get("selections") or []:
            if not isinstance(selection, dict):
                continue
            if selection.get("selectionType") != CHARACTER_SELECTION:
                continue
            side = sides.get(str(deep_get(selection, "entrant.id", None)))
            value = selection.get("selectionValue")
            # The first character selection of each entrant (a 1on1's one
            # character).
            if side and chosen[side] is None and isinstance(value, int) \
                    and not isinstance(value, bool):
                chosen[side] = value
        picked.append({"c1": chosen[1], "c2": chosen[2]})
    round_ = node.get("fullRoundText")
    return {
        "id": ident,
        "round": round_ if isinstance(round_, str) else "",
        "p1": _StripSponsor(entrants[0]["name"]), "s1": scores[0],
        "p2": _StripSponsor(entrants[1]["name"]), "s2": scores[1],
        "games": picked,
    }


def ParseEventResults(pages, url):
    """The event the ArchiveSetsQuery answers `pages` (in page order) say:
    {"tournament", "event" (its name), "url", "videogame" (start.gg's id or
    None), "startAt", "endAt" (unix seconds or None), "sets": [{"id",
    "round", "p1", "s1", "p2", "s2", "games": [{"c1", "c2"}: start.gg
    character ids (the CHARACTER selections) or None, in the order
    played]}]} -- the completed sets
    (_ArchiveSet), each once (by id), the names without their sponsor."""
    event = deep_get(pages[0] if pages else {}, "data.event", None)
    event = event if isinstance(event, dict) else {}
    sets, seen = [], set()
    for answer in pages:
        for node in _ArchiveSetNodes(answer) or []:
            item = _ArchiveSet(node)
            if item is None or item["id"] in seen:
                continue
            seen.add(item["id"])
            sets.append(item)

    def number(value):
        return value if isinstance(value, (int, float)) \
            and not isinstance(value, bool) else None

    tournament = deep_get(event, "tournament.name", None)
    name = event.get("name")
    return {
        "tournament": tournament if isinstance(tournament, str) else "",
        "event": name if isinstance(name, str) else "",
        "url": url,
        "videogame": deep_get(event, "videogame.id", None),
        "startAt": number(event.get("startAt")),
        "endAt": number(event.get("endAt")),
        "sets": sets,
    }


def FetchEventResults(url):
    """A start.gg event's completed sets with each game's characters
    (ParseEventResults' shape), from its URL (an admin / brackets URL is
    resolved first). Blocking: the request's thread waits for the requests
    on the fan-out lane (_FetchPages) -- the resolve, the first page, then
    the others; each of those is asked once more if it failed. Results must
    be whole, so it raises rather than answer part: ValueError for a URL
    naming no event, LookupError when start.gg has no such event (also an
    answer with errors), RuntimeError when start.gg did not answer the
    resolve or a page (or there is no task executor), TimeoutError past
    ARCHIVE_FETCH_DEADLINE_SECS for the whole fetch (the requests still out
    are cancelled: they stop between attempts). The footer shows it as the
    set list's fetch (StatusService ``startgg_sets``)."""
    admin = _ADMIN_URL.match(url) if isinstance(url, str) else None
    match = None
    if admin is None:
        match = _EVENT_SLUG.search(url) if isinstance(url, str) else None
        if not match:
            raise ValueError("not a start.gg event URL")
    executor = StartGGDataProvider._FanOut()
    deadline_secs = ARCHIVE_FETCH_DEADLINE_SECS
    deadline = time.monotonic() + deadline_secs
    cancel = threading.Event()
    status_token = StatusService.Push("startgg_sets")
    try:
        def checkTime():
            if cancel.is_set():
                raise TimeoutError(
                    f"start.gg did not answer within {deadline_secs} s")

        def ask(fetch, arg, task_name):
            """`fetch(arg)` on the fan-out lane, waited for until the
            deadline: its answer, {} when it raised."""
            answers = {}
            StartGGDataProvider._FetchPages(
                executor, [arg], fetch,
                lambda _arg, answer: answers.update(answer=answer), cancel,
                task_name, deadline=deadline)
            checkTime()
            answer = answers.get("answer")
            return answer if isinstance(answer, dict) else {}

        def noEvent(answer):
            # start.gg's answer for an event it does not have: no event in
            # the data, with or without errors.
            return isinstance(answer.get("data"), dict) \
                and answer["data"].get("event") is None

        if admin is not None:
            answer = ask(lambda bracketsId: _BracketsSlugAnswer(
                bracketsId, cancel), admin.group(1), "start.gg brackets slug")
            if noEvent(answer):
                raise LookupError(
                    f"start.gg has no event for the brackets id "
                    f"{admin.group(1)}")
            slug = deep_get(answer, "data.event.slug", None)
            match = _EVENT_SLUG.search(slug) if isinstance(slug, str) \
                else None
            if not match:
                raise RuntimeError(
                    f"start.gg did not answer the event of the brackets id "
                    f"{admin.group(1)}")
        slug = match.group(1)

        def fetchPage(page):
            return _QueryRequests(
                "https://www.start.gg/api/-/gql", requests.post, {},
                {
                    "operationName": "ArchiveSetsQuery",
                    "variables": {"eventSlug": slug, "page": page,
                                  "perPage": ARCHIVE_SETS_PER_PAGE},
                    "query": StartGGDataProvider.ArchiveSetsQuery,
                },
                None, StartGGDataProvider._request_timeout_secs,
                cancel_event=cancel)

        def report(done, pages):
            StatusService.Update(
                status_token, "startgg_sets_page",
                {"page": done, "pages": pages}, done=done, total=pages)

        first = ask(fetchPage, 1, "start.gg archive sets page")
        if noEvent(first):
            raise LookupError(f"start.gg has no event {slug}")
        # The first page is not asked again: QueryRequests has retried it
        # (the others are, once: a throttle during the burst).
        if _ArchiveSetNodes(first) is None:
            raise RuntimeError(
                "start.gg did not answer the first page of the sets")
        pages = deep_get(first, "data.event.sets.pageInfo.totalPages", 1)
        pages = pages if isinstance(pages, int) and pages > 0 else 1
        answers = {1: first}
        report(1, pages)
        if pages > 1:
            done = 1

            def landed(page, answer):
                nonlocal done
                answers[page] = answer
                done += 1
                report(done, pages)

            def retried(page, answer):
                answers[page] = answer

            StartGGDataProvider._FetchPages(
                executor, range(2, pages + 1), fetchPage, landed, cancel,
                "start.gg archive sets page", deadline=deadline)
            checkTime()
            failed = [page for page in range(2, pages + 1)
                      if _ArchiveSetNodes(answers.get(page)) is None]
            if failed:
                StartGGDataProvider._FetchPages(
                    executor, failed, fetchPage, retried, cancel,
                    "start.gg archive sets page", deadline=deadline)
                checkTime()
        missing = [page for page in range(1, pages + 1)
                   if _ArchiveSetNodes(answers.get(page)) is None]
        if missing:
            raise RuntimeError(
                f"start.gg did not answer pages {missing} of {pages}")
        return ParseEventResults([answers[page] for page in sorted(answers)],
                                 "https://www.start.gg/" + slug)
    finally:
        StatusService.Pop(status_token)
