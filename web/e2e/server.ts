import {APIRequestContext, expect, Page} from "@playwright/test";

// What the specs share: where the headless app is, and the few API calls
// they make around the browser.

export type Server = {url: string, dir: string};

// The headless app of the worker this runs in. After a failed test the rest of
// its file may go to another worker, and so to another app.
function server(): Server {
    const servers: Server[] = JSON.parse(process.env.AUTONA_E2E_SERVERS || "[]");
    const mine = servers[Number(process.env.TEST_PARALLEL_INDEX)];
    if (!mine) {
        throw new Error(
            "AUTONA_E2E_SERVERS has no server for this worker: the global "
            + "setup (e2e/global-setup.ts) did not start the headless app");
    }
    return mine;
}

export function serverUrl(pathname: string): string {
    return new URL(pathname, server().url).toString();
}

// The headless app's working directory (a throwaway one, removed after the
// run): where a spec puts the layout folders it needs (layout/<name>/).
export function appDir(): string {
    return server().dir;
}

// The headless app's preview listener, where the pages' layout previews load
// from (ADR-005 S-final SF-8a): this host, the port /api/v1/health names.
export async function previewOrigin(request: APIRequestContext): Promise<string> {
    const response = await request.get(serverUrl("/api/v1/health"));
    expect(response.ok()).toBe(true);
    const port = (await response.json()).data?.previewPort;
    expect(typeof port).toBe("number");
    const base = new URL(serverUrl("/"));
    return `${base.protocol}//${base.hostname}:${port}`;
}

// Only the headless app (its own port and its preview listener's): the Web UI
// and Designer overlays also ask Google Fonts, which a test must not depend on
// (offline runs, slow CI networks).
export async function keepLocal(page: Page) {
    const base = new URL(serverUrl("/"));
    const preview = new URL(await previewOrigin(page.request));
    // The preview listener at either name of this PC (DesignPane's OTHER_NAME).
    const previews = ["127.0.0.1", "localhost"].map(
        (name) => `${name}:${preview.port}`);
    await page.route((url) => url.host !== base.host && !previews.includes(url.host),
                     (route) => route.abort());
}

export async function boardScores(request: APIRequestContext, board = 1) {
    const response = await request.get(serverUrl("/api/v1/state"));
    expect(response.ok()).toBe(true);
    const teams = (await response.json()).data?.score?.[board]?.team ?? {};
    return [teams["1"]?.score, teams["2"]?.score];
}

// Board 1 at 0-0, through the API as a Stream Deck or Companion would.
//
// A worker's tests share one app, so each starts from a known score.
export async function resetBoard(request: APIRequestContext, board = 1) {
    const response = await request.post(
        serverUrl(`/api/v1/scoreboards/${board}/score:set`),
        {data: {team1: 0, team2: 0}});
    expect(response.ok()).toBe(true);
    await expect.poll(() => boardScores(request, board)).toEqual([0, 0]);
}
