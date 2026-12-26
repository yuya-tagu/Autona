import {APIRequestContext, expect, Locator, Page, test} from "@playwright/test";
import {keepLocal, serverUrl} from "./server";

// The SCORE page in React (ADR-005 S4aa): /web/scoreboard on the headless app
// shows the board of the battle format in force, writes a card's field through
// PATCH .../fields (the headless boards are not held: published at once, so
// the overlay follows), and follows a format switched elsewhere (the
// `battle_format` notice). Checked through text, the DOM and the API. The set
// selection (S4ab) needs a tournament, which the e2e app cannot load: only its
// absence is checked here, and that the desktop's request for it (S4ab-2)
// reaches the built page (the rest is ScorePage.test.js's).

let pageErrors: string[] = [];

function collectErrors(page: Page, name: string) {
    page.on("pageerror", (error) => pageErrors.push(`${name}: ${error}`));
}

async function setFormat(request: APIRequestContext, format: string) {
    const response = await request.put(serverUrl("/api/v1/battle-format"),
                                       {data: {format}});
    expect(response.ok()).toBe(true);
}

async function tagOf(request: APIRequestContext) {
    const response = await request.get(serverUrl("/api/v1/state"));
    expect(response.ok()).toBe(true);
    return (await response.json()).data?.score?.["1"]?.team?.["1"]
        ?.player?.["1"]?.name;
}

async function clearTag(request: APIRequestContext) {
    const response = await request.patch(
        serverUrl("/api/v1/scoreboards/1/teams/1/players/1/fields"),
        {data: {gamerTag: ""}});
    expect(response.ok()).toBe(true);
}

test.beforeEach(async ({page, request}) => {
    pageErrors = [];
    collectErrors(page, "/web/scoreboard");
    await keepLocal(page);
    await setFormat(request, "singles");
    await clearTag(request);
});

test.afterEach(async ({request}) => {
    await setFormat(request, "singles");
    await clearTag(request);
    expect(pageErrors, "uncaught page errors").toEqual([]);
});

test("a tag typed on the page reaches the state and the overlay", async ({page, context, request}) => {
    const overlay = await context.newPage();
    collectErrors(overlay, "overlay");
    await keepLocal(overlay);
    await overlay.goto(serverUrl("/layout/scoreboard_simple/index.html"));
    await overlay.waitForFunction(
        () => (window as any).tshSocket?.connected === true);

    await page.goto(serverUrl("/web/scoreboard"));
    await expect(page).toHaveTitle("Autona Scoreboard");
    const tag = page.getByRole("combobox", {name: "1P player name"});
    await expect(tag).toBeVisible();
    // The headless board is not held: there is no 反映.
    await expect(page.getByRole("button", {name: "Apply", exact: true}))
        .toHaveCount(0);
    await expect(page.getByRole("button", {name: "Discard changes"})).toHaveCount(0);

    await tag.fill("E2E Player");
    await tag.blur();

    await expect.poll(() => tagOf(request)).toBe("E2E Player");
    await expect(overlay.locator(".p1.container .name")).toContainText("E2E Player");
});

