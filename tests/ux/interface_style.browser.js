"use strict";

const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const fixture = JSON.parse(process.env.INTERFACE_STYLE_FIXTURE);

async function saveStyle(page, style) {
    await page.goto("/profile");
    await page.waitForLoadState("networkidle");
    await page.waitForFunction(() => document.querySelector("#profile-username").value);
    await page.locator("#profile-interface-style").selectOption(style);
    const [saved] = await Promise.all([
        page.waitForResponse(r => new URL(r.url()).pathname === "/api/profile" && r.request().method() === "PUT"),
        page.locator("#save-profile-top").click(),
    ]);
    assert.equal(saved.status(), 200);
    await page.waitForFunction(value => document.documentElement.dataset.interfaceStyle === value, style);
    assert.equal(await page.locator("html").getAttribute("data-interface-style"), style);
}

async function checkPreferences(page) {
    await page.goto("/profile");
    const density = page.locator("#profile-interface-density");
    await page.waitForFunction(() => document.getElementById("profile-username").value);
    assert.equal(await density.inputValue(), "normal");
    await density.selectOption("compact");
    await page.locator("#save-profile-top").click();
    await page.waitForFunction(() => document.documentElement.dataset.interfaceDensity === "compact");
    const response = await page.reload();
    assert.match(await response.text(), /data-interface-density="compact"/);
    await page.waitForFunction(() => document.getElementById("profile-username").value);
    assert.equal(await density.inputValue(), "compact");

    // Delay the first PUT until the second selection. No overlapping writes or form reloads.
    const writes = [];
    let release;
    const pending = new Promise(resolve => { release = resolve; });
    await page.route("**/api/profile", async route => {
        if (route.request().method() !== "PUT") return route.continue();
        writes.push(route.request().postDataJSON());
        if (writes.length === 1) await pending;
        if (writes.length === 3) return route.fulfill({status: 503, json: {error: "Test unavailable"}});
        await route.continue();
    });
    const name = page.locator("#profile-display-name");
    const menu = page.locator("#account-theme");
    await name.fill("Unsaved operator name");
    await page.locator("#account-menu summary").click();
    const first = page.waitForRequest(r => r.url().endsWith("/api/profile") && r.method() === "PUT");
    await menu.selectOption("dark");
    await first;
    await menu.selectOption("light");
    assert.equal(await page.locator("#save-profile-top").isDisabled(), true);
    assert.equal(writes.length, 1);
    release();
    await page.waitForFunction(() => document.documentElement.dataset.theme === "light");
    assert.deepEqual(writes, [{theme: "dark"}, {theme: "light"}]);
    assert.equal(await page.locator("#profile-theme").inputValue(), "light");
    await menu.selectOption("system");
    await page.locator("#app-dialog-modal.is-open").waitFor();
    assert.equal(await menu.inputValue(), "light");
    assert.equal(await page.locator("#profile-theme").inputValue(), "light");
    assert.equal(await name.inputValue(), "Unsaved operator name");
    assert.equal(await density.inputValue(), "compact");
    await page.locator("#app-dialog-confirm").click();
    await page.unroute("**/api/profile");
    const saved = await (await page.request.get("/api/profile")).json();
    assert.equal(saved.theme, "light");
    assert.equal(saved.interface_density, "compact");
    assert.notEqual(saved.display_name, "Unsaved operator name");
}

async function checkNavigation(page) {
    await page.goto("/alerts");
    const trigger = page.locator("#alerts-table .alerts-id-link").first();
    await trigger.waitFor();
    assert.equal(await trigger.evaluate(el => getComputedStyle(el.closest("td")).paddingTop), "5px");
    await trigger.press("Enter");
    await page.locator("#alert-details-modal.is-open").waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.id), "close-alert-details");
    await page.keyboard.press("Escape");
    await page.waitForURL(url => url.pathname === "/alerts");
    assert.equal(await trigger.evaluate(el => el === document.activeElement), true);
    await page.locator("#sidebar-toggle").click();
    await page.setViewportSize({width: 390, height: 844});
    const sidebar = page.locator("#app-sidebar");
    const open = page.locator("#mobile-nav-open");
    assert.equal(await sidebar.isVisible(), false);
    await open.click();
    assert.equal(await sidebar.getAttribute("aria-modal"), "true");
    assert.equal(await page.locator("main.content").evaluate(el => el.inert), true);
    await page.keyboard.press("Escape");
    assert.equal(await open.evaluate(el => document.activeElement === el), true);
    await open.click();
    await sidebar.locator('a[href="/incidents"]').click();
    await page.waitForURL(url => url.pathname === "/incidents");
    assert.equal(await sidebar.isVisible(), false);
    assert.equal(await page.locator('.mobile-nav [aria-current="page"]').getAttribute("href"), "/incidents");
    await page.locator('.mobile-nav [href="/alerts"]').click();
    await trigger.waitFor();
    await page.goBack();
    await page.waitForURL(url => url.pathname === "/incidents");
    await page.setViewportSize({width: 1280, height: 900});
    await page.locator("#app-sidebar.is-collapsed").waitFor();
}

