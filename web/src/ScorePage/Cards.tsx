import React from "react";
import {
    Alert,
    Autocomplete,
    Box,
    Button,
    Card,
    CardContent,
    Checkbox,
    Collapse,
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    FormControlLabel,
    IconButton,
    MenuItem,
    Stack,
    TextField,
    Typography,
    createFilterOptions,
} from "@mui/material";
import {
    ArrowDownward,
    ArrowUpward,
    ExpandMore,
    RadioButtonChecked,
    RadioButtonUnchecked,
} from "@mui/icons-material";
import i18n from "../i18n/config";
import {AutonaPlayerDbEntry} from "../backendDataTypes";
import {useFreshPlayers} from "../playerDb";
import {filterPlayers, playerLabel} from "../playerFilter";
import {apiErrorStatus} from "../api";
import {getWithRetry} from "../PanelShell/requests";
import {useStateField} from "../PanelShell/useStateField";
import {useStateChoice} from "../PanelShell/useStateChoice";
import {RangeField} from "../ThumbnailPage/Cards";
import {CharacterSelects, CountryEntry, CountryField} from "../Top8Page/Cards";
import {
    CharacterPick,
    Characters,
    NO_PICK,
    characterPick,
    sameValue,
} from "../Top8Page/characterPick";
import {ColorRow} from "../CommentaryPage/SideCards";
import {TEAM_HEAD_HEIGHT, changedSx} from "./Match";

// The SCORE page's cards (ADR-005 S4aa): the player cards with their details
// (an accordion in the card), the team columns and the crew board's (what is
// between the teams is Match.tsx's). They render the board as the page draws it (the
// unapplied values of a held board, else the state) and hand every edit to
// the page, which writes it through /api/v1. Every choice goes as an
// identifier -- a country or region code, a character's en_name and skin
// row, a variant's en_name -- and core builds the value (PlayerService).

export type Fields = Record<string, unknown>;

export function fields(value: unknown): Fields {
    return value && typeof value === "object" && !Array.isArray(value)
        ? value as Fields : {};
}

export function text(value: unknown): string {
    if (typeof value === "string") {
        return value;
    }
    return typeof value === "number" ? String(value) : "";
}

export function count(value: unknown, fallback = 0): number {
    const number = typeof value === "number" ? value : Number(value);
    return Number.isFinite(number) ? number : fallback;
}

// The keys of a team's player (or a slot's character) object, in order.
export function numbered(value: unknown): string[] {
    return Object.keys(fields(value))
        .filter((key) => /^\d+$/.test(key))
        .sort((a, b) => Number(a) - Number(b));
}

// The limits of what a field takes (S4z: PUT /players' rule, which PATCH
// .../fields checks): one line of up to 256 characters, the note up to 4096
// with its line breaks. Kept by the inputs, so a refusal is not the way the
// operator learns them.
export const LINE_MAX = 256;
export const NOTE_MAX = 4096;

// The seeds the seed field takes: 0 (no seed, an empty field) to the Qt
// card's spin box's maximum. Equal to PlayerService.SEED_MAX
// (tests/test_api_v1_score_fields.py).
export const SEED_MAX = 100000;
const SEED_RANGE: [number, number] = [0, SEED_MAX];

type InputChange = React.ChangeEvent<HTMLInputElement>;

// PATCH .../players/{p}/fields: v1's names for the card's fields.
export interface PlayerFieldsSent {
    prefix?: string;
    gamerTag?: string;
    name?: string;
    twitter?: string;
    custom_textbox?: string;
    country_code?: string;
    state_code?: string;
    seed?: number;
}

// PATCH .../players/{p}/characters/{row}, with the codename of the game whose
// list it was picked on (409 CONFLICT when that is not the game loaded).
export interface CharacterSent {
    en_name?: string;
    skin?: number;
    variant?: string | null;
    game: string;
}

// What a player card asks the page for.
export interface PlayerActions {
    sendFields: (team: number, slot: number,
                 sent: PlayerFieldsSent) => Promise<unknown>;
    sendCharacter: (team: number, slot: number, row: number,
                    sent: CharacterSent) => Promise<unknown>;
    load: (team: number, slot: number,
           player: AutonaPlayerDbEntry) => Promise<unknown>;
    clear: (team: number, slot: number) => void;
    move: (team: number, first: number, second: number) => void;
}

