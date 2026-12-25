import {defineConfig, devices} from "@playwright/test";

// Browser E2E against the real headless app (ADR-005 S3d). The global setup
// starts `python main.py --headless` in a throwaway working directory
// (e2e/headless_server.py), one for each worker, and stops them afterwards;
// the tests reach their worker's through e2e/server.ts. Needs web/build
// (`npm run build`) and the Python dependencies of the app. CI runs it on
// Windows, the shipped OS.
//
// The specs live in e2e/, outside src/: react-scripts' jest only collects
// src/**, and pytest only tests/test_*.py.
export default defineConfig({
    testDir: "./e2e",
    // A worker's tests share its server and that server's state: a file's run
    // in order, and the files are what the workers divide.
    fullyParallel: false,
    // One on Windows: with three, a test's own request to its server failed
    // now and then with "connect EADDRINUSE" (one CI run of three).
    workers: process.platform === "win32" ? 1 : 3,
    forbidOnly: !!process.env.CI,
    retries: 0,
    timeout: 60_000,
    expect: {timeout: 10_000},
    reporter: [
        ["list"],
        ["html", {outputFolder: "playwright-report", open: "never"}],
    ],
    globalSetup: "./e2e/global-setup.ts",
    use: {
        // The Web UI picks its language from the browser.
        locale: "en-US",
        trace: "retain-on-failure",
        // Another Chromium than the one `npx playwright install` puts in
        // place (a machine that has its own and cannot download).
        launchOptions: {executablePath: process.env.AUTONA_E2E_CHROMIUM || undefined},
    },
    projects: [
        {name: "chromium", use: {...devices["Desktop Chrome"], locale: "en-US"}},
    ],
});
