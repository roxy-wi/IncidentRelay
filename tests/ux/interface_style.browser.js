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

async function checkConsoleAndEditors(page) {
    const context = page.context();
    const locale = value => context.addCookies([{name: "incidentrelay_locale", value, url: fixture.baseUrl}]);
    await locale("ru");
    await page.setViewportSize({width: 1440, height: 900});
    await page.goto("/routes");
    const label = page.locator("#administration-menu-toggle .menu-text");
    await label.waitFor();
    assert.equal(await label.innerText(), "Администрирование");
    await page.evaluate(() => document.fonts.ready);
    async function checkHeading() {
        const size = await label.evaluate(el => ({
            height: el.offsetHeight,
            lineHeight: Math.ceil(parseFloat(getComputedStyle(el).lineHeight)),
            width: el.clientWidth,
            scrollWidth: el.scrollWidth,
        }));
        assert.ok(size.height <= size.lineHeight && size.scrollWidth <= size.width,
            "Console must fit the full heading on one line: " + JSON.stringify(size));
    }
    await checkHeading();
    await page.setViewportSize({width: 1440, height: 540});
    assert.ok(await page.locator("#app-sidebar").evaluate(el => el.scrollHeight > el.clientHeight));
    await checkHeading();

    await page.setViewportSize({width: 320, height: 844});
    const bell = page.locator(".notification-center-button");
    const panel = page.locator(".notification-center-panel");
    await bell.click();
    await panel.waitFor();
    assert.ok(await panel.evaluate(el => {
        const bounds = el.getBoundingClientRect();
        return bounds.left >= 16 && bounds.right <= document.documentElement.clientWidth - 16;
    }));
    await page.keyboard.press("Escape");
    await panel.waitFor({state: "hidden"});
    assert.equal(await bell.getAttribute("aria-expanded"), "false");
    assert.ok(await bell.evaluate(el => el === document.activeElement));
    const previousBell = await bell.elementHandle();
    await page.evaluate(() => window.NotificationCenter.load());
    await previousBell.waitForElementState("hidden");
    assert.ok(await bell.evaluate(el => el === document.activeElement), "Keep bell focus after refresh");

    await page.locator("#open-route-create-modal").click();
    const actions = page.locator("#route-form-modal .matcher-editor-actions").first();
    await actions.waitFor();
    assert.deepEqual(await actions.locator("button").allTextContents(),
        ["Проверить условия", "Подсказки", "Форматировать"]);
    assert.ok(await actions.evaluate(el => {
        const rect = el.closest(".json-editor").getBoundingClientRect();
        return [...el.querySelectorAll("button")].every(button => {
            const box = button.getBoundingClientRect();
            return box.width && box.left >= rect.left && box.right <= rect.right;
        });
    }), "The matcher editor must not clip action buttons");
    await page.keyboard.press("Escape");
    await locale("en");
    await page.setViewportSize({width: 1440, height: 900});
    await page.goto("/profile");
    await page.locator("#profile-timezone + .select2 .select2-selection").click();
    const options = page.locator(".select2-dropdown");
    await options.waitFor();
    await page.keyboard.press("Escape");
    await options.waitFor({state: "hidden"});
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
    const browser = await chromium.launch({
        channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
        // A native scrollbar takes space away from long navigation labels.
        ignoreDefaultArgs: ["--hide-scrollbars"],
    });
    try {
        const context = await browser.newContext({baseURL: fixture.baseUrl, colorScheme: "light"});
        await context.addCookies([{name: "incidentrelay_jwt", value: fixture.token, url: fixture.baseUrl}]);
        const page = await context.newPage();
        // Finish the first installation only once the operator has started typing.
        let finishInstall;
        const pending = new Promise(resolve => { finishInstall = resolve; });
        await context.route("**/static/offline.html", async route => {
            await pending;
            await route.continue();
        }, {times: 1});
        await page.goto("/profile");
        await page.waitForFunction(() => document.getElementById("profile-username").value);
        const draft = page.locator("#profile-display-name");
        await draft.fill("Unsaved during installation");
        assert.equal(await page.evaluate(() => Boolean(navigator.serviceWorker.controller)), false);
        finishInstall();
        await page.waitForFunction(() => navigator.serviceWorker.controller);
        await page.waitForLoadState("networkidle");
        assert.equal(await draft.inputValue(), "Unsaved during installation");
        assert.equal(await page.evaluate(() => performance.getEntriesByType("navigation")[0].type), "navigate");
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
        await checkConsoleAndEditors(page);
        await saveStyle(page, "journal");
        const scope = page.locator(".view:visible");
        const journalBackground = "rgb(250, 249, 246)";
        for (const path of ["/", "/services", "/groups", "/rotations", "/calendar", "/incidents", "/alerts"]) {
            await page.goto(path);
            const grid = {"/": ".dashboard-metrics", "/incidents": ".incidents-summary-grid"}[path];
            const summary = scope.locator(grid || ".summary-grid").first();
            await summary.waitFor();
            assert.equal(await summary.evaluate(el => getComputedStyle(el).display), grid ? "grid" : "flex", path);
            assert.equal(await page.locator("body").evaluate(el => getComputedStyle(el).backgroundColor), journalBackground, path);
            if (path === "/groups") {
                await page.locator("#new-group").click();
                const header = page.locator("#group-modal .app-modal-header");
                await header.waitFor();
                assert.equal(await header.evaluate(el => getComputedStyle(el).backgroundImage), "none");
                for (const [width, min] of [[1440, 24], [390, 16], [320, 16]]) {
                    await page.setViewportSize({width, height: 844});
                    assert.ok(await header.evaluate((el, min) => {
                        const dialog = el.closest(".app-modal-dialog");
                        const body = dialog.querySelector(".app-modal-body");
                        const close = el.querySelector(".app-modal-close");
                        const bounds = dialog.getBoundingClientRect();
                        return close.offsetWidth >= 36 && close.innerText.trim() === "×"
                            && bounds.right - close.getBoundingClientRect().right >= min
                            && el.querySelector("h2").getBoundingClientRect().left - bounds.left >= min
                            && parseFloat(getComputedStyle(body).paddingLeft) >= min;
                    }, min), "Journal dialog at " + width);
                }
                await page.setViewportSize({width: 1440, height: 900});
            }
        }
        const toggle = page.locator('.alert-row-toggle[data-alert-key="group:' + fixture.groupId + '"]');
        await toggle.locator(".inbox-title").waitFor();
        async function checkStatusColors() {
            const cell = page.locator("#alerts-table .inbox-state").first();
            const states = await cell.evaluate(target => {
                // Render in the real Journal table. Its generic pill styles used to override all five colors.
                const pills = ["firing", "acknowledged", "silenced", "resolved"]
                    .map(status => alertHandlingPill({status})[0]);
                pills.push(alertShelvedPill()[0]);
                target.append(...pills);
                try {
                    return pills.map(pill => ({
                        color: getComputedStyle(pill).color,
                        label: pill.textContent.trim(),
                        icon: pill.querySelector("i[aria-hidden=true]")?.className
                    }));
                } finally {
                    pills.forEach(pill => pill.remove());
                }
            });
            assert.ok(states.every(state => state.label && state.icon));
            assert.equal(new Set(states.map(state => state.color)).size, states.length);
        }
        await checkStatusColors();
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
        await checkStatusColors();
        assert.equal(await page.locator('meta[name="theme-color"]').getAttribute("content"), "#191918");
        await page.goto("/admin/system-settings");
        await page.locator("#system-settings:visible").waitFor();
        assert.equal(await page.locator("html").getAttribute("data-interface-style"), "journal");
        await context.setOffline(true);
        await page.goto("/groups");
        await page.locator("#offline-heading").waitFor();
        assert.equal(await page.locator("body").evaluate(el => getComputedStyle(el).color), "rgb(232, 231, 226)");
        for (const width of [320, 390]) {
            await page.setViewportSize({width, height: 844});
            assert.ok(await page.locator("main").evaluate(el => {
                const bounds = el.getBoundingClientRect();
                return bounds.left >= 16 && bounds.right <= innerWidth - 16
                    && document.documentElement.scrollWidth <= innerWidth;
            }));
        }
        await page.setViewportSize({width: 1440, height: 900});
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