// The character list of the state's game (Top8Page's useCharacters).
export interface CharacterList {
    list: Characters | null;
    failed: boolean;
    reload: () => void;
}

// A text field of the board: the state's (or the held board's) value, what is
// typed sent as useStateField sends it.
// `changed`: the stream does not show this value yet.
export function StateLine({label, value, send, multiline, flex, placeholder,
                           changed}: {
    label: string;
    value: string;
    send: (value: string) => unknown;
    multiline?: boolean;
    flex?: string;
    placeholder?: string;
    changed?: boolean;
}) {
    // The controls are for fields with suggestions.
    const {pick, replace, ...field} = useStateField(value, send);
    return (
        <TextField
            size="small"
            label={label}
            placeholder={placeholder}
            {...field}
            multiline={multiline}
            minRows={multiline ? 2 : undefined}
            slotProps={{htmlInput: {maxLength: multiline ? NOTE_MAX : LINE_MAX}}}
            sx={{flex: flex ?? 1, minWidth: 0, ...changedSx(changed)}}
        />
    );
}

const filterMatchNames = createFilterOptions<string>();

// An editable field with suggestions (the Qt board's editable combos: the
// phase, the pool and the round): a pick is sent at once, typing as any
// field's. `onOpen`: the list is about to show (read it again). The list
// shows every name until something is typed (as the Qt combo's does), then
// the ones that match.
export function MatchField({label, value, send, options, onOpen, flex,
                            changed}: {
    label: string;
    value: string;
    send: (value: string) => unknown;
    options: string[];
    onOpen?: () => void;
    flex: string;
    changed?: boolean;
}) {
    const {pick, replace, ...field} = useStateField(value, send);
    // As NameField's: Enter takes a name the keyboard moved to only (the
    // mouse highlights whatever it passes over); else it leaves the typing,
    // which goes as any field's. A click still picks.
    const highlightedBy = React.useRef<string | null>(null);
    const [typed, setTyped] = React.useState(false);
    return (
        <Autocomplete<string, false, true, true>
            freeSolo
            disableClearable
            openOnFocus
            size="small"
            sx={{flex, minWidth: 0, ...changedSx(changed)}}
            options={options}
            filterOptions={(names, state) => (typed
                ? filterMatchNames(names, state) : names)}
            value={null as unknown as string}
            inputValue={field.value}
            onOpen={(event) => {
                // Opened by typing (the list was closed): it stays filtered.
                if (event.type !== "change" && event.type !== "input") {
                    setTyped(false);
                }
                onOpen?.();
            }}
            onInputChange={(event, _text, reason) => {
                if (reason === "input" && event) {
                    setTyped(true);
                    field.onChange(event as InputChange);
                }
            }}
            onHighlightChange={(_event, _name, reason) => {
                highlightedBy.current = reason;
            }}
            onChange={(event, choice, reason) => {
                if (reason !== "selectOption" || typeof choice !== "string") {
                    return;
                }
                if (event.type === "keydown"
                        && highlightedBy.current !== "keyboard") {
                    return;
                }
                pick(choice);
            }}
            renderInput={(params) => (
                <TextField
                    {...params}
                    label={label}
                    // Merged: the list's own input props stay.
                    slotProps={{htmlInput: {...params.inputProps,
                                            maxLength: LINE_MAX}}}
                    onFocus={field.onFocus}
                    onBlur={field.onBlur}
                    onCompositionStart={field.onCompositionStart}
                    onCompositionEnd={field.onCompositionEnd}
                />
            )}
        />
    );
}

// What POST .../players/{p}:load takes for a candidate: its database key
// (S4z: that record exactly), else -- a row without one -- its tag (the
// first record that has it).
export function loadBody(player: AutonaPlayerDbEntry): {key: string} | {tag: string} {
    return player.prefixed_tag
        ? {key: player.prefixed_tag}
        : {tag: (player.gamerTag ?? "").trim()};
}

