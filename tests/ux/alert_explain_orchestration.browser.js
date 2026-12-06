"use strict";

const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const fixture = JSON.parse(process.env.ALERT_EXPLAIN_FIXTURE);

async function main() {
    const browser = await chromium.launch({channel: process.env.PLAYWRIGHT_CHANNEL || undefined});
    try {
        const context = await browser.newContext({baseURL: fixture.baseUrl, serviceWorkers: "block"});
        await context.addCookies([
            {name: "incidentrelay_jwt", value: fixture.token, url: fixture.baseUrl},
            {name: "incidentrelay_locale", value: "en", url: fixture.baseUrl},
        ]);
        await context.route("**/*", route => new URL(route.request().url()).origin === fixture.baseUrl
            ? route.continue() : route.abort());
        const page = await context.newPage();
        page.setDefaultTimeout(10000);
        const errors = [];
        page.on("pageerror", error => errors.push(error.message));
        const orchestrationRequests = [];
        page.on("request", req => {
            if (new URL(req.url()).pathname.startsWith("/api/event-orchestrations")) orchestrationRequests.push(req.url());
        });
        // A deep link paints the dialog before the current user and alert are loaded.
        let finishAuth;
        const authReady = new Promise(resolve => { finishAuth = resolve; });
        await page.route("**/api/auth/me", async route => {
            await authReady;
            await route.continue();
        }, {times: 1});
        await page.goto("/alerts/" + fixture.alertId, {waitUntil: "domcontentloaded"});
        const tabs = page.locator("#alert-details-tabs");
        assert.ok(await tabs.evaluate(el => el.inert && el.getAttribute("aria-busy") === "true"));
        finishAuth();
        await page.locator('[data-alert-details-tab="explain"]').click();
        assert.ok(await tabs.evaluate(el => !el.inert && !el.hasAttribute("aria-busy")));
        const runs = page.locator("#alert-explain-steps .alert-explain-execution");
        const shadow = runs.filter({hasText: "Shadow"});
        const openRules = shadow.getByRole("button", {name: "Explain rules"});
        await openRules.waitFor();
        assert.equal(await runs.count(), 2);
        assert.match(await shadow.innerText(), /Not applied/);
        assert.match(await shadow.innerText(), /Production <API>/);
        const stepData = page.locator("#alert-explain-steps .event-item").filter({hasText: "Production <API>"}).locator("details");
        await stepData.locator("summary").click();
        const saved = JSON.parse(await stepData.locator("pre").innerText());
        assert.equal(saved.orchestration.steps[0].mode, "shadow");
        await stepData.locator("summary").click();
        const details = page.locator("#orchestration-execution-modal");
        await openRules.click();
        const rules = details.locator("#orchestration-execution-rules");
        await rules.waitFor();
        const skipped = rules.locator("article").filter({hasText: "Stage only"});
        assert.match(await skipped.innerText(), /Not matched/i);
        assert.match(await skipped.innerText(), /labels.environment.*stage.*actual.*prod/);
        assert.match(await rules.innerText(), /set_title.*original.*→.*Proposed title/);
        await details.getByRole("tab", {name: "Changes"}).click();
        assert.match(await details.locator("#orchestration-execution-changes").innerText(), /event.title/);
        await details.getByRole("tab", {name: "Raw JSON"}).click();
        const raw = await details.locator("pre").innerText();
        assert.equal(JSON.parse(raw).mode, "shadow");
        assert.ok(!raw.includes("must-not-leak"));
        await page.keyboard.press("Escape");
        await details.waitFor({state: "hidden"});
        assert.ok(await openRules.evaluate(button => button === document.activeElement));
        assert.ok(await page.locator("#alert-details-explain-tab").isVisible());
        await page.setViewportSize({width: 390, height: 844});
        await runs.filter({hasText: "Page on call"}).getByRole("button").click();
        assert.match(await rules.innerText(), /set_severity.*critical/);
        assert.ok(await rules.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
        await details.locator(".app-modal-close").click();
        await page.goto("/alerts/" + fixture.compactId);
        await page.locator('[data-alert-details-tab="explain"]').click();
        await page.locator("#alert-explain-steps .event-item").first().waitFor();
        assert.equal(await runs.count(), 0);
        assert.match(await page.locator("#alert-explain-summary").innerText(), /compact/i);

        // Historical traces can contain the runtime summary without rule details.
        await page.evaluate(() => {
            const step = {
                stage: "orchestration", status: "success",
                data: {orchestration: {steps: [{scope: "global", execution_id: 17, matched_rule_count: 2}]}},
            };
            renderAlertExplainSteps([step, step, {
                stage: "orchestration", status: "skipped", data: {orchestration: {steps: [], executions: []}},
            }]);
        });
        assert.equal(await runs.count(), 1);
        assert.match(await runs.innerText(), /Matched rules: 2/);
        assert.equal(await runs.getByRole("button").count(), 0);
        assert.match(await page.locator("#alert-explain-steps .event-item").last().innerText(), /No rules were evaluated/);
        assert.deepEqual(orchestrationRequests, []);
        assert.deepEqual(errors, []);
    } finally {
        await browser.close();
    }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
