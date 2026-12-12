import React from "react";
import {act, cleanup, fireEvent, render, screen, waitFor, within} from "@testing-library/react";
import {Provider} from "react-redux";
import i18n from "../i18n/config";
import {autonaStore} from "../redux/store";
import {autonaStateSlice} from "../redux/autonaState";
import {BACKEND_PORT} from "../env";
import {PanelShellContext} from "../PanelShell/context";
import {LOAD_ATTEMPTS, LOAD_RETRY_MS} from "../PanelShell/requests";
import DesignPane from "../CommentaryPage/DesignPane";
import BoardPage from "./index";
import socketConnection from "../websocketConnection";

// The Board panel in React (ADR-005 S4s): the design from the scoreboards and
// the Designer projects (GET / PUT /api/v1/layouts/selected/board), the winner
// popup on the preview (the page's own), the feature's colours, the Designer's
// new window and the OBS card (the design's URL, which follows the format).

jest.setTimeout(20000);

jest.mock("../websocketConnection", () => {
    const handlers = {};
    const socket = {
        connected: false,
        emit: () => undefined,
        handlers,
        // Not jest.fn: CRA resets mocks' implementations before each test.
        on: (event, handler) => {
            (handlers[event] = handlers[event] ?? new Set()).add(handler);
        },
        off: (event, handler) => {
            handlers[event]?.delete(handler);
        },
    };
    return {__esModule: true, default: {instance: () => socket}};
});

// A Socket.IO notice to the page, as the server sends it.
function notice(event, message = {}) {
    const socket = socketConnection.instance();
    for (const handler of [...(socket.handlers[event] ?? [])]) {
        handler(message);
    }
}

const SIMPLE = {id: "scoreboard_simple", kind: "scoreboard", displayName: "Simple",
                format: "1v1 / チーム", game: "汎用（全ゲーム）", entry: "index.html"};
const PLAIN = {id: "scoreboard_plain", kind: "scoreboard", displayName: "Plain",
               format: null, game: null, entry: "index.html"};
const MINE = {id: "custom/mine", kind: "designer", displayName: "Custom: 決勝",
              format: "<b>3v3</b>", game: "カスタム", entry: "index.html"};
const NEW = {id: "custom/new", kind: "designer", displayName: "Custom: 新作",
             format: "1v1", game: "カスタム", entry: "index.html"};
// Where the preview frames load from (GET /api/v1/health's previewPort).
const PREVIEW_PORT = 52345;

let designs;
let selected;
// The status the list / every write answers instead of 200, when set.
let refuseList;
let refuseWrite;
// What a GET of the list / a PUT or POST waits on, when set.
let holdRead;
let holdWrite;
// The battle format GET /api/v1/battle-format answers (singles: board 1).
let battleFormat;

function answer(status, body) {
    return {
        ok: status >= 200 && status < 300,
        status,
        json: async () => body,
        text: async () => JSON.stringify(body),
    };
}

function refusal(status) {
    return answer(status, {ok: false, error: {code: "X", message: "no"}});
}

function calls(method, path) {
    return global.fetch.mock.calls
        .filter(([url, init]) => (init?.method ?? "GET") === method
            && new URL(url).pathname === path)
        .map(([url, init]) => (init?.body ? JSON.parse(init.body)
                                          : new URL(url).search));
}

async function settle(ms = 0) {
    await act(async () => {
        jest.advanceTimersByTime(ms);
        for (let i = 0; i < 8; i++) {
            await Promise.resolve();
        }
    });
}

async function renderPage() {
    render(
        <Provider store={autonaStore}>
            <PanelShellContext.Provider
                value={{panel: "board", desktop: false, language: "en"}}>
                <BoardPage/>
            </PanelShellContext.Provider>
        </Provider>,
    );
    await settle();
}

function designSelect() {
    return screen.getByRole("combobox", {name: i18n.t("board_design")});
}

function popupSelect() {
    return screen.getByRole("combobox", {name: i18n.t("board_popup_label")});
}

function pick(select, name) {
    fireEvent.mouseDown(select);
    fireEvent.click(screen.getByRole("option", {name}));
}

function preview() {
    return screen.getByTitle(i18n.t("commentary_preview"));
}

function popupFrame() {
    return screen.queryByTitle(i18n.t("board_popup_preview"));
}