// The tag with the player database's suggestions: the Commentary page's
// NameField (S4b decision 16). A pick loads the player into the slot.
function NameField({label, value, send, players, onPick, changed}: {
    label: string;
    value: string;
    send: (value: string) => unknown;
    players: AutonaPlayerDbEntry[];
    onPick: (player: AutonaPlayerDbEntry) => Promise<unknown>;
    changed: boolean;
}) {
    const {pick, replace, ...field} = useStateField(value, send);
    const [focused, setFocused] = React.useState(false);
    useFreshPlayers(focused);
    // How the candidate Enter would take got highlighted: only one the
    // keyboard moved to is taken (the mouse highlights whatever it passes
    // over). A click still picks.
    const highlightedBy = React.useRef<string | null>(null);
    return (
        <Autocomplete<AutonaPlayerDbEntry, false, true, true>
            freeSolo
            disableClearable
            openOnFocus
            size="small"
            // On a line of its own where the tag beside it would squeeze it.
            sx={{flex: "3 1 128px", minWidth: 0, ...changedSx(changed)}}
            options={players}
            filterOptions={filterPlayers}
            getOptionLabel={playerLabel}
            // Nothing stays selected: the field is text, a pick fills it.
            value={null as unknown as AutonaPlayerDbEntry}
            inputValue={field.value}
            onInputChange={(event, _text, reason) => {
                if (reason === "input" && event) {
                    field.onChange(event as InputChange);
                }
            }}
            onHighlightChange={(_event, _player, reason) => {
                highlightedBy.current = reason;
            }}
            onChange={(event, player, reason) => {
                // Enter on typed text ("createOption") is the IME's, not a
                // send.
                if (reason !== "selectOption" || !player
                        || typeof player === "string") {
                    return;
                }
                if (event.type === "keydown"
                        && highlightedBy.current !== "keyboard") {
                    return;
                }
                replace((player.gamerTag ?? "").trim(), onPick(player));
            }}
            renderInput={(params) => (
                <TextField
                    {...params}
                    label={label}
                    slotProps={{htmlInput: {...params.inputProps,
                                            maxLength: LINE_MAX}}}
                    onFocus={() => {
                        setFocused(true);
                        field.onFocus();
                    }}
                    onBlur={() => {
                        setFocused(false);
                        field.onBlur();
                    }}
                    onCompositionStart={field.onCompositionStart}
                    onCompositionEnd={field.onCompositionEnd}
                />
            )}
        />
    );
}

// The heading of what opens under it. `changed`: something in it is not on
// the stream yet.
export function ExpandButton({open, onToggle, controls, changed, children}: {
    open: boolean;
    onToggle: () => void;
    controls: string;
    changed?: boolean;
    children: React.ReactNode;
}) {
    return (
        <Button
            size="small"
            color="inherit"
            onClick={onToggle}
            aria-expanded={open}
            // Not in the page while it is closed.
            aria-controls={open ? controls : undefined}
            endIcon={<ExpandMore sx={{
                transform: open ? "rotate(180deg)" : "none",
                transition: "transform 0.2s",
            }}/>}
            sx={{px: 0.5, minWidth: 0,
                 color: changed ? "warning.main" : "text.secondary"}}
        >
            {children}
        </Button>
    );
}

// ── the player details ──

interface RegionEntry {
    code: string;
    name: string;
}

interface VariantEntry {
    en_name: string;
    name: string;
}

interface Envelope<T> {
    ok: boolean;
    data: T;
}

