import React from "react";
import {
    Box,
    Button,
    FormControlLabel,
    Stack,
    Switch,
    ToggleButton,
    ToggleButtonGroup,
    Tooltip,
    Typography,
} from "@mui/material";
import {EventNote} from "@mui/icons-material";
import i18n from "../i18n/config";
import {useStateChoice} from "../PanelShell/useStateChoice";
import {RangeField} from "../ThumbnailPage/Cards";
import {COMPACT_HEIGHT, PLAYER_COLORS} from "../themes";

// The middle of the SCORE page's match card (boards 1/2), between the two
// teams: BEST OF, and under it what the tab in force puts there -- the scores
// and 反映 ("In match") or the note that the next match is being prepared.

// ── the tabs ──

// Both show the same page but for the note / the scores.
export type ScoreTab = "prepare" | "live";

// The tab shown last, for the browser tab's session: the page goes when
// another panel is opened and comes back to it.
export const TAB_KEY = "autona.score.tab";

export function readTab(): ScoreTab {
    try {
        return window.sessionStorage.getItem(TAB_KEY) === "prepare"
            ? "prepare" : "live";
    } catch {
        return "live";
    }
}

export function saveTab(tab: ScoreTab) {
    try {
        window.sessionStorage.setItem(TAB_KEY, tab);
    } catch {
        // No storage: kept for this page only.
    }
}

// ── what the fields share ──

// The frame of a field whose value the stream does not show yet.
export const CHANGED_SX = {
    "& .MuiOutlinedInput-root:not(.Mui-focused):not(.Mui-error) .MuiOutlinedInput-notchedOutline": {
        borderColor: "warning.main",
    },
    "& .MuiInputLabel-root:not(.Mui-focused):not(.Mui-error)": {
        color: "warning.main",
    },
} as const;

export const changedSx = (changed?: boolean) => (changed ? CHANGED_SX : {});

// The height of a team column's heading: the scores beside the names (one
// player a team, below sm) start under it.
export const TEAM_HEAD_HEIGHT = 27;

// The wins that take a best of `bestOf`; core's score.{n}.first_to.
export function firstTo(bestOf: number): number {
    return Math.ceil(bestOf / 2);
}

// ── BEST OF ──

const BEST_OF_RANGE: [number, number] = [0, 99];
const CHOICES = [0, 3, 5];
const OTHER = "other";

