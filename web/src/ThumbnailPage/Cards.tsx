import React from "react";
import {
    Alert,
    Box,
    Button,
    Card,
    CardContent,
    Checkbox,
    CircularProgress,
    FormControl,
    FormControlLabel,
    FormLabel,
    InputAdornment,
    MenuItem,
    Radio,
    RadioGroup,
    Stack,
    TextField,
    Theme,
    Typography,
} from "@mui/material";
import type {SystemStyleObject} from "@mui/system";
import i18n from "../i18n/config";
import {BASE_URL} from "../env";
import {useStateChoice} from "../PanelShell/useStateChoice";
import {canCopyImage, copyImage, copyText} from "../PanelShell/clipboard";
import {IMAGE_UPLOAD_ACCEPT} from "../PanelShell/imageUpload";
import {
    TemplateChoice,
    UnlistedTemplateFolder,
} from "../PanelShell/templatePackages";
import {UnlistedDesigns} from "../CommentaryPage/LayoutCheck";
import {showSnackbar} from "../ScoreboardPage/Feedback";
import {ConfirmDialog} from "../StreamPage/Dialogs";
import PluginActionsMenu, {
    fileNameOf,
} from "../PluginsPage/PluginActionsMenu";
import {
    SpinAdornment,
    clampTo,
    spinFieldSx,
    useNumberGestures,
} from "../NumberSpin";

// The Thumbnail page's cards (ADR-005 S4p), the Qt サムネイル panel's groups:
// the design (template and background), the items shown, the character
// images' placement for the selected game, the preview with the generation,
// and the video title. They draw the page's settings (GET / PATCH
// /api/v1/thumbnail) and thumbnail.render from the state, and ask the page
// to write.

// A game's character image settings (core ThumbnailService.Settings()).
// smooth_scale is kept and not shown (owner's call, S4p).
export interface GameSettings {
    flip_p1: boolean;
    flip_p2: boolean;
    smooth_scale: boolean;
    zoom: number;
    align: {horizontal: number; vertical: number};
}

export type BackgroundSource = "default" | "banner" | "custom";

// GET /api/v1/thumbnail's settings, as every write answers them.
export interface ThumbnailSettings {
    template_id: string;
    background_source: BackgroundSource;
    // The uploaded image's file name ("" none): shown, never sent.
    background_name: string;
    display_phase: boolean;
    use_team_names: boolean;
    use_sponsors: boolean;
    game: Record<string, GameSettings>;
}

// What PATCH /api/v1/thumbnail takes: some of the settings, a game's one
// at a time.
export interface SettingsChange {
    template_id?: string;
    background_source?: BackgroundSource;
    display_phase?: boolean;
    use_team_names?: boolean;
    use_sponsors?: boolean;
    game?: Record<string, {
        flip_p1?: boolean;
        flip_p2?: boolean;
        zoom?: number;
        align?: {horizontal?: number; vertical?: number};
    }>;
}

// One of GET /api/v1/thumbnail's templates. The name is the server's
// (translated by the app); the choices are GET /api/v1/layouts' (ADR-007 T1),
// these only until it answers.
export interface ThumbnailTemplate {
    id: string;
    name: string;
}

export interface ThumbnailGame {
    codename: string;
    name: string;
}

// thumbnail.render: the render lane's last run (core ThumbnailService).
export interface ThumbnailRender {
    status: "idle" | "running" | "done" | "error";
    path: string;
    error: string;
    revision: number;
}

// What a generation of this page's came to (the status line).
export type GenerateResult =
    | {status: "done"; path: string}
    | {status: "error"; error: string};

// The defaults core reads a game with (ThumbnailService
// DEFAULT_GAME_SETTINGS), for a game the settings do not list yet.
export const DEFAULT_GAME_SETTINGS: GameSettings = {
    flip_p1: false,
    flip_p2: true,
    smooth_scale: true,
    zoom: 100,
    align: {horizontal: 50, vertical: 40},
};

// The ranges core takes (ZOOM_RANGE / ALIGN_RANGE).
export const ZOOM_RANGE: [number, number] = [1, 1000];
export const ALIGN_RANGE: [number, number] = [1, 100];

