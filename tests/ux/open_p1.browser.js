"use strict";

const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const f = JSON.parse(process.env.OPEN_P1_FIXTURE);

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
        const page = await context.newPage();
        page.setDefaultTimeout(10000);
        const requests = [];
        const writes = [];
        const errors = [];
        page.on("pageerror", error => errors.push(error.message));
        page.on("request", r => {
            const url = new URL(r.url());
            if (url.pathname === "/api/alert-groups") requests.push(url.searchParams);
            if (url.pathname.startsWith("/api/alert-groups/") && r.method() !== "GET") writes.push(url.pathname);
        });
        await page.route("**/*", route => new URL(route.request().url()).origin === f.baseUrl
            ? route.continue() : route.abort());
        const strip = page.locator("section.page > .open-p1");
        const dialog = page.locator("#alert-details-modal .open-p1");
        async function total(count) {
            await strip.locator(".open-p1-total").filter({hasText: "Open P1 · " + count}).waitFor();
        }
        async function refreshed(button) {
            const response = page.waitForResponse(r => {
                const url = new URL(r.url());
                return url.pathname === "/api/alert-groups" && url.searchParams.get("priority") === "p1";
            });
            await button.click();
            await (await response).finished();
        }
        await page.goto("/alerts?team=" + f.team + "&priority=p3");
        const row = page.locator('#alerts-table a[data-alert-id="' + f.id + '"]');
        await total(103);
        await row.waitFor();
        const reload = page.locator("#reload-alerts");
        const stripReload = strip.locator(".open-p1-refresh");
        assert.ok(await reload.isVisible());
        assert.ok(await stripReload.isHidden());
        assert.equal(requests.length, 2);
        const p1 = requests.find(params => params.get("priority") === "p1");
        assert.deepEqual(p1.getAll("status"), ["firing", "acknowledged", "silenced"]);
        assert.equal(p1.get("team_id"), String(f.team));
        assert.equal(p1.has("page_size"), false);
        assert.equal(await strip.locator("summary").textContent(), "Preview");
        assert.ok((await strip.boundingBox()).height <= 42);
        assert.match(await strip.locator(".open-p1-scope").textContent(), /Payments/);
        const list = await strip.locator("a.open-p1-total").getAttribute("href");
        await row.click();
        await dialog.waitFor();
        await page.locator("#alert-details-summary > *").first().waitFor({state: "attached"});
        await page.locator("#alert-comment-body").fill("draft");
        // A refresh updates both strips, but only the open drawer should announce it.
        await page.evaluate(() => {
            window.p1Announcements = [];
            const observer = new MutationObserver(records => {
                for (const {target} of records) {
                    if (target.textContent) window.p1Announcements.push({
                        inDrawer: !!target.closest("#alert-details-modal"), text: target.textContent
                    });
                }
            });
            for (const region of document.querySelectorAll(".open-p1-announcement[role=status][aria-atomic=true]")) {
                observer.observe(region, {childList: true});
            }
        });
        const promotion = await context.request.put("/api/alert-groups/" + f.id + "/priority", {
            data: {priority: "p1"}, headers: {Authorization: "Bearer " + f.token}
        });
        assert.equal(promotion.status(), 200);
        const refresh = dialog.locator(".open-p1-refresh");
        const before = await refresh.boundingBox();
        await refreshed(refresh);
        await total(104);
        const change = "#" + f.id + " · P3 → P1";
        assert.equal(await dialog.locator("summary").textContent(), change);
        assert.equal(await strip.locator("summary").textContent(), change);
        assert.match(await page.locator("#alert-details-subtitle").textContent(), /P1$/);
        assert.match(await page.locator("#alert-details-priority").textContent(), /P1/);
        await page.locator("#alert-details-modal .incident-priority-current").filter({hasText: "P1"}).waitFor();
        assert.deepEqual(await refresh.boundingBox(), before);
        assert.equal(await page.locator("#alert-comment-body").inputValue(), "draft");
        assert.equal(await page.locator("#alerts-table a[data-alert-id]").count(), 0);

        // Only the auxiliary request fails. Do not lose the last count or the local draft.
        await page.route("**/api/alert-groups?*", route =>
            new URL(route.request().url()).searchParams.get("priority") === "p1"
                ? route.fulfill({status: 503, json: {}}) : route.continue());
        await refreshed(refresh);
        await dialog.locator(".open-p1-freshness").filter({hasText: "Update unavailable"}).waitFor();
        assert.match(await dialog.locator(".open-p1-freshness").textContent(), /Checked at/);
        assert.deepEqual(await refresh.boundingBox(), before);
        assert.equal(await dialog.locator("summary").textContent(), change);
        await total(104);
        await page.unroute("**/api/alert-groups?*");
        await refreshed(refresh);
        await dialog.locator(".open-p1-freshness").filter({hasText: "Manual"}).waitFor();
        const announcements = await page.evaluate(() => window.p1Announcements);
        assert.equal(announcements.length, 1, "Do not repeat a P1 change on failure or recovery");
        assert.ok(announcements[0].inDrawer && announcements[0].text.includes(change));
        await dialog.locator("summary").click();
        await dialog.locator(".open-p1-changes a").waitFor();
        assert.equal(await dialog.locator(".open-p1-changes a").count(), 1);
        assert.equal(await dialog.locator(".open-p1-list a").count(), 25);
        await page.keyboard.press("Escape");
        assert.equal(await dialog.locator("summary").evaluate(el => el === document.activeElement), true);
        await dialog.locator("summary").click();
        await dialog.locator(".open-p1-changes a").waitFor();
        await dialog.locator(".open-p1-viewed").click();
        assert.equal(await dialog.locator("summary").textContent(), "Preview");
        assert.equal(await page.locator("#alert-comment-body").inputValue(), "draft");
        assert.equal(new URL(page.url()).searchParams.get("priority"), "p3");
        assert.deepEqual(writes, []);

        // The link is a regular, paginated inbox. An identical list costs no second GET.
        requests.length = 0;
        await page.goto(list);
        await total(104);
        await page.locator("#alerts-table a[data-alert-id]").first().waitFor();
        assert.equal(requests.length, 1);
        await refreshed(page.locator("#reload-alerts"));
        assert.equal(requests.length, 2);
        assert.equal(await strip.locator("summary").textContent(), "Preview");
        for (const [width, height, minimum] of [[1440, 900, 9], [390, 844, 4], [320, 844, 3]]) {
            await page.setViewportSize({width, height});
            assert.ok(await reload.isVisible() && await stripReload.isHidden());
            if (width === 320) {
                const shift = await strip.evaluate(async el => {
                    await document.fonts.ready;
                    const freshness = el.querySelector(".open-p1-freshness");
                    const original = freshness.textContent;
                    const button = document.querySelector("#reload-alerts");
                    const top = button.getBoundingClientRect().top;
                    try {
                        el.classList.add("is-stale");
                        freshness.textContent = "Geprüft um 23:13 · ⚠ Aktualisierung nicht verfügbar";
                        return button.getBoundingClientRect().top - top;
                    } finally {
                        el.classList.remove("is-stale");
                        freshness.textContent = original;
                    }
                });
                assert.ok(Math.abs(shift) < 1, "The retry control moved on a long stale warning");
            }
            const layout = await page.evaluate(async () => {
                await document.fonts.ready;
                window.scrollTo(0, 0);
                const nav = document.querySelector(".mobile-nav").getBoundingClientRect();
                const bottom = nav.height ? nav.top : innerHeight;
                const rows = [...document.querySelectorAll("#alerts-table .alerts-row")];
                const wrapper = document.querySelector("#alerts-inbox-panel .table-wrapper");
                return {
                    overflow: document.documentElement.scrollWidth > innerWidth || wrapper.scrollWidth > wrapper.clientWidth,
                    visible: rows.filter(row => row.getBoundingClientRect().bottom <= bottom).length
                };
            });
            assert.equal(layout.overflow, false, "inbox must fit at " + width);
            assert.ok(layout.visible >= minimum, "only " + layout.visible + " complete filtered rows at " + width);

            // An off-screen P1 can change while the operator is reading a later row.
            // A sticky desktop header may cover an otherwise visible element.
            const toggle = page.locator("#alerts-table .alert-row-toggle").nth(10);
            await toggle.evaluate(el => el.scrollIntoView({block: "center", behavior: "instant"}));
            await toggle.focus();
            await page.evaluate(() => loadAlerts());
            await page.waitForFunction(() => window.jQuery.active === 0);
            const visible = await strip.evaluate(el => {
                const header = document.querySelector("header.topbar");
                const top = getComputedStyle(header).position === "sticky"
                    ? header.getBoundingClientRect().bottom : 0;
                return scrollY > 0 && ["summary", ".open-p1-total", ".open-p1-freshness"].every(selector => {
                    const item = el.querySelector(selector);
                    const box = item.getBoundingClientRect();
                    return box.top >= top - 0.5 && box.bottom <= innerHeight &&
                        item.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
                });
            });
            assert.ok(visible, "critical signal hidden on scroll at " + width);
            assert.ok(await toggle.evaluate(el => el === document.activeElement));
            await page.evaluate(() => { document.activeElement.blur(); window.scrollTo(0, 0); });
        }
        await page.locator("#alerts-toggle-filters").click();
        await page.locator("#alerts-sort").waitFor();
        await page.locator("#alerts-toggle-filters").click();
        await page.locator("#alerts-toggle-actions").click();
        await page.locator("#alerts-actions").waitFor();
        await page.keyboard.press("Escape");
        await page.locator("#alerts-actions").waitFor({state: "hidden"});
        await page.setViewportSize({width: 1440, height: 900});
        const selected = page.locator("#alerts-table input[data-alert-group-id]").first();
        await selected.check();
        await page.route("**/api/alert-groups?*", route => route.fulfill({status: 503, json: {}}));
        await refreshed(page.locator("#reload-alerts"));
        await page.locator("#app-dialog-confirm").click();
        await total(104);
        assert.equal(await selected.isDisabled(), true);
        assert.equal(await page.locator("#alerts-table a[data-alert-id]").count(), 25);
        assert.match(await page.locator("#alerts-freshness").textContent(), /Checked at.*Update unavailable/);
        await page.unroute("**/api/alert-groups?*");
        await refreshed(page.locator("#reload-alerts"));
        await page.locator("#alerts-table input[data-alert-group-id]:enabled").first().waitFor();
        assert.equal(await selected.isChecked(), false);
        await page.locator("#alerts-auto-refresh").check();
        assert.match(await strip.locator(".open-p1-freshness").textContent(), /Auto 30 s/);
        await page.locator("#alerts-auto-refresh").uncheck();
        assert.equal(await strip.locator("summary").textContent(), "Preview");

        const firstPage = await page.locator("#alerts-table .alerts-id-link").allTextContents();
        await page.locator("#alerts-next-page").click();
        await page.waitForFunction(() => document.querySelector('[data-alerts-counter="from"]').textContent === "26");
        assert.equal(new URL(page.url()).searchParams.get("page"), "2");
        const secondPage = await page.locator("#alerts-table .alerts-id-link").allTextContents();
        assert.equal(secondPage.length, 25);
        assert.ok(secondPage.every(id => !firstPage.includes(id)));
        await page.locator('[data-inbox-status="silenced"]').click();
        await page.waitForFunction(() => document.querySelector('[data-alerts-counter="from"]').textContent === "1");
        assert.equal(new URL(page.url()).searchParams.get("page"), "1");
        assert.deepEqual(new URL(page.url()).searchParams.getAll("status"), ["silenced"]);
        assert.equal(await page.locator("#alerts-table .alerts-row-silenced").count(), 25);

        // A custom priority in a shared URL must survive the initial filter setup.
        await page.goto("/alerts?priority=p0&team=" + f.team);
        await page.locator('#alerts-table a[data-alert-id="' + f.urgent + '"]').waitFor();
        assert.equal(await page.locator("#alerts-table .alerts-row").count(), 1);
        assert.equal(await page.locator("#alerts-table .ir-priority").textContent(), "P0");
        assert.equal(new URL(page.url()).searchParams.get("priority"), "p0");
        assert.match(await page.locator("#priority-filter option:checked").textContent(), /Emergency/);
        await total(104);

        // Incomplete data on the first observation cannot establish an all-clear.
        await page.route("**/api/alert-groups?*", route =>
            new URL(route.request().url()).searchParams.get("priority") === "p1"
                ? route.fulfill({json: {items: []}}) : route.continue());
        await page.goto("/alerts?priority=p3&team=" + f.other);
        await strip.locator(".open-p1-freshness").filter({hasText: "Update unavailable"}).waitFor();
        await total("—");
        await page.unroute("**/api/alert-groups?*");
        await refreshed(reload);
        await total(3);
        assert.equal(await strip.locator("summary").textContent(), "Preview");
        let release, blocked;
        const gate = new Promise(resolve => { release = resolve; });
        const waiting = new Promise(resolve => { blocked = resolve; });
        await page.route("**/api/alert-groups?*", async route => {
            const query = new URL(route.request().url()).searchParams;
            if (query.get("priority") === "p1" && query.get("team_id") === String(f.other)) {
                const response = await route.fetch();
                blocked();
                await gate;
                await route.fulfill({response});
            } else {
                await route.continue();
            }
        });
        await page.locator("#reload-alerts").click();
        await waiting;
        await page.locator("#global-team-filter").selectOption("");
        await total(107);
        const late = page.waitForResponse(r => r.url().includes("priority=p1&team_id=" + f.other));
        release();
        await (await late).finished();
        await page.unroute("**/api/alert-groups?*");
        await page.waitForFunction(() => window.jQuery.active === 0);
        assert.equal(await strip.locator(".open-p1-total").textContent(), "Open P1 · 107");
        assert.equal(await strip.locator("summary").textContent(), "Preview");
        assert.equal(await page.locator("#alerts-inbox-counter [data-alerts-counter=filtered]").textContent(), "0");
        await page.route("**/api/alert-groups?*", route =>
            new URL(route.request().url()).searchParams.get("priority") === "p1"
                ? route.fulfill({status: 403, json: {}}) : route.continue());
        await refreshed(reload);
        await strip.waitFor({state: "hidden"});
        assert.equal(await strip.locator(".open-p1-total").textContent(), "");
        assert.equal(await dialog.locator(".open-p1-total").textContent(), "");
        await page.unroute("**/api/alert-groups?*");
        await page.goto("/");
        await total(107);
        await page.goto("/incidents/" + f.incident + "?team=" + f.team);
        await total(104);
        await strip.locator(".open-p1-freshness").filter({hasText: "Linked P1 · 1"}).waitFor();
        const critical = page.locator("#incident-critical-links .incident-critical-link");
        const linkTab = page.locator("#incident-tab-links");
        const comment = page.locator("#incident-comment-input");
        const cause = page.locator("#incident-root-cause");
        const linkedUrl = "/api/incidents/" + f.incident + "/alert-groups";
        const [visible] = await (await context.request.get(linkedUrl)).json();
        assert.equal(visible.alert_group_id, f.id);
        assert.equal(await critical.count(), 1);
        assert.match(await critical.innerText(), /Firing/);
        assert.match(await critical.innerText(), /Alert recipient/);
        assert.match(await page.locator("#incident-details-summary").innerText(), /Incident owner/);
        await comment.fill("Keep during investigation");
        await cause.fill("Provisional cause");
        await linkTab.click();
        await critical.click();
        await page.waitForURL(u => u.pathname === "/alerts/" + f.id && u.searchParams.get("team") === String(f.team));
        await page.locator("#alert-details-modal.is-open").waitFor();
        await page.goBack();
        await page.locator("#incident-panel-links .incident-linked-group").waitFor();
        assert.equal(await linkTab.getAttribute("aria-selected"), "true");
        assert.equal(await cause.inputValue(), "Provisional cause");
        await page.locator("#incident-tab-history").click();
        assert.equal(await comment.inputValue(), "Keep during investigation");
        const originalHistory = await page.locator("#incident-events").innerText();
        const sample = (id, status, active = true, priority = "p1") => ({
            ...visible, active, alert_group_id: id,
            alert_group: {...visible.alert_group, id, status, priority, title: "Test group " + id}
        });
        const open = [sample(51, "firing"), sample(52, "acknowledged"), sample(53, "silenced")];
        let response = {status: 200, json: [...open, open[1], sample(54, "resolved"),
            sample(55, "firing", false), sample(56, "firing", true, "p2")]};
        await page.route("**" + linkedUrl, route => route.fulfill(response));
        const reloadLinks = async () => {
            const read = page.waitForResponse(r => new URL(r.url()).pathname === linkedUrl);
            await refreshed(strip.locator(".open-p1-refresh"));
            await (await read).finished();
            await page.waitForFunction(() => !window.jQuery.active);
        };
        await reloadLinks();
        assert.deepEqual(await critical.evaluateAll(nodes => nodes.map(n => new URL(n.href).pathname)),
            ["/alerts/51", "/alerts/52", "/alerts/53"]);
        assert.deepEqual((await critical.locator(".ir-handling").allTextContents()).map(s => s.trim()),
            ["Firing", "Acknowledged", "Silenced"]);
        assert.match(await strip.innerText(), /Linked P1 · 3/);
        assert.equal(await page.locator("#incident-linked-alert-groups").getByText(/Test group 55/).count(), 0);
        for (const [status, message] of [[403, "Access denied"], [503, "Could not load linked alerts"]]) {
            response = {status, json: {message: "private"}};
            await reloadLinks();
            assert.equal(await critical.count(), 0);
            assert.ok((await page.locator("#incident-critical-links").innerText()).includes(message));
            assert.equal(await page.locator("#incident-linked-alert-groups-count").textContent(), "");
            assert.doesNotMatch(await strip.innerText(), /Linked P1/);
        }
        response = {status: 200, json: []};
        await reloadLinks();
        assert.equal(await page.locator(".incident-critical").isVisible(), false);
        assert.equal(await page.locator("#incident-linked-alert-groups-count").textContent(), "0");
        assert.match(await strip.innerText(), /Linked P1 · 0/);
        assert.equal(await comment.inputValue(), "Keep during investigation");
        assert.equal(await page.locator("#incident-events").innerText(), originalHistory);
        await page.unroute("**" + linkedUrl);
        await reloadLinks();
        for (const width of [1440, 390, 320]) {
            await page.setViewportSize({width, height: 844});
            assert.equal(await strip.evaluate(el => el.scrollWidth <= el.clientWidth), true);
        }
        assert.deepEqual(errors, []);
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