// None ("-": the overlays draw no games and nothing ends the match), 3, 5, or
// a number typed in the place of "other". A set loaded without its own keeps
// the match before's (`kept`), said in yellow beside it. A press of the length
// already chosen confirms a kept one, as another one does once it is taken
// (`onConfirm`). `changed`: the stream has another. In one line below sm, in
// two in the match card's middle column from sm up.
export function BestOfField({value, kept, changed, onConfirm, send}: {
    value: number;
    kept: boolean;
    changed: boolean;
    onConfirm: () => void;
    send: (value: number) => Promise<unknown>;
}) {
    const [shown, choose] = useStateChoice(value, (next) =>
        send(next).then(onConfirm));
    // "Other" was pressed, or its field is in use: open until it is left.
    const [typing, setTyping] = React.useState(false);
    const field = React.useRef<HTMLDivElement>(null);
    React.useEffect(() => {
        if (typing) {
            const input = field.current?.querySelector("input");
            input?.focus();
            input?.select();
        }
    }, [typing]);
    const other = typing || !CHOICES.includes(shown);
    // Not said of a choice on its way.
    const stillKept = kept && shown === value;
    const framed = stillKept || changed || shown !== value;
    const statusId = React.useId();

    return (
        <Box sx={{
            gridArea: "bo", minWidth: 0,
            display: "grid", alignItems: "center", columnGap: 1, rowGap: 0.5,
            gridTemplateColumns: {xs: "auto auto minmax(0, 1fr)",
                                  sm: "auto minmax(0, 1fr)"},
            gridTemplateAreas: {xs: '"label choices status"',
                                sm: '"label status" "choices choices"'},
        }}>
            <Typography variant="body2" sx={{gridArea: "label", fontWeight: 700}}>
                {i18n.t("score_best_of")}
            </Typography>
            <ToggleButtonGroup
                exclusive
                size="small"
                aria-label={i18n.t("score_best_of")}
                aria-describedby={statusId}
                value={other ? OTHER : shown}
                onChange={(_event, next: number | typeof OTHER | null) => {
                    if (next === null) {
                        onConfirm();
                    } else if (next === OTHER) {
                        setTyping(true);
                    } else {
                        choose(next);
                    }
                }}
                sx={{
                    gridArea: "choices",
                    "& .MuiToggleButton-root": {
                        flex: {sm: 1},
                        minWidth: 40,
                        height: COMPACT_HEIGHT,
                        py: 0,
                        fontWeight: 700,
                        color: "text.primary",
                        borderColor: framed ? "warning.main" : "autona.borderDefault",
                        "&.Mui-selected, &.Mui-selected:hover": {
                            bgcolor: "autona.primaryBtnBg",
                            color: "autona.primaryBtnText",
                        },
                    },
                }}
            >
                {CHOICES.map((choice) => (
                    <ToggleButton key={choice} value={choice}
                                  aria-label={choice === 0
                                      ? i18n.t("score_best_of_none")
                                      : i18n.t("score_best_of_n", {n: choice})}>
                        {choice === 0 ? "-" : choice}
                    </ToggleButton>
                ))}
                {other ? (
                    <Box key={OTHER} ref={field}
                         onFocus={() => setTyping(true)}
                         onBlur={() => setTyping(false)}
                         onKeyDown={(event) => {
                             // The length it has, entered again.
                             if (event.key === "Enter"
                                 && (event.target as HTMLInputElement).value
                                     === String(shown)) {
                                 onConfirm();
                             }
                         }}
                         sx={{flex: {sm: 1}, width: {xs: 64, sm: "auto"},
                              ml: "-1px",
                              ...(framed ? CHANGED_SX : {})}}>
                        <RangeField
                            label={i18n.t("score_best_of_other_field")}
                            labelHidden
                            value={shown}
                            range={BEST_OF_RANGE}
                            emptyAs={0}
                            percent={false}
                            step={1}
                            buttons={false}
                            width="100%"
                            send={async (next) => choose(next)}
                            sx={{minWidth: 56, "& .MuiOutlinedInput-root": {
                                borderTopLeftRadius: 0,
                                borderBottomLeftRadius: 0,
                            }}}
                        />
                    </Box>
                ) : (
                    <ToggleButton key={OTHER} value={OTHER}
                                  aria-label={i18n.t("score_best_of_other_field")}>
                        {i18n.t("score_best_of_other")}
                    </ToggleButton>
                )}
            </ToggleButtonGroup>
            <Typography
                id={statusId}
                variant="body2"
                noWrap
                data-testid="score-best-of-status"
                sx={{gridArea: "status", textAlign: {sm: "right"},
                     color: stillKept ? "warning.main" : "text.secondary",
                     fontWeight: stillKept ? 700 : 400}}
            >
                {shown === 0 ? null
                    : stillKept ? i18n.t("score_best_of_kept")
                    : i18n.t("score_first_to", {n: firstTo(shown)})}
            </Typography>
        </Box>
    );
}

// ── the scores ──

export const SCORE_RANGE: [number, number] = [0, 99];
// More wins than this are not drawn as marks.
const MARKS_MAX = 5;

// A team's -1, score and +1: one size and look, an input's height. From sm up
// one over the other, below it in a row beside the team's names.
function ScoreStepper({team, value, changed, bestOf, beside, adjust, set}: {
    team: number;
    value: number;
    changed: boolean;
    bestOf: number;
    beside: boolean;
    adjust: (team: number, delta: number) => void;
    set: (team: number, value: number) => Promise<unknown>;
}) {
    const wins = firstTo(bestOf);
    const color = team === 1 ? PLAYER_COLORS.p1 : PLAYER_COLORS.p2;
    const step = (delta: 1 | -1) => (
        <Button
            variant="outlined"
            aria-label={i18n.t(delta === 1 ? "score_up" : "score_down", {team})}
            onClick={() => adjust(team, delta)}
            sx={{gridArea: delta === 1 ? "up" : "down", minWidth: 0, px: 0}}
        >
            {delta === 1 ? "+1" : "-1"}
        </Button>
    );
    return (
        <Box sx={{
            gridArea: `s${team}`, minWidth: 0,
            mt: {xs: beside ? `${TEAM_HEAD_HEIGHT + 8}px` : 0, sm: 0},
            display: "grid", gap: "4px", alignContent: "start",
            gridTemplateColumns: {xs: "repeat(3, minmax(0, 1fr))",
                                  sm: "minmax(0, 1fr)"},
            gridTemplateAreas: {xs: '"side side side" "down score up" "marks marks marks"',
                                sm: '"up" "score" "down" "marks"'},
        }}>
            {/* In a row of their own, away from the names. */}
            {!beside && (
                <Typography variant="caption" aria-hidden fontWeight={700}
                            sx={{gridArea: "side", textAlign: "center",
                                 display: {sm: "none"}, lineHeight: 1.3,
                                 color: `p${team}color.light`}}>
                    {i18n.t("score_side", {team})}
                </Typography>
            )}
            {step(1)}
            <RangeField
                label={i18n.t("score_score_of", {team})}
                labelHidden
                value={value}
                range={SCORE_RANGE}
                percent={false}
                step={1}
                buttons={false}
                width="100%"
                send={(next) => set(team, next)}
                sx={{gridArea: "score",
                     "& .MuiInputBase-input": {px: 0.5, textAlign: "center",
                                               fontWeight: 700},
                     ...changedSx(changed)}}
            />
            {step(-1)}
            {/* The games to win, the ones won in the team's colour. */}
            <Box aria-hidden sx={{gridArea: "marks", display: "flex",
                                  gap: "4px", height: 6,
                                  justifyContent: "center"}}>
                {wins <= MARKS_MAX && Array.from({length: wins}, (_, index) => (
                    <Box key={index} sx={{
                        width: 14, height: 4, borderRadius: "2px",
                        bgcolor: index < value ? color : "autona.bgQuinary",
                    }}/>
                ))}
            </Box>
        </Box>
    );
}

