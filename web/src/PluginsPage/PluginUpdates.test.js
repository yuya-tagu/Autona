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
import {
    MOCK_SHEET,
    MOCK_UPDATES,
    createMockPluginsApi,
} from "./mockPluginsApi";

// Plugin updates (ADR-009 P6) against the mock API.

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

describe("updates", () => {
    test("checks once on opening without force and marks the row", async () => {
        const api = createMockPluginsApi();
        const check = jest.spyOn(api, "checkUpdates");
        show(api);
        const chip = await screen.findByTestId(
            "plugin-update-chip-taguyan.webhook");
        expect(chip.textContent).toBe("Update available v1.1.0");
        expect(check).toHaveBeenCalledTimes(1);
        expect(check).toHaveBeenCalledWith(false);
        expect(screen.queryByTestId("plugin-update-chip-me.sandbox"))
            .toBeNull();
        expect(screen.getByTestId("plugin-updates-time").textContent)
            .toContain("Last checked:");
        expect(screen.getByTestId("plugin-updates-failed").textContent)
            .toContain("1 plugin");
    });

    test("the button checks with force and waits while it works", async () => {
        const api = createMockPluginsApi();
        let release = () => {};
        const check = jest.spyOn(api, "checkUpdates");
        show(api);
        await screen.findByTestId("plugin-update-chip-taguyan.webhook");
        check.mockImplementationOnce(() => new Promise((resolve) => {
            release = () => resolve({...MOCK_UPDATES, updates: []});
        }));
        fireEvent.click(screen.getByTestId("plugin-updates-check"));
        expect(check).toHaveBeenLastCalledWith(true);
        await waitFor(() => expect(
            screen.getByTestId("plugin-updates-check").disabled).toBe(true));
        screen.getByTestId("plugin-updates-spinner");
        release();
        await waitFor(() => expect(
            screen.queryByTestId("plugin-update-chip-taguyan.webhook"))
            .toBeNull());
        expect(screen.getByTestId("plugin-updates-check").disabled)
            .toBe(false);
    });

    test("the detail updates through the consent flow and reads again",
         async () => {
        // The sheet of the update: the same id, the newer version.
        const api = createMockPluginsApi({sheet: {
            ...MOCK_SHEET, id: "taguyan.webhook", version: "1.1.0",
            decision: "update", installed_version: "1.0.0"}});
        const start = jest.spyOn(api, "startUpdate");
        const detail = jest.spyOn(api, "detail");
        show(api);
        fireEvent.click(await screen.findByTestId(
            "plugin-row-taguyan.webhook"));
        const button = await screen.findByTestId("plugin-update");
        expect(button.textContent).toBe("Update to v1.1.0");
        fireEvent.click(button);
        expect(start).toHaveBeenCalledWith("taguyan.webhook");
        await screen.findByTestId("plugin-sheet", {}, WAIT);
        const reads = detail.mock.calls.length;
        fireEvent.click(screen.getByTestId("plugin-install-approve"));
        await waitFor(() => expect(detail.mock.calls.length)
            .toBeGreaterThan(reads), WAIT);
    });

    test("an update with the same declarations is confirmed, not consented",
         async () => {
        // needs_consent false: the digest (no version) did not change.
        const api = createMockPluginsApi({sheet: {
            ...MOCK_SHEET, id: "taguyan.webhook", version: "1.1.0",
            decision: "update", installed_version: "1.0.0",
            needs_consent: false}});
        const consent = jest.spyOn(api, "consentInstall");
        show(api);
        fireEvent.click(await screen.findByTestId(
            "plugin-row-taguyan.webhook"));
        fireEvent.click(await screen.findByTestId("plugin-update"));
        await screen.findByTestId("plugin-sheet", {}, WAIT);
        expect(screen.getByTestId("plugin-sheet-confirm").textContent).toBe(
            "The declarations are the same as the previous version's."
            + " Updates to v1.1.0.");
        expect(screen.queryByTestId("plugin-sheet-consent")).toBeNull();
        const approve = screen.getByTestId("plugin-install-approve");
        expect(approve.disabled).toBe(false);
        expect(approve.textContent).toBe("Update");
        fireEvent.click(approve);
        await waitFor(() => expect(consent).toHaveBeenCalledWith(
            "in-1", MOCK_SHEET.consent_digest));
    });

    test("a forced check refused by the floor says so", async () => {
        const api = createMockPluginsApi();
        const check = jest.spyOn(api, "checkUpdates");
        show(api);
        await screen.findByTestId("plugin-update-chip-taguyan.webhook");
        check.mockResolvedValueOnce({...MOCK_UPDATES, throttled: true});
        fireEvent.click(screen.getByTestId("plugin-updates-check"));
        await screen.findByText("Checked a moment ago. Try again in a minute.");
    });

    test("a check still running is asked again without force", async () => {
        const api = createMockPluginsApi();
        const check = jest.spyOn(api, "checkUpdates");
        check.mockResolvedValueOnce({...MOCK_UPDATES, checking: true,
                                     updates: []});
        show(api);
        await screen.findByTestId("plugin-updates-spinner");
        await screen.findByTestId(
            "plugin-update-chip-taguyan.webhook", {}, {timeout: 8000});
        expect(check.mock.calls).toEqual([[false], [false]]);
        await waitFor(() => expect(
            screen.queryByTestId("plugin-updates-spinner")).toBeNull());
    });

    test("a running plugin cannot be updated", async () => {
        const api = createMockPluginsApi();
        const real = api.detail;
        api.detail = async (id) => ({...(await real(id)), state: "running"});
        show(api);
        fireEvent.click(await screen.findByTestId(
            "plugin-row-taguyan.webhook"));
        const button = await screen.findByTestId("plugin-update");
        expect(button.disabled).toBe(true);
        expect(button.textContent).toBe("Running");
    });

    test("no button without an update", async () => {
        const api = createMockPluginsApi({updates: {
            ...MOCK_UPDATES, updates: [], failed: []}});
        show(api);
        fireEvent.click(await screen.findByTestId(
            "plugin-row-taguyan.webhook"));
        await screen.findByTestId("plugin-detail");
        expect(screen.queryByTestId("plugin-update")).toBeNull();
        expect(screen.queryByTestId("plugin-updates-failed")).toBeNull();
    });

    test("not asked outside the shared view", async () => {
        mockAccess = "elsewhere";
        const api = createMockPluginsApi();
        const check = jest.spyOn(api, "checkUpdates");
        show(api);
        await screen.findByTestId("plugin-row-taguyan.webhook");
        expect(screen.queryByTestId("plugin-updates-check")).toBeNull();
        expect(check).not.toHaveBeenCalled();
    });
});
