"use strict";

const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const f = JSON.parse(process.env.INCIDENT_RESPONSE_FIXTURE);

async function enter(page, item, fromAlerts) {
    if (fromAlerts) {
        await page.goto(`/alerts?team=${f.team}&search=${item.name}&status=firing`);
        await page.locator(`#alerts-table a[data-alert-id="${item.primary}"]`).click();
        await page.locator("#alert-details-modal .alert-operational-incident-card").click();
    } else {
        await page.goto("/");
        await page.locator(".notification-center-badge").waitFor();
        await page.locator(".notification-center-button").click();
        await page.locator(`.notification-center-open[href="/incidents/${item.id}"]`).click();
    }
    await page.waitForURL(url => url.pathname === "/incidents/" + item.id);
    await page.locator("#incident-details-title").filter({hasText: item.name}).waitFor();
    await page.locator("#incident-critical-links .incident-recipient strong").getByText("Recipient", {exact: true})
        .waitFor({state: "attached"});
}

async function respond(page, item, fromAlerts) {
    const api = "/api/incidents/" + item.id;
    const get = async (suffix = "") => {
        const response = await page.request.get(api + suffix);
        assert.equal(response.status(), 200);
        return response.json();
    };
    const status = page.locator("#incident-details-status");
    const reload = page.locator("#incident-details-reload");
    const input = page.locator("#incident-comment-input");
    const send = page.locator("#incident-comment-add");
    const cause = page.locator("#incident-root-cause");
    const save = page.locator("#incident-resolution-save");
    const ready = async () => {
        await page.locator("#incident-details-assignee:enabled").waitFor();
        await page.locator("#incident-comments-list .overview-empty").filter({hasText: "Loading..."})
            .waitFor({state: "detached"});
    };
    const afterRefresh = async action => {
        const [refreshed] = await Promise.all([
            page.waitForResponse(r => r.url().endsWith(api + "/comments") && r.request().method() === "GET"),
            action()
        ]);
        assert.equal(refreshed.status(), 200);
        await refreshed.finished();
        await ready();
    };
    const body = "Investigating " + item.name;
    await ready();
    await afterRefresh(() => page.locator("#incident-assign-me").click());
    assert.equal((await get()).assignee_id, f.user);
    await afterRefresh(() => status.selectOption("investigating"));
    assert.equal(await status.inputValue(), "investigating");
    await page.locator("#incident-tab-comments").click();
    await input.fill(body);
    await cause.fill("Local analysis");
    if (!fromAlerts) {
        const changed = await page.request.patch(api, {
            headers: {Authorization: "Bearer " + f.otherToken},
            data: {row_version: (await get()).row_version, root_cause: "Other responder"}
        });
        assert.equal(changed.status(), 200);
        const conflict = page.waitForResponse(r => r.request().method() === "PATCH" && r.url().endsWith(api));
        await save.click();
        assert.equal((await conflict).status(), 409);
        await afterRefresh(() => reload.click());
        assert.equal(await cause.inputValue(), "Other responder");
        assert.equal(await input.inputValue(), body);
        await page.locator("#incident-resolution-draft").getByText("Local analysis", {exact: false}).waitFor();
        await page.locator("#incident-restore-draft").click();
        assert.equal((await get()).root_cause, "Other responder");
    }
    // Drop a request before delivery, or let the server commit and lose just the reply.
    const comments = api + "/comments";
    let posts = 0;
    await page.route(comments, async route => {
        if (route.request().method() !== "POST") return route.continue();
        posts += 1;
        if (posts > 1) return route.continue();
        if (fromAlerts) {
            assert.equal((await route.fetch()).status(), 201);
            assert.ok(await send.isDisabled());
            await input.fill("Next observation");
        }
        await route.abort("internetdisconnected");
    });
    await send.click();
    await page.locator("#incident-details-error").waitFor();
    const unsent = fromAlerts ? "Next observation" : body;
    assert.equal(await input.inputValue(), unsent);
    assert.ok(await send.isDisabled(), "Unconfirmed comment must not be sent twice");
    assert.ok(await reload.isVisible());
    await page.screenshot({path: "tests/.tmp/response-" + item.name + "-interrupted.png"});
    assert.equal((await get("/comments")).length, fromAlerts ? 1 : 0);
    if (fromAlerts) {
        // A successful incident GET alone cannot confirm a comment.
        await page.route(comments, route => route.fulfill({status: 503, json: {message: "Unavailable"}}), {times: 1});
        await reload.click();
        await page.locator("#incident-comments-list").getByText("Unavailable").waitFor();
        assert.ok(await send.isDisabled());
        assert.equal(await input.inputValue(), unsent);
    }
    await afterRefresh(() => reload.click());
    assert.equal(posts, 1);
    assert.equal(await input.inputValue(), unsent);
    if (!fromAlerts) await afterRefresh(() => send.click());
    await page.locator("#incident-comments-list .incidents-comment-text").getByText(body).waitFor();
    assert.equal(posts, fromAlerts ? 1 : 2);
    assert.equal(await input.inputValue(), fromAlerts ? unsent : "");
    assert.equal((await get("/comments")).length, 1);
    assert.equal(await cause.inputValue(), "Local analysis");
    await page.locator("#incident-resolution-summary").fill("Restored " + item.name);
    if (!fromAlerts) {
        await page.route(api, route => route.abort("internetdisconnected"), {times: 1});
        await save.click();
        await page.locator("#incident-details-error").waitFor();
        assert.ok(await save.isDisabled());
        assert.equal(await cause.inputValue(), "Local analysis");
        await page.route(api, route => route.fulfill({status: 503, json: {message: "Still offline"}}), {times: 1});
        await reload.click();
        await page.locator("#incident-details-error").getByText("Still offline.").waitFor();
        assert.ok(await status.isDisabled());
        assert.ok(await save.isDisabled());
        assert.equal(await cause.inputValue(), "Local analysis");
        assert.equal(await page.locator("#incident-critical-count").textContent(), "1");
        await afterRefresh(() => reload.click());
        assert.equal(await cause.inputValue(), "Local analysis");
    }
    await afterRefresh(() => save.click());
    assert.equal((await get()).root_cause, "Local analysis");

    await page.locator("#incident-tab-links").click();
    const picker = page.locator("#incident-link-alert-group-id + .ts-wrapper");
    await picker.locator(".ts-control input").fill("#" + item.symptom);
    await picker.locator(`[data-selectable][data-value="${item.symptom}"]`).click();
    await page.locator("#incident-link-relation").selectOption("symptom");
    await page.locator("#incident-link-alert-group").click();
    assert.ok((await page.locator("#app-dialog-message").innerText()).includes("Slow " + item.name));
    await page.locator("#app-dialog-confirm").click();
    await page.locator("#incident-linked-alert-groups-count").getByText("2").waitFor();
    if (fromAlerts) {
        // The server resolved this incident. An interrupted reply must not trigger a replay.
        await page.route(api + "/status", async route => {
            assert.equal((await route.fetch()).status(), 200);
            await route.abort("internetdisconnected");
        }, {times: 1});
        await status.selectOption("resolved");
        await reload.waitFor();
        assert.ok(await status.isDisabled());
        assert.equal(await status.inputValue(), "investigating");
        await afterRefresh(() => reload.click());
    } else {
        await afterRefresh(() => status.selectOption("resolved"));
    }
    assert.equal(await status.inputValue(), "resolved");
    assert.equal((await get()).workflow_status, "resolved");
    const links = await get("/alert-groups");
    assert.equal(links.length, 2);
    assert.equal(links.find(link => link.alert_group_id === item.symptom).relation_type, "symptom");
    assert.ok(links.every(link => link.alert_group.status === "firing"));
    await afterRefresh(() => page.locator("#incident-reopen-action").click());
    assert.equal(await status.inputValue(), "investigating");
    assert.equal((await get()).resolution_summary, "Restored " + item.name);
    await page.locator("#incident-tab-history").click();
    await page.locator("#incident-events").getByText(body, {exact: true}).waitFor();
    await page.locator("#incident-events").getByText("Resolved → Investigating", {exact: true}).waitFor();
    await page.screenshot({path: "tests/.tmp/response-" + item.name + "-reopened.png"});
    if (fromAlerts) {
        await page.goBack();
        await page.waitForURL(url => url.pathname === "/alerts/" + item.primary);
        await page.locator("#alert-details-modal .alert-operational-incident-card").waitFor();
        await page.locator("#close-alert-details").click();
        await page.waitForURL(url => url.pathname === "/alerts");
        const query = new URL(page.url()).searchParams;
        assert.equal(query.get("team"), String(f.team));
        assert.equal(query.get("search"), item.name);
        assert.equal(query.get("status"), "firing");
        await page.locator(`#alerts-table a[data-alert-id="${item.primary}"]`).waitFor();
    } else {
        await page.locator("#incident-back").click();
        await page.locator(".incident-title-button").filter({hasText: item.name}).waitFor();
    }
}