export function ScorePanel({scores, changed, bestOf, beside, adjust, set}: {
    scores: [number, number];
    // Whether the stream shows another one.
    changed: [boolean, boolean];
    bestOf: number;
    // Below sm: each beside its team's only player, not in a row of their own.
    beside: boolean;
    adjust: (team: number, delta: number) => void;
    set: (team: number, value: number) => Promise<unknown>;
}) {
    return (
        <Box component="section" aria-label={i18n.t("score_scores")}
             // Below sm its two halves are the match card's own cells.
             sx={{gridArea: {sm: "middle"},
                  display: {xs: "contents", sm: "grid"},
                  gridTemplateColumns: "1fr 1fr", gridTemplateAreas: '"s1 s2"',
                  gap: 1}}>
            {([1, 2] as const).map((team) => (
                <ScoreStepper
                    key={team}
                    team={team}
                    value={scores[team - 1]}
                    changed={changed[team - 1]}
                    bestOf={bestOf}
                    beside={beside}
                    adjust={adjust}
                    set={set}
                />
            ))}
        </Box>
    );
}

// ── 反映 ──

// As a bar, with its frame.
const APPLY_BAR_HEIGHT = 44;

// While the bar is held at the window's bottom, what floats there (the
// snackbars) is told to stand above it. `end`: where the bar's own place ends,
// out of sight below while it is held.
function useHeldBar(bar: boolean, end: React.RefObject<HTMLElement | null>) {
    React.useEffect(() => {
        if (!bar || !end.current) {
            return undefined;
        }
        const {style} = document.documentElement;
        // A field the focus moves to is scrolled clear of it.
        style.scrollPaddingBottom = `${APPLY_BAR_HEIGHT + 8}px`;
        const free = () => style.removeProperty("--page-bar-height");
        const observer = new IntersectionObserver((entries) => {
            const {isIntersecting, boundingClientRect} =
                entries[entries.length - 1];
            if (!isIntersecting && boundingClientRect.top > 0) {
                style.setProperty("--page-bar-height",
                                  `${APPLY_BAR_HEIGHT}px`);
            } else {
                free();
            }
        });
        observer.observe(end.current);
        return () => {
            observer.disconnect();
            free();
            style.scrollPaddingBottom = "";
        };
    }, [bar, end]);
}

