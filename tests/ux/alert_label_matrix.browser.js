"use strict";
const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const f = JSON.parse(process.env.DASHBOARD_FILTERS_FIXTURE);

(async () => {
    const browser = await chromium.launch({headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || undefined});
    const context = await browser.newContext({baseURL: f.baseUrl, hasTouch: true, serviceWorkers: "block"});
    await context.addCookies([{name: "incidentrelay_jwt", value: f.token, url: f.baseUrl},
        {name: "incidentrelay_locale", value: "en", url: f.baseUrl}]);
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route("**/*", route => new URL(route.request().url()).origin === f.baseUrl ? route.continue() : route.abort());
    const input = page.locator("#alerts-search");
    const mode = page.locator("#alerts-label-mode");
    const suggestions = page.locator("#alerts-suggestion-list");
    const apply = page.locator("#alerts-search-apply");
    try {
        for (const locale of ["de", "en", "es", "fr", "ru", "zh"]) {
            await context.addCookies([{name: "incidentrelay_locale", value: locale, url: f.baseUrl}]);
            await page.goto("/alerts?team=" + f.team + "&sort=id&order=asc");
            await page.locator("#alerts-table .alerts-id-link").first().waitFor();
            assert.equal(await page.locator("html").getAttribute("lang"), locale);
            await mode.click();
            await input.fill("long=");
            await suggestions.getByRole("option").first().waitFor();
            await input.press("ArrowDown");
            const selected = await input.getAttribute("aria-activedescendant");
            assert.ok(selected);
            assert.equal(await page.locator("#alerts-suggestion-status").getAttribute("role"), "status");
            assert.match(await page.locator("#alerts-suggestion-status").textContent(), /long.*1/);
            for (const theme of ["light", "dark"]) {
                await page.evaluate(value => AppTheme.apply(value), theme);
                for (const width of [1280, 360]) {
                    await page.setViewportSize({width, height: 800});
                    const message = [f.style, locale, theme, width].join(" ");
                    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, message);
                    assert.equal(await suggestions.evaluate(el => el.scrollWidth <= el.clientWidth), true, message);
                    const button = await apply.boundingBox();
                    const list = await suggestions.boundingBox();
                    assert.ok(button && list && button.y + button.height <= list.y, message);
                    assert.equal(await input.getAttribute("aria-activedescendant"), selected, message);
                }
            }
            await input.fill("env=prod AND");
            await input.press("Enter");
            const error = page.locator("#alerts-search-error");
            await error.waitFor();
            assert.equal(await error.getAttribute("role"), "alert");
            assert.equal(await input.getAttribute("aria-invalid"), "true");
            assert.match(await error.textContent(), /13/);
            assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
        }
        assert.deepEqual(errors, []);
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
