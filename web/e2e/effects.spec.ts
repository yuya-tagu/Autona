import {expect, test} from "@playwright/test";
import {keepLocal, serverUrl} from "./server";

// The Effects panel in React: /web/effects on the headless app gives the winner
// popup's http URL for OBS (never a file path). The format in force is singles
// here, so it is board 1's URL, with no ?scoreboardNumber=.

let pageErrors: string[] = [];

test.beforeEach(async ({page}) => {
    pageErrors = [];
    page.on("pageerror", (error) => pageErrors.push(`/web/effects: ${error}`));
    await keepLocal(page);
});

test.afterEach(() => {
    expect(pageErrors, "uncaught page errors").toEqual([]);
});

test("the page shows the winner popup's URL for OBS", async ({page}) => {
    await page.goto(serverUrl("/web/effects?lng=en"));

    await expect(page).toHaveTitle("Autona Effects");
    const url = page.getByRole("textbox", {name: "Winner popup URL"});
    await expect(url).toHaveValue(
        /^http:\/\/127\.0\.0\.1:\d+\/layout\/winner_popup\/index\.html$/);
    await expect(url).toHaveAttribute("readonly");
    await expect(page.getByRole("button", {name: /Show in Explorer/})).toHaveCount(0);
});