async function comeBack(how) {
    await act(async () => {
        how();
    });
    await settle();
}

function showAgain() {
    return comeBack(() => {
        for (const state of ["hidden", "visible"]) {
            Object.defineProperty(document, "visibilityState", {
                configurable: true, get: () => state});
            document.dispatchEvent(new Event("visibilitychange"));
        }
    });
}

// The folder is read this long after the focus came back: the Qt panel's value.
const FOCUS_READ_DELAY_MS = 750;

async function focusAgain() {
    await comeBack(() => window.dispatchEvent(new Event("focus")));
    await settle(FOCUS_READ_DELAY_MS);
}

function reloadButton() {
    return screen.getByRole("button", {name: i18n.t("board_reload")});
}

// A promise and what ends it.
function gate() {
    let release;
    const promise = new Promise((resolve) => {
        release = resolve;
    });
    return {promise, release};
}

async function open(held) {
    await act(async () => {
        held.release();
    });
    await settle();
}

beforeEach(() => {
    jest.useFakeTimers();
    designs = [SIMPLE, PLAIN, MINE];
    selected = SIMPLE;
    refuseList = null;
    refuseWrite = null;
    holdRead = null;
    holdWrite = null;
    battleFormat = {format: "singles", board: 1};
    if (typeof AbortSignal.timeout !== "function") {
        AbortSignal.timeout = () => undefined;
    }
    Object.defineProperty(document, "visibilityState", {
        configurable: true, get: () => "visible"});
    global.fetch = jest.fn(async (url, init) => {
        const method = init?.method ?? "GET";
        const {pathname: path} = new URL(url);
        if (method === "GET" && path === "/api/v1/layouts") {
            // The answer is what the server has when it is asked.
            const list = designs;
            if (holdRead) {
                await holdRead;
            }
            return refuseList ? refusal(refuseList)
                : answer(200, {ok: true, data: list, unlisted: [
                    {folder: "scoreboard_broken", kind: "scoreboard",
                     reason: "bad_settings", detail: "JSONDecodeError: x"}]});
        }
        if (method === "GET" && path === "/api/v1/layouts/selected/board") {
            const entry = selected;
            if (holdRead) {
                await holdRead;
            }
            if (refuseList) {
                return refusal(refuseList);
            }
            return entry ? answer(200, {ok: true, data: entry}) : refusal(404);
        }
        if (method === "GET" && path === "/api/v1/battle-format") {
            return answer(200, {ok: true, data: battleFormat});
        }
        if (method === "GET" && path === "/api/v1/health") {
            // The preview listener's port (ADR-005 S-final SF-8a).
            return answer(200, {ok: true, data: {previewPort: PREVIEW_PORT}});
        }
        if (holdWrite && method !== "GET") {
            await holdWrite;
        }
        if (refuseWrite && method !== "GET") {
            return refusal(refuseWrite);
        }
        if (method === "PUT" && path === "/api/v1/layouts/selected/board") {
            const {id} = JSON.parse(init.body);
            selected = designs.find((item) => item.id === id);
            return answer(200, {ok: true, data: selected});
        }
        return answer(200, {ok: true, revision: 1});
    });
    act(() => {
        autonaStore.dispatch(autonaStateSlice.actions.overwrite({
            state: {
                colors: {},
                tournamentInfo: {themeColor: "#181b21", accentColor: "#f0a500"},
            },
            revision: 1,
        }));
    });
});

afterEach(() => {
    jest.useRealTimers();
    delete global.fetch;
});

// ── the design ───────────────────────────────────────────────────────────

test("the page lists both kinds and previews the kept design", async () => {
    await renderPage();

    expect(calls("GET", "/api/v1/layouts")).toEqual(["?kind=scoreboard,designer"]);
    expect(designSelect()).toHaveTextContent("Simple");
    expect(preview()).toHaveAttribute(
        "src", expect.stringMatching(/\/layout\/scoreboard_simple\/index\.html$/));
    fireEvent.mouseDown(designSelect());
    expect(screen.getAllByRole("option").map((option) => option.textContent))
        .toEqual(["Simple", "Plain", "Custom: 決勝"]);
    expect(document.title).toBe(`Autona ${i18n.t("board_title")}`);
});

