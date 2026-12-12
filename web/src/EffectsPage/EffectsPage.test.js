import React from "react";
import {act, cleanup, fireEvent, render, screen} from "@testing-library/react";
import i18n from "../i18n/config";
import {PanelShellContext} from "../PanelShell/context";
import EffectsPage from "./index";
import socketConnection from "../websocketConnection";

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

// The Effects panel: the winner popup's OBS URL (it follows the battle format,
// board 1 when the format cannot be read). No file location is shown.

jest.setTimeout(20000);

let battleFormat;
let refuseFormat;

function answer(status, body) {
    return {
        ok: status >= 200 && status < 300,
        status,
        json: async () => body,
        text: async () => JSON.stringify(body),
    };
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
        <PanelShellContext.Provider
            value={{panel: "effects", desktop: false, language: "en"}}>
            <EffectsPage/>
        </PanelShellContext.Provider>,
    );
    await settle();
}

function urlField() {
    return screen.getByRole("textbox", {name: i18n.t("effects_popup_url")});
}

beforeEach(() => {
    jest.useFakeTimers();
    battleFormat = {format: "singles", board: 1};
    refuseFormat = null;
    if (typeof AbortSignal.timeout !== "function") {
        AbortSignal.timeout = () => undefined;
    }
    Object.defineProperty(document, "visibilityState", {
        configurable: true, get: () => "visible"});
    global.fetch = jest.fn(async (url, init) => {
        const method = init?.method ?? "GET";
        const {pathname: path} = new URL(url);
        if (method === "GET" && path === "/api/v1/battle-format") {
            return refuseFormat ? answer(refuseFormat, {ok: false})
                : answer(200, {ok: true, data: battleFormat});
        }
        return answer(200, {ok: true});
    });
});

afterEach(() => {
    cleanup();
    jest.useRealTimers();
    delete global.fetch;
});

test.each([
    [{format: "singles", board: 1}, null, null],
    [{format: "team", board: 2}, 2, "effects_format_team"],
    [{format: "crew", board: 3}, 3, "effects_format_crew"],
])("the URL is the popup's http one and follows the format: %j", async (format, board, note) => {
    battleFormat = format;
    await renderPage();

    expect(urlField().value).toMatch(
        /^http:\/\/127\.0\.0\.1:\d+\/layout\/winner_popup\/index\.html/);
    expect(urlField().value.endsWith(
        board ? `?scoreboardNumber=${board}` : "index.html")).toBe(true);
    // The format's note is there for team and crew only, never for singles.
    expect(screen.queryByText(i18n.t("effects_format_team")) !== null)
        .toBe(note === "effects_format_team");
    expect(screen.queryByText(i18n.t("effects_format_crew")) !== null)
        .toBe(note === "effects_format_crew");
});

test("the format is read again when the window has the focus back", async () => {
    await renderPage();
    expect(urlField().value.endsWith("index.html")).toBe(true);

    battleFormat = {format: "team", board: 2};
    await act(async () => {
        window.dispatchEvent(new Event("focus"));
    });
    await settle();

    expect(urlField().value.endsWith("?scoreboardNumber=2")).toBe(true);
});

test("the format is read again on the battle_format notice (switched in the header)", async () => {
    await renderPage();
    expect(urlField().value.endsWith("index.html")).toBe(true);

    battleFormat = {format: "crew", board: 3};
    await act(async () => notice("battle_format"));
    await settle();

    expect(urlField().value.endsWith("?scoreboardNumber=3")).toBe(true);
    expect(screen.getByText(i18n.t("effects_format_crew"))).toBeInTheDocument();
});

test("the format is read again when the socket reconnects", async () => {
    await renderPage();
    expect(urlField().value.endsWith("index.html")).toBe(true);

    battleFormat = {format: "team", board: 2};
    await act(async () => notice("connect"));
    await settle();

    expect(urlField().value.endsWith("?scoreboardNumber=2")).toBe(true);
});

test("a format that cannot be read gives board 1's URL", async () => {
    refuseFormat = 404;
    await renderPage();

    expect(urlField().value.endsWith("index.html")).toBe(true);
    expect(screen.queryByText(i18n.t("effects_format_team"))).toBeNull();
});

test("the URL is copied", async () => {
    const writeText = jest.fn(async () => undefined);
    Object.defineProperty(navigator, "clipboard", {
        configurable: true, value: {writeText}});
    try {
        await copyCheck(writeText);
    } finally {
        delete navigator.clipboard;
    }
});

async function copyCheck(writeText) {
    battleFormat = {format: "team", board: 2};
    await renderPage();

    fireEvent.click(screen.getByRole("button", {
        name: `${i18n.t("effects_popup_url")}: ${i18n.t("commentary_obs_copy")}`}));
    await settle();

    expect(writeText).toHaveBeenCalledWith(urlField().value);
    expect(urlField().value.endsWith("?scoreboardNumber=2")).toBe(true);
}

test("no file path or \"show in Explorer\" is shown, and no path is read", async () => {
    await renderPage();

    expect(screen.getAllByRole("textbox")).toHaveLength(1);
    expect(screen.queryByText(/Explorer|エクスプローラ/)).toBeNull();
    expect(screen.queryByRole("button", {name: /Explorer|エクスプローラ/})).toBeNull();
    expect(screen.queryByText(/C:\\Autona/)).toBeNull();
    expect(global.fetch.mock.calls.some(([url]) => new URL(url).pathname
        .endsWith("/obs-path"))).toBe(false);
    expect(global.fetch.mock.calls.some(([url]) => new URL(url).pathname
        .endsWith(":reveal"))).toBe(false);
});
