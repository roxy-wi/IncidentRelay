"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const { chromium } = require("playwright");
const f = JSON.parse(process.env.ALERT_INVALIDATION_FIXTURE);
const [a, b, c, d, e, g] = f.ids;
const endpoint = "**/api/alert-groups?*";
const isP1 = url => new URL(url).searchParams.get("priority") === "p1";
const row = id => '#alerts-table tr[data-alert-key="group:' + id + '"]';
const auth = {Authorization: "Bearer " + f.token};

async function run(page) {
    const errors = [];
    const writes = [];
    const requests = [];
    page.setDefaultTimeout(12000);
    page.on("pageerror", error => errors.push(error.message));
    page.on("request", r => {
        const {pathname} = new URL(r.url());
        if (!pathname.startsWith("/api/alert-groups")) return;
        requests.push(r.url());
        if (r.method() !== "GET") writes.push(pathname);
    });
    await page.route("**/*", route => new URL(route.request().url()).origin === f.baseUrl
        ? route.continue() : route.abort());
    const strip = page.locator("section.page > .open-p1");
    const note = strip.locator(".inbox-order-note");
    const check = id => page.locator(row(id) + " input");
    const order = () => page.locator("#alerts-table .alerts-id-link").evaluateAll(
        links => links.map(link => Number(link.dataset.alertId))
    );
    const selected = () => page.locator("#alerts-table input:checked").evaluateAll(
        inputs => inputs.map(input => Number(input.dataset.alertGroupId)).sort((x, y) => x - y)
    );
    const idle = () => page.waitForFunction(() => window.jQuery.active === 0);
    const load = () => page.evaluate(() => loadAlerts());
    async function refresh() {
        const response = page.waitForResponse(r => new URL(r.url()).pathname === "/api/alert-groups"
            && !isP1(r.url()));
        await load();
        const data = await (await response).json();
        await idle();
        return data;
    }
    async function remote(method, id, action, data) {
        const r = await page.context().request[method]("/api/alert-groups/" + id + "/" + action,
            {headers: auth, data});
        assert.ok(r.ok(), action + " returned " + r.status());
    }
    // Hold a real response after the server has rendered it.
    async function delayOne(pattern, matches = () => true) {
        let resume, started;
        const gate = new Promise(resolve => { resume = resolve; });
        const waiting = new Promise(resolve => { started = resolve; });
        let captured = false;
        async function handler(route) {
            if (captured || !matches(route.request().url())) return route.fallback();
            captured = true;
            const response = await route.fetch();
            started();
            await gate;
            await route.fulfill({response});
        }
        await page.route(pattern, handler);
        return {waiting, async release() {
            resume();
            await idle();
            await page.unroute(pattern, handler);
        }};
    }

    // The first pair was captured from the API before three P1s, 97 P2s and a promotion.
    const before = JSON.parse(fs.readFileSync(f.initial, "utf8"));
    await page.route(endpoint, route => route.fulfill({json: isP1(route.request().url()) ? before.p1 : before.list}));
    await page.goto("/alerts?team=" + f.team + "&sort=priority&order=asc");
    await check(a).waitFor();
    await idle();
    await page.unroute(endpoint);
    assert.deepEqual(await order(), before.list.items.map(item => item.id));
    const total = strip.locator(".open-p1-total");
    assert.equal(await total.innerText(), "Open P1 · 1");
    await page.locator("#alerts-select-page").check();
    const toggle = page.locator(row(a) + " .alert-row-toggle");
    await toggle.click();
    requests.length = 0;
    const after = await refresh();
    assert.equal(after.summary.total, 106);
    assert.equal(after.items.length, 25);
    assert.equal(requests.length, 2);
    assert.equal(requests.filter(isP1).length, 1);
    assert.equal(await total.innerText(), "Open P1 · 5");
    assert.equal(await strip.locator("summary").innerText(), "#" + b + " · P3 → P1");
    await note.waitFor();
    const ids = after.items.map(item => item.id);
    const surviving = f.ids.filter(id => ids.includes(id));
    assert.deepEqual(await selected(), surviving);
    assert.ok(!(await order()).some(id => f.arrivals.includes(id)));
    await toggle.click();
    await note.waitFor({state: "hidden"});
    assert.deepEqual(await order(), ids);
    assert.deepEqual(await selected(), surviving);
    assert.ok(await page.locator("#alerts-select-page").evaluate(el => el.indeterminate));
    await refresh();
    await strip.locator("summary").click();
    await strip.locator(".open-p1-changes > a").waitFor();
    assert.equal(await strip.locator(".open-p1-changes > *").count(), 2);
    await strip.locator(".open-p1-viewed").click();
    await remote("put", f.arrivals[0], "priority", {priority: "p2"});
    const replacement = after.items.find(item => item.priority_slug === "p2").id;
    await remote("put", replacement, "priority", {priority: "p1"});
    await refresh();
    assert.equal(await total.innerText(), "Open P1 · 5");
    await strip.locator("summary").click();
    await strip.locator('.open-p1-list a[href*="/alerts/' + replacement + '?"]').waitFor();
    assert.equal(await strip.locator(".open-p1-changes > *").count(), 1);
    assert.equal(await strip.locator(".open-p1-changes > a").count(), 1);
    await strip.locator(".open-p1-viewed").click();
    for (let i = 2; i <= 5; i++) {
        await page.locator("#alerts-next-page").click();
        await page.waitForFunction(number => alertsPagination.page === number, i);
        await idle();
        assert.equal(await strip.locator("summary").innerText(), "Preview");
        assert.deepEqual(await selected(), []);
    }
    assert.equal((await order()).length, 6);

    // Hold a response containing the old selection, resolve and merge remotely.
    await page.goto("/alerts?team=" + f.team + "&sort=id&order=asc");
    await check(g).waitFor();
    await idle();
    const earlyPreview = await delayOne(endpoint, isP1);
    requests.length = 0;
    await load();
    await earlyPreview.waiting;
    await remote("put", f.arrivals[0], "priority", {priority: "p1"});
    await load();
    await load();
    await earlyPreview.release();
    assert.equal(requests.filter(isP1).length, 2);
    assert.equal(await total.innerText(), "Open P1 · 6");

    const results = page.locator("#alerts-bulk-results");
    const ack = page.locator("#alerts-ack-selected");
    const confirm = page.locator("#app-dialog-confirm");
    await check(c).check();
    await check(d).check();
    await check(e).check();
    await ack.click();
    await confirm.waitFor();
    const oldList = await delayOne(endpoint, url => !isP1(url));
    await load();
    await oldList.waiting;
    await remote("post", c, "resolve", {});
    await remote("post", g, "merge", {source_group_ids: [d], reason: "Concurrent merge"});
    await load();
    await page.locator(row(c) + ".alerts-row-resolved").waitFor();
    await confirm.waitFor({state: "hidden"});
    assert.match(await results.innerText(), /list changed/i);
    assert.deepEqual(await selected(), [e]);
    assert.ok(!(await order()).includes(d));
    await oldList.release();
    assert.deepEqual(await selected(), [e]);
    assert.ok(!(await order()).includes(d));
    assert.equal(await page.locator(row(c) + ".alerts-row-resolved").count(), 1);
    assert.deepEqual(writes, []);

    // Permission to read remains, permission to act on one selected group is lost.
    await check(g).check();
    await page.locator("#alerts-shelve-selected").click();
    await page.locator("#alert-shelve-reason").fill("Cancelled by operator");
    await page.keyboard.press("Escape");
    await page.locator("#alert-shelve-modal").waitFor({state: "hidden"});
    assert.equal(await page.locator("#alert-shelve-reason").inputValue(), "");
    assert.equal(await page.evaluate(() => currentShelveBatch), null);
    await page.locator("#alerts-shelve-selected").click();
    await page.locator("#alert-shelve-reason").fill("Should not be submitted");
    await page.route(endpoint, async route => {
        if (isP1(route.request().url())) return route.continue();
        const response = await route.fetch();
        const data = await response.json();
        data.items.find(item => item.id === g).permissions.can_respond = false;
        await route.fulfill({response, json: data});
    });
    await refresh();
    await page.locator("#alert-shelve-modal").waitFor({state: "hidden"});
    assert.equal(await page.locator("#alert-shelve-reason").inputValue(), "");
    assert.equal(await check(g).count(), 0);
    assert.deepEqual(await selected(), [e]);
    await page.unroute(endpoint);
    await refresh();
    await check(g).check();
    await ack.focus();
    await page.keyboard.down("Space");
    await remote("post", g, "acknowledge", {});
    await refresh();
    await page.keyboard.up("Space");
    assert.equal(await confirm.isVisible(), false);
    assert.deepEqual(await selected(), [e, g]);
    assert.equal(await ack.innerText(), "Acknowledge (1)");

    // Query changes must discard later replies to the old filter.
    const delayedFilter = await delayOne(endpoint, url => !isP1(url));
    await load();
    await delayedFilter.waiting;
    await page.locator('[data-inbox-status="resolved"]').click();
    await page.waitForFunction(id => alertsCache.length === 1 && alertsCache[0].id === id, c);
    await delayedFilter.release();
    assert.deepEqual(await order(), [c]);
    assert.deepEqual(await selected(), []);
    await check(c).check();
    const oldTeam = await delayOne(endpoint, url => !isP1(url));
    await load();
    await oldTeam.waiting;
    await page.locator("#global-team-filter").selectOption(String(f.other));
    await page.waitForFunction(() => alertsLastCheck && alertsCache.length === 0);
    await oldTeam.release();
    assert.equal(await total.innerText(), "Open P1 · 1");
    assert.deepEqual(await order(), []);
    assert.deepEqual(await selected(), []);
    assert.equal(await strip.locator("summary").innerText(), "Preview");

    // A denied refresh while detail and preview requests are in flight invalidates all three.
    await page.goto("/alerts?team=" + f.team + "&sort=id&order=asc");
    await check(a).waitFor();
    await idle();
    await check(a).check();
    const detail = await delayOne("**/api/alert-groups/" + b + "?*");
    await page.locator(row(b) + " a").click();
    await detail.waiting;
    const preview = await delayOne(endpoint, isP1);
    await page.route(endpoint, route => isP1(route.request().url()) ? route.fallback()
        : route.fulfill({status: 403, json: {message: "Access revoked"}}));
    await load();
    await preview.waiting;
    await confirm.waitFor();
    await Promise.all([detail.release(), preview.release()]);
    assert.deepEqual(await order(), []);
    assert.deepEqual(await selected(), []);
    assert.equal(await strip.isVisible(), false);
    assert.equal(await page.locator("#alert-details-modal").isVisible(), false);
    assert.equal(await page.locator("#alert-details-overview").textContent(), "");
    assert.equal(await page.locator("#alert-details-title").textContent(), "");
    assert.equal(new URL(page.url()).pathname, "/alerts");
    await confirm.click();
    await page.unroute(endpoint);
    await refresh();
    assert.deepEqual(await selected(), []);
    assert.ok(await check(a).isEnabled());
    assert.deepEqual(errors, []);
    assert.deepEqual(writes, []);

    // After an item-level denial, no subsequent write is sent. The next
    // authorized read keeps eligible, unprocessed IDs for an explicit retry.
    await check(a).check();
    await check(b).check();
    await page.route("**/api/alert-groups/*/acknowledge", route =>
        route.fulfill({status: 403, json: {message: "Permission lost"}}));
    await ack.click();
    await confirm.click();
    await results.locator("li").nth(1).waitFor();
    await idle();
    assert.deepEqual(writes, ["/api/alert-groups/" + a + "/acknowledge"]);
    assert.deepEqual(await selected(), [b]);
    assert.match(await results.innerText(), /Permission lost/);

    // Switching the active access group on Profile clears the hidden table
    // immediately. An older response cannot rehydrate it or its selection.
    const oldGroup = await delayOne(endpoint, url => !isP1(url));
    await load();
    await oldGroup.waiting;
    await page.locator("#topbar-profile").click();
    await page.locator("#profile-active-group").selectOption(String(f.secondGroup));
    await page.locator("#save-active-group").click();
    await page.waitForFunction(id => currentUser.active_group_id === id, f.secondGroup);
    await oldGroup.release();
    assert.deepEqual(await order(), []);
    assert.deepEqual(await selected(), []);
    assert.equal(await results.textContent(), "");
    await page.evaluate(() => navigate("/alerts", true));
    await check(f.foreign).waitFor();
    assert.deepEqual(await order(), [f.foreign]);
    assert.deepEqual(await selected(), []);
    assert.deepEqual(errors, []);
}

(async () => {
    const browser = await chromium.launch({channel: process.env.PLAYWRIGHT_CHANNEL || undefined});
    try {
        const context = await browser.newContext({
            baseURL: f.baseUrl, serviceWorkers: "block", viewport: {width: 1440, height: 900}
        });
        await context.addCookies([
            {name: "incidentrelay_jwt", value: f.token, url: f.baseUrl},
            {name: "incidentrelay_locale", value: "en", url: f.baseUrl}
        ]);
        await run(await context.newPage());
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