// A list read each time the details open; null while it is read, or when
// it cannot be (`unavailable` decides which refusals mean "none"). `key`
// names what the list is of (a country's regions, a game's variants): read
// again when it changes, and a list of another key is not shown.
function useOpenRead<T>(path: string | null, key: string, open: boolean,
                        read: (data: unknown) => T,
                        unavailable: (status: number | undefined) => T | null):
        T | null {
    const [value, setValue] = React.useState<{key: string; value: T | null} | null>(null);
    React.useEffect(() => {
        if (!open || path === null) {
            return undefined;
        }
        let live = true;
        getWithRetry<Envelope<unknown>>(path, () => live).then((body) => {
            if (live) {
                setValue({key, value: read(body.data)});
            }
        }, (error) => {
            console.error(error);
            if (live) {
                setValue({key, value: unavailable(apiErrorStatus(error))});
            }
        });
        return () => {
            live = false;
        };
        // `read` / `unavailable` are the caller's constants.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [path, key, open]);
    return value && value.key === key ? value.value : null;
}

function readCountries(data: unknown): CountryEntry[] {
    return Array.isArray(data) ? data as CountryEntry[] : [];
}

// GET /countries/{code}/states: keyed by the region's code (what
// state_code takes), shown as the browser version shows it.
function readRegions(data: unknown): RegionEntry[] {
    return Object.entries(fields(data)).map(([code, value]) => {
        const name = text(fields(value).name);
        return {code, name: name ? `${name} (${code})` : code};
    });
}

// GET /variants: keyed by export name, each with the en_name `variant`
// takes and the name the Qt combo shows.
function readVariants(data: unknown): VariantEntry[] {
    return Object.values(fields(data)).map((value) => {
        const variant = fields(value);
        return {en_name: text(variant.en_name),
                name: text(variant.display_name) || text(variant.en_name)};
    }).filter((variant) => variant.en_name);
}

// Not loaded yet (NOT_READY), or a country without regions (a custom flag:
// 404): nothing to choose from.
function noList<T>(status: number | undefined): T[] | null {
    return status === 409 ? null : [];
}

function RegionField({code, regions, send, changed}: {
    code: string;
    regions: RegionEntry[] | null;
    send: (code: string) => unknown;
    changed: boolean;
}) {
    const [shown, choose] = useStateChoice(code, send);
    const label = i18n.t("score_region");
    const known = (regions ?? []).some((region) => region.code === shown);
    return (
        <TextField
            select
            size="small"
            label={label}
            disabled={regions === null || regions.length === 0}
            slotProps={{select: {displayEmpty: true},
                        inputLabel: {shrink: true}}}
            value={known ? shown : ""}
            onChange={(event) => choose(event.target.value)}
            sx={{flex: 1, minWidth: 0, ...changedSx(changed)}}
        >
            <MenuItem value="">{i18n.t("score_region_none")}</MenuItem>
            {(regions ?? []).map((region) => (
                <MenuItem key={region.code} value={region.code}>
                    {region.name}
                </MenuItem>
            ))}
        </TextField>
    );
}

function VariantField({value, variants, send, label}: {
    value: string;
    variants: VariantEntry[];
    send: (enName: string) => unknown;
    label: string;
}) {
    const [shown, choose] = useStateChoice(value, send);
    const known = variants.some((variant) => variant.en_name === shown);
    return (
        <TextField
            select
            size="small"
            label={label}
            slotProps={{select: {displayEmpty: true},
                        inputLabel: {shrink: true}}}
            value={known ? shown : ""}
            onChange={(event) => choose(event.target.value)}
            sx={{width: 160, flexShrink: 0}}
        >
            <MenuItem value="">{i18n.t("score_variant_none")}</MenuItem>
            {variants.map((variant) => (
                <MenuItem key={variant.en_name} value={variant.en_name}>
                    {variant.name}
                </MenuItem>
            ))}
        </TextField>
    );
}

// `pick` false: the variant alone (the character is picked over the details).
function CharacterRow({row, rows, value, characters, variants, game, send,
                       pick: picks = true}: {
    row: number;
    rows: number;
    // The slot's character[row].
    value: unknown;
    characters: Characters | null;
    variants: VariantEntry[] | null;
    game: string;
    send: (row: number, sent: CharacterSent) => Promise<unknown>;
    pick?: boolean;
}) {
    const pick = React.useMemo(
        () => (characters ? characterPick(value, characters) : NO_PICK),
        [value, characters]);
    const sendPick = React.useCallback(([enName, skin]: CharacterPick) => send(
        row,
        // "" empties the row; another character's first colour unless told.
        enName === null ? {en_name: "", game}
            : {en_name: enName, skin: Math.max(skin, 0), game}),
        [row, send, game]);
    const sendVariant = React.useCallback(
        (enName: string) => send(row, {variant: enName || null, game}),
        [row, send, game]);
    const variant = text(fields(fields(value).variant).en_name);
    const label = rows > 1
        ? i18n.t("score_character_row", {row}) : i18n.t("score_character");
    const offersVariant = variants !== null && variants.length > 0;
    return (
        <Stack direction="row" spacing={1} alignItems="center">
            {picks && (
                <Box sx={{flex: 1, minWidth: 0}}>
                    <CharacterSelects
                        pick={pick}
                        characters={characters}
                        send={sendPick}
                        characterLabel={label}
                        colorLabel={i18n.t("score_color")}
                    />
                </Box>
            )}
            {offersVariant && (
                <VariantField
                    value={variant}
                    variants={variants}
                    send={sendVariant}
                    label={i18n.t("score_variant")}
                />
            )}
        </Stack>
    );
}

// Whether a value of the slot is not the published one (nothing published to
// compare with: not).
function differs(player: Fields, published: Fields | null, key: string) {
    return published !== null
        && !sameValue(player[key] ?? "", published[key] ?? "");
}

// Over the pickers: their list could not be read.
function CharactersFailed({characters}: {characters: CharacterList}) {
    if (!characters.failed) {
        return null;
    }
    return (
        <Alert
            severity="warning"
            action={
                <Button color="inherit" size="small"
                        onClick={characters.reload}>
                    {i18n.t("top8_characters_reload")}
                </Button>
            }
        >
            {i18n.t("top8_characters_unavailable")}
        </Alert>
    );
}

// The slot's characters, one row each.
function CharacterRows({team, slot, player, published, characters, variants,
                        game, actions, pick = true}: {
    team: number;
    slot: number;
    player: Fields;
    published: Fields | null;
    characters: Characters | null;
    variants: VariantEntry[] | null;
    game: string;
    actions: PlayerActions;
    pick?: boolean;
}) {
    const send = React.useCallback(
        (row: number, sent: CharacterSent) =>
            actions.sendCharacter(team, slot, row, sent),
        [actions, team, slot]);
    const rows = numbered(player.character);
    const known = published === null ? null : fields(published.character);
    if (!pick && !variants?.length) {
        return null;
    }
    return (
        <>
            {rows.map((key) => (
                <Box key={key} sx={changedSx(
                    differs(fields(player.character), known, key))}>
                    <CharacterRow
                        row={Number(key)}
                        rows={rows.length}
                        value={fields(player.character)[key]}
                        characters={characters}
                        variants={variants}
                        game={game}
                        send={send}
                        pick={pick}
                    />
                </Box>
            ))}
        </>
    );
}

// What only the details show: their heading says so while they are closed.
const DETAIL_KEYS = ["twitter", "seed", "country", "state", "custom_textbox"];

// The player's details, opened under the name field (an accordion in the
// card). The lists are read only while it is open.
export function PlayerDetails({open, wide, onToggle, team, slot, player,
                               published, picksOutside, characters, game,
                               actions}: {
    open: boolean;
    // A large page: the fields side by side, as far as the card has room.
    wide: boolean;
    onToggle: () => void;
    team: number;
    slot: number;
    player: Fields;
    // The slot as the stream shows it; null: not compared.
    published: Fields | null;
    // The characters are picked in the card, over the details.
    picksOutside: boolean;
    characters: CharacterList;
    game: string;
    actions: PlayerActions;
}) {
    const countries = useOpenRead<CountryEntry[]>(
        "/api/v1/countries", "", open, readCountries, noList);
    const country = text(fields(player.country).code);
    const regions = useOpenRead<RegionEntry[]>(
        country ? `/api/v1/countries/${encodeURIComponent(country)}/states`
            : null,
        country, open, readRegions, noList);
    // Read again for another game (its own list).
    const variants = useOpenRead<VariantEntry[]>(
        "/api/v1/variants", game, open, readVariants, () => []);

    const send = React.useCallback(
        (sent: PlayerFieldsSent) => actions.sendFields(team, slot, sent),
        [actions, team, slot]);
    const seed = count(player.seed);
    const regionId = `score-details-${team}-${slot}`;
    const changed = (key: string) => differs(player, published, key);
    const hiddenChange = DETAIL_KEYS.some(changed)
        || (!picksOutside && changed("character"));

    return (
        <Box>
            <Stack direction="row" alignItems="center"
                   justifyContent="space-between">
                <ExpandButton open={open} onToggle={onToggle}
                              controls={regionId} changed={hiddenChange}>
                    {i18n.t("score_details")}
                </ExpandButton>
                {/* Shown with the details closed too. Edited in them (the
                    seed field). */}
                {seed > 0 && (
                    <Typography variant="body2" color="text.secondary"
                                sx={{flexShrink: 0}}>
                        {i18n.t("score_seed", {seed})}
                    </Typography>
                )}
            </Stack>
            <Collapse in={open} unmountOnExit>
                <Stack id={regionId} spacing={1.25} sx={{pt: 1}}>
                    {/* No real name field: a loaded player still brings it
                        into the state, and PATCH .../fields still takes
                        `name`. */}
                    {/* On a large page side by side, as far as they fit. */}
                    <Stack direction={wide ? "row" : "column"}
                           flexWrap={wide ? "wrap" : "nowrap"} useFlexGap
                           columnGap={1} rowGap={1.25}>
                        <Stack direction="row" spacing={1}
                               sx={{flex: wide ? "1 1 280px" : "none"}}>
                            <StateLine
                                label={i18n.t("score_twitter")}
                                value={text(player.twitter)}
                                send={(value) => send({twitter: value})}
                                changed={changed("twitter")}
                            />
                            {/* Sent on Enter or leaving the field, as the score's:
                                each pause in the typing would be another seed and
                                another upset factor. Empty is no seed (0). */}
                            <RangeField
                                label={i18n.t("score_seed_field")}
                                value={seed}
                                range={SEED_RANGE}
                                percent={false}
                                step={1}
                                width={96}
                                emptyAs={0}
                                sx={changedSx(changed("seed"))}
                                send={(value) => send({seed: value})}
                            />
                        </Stack>
                        <Stack direction={wide ? "row" : "column"}
                               spacing={wide ? 1 : 1.25}
                               sx={{flex: wide ? "2 1 400px" : "none"}}>
                            <Box sx={{flex: 1, minWidth: 0,
                                      ...changedSx(changed("country"))}}>
                                <CountryField
                                    code={country}
                                    countries={countries}
                                    send={(code) => send({country_code: code})}
                                    label={i18n.t("score_country")}
                                />
                            </Box>
                            <RegionField
                                code={text(fields(player.state).code)}
                                regions={country ? regions : []}
                                send={(code) => send({state_code: code})}
                                changed={changed("state")}
                            />
                        </Stack>
                    </Stack>
                    {!picksOutside && <CharactersFailed characters={characters}/>}
                    <CharacterRows
                        team={team}
                        slot={slot}
                        player={player}
                        published={published}
                        characters={characters.list}
                        variants={variants}
                        game={game}
                        actions={actions}
                        pick={!picksOutside}
                    />
                    <Stack direction={wide ? "row" : "column"}
                           spacing={wide ? 1 : 1.25}>
                        <StateLine
                            label={i18n.t("score_note")}
                            value={text(player.custom_textbox)}
                            send={(value) => send({custom_textbox: value})}
                            multiline
                            changed={changed("custom_textbox")}
                        />
                        <Button color="error" size="small"
                                sx={{alignSelf: wide ? "flex-end" : "flex-start"}}
                                onClick={() => actions.clear(team, slot)}>
                            {i18n.t("score_clear_player")}
                        </Button>
                    </Stack>
                </Stack>
            </Collapse>
        </Box>
    );
}

// ── the player card ──

export function PlayerCard({team, slot, slots, player, published, showSponsor,
                            picksOutside, wide, detailsOpen, players, characters,
                            game, actions}: {
    // The state team (the column), and the slot in it.
    team: number;
    slot: number;
    // How many slots the team has (the moves at its ends are disabled; with
    // one, the card has no title and no moves).
    slots: number;
    player: Fields;
    // The slot as the stream shows it; null: not compared.
    published: Fields | null;
    showSponsor: boolean;
    // There is room to pick the character in the card, not in the details.
    picksOutside: boolean;
    // A large page (PlayerDetails).
    wide: boolean;
    // There is room for the details: open until the operator closes them.
    detailsOpen: boolean;
    players: AutonaPlayerDbEntry[];
    characters: CharacterList;
    game: string;
    actions: PlayerActions;
}) {
    // null: as the page has room, until the heading is pressed.
    const [chosen, setChosen] = React.useState<boolean | null>(null);
    const details = chosen ?? detailsOpen;
    const send = React.useCallback(
        (sent: PlayerFieldsSent) => actions.sendFields(team, slot, sent),
        [actions, team, slot]);
    const onPick = React.useCallback(
        (picked: AutonaPlayerDbEntry) => actions.load(team, slot, picked),
        [actions, team, slot]);

    return (
        <Stack component="section" spacing={1}
               aria-label={i18n.t("score_card", {team, slot})}
               sx={slots > 1 ? {pt: 0.5, borderTop: "1px solid",
                                borderColor: "autona.borderDefault"} : {}}>
            {/* The slot's title and its moves: not with one player a team. */}
            {slots > 1 && (
                <Stack direction="row" alignItems="center" spacing={0.5}>
                    <Typography variant="body2" color="text.secondary"
                                sx={{flex: 1}}>
                        {i18n.t("score_player", {slot})}
                    </Typography>
                    <IconButton
                        size="small"
                        aria-label={i18n.t("score_move_up", {team, slot})}
                        disabled={slot <= 1}
                        onClick={() => actions.move(team, slot, slot - 1)}
                    >
                        <ArrowUpward fontSize="small"/>
                    </IconButton>
                    <IconButton
                        size="small"
                        aria-label={i18n.t("score_move_down", {team, slot})}
                        disabled={slot >= slots}
                        onClick={() => actions.move(team, slot, slot + 1)}
                    >
                        <ArrowDownward fontSize="small"/>
                    </IconButton>
                </Stack>
            )}
            <Stack direction="row" flexWrap="wrap" useFlexGap
                   columnGap={1} rowGap={1.25}>
                {showSponsor && (
                    <StateLine
                        label={i18n.t("score_sponsor")}
                        value={text(player.team)}
                        send={(value) => send({prefix: value})}
                        flex="1 1 72px"
                        changed={differs(player, published, "team")}
                    />
                )}
                <NameField
                    label={i18n.t("score_player_name", {team})}
                    value={text(player.name)}
                    send={(value) => send({gamerTag: value})}
                    players={players}
                    onPick={onPick}
                    changed={differs(player, published, "name")}
                />
            </Stack>
            {picksOutside && <CharactersFailed characters={characters}/>}
            {picksOutside && (
                <CharacterRows
                    team={team}
                    slot={slot}
                    player={player}
                    published={published}
                    characters={characters.list}
                    variants={null}
                    game={game}
                    actions={actions}
                />
            )}
            <PlayerDetails
                open={details}
                wide={wide}
                onToggle={() => setChosen(!details)}
                team={team}
                slot={slot}
                player={player}
                published={published}
                picksOutside={picksOutside}
                characters={characters}
                game={game}
                actions={actions}
            />
        </Stack>
    );
}

// ── a team's column (boards 1/2) ──

export function TeamCard({team, data, published, label, named, sendName,
                          sendLosers, children}: {
    team: number;
    data: Fields;
    // The team as the stream shows it; null: not compared.
    published: Fields | null;
    // "TEAM N" over the column (the team board), not "NP".
    label: boolean;
    // The team name shows (the team board, or the singles board built with
    // more than one player a team: the Qt board's rule).
    named: boolean;
    sendName: (team: number, value: string) => Promise<unknown>;
    sendLosers: (team: number, value: boolean) => Promise<unknown>;
    children: React.ReactNode;
}) {
    const [losers, chooseLosers] = useStateChoice(
        Boolean(data.losers),
        React.useCallback((value: boolean) => sendLosers(team, value),
                          [team, sendLosers]));
    const color = `p${team}color`;
    return (
        <Box component="section" aria-label={i18n.t("score_team", {team})}
             sx={{gridArea: `team${team}`, minWidth: 0,
                  borderStyle: "solid", borderColor: `${color}.main`,
                  borderWidth: {xs: "0 0 0 3px", sm: "2px 0 0 0"},
                  pl: {xs: 1, sm: 0}, pt: {xs: 0, sm: 0.5}}}>
            <Stack direction="row" alignItems="center" spacing={1}
                   sx={{minHeight: TEAM_HEAD_HEIGHT, mb: 1}}>
                <Typography variant="body2" fontWeight={700}
                            component={label ? "h3" : "span"}
                            sx={{flex: 1, color: `${color}.light`}}>
                    {i18n.t(label ? "score_team" : "score_side", {team})}
                </Typography>
                <FormControlLabel
                    sx={{mr: 0, color: published !== null
                        && losers !== Boolean(published.losers)
                        ? "warning.main" : undefined}}
                    control={
                        <Checkbox
                            size="small"
                            checked={losers}
                            onChange={(event) =>
                                chooseLosers(event.target.checked)}
                            slotProps={{input: {"aria-label":
                                i18n.t("score_losers_of", {team})}}}
                        />
                    }
                    label={i18n.t("score_losers")}
                />
            </Stack>
            <Stack spacing={1}>
                {named && (
                    <StateLine
                        label={i18n.t("score_team_name")}
                        value={text(data.teamName)}
                        send={(value) => sendName(team, value)}
                        changed={differs(data, published, "teamName")}
                    />
                )}
                {children}
            </Stack>
        </Box>
    );
}

// ── the crew board (board 3) ──

export const MEMBER_RANGE: [number, number] = [1, 9];
export const STOCK_RANGE: [number, number] = [0, 99];

// PATCH .../teams/{t}/members/{m}.
export interface MemberSent {
    name?: string;
    stock?: number;
    active?: boolean;
}

export function CrewTeamCard({team, data, members, sendName, sendColor,
                              sendMember}: {
    team: number;
    data: Fields;
    // How many members both crews show (score.3.team.1.memberNum).
    members: number;
    sendName: (team: number, value: string) => Promise<unknown>;
    sendColor: (team: number, color: string) => Promise<unknown>;
    sendMember: (team: number, member: number,
                 sent: MemberSent) => Promise<unknown>;
}) {
    const active = count(data.activeMember);
    const rows = fields(data.player);
    return (
        <Card variant="outlined" component="section"
              aria-label={i18n.t("score_team", {team})}
              sx={{flex: 1, minWidth: 0}}>
            <CardContent sx={{p: 1.25, "&:last-child": {pb: 1.25}}}>
                <Stack spacing={1}>
                    <Typography variant="subtitle2" component="h3">
                        {i18n.t("score_team", {team})}
                    </Typography>
                    <StateLine
                        label={i18n.t("score_team_name")}
                        placeholder={i18n.t("score_team", {team})}
                        value={text(data.teamName)}
                        send={(value) => sendName(team, value)}
                    />
                    <ColorRow
                        label={i18n.t("score_team_color_of", {team})}
                        value={text(data.color)}
                        send={(color) => sendColor(team, color)}
                    />
                    {Array.from({length: Math.min(members, MEMBER_RANGE[1])},
                                (_value, index) => index + 1).map((member) => {
                        const row = fields(rows[String(member)]);
                        const playing = active === member;
                        return (
                            <Stack key={member} direction="row" spacing={1}
                                   alignItems="center">
                                <Checkbox
                                    icon={<RadioButtonUnchecked/>}
                                    checkedIcon={<RadioButtonChecked/>}
                                    checked={playing}
                                    onChange={(event) => sendMember(
                                        team, member,
                                        {active: event.target.checked})
                                        .catch(() => undefined)}
                                    slotProps={{input: {"aria-label": i18n.t(
                                        "score_playing", {team, member})}}}
                                    sx={{color: "warning.main",
                                         "&.Mui-checked": {color: "warning.main"}}}
                                />
                                <StateLine
                                    label={i18n.t("score_member", {member})}
                                    value={text(row.name)}
                                    send={(value) => sendMember(
                                        team, member, {name: value})}
                                />
                                <RangeField
                                    label={i18n.t("score_stock")}
                                    value={count(row.stock, 3)}
                                    range={STOCK_RANGE}
                                    percent={false}
                                    step={1}
                                    width={88}
                                    send={(value) => sendMember(
                                        team, member, {stock: value})}
                                />
                            </Stack>
                        );
                    })}
                    <Stack direction="row" justifyContent="space-between">
                        <Typography variant="body2">{i18n.t("score_total")}</Typography>
                        <Typography variant="h6" component="p"
                                    aria-label={i18n.t("score_total_of", {team})}>
                            {count(data.score)}
                        </Typography>
                    </Stack>
                </Stack>
            </CardContent>
        </Card>
    );
}

// ── the X post's refusal ──

const MISSING = ["team1", "team2", "round"];

export function PostMissingDialog({missing, onClose}: {
    // GET .../post's `missing`; null: closed.
    missing: string[] | null;
    onClose: () => void;
}) {
    return (
        <Dialog open={missing !== null} onClose={onClose}
                aria-labelledby="score-post-missing">
            <DialogTitle id="score-post-missing">
                {i18n.t("score_post_missing_title")}
            </DialogTitle>
            <DialogContent>
                <Typography gutterBottom>{i18n.t("score_post_missing")}</Typography>
                <Box component="ul" sx={{m: 0, pl: 3}}>
                    {(missing ?? []).map((item) => (
                        <li key={item}>
                            {MISSING.includes(item)
                                ? i18n.t(`score_post_missing_${item}`) : item}
                        </li>
                    ))}
                </Box>
            </DialogContent>
            <DialogActions>
                <Button onClick={onClose}>{i18n.t("close")}</Button>
            </DialogActions>
        </Dialog>
    );
}
