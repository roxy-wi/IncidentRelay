"use strict";

const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const f = JSON.parse(process.env.DASHBOARD_FILTERS_FIXTURE);

(async () => {
    const browser = await chromium.launch({channel: process.env.PLAYWRIGHT_CHANNEL || undefined});
    try {
        const context = await browser.newContext({
            baseURL: f.baseUrl, viewport: {width: 1440, height: 900}, serviceWorkers: "block",
        });
        await context.addCookies([
            {name: "incidentrelay_jwt", value: f.token, url: f.baseUrl},
            {name: "incidentrelay_locale", value: "en", url: f.baseUrl},
        ]);
        const page = await context.newPage();
        page.setDefaultTimeout(15000);
        const errors = [];
        const reads = [];
        const failures = new Map();
        page.on("pageerror", error => errors.push(error.message));
        await page.route("**/*", route => {
            const url = new URL(route.request().url());
            if (url.origin !== f.baseUrl) return route.abort();
            if (url.pathname === "/api/incidents") reads.push(url.searchParams);
            if (failures.has(url.pathname)) {
                return route.fulfill({status: failures.get(url.pathname), json: {error: "simulated"}});
            }
            return route.continue();
        });
        const text = selector => page.locator(selector).innerText();
        const value = key => text('#overview-alerts-summary [data-summary-value="' + key + '"]');
        const ready = async () => {
            await page.locator("#dashboard-alerts .overview-id-link").first().waitFor();
            await page.waitForFunction(() => window.jQuery && !jQuery.active);
            assert.deepEqual(errors, []);
        };
        const reload = async () => {
            await page.locator("#reload-dashboard").click();
            await ready();
        };

        await page.goto("/?team=" + f.team);
        await ready();
        assert.equal(reads.length, 1, "one incident request per visit");
        assert.deepEqual(reads[0].getAll("status").sort(), ["declared", "identified", "investigating", "monitoring"]);
        assert.equal(reads[0].get("team_id"), String(f.team));
        for (const [field, expected] of Object.entries({
            total: 125, alerts: 250, firing: 113, acknowledged: 4, resolved: 6, silenced: 2, reminders: 1,
        })) {
            assert.equal(await value(field), String(expected), field);
        }
        assert.equal(await text("#dashboard-incident-count"), "5 / 6");
        assert.equal(await text("#dashboard-active-incidents-total"), "6");
        const links = page.locator(".dashboard-incident");
        assert.equal(await links.count(), 5);
        assert.equal(await page.locator("#dashboard-alerts .actions-cell button").count(), 0, "viewer permissions");
        assert.match(await links.first().innerText(), /owner/);
        const incident = new URL(await links.first().getAttribute("href"), f.baseUrl);
        assert.equal(incident.searchParams.get("team"), String(f.team));
        assert.ok(f.incidents.includes(Number(incident.pathname.split("/").pop())));
        const groupLink = await page.locator("#overview-alerts-summary a[href*='status=firing']").getAttribute("href");
        assert.equal(new URL(groupLink, f.baseUrl).searchParams.get("team"), String(f.team));

        assert.match(await text("#dashboard-activity-sample"), /Groups sampled — 100/);
        const chart = await page.evaluate(() => {
            const current = Chart.getChart("dashboard-activity-chart");
            return current.data.datasets.map(s => ({
                points: s.data, curve: s.cubicInterpolationMode, filled: s.fill,
            }));
        });
        assert.ok(chart[0].filled);
        assert.ok(chart.every(s => s.curve === "monotone" && s.points.length === 8));
        assert.equal(chart.flatMap(s => s.points).reduce((a, b) => a + b), 100);
        const themeChanges = await page.evaluate(() => {
            const builds = [];
            const observer = {
                id: "countDashboardRenders",
                afterInit(chart) { builds.push(chart.canvas.id); },
            };
            Chart.register(observer);
            try {
                return ["dark", "light", "dark", "light"].map(mode => {
                    builds.length = 0;
                    AppTheme.apply(mode);
                    const trend = Chart.getChart("dashboard-activity-chart");
                    const styles = getComputedStyle(document.documentElement);
                    return {
                        activity: builds.filter(id => id === "dashboard-activity-chart").length,
                        health: builds.filter(id => id === "dashboard-service-health-chart").length,
                        line: trend.data.datasets[0].borderColor,
                        primary: styles.getPropertyValue("--md-primary").trim(),
                        grid: trend.options.scales.y.grid.color,
                        border: styles.getPropertyValue("--md-border").trim(),
                    };
                });
            } finally {
                Chart.unregister(observer);
            }
        });
        for (const change of themeChanges) {
            assert.equal(change.activity, 1);
            assert.equal(change.health, 1);
            assert.equal(change.line, change.primary);
            assert.equal(change.grid, change.border);
        }
        assert.notEqual(themeChanges[0].line, themeChanges[1].line);
        assert.match(await text("#dashboard-impact-ratio"), /\/ 3$/);
        assert.equal(await text('[data-health="maintenance"] dd'), "1");
        assert.equal(await text('[data-health="unknown"] dd'), "1");
        const legend = await page.locator("#dashboard-health-legend dd").allTextContents();
        assert.deepEqual(await page.evaluate(() =>
            Chart.getChart("dashboard-service-health-chart").data.datasets[0].data), legend.map(Number));

        for (const width of [1440, 390, 320]) {
            await page.setViewportSize({width, height: 844});
            const positions = await page.evaluate(() => {
                const bottom = document.querySelector(".dashboard-incident").getBoundingClientRect().bottom;
                const top = document.querySelector(".dashboard-area-trend").getBoundingClientRect().top;
                return {bottom, top, overflow: document.documentElement.scrollWidth > innerWidth};
            });
            assert.ok(positions.bottom < Math.min(780, positions.top), JSON.stringify(positions));
            assert.equal(positions.overflow, false);
        }
        await page.setViewportSize({width: 1440, height: 900});
        await links.first().press("Enter");
        await page.waitForURL(incident.href);
        await page.locator("#incident-details-summary").filter({hasText: "owner"}).waitFor();
        await page.goBack();
        await ready();
        assert.equal(new URL(page.url()).searchParams.get("team"), String(f.team));

        // Failed widgets must not clear successes, claim an empty state or repaint stale data.
        failures.set("/api/incidents", 403);
        failures.set("/api/services/impact", 503);
        failures.set("/api/rotations", 403);
        failures.set("/api/alert-groups/activity", 503);
        await reload();
        assert.equal(await text("#dashboard-active-incidents-total"), "—");
        assert.equal(await text("#dashboard-incidents"), "Access denied");
        assert.equal(await text("#dashboard-oncall-now"), "Access denied");
        assert.match(await text("#dashboard-recent-activity"), /unavailable/i);
        assert.equal(await text("#dashboard-impact-ratio"), "—");
        assert.match(await text("#dashboard-service-health-chart-empty"), /unavailable/i);
        assert.equal(await text("#dashboard-health-legend"), "");
        assert.equal(await value("total"), "125");
        await page.evaluate(() => document.dispatchEvent(new Event("incidentrelay:theme-change")));
        assert.equal(await page.locator("#dashboard-service-health-chart").isVisible(), false);
        failures.clear();
        failures.set("/api/rotations", 503);
        await page.route("**/api/alert-groups?*", route => {
            const url = new URL(route.request().url());
            return url.searchParams.get("page_size") === "100"
                ? route.fulfill({status: 503, json: {error: "summary"}}) : route.fallback();
        });
        await reload();
        assert.equal(await value("total"), "—");
        assert.equal(await text("#dashboard-incident-count"), "5 / 6");
        assert.match(await text("#dashboard-oncall-now"), /unavailable/i);
        assert.match(await text("#dashboard-activity-chart-empty"), /unavailable/i);
        await page.unroute("**/api/alert-groups?*");
        failures.clear();

        // Hold an authorized old response across a team change.
        let release, started;
        const gate = new Promise(resolve => { release = resolve; });
        const pending = new Promise(resolve => { started = resolve; });
        await page.route("**/api/incidents?*", async route => {
            if (new URL(route.request().url()).searchParams.get("team_id") !== String(f.team)) {
                return route.fallback();
            }
            const response = await route.fetch();
            started();
            await gate;
            await route.fulfill({response});
        });
        await page.locator("#reload-dashboard").click();
        await pending;
        assert.match(await text("#dashboard-incidents"), /Loading/);
        await page.locator("#global-team-filter").selectOption(String(f.empty));
        await page.locator("#dashboard-incidents").filter({hasText: "No active incidents"}).waitFor();
        release();
        await page.waitForFunction(() => !jQuery.active);
        assert.equal(await links.count(), 0);
        assert.equal(await text("#dashboard-active-incidents-total"), "0");
        assert.equal(await value("total"), "0");
        assert.equal(await text("#dashboard-activity-chart-empty"), "No data");
        assert.equal(await text("#dashboard-service-health-chart-empty"), "No data");
        assert.match(await text("#dashboard-oncall-now"), /No on-call rotations/);
        assert.deepEqual(errors, []);
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