test("choosing the design shown keeps it: it may be a fallback", async () => {
    // A pick of the value it holds is nothing to the select (no change event);
    // the Qt panel's `activated`. The server writes only what is not kept yet.
    await renderPage();

    pick(designSelect(), "Simple");
    await settle();

    expect(calls("PUT", "/api/v1/layouts/selected/board")).toEqual([
        {id: "scoreboard_simple"}]);
    expect(designSelect()).toHaveTextContent("Simple");
    // Picking it again from another is an ordinary pick, sent once.
    pick(designSelect(), "Plain");
    await settle();
    expect(calls("PUT", "/api/v1/layouts/selected/board")).toEqual([
        {id: "scoreboard_simple"}, {id: "scoreboard_plain"}]);
});

test("a design path is encoded segment by segment", async () => {
    selected = MINE;
    await renderPage();

    expect(preview()).toHaveAttribute(
        "src", expect.stringMatching(/\/layout\/custom\/mine\/index\.html$/));
});

test("the format and the game are the catalog's, as text", async () => {
    selected = MINE;
    await renderPage();

    expect(screen.getByText(i18n.t("board_meta_format", {value: "<b>3v3</b>"})))
        .toBeInTheDocument();
    expect(screen.getByText(i18n.t("board_meta_game", {value: "カスタム"})))
        .toBeInTheDocument();
    expect(document.querySelector("main b")).toBeNull();
});

test("a design that declares neither shows a dash for each", async () => {
    selected = PLAIN;
    await renderPage();

    expect(screen.getByText(i18n.t("board_meta_format", {value: "—"})))
        .toBeInTheDocument();
    expect(screen.getByText(i18n.t("board_meta_game", {value: "—"})))
        .toBeInTheDocument();
});

test("picking a design keeps it and follows the answer", async () => {
    await renderPage();

    pick(designSelect(), "Custom: 決勝");
    await settle();

    expect(calls("PUT", "/api/v1/layouts/selected/board")).toEqual([
        {id: "custom/mine"}]);
    expect(designSelect()).toHaveTextContent("Custom: 決勝");
    expect(preview()).toHaveAttribute(
        "src", expect.stringMatching(/\/layout\/custom\/mine\/index\.html$/));
});

test("a design refused is told and the list is read again", async () => {
    await renderPage();
    const reads = calls("GET", "/api/v1/layouts").length;

    refuseWrite = 400;
    pick(designSelect(), "Plain");
    await settle();

    expect(await screen.findByText(i18n.t("board_design_refused")))
        .toBeInTheDocument();
    expect(designSelect()).toHaveTextContent("Simple");
    expect(calls("GET", "/api/v1/layouts").length).toBe(reads + 1);
});

test("no design at all: the text, no preview", async () => {
    designs = [];
    selected = null;
    await renderPage();

    expect(screen.getByText(i18n.t("board_no_design"))).toBeInTheDocument();
    expect(screen.queryByTitle(i18n.t("commentary_preview"))).toBeNull();

    // A design added since: the reload button is the way to it, with no focus.
    designs = [SIMPLE];
    selected = SIMPLE;
    fireEvent.click(reloadButton());
    await settle();
    expect(designSelect()).toHaveTextContent("Simple");
});

// ── the list follows the folder ──────────────────────────────────────────

test("shown again, the list is read again and the same design stays loaded", async () => {
    await renderPage();
    const frame = preview();

    designs = [SIMPLE, PLAIN, MINE, NEW];
    await showAgain();

    fireEvent.mouseDown(designSelect());
    expect(screen.getByRole("option", {name: "Custom: 新作"})).toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole("listbox"), {key: "Escape"});
    expect(preview()).toBe(frame);
});

test("the window's focus back reads the list again", async () => {
    await renderPage();
    const frame = preview();

    designs = [SIMPLE, PLAIN, MINE, NEW];
    await focusAgain();

    fireEvent.mouseDown(designSelect());
    expect(screen.getByRole("option", {name: "Custom: 新作"})).toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole("listbox"), {key: "Escape"});
    expect(preview()).toBe(frame);
});