(async () => {
    const browser = await chromium.launch({channel: process.env.PLAYWRIGHT_CHANNEL || undefined});
    try {
        const context = await browser.newContext({baseURL: fixture.baseUrl, colorScheme: "light"});
        await context.addCookies([{name: "incidentrelay_jwt", value: fixture.token, url: fixture.baseUrl}]);
        const page = await context.newPage();
        await page.goto("/profile");
        // First installation takes control and reloads the document.
        await page.waitForFunction(() => navigator.serviceWorker.controller);
        await page.goto("/groups");
        await page.getByRole("button", {name: fixture.accessGroup.name, exact: true}).click();
        await page.locator("#group-interface-style").selectOption("console");
        const [savedGroup] = await Promise.all([
            page.waitForResponse(r => r.url().endsWith("/api/groups/" + fixture.accessGroup.id) && r.request().method() === "PUT"),
            page.locator("#save-group").click(),
        ]);
        assert.equal((await savedGroup.json()).default_interface_style, "console");
        await page.goto("/profile");
        await page.locator("#profile-active-group option[value='" + fixture.accessGroup.id + "']").waitFor({state: "attached"});
        await page.locator("#profile-active-group").selectOption(String(fixture.accessGroup.id));
        await page.locator("#save-active-group").click();
        await page.waitForFunction(() => document.documentElement.dataset.interfaceStyle === "console");
        assert.equal(await page.locator("#profile-interface-style").inputValue(), "");
        await page.goto("/alerts");
        const header = page.locator("#alerts-inbox-panel th:visible").first();
        await header.waitFor();
        assert.equal(await header.evaluate(el => getComputedStyle(el).paddingTop), "8px");
        assert.equal(await page.locator("#app-sidebar").evaluate(el => getComputedStyle(el).backgroundColor), "rgb(247, 248, 248)");
        const operations = page.locator("#operations-menu-toggle");
        async function checkOperationsColor(foreground, background) {
            for (const selector of [".menu-text", ".menu-group-chevron"]) {
                assert.equal(await operations.locator(selector).evaluate(el => getComputedStyle(el).color), foreground);
            }
            assert.equal(await operations.evaluate(el => getComputedStyle(el).backgroundColor), background);
        }
        await checkOperationsColor("rgb(16, 23, 19)", "rgb(237, 242, 239)");
        await operations.hover();
        await checkOperationsColor("rgb(16, 23, 19)", "rgb(237, 242, 239)");
        await page.emulateMedia({colorScheme:"dark"});
        await page.waitForFunction(() => getComputedStyle(document.body).backgroundColor === "rgb(14, 17, 21)");
        await checkOperationsColor("rgb(255, 255, 255)", "rgb(40, 49, 59)");
        await page.mouse.move(900, 600);
        await checkOperationsColor("rgb(255, 255, 255)", "rgb(40, 49, 59)");
        await page.emulateMedia({colorScheme:"light"});
        await saveStyle(page, "journal");
        const scope = page.locator(".view:visible");
        const journalBackground = "rgb(250, 249, 246)";
        for (const path of ["/", "/services", "/groups", "/rotations", "/calendar", "/incidents", "/alerts"]) {
            await page.goto(path);
            await scope.locator(".summary-grid").first().waitFor();
            assert.equal(await scope.locator(".summary-grid").first().evaluate(el => getComputedStyle(el).display), "flex", path);
            assert.equal(await page.locator("body").evaluate(el => getComputedStyle(el).backgroundColor), journalBackground, path);
            if (path === "/groups") {
                await page.locator("#new-group").click();
                const header = page.locator("#group-modal .app-modal-header");
                await header.waitFor();
                assert.equal(await header.evaluate(el => getComputedStyle(el).backgroundImage), "none");
            }
        }
        const toggle = page.locator('.alert-row-toggle[data-alert-key="group:' + fixture.groupId + '"]');
        await toggle.locator(".inbox-title").waitFor();
        const message = page.locator(".alerts-row").filter({has: toggle}).locator("+ .alert-row-details .alert-row-message");
        await toggle.click();
        await message.waitFor();
        const updated = page.waitForResponse(r => r.url().includes("/api/alert-groups?"));
        await page.locator("#reload-alerts").click();
        await updated;
        await message.waitFor();
        assert.equal(await toggle.getAttribute("aria-expanded"), "true");
        await toggle.press("Enter");
        await message.waitFor({state: "detached"});
        await page.emulateMedia({colorScheme:"dark"});
        await page.waitForFunction(() => getComputedStyle(document.body).backgroundColor === "rgb(25, 25, 24)");
        assert.equal(await page.locator('meta[name="theme-color"]').getAttribute("content"), "#191918");
        await page.goto("/admin/system-settings");
        await page.locator("#system-settings:visible").waitFor();
        assert.equal(await page.locator("html").getAttribute("data-interface-style"), "journal");
        await context.setOffline(true);
        await page.goto("/groups");
        await page.locator("#offline-heading").waitFor();
        assert.equal(await page.locator("body").evaluate(el => getComputedStyle(el).color), "rgb(232, 231, 226)");
        await context.setOffline(false);
        await context.clearCookies({name:"incidentrelay_jwt"});
        await page.goto("/login");
        assert.equal(await page.locator("html").getAttribute("data-interface-style"), "journal");
        await context.addCookies([{name: "incidentrelay_jwt", value: fixture.token, url: fixture.baseUrl}]);
        await saveStyle(page, "custom-ink");
        await page.goto("/alerts");
        assert.equal(await page.locator("#profile-interface-style option:checked").textContent(), "Custom ink");
        assert.match(await page.locator('link[rel="stylesheet"]').last().getAttribute("href"), /themes\/custom-ink\/theme\.css/);
        await page.locator(".alert-row-toggle .inbox-title").first().waitFor();
        await context.setOffline(true);
        await page.goto("/services");
        await page.locator("#offline-heading").waitFor();
        await page.waitForFunction(() => getComputedStyle(document.body).color === "rgb(254, 220, 186)");
        await page.emulateMedia({colorScheme:"light"});
        await page.waitForFunction(() => getComputedStyle(document.body).color === "rgb(18, 52, 86)");
        await context.setOffline(false);
        await saveStyle(page, "classic");
        assert.equal(await page.locator('link[href*="/themes/journal/theme.css"]').count(), 0);
        await checkPreferences(page);
        await checkNavigation(page);
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
