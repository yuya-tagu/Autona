import React from "react";
import {flushSync} from "react-dom";
import {useSelector} from "react-redux";
import {
    Alert,
    Box,
    Button,
    Card,
    Checkbox,
    CircularProgress,
    Collapse,
    FormControlLabel,
    Menu,
    MenuItem,
    Stack,
    Switch,
    Tab,
    Tabs,
    Tooltip,
    Typography,
    useMediaQuery,
    useTheme,
} from "@mui/material";
import {visuallyHidden} from "@mui/utils";
import {ExpandMore, SwapHoriz} from "@mui/icons-material";
import i18n from "../i18n/config";
import {ReduxState, autonaStore} from "../redux/store";
import {
    apiErrorCode,
    apiErrorStatus,
    apiGetJson,
    apiPatch,
    apiPost,
} from "../api";
import socketConnection from "../websocketConnection";
import {AutonaPlayerDbEntry} from "../backendDataTypes";
import {FeedbackProvider, showSnackbar} from "../ScoreboardPage/Feedback";
import {usePanelShell} from "../PanelShell/context";
import {
    registerDiscardReceiver,
    registerMatchPostReceiver,
    registerScoreSetsReceiver,
} from "../PanelShell/hostApi";
import {
    MADE_IMAGE_COPY_TIMEOUT_MS,
    canCopyImage,
    copyImageOnceMade,
} from "../PanelShell/clipboard";
import {
    WRITE_OPTIONS,
    getWithRetry,
    useSerialRequests,
} from "../PanelShell/requests";
import {useStateChoice} from "../PanelShell/useStateChoice";
import {ECHO_GRACE_MS} from "../PanelShell/useStateField";
import {ConfirmDialog} from "../StreamPage/Dialogs";
import {RangeField, ThumbnailRender, generatedUrl} from "../ThumbnailPage/Cards";
import {useCharacters} from "../Top8Page";
import {
    CharacterSent,
    CrewTeamCard,
    ExpandButton,
    Fields,
    MEMBER_RANGE,
    MatchField,
    MemberSent,
    PlayerActions,
    PlayerCard,
    PlayerFieldsSent,
    PostMissingDialog,
    StateLine,
    TeamCard,
    count,
    fields,
    loadBody,
    numbered,
    text,
} from "./Cards";
import {
    BestOfField,
    PreparePanel,
    ScorePanel,
    ScoreTab,
    firstTo,
    readTab,
    saveTab,
} from "./Match";
import {
    FollowRow,
    Poll,
    SetDialog,
    StationDialog,
    readPoll,
    useSecondsLeft,
} from "./SetSelection";

// The SCORE page (スコアボード入力, ADR-005 S4aa), /web/scoreboard: the board
// of the battle format in force -- the match bar, the teams and their player
// cards with BEST OF and the scores between them, the crew board's crews --
// with its 反映 (a bar at the window's bottom) and its X post. Boards 1/2 are
// shown on two tabs, the same page but for the scores: preparing the next
// match, a note stands in their place. The next match is a board of its own
// (GET /battle-format's nextBoard): it is on no output, 反映 does not concern
// it, and the match under way goes on meanwhile. It replaces that one when it
// is started (POST /scoreboards/{n}:start-next). Shown in the desktop app's shared web view and
// in a browser alike. It writes through /api/v1 only, one write at a time
// (useSerialRequests), and draws:
//
// - which board: GET /battle-format, read again on the Socket.IO
//   `battle_format` notice (S4z) and after a reconnect.
// - a held board (the desktop's boards 1/2): GET /scoreboards/{n}/pending's
//   live values, 反映 or not, read again on each `scoreboard_pending` for it
//   (S4u: the notice is a hint, a read started after it is the truth).
//   Another board's notice says whether that one has edits waiting: the page
//   offers to apply them. With canHold, a switch (PATCH /settings/general
//   apply_immediately) turns the holding off and on; `held` follows it.
// - the next match: the same route of its own board, in both shells.
// - any other board (the crew board, every headless board): the published
//   state the page follows (the redux store's deltas), as every page does.
// - boards 1/2's set selection (S4ab, SetSelection.tsx): 大会から試合を取得
//   opens the page's dialogs (the Qt set and station windows), and the
//   timer row of a board following a set / stream / station: GET
//   /scoreboards/{n}/follow, read again on each `scoreboard_follow` for it
//   and after a reconnect, its seconds counted down by the page.
// - the desktop's Ctrl+Shift+O and the legacy open-set route (S4ab-2): the
//   desktop's view hands the page a board (hostApi's openScoreSets), and
//   the page opens that board's set selection as its button does -- once it
//   shows the board of a format read after the request, if that is the
//   board, with a tournament. Else nothing opens (the page is shown).
//
// Every edit goes as the Qt board's inputs make it: a field as a field
// (PATCH .../fields, the country and the region as codes), a pick as an
// identifier (a character's en_name and skin row, a variant's en_name, with
// the game its list was read for), a name candidate as its database key.

export const POST_READ_DEBOUNCE_MS = 300;
// The bar at the window's bottom.
const BAR_HEIGHT = 44;
// How much wider than sm the page is where a character is picked in the card.
const ROOMY_MORE = 90;
const X_POST_URL = "https://twitter.com/intent/tweet?text=";
// The page's own code for a :load whose slot the board does not have.
const NO_SLOT = "NO_SLOT";

interface Envelope<T> {
    ok: boolean;
    data: T;
}

// GET /battle-format.
interface BattleFormat {
    format: string;
    board: number;
    // Where the board's next match is prepared (none on the crew board).
    nextBoard: number | null;
}

// GET /scoreboards/{n}/pending, for board `board`.
interface Pending {
    board: number;
    held: boolean;
    canHold: boolean;
    dirty: boolean;
    data: Fields;
}

interface PendingAnswer {
    held: boolean;
    canHold?: boolean;
    dirty: boolean;
    board: unknown;
}

// GET /match-names/candidates?board=n.
interface Candidates {
    phase: string[];
    pool: string[];
    match: string[];
}

const NO_CANDIDATES: Candidates = {phase: [], pool: [], match: []};

type PostState = "loading" | "ready" | "token" | "failed";

// What a refused write says; null: nothing (the caller tells it). `code` is
// /api/v1's error code (CONFLICT, NOT_READY, ...).
type Refusal = (status: number | undefined,
                code: string | undefined) => string | null;

interface ScoreStateRoot {
    score?: Record<string, unknown>;
    display_options?: Record<string, unknown>;
    tournamentInfo?: Record<string, unknown>;
    game?: {codename?: unknown} | null;
    stream?: {url?: unknown} | null;
    thumbnail?: {render?: Partial<ThumbnailRender>} | null;
}

function root(state: ReduxState): ScoreStateRoot {
    return state.autonaState.autonaState as unknown as ScoreStateRoot;
}

const IDLE_RENDER: ThumbnailRender = {status: "idle", path: "", error: "",
                                      revision: 0};

function readRender(raw: Partial<ThumbnailRender> | undefined): ThumbnailRender {
    if (!raw || typeof raw !== "object") {
        return IDLE_RENDER;
    }
    return {
        status: raw.status ?? "idle",
        path: typeof raw.path === "string" ? raw.path : "",
        error: typeof raw.error === "string" ? raw.error : "",
        revision: typeof raw.revision === "number" ? raw.revision : 0,
    };
}

// What the thumbnail run `revision` came to: its PNG's path, "" for a run
// that failed, null while it has not ended. `from`: the file saved before.
// A later run seen first (two updates as one) ended this one, with a new
// file or without (the Result page's rule, S4r).
export function runOutcome(render: ThumbnailRender, revision: number,
                           from: string): string | null {
    if (render.revision < revision) {
        return null;
    }
    if (render.revision === revision) {
        if (render.status === "done") {
            return render.path;
        }
        return render.status === "error" ? "" : null;
    }
    return render.path && render.path !== from ? render.path : "";
}

// What the run comes to, from the store and not from the page, which may
// have gone by then (the clipboard is waiting for it). No end within the
// deadline is asked of the server: a page frozen meanwhile comes back with
// its timers due ahead of the messages that came in.
function endOfRun(revision: number, from: string): Promise<string> {
    return new Promise((resolve) => {
        const end = (path: string) => {
            clearTimeout(timer);
            unsubscribe();
            resolve(path);
        };
        const look = () => {
            const path = runOutcome(
                readRender(root(autonaStore.getState()).thumbnail?.render),
                revision, from);
            if (path !== null) {
                end(path);
            }
        };
        const timer = setTimeout(() => {
            apiGetJson<Envelope<ScoreStateRoot>>("/api/v1/state").then(
                (body) => runOutcome(readRender(body.data?.thumbnail?.render),
                                     revision, from),
                () => null,
            ).then((path) => end(path ?? ""));
        }, MADE_IMAGE_COPY_TIMEOUT_MS);
        const unsubscribe = autonaStore.subscribe(look);
        look();
    });
}