test("the focus is read after a while, and flipping back and forth once", async () => {
    await renderPage();
    const reads = () => calls("GET", "/api/v1/layouts").length;
    const before = reads();

    await comeBack(() => window.dispatchEvent(new Event("focus")));
    await settle(FOCUS_READ_DELAY_MS - 1);
    expect(reads()).toBe(before);

    // Back again before it was read: the wait starts over.
    await comeBack(() => window.dispatchEvent(new Event("focus")));
    await settle(FOCUS_READ_DELAY_MS - 1);
    expect(reads()).toBe(before);

    await settle(1);
    expect(reads()).toBe(before + 1);
    await settle(FOCUS_READ_DELAY_MS * 2);
    expect(reads()).toBe(before + 1);
});

test("a focus is forgotten with the page", async () => {
    await renderPage();
    const before = calls("GET", "/api/v1/layouts").length;

    await comeBack(() => window.dispatchEvent(new Event("focus")));
    cleanup();
    await settle(FOCUS_READ_DELAY_MS);

    expect(calls("GET", "/api/v1/layouts").length).toBe(before);
});

test("a design missing from one read, mid-save, is back with the next", async () => {
    // Its project.json was locked: that read has the fallback, on screen only.
    selected = MINE;
    await renderPage();

    selected = SIMPLE;
    await focusAgain();
    expect(designSelect()).toHaveTextContent("Simple");

    selected = MINE;
    await focusAgain();

    expect(designSelect()).toHaveTextContent("Custom: 決勝");
    expect(preview()).toHaveAttribute(
        "src", expect.stringMatching(/\/layout\/custom\/mine\/index\.html$/));
    expect(calls("PUT", "/api/v1/layouts/selected/board")).toEqual([]);
});

test("the kept design gone from the folder: the fallback is shown", async () => {
    selected = MINE;
    await renderPage();

    designs = [SIMPLE, PLAIN];
    selected = SIMPLE;
    await focusAgain();

    expect(designSelect()).toHaveTextContent("Simple");
    expect(preview()).toHaveAttribute(
        "src", expect.stringMatching(/\/layout\/scoreboard_simple\/index\.html$/));
    // The fallback is the server's to show, not the page's to keep.
    expect(calls("PUT", "/api/v1/layouts/selected/board")).toEqual([]);
});

test("a read that crossed a pick does not bring the old design back", async () => {
    await renderPage();

    // The read asks the server before the pick is written, and answers after.
    let release;
    holdRead = new Promise((resolve) => {
        release = resolve;
    });
    await focusAgain();
    holdRead = null;
    pick(designSelect(), "Plain");
    await settle();
    expect(designSelect()).toHaveTextContent("Plain");

    await act(async () => {
        release();
    });
    await settle();

    expect(designSelect()).toHaveTextContent("Plain");
    expect(preview()).toHaveAttribute(
        "src", expect.stringMatching(/\/layout\/scoreboard_plain\/index\.html$/));
});

test("a read that started during a pick does not bring the old design back", async () => {
    // The order the read above does not catch: the read starts with the write on
    // its way, asks before it is done, and answers after it is.
    await renderPage();

    const write = gate();
    holdWrite = write.promise;
    pick(designSelect(), "Plain");
    await settle();

    const read = gate();
    holdRead = read.promise;
    await focusAgain();
    holdRead = null;

    await open(write);
    expect(designSelect()).toHaveTextContent("Plain");
    const frame = preview();
    const reads = calls("GET", "/api/v1/layouts/selected/board").length;

    await open(read);

    expect(designSelect()).toHaveTextContent("Plain");
    // Dropped: the old design never reached the frame.
    expect(preview()).toBe(frame);
    expect(calls("GET", "/api/v1/layouts/selected/board").length).toBe(reads);
});

test("after a refused pick the read that follows is taken", async () => {
    await renderPage();

    selected = PLAIN;
    refuseWrite = 500;
    pick(designSelect(), "Custom: 決勝");
    await settle();

    expect(designSelect()).toHaveTextContent("Plain");
});

test("the same design with another entry file: the preview follows it", async () => {
    await renderPage();

    selected = {...SIMPLE, entry: "main.html"};
    await focusAgain();

    expect(preview()).toHaveAttribute(
        "src", expect.stringMatching(/\/layout\/scoreboard_simple\/main\.html$/));
});

