import React from "react";
import {
    cleanup,
    fireEvent,
    render,
    screen,
    waitFor,
} from "@testing-library/react";
import i18n from "../i18n/config";
import {PanelShellContext} from "../PanelShell/context";
import PluginsPage from "./index";
import {MOCK_LISTING, createMockPluginsApi} from "./mockPluginsApi";

// The listing ("Find", ADR-009 P5b) against the mock API.

jest.setTimeout(30000);

let mockAccess = "shell";
jest.mock("../PanelShell/useShellAccess", () => ({
    useShellAccess: () => ({access: mockAccess, token: "", available: false,
                            retry: () => {}, regenerate: async () => ""}),
}));

jest.mock("../websocketConnection", () => ({
    __esModule: true,
    default: {instance: () => ({connected: false, emit: () => {},
                                on: () => {}, off: () => {}})},
}));

beforeEach(() => {
    mockAccess = "shell";
});
afterEach(cleanup);

beforeAll(async () => {
    await i18n.changeLanguage("en");
});

function show(api) {
    return render(
        <PanelShellContext.Provider
            value={{panel: "plugins", desktop: true, language: "en"}}>
            <PluginsPage api={api}/>
        </PanelShellContext.Provider>);
}

const WAIT = {timeout: 6000};

describe("browse", () => {
    test("reads with refresh, shows the warning and the rows", async () => {
        const api = createMockPluginsApi();
        const listing = jest.spyOn(api, "listing");
        show(api);
        await screen.findByTestId("plugin-browse-row-acme.hello");
        expect(listing).toHaveBeenCalledWith(true);
        expect(screen.getByTestId("plugin-browse-warning").textContent)
            .toContain("not a guarantee of safety");
        const row = screen.getByTestId("plugin-browse-row-acme.hello");
        expect(row.textContent).toContain("Says hello");
        expect(row.textContent).toContain("acme");
        expect(row.textContent).toContain("2026-11-20");
        expect(screen.getByTestId("plugin-browse-status").textContent)
            .toContain("Last fetched");
        // A template: a kind chip, a link, no install button.
        const template = screen.getByTestId("plugin-browse-row-acme.starter");
        expect(template.textContent).toContain("Template");
        expect(screen.queryByTestId("plugin-browse-install-acme.starter"))
            .toBeNull();
        // Installed: disabled with the version.
        const done = screen.getByTestId("plugin-browse-install-taguyan.webhook");
        expect(done.disabled).toBe(true);
        expect(done.textContent).toContain("v1.0.0");
        // Blocked: the reason, no install and no GitHub link.
        expect(screen.getByTestId("plugin-browse-row-evil.thing").textContent)
            .toContain("Blocked as unsafe.");
        expect(screen.queryByTestId("plugin-browse-install-evil.thing"))
            .toBeNull();
        expect(screen.queryByTestId("plugin-browse-link-evil.thing"))
            .toBeNull();
    });

    test.each([
        ["copy", false, "Showing the last copy ("],
        ["bundled", false, "Showing the listing shipped with Autona."],
        ["bundled", true, "Could not fetch the listing. Showing the one shipped"],
        ["network", true, "Showing the last fetch ("],
        ["none", true, "The listing cannot be read."],
    ])("the status of a %s listing (failed %s)", async (source, failed,
                                                        text) => {
        const api = createMockPluginsApi({listing: {
            ...MOCK_LISTING, source, failed,
            fetched_at: source === "bundled" || source === "none"
                ? null : MOCK_LISTING.fetched_at}});
        show(api);
        await screen.findByTestId("plugin-browse-row-acme.hello");
        expect(screen.getByTestId("plugin-browse-status").textContent)
            .toContain(text);
    });

    test("the GitHub link names the row, not a URL", async () => {
        const api = createMockPluginsApi();
        const open = jest.spyOn(api, "openListingLink");
        show(api);
        fireEvent.click(await screen.findByTestId(
            "plugin-browse-link-acme.hello"));
        expect(open).toHaveBeenCalledWith("acme.hello");
    });

    test("install goes through the consent flow", async () => {
        const api = createMockPluginsApi();
        const start = jest.spyOn(api, "startListingInstall");
        const consent = jest.spyOn(api, "consentInstall");
        show(api);
        fireEvent.click(await screen.findByTestId(
            "plugin-browse-install-acme.hello"));
        expect(start).toHaveBeenCalledWith("acme.hello");
        await screen.findByTestId("plugin-install-progress");
        await screen.findByTestId("plugin-sheet", {}, WAIT);
        fireEvent.click(screen.getByTestId("plugin-install-approve"));
        await waitFor(() => expect(consent).toHaveBeenCalledWith(
            "in-1", "digest-1"));
        await screen.findByTestId("plugin-row-acme.hello", {}, WAIT);
    });

    test("a copy says it could not be fetched; reload reads again", async () => {
        const api = createMockPluginsApi({listing: {
            ...MOCK_LISTING, source: "copy", failed: true}});
        const listing = jest.spyOn(api, "listing");
        show(api);
        await screen.findByTestId("plugin-browse-row-acme.hello");
        expect(screen.getByTestId("plugin-browse-status").textContent)
            .toContain("Showing the last copy");
        fireEvent.click(screen.getByTestId("plugin-browse-reload"));
        await waitFor(() => expect(listing).toHaveBeenCalledTimes(2));
    });

    test("an empty listing says so", async () => {
        const api = createMockPluginsApi({listing: {
            ...MOCK_LISTING, rows: []}});
        show(api);
        await screen.findByText("No plugins are listed yet.");
    });

    test("not shown outside the shared view", async () => {
        mockAccess = "elsewhere";
        const api = createMockPluginsApi();
        const listing = jest.spyOn(api, "listing");
        show(api);
        await screen.findByTestId("plugin-row-taguyan.webhook");
        expect(screen.queryByTestId("plugin-browse-warning")).toBeNull();
        expect(listing).not.toHaveBeenCalled();
    });
});
