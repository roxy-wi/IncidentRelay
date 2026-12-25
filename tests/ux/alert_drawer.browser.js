"use strict";

const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const f = JSON.parse(process.env.ALERT_DRAWER_FIXTURE);
const errors = [];

async function openPage(browser, token, options = {}) {
    const context = await browser.newContext({
        baseURL: f.baseUrl, viewport: {width: 1440, height: 900}, serviceWorkers: "block", ...options
    });
    await context.addCookies([
        {name: "incidentrelay_jwt", value: token, url: f.baseUrl},
        {name: "incidentrelay_locale", value: "en", url: f.baseUrl}
    ]);
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    page.on("pageerror", error => errors.push(error.message));
    await page.route("**/*", route => new URL(route.request().url()).origin === f.baseUrl
        ? route.continue() : route.abort());
    return page;
}

async function checkDrawer(page, readOnly) {
    // No queue exists yet. The initial search also excludes this group.
    await page.goto(`/alerts/${f.linked}?team=${f.team}&search=absent`);
    const drawer = page.locator("#alert-details-modal");
    const incident = drawer.locator(".alert-operational-incident-card");
    await incident.waitFor();
    await page.locator("#alerts-table .empty-table-cell").waitFor({state: "attached"});
    assert.match(await drawer.locator("#alert-details-context-assignee").innerText(), /recipient/i);
    assert.match(await incident.locator(".alert-incident-owner").innerText(), /Incident owner[\s\S]*coordinator/i);
    assert.equal(await drawer.locator("#modal-alert-create-incident").isVisible(), false);
    assert.equal(await drawer.locator("#alert-comment-form").isVisible(), !readOnly);
    if (readOnly) {
        assert.equal(await drawer.locator(".alert-details-action-buttons button:visible").count(), 0);
        assert.equal(await drawer.locator(".incident-priority-select").count(), 0);
        await page.keyboard.press("Escape");
        await page.waitForURL(url => url.pathname === "/alerts" && url.searchParams.get("search") === "absent");
        await page.goto("/alerts?status=firing&team=" + f.team);
        await page.locator("#alerts-table .alerts-id-link").first().waitFor();
        assert.equal(await page.locator("#alerts-table .alerts-group-select").count(), 0);
        assert.ok(await page.locator("#alerts-select-page").isDisabled());
        return;
    }
    await page.locator("#close-alert-details").press("Shift+Tab");
    assert.equal(await page.evaluate(() => document.activeElement.id), "close-alert-details-footer");
    await page.keyboard.press("Tab");
    assert.equal(await page.evaluate(() => document.activeElement.id), "close-alert-details");

    for (const width of [1440, 390, 320]) {
        await page.setViewportSize({width, height: 844});
        const rect = await drawer.locator(".app-modal-dialog").boundingBox();
        assert.ok(Math.abs(rect.x + rect.width - width) < 1);
        assert.equal(rect.height, 844);
        assert.ok(width === 1440 ? rect.width < width * 0.75 : rect.width === width);
        assert.ok(await drawer.locator(".app-modal-body").evaluate(el => el.scrollWidth <= el.clientWidth));
        if (width <= 390) {
            const columns = await drawer.locator("#alert-details-tabs button:visible").evaluateAll(tabs =>
                tabs.filter(tab => tab.offsetTop === tabs[0].offsetTop).length);
            assert.equal(columns, width === 320 ? 2 : 3, "Allow space for long tab labels");
        }
        const first = drawer.locator('[data-alert-details-tab="summary"]');
        await first.press("ArrowRight");
        await drawer.locator("#alert-details-details-tab").waitFor();
        await page.keyboard.press("Home");
        await drawer.locator("#alert-details-summary-tab").waitFor();
    }
    const comment = drawer.locator("#alert-comment-body");
    await comment.fill("Keep pending investigation notes");
    await drawer.locator("#modal-alert-ack").click();
    await drawer.locator("#alert-details-context-status").filter({hasText: "Acknowledged"}).waitFor();
    assert.equal(await comment.inputValue(), "Keep pending investigation notes");
    await drawer.locator("#alert-comment-form button").click();
    await drawer.locator("#alert-comments-list").getByText("Keep pending investigation notes").waitFor();
    assert.equal(await comment.inputValue(), "");
    await incident.click();
    await page.waitForURL(url => url.pathname === "/incidents/" + f.incident);
    assert.equal(await drawer.isVisible(), false);
}

async function checkLateResponse(page) {
    const [a, b] = f.ids;
    await page.goto("/alerts?team=" + f.team + "&sort=id&order=asc");
    const open = id => page.locator(`#alerts-table a[data-alert-id="${id}"]`).click();
    const comment = page.locator("#alert-comment-body");
    const first = "**/api/alert-groups/" + a + "/comments";
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    await page.route(first, async route => {
        await gate;
        await route.fulfill({json: [{id: 44, body: "Previous comments"}]});
    });
    const pending = page.waitForRequest(r => r.url().endsWith("/" + a + "/comments"));
    await open(a);
    await pending;
    await comment.fill("Private draft for the first group");
    await page.locator("#close-alert-details").click();
    await open(b);
    await page.locator("#alert-comments-list .alert-comments-empty").waitFor();
    await page.locator("#modal-alert-create-incident").waitFor();
    release();
    await page.waitForFunction(() => window.jQuery.active === 0);
    assert.equal(await comment.inputValue(), "");
    assert.doesNotMatch(await page.locator("#alert-comments-list").innerText(), /Previous comments/);
    await page.keyboard.press("Escape");
    await page.unroute(first);
}