test("the reload button reads everything again and loads the frames again", async () => {
    await renderPage();
    const frame = preview();

    designs = [SIMPLE, PLAIN, MINE, NEW];
    fireEvent.click(reloadButton());
    await settle();

    expect(preview()).not.toBe(frame);
    expect(preview()).toHaveAttribute("src", frame.getAttribute("src"));
    fireEvent.mouseDown(designSelect());
    expect(screen.getByRole("option", {name: "Custom: 新作"})).toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole("listbox"), {key: "Escape"});
    expect(calls("PUT", "/api/v1/layouts/selected/board")).toEqual([]);
});

test("the reload button follows another selection, with no focus needed", async () => {
    await renderPage();

    selected = MINE;
    fireEvent.click(reloadButton());
    await settle();

    expect(designSelect()).toHaveTextContent("Custom: 決勝");
});

// ── the preview's size ───────────────────────────────────────────────────

function measured(width, height) {
    const box = (name, value) => jest.spyOn(HTMLElement.prototype, name, "get")
        .mockReturnValue(value);
    return [box("clientWidth", width), box("clientHeight", height)];
}

function scaleOf(frame) {
    return window.getComputedStyle(frame).transform;
}

test("the preview keeps to the height as well as the width", async () => {
    // Wider than 16:9 by far: the height decides. The frame's border is left out.
    const spies = measured(1002, 272);
    await renderPage();

    expect(scaleOf(preview())).toBe("scale(0.25)");
    const style = window.getComputedStyle(preview().parentElement);
    expect(style.width).toBe("480px");
    expect(style.height).toBe("270px");
    spies.forEach((spy) => spy.mockRestore());
});

test("a tall pane leaves it to the width", async () => {
    const spies = measured(482, 900);
    await renderPage();

    expect(scaleOf(preview())).toBe("scale(0.25)");
    spies.forEach((spy) => spy.mockRestore());
});

test("without fit the pane is by width, as the other pages have it", async () => {
    const spies = measured(960, 100);
    render(<DesignPane designs={[SIMPLE]} design={SIMPLE} onSelect={() => undefined}/>);
    await settle();

    expect(scaleOf(preview())).toBe("scale(0.5)");
    const style = window.getComputedStyle(preview().parentElement);
    expect(style.width).toBe("100%");
    spies.forEach((spy) => spy.mockRestore());
});

// ── the winner popup on the preview ──────────────────────────────────────

test("hidden is what the popup's select says, not a blank", async () => {
    // The bug: "" is its value, and a select draws no label for an empty value
    // unless told to (displayEmpty). Found on the real app.
    await renderPage();

    expect(popupSelect()).toHaveTextContent(i18n.t("board_popup_hidden"));

    pick(popupSelect(), i18n.t("board_popup_winner"));
    await settle();
    expect(popupSelect()).toHaveTextContent(i18n.t("board_popup_winner"));

    pick(popupSelect(), i18n.t("board_popup_hidden"));
    await settle();
    expect(popupSelect()).toHaveTextContent(i18n.t("board_popup_hidden"));
});