// What puts the match on the stream, or takes back what is not there yet:
// under the scores, at the foot of the middle column, wherever the window's
// edges are; it stays in sight while longer team columns scroll. `bar` (below
// sm): a row under the match card, at the window's bottom while the match is
// longer than the window.
export function ApplyPanel({bar, onAir, immediate, chooseImmediate, dirty,
                            onDiscard, onApply}: {
    bar: boolean;
    // What the stream shows now (no room for it in the bar).
    onAir: string;
    // 即時反映; null: the board has no such switch.
    immediate: boolean | null;
    chooseImmediate: (on: boolean) => void;
    dirty: boolean;
    onDiscard: () => void;
    onApply: () => void;
}) {
    const end = React.useRef<HTMLDivElement>(null);
    useHeldBar(bar, end);
    return (
        <>
        <Box
            data-testid="score-apply-panel"
            sx={{
                display: "flex", position: "sticky",
                ...(bar ? {
                    alignItems: "center", justifyContent: "flex-end", gap: 1,
                    // Over the status line at the bottom of a narrow window
                    // (AppShell's).
                    bottom: "var(--app-status-bar, 0px)", zIndex: "appBar",
                    height: APPLY_BAR_HEIGHT, mt: 1, px: 1.25,
                    bgcolor: "autona.bgSecondary",
                    border: "1px solid", borderColor: "divider",
                    borderRadius: 1,
                } : {
                    gridArea: "apply", alignSelf: "start",
                    flexDirection: "column", gap: 0.75, pt: 1,
                    top: "calc(var(--app-top-bar, 0px) + 8px)",
                    borderTop: "1px solid", borderColor: "divider",
                }),
            }}
        >
            {immediate !== null && (
                <Tooltip describeChild title={i18n.t(
                    "score_apply_immediately_tooltip")}>
                    <FormControlLabel
                        sx={{mr: bar ? "auto" : 0, whiteSpace: "nowrap"}}
                        control={
                            <Switch
                                size="small"
                                checked={immediate}
                                onChange={(event) =>
                                    chooseImmediate(event.target.checked)}
                            />
                        }
                        label={i18n.t("score_apply_immediately")}
                    />
                </Tooltip>
            )}
            {/* One over the other where the words are too long (English). */}
            <Stack direction="row" spacing={1} useFlexGap
                   flexWrap={bar ? "nowrap" : "wrap"}>
                <Button variant="outlined" size="small" disabled={!dirty}
                        sx={{whiteSpace: "nowrap", flex: "1 0 auto", px: 1}}
                        title={i18n.t("score_discard_tooltip")}
                        onClick={onDiscard}>
                    {i18n.t("score_discard")}
                </Button>
                <Tooltip title={i18n.t("score_apply_tooltip")}>
                    <Box component="span"
                         sx={{flex: "1 0 auto", minWidth: 74}}>
                        <Button variant="contained" size="small" fullWidth
                                sx={{px: 1}} disabled={!dirty}
                                onClick={onApply}>
                            {i18n.t("score_apply")}
                        </Button>
                    </Box>
                </Tooltip>
            </Stack>
            {!bar && (
                <Typography variant="caption" color="text.secondary"
                            data-testid="score-on-air" title={onAir}
                            sx={{display: "-webkit-box", overflow: "hidden",
                                 WebkitLineClamp: 3, WebkitBoxOrient: "vertical",
                                 overflowWrap: "anywhere", lineHeight: 1.4}}>
                    {onAir}
                </Typography>
            )}
        </Box>
        {bar && <Box ref={end} aria-hidden sx={{height: "1px", mt: "-1px"}}/>}
        </>
    );
}

// ── the next match ──

// In the place of the scores while the next match is prepared. `onStart`: put
// it on the stream and go to it. The score a set was loaded with, which the
// tab does not show, is said in its place.
export function PreparePanel({scores, onStart}: {
    scores: [number, number];
    onStart: () => void;
}) {
    const begun = scores[0] + scores[1] > 0;
    return (
        <Box
            component="section"
            aria-label={i18n.t("score_prepare_title")}
            sx={{
                gridArea: "middle", minWidth: 0,
                display: "flex", gap: 1, px: 1, py: {xs: 0.25, sm: 1},
                flexDirection: {xs: "row", sm: "column"},
                flexWrap: {xs: "wrap", sm: "nowrap"},
                alignItems: "center", justifyContent: "center",
                textAlign: {sm: "center"},
                // A draft's look: nothing here is on the stream.
                bgcolor: "autona.bgTertiary",
                border: "1px dashed", borderColor: "autona.textMuted",
                borderRadius: 1,
            }}
        >
            <EventNote fontSize="small"/>
            <Box sx={{flex: {xs: 1, sm: "none"}, minWidth: 0}}>
                <Typography variant="body1" component="h3" fontWeight={700}>
                    {i18n.t("score_prepare_title")}
                </Typography>
                <Typography variant="caption" component="p"
                            data-testid="score-prepare-note"
                            color={begun ? "warning.main" : "text.secondary"}>
                    {begun ? i18n.t("score_prepare_begun",
                                    {score1: scores[0], score2: scores[1]})
                        : i18n.t("score_prepare_note")}
                </Typography>
            </Box>
            <Button variant="contained" size="small" onClick={onStart}>
                {i18n.t("score_start")}
            </Button>
        </Box>
    );
}