test("a player saved elsewhere is a candidate, without the database being pushed",
     async ({page, request}) => {
    const tag = "E2E Candidate";
    const events: string[] = [];
    page.on("websocket", (socket) => socket.on("framereceived", ({payload}) => {
        const name = /^4\d+\["(playerdb\w*)"/.exec(String(payload))?.[1];
        if (name) {
            events.push(name);
        }
    }));
    await page.goto(serverUrl("/web/scoreboard"));
    const field = page.getByRole("combobox", {name: "1P player name"});
    await expect(field).toBeVisible();
    // Read once, ahead of the first focus.
    await expect.poll(() => events).toEqual(["playerdb"]);

    try {
        const saved = await request.put(serverUrl("/api/v1/players"),
                                        {data: {gamerTag: tag}});
        expect(saved.ok()).toBe(true);
        await expect.poll(() => events).toEqual(["playerdb", "playerdb_changed"]);

        await field.click();
        await field.fill("E2E Cand");
        await expect(page.getByRole("option", {name: tag})).toBeVisible();
        expect(events).toEqual(["playerdb", "playerdb_changed", "playerdb"]);
    } finally {
        await field.fill("");
        await request.post(serverUrl("/api/v1/players:delete"),
                           {data: {key: tag, confirm: true}});
    }
});

test("a format switched elsewhere switches the board shown", async ({page, request}) => {
    await page.goto(serverUrl("/web/scoreboard"));
    await expect(page.getByRole("combobox", {name: "1P player name"})).toBeVisible();
    await expect(page.getByRole("textbox", {name: "Players per team"}))
        .toHaveCount(0);

    await setFormat(request, "team");
    await expect(page.getByRole("textbox", {name: "Players per team"}))
        .toBeVisible();
    await expect(page.getByRole("region", {name: "Team 1", exact: true})
        .getByRole("heading", {name: "Team 1"})).toBeVisible();

    await setFormat(request, "crew");
    await expect(page.getByRole("textbox", {name: "Members", exact: true}))
        .toBeVisible();
    await expect(page.getByRole("button", {name: "Reset stocks"})).toBeVisible();
});

// ── the arrangement, at the widths the desktop's view takes ──

type Box = {x: number; y: number; width: number; height: number};

async function boxOf(locator: Locator): Promise<Box> {
    await expect(locator).toBeVisible();
    const box = await locator.boundingBox();
    expect(box).not.toBeNull();
    return box as Box;
}

const region = (page: Page, name: string) =>
    page.getByRole("region", {name, exact: true});

async function noSideScroll(page: Page) {
    expect(await page.evaluate(() => document.documentElement.scrollWidth
        - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
}

const inside = (inner: Box, outer: Box) => {
    expect(inner.x).toBeGreaterThanOrEqual(outer.x - 1);
    expect(inner.y).toBeGreaterThanOrEqual(outer.y - 1);
    expect(inner.x + inner.width).toBeLessThanOrEqual(outer.x + outer.width + 1);
    expect(inner.y + inner.height).toBeLessThanOrEqual(outer.y + outer.height + 1);
};

const STEPS = ["Team 1 score +1", "Team 1 score -1",
               "Team 2 score +1", "Team 2 score -1"];

// +1, -1 and the scores: one height, the other fields'.
async function evenScores(page: Page, width: number) {
    const height = (await boxOf(page.getByRole("combobox", {name: "1P player name"})
        .locator("xpath=ancestor::*[contains(@class, 'MuiInputBase-root')][1]")))
        .height;
    for (const name of STEPS) {
        const button = await boxOf(page.getByRole("button", {name, exact: true}));
        expect(Math.abs(button.height - height)).toBeLessThan(0.5);
        expect(button.width).toBeGreaterThanOrEqual(38);
        expect(button.x + button.width).toBeLessThanOrEqual(width);
    }
    for (const name of ["Team 1 score", "Team 2 score"]) {
        const field = await boxOf(page.getByRole("textbox", {name, exact: true})
            .locator("xpath=.."));
        expect(Math.abs(field.height - height)).toBeLessThan(0.5);
        expect(field.width).toBeGreaterThanOrEqual(38);
    }
}

for (const width of [600, 657, 1024, 1400]) {
    test(`at ${width}px BEST OF and the scores are between the teams`, async ({page}) => {
        await page.setViewportSize({width, height: 640});
        await page.goto(serverUrl("/web/scoreboard"));

        const team1 = await boxOf(region(page, "Team 1"));
        const team2 = await boxOf(region(page, "Team 2"));
        const bestOf = await boxOf(page.getByRole("group", {name: "BEST OF"}));
        const score = await boxOf(region(page, "Score"));
        // One row: team 1, the middle, team 2.
        expect(Math.abs(team1.y - team2.y)).toBeLessThan(2);
        for (const middle of [bestOf, score]) {
            expect(middle.x).toBeGreaterThanOrEqual(team1.x + team1.width - 1);
            expect(middle.x + middle.width).toBeLessThanOrEqual(team2.x + 1);
        }
        expect(score.y).toBeGreaterThanOrEqual(bestOf.y + bestOf.height - 1);
        await evenScores(page, width);
        // The match is worked without scrolling.
        inside(await boxOf(region(page, "Match")), {x: 0, y: 0, width, height: 640});
        await noSideScroll(page);
    });
}

// The smallest window (480 x 640) has the app's own bar over the page.
test("in the smallest window BEST OF takes one line and the match fits", async ({page}) => {
    const window = {x: 0, y: 0, width: 480, height: 640};
    await page.setViewportSize({width: 480, height: 640});
    await page.goto(serverUrl("/web/app/scoreboard"));

    const label = await boxOf(page.getByText("BEST OF", {exact: true}));
    const choices = await boxOf(page.getByRole("group", {name: "BEST OF"}));
    const middle = (box: Box) => box.y + box.height / 2;
    expect(Math.abs(middle(label) - middle(choices))).toBeLessThan(2);
    // The teams one under the other, each score beside its player.
    const team1 = await boxOf(region(page, "Team 1"));
    const team2 = await boxOf(region(page, "Team 2"));
    expect(team2.y).toBeGreaterThanOrEqual(team1.y + team1.height - 1);
    for (const [team, column] of [[1, team1], [2, team2]] as const) {
        const up = await boxOf(page.getByRole(
            "button", {name: `Team ${team} score +1`, exact: true}));
        expect(up.x).toBeGreaterThanOrEqual(column.x + column.width - 1);
        expect(up.y).toBeGreaterThanOrEqual(column.y - 1);
        expect(up.y + up.height).toBeLessThanOrEqual(column.y + column.height + 1);
    }
    await evenScores(page, 480);
    inside(await boxOf(region(page, "Match")), window);
    await noSideScroll(page);

    // The preparation: the same fields, the note where nothing scrolls it out.
    await page.getByRole("tab", {name: "Prepare next match"}).click();
    await expect(region(page, "Score")).toHaveCount(0);
    inside(await boxOf(region(page, "Preparing the next match")), window);
    inside(await boxOf(region(page, "Match")), window);
    await noSideScroll(page);
});

test("the length of a match is chosen with one press and reaches the state", async ({page, request}) => {
    const bestOf = async () => (await (await request.get(
        serverUrl("/api/v1/scoreboards/1"))).json()).data?.best_of;
    const before = await bestOf();
    try {
        await request.patch(serverUrl("/api/v1/scoreboards/1/match"),
                            {data: {bestOf: 0}});
        await page.goto(serverUrl("/web/scoreboard"));
        const status = page.getByTestId("score-best-of-status");
        const none = page.getByRole("button", {name: "No BEST OF"});
        await expect(none).toHaveAttribute("aria-pressed", "true");
        await expect(status).toBeEmpty();
        await page.getByRole("button", {name: "BEST OF 5", exact: true}).click();
        await expect.poll(bestOf).toBe(5);
        await expect(status).toHaveText("First to 3");

        await page.getByRole("button", {name: "Other BEST OF"}).click();
        await page.getByRole("textbox", {name: "Other BEST OF"}).fill("7");
        await page.keyboard.press("Enter");
        await expect.poll(bestOf).toBe(7);
        await expect(status).toHaveText("First to 4");

        await none.click();
        await expect.poll(bestOf).toBe(0);
        await expect(status).toBeEmpty();
    } finally {
        await request.patch(serverUrl("/api/v1/scoreboards/1/match"),
                            {data: {bestOf: before ?? 0}});
    }
});

test("the desktop's 反映 is beside the match in any window; discard restores the published inputs", async ({page, request}) => {
    // The headless server publishes immediately. Model the desktop's held
    // inputs here, and exercise the actual discard route and built UI.
    let dirty = true;
    const setBestOf = (bestOf: number) => request.patch(
        serverUrl("/api/v1/scoreboards/1/match"), {data: {bestOf}});
    expect((await setBestOf(3)).ok()).toBe(true);
    await page.route("**/api/v1/scoreboards/1/pending", async (route) => {
        const response = await route.fetch();
        const json = await response.json();
        Object.assign(json.data, {held: true, dirty});
        const right = json.data.board.team["2"];
        right.score = dirty ? 2 : 1;
        json.data.board.best_of = dirty ? 5 : 3;
        right.player["1"].name = dirty ? "" : "Bob";
        await route.fulfill({response, json});
    });
    await page.route("**/api/v1/scoreboards/1:discard", async (route) => {
        expect(route.request().postDataJSON()).toEqual({confirm: true});
        dirty = false;
        await route.continue();
    });
    await page.goto(serverUrl("/web/scoreboard?desktop=1&lng=ja"));
    const discard = page.getByRole("button", {name: "変更を取り消す"});
    const apply = page.getByRole("button", {name: "反映", exact: true});
    const tag = page.getByRole("combobox", {name: "2Pプレイヤー名"});
    const score = page.getByRole("textbox", {name: "チーム2のスコア"});
    await expect(tag).toHaveValue("");
    await expect(score).toHaveValue("2");
    for (const [width, height] of [[480, 640], [640, 560], [1096, 720],
                                   [1920, 1080]]) {
        await page.setViewportSize({width, height});
        // Once the details, open on a large page only, have folded.
        await expect(async () => {
            const undo = await boxOf(discard);
            const publish = await boxOf(apply);
            expect(Math.abs(publish.y - undo.y)).toBeLessThan(2);
            expect(publish.x).toBeGreaterThanOrEqual(undo.x + undo.width);
            inside(publish, {x: 0, y: 0, width, height});
            // Under the scores, not at the window's edge: in their column, or
            // (stacked) right under the match.
            const reset = await boxOf(page.getByRole("button", {name: "スコアリセット"}));
            expect(publish.y - (reset.y + reset.height)).toBeLessThan(80);
            if (width >= 600) {
                inside(publish, {...reset, y: 0, height});
            }
        }).toPass({timeout: 5000});
        await noSideScroll(page);
    }
    // 反映 is the running match's: not where the next one is prepared.
    await page.getByRole("tab", {name: "次の試合を準備"}).click();
    await expect(tag).toHaveValue("");
    await expect(apply).toHaveCount(0);
    await expect(discard).toHaveCount(0);
    await page.getByRole("tab", {name: "試合中"}).click();
    await expect(score).toHaveValue("2");
    // BEST OF, not on the stream yet, has another frame than once it is.
    await expect(page.getByRole("button", {name: "BEST OF 5"}))
        .toHaveAttribute("aria-pressed", "true");
    const frame = () => page.getByRole("button", {name: "BEST OF 3"}).evaluate(
        (button) => getComputedStyle(button).borderTopColor);
    const waiting = await frame();
    await discard.click();
    await expect(tag).toHaveValue("Bob");
    await expect(score).toHaveValue("1");
    await expect.poll(frame).not.toBe(waiting);
    await setBestOf(0);
    await expect(discard).toBeDisabled();
    await expect(apply).toBeDisabled();
    await page.unrouteAll({behavior: "wait"});
});

test("the next match is prepared while the running one goes on, then started", async ({page, context, request}) => {
    const state = async () => (await (await request.get(
        serverUrl("/api/v1/state"))).json()).data?.score ?? {};
    const board = async () => {
        const score = (await state())["1"];
        return [score?.team?.["1"]?.player?.["1"]?.name ?? "",
                score?.team?.["2"]?.player?.["1"]?.name ?? "",
                Number(score?.team?.["1"]?.score ?? 0),
                Number(score?.team?.["2"]?.score ?? 0)];
    };
    const reset = () => request.post(serverUrl("/api/v1/scoreboards/1:reset-all"),
                                     {data: {confirm: true}});
    expect((await reset()).ok()).toBe(true);
    try {
        const overlay = await context.newPage();
        collectErrors(overlay, "overlay");
        await keepLocal(overlay);
        await overlay.goto(serverUrl("/layout/scoreboard_simple/index.html"));
        await overlay.waitForFunction(
            () => (window as any).tshSocket?.connected === true);

        await page.goto(serverUrl("/web/scoreboard"));
        const [prepare, live] = ["Prepare next match", "In match"].map(
            (name) => page.getByRole("tab", {name}));
        const [tag1, tag2] = [1, 2].map((team) => page.getByRole(
            "combobox", {name: `${team}P player name`}));
        const enter = async (first: string, second: string) => {
            await tag1.fill(first);
            await tag1.blur();
            await tag2.fill(second);
            await tag2.blur();
        };
        await live.click();
        await enter("Now One", "Now Two");
        await expect.poll(board).toEqual(["Now One", "Now Two", 0, 0]);

        await prepare.click();
        await expect(tag1).toHaveValue("");
        await enter("Next One", "Next Two");

        // The running match's score meanwhile; what is prepared stays.
        await live.click();
        await expect(tag1).toHaveValue("Now One");
        await page.getByRole("button", {name: "Team 1 score +1", exact: true})
            .click();
        await expect.poll(board).toEqual(["Now One", "Now Two", 1, 0]);
        await expect(overlay.locator(".p1.container .name")).toContainText("Now One");
        expect(Object.keys(await state())).not.toContain("11");
        await prepare.click();
        await expect(tag1).toHaveValue("Next One");
        await expect(tag2).toHaveValue("Next Two");

        await page.getByRole("button", {name: "Start this match"}).click();
        await expect(live).toHaveAttribute("aria-selected", "true");
        await expect.poll(board).toEqual(["Next One", "Next Two", 0, 0]);
        await expect(tag1).toHaveValue("Next One");
        await expect(overlay.locator(".p1.container .name")).toContainText("Next One");
        await prepare.click();
        await expect(tag1).toHaveValue("");

        // Nothing prepared: nothing starts, and it says so.
        await page.getByRole("button", {name: "Start this match"}).click();
        await expect(page.getByText("No next match is prepared.")).toBeVisible();
        expect(await board()).toEqual(["Next One", "Next Two", 0, 0]);
    } finally {
        await reset();
        await request.post(serverUrl("/api/v1/scoreboards/11:reset-all"),
                           {data: {confirm: true}});
    }
});

test("反映 stays in sight while a longer match scrolls", async ({page, request}) => {
    const before = await playersOnBoard2(request);
    await setFormat(request, "team");
    await setPlayers(request, 4);
    await page.route("**/api/v1/scoreboards/2/pending", async (route) => {
        const response = await route.fetch();
        const json = await response.json();
        Object.assign(json.data, {held: true, dirty: true});
        await route.fulfill({response, json});
    });
    try {
        await page.goto(serverUrl("/web/scoreboard?desktop=1&lng=ja"));
        const apply = page.getByRole("button", {name: "反映", exact: true});
        for (const [width, height] of [[480, 640], [1096, 520]]) {
            await page.setViewportSize({width, height});
            await page.evaluate(() => window.scrollTo(0, 0));
            const last = page.getByRole("combobox", {name: "2Pプレイヤー名"}).last();
            for (const field of [null, last]) {
                await field?.scrollIntoViewIfNeeded();
                const publish = await boxOf(apply);
                inside(publish, {x: 0, y: 0, width, height});
            }
            // Nor over the field scrolled to.
            await last.focus();
            const field = await boxOf(last);
            const publish = await boxOf(apply);
            expect(field.y + field.height <= publish.y
                || field.x >= publish.x + publish.width).toBe(true);
            // What floats at the bottom is told only of a bar held there.
            await page.evaluate(() => window.scrollTo(0, 0));
            await expect.poll(() => page.evaluate(() => document.documentElement
                .style.getPropertyValue("--page-bar-height")))
                .toBe(width < 600 ? "44px" : "");
            await page.evaluate(() => window.scrollTo(0, 1e5));
            await expect.poll(() => page.evaluate(() => document.documentElement
                .style.getPropertyValue("--page-bar-height"))).toBe("");
        }
    } finally {
        // The page reads /pending again for what is put back: not through
        // the route, which would still be answering when the test ends.
        await page.unrouteAll({behavior: "wait"});
        await setPlayers(request, before);
    }
});

async function playersOnBoard2(request: APIRequestContext) {
    const response = await request.get(serverUrl("/api/v1/scoreboards/2"));
    expect(response.ok()).toBe(true);
    return Object.keys((await response.json()).data?.team?.["1"]?.player ?? {})
        .length;
}

async function setPlayers(request: APIRequestContext, players: number) {
    const response = await request.patch(serverUrl("/api/v1/scoreboards/2/set"),
                                         {data: {players}});
    expect(response.ok()).toBe(true);
}

test("a team of three keeps two columns, its cards stacked in its own", async ({page, request}) => {
    const before = await playersOnBoard2(request);
    await setFormat(request, "team");
    await setPlayers(request, 3);
    try {
        await page.setViewportSize({width: 657, height: 1400});
        await page.goto(serverUrl("/web/scoreboard"));

        const team1 = await boxOf(region(page, "Team 1"));
        const team2 = await boxOf(region(page, "Team 2"));
        expect(Math.abs(team1.y - team2.y)).toBeLessThan(2);
        expect(team2.x).toBeGreaterThanOrEqual(team1.x + team1.width - 1);
        for (const [team, column] of [[1, team1], [2, team2]] as const) {
            let above = -1;
            for (const slot of [1, 2, 3]) {
                const card = await boxOf(region(page, `Team ${team} player ${slot}`));
                expect(card.x).toBeGreaterThanOrEqual(column.x - 1);
                expect(card.x + card.width).toBeLessThanOrEqual(
                    column.x + column.width + 1);
                expect(card.y).toBeGreaterThan(above);
                above = card.y + card.height - 1;
            }
        }
        const score = await boxOf(region(page, "Score"));
        expect(score.x).toBeGreaterThanOrEqual(team1.x + team1.width - 1);
        expect(score.x + score.width).toBeLessThanOrEqual(team2.x + 1);
        await noSideScroll(page);
    } finally {
        await setPlayers(request, before);
    }
});

// ── the set selection (S4ab) ──
// The e2e app has no tournament (no start.gg to load one from): the page's
// set selection cannot be opened, and the board follows nothing.

test("with no tournament the set selection says what it needs, and there is no timer row", async ({page, request}) => {
    const follow = await request.get(serverUrl("/api/v1/scoreboards/1/follow"));
    expect(follow.ok()).toBe(true);
    expect((await follow.json()).data?.poll).toBeNull();

    await page.goto(serverUrl("/web/scoreboard"));
    await expect(page.getByRole("combobox", {name: "1P player name"})).toBeVisible();
    const choose = page.getByRole("button", {name: "Get a match from the tournament"});
    await expect(choose).toBeDisabled();
    await expect(page.getByText("Load a tournament in", {exact: false})).toBeVisible();
    await page.getByRole("tab", {name: "Prepare next match"}).click();
    await expect(choose).toBeVisible();
    await expect(page.getByTestId("score-follow")).toHaveCount(0);
});

test("the desktop's view asking for the set selection shows SCORE, no dialog without a tournament",
     async ({page}) => {
    // What src/AutonaWebPanelHost.py runs for Ctrl+Shift+O and the legacy
    // open-set (S4ab-2) when the view was on another panel: navigate, then
    // the request, answered "taken" by the built bundle's panel shell.
    await page.goto(serverUrl("/web/shell-check?desktop=1&lng=en"));
    await expect(page.getByRole("heading", {name: "Panel shell check"})).toBeVisible();
    const settled = page.waitForEvent("console", (message) =>
        message.text().includes("set selection of board 1 was asked for"));

    const answer = await page.evaluate(() => {
        const shell = (window as any).autonaPanelShell;
        shell.navigate("scoreboard");
        if (shell && shell.openScoreSets) {
            shell.openScoreSets(1);
            return "taken";
        }
        return "";
    });

    expect(answer).toBe("taken");
    await expect(page.getByRole("combobox", {name: "1P player name"})).toBeVisible();
    // The page settled it -- no tournament, so nothing to open.
    expect((await settled).text()).toContain("no tournament");
    await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("as the desktop's view opens it: in its language", async ({page}) => {
    await page.goto(serverUrl("/web/scoreboard?desktop=1&lng=ja"));

    await expect(page.getByRole("combobox", {name: "1Pプレイヤー名"})).toBeVisible();
    await expect(page.getByRole("tab", {name: "試合中"})).toBeVisible();
    await page.getByRole("button", {name: "その他", exact: true}).click();
    await expect(page.getByRole("menuitem", {name: "ブラウザ版を開く"})).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("lang", "ja");
    await expect(page).toHaveTitle("Autona スコアボード入力");
});
