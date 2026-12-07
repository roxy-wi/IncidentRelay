"use strict";

const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const fixture = JSON.parse(process.env.CHANNEL_TEMPLATE_FIXTURE);

async function main() {
    const browser = await chromium.launch({channel: process.env.PLAYWRIGHT_CHANNEL || undefined});
    try {
        const context = await browser.newContext({baseURL: fixture.baseUrl, viewport: {width: 1560, height: 960}});
        await context.addCookies([{name: "incidentrelay_jwt", value: fixture.token, url: fixture.baseUrl}]);
        const page = await context.newPage();
        await page.route("**/*", route => new URL(route.request().url()).origin === fixture.baseUrl
            ? route.continue() : route.abort());
        const errors = [];
        page.on("pageerror", err => errors.push(err.message));
        await page.goto("/channels");
        await page.locator("#channel-team option[value]:not([value=''])").first().waitFor({state: "attached"});
        const library = page.locator("#channel-templates-modal");
        const editor = page.locator("#channel-template-editor");
        async function checkFullWidth(view, tableCard) {
            const container = await page.locator(view + " .first-div-page-layout").boundingBox();
            const card = await page.locator(tableCard).boundingBox();
            assert.ok(Math.abs(container.width - card.width) < 3, "Table card should span the page");
        }
        async function checkTemplateSelectSize() {
            const type = await page.locator("#channel-type").boundingBox();
            const template = await page.locator("#channel-template").boundingBox();
            for (const property of ["x", "width", "height"]) {
                assert.ok(Math.abs(template[property] - type[property]) <= 1,
                    `Template select ${property} is ${template[property]}, expected ${type[property]}`);
            }
        }
        await checkFullWidth("#view-channels", "#view-channels .page-layout-main");
        assert.equal(await page.locator("#view-channels .page-details-card").count(), 0);
        await page.locator("#open-channel-templates").click();
        await library.getByText("Billing webhook", {exact: true}).waitFor();
        await page.locator("#template-create").click();
        await page.locator("#template-team").selectOption(fixture.teamId);
        assert.match(await editor.locator(".template-help").innerText(), /labels\.instance/);
        const fullForm = await editor.locator(".form-grid").boundingBox();
        const fullHelp = await editor.locator(".template-help").boundingBox();
        assert.ok(fullHelp.x >= fullForm.x + fullForm.width, "Desktop help should sit beside the form");
        await page.locator("#template-name").fill("Incident summary");
        await page.locator("#template-save").focus();
        await page.keyboard.press("Tab");
        assert.equal(await editor.locator(".app-modal-close").evaluate(el => el === document.activeElement), true);
        await page.locator("#template-subject").fill("[{{ priority }}] {{ title }}");
        await page.locator("#template-body").fill("Investigate {{ labels.instance }}");
        await page.locator("#template-preview").click();
        await page.locator("#template-output").getByText("Investigate db-01", {exact: false}).waitFor();
        await page.locator("#template-save").click();
        await editor.waitFor({state: "hidden"});
        const entry = library.getByRole("button", {name: "Incident summary", exact: true});
        await entry.click();
        assert.equal(await page.locator("#template-subject").inputValue(), "[{{ priority }}] {{ title }}");
        await page.keyboard.press("Escape");
        await editor.waitFor({state: "hidden"});
        assert.equal(await entry.evaluate(el => el === document.activeElement), true);
        await page.keyboard.press("Escape");
        await library.waitFor({state: "hidden"});

        await page.locator("#open-channel-create-modal").click();
        await page.locator("#channel-team").selectOption(fixture.teamId);
        await page.locator("#channel-name").fill("Operations mail");
        await page.locator("#channel-type").selectOption("email");
        await checkTemplateSelectSize();
        await page.locator("#channel-form-templates").click();
        await library.getByRole("button", {name: "Billing webhook", exact: true}).click();
        await page.setViewportSize({width: 390, height: 844});
        const form = await editor.locator(".form-grid").boundingBox();
        const help = await editor.locator(".template-help").boundingBox();
        assert.ok(help.y >= form.y + form.height && help.x + help.width <= 390);
        assert.ok(await editor.locator("#template-help-json").isVisible());
        await page.keyboard.press("Escape");
        await page.keyboard.press("Escape");
        await library.waitFor({state: "hidden"});
        assert.equal(await page.locator("#channel-name").inputValue(), "Operations mail");
        await checkTemplateSelectSize();
        await page.setViewportSize({width: 1560, height: 960});
        await page.locator("#channel-template").selectOption({label: "Incident summary"});
        assert.equal(await page.locator("#channel-template option").filter({hasText: "Billing webhook"}).count(), 0);
        await page.locator("#save-channel").click();
        await page.locator("#channel-form-modal").waitFor({state: "hidden"});
        const channels = await (await context.request.get("/api/channels")).json();
        assert.ok(channels.find(row => row.name === "Operations mail").template_id);
        await page.locator("#open-channel-templates").click();
        await library.getByRole("button", {name: "Billing webhook", exact: true}).click();
        await page.locator("#template-name").fill("Billing events");
        await page.locator("#template-save").click();
        await library.getByRole("button", {name: "Billing events", exact: true}).click();
        await page.locator("#template-delete").click();
        await page.locator("#app-dialog-confirm").click();
        await editor.waitFor({state: "hidden"});
        await entry.waitFor();
        assert.equal(await library.getByText("Billing events", {exact: true}).count(), 0);
        await page.keyboard.press("Escape");
        await page.goto("/alerts");
        await page.locator("#alerts-table-view").waitFor();
        await checkFullWidth("#view-alerts", "#alerts-inbox-panel .alerts-table-card");
        assert.deepEqual(errors, []);
    } finally {
        await browser.close();
    }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
