"use strict";
const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require("playwright");
const f = JSON.parse(process.env.DASHBOARD_FILTERS_FIXTURE);

(async () => {
    const browser = await chromium.launch({headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || undefined});
    const context = await browser.newContext({baseURL: f.baseUrl, serviceWorkers: "block"});
    await context.addCookies([{name: "incidentrelay_jwt", value: f.token, url: f.baseUrl},
        {name: "incidentrelay_locale", value: "en", url: f.baseUrl}]);
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route("**/*", route => new URL(route.request().url()).origin === f.baseUrl ? route.continue() : route.abort());
    const input = page.locator("#alerts-search");
    const mode = page.locator("#alerts-label-mode");
    async function checkTextMode() {
        assert.equal(await mode.getAttribute("aria-pressed"), "false");
        for (const id of ["alerts-search-apply", "alerts-search-cancel", "alerts-search-suggest", "alerts-search-help"]) {
            assert.equal(await page.locator("#" + id).isVisible(), false, id + " visible in text mode");
        }
    }
    const params = () => new URL(page.url()).searchParams;
    const rows = ids => page.waitForFunction(expected => {
        const actual = [...document.querySelectorAll("#alerts-table .alerts-id-link")].map(el => +el.textContent.slice(1));
        return JSON.stringify(actual) === JSON.stringify(expected);
    }, ids);
    const start = "/alerts?team=" + f.team + "&sort=id&order=asc&status=firing";
    const and = "alertgroup=NET_GOBGPD_GROUP AND priority=2";
    const or = "alertname=HighCPU OR alertname=HighMemory";
    const all = [f.cpu, f.memory, f.split];
    try {
        await page.goto(start);
        await rows(all);
        assert.equal(await page.locator("html").getAttribute("data-interface-style"), f.style);
        await checkTextMode();
        await mode.click();
        assert.equal(await page.locator("#alerts-search-apply").isVisible(), true);
        await input.fill("env=prod AND");
        assert.equal(await page.locator("#alerts-search-cancel").isVisible(), true);
        await mode.click();
        await checkTextMode();
        await input.fill("");
        await rows(all);
        await mode.click();
        await page.locator(".inbox-toolbar").screenshot({path: path.join(f.screenshots, f.style + "-labels.png")});
        await input.fill(and);
        assert.equal(params().has("search"), false);
        await input.press("Enter");
        await rows([f.cpu]);
        assert.equal(params().get("search_mode"), "labels");
        assert.equal(params().get("status"), "firing");
        assert.equal(params().get("search"), and);
        const applied = page.url();
        await input.fill("env=🔥ить AND");
        const refreshed = page.waitForResponse(r => new URL(r.url()).searchParams.get("search") === and);
        await page.evaluate(() => { document.querySelector("#alerts-search").setSelectionRange(3, 3); loadAlerts(); });
        await refreshed;
        assert.equal(await input.inputValue(), "env=🔥ить AND");
        assert.equal(await input.evaluate(el => el === document.activeElement && el.selectionStart), 3);
        await input.press("Enter");
        await page.locator("#alerts-search-error").waitFor();
        assert.match(await page.locator("#alerts-search-error").textContent(), /13/);
        assert.equal(await input.evaluate(el => el.selectionStart), 13);
        assert.equal(page.url(), applied);
        await rows([f.cpu]);
        await input.press("Escape");
        assert.equal(await input.inputValue(), and);
        // The slow submission must neither replace a newer result nor permit a bulk write.
        await page.locator("#alerts-select-page").check();
        let release;
        const gate = new Promise(resolve => { release = resolve; });
        const slow = "alertname=HighMemory";
        const isSlow = request => new URL(request.url()).searchParams.get("search") === slow;
        await page.route("**/api/alert-groups?*", async route => {
            if (isSlow(route.request())) await gate;
            await route.continue();
        });
        const requested = page.waitForRequest(isSlow);
        await input.fill(slow);
        await input.press("Enter");
        await requested;
        assert.equal(await page.locator("#alerts-ack-selected").isDisabled(), true);
        await input.fill(or);
        await page.locator("#alerts-search-apply").click();
        await rows([f.cpu, f.memory]);
        const late = page.waitForResponse(isSlow);
        release();
        await (await late).finished();
        await page.waitForFunction(() => $.active === 0);
        assert.equal(params().get("search"), or);
        assert.equal(await page.locator("#alerts-table input:checked").count(), 0);
        await page.reload();
        await rows([f.cpu, f.memory]);
        assert.equal(await input.inputValue(), or);
        await page.locator("#alerts-table .alerts-id-link").first().click();
        await page.waitForURL(url => url.pathname === "/alerts/" + f.cpu);
        assert.equal(params().get("search_mode"), "labels");
        await page.goBack();
        await page.waitForURL(url => url.pathname === "/alerts");
        await rows([f.cpu, f.memory]);
        await page.setViewportSize({width: 360, height: 800});
        await page.evaluate(() => AppTheme.apply("dark"));
        await input.fill('note="А+Б &#"');
        await page.locator("#alerts-search-apply").click();
        await rows([f.cpu]);
        assert.equal(params().get("search"), 'note="А+Б &#"');
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
        await page.locator(".inbox-toolbar").screenshot({path: path.join(f.screenshots, f.style + "-label-mobile.png")});
        await page.locator("#alerts-reset-filters").click();
        await rows(all);
        assert.equal(params().has("search_mode"), false);
        await page.goto(start + "&search_mode=labels&search=env%3Dprod%20AND");
        await page.locator("#alerts-search-error").waitFor();
        assert.equal(await page.locator("#alerts-table .alerts-id-link").count(), 0);
        const invalid = page.waitForResponse(r => r.status() === 400 &&
            new URL(r.url()).searchParams.get("search_mode") === "labels");
        await page.locator('[data-inbox-status="resolved"]').click();
        await invalid;
        assert.equal(await page.evaluate(() => AlertFilterState.saved("alerts").has("search_mode")), false);
        await page.locator("#alerts-reset-filters").click();
        await rows(all);
        await input.fill(and);
        await checkTextMode();
        await mode.click();
        assert.equal(await input.inputValue(), and);
        await input.press("Enter");
        await rows([f.cpu]);
        await page.evaluate(() => openAlertAnalyticsInboxSearch("Monitoring"));
        await rows(all);
        assert.equal(params().has("search_mode"), false);
        await checkTextMode();
        assert.deepEqual(errors, []);
    } catch (error) {
        console.error(errors, page.url(), await page.locator("#alerts-search-error").textContent());
        throw error;
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
