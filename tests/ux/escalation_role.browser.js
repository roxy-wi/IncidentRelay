"use strict";

const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const fixture = JSON.parse(process.env.ESCALATION_ROLE_FIXTURE);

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
        await page.goto("/escalation-policies?team=" + fixture.teamId);
        const row = page.locator("#escalation-policies-table tr").filter({hasText: fixture.policyName});
        await row.getByRole("button", {name: "Actions"}).click();
        await page.getByRole("menuitem", {name: "Rules", exact: true}).click();
        const cards = page.locator("#escalation-rule-cards");
        await cards.getByText("No rules", {exact: false}).waitFor();
        await page.locator("#add-escalation-rule-card").click();
        const type = cards.locator("select[id$='-target-type']");
        await type.selectOption("on_call_role");
        const roles = cards.locator("select[id$='-target-on_call_role']");
        assert.equal(await roles.isVisible(), true);
        assert.equal(await cards.locator("select[id$='-target-rotation']").isVisible(), false);
        const labels = await roles.locator("option").allTextContents();
        assert.ok(labels.includes("Primary"));
        assert.ok(labels.includes("Storage"));
        assert.ok(!labels.includes("Other team"));
        await roles.selectOption(String(fixture.roleId));
        const saved = page.waitForResponse(response =>
            response.url().endsWith("/rules") && response.request().method() === "POST");
        await cards.getByRole("button", {name: "Save rule"}).click();
        const response = await saved;
        assert.equal(response.status(), 201);
        const rule = await response.json();
        assert.equal(rule.target_type, "on_call_role");
        assert.equal(rule.target_id, fixture.roleId);
        const stored = page.locator("#escalation-rule-" + rule.id + "-target-on_call_role");
        await stored.waitFor();
        assert.equal(await stored.inputValue(), String(fixture.roleId));
        await type.selectOption("rotation");
        assert.equal(await stored.isDisabled(), true);
        assert.equal(await stored.isVisible(), false);
    } finally {
        await browser.close();
    }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