async function checkNotificationReturn(page, item) {
    // Exercise the real service worker without showing an OS notification or sending a push.
    await page.waitForFunction(() => navigator.serviceWorker.controller);
    const [worker] = page.context().serviceWorkers();
    const focused = await worker.evaluate(async url => {
        const event = new Event("notificationclick");
        let navigation;
        event.notification = {data: {url}, close() {}};
        event.waitUntil = promise => { navigation = promise; };
        // Chrome grants OS focus only for a trusted click. Record that call in this test profile.
        const focus = WindowClient.prototype.focus;
        let called = false;
        WindowClient.prototype.focus = async function () { called = true; return this; };
        try {
            self.dispatchEvent(event);
            await navigation;
            return called;
        } finally {
            WindowClient.prototype.focus = focus;
        }
    }, "/incidents/" + item.id);
    assert.ok(focused);
    await page.waitForURL(url => url.pathname === "/incidents/" + item.id);
    await page.locator("#incident-tab-comments").click();
    assert.equal(await page.locator("#incident-comment-input").inputValue(), "Next observation");
    await page.locator("#incident-comment-add:enabled").waitFor();
}

async function main() {
    const browser = await chromium.launch({channel: process.env.PLAYWRIGHT_CHANNEL || undefined});
    try {
        for (const [index, item] of f.cases.entries()) {
            const fromAlerts = index === 1;
            const context = await browser.newContext({
                baseURL: f.baseUrl, viewport: {width: fromAlerts ? 390 : 1440, height: 900}
            });
            await context.addCookies([
                {name: "incidentrelay_jwt", value: f.token, url: f.baseUrl},
                {name: "incidentrelay_locale", value: "en", url: f.baseUrl}
            ]);
            const page = await context.newPage();
            page.setDefaultTimeout(15000);
            const errors = [];
            page.on("pageerror", error => errors.push(error.message));
            await context.route("**/*", route => new URL(route.request().url()).origin === f.baseUrl
                ? route.continue() : route.abort());
            try {
                await enter(page, item, fromAlerts);
                await respond(page, item, fromAlerts);
                if (fromAlerts) await checkNotificationReturn(page, item);
                assert.deepEqual(errors, []);
            } catch (error) {
                console.error(item.name, errors, await page.locator("#incident-details-error").textContent());
                await page.screenshot({path: "tests/.tmp/response-error.png"});
                throw error;
            } finally {
                await context.close();
            }
        }
    } finally {
        await browser.close();
    }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