// The first error of the template's (ADR-008 D7 R2: thumbnail.render's
// template_error and its errors) when the run `revision` failed on it, else
// null.
function templateFailure(revision: number): string | null {
    const raw = root(autonaStore.getState()).thumbnail?.render as
        {revision?: unknown; error?: unknown; errors?: unknown} | undefined;
    if (!raw || raw.revision !== revision || raw.error !== "template_error"
            || !Array.isArray(raw.errors)) {
        return null;
    }
    const first = raw.errors[0] as {message?: unknown} | undefined;
    return first && typeof first.message === "string" && first.message
        ? first.message : null;
}

// What is being typed goes now, ahead of what follows (serial writes): a
// click takes the focus away from it in most browsers, not in all.
function leaveField() {
    const active = document.activeElement;
    if (active instanceof HTMLInputElement
            || active instanceof HTMLTextAreaElement) {
        active.blur();
    }
}

function list(value: unknown): string[] {
    return Array.isArray(value)
        ? value.filter((item): item is string => typeof item === "string") : [];
}

// A read the page cannot draw without, made again when told to (a notice):
// one at a time, and a request during one drops that one's answer and reads
// again once it ends -- the answer may be from before what the notice told
// of. `path` null: nothing to read. Read on mount and when `path` changes.
function useNoticedRead<T>(path: string | null,
                           take: (data: T) => void,
                           fail: (error: unknown) => void): () => void {
    const pathRef = React.useRef(path);
    pathRef.current = path;
    const takeRef = React.useRef(take);
    takeRef.current = take;
    const failRef = React.useRef(fail);
    failRef.current = fail;
    const reading = React.useRef(false);
    const again = React.useRef(false);
    const mounted = React.useRef(true);
    const readRef = React.useRef<() => void>(() => undefined);

    const read = React.useCallback(() => {
        const current = pathRef.current;
        if (current === null || !mounted.current) {
            return;
        }
        if (reading.current) {
            again.current = true;
            return;
        }
        reading.current = true;
        again.current = false;
        const live = () => mounted.current && !again.current
            && pathRef.current === current;
        getWithRetry<Envelope<T>>(current, live).then((body) => {
            if (live()) {
                takeRef.current(body.data);
            }
        }, (error) => {
            if (live()) {
                failRef.current(error);
            }
        }).finally(() => {
            reading.current = false;
            if (mounted.current
                    && (again.current || pathRef.current !== current)) {
                readRef.current();
            }
        });
    }, []);
    readRef.current = read;

    React.useEffect(() => {
        mounted.current = true;
        return () => {
            mounted.current = false;
        };
    }, []);

    React.useEffect(() => {
        read();
    }, [path, read]);
    return read;
}

interface Follow {
    board: number;
    poll: Poll | null;
    // The set length the set loaded last left as it was, having none.
    bestOfKept: unknown;
    // When it was read (Date.now()).
    at: number;
}

// What board `n` follows (the Qt board's timer row), and its reading again.
// null: no such board, or not read yet.
function useFollow(n: number | null): [Follow | null, () => void] {
    const [follow, setFollow] = React.useState<Follow | null>(null);
    const read = useNoticedRead<unknown>(
        n === null ? null : `/api/v1/scoreboards/${n}/follow`,
        (data) => setFollow({board: n!, poll: readPoll(data),
                             bestOfKept: fields(data).bestOfKept,
                             at: Date.now()}),
        // The row stays as last read (READ: no token is asked for).
        (error) => console.error(error));
    return [follow?.board === n ? follow : null, read];
}

interface NextMatch {
    // null: not read (yet).
    data: Fields | null;
    // Why the newest read failed, if it did.
    failed: "token" | "other" | null;
    read: () => void;
}

// The next match, as prepared on board `n` (null: the board has none).
function useNextMatch(n: number | null, tellToken: () => void): NextMatch {
    const [known, setKnown] = React.useState<{
        board: number; data: Fields | null;
        failed: NextMatch["failed"]} | null>(null);
    const read = useNoticedRead<PendingAnswer>(
        n === null ? null : `/api/v1/scoreboards/${n}/pending`,
        (data) => setKnown({board: n!, data: fields(data.board),
                            failed: null}),
        (error) => {
            const status = apiErrorStatus(error);
            const token = status === 401 || status === 403;
            if (token) {
                tellToken();
            } else {
                console.error(error);
            }
            setKnown((before) => ({
                board: n!,
                data: before?.board === n ? before!.data : null,
                failed: token ? "token" : "other"}));
        });
    const mine = known?.board === n ? known : null;
    return {data: mine?.data ?? null, failed: mine?.failed ?? null, read};
}

// Whether the match drawn is neither finished nor yet to begin. Without a set
// length nothing tells.
function underWay(board: Fields): boolean {
    const [first, second] = ["1", "2"].map((team) =>
        count(fields(fields(board.team)[team]).score));
    const bestOf = count(board.best_of);
    return bestOf > 0 && first + second > 0
        && Math.max(first, second) < firstTo(bestOf);
}

