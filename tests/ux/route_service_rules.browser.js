"use strict";

const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const fixture = JSON.parse(process.env.ROUTE_RULE_FIXTURE);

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
        await page.goto("/routes?team=" + fixture.teamId);
        await page.locator("#open-route-create-modal").click();
        await page.locator("#route-name").fill("VictoriaMetrics direct");
        await page.locator("#route-source").selectOption("vmalert");
        assert.ok(await page.locator("#route-vmalert-help").isVisible());
        assert.deepEqual(JSON.parse(await page.locator("#route-group-by").inputValue()),
            ["alertgroup", "alertname", "instance"]);
        await page.locator("#save-route").click();
        await page.locator("#route-intake-url").waitFor();
        const base = fixture.baseUrl + "/api/integrations/vmalert";
        assert.equal(await page.locator("#route-intake-url").inputValue(), base);
        const flags = await page.locator("#route-intake-curl").inputValue();
        assert.ok(flags.includes("-notifier.url=" + base));
        assert.ok(flags.includes("-notifier.bearerTokenFile="));
        assert.ok(!flags.includes(await page.locator("#route-intake-token").inputValue()));
        await page.locator("#close-route-token-modal").click();
        await page.locator("#routes-table tr").filter({hasText: fixture.routeName}).getByRole("button", {name: "Actions"}).click();
        await page.getByRole("menuitem", {name: "Service rules"}).click();
        const matchAll = page.getByRole("checkbox", {name: "Match all"});
        const matchers = page.locator("#service-rule-matchers");
        const save = page.locator("#save-service-rule");
        await page.locator("#service-rule-name").fill("Other alerts");
        await page.locator("#service-rule-service").selectOption(String(fixture.serviceId));
        assert.equal(await matchAll.isChecked(), false);
        await matchers.fill('{"labels":{"service":"Radar"}}');
        await matchAll.check();
        assert.equal(await matchers.isVisible(), false);
        await save.click();
        const row = page.locator("#route-service-rules-table tr").filter({hasText: "Other alerts"});
        await row.getByRole("cell", {name: "Match all", exact: true}).waitFor();
        await row.getByRole("button", {name: "Actions"}).click();
        await page.getByRole("menuitem", {name: "Edit", exact: true}).click();
        assert.equal(await matchAll.isChecked(), true);
        await matchAll.uncheck();
        assert.deepEqual(JSON.parse(await matchers.inputValue()), {});
        await matchers.fill('{"severity":"critical"}');
        await save.click();
        await row.getByText('{"severity":"critical"}', {exact: true}).waitFor();
    } finally {
        await browser.close();
    }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