test("the popup is the page's own: on top, across designs, and never written", async () => {
    await renderPage();
    const writes = () => global.fetch.mock.calls.filter(
        ([url, init]) => (init?.method ?? "GET") !== "GET"
            && !new URL(url).pathname.endsWith("/layouts/selected/board")).length;
    expect(popupFrame()).toBeNull();

    pick(popupSelect(), i18n.t("board_popup_winner"));
    await settle();
    expect(popupFrame()).toHaveAttribute(
        "src", expect.stringMatching(/\/layout\/winner_popup\/index\.html#preview=winner$/));
    // After the design's frame: on top of it.
    expect(preview().compareDocumentPosition(popupFrame())
           & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const frame = popupFrame();

    // WINNER <-> CHAMPION: the fragment, not a new document.
    pick(popupSelect(), i18n.t("board_popup_champion"));
    await settle();
    expect(popupFrame()).toBe(frame);
    expect(frame.getAttribute("src")).toMatch(/#preview=champion$/);

    // Another design keeps it, as the same document.
    pick(designSelect(), "Plain");
    await settle();
    expect(popupFrame()).toBe(frame);

    pick(popupSelect(), i18n.t("board_popup_hidden"));
    await settle();
    expect(popupFrame()).toBeNull();
    expect(writes()).toBe(0);
});

test("neither the frames nor the select take the operator's tab or click", async () => {
    await renderPage();
    pick(popupSelect(), i18n.t("board_popup_winner"));
    await settle();

    for (const frame of [preview(), popupFrame()]) {
        expect(frame).toHaveAttribute("tabindex", "-1");
        expect(window.getComputedStyle(frame).pointerEvents).toBe("none");
    }
});

test("the picture is behind the frames, sized to the preview", async () => {
    await renderPage();

    const style = window.getComputedStyle(preview().parentElement);
    expect(style.backgroundImage).toContain("/layout/videoframe_1659973.png");
    expect(style.backgroundSize).toBe("100% 100%");
});

// ── the OBS card ─────────────────────────────────────────────────────────

test("the OBS card shows no file path, no Explorer button, and reads no path", async () => {
    await renderPage();
    const card = screen.getByRole("region", {name: i18n.t("board_obs_title")});

    // Only the URL (with its copy) is there: no path field, no "show in Explorer".
    expect(within(card).getAllByRole("textbox")).toHaveLength(1);
    expect(within(card).queryByText(/Explorer|エクスプローラ/)).toBeNull();
    expect(within(card).queryByText(/C:\\Autona/)).toBeNull();
    expect(screen.queryByRole("button", {name: /Explorer|エクスプローラ/})).toBeNull();
    // The design's file location is never asked for, nor opened.
    expect(global.fetch.mock.calls.some(([url]) => new URL(url).pathname
        .endsWith("/obs-path"))).toBe(false);
    expect(global.fetch.mock.calls.some(([url]) => new URL(url).pathname
        .endsWith(":reveal"))).toBe(false);
});

test("the design's URL is copied", async () => {
    const writeText = jest.fn(async () => undefined);
    Object.defineProperty(navigator, "clipboard", {
        configurable: true, value: {writeText}});
    await renderPage();
    const card = screen.getByRole("region", {name: i18n.t("board_obs_title")});
    const url = within(card).getByRole(
        "textbox", {name: i18n.t("board_obs_design_url")});

    fireEvent.click(within(card).getByRole("button", {
        name: `${i18n.t("board_obs_design_url")}: ${i18n.t("commentary_obs_copy")}`}));
    await settle();

    expect(writeText).toHaveBeenCalledWith(url.value);
    expect(url.value).toMatch(/\/layout\/scoreboard_simple\/index\.html$/);
    delete navigator.clipboard;
});

// ── the Designer ─────────────────────────────────────────────────────────

test("the Designer's button asks for exactly the URL the host keeps", async () => {
    const open = jest.spyOn(window, "open").mockImplementation(() => null);
    await renderPage();

    fireEvent.click(screen.getByRole("button", {
        name: i18n.t("board_designer_open")}));

    // src/AutonaWebPanelHost.py's _IsDesignerUrl.
    expect(open).toHaveBeenCalledTimes(1);
    expect(open).toHaveBeenCalledWith("/web?view=designer", "_blank", "noopener");
    open.mockRestore();
});

// ── the colours ──────────────────────────────────────────────────────────

test("unset colours show the tournament's and writes go to the board's", async () => {
    await renderPage();
    const card = screen.getByRole("region", {name: i18n.t("board_colors")});
    const theme = within(card).getByLabelText(i18n.t("commentary_color_theme"));

    expect(theme).toHaveValue("#181b21");

    fireEvent.click(within(card).getByRole("button", {
        name: i18n.t("commentary_color_match_tournament")}));
    await settle();

    expect(calls("PATCH", "/api/v1/colors/board")).toEqual([
        {theme: "#181b21", accent: "#f0a500"}]);
});

test("the board's own colour wins over the tournament's", async () => {
    await renderPage();
    act(() => {
        autonaStore.dispatch(autonaStateSlice.actions.overwrite({
            state: {
                colors: {board: {themeColor: "#112233", accentColor: "#445566"}},
                tournamentInfo: {themeColor: "#181b21", accentColor: "#f0a500"},
            },
            revision: 2,
        }));
    });
    await settle();

    const card = screen.getByRole("region", {name: i18n.t("board_colors")});
    expect(within(card).getByLabelText(i18n.t("commentary_color_theme")))
        .toHaveValue("#112233");
});

test("a write refused for the token is told once", async () => {
    await renderPage();
    refuseWrite = 401;
    const card = screen.getByRole("region", {name: i18n.t("board_colors")});
    const match = within(card).getByRole("button", {
        name: i18n.t("commentary_color_match_tournament")});

    fireEvent.click(match);
    await settle();
    fireEvent.click(match);
    await settle();

    expect(await screen.findAllByText(i18n.t("stream_token_required")))
        .toHaveLength(1);
});

// ── loading ──────────────────────────────────────────────────────────────

test("the first read failing fails the page, and its button reads again", async () => {
    refuseList = 500;
    await renderPage();
    for (let attempt = 1; attempt < LOAD_ATTEMPTS; attempt++) {
        await settle(LOAD_RETRY_MS * attempt);
    }

    expect(screen.getByText(i18n.t("board_load_failed"))).toBeInTheDocument();

    refuseList = null;
    fireEvent.click(screen.getByRole("button", {name: i18n.t("board_reload")}));
    await settle();

    expect(designSelect()).toHaveTextContent("Simple");
});

test("a later read failing keeps what the page shows, without a word", async () => {
    await renderPage();
    const frame = preview();

    refuseList = 500;
    await focusAgain();
    for (let attempt = 1; attempt < LOAD_ATTEMPTS; attempt++) {
        await settle(LOAD_RETRY_MS * attempt);
    }

    expect(screen.queryByText(i18n.t("board_load_failed"))).toBeNull();
    expect(preview()).toBe(frame);
    expect(designSelect()).toHaveTextContent("Simple");
});

test("an unlisted folder is told, and the OBS URL has no separate copy button", async () => {
    await renderPage();

    expect(screen.getByRole("region", {name: i18n.t("layout_unlisted_title")}))
        .toHaveTextContent("layout/scoreboard_broken/");
    // The URLs are in the card; no separate copy button above the preview.
    expect(screen.queryByRole("button", {name: /OBS 用 URL をコピー|Copy the OBS URL/}))
        .toBeNull();
});

test.each([
    [{format: "singles", board: 1}, null, null],
    [{format: "team", board: 2}, 2, "board_obs_format_team"],
    [{format: "crew", board: 3}, 3, "board_obs_format_crew"],
])("the OBS card gives the URL of the format in force: %j", async (format, board, note) => {
    battleFormat = format;
    await renderPage();
    const card = screen.getByRole("region", {name: i18n.t("board_obs_title")});
    const design = within(card).getByRole(
        "textbox", {name: i18n.t("board_obs_design_url")});
    await waitFor(() => expect(design.value.endsWith(
        board ? `?scoreboardNumber=${board}` : "index.html")).toBe(true));
    // The winner popup's URL is the Effects page's.
    expect(within(card).queryByRole(
        "textbox", {name: i18n.t("effects_popup_url")})).toBeNull();
    // No local file here: the URL is what OBS gets.
    expect(design.value).toMatch(/^http:\/\/127\.0\.0\.1:\d+\/layout\//);
    // The format's note is there for team and crew only, never for singles.
    const text = card.textContent;
    expect(text.includes(i18n.t("board_obs_format_team")))
        .toBe(note === "board_obs_format_team");
    expect(text.includes(i18n.t("board_obs_format_crew")))
        .toBe(note === "board_obs_format_crew");
});

test("the OBS card's URL is the whole address of the design's entry", async () => {
    battleFormat = {format: "team", board: 2};
    selected = {...SIMPLE, entry: "main.html"};
    await renderPage();
    const card = screen.getByRole("region", {name: i18n.t("board_obs_title")});
    const design = within(card).getByRole(
        "textbox", {name: i18n.t("board_obs_design_url")});

    await waitFor(() => expect(design.value).toBe(
        `http://127.0.0.1:${BACKEND_PORT}/layout/scoreboard_simple/main.html`
        + "?scoreboardNumber=2"));
});

test("the OBS card follows the format switched in the header (the battle_format notice)", async () => {
    await renderPage();
    const card = screen.getByRole("region", {name: i18n.t("board_obs_title")});
    const design = within(card).getByRole(
        "textbox", {name: i18n.t("board_obs_design_url")});
    await waitFor(() => expect(design.value.endsWith("index.html")).toBe(true));

    // Switched on this same page: no focus or visibility change comes with it.
    battleFormat = {format: "team", board: 2};
    await act(async () => notice("battle_format"));
    await waitFor(() => expect(
        design.value.endsWith("?scoreboardNumber=2")).toBe(true));
    expect(card).toHaveTextContent(i18n.t("board_obs_format_team"));
});