function ScoreContent() {
    const {desktop, language} = usePanelShell();
    const liveScore = useSelector((state: ReduxState) => root(state).score);
    const liveScoreRef = React.useRef(liveScore);
    liveScoreRef.current = liveScore;
    const showSponsor = useSelector((state: ReduxState) =>
        root(state).display_options?.show_sponsor !== false);
    const tournament = useSelector((state: ReduxState) =>
        root(state).tournamentInfo);
    const codename = useSelector((state: ReduxState) => {
        const game = root(state).game?.codename;
        return typeof game === "string" ? game : "";
    });
    const streamUrl = useSelector((state: ReduxState) =>
        text(root(state).stream?.url));
    const initializing = useSelector((state: ReduxState) =>
        state.autonaState.initializing);
    const status = useSelector((state: ReduxState) =>
        state.websocketInfo.status);
    const playerDb = useSelector((state: ReduxState) =>
        state.autonaPlayers.players);
    const players = React.useMemo(
        () => Object.values(playerDb ?? {}) as AutonaPlayerDbEntry[],
        [playerDb]);
    // Counts the database's changes; the list itself is read when a name
    // field needs it (playerDb.ts).
    const playersVersion = useSelector((state: ReduxState) =>
        state.autonaPlayers.version);

    const [format, setFormat] = React.useState<BattleFormat | null>(null);
    // The two reads that fail the page, kept apart: the success of one must
    // not clear the other's failure (S4ac-2 F3).
    const [formatFailed, setFormatFailed] = React.useState(false);
    const [charactersFailed, setCharactersFailed] = React.useState(false);
    const loadFailed = formatFailed || charactersFailed;
    // Bumped by the reload button: reads the character list again.
    const [loads, setLoads] = React.useState(0);
    const [pending, setPending] = React.useState<Pending | null>(null);
    const pendingRef = React.useRef(pending);
    pendingRef.current = pending;
    // A board just set to apply immediately: its values as /pending told
    // them, drawn until the state has them (what was waiting can be published
    // after that answer, and the state would show the old values meanwhile).
    const [released, setReleased] = React.useState<{
        board: number; data: Fields; state: unknown} | null>(null);
    // The newest read of a board's pending values failed: for want of the
    // token (the published values are drawn), or else (the last read kept).
    const [pendingError, setPendingError] = React.useState<
        {board: number; token: boolean} | null>(null);
    // Whether board 1 / 2 has edits waiting for 反映, as last told.
    const [dirtyByBoard, setDirtyByBoard] = React.useState<Record<number, boolean>>({});
    const [candidates, setCandidates] = React.useState<Candidates>(NO_CANDIDATES);
    const [postState, setPostState] = React.useState<PostState>("loading");
    const [missing, setMissing] = React.useState<string[] | null>(null);
    const [confirmingReset, setConfirmingReset] = React.useState(false);
    const [confirmingStart, setConfirmingStart] = React.useState(false);
    const [inputVersion, resetInputs] = React.useReducer((n) => n + 1, 0);
    const discarding = React.useRef<number | null>(null);
    const [tab, setTab] = React.useState<ScoreTab>(readTab);
    const chooseTab = React.useCallback((next: ScoreTab) => {
        saveTab(next);
        setTab(next);
    }, []);
    const [setsOpen, setSetsOpen] = React.useState(false);
    const [stationsOpen, setStationsOpen] = React.useState(false);
    // The desktop asked for board `board`'s set selection (S4ab-2) when
    // `after` reads of the format had ended: settled by a later one.
    const [askedSets, setAskedSets] = React.useState<{board: number;
                                                      after: number} | null>(null);
    // How many reads of the format have ended (answered or failed).
    const [formatReads, setFormatReads] = React.useState(0);
    const formatReadsRef = React.useRef(0);
    // board -> whether the operator chose its set's length (or confirmed the
    // kept one).
    const [lengthChosen, setLengthChosen] = React.useState<
        Record<number, boolean>>({});
    const chooseLength = React.useCallback((n: number, chosen: boolean) => {
        setLengthChosen((known) => ((known[n] ?? false) === chosen ? known
            : {...known, [n]: chosen}));
    }, []);

    // A refusal for want of the access token is told once: every write
    // after it is refused too.
    const toldToken = React.useRef(false);
    const mounted = React.useRef(true);
    const serial = useSerialRequests();
    const fail = React.useCallback(() => setCharactersFailed(true), []);
    const characters = useCharacters(codename, loads, fail);
    // The post's text, read ahead: the composer opens in the click.
    const postText = React.useRef("");
    const postMissing = React.useRef<string[]>([]);
    const postReads = React.useRef(0);
    const postTimer = React.useRef<ReturnType<typeof setTimeout> | null>(null);
    // Counted as each write of the board starts and ends (the thumbnail's
    // making aside): the text read ahead is posted only when it was read
    // with none on its way and none made since (the Result page's rule).
    const writesStarted = React.useRef(0);
    const writesEnded = React.useRef(0);
    // What the text read ahead was read for: the state the page had then
    // (postSeen and the player database's version) and the writes made by then. null:
    // none read, or read with a write on its way (it may not have it).
    const postBasis = React.useRef<{seen: string; db: number;
                                    writes: number} | null>(null);
    const postSeenRef = React.useRef("");
    const playersVersionRef = React.useRef(playersVersion);
    playersVersionRef.current = playersVersion;
    // The X post's thumbnail is being made: a click meanwhile is dropped
    // (the Result page's busyMaking()).
    const makingRef = React.useRef(false);
    const [making, setMaking] = React.useState(false);

    React.useEffect(() => {
        mounted.current = true;
        return () => {
            mounted.current = false;
            if (postTimer.current !== null) {
                clearTimeout(postTimer.current);
            }
        };
    }, []);

    React.useEffect(() => {
        const previous = document.title;
        document.title = `Autona ${i18n.t("score_title")}`;
        return () => {
            document.title = previous;
        };
    }, [language]);

    const tellToken = React.useCallback(() => {
        if (!toldToken.current) {
            toldToken.current = true;
            showSnackbar(i18n.t("stream_token_required"), "error");
        }
    }, []);

    // ── which board ──

    const formatRef = React.useRef(format);
    formatRef.current = format;
    const formatReadEnded = React.useCallback(() => {
        formatReadsRef.current += 1;
        setFormatReads(formatReadsRef.current);
    }, []);
    const readFormat = useNoticedRead<BattleFormat>(
        "/api/v1/battle-format",
        (data) => {
            setFormatFailed(false);
            setFormat({format: text(data.format), board: count(data.board, 1),
                       nextBoard: typeof data.nextBoard === "number"
                           ? data.nextBoard : null});
            formatReadEnded();
        },
        (error) => {
            console.error(error);
            if (formatRef.current === null) {
                setFormatFailed(true);
            } else {
                showSnackbar(i18n.t("score_format_failed"), "error");
            }
            formatReadEnded();
        });

    // The desktop's request for a board's set selection: settled once a
    // read of the format started after it has ended (the format may have
    // just been switched: the request names the board of the new one).
    React.useEffect(() => registerScoreSetsReceiver((asked) => {
        setAskedSets({board: asked, after: formatReadsRef.current});
        readFormat();
    }), [readFormat]);

    const board = format?.board ?? 0;
    const boardRef = React.useRef(board);
    boardRef.current = board;
    const held12 = board === 1 || board === 2;
    const nextBoard = format?.nextBoard ?? null;
    const nextBoardRef = React.useRef(nextBoard);
    nextBoardRef.current = nextBoard;
    const preparing = tab === "prepare" && nextBoard !== null;
    // The board the page's fields are of: the tab's.
    const target = preparing ? nextBoard! : board;

    // ── a held board's values ──

    const readPending = useNoticedRead<PendingAnswer>(
        held12 ? `/api/v1/scoreboards/${board}/pending` : null,
        (data) => {
            const n = boardRef.current;
            const before = pendingRef.current;
            // A later answer (the notice's, after the write's) keeps it.
            setReleased((current) => {
                if (data.held) {
                    return null;
                }
                return before?.board === n && before.held
                    ? {board: n, data: fields(data.board),
                       state: liveScoreRef.current?.[String(n)]}
                    : current;
            });
            setPending({board: n, held: Boolean(data.held),
                        canHold: data.canHold === true,
                        dirty: Boolean(data.dirty), data: fields(data.board)});
            setPendingError(null);
            setDirtyByBoard((known) => ({...known,
                                         [n]: Boolean(data.held && data.dirty)}));
        },
        (error) => {
            const n = boardRef.current;
            const status = apiErrorStatus(error);
            const token = status === 401 || status === 403;
            if (token) {
                tellToken();
            } else {
                console.error(error);
            }
            setPendingError({board: n, token});
        });

    // ── the next match, and what both boards follow ──

    const next = useNextMatch(nextBoard, tellToken);
    const readNext = next.read;
    const [liveFollow, readLiveFollow] = useFollow(held12 ? board : null);
    const [nextFollow, readNextFollow] = useFollow(nextBoard);
    const follow = preparing ? nextFollow : liveFollow;
    const readFollow = preparing ? readNextFollow : readLiveFollow;

    // ── the boards not shown (only dirty: their values are not drawn) ──

    // How many `scoreboard_pending` notices of board 1 / 2 have come: a read
    // of the other board is believed only if none came since it started (the
    // notice is the newer word; it carries the dirty flag itself).
    const noticed = React.useRef<Record<number, number>>({1: 0, 2: 0});
    // A notice does not tell of what was waiting before the page was open (or
    // while it was disconnected): read it when a board is shown and on return.
    const readOthers = React.useCallback(() => {
        const shown = boardRef.current;
        if (shown < 1) {
            return;
        }
        [1, 2].filter((n) => n !== shown).forEach((n) => {
            const started = noticed.current[n];
            const live = () => mounted.current && boardRef.current === shown
                && noticed.current[n] === started;
            getWithRetry<Envelope<PendingAnswer>>(
                `/api/v1/scoreboards/${n}/pending`, live).then((body) => {
                if (live()) {
                    setDirtyByBoard((known) => ({
                        ...known,
                        [n]: Boolean(body.data.held && body.data.dirty)}));
                }
            }, (error) => {
                // Nothing is told: the token is the shown board's to ask for.
                if (live()) {
                    console.error(error);
                }
            });
        });
    }, []);
    React.useEffect(() => {
        readOthers();
    }, [board, readOthers]);

    React.useEffect(() => {
        const socket = socketConnection.instance();
        const onFormat = () => readFormat();
        const onPending = (message: unknown) => {
            const notice = fields(message);
            const n = Number(notice.board);
            if (n === 1 || n === 2) {
                noticed.current[n] += 1;
            }
            if (n === boardRef.current) {
                readPending();
            } else if (n === nextBoardRef.current) {
                readNext();
            } else if (n === 1 || n === 2) {
                setDirtyByBoard((known) => ({...known, [n]: Boolean(notice.dirty)}));
            }
        };
        const onFollow = (message: unknown) => {
            const n = Number(fields(message).board);
            if (n === boardRef.current) {
                readLiveFollow();
            } else if (n === nextBoardRef.current) {
                readNextFollow();
            }
        };
        socket.on("battle_format", onFormat);
        socket.on("scoreboard_pending", onPending);
        socket.on("scoreboard_follow", onFollow);
        return () => {
            socket.off("battle_format", onFormat);
            socket.off("scoreboard_pending", onPending);
            socket.off("scoreboard_follow", onFollow);
        };
    }, [readFormat, readPending, readNext, readLiveFollow, readNextFollow]);

    // Back from a lost connection: what was told meanwhile is not known.
    const lastStatus = React.useRef(status);
    React.useEffect(() => {
        const was = lastStatus.current;
        lastStatus.current = status;
        if (status === "connected" && was !== "connected") {
            readFormat();
            readPending();
            readNext();
            readLiveFollow();
            readNextFollow();
            readOthers();
        }
    }, [status, readFormat, readPending, readNext, readLiveFollow,
        readNextFollow, readOthers]);

    const followPoll = follow?.poll ?? null;
    const followSeconds = useSecondsLeft(followPoll, follow?.at ?? 0,
                                         readFollow);

    // Another board shown, or its next match: its own windows. One left open
    // would load into, or reset, the one shown now.
    React.useEffect(() => {
        setSetsOpen(false);
        setStationsOpen(false);
        setConfirmingReset(false);
        setConfirmingStart(false);
    }, [target]);

    // ── the match bar's candidates ──

    const readCandidates = React.useCallback(() => {
        const n = boardRef.current;
        if (n < 1) {
            return;
        }
        apiGetJson<Envelope<Partial<Candidates>>>(
            `/api/v1/match-names/candidates?board=${n}`).then((body) => {
            if (mounted.current && boardRef.current === n) {
                setCandidates({phase: list(body.data?.phase),
                               pool: list(body.data?.pool),
                               match: list(body.data?.match)});
            }
        }, (error) => console.error(error));
    }, []);

    React.useEffect(() => {
        setCandidates(NO_CANDIDATES);
        readCandidates();
    }, [board, readCandidates]);

    // ── what is drawn ──

    const tokenRefused = pendingError?.board === board && pendingError.token;
    const held = held12 && pending?.board === board && pending.held
        && !tokenRefused;
    // The board has a 反映 to switch off (an old answer without it: no).
    const canHold = held12 && pending?.board === board && pending.canHold
        && !tokenRefused;
    // 反映 and 変更を取り消す stay, disabled, while edits apply at once: the
    // switch must not move to where 反映 is clicked.
    const applyShown = held || canHold;
    const heldRef = React.useRef(held);
    heldRef.current = held;
    const published = liveScore?.[String(board)];
    // The match under way, whichever tab is shown.
    const live = held ? pending!.data
        : released?.board === board && released.state === published
            ? released.data : fields(published);
    const drawn = preparing ? fields(next.data) : live;
    // Another set (or board): its length is another question.
    const liveSet = text(live.set_id);
    React.useEffect(() => chooseLength(board, false),
                    [board, liveSet, chooseLength]);
    const nextSet = text(fields(next.data).set_id);
    React.useEffect(() => {
        if (nextBoard !== null) {
            chooseLength(nextBoard, false);
        }
    }, [nextBoard, nextSet, chooseLength]);
    // Not for long: the state may have had them before the answer came.
    React.useEffect(() => {
        if (!released) {
            return undefined;
        }
        const timer = setTimeout(() => setReleased(null), ECHO_GRACE_MS);
        return () => clearTimeout(timer);
    }, [released]);
    const dirty = held && pending!.dirty;
    const pendingSettled = !held12 || pending?.board === board
        || pendingError?.board === board;
    // The newest read failed (not for want of the token): with the values
    // read before still drawn, said beside them; with none, the page stops
    // there and offers to read them again, as for the first load.
    const pendingFailed = pendingError?.board === board && !pendingError.token;
    const pendingNeverRead = pendingFailed && pending?.board !== board;
    const boardPath = `/api/v1/scoreboards/${target}`;
    const livePath = `/api/v1/scoreboards/${board}`;
    // 大会から試合を取得 can be pressed (below): boards 1/2 with a tournament.
    const setsOffered = held12 && text(tournament?.url) !== "";
    // The board is drawn (none of the returns below that wait or fail).
    const shown = format !== null && pendingSettled && !initializing
        && !loadFailed && !pendingNeverRead;

    // The desktop's request (S4ab-2), once the board of a format read after
    // it is drawn: the dialog of that board where the button is offered;
    // another board's (the format switched since), or one without the
    // button, opens nothing -- the page is shown, as asked.
    React.useEffect(() => {
        if (askedSets === null || formatReads <= askedSets.after) {
            return;
        }
        if (loadFailed || pendingNeverRead) {
            // The board could not be read: not kept for a reload by hand,
            // maybe long after.
            setAskedSets(null);
            console.info(`The set selection of board ${askedSets.board} was `
                         + "asked for; the page could not be read");
            return;
        }
        if (!shown) {
            return;
        }
        setAskedSets(null);
        if (askedSets.board !== board) {
            console.info(`The set selection of board ${askedSets.board} was `
                         + `asked for; board ${board} is shown`);
            return;
        }
        if (!setsOffered) {
            console.info(`The set selection of board ${board} was asked for; `
                         + "it has none to offer (no tournament)");
            return;
        }
        // One dialog at a time, as from the button (the station dialog's
        // modal hides it).
        setStationsOpen(false);
        setSetsOpen(true);
    }, [askedSets, shown, formatReads, board, setsOffered, loadFailed,
        pendingNeverRead]);

    // ── the page's own height ──

    // The bar at the bottom, told to what floats over the page (AppShell's
    // status box, the snackbars): they stand above it.
    // 反映 is the match's under way: not where the next one is prepared.
    const barShown = shown && board !== 3 && applyShown && !preparing;
    React.useEffect(() => {
        if (!barShown) {
            return undefined;
        }
        const {style} = document.documentElement;
        style.setProperty("--page-bar-height", `${BAR_HEIGHT}px`);
        // A field the focus moves to is scrolled clear of it.
        style.scrollPaddingBottom = `${BAR_HEIGHT + 8}px`;
        return () => {
            style.removeProperty("--page-bar-height");
            style.scrollPaddingBottom = "";
        };
    }, [barShown]);
    // Room in a team's column to pick the character over the details.
    const theme = useTheme();
    const roomy = useMediaQuery(theme.breakpoints.up(
        theme.breakpoints.values.sm + ROOMY_MORE));

    // ── the X post's text, read ahead ──

    const readPost = React.useCallback(() => {
        const n = boardRef.current;
        if (n < 1) {
            return;
        }
        if (postTimer.current !== null) {
            clearTimeout(postTimer.current);
            postTimer.current = null;
        }
        postReads.current += 1;
        const newest = postReads.current;
        const live = () => mounted.current && postReads.current === newest;
        // Started with a write on its way: not known to have it (read again
        // once the writes end, below).
        const basis = writesStarted.current === writesEnded.current
            ? {seen: postSeenRef.current, db: playersVersionRef.current,
               writes: writesStarted.current}
            : null;
        getWithRetry<Envelope<{text: string; missing: string[]}>>(
            `/api/v1/scoreboards/${n}/post`, live).then((body) => {
            if (live()) {
                postText.current = text(body.data?.text);
                postMissing.current = list(body.data?.missing);
                postBasis.current = basis;
                setPostState("ready");
            }
        }, (error) => {
            if (!live()) {
                return;
            }
            postBasis.current = null;
            // It has handles from the player database, which a page opened
            // without the token does not read.
            const status = apiErrorStatus(error);
            if (status === 401 || status === 403) {
                setPostState("token");
            } else {
                console.error(error);
                setPostState("failed");
            }
        });
    }, []);

    // Read soon: after what it is made of changes, and once the writes end.
    const schedulePost = React.useCallback(() => {
        if (postTimer.current !== null) {
            clearTimeout(postTimer.current);
        }
        postTimer.current = setTimeout(() => {
            postTimer.current = null;
            readPost();
        }, POST_READ_DEBOUNCE_MS);
    }, [readPost]);

    // Whether the text read ahead is the one the server makes now (Qt's
    // PostToX reads it after the field being typed is committed).
    const postKnown = React.useCallback(() => {
        const basis = postBasis.current;
        return basis !== null && basis.seen === postSeenRef.current
            && basis.db === playersVersionRef.current
            && basis.writes === writesStarted.current
            && writesStarted.current === writesEnded.current;
    }, []);

    // ── writes ──

    // A failed request told: the token once, else what `refusal` makes of
    // its status and code (or the generic failure).
    const report = React.useCallback((error: unknown, refusal?: Refusal) => {
        console.error(error);
        const status = apiErrorStatus(error);
        if (status === 401 || status === 403) {
            tellToken();
            return;
        }
        const message = refusal ? refusal(status, apiErrorCode(error))
            : i18n.t("request_failed");
        if (message) {
            showSnackbar(message, "error");
        }
    }, [tellToken]);

    // `counted`: a write of the board, which the post's text may be made
    // of (all but the thumbnail's making).
    const write = React.useCallback(<T,>(request: () => Promise<T>,
                                         refusal?: Refusal, counted = true) => {
        if (counted) {
            writesStarted.current += 1;
        }
        return serial(request).catch((error: unknown) => {
            report(error, refusal);
            throw error;
        }).finally(() => {
            if (!counted) {
                return;
            }
            writesEnded.current += 1;
            if (mounted.current
                    && writesStarted.current === writesEnded.current) {
                schedulePost();
            }
        });
    }, [serial, report, schedulePost]);

    // What the board is now, read in the write queue (after the writes
    // before it): the live values of a held board or of the next match's (it
    // has no others), else the published state.
    const readLive = React.useCallback(async (path: string): Promise<Fields> => {
        if (heldRef.current || preparing) {
            const answer = await apiGetJson<Envelope<{board?: unknown}>>(
                `${path}/pending`, WRITE_OPTIONS);
            return fields(answer.data?.board);
        }
        const answer = await apiGetJson<Envelope<unknown>>(path, WRITE_OPTIONS);
        return fields(answer.data);
    }, [preparing]);

    // Fire and forget: what it came to has been told.
    const run = React.useCallback(<T,>(request: () => Promise<T>,
                                       refusal?: Refusal) => {
        write(request, refusal).catch(() => undefined);
    }, [write]);

    const fieldRefusal: Refusal = React.useCallback((status, code) => {
        if (status === 409 && code === "NOT_READY") {
            return i18n.t("top8_countries_not_ready");
        }
        return status === 400 ? i18n.t("top8_pick_refused")
            : i18n.t("request_failed");
    }, []);

    const reloadCharacters = characters.reload;
    const characterRefusal: Refusal = React.useCallback((status, code) => {
        if (status === 409 && code === "CONFLICT") {
            reloadCharacters();
            return i18n.t("top8_pick_other_game");
        }
        return status === 400 ? i18n.t("top8_pick_refused")
            : i18n.t("request_failed");
    }, [reloadCharacters]);

    const actions: PlayerActions = React.useMemo(() => ({
        sendFields: (team: number, slot: number, sent: PlayerFieldsSent) =>
            write(() => apiPatch(
                `${boardPath}/teams/${team}/players/${slot}/fields`, sent,
                WRITE_OPTIONS), fieldRefusal),
        sendCharacter: (team: number, slot: number, row: number,
                        sent: CharacterSent) =>
            write(() => apiPatch(
                `${boardPath}/teams/${team}/players/${slot}/characters/${row}`,
                sent, WRITE_OPTIONS), characterRefusal),
        // :load names the set's team: after a swap, the state team the card
        // is in is the other one (read as the request goes). Its 404s share
        // the code NOT_FOUND (a record not in the database, a slot the team
        // does not have): the slot is looked for in the same read first.
        load: (team: number, slot: number, player: AutonaPlayerDbEntry) =>
            write(async () => {
                const live = await readLive(boardPath);
                const slots = fields(fields(fields(live.team)[String(team)])
                    .player);
                if (!(String(slot) in slots)) {
                    throw Object.assign(new Error(`no slot ${team}/${slot}`),
                                        {status: 404, code: NO_SLOT});
                }
                const setTeam = live.swapped === true ? 3 - team : team;
                return apiPost(
                    `${boardPath}/teams/${setTeam}/players/${slot}:load`,
                    loadBody(player), WRITE_OPTIONS);
            }, (status, code) => {
                if (status !== 404) {
                    return i18n.t("request_failed");
                }
                return code === NO_SLOT ? i18n.t("score_load_no_slot")
                    : i18n.t("score_load_missing");
            }),
        clear: (team: number, slot: number) => run(() => apiPost(
            `${boardPath}/teams/${team}/players/${slot}:clear`,
            {confirm: true}, WRITE_OPTIONS)),
        move: (team: number, first: number, second: number) => {
            leaveField();
            run(() => apiPost(`${boardPath}/teams/${team}/players:swap`,
                              {first, second}, WRITE_OPTIONS));
        },
    }), [boardPath, write, run, readLive, fieldRefusal, characterRefusal]);

    const sendMatch = React.useCallback((key: string, value: string) => write(
        () => apiPatch(board === 3 ? `${boardPath}/set` : `${boardPath}/match`,
                       {[key]: value}, WRITE_OPTIONS)), [board, boardPath, write]);
    const sendBestOf = React.useCallback((value: number) => write(
        () => apiPatch(`${boardPath}/match`, {bestOf: value}, WRITE_OPTIONS)),
        [boardPath, write]);
    const sendTeamName = React.useCallback((team: number, value: string) =>
        write(() => apiPatch(`${boardPath}/set`, {teamName: {team, value}},
                             WRITE_OPTIONS)), [boardPath, write]);
    const sendLosers = React.useCallback((team: number, value: boolean) =>
        write(() => apiPatch(`${boardPath}/set`, {losers: {team, value}},
                             WRITE_OPTIONS)), [boardPath, write]);
    const sendPlayers = React.useCallback((value: number) => write(
        () => apiPatch(`${boardPath}/set`, {players: value}, WRITE_OPTIONS)),
        [boardPath, write]);
    const sendColor = React.useCallback((team: number, color: string) => write(
        () => apiPost(`${boardPath}/teams/${team}/color`, {color},
                      WRITE_OPTIONS)), [boardPath, write]);
    const sendMember = React.useCallback(
        (team: number, member: number, sent: MemberSent) => write(
            () => apiPatch(`${boardPath}/teams/${team}/members/${member}`,
                           sent, WRITE_OPTIONS)), [boardPath, write]);
    const sendDisplayName = React.useCallback((value: string) => write(
        () => apiPatch("/api/v1/tournament/info",
                       {displayTournamentName: value}, WRITE_OPTIONS)),
        [write]);
    const sendHideSponsor = React.useCallback((hide: boolean) => write(
        () => apiPatch("/api/v1/display-options", {show_sponsor: !hide},
                       WRITE_OPTIONS)), [write]);
    const [hideSponsor, chooseHideSponsor] = useStateChoice(
        !showSponsor, sendHideSponsor);

    // The apply-immediately switch: queued behind the field being typed, sent
    // as the switch took the focus (no leaveField: it would blur the switch).
    // /pending is read after it (the notice may not reach the page).
    const sendImmediate = React.useCallback((immediate: boolean) =>
        write(() => apiPatch("/api/v1/settings/general",
                             {apply_immediately: immediate},
                             WRITE_OPTIONS)).then(() => {
            if (mounted.current) {
                readPending();
            }
        }), [write, readPending]);
    const [immediate, chooseImmediate] = useStateChoice(!held, sendImmediate);

    const team1 = fields(fields(drawn.team)["1"]);
    const team2 = fields(fields(drawn.team)["2"]);
    const scores: [number, number] = [count(team1.score), count(team2.score)];

    const adjust = React.useCallback((team: number, delta: number) => {
        run(() => apiPost(`${boardPath}/teams/${team}/score:adjust`, {delta},
                          WRITE_OPTIONS));
    }, [boardPath, run]);
    // score:set takes both: the other team's as it is when the write goes
    // (read in the queue), not as drawn -- the Qt score field writes its own
    // team only (S4x), and another writer may have changed the other.
    const setScore = React.useCallback((team: number, value: number) =>
        write(async () => {
            const live = await readLive(boardPath);
            const other = count(fields(fields(live.team)[String(3 - team)])
                .score);
            return apiPost(`${boardPath}/score:set`,
                           team === 1 ? {team1: value, team2: other}
                               : {team1: other, team2: value},
                           WRITE_OPTIONS);
        }), [boardPath, write, readLive]);
    const resetScore = React.useCallback(() => {
        run(() => apiPost(`${boardPath}/score:reset`, {}, WRITE_OPTIONS));
    }, [boardPath, run]);
    const swap = React.useCallback(() => {
        leaveField();
        run(() => apiPost(`${boardPath}:swap-teams`, {}, WRITE_OPTIONS));
    }, [boardPath, run]);
    const applyBoard = React.useCallback((n: number) => {
        leaveField();
        run(() => apiPost(`/api/v1/scoreboards/${n}:apply`, {}, WRITE_OPTIONS));
    }, [run]);
    // The prepared match goes on the stream in place of the one under way
    // (the field being typed included), and the page to it. Whether one is
    // prepared is the server's to say: what was just typed may not be told
    // here yet.
    const startMatch = React.useCallback(() => {
        setConfirmingStart(false);
        leaveField();
        write(() => apiPost(`${livePath}:start-next`, {}, WRITE_OPTIONS),
              (status, code) => i18n.t(
                  status !== 409 ? "request_failed"
                      : code === "NOT_READY" ? "score_start_loading"
                      : "score_start_nothing"))
            .then(() => {
                if (!mounted.current) {
                    return;
                }
                // The length the next match got from this one.
                if (nextBoardRef.current !== null) {
                    chooseLength(nextBoardRef.current, false);
                }
                readPending();
                chooseTab("live");
            }, () => undefined);
    }, [livePath, chooseLength, chooseTab, readPending, write]);
    // What starting it now would cut short or lose is asked about first.
    const startAsks = [
        ...(underWay(live) ? [i18n.t("score_start_under_way", {
            score1: count(fields(fields(live.team)["1"]).score),
            score2: count(fields(fields(live.team)["2"]).score)})] : []),
        ...(dirty ? [i18n.t("score_start_dirty")] : []),
    ];
    const discardChanges = React.useCallback(() => {
        if (discarding.current === board) {
            return;
        }
        discarding.current = board;
        leaveField();
        // A field can be ahead of /pending. Drop its local echo even if
        // the restored value never changed on screen. Flush input cleanup
        // before :discard so it cannot put back an earlier edit.
        if (writesStarted.current !== writesEnded.current) {
            flushSync(resetInputs);
        }
        const finish = () => {
            if (discarding.current === board) {
                discarding.current = null;
            }
            if (boardRef.current === board) {
                readPending();
            }
        };
        write(() => apiPost(`${livePath}:discard`, {confirm: true}, WRITE_OPTIONS))
            .then(finish, finish);
    }, [board, livePath, readPending, write]);

    React.useLayoutEffect(() => registerDiscardReceiver((asked) => {
        if (!desktop || !shown || !held || board !== asked) {
            return false;
        }
        discardChanges();
        return true;
    }), [desktop, shown, held, board, discardChanges]);

    const resetAll = React.useCallback(() => {
        setConfirmingReset(false);
        run(() => apiPost(`${boardPath}:reset-all`, {confirm: true},
                          WRITE_OPTIONS));
    }, [boardPath, run]);

    // The timer row's cancel: the board stops following (the Qt row's
    // StopFollowing(forget=True)); the row goes with the read after it.
    const stopFollow = React.useCallback(() => {
        write(() => apiPost(`${boardPath}:stop-follow`, {}, WRITE_OPTIONS),
              undefined, false).then(readFollow, () => undefined);
    }, [boardPath, write, readFollow]);

    // ── the X post ──

    // Read again soon after what it is made of changes.
    const postSeen = JSON.stringify([board, live, text(tournament?.tournamentName),
                                     text(tournament?.displayTournamentName),
                                     text(tournament?.eventName), streamUrl]);
    postSeenRef.current = postSeen;
    React.useEffect(() => {
        schedulePost();
    }, [postSeen, playersVersion, schedulePost]);

    React.useEffect(() => {
        setPostState("loading");
    }, [board]);

    const readPostAgain = React.useCallback(() => {
        setPostState("loading");
        readPost();
    }, [readPost]);

    React.useEffect(() => {
        const socket = socketConnection.instance();
        socket.on("post_templates_changed", readPostAgain);
        return () => { socket.off("post_templates_changed", readPostAgain); };
    }, [readPostAgain]);

    // One click: the composer opens in it (its permission lasts only that
    // long), with the text read ahead. Boards 1/2 copy the match thumbnail,
    // made now (POST /thumbnail:generate), the clipboard asked in the click
    // for an image still to come. A refusal of the text (something missing)
    // opens nothing and says what, as the Qt button does. A text read before
    // what the click committed, or before the state the page shows, is not
    // posted: it is read again and the operator asked to click once more
    // (the click cannot wait for it).
    const preparePost = React.useCallback(() => {
        if (makingRef.current) {
            return;
        }
        leaveField();
        if (!postKnown()) {
            // A write on its way reads it once the writes end.
            if (writesStarted.current === writesEnded.current) {
                readPost();
            }
            showSnackbar(i18n.t("score_post_reread"), "info");
            return;
        }
        if (postMissing.current.length > 0) {
            setMissing(postMissing.current);
            return;
        }
        if (!postText.current.trim()) {
            showSnackbar(i18n.t("post_template_empty"), "warning");
            return;
        }
        const n = boardRef.current;
        if (n !== 3 && canCopyImage()) {
            const from = readRender(
                root(autonaStore.getState()).thumbnail?.render).path;
            makingRef.current = true;
            setMaking(true);
            const made = write(
                () => apiPost("/api/v1/thumbnail:generate", {board: n},
                              WRITE_OPTIONS),
                (status) => {
                    if (status === 409) {
                        return i18n.t("score_post_busy");
                    }
                    return status === 503 ? i18n.t("score_post_no_render")
                        : i18n.t("request_failed");
                }, false)
                .then((answer) => {
                    const revision = (JSON.parse(answer) as
                        Envelope<{renderRevision: number}>).data.renderRevision;
                    return endOfRun(revision, from).then(
                        (path) => ({path, revision}));
                })
                .then(({path, revision}) => {
                    if (!path) {
                        const message = templateFailure(revision);
                        showSnackbar(message === null
                            ? i18n.t("score_post_thumbnail_failed")
                            : i18n.t("score_post_thumbnail_failed_template",
                                     {message}), "error");
                        throw new Error("the thumbnail was not made");
                    }
                    return generatedUrl({...IDLE_RENDER, path, revision: 0});
                });
            const settled = () => {
                makingRef.current = false;
                if (mounted.current) {
                    setMaking(false);
                }
            };
            made.then(settled, settled);
            copyOnceMade(made);
        }
        return postText.current;
    }, [write, readPost, postKnown]);

    const postToX = React.useCallback(() => {
        const message = preparePost();
        if (message) {
            window.open(`${X_POST_URL}${encodeURIComponent(message)}`,
                        "_blank", "noopener");
        }
    }, [preparePost]);

    // The desktop opens the composer itself for a native hotkey. Reuse
    // the button's checks and thumbnail, only for the requested board.
    React.useLayoutEffect(() => registerMatchPostReceiver((asked) => {
        if (!desktop || loadFailed || pendingNeverRead) {
            return "";
        }
        if (!shown || board !== asked || postState === "loading") {
            return null;
        }
        return postState === "ready" ? (preparePost() ?? "") : "";
    }), [desktop, loadFailed, pendingNeverRead, shown, board, postState, preparePost]);

    // ── the page ──

    const reload = React.useCallback(() => {
        setFormatFailed(false);
        setCharactersFailed(false);
        setLoads((value) => value + 1);
        readFormat();
    }, [readFormat]);

    const reloadPending = React.useCallback(() => {
        setPendingError(null);
        readPending();
    }, [readPending]);

    // The set and station dialogs, after the page in every return below: they
    // stay mounted through the loading ones (another board shown reads its
    // values first), so what was set in them stays, as in the Qt windows
    // (hidden, not destroyed). Open on boards 1/2 only.
    const dialogs = (
        <>
            <SetDialog
                open={setsOpen && held12}
                board={target}
                write={write}
                onClose={() => setSetsOpen(false)}
                onTrack={() => {
                    setSetsOpen(false);
                    setStationsOpen(true);
                }}
            />
            <StationDialog
                open={stationsOpen && held12}
                board={target}
                write={write}
                onClose={() => setStationsOpen(false)}
            />
        </>
    );

    if (loadFailed || pendingNeverRead) {
        return (
            <>
                <Box component="main" sx={{p: 3}}>
                    <Alert
                        severity="error"
                        action={
                            <Button color="inherit" size="small"
                                    onClick={loadFailed ? reload
                                        : reloadPending}>
                                {i18n.t("score_reload")}
                            </Button>
                        }
                    >
                        {i18n.t("score_load_failed")}
                    </Alert>
                </Box>
                {dialogs}
            </>
        );
    }
    if (!format || !pendingSettled || initializing) {
        return (
            <>
                <Box component="main" sx={{p: 3, display: "flex", gap: 1,
                                           alignItems: "center"}}>
                    <CircularProgress size={20}/>
                    <Typography>{i18n.t("score_loading")}</Typography>
                </Box>
                {dialogs}
            </>
        );
    }

    // Boards 1/2 other than the one shown (both, on the crew board) with
    // edits waiting, as their notices told: offered to apply.
    const otherDirty = [1, 2].filter((n) => n !== board
        && dirtyByBoard[n] === true);
    const slots1 = numbered(team1.player);
    const slots2 = numbered(team2.player);
    const perTeam = Math.max(slots1.length, slots2.length);
    // The Qt board's rule: the team board, or a singles board built with
    // more than one player in team 1.
    const named = board === 2 || slots1.length > 1;
    const crewMembers = count(team1.memberNum, 1);
    const bestOf = count(drawn.best_of);

    // What a held board has and the stream does not is marked. Nothing to
    // compare with (not held, nothing published yet, or the next match, which
    // is not there at all): nothing is.
    const known = held && published && !preparing ? fields(published) : null;
    const changed = (key: string) => known !== null
        && text(drawn[key]) !== text(known[key]);
    const knownTeam = (team: number) => (known === null ? null
        : fields(fields(known.team)[String(team)]));
    const scoreChanged = (team: number) => {
        const shownTeam = knownTeam(team);
        return shownTeam !== null && count(shownTeam.score) !== scores[team - 1];
    };

    // The set loaded brought no length, or the next match has none of its own
    // yet: the board has the match before's, until it is chosen, or this match
    // is under way (a held board: applied; else: has a score).
    const bestOfKept = follow !== null && bestOf > 0
        && follow.bestOfKept === bestOf && !lengthChosen[target]
        && (preparing
            || (held ? text(fields(published).set_id) !== text(drawn.set_id)
                : scores[0] + scores[1] === 0));

    const teamColumn = (team: number, data: Fields, slots: string[]) => {
        const shownTeam = knownTeam(team);
        return (
            <TeamCard team={team} data={data} published={shownTeam}
                      label={board === 2} named={named} sendName={sendTeamName}
                      sendLosers={sendLosers}>
                {slots.map((slot) => (
                    <PlayerCard
                        key={`${target}-${team}-${slot}`}
                        team={team}
                        slot={Number(slot)}
                        slots={slots.length}
                        player={fields(fields(data.player)[slot])}
                        published={shownTeam === null ? null
                            : fields(fields(shownTeam.player)[slot])}
                        showSponsor={showSponsor}
                        picksOutside={roomy && slots.length === 1}
                        players={players}
                        characters={characters}
                        game={codename}
                        actions={actions}
                    />
                ))}
            </TeamCard>
        );
    };

    const matchCard = (
        <Card variant="outlined" component="section"
              aria-label={i18n.t("score_matchup")} data-testid="score-match"
              sx={{
                  p: 1.25,
                  display: "grid", columnGap: {xs: 1, sm: 1.5}, rowGap: 1,
                  // From sm (600 px) up the teams side by side, what decides
                  // the match between them. Below, one under the other: each
                  // score beside its player, or (several players a team) both
                  // over the teams.
                  gridTemplateColumns: {
                      xs: preparing ? "minmax(0, 1fr)"
                          : named ? "minmax(0, 1fr) minmax(0, 1fr)"
                          : "minmax(0, 1fr) 132px",
                      sm: "minmax(0, 1fr) 188px minmax(0, 1fr)",
                  },
                  gridTemplateAreas: {
                      xs: preparing
                          ? '"middle" "bo" "team1" "team2" "tools"'
                          : named
                          ? '"bo bo" "s1 s2" "tools tools" "team1 team1" "team2 team2"'
                          : '"bo bo" "team1 s1" "team2 s2" "tools tools"',
                      sm: '"team1 bo team2" "team1 middle team2" "team1 tools team2"',
                  },
                  gridTemplateRows: {sm: "auto auto 1fr"},
              }}>
            <BestOfField value={bestOf} kept={bestOfKept}
                         changed={known !== null
                             && count(known.best_of) !== bestOf}
                         onConfirm={() => chooseLength(target, true)}
                         send={sendBestOf}/>
            {teamColumn(1, team1, slots1)}
            {teamColumn(2, team2, slots2)}
            {preparing ? (
                <PreparePanel scores={scores}
                              onStart={startAsks.length > 0
                                  ? () => setConfirmingStart(true)
                                  : startMatch}/>
            ) : (
                <ScorePanel
                    scores={scores}
                    changed={[scoreChanged(1), scoreChanged(2)]}
                    bestOf={bestOf}
                    beside={!named}
                    adjust={adjust}
                    set={setScore}
                />
            )}
            <Stack direction={{xs: "row", sm: "column"}} spacing={1}
                   useFlexGap flexWrap={{xs: "wrap", sm: "nowrap"}}
                   sx={{gridArea: "tools"}}>
                <Button variant="outlined" size="small" startIcon={<SwapHoriz/>}
                        sx={{flex: {xs: 1, sm: "none"}, whiteSpace: "nowrap"}}
                        onClick={swap}>
                    {i18n.t("score_swap")}
                </Button>
                <Button variant="outlined" size="small"
                        sx={{flex: {xs: 1, sm: "none"}, whiteSpace: "nowrap"}}
                        onClick={resetScore}>
                    {i18n.t("score_score_reset")}
                </Button>
                {board === 2 && (
                    <RangeField
                        label={i18n.t("score_players_per_team")}
                        value={perTeam}
                        range={[0, 99]}
                        percent={false}
                        step={1}
                        width="100%"
                        send={sendPlayers}
                        sx={{mt: 0.5}}
                    />
                )}
            </Stack>
        </Card>
    );

    const crewCards = (
        <>
            <Stack direction="row" spacing={1} alignItems="center"
                   flexWrap="wrap" useFlexGap sx={{pt: 0.5}}>
                <RangeField
                    label={i18n.t("score_members")}
                    value={crewMembers}
                    range={MEMBER_RANGE}
                    percent={false}
                    step={1}
                    width={120}
                    send={sendPlayers}
                />
                <Box sx={{flex: 1}}/>
                <Button variant="outlined" size="small" onClick={resetScore}>
                    {i18n.t("score_reset_stocks")}
                </Button>
                <Button variant="outlined" size="small" startIcon={<SwapHoriz/>}
                        onClick={swap}>
                    {i18n.t("score_swap")}
                </Button>
            </Stack>
            <Stack direction={{xs: "column", sm: "row"}} spacing={1}>
                {[team1, team2].map((data, index) => (
                    <CrewTeamCard
                        key={index + 1}
                        team={index + 1}
                        data={data}
                        members={crewMembers}
                        sendName={sendTeamName}
                        sendColor={sendColor}
                        sendMember={sendMember}
                    />
                ))}
            </Stack>
        </>
    );

    const page = (
        <Box component="main" sx={{
            display: "flex", flexDirection: "column",
            bgcolor: "background.default",
            minHeight: "calc(100vh - var(--app-top-bar, 0px))",
        }}>
            <Stack key={inputVersion} spacing={1} sx={{flex: 1, p: 1}}>
                {/* Clear of the button that brings a hidden sidebar back. */}
                <Stack direction="row" alignItems="center" spacing={1}
                       sx={{minHeight: 34, pl: "var(--app-corner, 0px)"}}>
                    {board === 3 ? (
                        <Typography variant="h6" component="h2" sx={{flex: 1}}>
                            {i18n.t("score_section")}
                        </Typography>
                    ) : (
                        <>
                        {/* The tabs stand where the heading does. */}
                        <Box component="h2" sx={visuallyHidden}>
                            {i18n.t("score_section")}
                        </Box>
                        <Tabs value={preparing ? "prepare" : "live"}
                              onChange={(_event, next: ScoreTab) =>
                                  chooseTab(next)}
                              aria-label={i18n.t("score_tabs")}
                              sx={{flex: 1, minHeight: 34, minWidth: 0,
                                   "& .MuiTab-root": {
                                       minHeight: 34, py: 0, px: 1.5,
                                       fontSize: 13, letterSpacing: 0,
                                       textTransform: "none",
                                       color: "text.secondary",
                                       "&.Mui-selected": {color: "text.primary"},
                                   }}}>
                            <Tab value="prepare" id="score-tab-prepare"
                                 aria-controls="score-tabpanel"
                                 label={i18n.t("score_tab_prepare")}/>
                            <Tab value="live" id="score-tab-live"
                                 aria-controls="score-tabpanel"
                                 label={i18n.t("score_tab_live")}/>
                        </Tabs>
                        </>
                    )}
                    <MoreMenu
                        items={[
                            // The post is of the match under way.
                            ...(preparing ? []
                                : [{key: "score_post", onPick: postToX,
                                    disabled: postState !== "ready" || making}]),
                            ...(desktop && board !== 3
                                ? [{key: "score_open_browser",
                                    onPick: () => {
                                        window.open(board === 2 ? "/team"
                                            : "/scoreboard",
                                            "_blank", "noopener");
                                    }}] : []),
                            ...(board !== 3
                                ? [{key: preparing ? "score_reset_next"
                                        : "score_reset_all", danger: true,
                                    onPick: () => setConfirmingReset(true)}]
                                : []),
                        ]}
                    />
                </Stack>
                {otherDirty.map((other) => (
                    <Alert
                        key={other}
                        severity="info"
                        action={
                            <Button color="inherit" size="small"
                                    onClick={() => applyBoard(other)}>
                                {i18n.t("score_apply")}
                            </Button>
                        }
                    >
                        {i18n.t("score_other_dirty", {
                            board: i18n.t(`score_board_name_${other}`)})}
                    </Alert>
                ))}
                {(preparing ? next.failed === "other" : pendingFailed) && (
                    <Alert
                        severity="warning"
                        action={
                            <Button color="inherit" size="small"
                                    onClick={preparing ? readNext
                                        : readPending}>
                                {i18n.t("score_reload")}
                            </Button>
                        }
                    >
                        {i18n.t("score_pending_failed")}
                    </Alert>
                )}
                {postState === "token" && (
                    <Typography variant="body2" color="text.secondary">
                        {i18n.t("score_post_token")}
                    </Typography>
                )}
                {postState === "failed" && (
                    <Alert
                        severity="warning"
                        action={
                            <Button color="inherit" size="small"
                                    onClick={readPostAgain}>
                                {i18n.t("score_post_retry")}
                            </Button>
                        }
                    >
                        {i18n.t("score_post_failed")}
                    </Alert>
                )}
                {preparing && next.data === null ? (
                    <Box role="tabpanel" id="score-tabpanel"
                         aria-labelledby="score-tab-prepare" sx={{p: 1}}>
                        {/* A failure of another kind is said above. */}
                        {next.failed === "token"
                            ? i18n.t("stream_token_required")
                            : next.failed === null
                                && <CircularProgress size={20}/>}
                    </Box>
                ) : (
                    // Each board's own inputs: what is typed in one is not
                    // the other's.
                    <React.Fragment key={target}>
                    <Card variant="outlined" component="section"
                          aria-label={i18n.t("score_section")} sx={{p: 1.25}}>
                        <Stack spacing={1}>
                            <Stack direction="row" flexWrap="wrap" useFlexGap
                                   columnGap={1} rowGap={1.25}>
                                {/* In the page (S4ab): wherever it is open, not
                                    only in the desktop's shared view. On both
                                    tabs, and before a tournament is loaded too:
                                    it says then what it needs. */}
                                {held12 && (
                                    <Stack direction="row" alignItems="center"
                                           spacing={1}
                                           sx={{flex: {xs: "1 0 100%",
                                                       sm: setsOffered ? "none"
                                                           : "1 0 100%"}}}>
                                        <Button variant="outlined" size="small"
                                                disabled={!setsOffered}
                                                aria-describedby={setsOffered
                                                    ? undefined
                                                    : "score-open-sets-note"}
                                                sx={{whiteSpace: "nowrap",
                                                     flex: {xs: setsOffered ? 1
                                                                : "none",
                                                            sm: "none"}}}
                                                onClick={() => setSetsOpen(true)}>
                                            {i18n.t("score_open_sets")}
                                        </Button>
                                        {!setsOffered && (
                                            <Typography id="score-open-sets-note"
                                                        variant="caption"
                                                        color="text.secondary"
                                                        sx={{lineHeight: 1.3}}>
                                                {i18n.t("score_open_sets_needs")}
                                            </Typography>
                                        )}
                                    </Stack>
                                )}
                                <MatchField
                                    label={i18n.t("score_match")}
                                    value={text(drawn.match)}
                                    send={(value) => sendMatch("match", value)}
                                    options={candidates.match}
                                    onOpen={readCandidates}
                                    flex="2 1 120px"
                                    changed={changed("match")}
                                />
                                <MatchField
                                    label={i18n.t("score_phase")}
                                    value={text(drawn.phase)}
                                    send={(value) => sendMatch("phase", value)}
                                    options={candidates.phase}
                                    onOpen={readCandidates}
                                    flex="1 1 90px"
                                    changed={changed("phase")}
                                />
                                <MatchField
                                    label={i18n.t("score_pool")}
                                    value={text(drawn.pool)}
                                    send={(value) => sendMatch("pool", value)}
                                    options={candidates.pool}
                                    onOpen={readCandidates}
                                    flex="1 1 90px"
                                    changed={changed("pool")}
                                />
                            </Stack>
                            {/* The Qt board's timer row: shown while the board
                                follows, with or without a tournament. */}
                            {followPoll && (
                                <FollowRow poll={followPoll}
                                           seconds={followSeconds}
                                           onCancel={stopFollow}/>
                            )}
                        </Stack>
                    </Card>

                    {board === 3 ? crewCards : (
                        <Box role="tabpanel" id="score-tabpanel"
                             aria-labelledby={preparing ? "score-tab-prepare"
                                 : "score-tab-live"}>
                            {matchCard}
                        </Box>
                    )}
                    </React.Fragment>
                )}

                <DisplaySettings
                    tournamentName={text(tournament?.tournamentName)}
                    eventName={text(tournament?.eventName)}
                    displayName={text(tournament?.displayTournamentName)}
                    sendDisplayName={sendDisplayName}
                >
                    {board !== 3 && (
                        <FormControlLabel
                            control={
                                <Checkbox
                                    size="small"
                                    checked={hideSponsor}
                                    onChange={(event) =>
                                        chooseHideSponsor(event.target.checked)}
                                />
                            }
                            label={i18n.t("score_hide_sponsor")}
                        />
                    )}
                </DisplaySettings>
            </Stack>
            {barShown && (
                <Stack direction="row" spacing={1} alignItems="center"
                       data-testid="score-bottom"
                       sx={{
                           position: "sticky", zIndex: "appBar",
                           // Over the status line at the bottom of a narrow
                           // window (AppShell's).
                           bottom: "var(--app-status-bar, 0px)",
                           height: BAR_HEIGHT, px: 1, flexShrink: 0,
                           bgcolor: "autona.bgSecondary",
                           borderTop: "1px solid",
                           borderColor: "autona.borderDefault",
                       }}>
                    <Typography variant="body2" color="text.secondary" noWrap
                                data-testid="score-on-air"
                                sx={{flex: 1, minWidth: 0,
                                     visibility: {xs: "hidden", sm: "visible"}}}>
                        {onAir(fields(published))}
                    </Typography>
                    {canHold && (
                        <Tooltip describeChild title={i18n.t(
                            "score_apply_immediately_tooltip")}>
                            <FormControlLabel
                                sx={{mr: 0, whiteSpace: "nowrap"}}
                                control={
                                    <Switch
                                        size="small"
                                        checked={immediate}
                                        onChange={(event) =>
                                            chooseImmediate(
                                                event.target.checked)}
                                    />
                                }
                                label={i18n.t("score_apply_immediately")}
                            />
                        </Tooltip>
                    )}
                    <Button variant="outlined" size="small" disabled={!dirty}
                            sx={{whiteSpace: "nowrap", flexShrink: 0}}
                            title={i18n.t("score_discard_tooltip")}
                            onClick={discardChanges}>
                        {i18n.t("score_discard")}
                    </Button>
                    <Tooltip title={i18n.t("score_apply_tooltip")}>
                        <Box component="span" sx={{flexShrink: 0}}>
                            <Button variant="contained" size="small"
                                    sx={{minWidth: 76}}
                                    disabled={!dirty}
                                    onClick={() => applyBoard(board)}>
                                {i18n.t("score_apply")}
                            </Button>
                        </Box>
                    </Tooltip>
                </Stack>
            )}
            <PostMissingDialog missing={missing} onClose={() => setMissing(null)}/>
            <ConfirmDialog
                open={confirmingReset}
                title={i18n.t(preparing ? "score_reset_next"
                    : "score_reset_all")}
                message={i18n.t(preparing ? "score_reset_next_confirm"
                    : "score_reset_all_confirm")}
                confirm={i18n.t(preparing ? "score_reset_next"
                    : "score_reset_all")}
                onConfirm={resetAll}
                onClose={() => setConfirmingReset(false)}
            />
            <ConfirmDialog
                open={confirmingStart}
                title={i18n.t("score_start_confirm_title")}
                message={startAsks.join(" ")}
                confirm={i18n.t("score_start")}
                onConfirm={startMatch}
                onClose={() => setConfirmingStart(false)}
            />
        </Box>
    );
    return (
        <>
            {page}
            {dialogs}
        </>
    );
}