async function checkBulk(page) {
    const [a, b, c, d, e] = f.ids;
    const checkbox = id => page.locator(`#alerts-table input[data-alert-group-id="${id}"]`);
    const selected = () => page.locator("#alerts-table input:checked").evaluateAll(
        inputs => inputs.map(input => Number(input.dataset.alertGroupId)).sort((x, y) => x - y)
    );
    const confirm = page.locator("#app-dialog-confirm");
    const ack = page.locator("#alerts-ack-selected");
    const result = page.locator("#alerts-bulk-results");
    const writes = [];
    page.on("request", r => {
        if (r.method() === "POST" && r.url().endsWith("/acknowledge")) {
            writes.push(Number(new URL(r.url()).pathname.split("/")[3]));
        }
    });
    await page.setViewportSize({width: 1440, height: 900});
    await page.goto(`/alerts?team=${f.team}&sort=id&order=asc`);
    await checkbox(a).check();
    await checkbox(b).check();
    await checkbox(c).check();
    await page.route("**/api/alert-groups/*/acknowledge", route => {
        const id = Number(new URL(route.request().url()).pathname.split("/")[3]);
        return id === a ? route.continue() : route.fulfill({status: 409, json: {message: "Conflict " + id}});
    });
    await ack.click();
    await confirm.click();
    await result.locator("li").nth(1).waitFor();
    await page.waitForFunction(() => window.jQuery.active === 0);
    assert.deepEqual(writes, [a, b, c]);
    assert.deepEqual(await selected(), [b, c]);
    assert.deepEqual(await result.locator("li").allTextContents(), [b, c].map(id => "#" + id + " · Conflict " + id));
    await page.unroute("**/api/alert-groups/*/acknowledge");
    await ack.click();
    await confirm.click();
    await page.locator("#alerts-bulk-actions").waitFor({state: "hidden"});
    await page.waitForFunction(() => window.jQuery.active === 0);
    assert.deepEqual(writes, [a, b, c, b, c]);
    assert.deepEqual(await selected(), []);
    assert.equal(await result.textContent(), "");

    await checkbox(d).check();
    await checkbox(e).check();
    await page.locator("#alerts-shelve-selected").click();
    await page.locator("#alert-shelve-reason").fill("Planned maintenance");
    await page.locator("#confirm-alert-shelve").click();
    await page.locator("#alerts-bulk-actions").waitFor({state: "hidden"});
    await page.waitForFunction(() => window.jQuery.active === 0);
    await checkbox(d).check();
    await checkbox(e).check();
    assert.equal(await ack.isVisible(), false);
    await page.locator("#alerts-unshelve-selected").click();
    await confirm.click();
    await page.locator("#alerts-bulk-actions").waitFor({state: "hidden"});
    await page.waitForFunction(() => window.jQuery.active === 0);

    // A refresh while confirmation is open revokes one ID and resolves the other.
    await checkbox(d).check();
    await checkbox(e).check();
    await ack.click();
    await confirm.waitFor();
    await page.route("**/api/alert-groups?*", async route => {
        const response = await route.fetch();
        const data = await response.json();
        for (const row of data.items) {
            if (row.id === d) row.permissions.can_respond = false;
            if (row.id === e) row.status = "resolved";
        }
        await route.fulfill({response, json: data});
    });
    await page.evaluate(() => loadAlerts());
    await checkbox(d).waitFor({state: "detached"});
    assert.deepEqual(await selected(), []);
    await confirm.waitFor({state: "hidden"});
    assert.match(await result.innerText(), /list changed/i);
    assert.deepEqual(writes, [a, b, c, b, c]);
    await page.waitForFunction(() => window.jQuery.active === 0);
    await page.unroute("**/api/alert-groups?*");
    await page.locator("#reload-alerts").click();
    await checkbox(d).waitFor();

    // Changing the filter during the first POST must stop the rest of the batch.
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    await page.route("**/api/alert-groups/*/acknowledge", async route => {
        await gate;
        await route.fulfill({status: 409, json: {message: "Previous filter"}});
    });
    await checkbox(d).check();
    await checkbox(e).check();
    await ack.click();
    const started = page.waitForRequest(r => r.url().endsWith("/acknowledge"));
    await confirm.click();
    await started;
    assert.ok(await ack.isDisabled());
    await page.locator('[data-inbox-status="acknowledged"]').click();
    await checkbox(a).waitFor();
    release();
    await page.waitForFunction(() => window.jQuery.active === 0);
    assert.equal(writes.length, 6);
    assert.deepEqual(await selected(), []);
    assert.equal(await result.textContent(), "");

    await page.locator('[data-inbox-status="firing"]').click();
    await checkbox(d).check();
    await checkbox(e).check();
    await page.locator("#alerts-merge-selected").click();
    const merged = page.waitForResponse(r => r.url().endsWith("/merge"));
    await confirm.click();
    assert.ok((await merged).ok());
    await checkbox(e).waitFor({state: "detached"});
    assert.deepEqual(await selected(), []);
}

(async () => {
    const browser = await chromium.launch({channel: process.env.PLAYWRIGHT_CHANNEL || undefined});
    try {
        const reader = await openPage(browser, f.reader);
        await checkDrawer(reader, true);
        await reader.context().close();
        const page = await openPage(browser, f.responder);
        await checkDrawer(page, false);
        await checkLateResponse(page);
        const mobile = await openPage(browser, f.responder, {
            hasTouch: true, isMobile: true, viewport: {width: 390, height: 844}
        });
        await require("./alert_queue.browser.js")(mobile, f);
        await mobile.context().close();
        await checkBulk(page);
        assert.deepEqual(errors, []);
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
