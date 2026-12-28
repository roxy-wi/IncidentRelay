"use strict";

const assert = require("node:assert/strict");

// Replay responses for the same query. Never send a mutation to reorder the fixture.
module.exports = async function checkStableQueue(page, fixture) {
    const [a, b, c, d, e] = fixture.ids;
    const initial = [a, b, c, d, e];
    const moved = [e, a, b, c, d];
    const latest = [c, d, b, e, a];
    const row = id => page.locator('#alerts-table tr[data-alert-key="group:' + id + '"]');
    const order = () => page.locator("#alerts-table .alerts-id-link").evaluateAll(
        links => links.map(link => Number(link.dataset.alertId))
    );
    const note = page.locator("section.page > .open-p1 .inbox-order-note");
    const selected = () => page.locator("#alerts-table input:checked").evaluateAll(
        inputs => inputs.map(input => Number(input.dataset.alertGroupId))
    );
    async function settled(ids) {
        await note.waitFor({state: "hidden"});
        assert.deepEqual(await order(), ids);
        assert.equal(await page.locator("#alerts-table .inbox-gap").count(), 0);
    }

    const inbox = page.waitForResponse(r => {
        const url = new URL(r.url());
        return url.pathname === "/api/alert-groups" && !url.searchParams.has("priority");
    });
    await page.goto("/alerts?team=" + fixture.team + "&status=firing&sort=id&order=asc");
    const data = await (await inbox).json();
    await row(b).waitFor();
    await page.evaluate(() => document.fonts.ready);
    assert.deepEqual(await order(), initial);
    assert.equal(await page.locator("#alerts-table .ui-skeleton-row").count(), 0);
    const byId = new Map(data.items.map(item => [item.id, item]));
    let snapshot;
    await page.route("**/api/alert-groups?*", route => {
        const params = new URL(route.request().url()).searchParams;
        if (params.has("priority")) return route.continue();
        return route.fulfill({json: snapshot});
    });
    async function refresh(ids, changes = {}) {
        snapshot = {...data, items: ids.map(id => ({...byId.get(id), ...changes[id]}))};
        await page.evaluate(() => {
            window.previousInbox = alertsCache;
            loadAlerts();
        });
        await page.waitForFunction(() => alertsCache !== window.previousInbox);
        await page.evaluate(() => { delete window.previousInbox; });
    }

    const cdp = await page.context().newCDPSession(page);
    async function press(target) {
        await target.evaluate(el => el.scrollIntoView({block: "center", behavior: "instant"}));
        // A scroll hold must not mask a broken pointer hold.
        await page.waitForFunction(() => !inboxOrder.busy());
        const box = await target.boundingBox();
        await cdp.send("Input.dispatchTouchEvent", {
            type: "touchStart", touchPoints: [{x: box.x + box.width / 2, y: box.y + box.height / 2}]
        });
    }
    const release = type => cdp.send("Input.dispatchTouchEvent", {type, touchPoints: []});

    // Keep the original checkbox through two refreshes. The check itself cannot hold the queue.
    const checkbox = row(b).locator("input");
    await press(checkbox);
    await refresh(moved);
    await note.waitFor();
    assert.deepEqual(await order(), initial);
    await refresh(latest, {[e]: {status: "acknowledged", assignee: "Responder", assignee_details: null,
        shelved: true, priority_slug: "p1", priority: "p1"}});
    assert.deepEqual(await order(), initial);
    assert.equal(await row(e).locator(".ir-priority").getAttribute("data-priority"), "p1");
    assert.match(await row(e).locator(".inbox-state").innerText(), /Acknowledged/i);
    assert.match(await row(e).locator(".inbox-state").innerText(), /Shelved/i);
    const handling = row(e).locator(".inbox-state .ir-handling");
    assert.equal(await handling.count(), 2);
    assert.ok(await handling.locator(".fa-clock[aria-hidden=true]").isVisible());
    const colors = await handling.evaluateAll(items => items.map(item => getComputedStyle(item).color));
    assert.notEqual(colors[0], colors[1], "Shelving must not obscure the handling status");
    assert.match(await row(e).locator(".inbox-assignee").innerText(), /Responder/);
    await release("touchEnd");
    await page.locator("#alerts-table input:checked").waitFor();
    await settled(latest);
    assert.deepEqual(await selected(), [b]);
    await checkbox.uncheck();

    // A cancelled gesture must release the order without opening anything.
    await press(row(d).locator(".alerts-id-link"));
    await refresh(initial);
    await release("touchCancel");
    await settled(initial);
    assert.equal(await page.locator("#alert-details-modal").isVisible(), false);

    const toggle = row(b).locator(".alert-row-toggle");
    await toggle.focus();
    await page.keyboard.down("Space");
    await refresh(moved);
    await page.keyboard.up("Space");
    await page.locator("#alerts-table .alert-row-details").waitFor();
    assert.equal(await toggle.getAttribute("aria-expanded"), "true");
    assert.deepEqual(await order(), initial);
    await page.keyboard.press("Escape");
    await settled(moved);
    assert.ok(await toggle.evaluate(el => document.activeElement === el));

    // A group above the target disappears. Its empty slot must keep the same height.
    await press(checkbox);
    const before = await checkbox.boundingBox();
    await refresh([a, b, c, d]);
    await note.waitFor();
    assert.equal(await row(e).count(), 0);
    assert.ok(Math.abs((await checkbox.boundingBox()).y - before.y) <= 1);
    await refresh(initial);
    assert.equal(await row(e).count(), 0);
    await release("touchCancel");
    await settled(initial);

    // A new response can also undo an earlier, deferred move.
    await press(checkbox);
    await refresh(moved);
    await note.waitFor();
    await refresh(initial);
    await settled(initial);
    await release("touchCancel");
    assert.deepEqual(await selected(), []);

    // Arrivals stay outside a page selection, and a departed group cannot receive a tap.
    const arrival = e + 1000;
    byId.set(arrival, {...byId.get(a), id: arrival});
    const replacement = [arrival, e, a, c, d];
    await press(checkbox);
    await refresh(replacement);
    assert.equal(await row(b).count(), 0);
    assert.equal(await row(arrival).count(), 0);
    await release("touchEnd");
    await settled(replacement);
    assert.deepEqual(await selected(), []);
    await page.locator("#alerts-select-page").check();
    await refresh(initial);
    await settled(initial);
    assert.deepEqual(await selected(), [a, c, d, e]);
    await page.locator("#alerts-clear-selection").click();

    // Keep the drawer and its draft intact, then reconcile on close.
    await row(b).locator(".alerts-id-link").click();
    const drawer = page.locator("#alert-details-modal");
    await drawer.locator("#alert-comment-body").fill("operator draft");
    await refresh(latest);
    await drawer.locator(".inbox-order-note").waitFor();
    assert.deepEqual(await order(), initial);
    assert.equal(await drawer.locator("#alert-comment-body").inputValue(), "operator draft");
    await page.keyboard.press("Escape");
    await settled(latest);
    assert.ok(await row(b).locator(".alerts-id-link").evaluate(el => document.activeElement === el));
};