// A side of the match: its team's name, else its players'.
function sideName(team: Fields): string {
    const players = fields(team.player);
    return text(team.teamName)
        || numbered(players).map((slot) => text(fields(players[slot]).name))
            .filter(Boolean).join(" / ")
        || i18n.t("score_no_name");
}

// What the stream shows now, in a line.
function onAir(board: Fields): string {
    const [first, second] = ["1", "2"].map((team) =>
        fields(fields(board.team)[team]));
    const bestOf = count(board.best_of);
    return i18n.t("score_on_air", {
        interpolation: {escapeValue: false},
        match: `${sideName(first)} ${count(first.score)} - `
            + `${count(second.score)} ${sideName(second)}`
            + (bestOf > 0 ? `  BO${bestOf}` : "")});
}

interface MenuEntry {
    // Its label's i18n key.
    key: string;
    onPick: () => void;
    disabled?: boolean;
    danger?: boolean;
}

// What is not needed match by match, behind one button.
function MoreMenu({items}: {items: MenuEntry[]}) {
    const [anchor, setAnchor] = React.useState<HTMLElement | null>(null);
    const id = React.useId();
    return (
        <>
            <Button variant="outlined" size="small" endIcon={<ExpandMore/>}
                    sx={{flexShrink: 0}}
                    id={`${id}-button`} aria-haspopup="menu"
                    aria-expanded={anchor !== null}
                    aria-controls={anchor !== null ? `${id}-menu` : undefined}
                    onClick={(event) => setAnchor(event.currentTarget)}>
                {i18n.t("score_more")}
            </Button>
            <Menu id={`${id}-menu`} anchorEl={anchor} open={anchor !== null}
                  slotProps={{list: {"aria-labelledby": `${id}-button`}}}
                  onClose={() => setAnchor(null)}
                  anchorOrigin={{vertical: "bottom", horizontal: "right"}}
                  transformOrigin={{vertical: "top", horizontal: "right"}}>
                {items.map(({key, onPick, disabled, danger}) => (
                    <MenuItem key={key} disabled={disabled} dense
                              sx={danger ? {color: "error.main"} : undefined}
                              onClick={() => {
                                  setAnchor(null);
                                  onPick();
                              }}>
                        {i18n.t(key)}
                    </MenuItem>
                ))}
            </Menu>
        </>
    );
}

