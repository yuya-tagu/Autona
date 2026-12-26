import {APIRequestContext, expect, Page, test} from "@playwright/test";
import {keepLocal, previewOrigin, serverUrl} from "./server";

// A design of the operator's own cannot stop the app through its preview: the
// frame has a process of its own (the preview listener's
// Origin-Agent-Cluster), and one that stopped answering is taken out
// (layout/include/preview_guard.js). The designs here are the shipped one
// with a script put in on the way: the app's folder has no such layout.

const LAYOUT = "/layout/commentators/index.html";

function preview(page: Page) {
    return page.getByTitle("Preview", {exact: true});
}

// The commentary design, with `script` as its own first script.
async function serveDesign(page: Page, request: APIRequestContext, script: string) {
    const origin = await previewOrigin(request);
    await page.route(`${origin}${LAYOUT}`, async (route) => {
        // The browser adds this one itself, after the route.
        const response = await route.fetch({headers: {
            ...route.request().headers(), "sec-fetch-dest": "iframe"}});
        const body = await response.text();
        // The guard is first in the page the server sends.
        expect(body).toMatch(/<head><script src="\/layout\/include\/preview_guard\.js">/);
        await route.fulfill({response, body: body.replace(
            "</script>", `</script><script>${script}</script>`)});
    });
}

test.beforeEach(async ({page}) => {
    await keepLocal(page);
});

test("a design that never ends stops its preview, not the page", async ({page, request}) => {
    await serveDesign(page, request, "setTimeout(() => { for (;;) {} }, 1500);");
    await page.goto(serverUrl("/web/app/commentary"));
    await expect(preview(page)).toBeVisible();
    await page.waitForTimeout(2500);

    // The page answers at once, and its writes go through.
    const name = page.getByRole("region", {name: "Slot 1", exact: true})
        .getByRole("combobox", {name: "Name"});
    await name.fill("Still Here", {timeout: 2000});
    await expect.poll(async () => (await (await request.get(
        serverUrl("/api/v1/state"))).json()).data.commentary["1"].name).toBe("Still Here");

    // Then the frame is taken out, and the next design is not held up by it.
    await expect(page.getByText(/This design stopped responding/))
        .toBeVisible({timeout: 20000});
    await expect(preview(page)).toHaveCount(0);
    await page.unrouteAll({behavior: "ignoreErrors"});
    await keepLocal(page);
    await page.getByRole("button", {name: "Show again"}).click();
    await expect.poll(() => page.frameLocator('iframe[title="Preview"]').locator("body")
        .evaluate(() => (window as any).tshSocket?.connected === true)).toBe(true);
    await request.patch(serverUrl("/api/v1/commentary/1"), {data: {name: ""}});
});

test("a design's animation frames run at about half the rate, in order", async ({page, request}) => {
    await serveDesign(page, request, `
        window.seen = [];
        window.frames30 = 0;
        requestAnimationFrame(() => {
            window.seen.push("a");
            cancelAnimationFrame(second);
            setTimeout(() => window.seen.push("later"), 0);
        });
        const second = requestAnimationFrame(() => window.seen.push("cancelled"));
        requestAnimationFrame(() => window.seen.push("b"));
        (function count() { window.frames30 += 1; requestAnimationFrame(count); })();`);
    await page.goto(serverUrl("/web/app/commentary"));
    const body = page.frameLocator('iframe[title="Preview"]').locator("body");
    await expect.poll(() => body.evaluate(() => (window as any).seen))
        .toEqual(["a", "b", "later"]);
    const counted = await body.evaluate(async () => {
        const from = (window as any).frames30;
        await new Promise((resolve) => setTimeout(resolve, 2000));
        return ((window as any).frames30 - from) / 2;
    });
    // A slow machine draws fewer.
    expect(counted).toBeGreaterThan(5);
    expect(counted).toBeLessThan(40);
});