const ERRORS = ["no_game", "no_player", "payload_failed", "render_failed",
                "preview_unavailable", "template_error", "save_failed",
                "cancelled"];

// thumbnail.render.error as words: a code core knows, else the render's
// failure (the code is not a person's to read).
export function errorText(code: string): string {
    return i18n.t(`thumbnail_error_${ERRORS.includes(code)
        ? code : "render_failed"}`);
}

// The newest render as a PNG (GET /api/v1/thumbnail/preview). `v` is the
// run's revision: what the server answers is always the newest, and the
// revision tells the image cache one run from another.
export function previewUrl(revision: number): string {
    return `${BASE_URL}/api/v1/thumbnail/preview?v=${revision}`;
}

// Where a generated thumbnail is served: thumbnail.render.path is relative
// to the app's folder (out/thumbnails/<tags>-vs-<tags>-<time>.png), which the
// server serves as it is. The tags are the operator's: each segment is
// encoded (a "#" or "%" in a name would end or garble the URL).
export function generatedUrl(render: ThumbnailRender): string {
    const path = render.path.replace(/^\.?\//, "").split("/")
        .map(encodeURIComponent).join("/");
    return `${BASE_URL}/${path}?v=${render.revision}`;
}

export function CardFrame({title, children}: {
    title: string;
    children: React.ReactNode;
}) {
    return (
        <Card variant="outlined" component="section" aria-label={title}>
            <CardContent>
                <Stack spacing={1.5}>
                    <Typography variant="subtitle1" component="h2">
                        {title}
                    </Typography>
                    {children}
                </Stack>
            </CardContent>
        </Card>
    );
}

export function Note({children}: {children: React.ReactNode}) {
    return (
        <Typography variant="body2" color="text.secondary">
            {children}
        </Typography>
    );
}

function SettingCheckbox({label, value, send, note}: {
    label: string;
    value: boolean;
    send: (value: boolean) => Promise<unknown>;
    note?: string;
}) {
    const [checked, choose] = useStateChoice(value, send);
    return (
        <Box>
            <FormControlLabel
                control={<Checkbox checked={checked}
                                   onChange={(event) =>
                                       choose(event.target.checked)}/>}
                label={label}
            />
            {note && (
                <Typography variant="caption" color="text.secondary"
                            component="p" sx={{ml: 2.5}}>
                    {note}
                </Typography>
            )}
        </Box>
    );
}

// ── デザイン ─────────────────────────────────────────────────────────────

export function DesignCard({settings, choices, change, upload, unlisted,
                            actions}: {
    settings: ThumbnailSettings;
    // The templates to choose from (GET /api/v1/layouts?kind=thumbnail).
    choices: TemplateChoice[];
    change: (next: SettingsChange) => Promise<unknown>;
    upload: (file: File) => void;
    // The template folders the catalog did not list, with why (ADR-008 D3):
    // under the select, as the design lists show theirs.
    unlisted?: UnlistedTemplateFolder[];
    // Under the select: the layout kit's buttons (ADR-008 D7 R3).
    actions?: React.ReactNode;
}) {
    const [template, chooseTemplate] = useStateChoice(
        settings.template_id, React.useCallback(
            (value: string) => change({template_id: value}), [change]));
    const [source, chooseSource] = useStateChoice(
        settings.background_source, React.useCallback(
            (value: BackgroundSource) => change({background_source: value}),
            [change]));
    const input = React.useRef<HTMLInputElement>(null);
    const name = settings.background_name;

    const pickSource = (value: BackgroundSource) => {
        if (value === "custom" && !name) {
            // No image of the operator's yet: the file picker, from the
            // click (as the Qt panel asked at once). The upload selects
            // "custom" itself; a cancelled picker changes nothing.
            input.current?.click();
            return;
        }
        chooseSource(value);
    };

    return (
        <CardFrame title={i18n.t("thumbnail_design")}>
            <TextField
                select
                size="small"
                label={i18n.t("thumbnail_template")}
                value={choices.some((entry) => entry.id === template)
                    ? template : ""}
                onChange={(event) => chooseTemplate(event.target.value)}
            >
                {choices.map((entry) => (
                    <MenuItem key={entry.id} value={entry.id}>
                        {entry.label}
                    </MenuItem>
                ))}
            </TextField>
            {unlisted && <UnlistedDesigns folders={unlisted}/>}
            {actions}
            <FormControl>
                <FormLabel id="thumbnail-background">
                    {i18n.t("thumbnail_background")}
                </FormLabel>
                <RadioGroup
                    aria-labelledby="thumbnail-background"
                    value={source}
                    onChange={(event) => pickSource(
                        event.target.value as BackgroundSource)}
                >
                    <FormControlLabel value="default" control={<Radio/>}
                                      label={i18n.t("thumbnail_background_default")}/>
                    <FormControlLabel value="banner" control={<Radio/>}
                                      label={i18n.t("thumbnail_background_banner")}/>
                    <FormControlLabel value="custom" control={<Radio/>}
                                      label={i18n.t("thumbnail_background_custom")}/>
                </RadioGroup>
            </FormControl>
            {source === "custom" && (
                <Stack direction="row" spacing={1} alignItems="center"
                       sx={{pl: 2.5}}>
                    <Button variant="outlined" size="small"
                            onClick={() => input.current?.click()}>
                        {i18n.t("thumbnail_background_choose")}
                    </Button>
                    <Typography variant="body2" color="text.secondary"
                                sx={{minWidth: 0, wordBreak: "break-all"}}>
                        {name ? i18n.t("thumbnail_background_file", {name})
                            : i18n.t("thumbnail_background_none")}
                    </Typography>
                </Stack>
            )}
            <input
                ref={input}
                type="file"
                accept={IMAGE_UPLOAD_ACCEPT}
                hidden
                data-testid="thumbnail-background-file"
                onChange={(event) => {
                    const chosen = event.target.files?.[0];
                    // The same file may be chosen again later.
                    event.target.value = "";
                    if (chosen) {
                        upload(chosen);
                    }
                }}
            />
        </CardFrame>
    );
}

// ── 表示する項目 ─────────────────────────────────────────────────────────

export function ItemsCard({settings, change}: {
    settings: ThumbnailSettings;
    change: (next: SettingsChange) => Promise<unknown>;
}) {
    const send = (key: "display_phase" | "use_team_names" | "use_sponsors") =>
        (value: boolean) => change({[key]: value} as SettingsChange);
    return (
        <CardFrame title={i18n.t("thumbnail_items")}>
            <Box>
                <SettingCheckbox label={i18n.t("thumbnail_display_phase")}
                                 value={settings.display_phase}
                                 send={send("display_phase")}/>
                {/* Always shown: the page does not follow the battle format
                    (the Qt panel hid it in 1v1). It only matters where the
                    teams have names. */}
                <SettingCheckbox label={i18n.t("thumbnail_use_team_names")}
                                 value={settings.use_team_names}
                                 send={send("use_team_names")}
                                 note={i18n.t("thumbnail_use_team_names_note")}/>
                <SettingCheckbox label={i18n.t("thumbnail_use_sponsors")}
                                 value={settings.use_sponsors}
                                 send={send("use_sponsors")}/>
            </Box>
        </CardFrame>
    );
}

// ── キャラクター画像の配置 ───────────────────────────────────────────────

// A whole number in [min, max] from what was typed; null otherwise.
export function parseRange(text: string, min: number, max: number): number | null {
    if (!/^\s*\d+\s*$/.test(text)) {
        return null;
    }
    const value = Number(text.trim());
    return value >= min && value <= max ? value : null;
}

// A number is sent once it is confirmed -- Enter, or leaving the field --
// not as it is typed: each pause in the typing was a save and a preview of
// a number on its way ("15" of "150"; S4p review). Out of the range it is
// refused then, aloud, and the field shows the saved value again; emptied,
// it just shows it again. While something typed or moved is not sent, the
// saved value does not overwrite it. A percentage with its range under it, unless
// told otherwise (the Result page's ranks). With a `step`, the arrow keys go up
// and down by it, as a spin box's do, and it is sent as typing is. With
// `emptyAs`, that number is what an empty field stands for (the SCORE page's
// seed: none is 0): it is shown as an empty field, and an emptied field is
// sent as it.
// A field with a `step` also has up and down buttons in it (NumberSpin), a
// vertical drag of the mouse and the wheel while it has the focus. They move
// the number shown -- typed, unsent text included -- and are sent
// SPIN_SEND_MS after the last of them, once: the numbers a held button goes
// through are not seen on the stream (nothing is sent while a button is held,
// the wait starts when it is let go). A drag is sent when it is let go, and
// leaves the field. Enter and leaving send at once, and so does anything
// pressed outside the field. What is not sent yet is not overwritten by the
// state's value, and is sent when the field goes. The sends are counted: while
// one is not answered, the state's value (the answer to an earlier send) is
// not drawn either, and is looked at when the last one is.
export const SPIN_SEND_MS = 300;

// `labelHidden`: the label is the field's name only, not drawn (what stands
// around the field says it). `buttons` false: a `step` without the pair of
// buttons in the field (the SCORE page's scores have their own +1 / -1).
export function RangeField({label, value, range, send, percent = true,
                            width = 150, step, readOnly, emptyAs,
                            labelHidden, buttons = true, sx}: {
    label: string;
    value: number;
    range: [number, number];
    send: (value: number) => Promise<unknown>;
    percent?: boolean;
    width?: number | string;
    step?: number;
    readOnly?: boolean;
    emptyAs?: number;
    labelHidden?: boolean;
    buttons?: boolean;
    sx?: SystemStyleObject<Theme>;
}) {
    const [min, max] = range;
    const shown = (number: number) => (
        number === emptyAs ? "" : String(number));
    const parse = (typed: string) => (
        emptyAs !== undefined && typed.trim() === ""
            ? emptyAs : parseRange(typed, min, max));
    const [text, setText] = React.useState(shown(value));
    // What is shown, as of the last move (state is drawn a render later: moves
    // in a row start from this).
    const textRef = React.useRef(text);
    const show = (next: string) => {
        textRef.current = next;
        setText(next);
    };
    const [input, setInput] = React.useState<HTMLInputElement | null>(null);
    const edited = React.useRef(false);
    // Sends not answered yet: shown meanwhile, not the old value.
    const sending = React.useRef(0);
    // The values of those sends, the last of them, and whether the state's
    // value changed while they were out (and was not drawn).
    const sentValues = React.useRef<number[]>([]);
    const skipped = React.useRef(false);
    // Sent since the value last changed: the saved value is then not what the
    // server has (2 sent as 3, back to 2 before the answer is drawn).
    const sentSinceValue = React.useRef(false);
    const saved = React.useRef(value);
    saved.current = value;
    const wait = React.useRef<ReturnType<typeof setTimeout> | null>(null);
    // A move of the buttons, the wheel or a drag is not sent yet.
    const moved = React.useRef(false);
    // Buttons held down now: nothing is sent until they are let go.
    const held = React.useRef(0);
    const mounted = React.useRef(true);
    // What a drag began from: put back if the drag is cancelled.
    const beforeDrag = React.useRef({text: "", edited: false, moved: false});

    React.useEffect(() => {
        if (sending.current > 0) {
            skipped.current = true;
            return;
        }
        sentSinceValue.current = false;
        if (!edited.current) {
            show(shown(value));
        }
        // `shown` reads `emptyAs`, a constant of the caller's.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [value]);

    const cancelWait = () => {
        if (wait.current !== null) {
            clearTimeout(wait.current);
            wait.current = null;
        }
    };

    // Not while a button is held: its end starts the wait.
    const armWait = () => {
        cancelWait();
        if (held.current === 0 && mounted.current) {
            wait.current = setTimeout(() => confirmNow.current(),
                                      SPIN_SEND_MS);
        }
    };

    // The answers of all the sends are in.
    const settled = () => {
        sending.current -= 1;
        if (sending.current > 0) {
            return;
        }
        const last = sentValues.current[sentValues.current.length - 1];
        const batch = sentValues.current;
        sentValues.current = [];
        if (skipped.current) {
            skipped.current = false;
            // An earlier one of ours: the last one is still to be drawn.
            sentSinceValue.current = saved.current !== last
                && batch.includes(saved.current);
            // A value that is none of ours came meanwhile (the ones of ours
            // are answers on their way): shown now.
            if (!edited.current && saved.current !== last
                && !batch.includes(saved.current)) {
                show(shown(saved.current));
            }
        }
    };

    const confirm = () => {
        cancelWait();
        moved.current = false;
        if (!edited.current) {
            return;
        }
        edited.current = false;
        const typed = textRef.current;
        const number = parse(typed);
        if (number === null) {
            if (typed.trim() !== "") {
                showSnackbar(i18n.t("thumbnail_out_of_range", {min, max}),
                             "error");
            }
            show(shown(saved.current));
            return;
        }
        show(shown(number));
        if (number === saved.current && !sentSinceValue.current) {
            return;
        }
        sending.current += 1;
        sentValues.current.push(number);
        sentSinceValue.current = true;
        send(number).then(settled, () => {
            settled();
            if (sending.current === 0 && !edited.current) {
                show(shown(saved.current));
            }
        });
    };
    const confirmNow = React.useRef(confirm);
    confirmNow.current = confirm;

    // A button or the wheel: shown now, sent after a pause.
    const nudge = (next: number) => {
        show(shown(next));
        edited.current = true;
        moved.current = true;
        armWait();
    };

    const current = () => parse(textRef.current) ?? saved.current;
    const stepBy = (direction: 1 | -1) => {
        nudge(clampTo(current() + direction * (step ?? 1), min, max));
    };

    const movable = Boolean(step) && !readOnly;
    useNumberGestures(input, {
        enabled: movable,
        step: step ?? 1,
        min,
        max,
        current,
        onWheel: nudge,
        onDragStart: () => {
            beforeDrag.current = {text: textRef.current,
                                  edited: edited.current,
                                  moved: moved.current};
            cancelWait();
        },
        onDrag: (next) => {
            show(shown(next));
            edited.current = true;
        },
        onDragEnd: (next) => {
            show(shown(next));
            edited.current = true;
            confirm();
            input?.blur();
        },
        onDragCancel: () => {
            show(beforeDrag.current.text);
            edited.current = beforeDrag.current.edited;
            moved.current = beforeDrag.current.moved;
            if (moved.current) {
                armWait();
            }
        },
    });

    // Read-only meanwhile: what waits is dropped, the saved value shown.
    React.useEffect(() => {
        if (readOnly) {
            cancelWait();
            edited.current = false;
            moved.current = false;
            show(shown(saved.current));
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [readOnly]);

    // Anything pressed outside the field ends the wait: a press of a button
    // does not take the focus, so there is no blur to send on, and what is
    // pressed next (+1, 反映) must come after this number, not before it.
    React.useEffect(() => {
        if (!input) {
            return undefined;
        }
        const flush = (event: Event) => {
            if (moved.current
                && !input.parentElement?.contains(event.target as Node)) {
                confirmNow.current();
            }
        };
        const page = input.ownerDocument;
        page.addEventListener("pointerdown", flush, true);
        page.addEventListener("keydown", flush, true);
        return () => {
            page.removeEventListener("pointerdown", flush, true);
            page.removeEventListener("keydown", flush, true);
        };
    }, [input]);

    // Gone with a move not sent: it is sent.
    React.useEffect(() => {
        mounted.current = true;
        return () => {
            mounted.current = false;
            if (moved.current) {
                confirmNow.current();
            }
        };
    }, []);

    const invalid = text.trim() !== "" && parse(text) === null;
    const at = current();
    return (
        <TextField
            size="small"
            label={labelHidden ? undefined : label}
            error={invalid}
            helperText={percent ? i18n.t("thumbnail_range", {min, max})
                : undefined}
            inputRef={setInput}
            slotProps={{
                htmlInput: {inputMode: "numeric", readOnly,
                            "aria-label": labelHidden ? label : undefined},
                input: percent ? {endAdornment:
                    <InputAdornment position="end">%</InputAdornment>}
                    : step && buttons ? {endAdornment:
                        <SpinAdornment
                            label={label}
                            onStep={stepBy}
                            onPressStart={() => {
                                held.current += 1;
                                cancelWait();
                            }}
                            onPressEnd={() => {
                                held.current = Math.max(0, held.current - 1);
                                if (moved.current) {
                                    armWait();
                                }
                            }}
                            canUp={movable && at < max}
                            canDown={movable && at > min}/>}
                    : undefined,
                // The focus moving to the field's own buttons is not leaving.
                root: {
                    onBlur: (event: React.FocusEvent<HTMLElement>) => {
                        if (event.relatedTarget instanceof Node
                            && event.currentTarget.contains(event.relatedTarget)) {
                            return;
                        }
                        if (edited.current) {
                            confirm();
                        } else if (sending.current === 0) {
                            show(shown(saved.current));
                        }
                    },
                },
            }}
            value={text}
            onChange={(event) => {
                cancelWait();
                moved.current = false;
                show(event.target.value);
                edited.current = true;
            }}
            onKeyDown={(event) => {
                // Not while an IME composes: its Enter confirms the text.
                if (event.key === "Enter" && !event.nativeEvent.isComposing) {
                    confirm();
                } else if (step && !readOnly
                           && (event.key === "ArrowUp"
                               || event.key === "ArrowDown")) {
                    event.preventDefault();
                    cancelWait();
                    moved.current = false;
                    const change = event.key === "ArrowUp" ? step : -step;
                    show(shown(clampTo(current() + change, min, max)));
                    edited.current = true;
                }
            }}
            sx={[{width, flexShrink: 0, ...(step ? spinFieldSx(movable) : {})},
                 sx ?? {}]}
        />
    );
}

// Keyed by the game's codename by its caller: another game's settings
// start afresh.
export function CharactersCard({game, settings, change}: {
    game: ThumbnailGame | null;
    settings: GameSettings | undefined;
    change: (next: SettingsChange) => Promise<unknown>;
}) {
    const title = i18n.t("thumbnail_characters");
    if (!game) {
        return (
            <CardFrame title={title}>
                <Note>{i18n.t("thumbnail_characters_no_game")}</Note>
            </CardFrame>
        );
    }
    return (
        <CardFrame title={title}>
            <CharacterSettings game={game}
                               settings={settings ?? DEFAULT_GAME_SETTINGS}
                               change={change}/>
        </CardFrame>
    );
}

function CharacterSettings({game, settings, change}: {
    game: ThumbnailGame;
    settings: GameSettings;
    change: (next: SettingsChange) => Promise<unknown>;
}) {
    const codename = game.codename;
    const sendGame = React.useCallback(
        (next: NonNullable<SettingsChange["game"]>[string]) =>
            change({game: {[codename]: next}}), [change, codename]);
    const sendZoom = React.useCallback(
        (zoom: number) => sendGame({zoom}), [sendGame]);
    const sendHorizontal = React.useCallback(
        (horizontal: number) => sendGame({align: {horizontal}}), [sendGame]);
    const sendVertical = React.useCallback(
        (vertical: number) => sendGame({align: {vertical}}), [sendGame]);
    return (
        <>
            <Note>
                {i18n.t("thumbnail_characters_game",
                        {game: game.name || codename})}
            </Note>
            <Box>
                <SettingCheckbox label={i18n.t("thumbnail_flip_p1")}
                                 value={settings.flip_p1}
                                 send={(value) => sendGame({flip_p1: value})}/>
                <SettingCheckbox label={i18n.t("thumbnail_flip_p2")}
                                 value={settings.flip_p2}
                                 send={(value) => sendGame({flip_p2: value})}/>
            </Box>
            <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap">
                <RangeField label={i18n.t("thumbnail_zoom")}
                            value={settings.zoom} range={ZOOM_RANGE}
                            send={sendZoom}/>
                <RangeField label={i18n.t("thumbnail_align_horizontal")}
                            value={settings.align.horizontal}
                            range={ALIGN_RANGE} send={sendHorizontal}/>
                <RangeField label={i18n.t("thumbnail_align_vertical")}
                            value={settings.align.vertical}
                            range={ALIGN_RANGE} send={sendVertical}/>
            </Stack>
        </>
    );
}

// ── 既定に戻す ───────────────────────────────────────────────────────────

export function ResetButton({reset}: {reset: () => void}) {
    const [confirming, setConfirming] = React.useState(false);
    return (
        <Box>
            <Button variant="outlined" color="error" size="small"
                    onClick={() => setConfirming(true)}>
                {i18n.t("thumbnail_reset")}
            </Button>
            <ConfirmDialog
                open={confirming}
                title={i18n.t("thumbnail_reset")}
                message={i18n.t("thumbnail_reset_confirm")}
                confirm={i18n.t("thumbnail_reset_yes")}
                onConfirm={() => {
                    setConfirming(false);
                    reset();
                }}
                onClose={() => setConfirming(false)}
            />
        </Box>
    );
}

// ── プレビューと作成 ─────────────────────────────────────────────────────

function generateStatus(generating: boolean,
                        result: GenerateResult | null): string {
    if (generating) {
        return i18n.t("thumbnail_generating");
    }
    if (!result) {
        return "";
    }
    return result.status === "done"
        ? i18n.t("thumbnail_saved", {path: result.path})
        : errorText(result.error);
}

export function PreviewCard({canRender, desktop, render, imageRevision,
                             previewing, previewError, generating, blocked,
                             result, generate, live, liveNote, check}: {
    // False on the headless shell: there is no off-screen view to draw with.
    canRender: boolean;
    desktop: boolean;
    render: ThumbnailRender;
    // The newest run that ended with an image (0: none yet).
    imageRevision: number;
    previewing: boolean;
    // A preview of this page's that failed: its code ("" none).
    previewError: string;
    generating: boolean;
    // No generation is taken now: the page's request awaits its answer, or
    // a background is being uploaded.
    blocked: boolean;
    result: GenerateResult | null;
    generate: () => void;
    // The live preview (a template on template contract 2, ADR-008 D7 R2:
    // the page's DesignPane) in place of the image, and what it does not show.
    live?: React.ReactNode;
    liveNote?: string;
    // The template's errors of a render that failed on them (LayoutCheck).
    check?: React.ReactNode;
}) {
    const [failedRevision, setFailedRevision] = React.useState(0);
    const shown = imageRevision > 0 && failedRevision !== imageRevision;
    const made = Boolean(render.path);
    const url = made ? generatedUrl(render) : "";
    const status = generateStatus(generating, result);
    const imageName = i18n.t("thumbnail_preview_image");

    const copy = () => {
        copyImage(url).then(
            () => showSnackbar(i18n.t("thumbnail_image_copied"), "success"),
            (error) => {
                console.error(error);
                showSnackbar(i18n.t("thumbnail_copy_failed"), "error");
            });
    };

    return (
        <CardFrame title={i18n.t("thumbnail_preview")}>
            {!canRender && (
                <Alert severity="info">
                    {i18n.t(live ? "thumbnail_cannot_render_live"
                                 : "thumbnail_cannot_render")}
                </Alert>
            )}
            {live}
            {live && liveNote && <Note>{liveNote}</Note>}
            {!live && <Box
                sx={{position: "relative", width: "100%", aspectRatio: "16 / 9",
                     display: "flex", alignItems: "center",
                     justifyContent: "center", border: 1,
                     borderColor: "divider", borderRadius: 1,
                     overflow: "hidden", bgcolor: "action.hover"}}
            >
                {shown ? (
                    <Box component="img" alt={imageName}
                         src={previewUrl(imageRevision)}
                         onError={() => setFailedRevision(imageRevision)}
                         sx={{width: "100%", height: "100%",
                              objectFit: "contain"}}/>
                ) : (
                    <Typography variant="body2" color="text.secondary">
                        {imageRevision > 0
                            ? i18n.t("thumbnail_preview_failed_to_show")
                            : i18n.t("thumbnail_preview_none")}
                    </Typography>
                )}
                {previewing && (
                    <Stack direction="row" spacing={1} alignItems="center"
                           sx={{position: "absolute", top: 8, right: 8,
                                px: 1, py: 0.5, borderRadius: 1,
                                bgcolor: "background.paper"}}>
                        <CircularProgress size={16}/>
                        <Typography variant="caption">
                            {i18n.t("thumbnail_previewing")}
                        </Typography>
                    </Stack>
                )}
            </Box>}
            {previewError && (
                <Typography variant="body2" color="error">
                    {errorText(previewError)}
                </Typography>
            )}
            {check}
            <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap"
                   alignItems="center">
                <Button variant="contained"
                        disabled={!canRender || generating || blocked}
                        onClick={generate}>
                    {i18n.t("thumbnail_generate")}
                </Button>
                {/* The generated thumbnail (out/thumbnails), not the preview.
                    An image reaches the clipboard from a secure context only
                    (this PC); a page from another computer over http offers
                    it to open or save instead (a new window of the desktop's
                    view opens in the default browser: AutonaWebPanelHost). */}
                {canCopyImage() ? (
                    <Button variant="outlined" disabled={!made || generating}
                            onClick={copy}>
                        {i18n.t("thumbnail_copy_image")}
                    </Button>
                ) : desktop ? (
                    <Button variant="outlined" disabled>
                        {i18n.t("thumbnail_copy_image")}
                    </Button>
                ) : (
                    <Button variant="outlined" component="a"
                            href={made ? url : undefined}
                            target="_blank" rel="noopener noreferrer"
                            disabled={!made || generating}>
                        {i18n.t("thumbnail_open_image")}
                    </Button>
                )}
                <PluginActionsMenu target="thumbnail_image" blocked={generating}
                                   context={fileNameOf(render.path)}/>
            </Stack>
            {!canCopyImage() && (
                <Note>
                    {desktop ? i18n.t("thumbnail_copy_unavailable")
                        : i18n.t("thumbnail_open_note")}
                </Note>
            )}
            {status && (
                <Typography variant="body2" role="status"
                            color={result?.status === "error" && !generating
                                ? "error" : "text.secondary"}
                            sx={{wordBreak: "break-all"}}>
                    {status}
                </Typography>
            )}
        </CardFrame>
    );
}

// ── 動画タイトル ─────────────────────────────────────────────────────────

// The title core makes of the match (GET /api/v1/thumbnail's videoTitle),
// to copy into the video's page. An edit is the page's alone, not saved:
// a new title replaces the field only while it is the last one made, or
// empty.
export function VideoTitleCard({auto}: {auto: string}) {
    const [text, setText] = React.useState(auto);
    const last = React.useRef(auto);

    React.useEffect(() => {
        const previous = last.current;
        last.current = auto;
        setText((current) => (current === previous || current === ""
            ? auto : current));
    }, [auto]);

    const copy = async () => {
        const title = text.trim();
        if (!title) {
            return;
        }
        if (await copyText(title)) {
            showSnackbar(i18n.t("thumbnail_video_title_copied"), "success");
        } else {
            showSnackbar(i18n.t("thumbnail_copy_failed"), "error");
        }
    };

    return (
        <CardFrame title={i18n.t("thumbnail_video_title")}>
            <Stack direction="row" spacing={1} alignItems="flex-start">
                <TextField
                    size="small"
                    label={i18n.t("thumbnail_video_title_field")}
                    placeholder={i18n.t("thumbnail_video_title_placeholder")}
                    helperText={i18n.t("thumbnail_video_title_note")}
                    value={text}
                    onChange={(event) => setText(event.target.value)}
                    onBlur={() => {
                        // Emptied: the title made of the match again.
                        if (text.trim() === "") {
                            setText(last.current);
                        }
                    }}
                    sx={{flex: 1, minWidth: 0}}
                />
                <Button variant="contained" size="small" onClick={copy}
                        disabled={!text.trim()} sx={{mt: "4px"}}>
                    {i18n.t("thumbnail_video_title_copy")}
                </Button>
            </Stack>
        </CardFrame>
    );
}