// The tournament's name on the stream and what the overlays show: set once an
// event, so closed. The heading has the name in force.
function DisplaySettings({tournamentName, eventName, displayName,
                          sendDisplayName, children}: {
    tournamentName: string;
    eventName: string;
    displayName: string;
    sendDisplayName: (value: string) => unknown;
    children: React.ReactNode;
}) {
    const [open, setOpen] = React.useState(false);
    const id = "score-display-settings";
    return (
        <Box>
            <Stack direction="row" alignItems="center" spacing={1}>
                <ExpandButton open={open} controls={id}
                              onToggle={() => setOpen((value) => !value)}>
                    {i18n.t("score_settings")}
                </ExpandButton>
                <Typography variant="body2" color="text.secondary" noWrap>
                    {displayName || tournamentName}
                </Typography>
            </Stack>
            <Collapse in={open} unmountOnExit>
                <Stack id={id} spacing={1} sx={{pt: 1}}>
                    {(tournamentName || eventName) && (
                        <Typography variant="body2" color="text.secondary">
                            {[tournamentName && i18n.t("score_tournament",
                                                       {name: tournamentName}),
                              eventName && i18n.t("score_event",
                                                  {name: eventName})]
                                .filter(Boolean).join("　")}
                        </Typography>
                    )}
                    <StateLine
                        label={i18n.t("score_display_name")}
                        value={displayName}
                        send={sendDisplayName}
                    />
                    {children}
                </Stack>
            </Collapse>
        </Box>
    );
}

// The clipboard is asked now for what `made` is going to be (in the
// click). A failure of the making is told by the making.
function copyOnceMade(made: Promise<string>) {
    let ended = false;
    const end = () => {
        ended = true;
    };
    made.then(end, end);
    copyImageOnceMade(made).then(
        () => showSnackbar(i18n.t("score_post_copied"), "success"),
        (error) => {
            console.error(error);
            const tell = () => showSnackbar(i18n.t("score_post_copy_failed"),
                                            "error");
            if (!ended) {
                tell();
            }
            made.then(tell, () => undefined);
        });
}

export default function ScorePage() {
    return (
        <FeedbackProvider>
            <ScoreContent/>
        </FeedbackProvider>
    );
}
