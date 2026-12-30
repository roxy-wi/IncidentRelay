"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const {chromium} = require("playwright");
const f = JSON.parse(process.env.DASHBOARD_FILTERS_FIXTURE);

(async () => {
    const browser = await chromium.launch({headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || undefined});
    const context = await browser.newContext({baseURL: f.baseUrl, hasTouch: true, serviceWorkers: "block"});
    await context.addCookies([{name: "incidentrelay_jwt", value: f.token, url: f.baseUrl},
        {name: "incidentrelay_locale", value: "en", url: f.baseUrl}]);
    const page = await context.newPage();
    await page.addInitScript(() => Object.defineProperty(navigator, "clipboard", {value: {
        writeText: async text => { window.copiedText = text; }, readText: async () => window.copiedText
    }}));
    page.setDefaultTimeout(10000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route("**/*", route => new URL(route.request().url()).origin === f.baseUrl ? route.continue() : route.abort());
    const modal = page.locator("#alert-details-modal");
    const common = modal.locator("#alert-primary-details");
    const chip = common.locator("button.alert-label-chip").filter({hasText: "priority=2"});
    const input = page.locator("#alerts-search");
    const start = "/alerts?team=" + f.team + "&sort=id&order=asc&status=firing&service_id=" + f.services[0];
    const or = "alertname=HighCPU OR alertname=HighMemory";
    const button = (parent, name) => parent.getByRole("button", {name, exact: true});
    async function open() {
        await page.locator('#alerts-table .alerts-id-link[data-alert-id="' + f.cpu + '"]').click();
        await chip.waitFor();
        await chip.click();
    }
    async function result(expression) {
        await page.waitForURL(url => url.pathname === "/alerts" && url.searchParams.get("search") === expression);
        const params = new URL(page.url()).searchParams;
        for (const [k,v] of new URL(start, f.baseUrl).searchParams) assert.equal(params.get(k), v);
        assert.equal(params.get("page"), "1");
        assert.equal(params.get("search_mode"), "labels");
        assert.equal(await input.inputValue(), expression);
        assert.equal(await modal.isVisible(), false);
        await page.locator("#alerts-table .alerts-id-link").first().waitFor();
    }
    try {
        await page.goto(start + "&search_mode=labels&search=" + encodeURIComponent(or));
        await open();
        assert.equal(await common.locator("button.alert-label-chip").count(), 2);
        assert.equal(await common.locator("img").count(), 0);
        await button(common, "Copy condition").click();
        await common.getByText("Copied", {exact: true}).waitFor();
        assert.equal(await page.evaluate(() => navigator.clipboard.readText()), "priority=2");
        await page.screenshot({path: path.join(f.screenshots, f.style + "-label-actions.png")});
        await button(modal, "Copy JSON").click();
        await modal.locator("#alert-label-json-actions").getByText("Copied").waitFor();
        assert.equal(await page.evaluate(() => navigator.clipboard.readText()), await modal.locator("#alert-details-labels").textContent());
        await button(common, "Add with AND").click();
        const combined = "(" + or + ") AND priority=2";
        await result(combined);

        await input.fill("unfinished=");
        await open();
        await button(common, "Search").click();
        await common.getByText(/draft/).waitFor();
        await modal.locator("#close-alert-details").click();
        assert.equal(await input.inputValue(), "unfinished=");
        await page.locator("#alerts-search-cancel").click();
        assert.equal(await input.inputValue(), combined);

        await page.setViewportSize({width: 360, height: 800});
        await page.evaluate(() => AppTheme.apply("dark"));
        await open();
        await modal.locator('[data-alert-details-tab="alerts"]').click();
        const child = modal.locator(".alert-child-label-details").first();
        assert.equal(await child.locator(".alert-label-chip").count(), 0);
        await child.locator("summary").tap();
        await child.locator("button.alert-label-chip").filter({hasText: "quoted="}).tap();
        await button(child, "Copy condition").tap();
        await child.getByText("Copied").waitFor();
        const quoted = "quoted=" + JSON.stringify(f.quoted);
        assert.equal(await page.evaluate(() => navigator.clipboard.readText()), quoted);
        assert.equal(await modal.locator(".app-modal-body").evaluate(el => el.scrollWidth <= el.clientWidth), true);
        await page.screenshot({path: path.join(f.screenshots, f.style + "-label-actions-mobile.png")});
        await page.evaluate(() => {
            navigator.clipboard.writeText = async () => { throw new DOMException("Denied", "NotAllowedError"); };
        });
        await button(child, "Copy condition").tap();
        const fallback = child.locator("textarea");
        await fallback.waitFor();
        assert.equal(await fallback.inputValue(), quoted);
        assert.equal(await fallback.evaluate(el => el.selectionEnd - el.selectionStart), quoted.length);
        await button(child, "Add with OR").tap();
        await result("(" + combined + ") OR " + quoted);

        await page.goto(start + "&search=Monitoring");
        await open();
        assert.equal(await button(common, "Add with AND").count(), 0);
        await button(common, "Search").click();
        await page.locator("#app-dialog-cancel").click();
        assert.equal(await input.inputValue(), "Monitoring");
        await button(common, "Search").click();
        await page.locator("#app-dialog-confirm").click();
        await result("priority=2");
        assert.deepEqual(errors, []);
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
