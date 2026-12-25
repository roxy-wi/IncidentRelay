"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const {chromium} = require("playwright");
const fixture = JSON.parse(process.env.INCIDENT_WORKSPACE_FIXTURE);

async function main() {
    const browser = await chromium.launch({headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || undefined});
    let page;
    const errors = [];
    const failedAssets = [];
    try {
        const context = await browser.newContext({baseURL: fixture.baseUrl, locale: "en-GB", timezoneId: "Europe/Moscow"});
        await context.addCookies([{name: "incidentrelay_jwt", value: fixture.token, url: fixture.baseUrl},
            {name: "incidentrelay_locale", value: "en", url: fixture.baseUrl}]);
        page = await context.newPage();
        page.on("pageerror", error => errors.push(error.stack || error.message));
        page.on("response", response => {
            const path = new URL(response.url()).pathname;
            if (path.startsWith("/static/") && response.status() >= 400) {
                failedAssets.push(`${response.status()} ${path}`);
            }
        });
        // The suite must never send data outside its ephemeral local server.
        await page.route("**/*", route => new URL(route.request().url()).origin === fixture.baseUrl
            ? route.continue() : route.abort());
        const url = `/incidents/${fixture.incidentId}?search=Workspace&status=declared&page=1&page_size=10`;
        async function ready(locale = "en") {
            const common = JSON.parse(fs.readFileSync(`app/static/i18n/${locale}/common.json`, "utf8"));
            await page.locator("#incident-details-modal").waitFor({state: "visible"});
            await page.locator("#incident-events .event-item").first().waitFor({state: "attached"});
            await page.waitForFunction(loading => !Array.from(document.querySelectorAll("#incident-details-modal .overview-empty"))
                .some(element => element.textContent === loading), common["common.loading"]);
        }
        async function waitForText(selector, text) {
            await page.locator(selector).getByText(text, {exact: false}).first().waitFor({state: "visible"});
        }
        await page.goto(url.replace("/" + fixture.incidentId + "?", "?"));
        await page.locator(".incident-title-button").first().click();
        await ready();
        const pickerLabel = "incident-stakeholder-user-label";
        const stakeholder = page.locator("#incident-stakeholder-user");
        await page.locator("#incident-stakeholder-user-ts-control").waitFor({state: "attached"});
        assert.equal(await stakeholder.getAttribute("aria-labelledby"), pickerLabel);
        assert.equal(await page.locator("#incident-stakeholder-user-ts-control").getAttribute("aria-labelledby"), pickerLabel);
        assert.equal(await page.locator("#close-incident-details").count(), 0);
        const relationEditor = page.locator("#incident-linked-alert-groups .incident-relation-editor");
        const alertsTab = page.locator("#incident-tab-links");
        const historyTab = page.locator("#incident-tab-history");
        const commentsTab = page.locator("#incident-tab-comments");
        assert.equal(await historyTab.getAttribute("aria-selected"), "true");
        await historyTab.focus();
        await page.keyboard.press("ArrowLeft");
        assert.equal(await alertsTab.getAttribute("aria-selected"), "true");
        assert.deepEqual(await relationEditor.locator("option").evaluateAll(options => options.map(o => o.value)),
            ["related", "primary", "symptom", "duplicate"]);
        await relationEditor.selectOption("symptom");
        await historyTab.click();
        await waitForText("#incident-events", "Related → Symptom");
        await page.reload();
        await ready();
        await alertsTab.click();
        assert.equal(await relationEditor.inputValue(), "symptom");
        const linksUrl = `/api/incidents/${fixture.incidentId}/alert-groups`;
        const [link] = await (await context.request.get(linksUrl)).json();
        const unlink = page.locator("#incident-linked-alert-groups").getByRole("button", {name: "Unlink"});
        const confirm = page.locator("#app-dialog-confirm");
        await unlink.click();
        const concurrentEdit = await context.request.patch(linksUrl + "/" + fixture.groupId, {
            data: {link_id: link.id, row_version: link.incident_row_version, relation_type: "primary"},
        });
        assert.equal(concurrentEdit.status(), 200);
        await confirm.click();
        await waitForText("#incident-details-error", "The incident or its link has changed since the preview.");
        assert.ok(await page.locator("#incident-details-reload").isVisible());
        await relationEditor.selectOption("duplicate");
        await waitForText("#incident-details-error", "The link type could not be saved.");
        assert.equal(await relationEditor.inputValue(), "symptom");
        await page.locator("#incident-details-reload").click();
        await page.waitForFunction(() => document.querySelector(".incident-relation-editor")?.value === "primary");
        await relationEditor.selectOption("duplicate");
        await historyTab.click();
        await waitForText("#incident-events", "Primary → Duplicate");
        await alertsTab.click();
        const cancel = page.locator("#app-dialog-cancel");
        const readLinks = async () => (await context.request.get(linksUrl)).json();
        await unlink.click();
        const preview = await page.locator("#app-dialog-message").innerText();
        assert.ok(preview.includes("#" + fixture.groupId + " " + link.alert_group.title));
        assert.ok(preview.includes("#" + fixture.incidentId + " Workspace browser regression"));
        assert.ok(preview.includes("Duplicate"));
        await cancel.click();
        assert.equal((await readLinks())[0].id, link.id);
        await unlink.click();
        await confirm.click();
        await unlink.waitFor({state: "detached"});
        assert.equal((await readLinks()).length, 0);

        const picker = page.locator("#incident-link-alert-group-id + .ts-wrapper");
        await picker.locator(".ts-control input").fill("#" + fixture.groupId);
        await picker.locator('[data-selectable][data-value="' + fixture.groupId + '"]').click();
        await page.locator("#incident-link-relation").selectOption("duplicate");
        const addLink = page.locator("#incident-link-alert-group");
        await addLink.click();
        assert.ok((await page.locator("#app-dialog-message").innerText()).includes("Duplicate"));
        await cancel.click();
        assert.equal((await readLinks()).length, 0);
        await addLink.click();
        await confirm.click();
        await unlink.waitFor();
        assert.equal((await readLinks())[0].relation_type, "duplicate");
        assert.equal(await page.locator(".incidents-workspace .incidents-card-description").count(), 0);
        assert.equal(await page.locator(".incidents-operation-card > .card-header .card-subtitle").count(), 1);
        assert.equal(await page.locator(".incidents-links-card > .card-header .card-subtitle").count(), 1);
        assert.equal(await page.locator(".incidents-events-card > .card-header .card-subtitle").count(), 1);
        const headers = await page.locator(".incidents-workspace .workspace-section > .card-header").evaluateAll(elements => elements.map(element => ({
            height: element.getBoundingClientRect().height,
            subtitle: !!element.querySelector(".card-subtitle"),
            icon: !!element.querySelector(".section-icon i"),
        })));
        assert.equal(headers.length, 9);
        assert(headers.every(header => header.icon && (header.subtitle || header.height < 60)));

        // Reload has one label and one palette across pages and dialogs in both themes.
        for (const scheme of ["light", "dark"]) {
            await page.evaluate(value => window.AppTheme.apply(value), scheme);
            await page.waitForFunction(() => {
                const buttons = Array.from(document.querySelectorAll(".btn-reload"));
                return new Set(buttons.map(button => getComputedStyle(button).backgroundColor)).size === 1;
            });
            const buttons = await page.evaluate(() =>
                Array.from(document.querySelectorAll("button"))
                    // Other actions such as "Refresh status" have their own
                    // labels/styles; an ID containing "refresh" is not a Reload contract.
                    .filter(button => button.textContent.trim() === "Reload" || button.classList.contains("btn-reload"))
                    .map(button => {
                        const style = getComputedStyle(button);
                        return {
                            id: button.id,
                            label: button.textContent.trim(),
                            shared: button.classList.contains("btn-reload"),
                            primary: button.classList.contains("btn-primary"),
                            background: style.backgroundColor,
                            color: style.color,
                            border: style.borderTopColor,
                        };
                    }),
            );
            assert(buttons.length > 0);
            assert.equal(new Set(buttons.map(button => button.background)).size, 1);
            assert.equal(new Set(buttons.map(button => button.color)).size, 1);
            assert.equal(new Set(buttons.map(button => button.border)).size, 1);
            for (const button of buttons) {
                assert.equal(button.label, "Reload", button.id);
                assert.equal(button.shared, true, button.id);
                assert.equal(button.primary, false, button.id);
            }
            const [red, green, blue] = buttons[0].color.match(/\d+/g).map(Number);
            assert(green > red && green > blue, scheme + " reload text must stay green");
        }
        await page.evaluate(() => window.AppTheme.apply("light"));
        await historyTab.click();
        const activity = page.locator("#incident-events");
        await waitForText("#incident-events", "Resolved → Investigating");
        assert.match(await activity.innerText(), /04:30/);
        assert((await activity.innerText()).includes(fixture.actorName));
        assert.equal(await activity.getByText(`Open AlertGroup #${fixture.groupId}`, {exact: true}).count(), 1);
        await activity.getByText(`Open AlertGroup #${fixture.groupId}`, {exact: true}).click();
        await page.waitForURL(new RegExp(`/alerts/${fixture.groupId}`));
        assert.deepEqual(errors, []);
        const review = page.locator("#alert-review");
        await review.waitFor({state: "visible"});
        // Wait for the drawer sections above the picker to finish sizing.
        await page.waitForFunction(() => !window.jQuery.active);
        const outcomePicker = review.locator("#alert-review-outcome + .ts-wrapper");
        const outcomeMenu = page.locator("#alert-review-outcome-ts-dropdown");
        async function selectOutcome(value) {
            await outcomePicker.locator(".ts-control").click();
            await outcomeMenu.locator('.option[data-value="' + value + '"]').click();
        }
        await review.locator("[data-review-edit]").click();
        await outcomePicker.locator(".ts-control").click();
        await outcomeMenu.waitFor({state: "visible"});
        for (const scheme of ["dark", "light"]) {
            await page.evaluate(value => window.AppTheme.apply(value), scheme);
            const badgeColors = await outcomeMenu.locator(".option .ui-status-badge").evaluateAll(
                badges => badges.map(badge => getComputedStyle(badge).backgroundColor)
            );
            assert.equal(badgeColors.length, 8);
            assert.equal(new Set(badgeColors).size, 8);
        }
        if (!await outcomeMenu.isVisible()) await outcomePicker.locator(".ts-control").click();
        await outcomeMenu.locator('.option[data-value="duplicate"]').click();
        await review.locator("[name=mode]").selectOption("incident_target");
        const targetPicker = review.locator("[data-review-picker]");
        await targetPicker.locator(".ts-control input").fill("#" + fixture.incidentId);
        await page.locator("#alert-review-target-ts-dropdown .option").filter({hasText: "Workspace browser regression"}).click();
        await review.locator("[name=note]").fill("Verified canonical incident");
        await review.locator("[type=submit]").click();
        await waitForText("#alert-review [data-review-summary]", "Duplicate");
        const summary = review.locator("[data-review-summary]");
        assert.equal(await summary.locator(".ui-status-badge-primary").innerText(), "Duplicate");
        const author = await (await context.request.get("/api/auth/me")).json();
        const avatar = summary.locator(".user-avatar");
        assert.equal(await avatar.getAttribute("data-user-id"), String(author.id));
        assert.equal(await avatar.evaluate((el, color) => {
            const probe = document.createElement("span");
            probe.style.backgroundColor = color;
            return getComputedStyle(el).backgroundColor === probe.style.backgroundColor;
        }, author.color), true);
        assert.equal(await review.locator("[data-review-summary] a").getAttribute("href"), "/incidents/" + fixture.incidentId);
        assert.equal(await review.locator("[data-review-note]").innerText(), "Verified canonical incident");
        await context.addCookies([{name: "incidentrelay_locale", value: "ru", url: fixture.baseUrl}]);
        await page.reload();
        await waitForText("#alert-review [data-review-summary]", "#" + fixture.incidentId);
        await review.locator("[data-review-edit]").click();
        const desktop = page.viewportSize();
        await review.screenshot({path: "tests/.tmp/classification-desktop.png"});
        const mobileWidth = 320;
        await page.setViewportSize({width: mobileWidth, height: 844});
        const fields = await review.locator(".alert-review-fields .alert-review-field:visible").evaluateAll(
            nodes => nodes.map(node => node.getBoundingClientRect().toJSON())
        );
        assert.equal(fields.length, 3);
        assert(fields.every((field, i) => field.right <= mobileWidth + 1 && field.left >= 0
            && (i === 0 || field.top >= fields[i - 1].bottom)));
        await review.screenshot({path: "tests/.tmp/classification-mobile.png"});
        const duplicateUrl = "/api/alert-groups/" + fixture.relatedGroupId + "/classification";
        const duplicate = await context.request.put(duplicateUrl, {
            data: {classification: "duplicate", incident_id: fixture.incidentId, version: 0},
        });
        assert.equal(duplicate.status(), 200);
        await review.locator("[name=mode]").selectOption("group_target");
        await review.locator("[type=submit]").click();
        const reviewError = review.locator("[data-review-error]");
        await waitForText("#alert-review [data-review-error]", "Выберите группу алертов или инцидент из результатов поиска.");
        const targetSearch = targetPicker.locator(".ts-control input");
        await targetSearch.fill("#2147483647");
        await waitForText("#alert-review [data-review-lookup-error]", "Связанный объект недоступен");
        await targetSearch.fill("#" + fixture.relatedGroupId);
        await page.locator('#alert-review-target-ts-dropdown .option[data-value="' + fixture.relatedGroupId + '"]').click();
        assert.equal(await targetPicker.locator("[data-review-lookup-error]").textContent(), "");
        await review.locator("[name=note]").fill("Черновик проверки");
        await review.locator("[type=submit]").click();
        await waitForText("#alert-review [data-review-error]", "Выбранная группа уже отмечена как дубликат.");
        assert.equal(await reviewError.locator("button").count(), 0);
        assert.equal(await review.locator("[name=target]").inputValue(), String(fixture.relatedGroupId));
        assert.equal(await review.locator("[name=note]").inputValue(), "Черновик проверки");
        assert.equal(await summary.locator("a").getAttribute("href"), "/incidents/" + fixture.incidentId);
        assert.equal((await context.request.delete(duplicateUrl + "?version=" + (await duplicate.json()).version)).status(), 200);
        await selectOutcome("false_positive");
        await context.addCookies([{name: "incidentrelay_jwt", value: fixture.readerToken, url: fixture.baseUrl}]);
        await review.locator("[type=submit]").click();
        await waitForText("#alert-review [data-review-error]", "Недостаточно прав для изменения классификации");
        assert.equal(await review.locator("[name=note]").inputValue(), "Черновик проверки");
        await context.addCookies([{name: "incidentrelay_jwt", value: fixture.token, url: fixture.baseUrl}]);
        assert.equal(await review.locator("[name=classification]").inputValue(), "false_positive");
        const [classified] = await Promise.all([
            page.waitForResponse(response => response.request().method() === "PUT"
                && response.url().endsWith("/classification")),
            review.locator("[type=submit]").click(),
        ]);
        assert.equal(classified.status(), 200, await classified.text());
        await waitForText("#alert-review [data-review-summary]", "Ложное срабатывание");
        const inboxRow = page.locator("#alerts-table tr").filter({
            has: page.getByRole("link", {name: "#" + fixture.groupId, exact: true, includeHidden: true}),
        });
        const inboxBadge = inboxRow.locator(".alert-title-cell .ui-status-badge-orange");
        await inboxBadge.waitFor({state: "attached"});
        assert.equal(await inboxBadge.textContent(), "Ложное срабатывание");
        await page.setViewportSize(desktop);
        await review.locator("[data-review-edit]").click();
        await review.locator("[data-review-clear]").click();
        await waitForText("#alert-review [data-review-summary]", "Без классификации");
        await inboxBadge.waitFor({state: "detached"});
        await page.locator("#modal-alert-resolve").click();
        await waitForText("#alert-review [data-review-error]", "Выберите и сохраните классификацию группы алертов");
        assert.equal(await review.locator("[data-review-edit]").getAttribute("aria-expanded"), "true");
        const reviewUrl = "/api/alert-groups/" + fixture.groupId + "/classification";
        const savedReview = await (await context.request.get(reviewUrl)).json();
        const otherReview = await context.request.put(reviewUrl, {data: {classification: "other", version: savedReview.version}});
        assert.equal(otherReview.status(), 200);
        await selectOutcome("test_alert");
        await review.locator("[name=note]").fill("Unsaved assessment");
        await review.locator("[type=submit]").click();
        await waitForText("#alert-review [data-review-error]", "Классификацию изменил другой пользователь.");
        assert.equal(await review.locator("[name=note]").inputValue(), "Unsaved assessment");
        assert.equal(await review.locator("[name=classification]").inputValue(), "test_alert");
        await reviewError.getByRole("button", {name: "Загрузить текущее состояние"}).click();
        await waitForText("#alert-review [data-review-summary]", "Другое");
        await context.addCookies([{name: "incidentrelay_locale", value: "en", url: fixture.baseUrl}]);
        await page.reload();
        await waitForText("#alert-review [data-review-summary]", "Other");
        await page.goBack();
        await ready();

        // The real controls persist data through real endpoints.
        await page.locator("#incident-team-help summary").click();
        await page.locator("#incident-help-team").selectOption(String(fixture.helpTeamId));
        await page.locator("#incident-help-message").fill("Check replication lag");
        const requestSaved = page.waitForResponse(response => response.url().endsWith("/responders")
            && response.request().method() === "POST");
        await page.locator("#incident-help-form button").click();
        const request = await (await requestSaved).json();
        await waitForText("#incident-help-requests", "Database response · Requested");
        const helper = await browser.newContext({baseURL: fixture.baseUrl});
        await helper.addCookies([{name: "incidentrelay_jwt", value: fixture.helperToken, url: fixture.baseUrl},
            {name: "incidentrelay_locale", value: "en", url: fixture.baseUrl}]);
        const inbox = await helper.newPage();
        await inbox.route("**/*", route => new URL(route.request().url()).origin === fixture.baseUrl
            ? route.continue() : route.abort());
        await inbox.goto("/incidents?responder_request=" + request.id);
        const invitation = inbox.locator(".notification-center-item").filter({hasText: "Check replication lag"});
        await invitation.getByRole("button", {name: "Accept"}).click();
        await invitation.waitFor({state: "detached"});
        await helper.close();
        await page.reload();
        await ready();
        await page.locator("#incident-team-help summary").click();
        await waitForText("#incident-help-requests", "Database response · Accepted");
        const participant = page.locator("#incident-participant-user");
        const addParticipant = page.locator("#incident-participant-add");
        const role = page.locator("#incident-participant-role");
        const checkboxes = participant.getByRole("checkbox");
        await checkboxes.first().waitFor();
        const duty = page.locator("#incident-participant-duty");
        const originalDuty = await duty.inputValue();
        await checkboxes.first().check();
        await duty.selectOption({label: "Database support"});
        await waitForText("#incident-participant-user", "Database shift");
        await waitForText("#incident-participant-duty-status", "On duty as of");
        assert.equal(await checkboxes.first().inputValue(), String(fixture.readerId));
        assert.equal(await addParticipant.isDisabled(), true);
        assert.equal(await role.inputValue(), "responder");
        await duty.selectOption(originalDuty);
        assert.deepEqual((await checkboxes.evaluateAll(items => items.map(item => Number(item.value)))).sort(),
            [fixture.userId, fixture.readerId].sort());
        assert.equal(await addParticipant.isDisabled(), true);
        await checkboxes.first().check();
        await checkboxes.first().uncheck();
        assert.equal(await addParticipant.isDisabled(), true);
        await checkboxes.first().check();
        await checkboxes.last().check();
        const assigned = page.waitForResponse(response =>
            response.url().endsWith("/participants/batch") && response.request().method() === "POST");
        const refreshedChoices = page.waitForResponse(response =>
            response.url().endsWith("/assignment-options") && response.request().method() === "GET");
        await page.locator("#incident-participant-add").click();
        assert.equal((await assigned).status(), 201);
        await refreshedChoices;
        await waitForText("#incident-participants-list", "Responder");
        await waitForText("#incident-participant-duty-status", "No participants available");
        assert.equal(await addParticipant.isDisabled(), true);
        await role.selectOption("communications");
        assert.equal(await participant.locator(".incident-choice-heading").count(), 0);
        await duty.selectOption({label: "Database support"});
        await waitForText("#incident-participant-user", "Database shift");
        await participant.locator(`input[value="${fixture.readerId}"]`).check();
        const [customAssignment] = await Promise.all([
            page.waitForResponse(response => response.url().endsWith("/participants") && response.request().method() === "POST"),
            addParticipant.click()
        ]);
        assert.equal((await customAssignment.json()).role, "communications");
        const soleChoice = participant.locator("input[type=hidden]");
        await soleChoice.waitFor({state: "attached"});
        assert.equal(await soleChoice.inputValue(), String(fixture.userId));
        assert.equal(await checkboxes.count(), 0);
        const soleSaved = page.waitForResponse(response =>
            response.url().endsWith("/participants") && response.request().method() === "POST");
        await addParticipant.click();
        const soleResponse = await soleSaved;
        assert.equal(soleResponse.status(), 201);
        assert.equal((await soleResponse.json()).user_id, fixture.userId);
        await waitForText("#incident-participant-duty-status", "No participants available");
        await role.selectOption("commander");
        assert.equal(await duty.locator("option:checked").innerText(), "Primary");
        assert.equal(await participant.getByRole("radio").count(), 3);
        assert.equal(await addParticipant.isDisabled(), true);
        await waitForText("#incident-participant-user", "On call now");
        await waitForText("#incident-details-summary", "Group default");
        await participant.locator(`input[value="${fixture.helperId}"]`).check();
        const commanderSaved = page.waitForResponse(response =>
            response.url().endsWith("/participants") && response.request().method() === "POST");
        await page.locator("#incident-participant-add").click();
        assert.equal((await commanderSaved).status(), 201);
        await waitForText("#incident-participants-list", "Commander");
        await waitForText("#incident-participant-duty-status", "A commander is already assigned");
        assert.equal(await addParticipant.isDisabled(), true);
        await page.locator("#incident-workspace-stakeholder-email").fill("external@example.org");
        await page.locator("#incident-stakeholder-add").click();
        await waitForText("#incident-stakeholders-list", "external@example.org");
        await page.locator("#incident-service-select").selectOption(String(fixture.serviceId));
        await page.locator("#incident-service-add").click();
        await waitForText("#incident-services-list", "Current service impact");
        await page.locator("#incident-comment-input").fill("Operational <script>window.bad=1</script>\nSecond line");
        await page.locator("#incident-comment-add").click();
        await commentsTab.click();
        await waitForText("#incident-comments-list", "Second line");
        assert.equal(await commentsTab.getAttribute("aria-selected"), "true");
        await historyTab.click();
        await waitForText("#incident-events", "Second line");
        assert.equal(await page.getByText("Second line").filter({visible: true}).count(), 1);
        assert.equal(await page.evaluate(() => window.bad), undefined);
        await page.locator("#incident-root-cause").fill("Failed dependency");
        await page.locator("#incident-resolution-summary").fill("Dependency restored");
        const resolutionSaved = page.waitForResponse(response => response.request().method() === "PATCH"
            && new URL(response.url()).pathname === `/api/incidents/${fixture.incidentId}`);
        const refreshedActivity = page.waitForResponse(response => new URL(response.url()).pathname === `/api/incidents/${fixture.incidentId}/activity`);
        await page.locator("#incident-resolution-save").click();
        assert.equal((await resolutionSaved).status(), 200);
        await (await refreshedActivity).finished();
        await ready();

        // A stale version leaves the user's draft intact; reload is explicit.
        const saved = await (await context.request.get(`/api/incidents/${fixture.incidentId}`)).json();
        assert.equal(saved.root_cause, "Failed dependency");
        assert.equal(saved.resolution_summary, "Dependency restored");
        const changed = await context.request.patch(`/api/incidents/${fixture.incidentId}`, {
            data: {row_version: saved.row_version, root_cause: "Concurrent update"},
        });
        assert.equal(changed.status(), 200);
        await page.locator("#incident-root-cause").fill("Unsaved draft");
        await page.locator("#incident-resolution-save").click();
        await page.locator("#incident-details-reload").waitFor({state: "visible"});
        assert.equal(await page.locator("#incident-root-cause").inputValue(), "Unsaved draft");
        assert.match(await page.locator("#incident-details-error").innerText(), /text is preserved/);
        await page.locator("#incident-details-reload").click();
        await page.waitForFunction(() => document.querySelector("#incident-root-cause").value === "Concurrent update");
        await waitForText("#incident-resolution-draft", "Unsaved draft");
        await page.locator("#incident-restore-draft").click();
        assert.equal(await page.locator("#incident-root-cause").inputValue(), "Unsaved draft");

        // Browser history and the breadcrumb both return to the filtered list.
        await page.goBack();
        await page.waitForURL(/\/incidents\?/);
        assert.equal(new URL(page.url()).searchParams.get("search"), "Workspace");
        assert.equal(await page.locator("#incidents-search").inputValue(), "Workspace");
        await page.goForward();
        await ready();
        await page.goBack();
        await page.locator("#incidents-list-view").waitFor({state: "visible"});
        await page.locator(".incident-title-button").first().waitFor();
        assert.equal(await page.locator("#incidents-status-filter").inputValue(), "declared");
        assert.equal(await page.locator("#incidents-page-size").inputValue(), "10");
        assert.ok(await page.locator(".incident-title-button").first().evaluate(node => document.activeElement === node));
        await page.goto(url);
        await ready();
        await page.locator("#incident-back").click();
        await page.locator(".incident-title-button").first().waitFor();
        assert.equal(new URL(page.url()).search, new URL(url, fixture.baseUrl).search);
        await page.locator(".incident-title-button").first().click();
        await ready();
        await page.reload();
        await ready();
        assert.equal(await page.locator("#incident-root-cause").inputValue(), "Concurrent update");

        // Delayed detail success cannot resurrect a workspace after menu navigation.
        let release;
        let received;
        const held = new Promise(resolve => { release = resolve; });
        const requested = new Promise(resolve => { received = resolve; });
        const detailPattern = `**/api/incidents/${fixture.incidentId}`;
        await page.route(detailPattern, async route => {
            if (route.request().method() === "GET") { received(); await held; }
            await route.continue();
        });
        await page.locator("#incident-resolution-save").click();
        await requested;
        await page.locator('.menu-link[href="/incidents"]').click();
        const completed = page.waitForResponse(response => response.request().method() === "GET"
            && new URL(response.url()).pathname === `/api/incidents/${fixture.incidentId}`);
        release();
        const delayedDetail = await completed;
        assert.equal(delayedDetail.status(), 200);
        await delayedDetail.finished();
        await page.locator("#incidents-list-view").waitFor({state: "visible"});
        assert.equal(await page.locator("#incident-details-modal").isVisible(), false);
        await page.unroute(detailPattern);

        // Collection failures must be visible and must not render stale content.
        await page.route(`**/api/incidents/${fixture.incidentId}/activity`, route => route.fulfill({
            status: 503, contentType: "application/json", body: JSON.stringify({message: "Activity unavailable"}),
        }));
        await page.goto(url);
        await waitForText("#incident-events", "Activity unavailable");
        await page.unroute(`**/api/incidents/${fixture.incidentId}/activity`);

        // All six locales render actual template and dynamic role translations.
        for (const locale of ["en", "ru", "de", "fr", "es", "zh"]) {
            await context.addCookies([{name: "incidentrelay_locale", value: locale, url: fixture.baseUrl}]);
            await page.goto(url);
            await ready(locale);
            const common = JSON.parse(fs.readFileSync("app/static/i18n/" + locale + "/common.json", "utf8"));
            const reloadLabels = await page.locator(".btn-reload").allTextContents();
            assert(reloadLabels.every(label => label.trim() === common["common.reload"]), locale);
            const dictionary = JSON.parse(fs.readFileSync(`app/static/i18n/${locale}/incidents.json`, "utf8"));
            assert.equal(await page.locator("#incident-participants-section h3").innerText(), dictionary["incidents.workspace.participants"]);
            await waitForText("#incident-participants-list", dictionary["incidents.workspace.role.commander"]);
        }
        await context.addCookies([{name: "incidentrelay_locale", value: "en", url: fixture.baseUrl}]);
        await page.goto(url);
        await ready();
        await page.screenshot({path: "tests/.tmp/workspace-desktop.png", fullPage: true});
        await page.locator("#incident-root-cause").focus();
        await page.keyboard.press("Tab");
        assert.equal(await page.locator("#incident-resolution-summary").evaluate(el => el === document.activeElement), true);
        await page.setViewportSize({width: 390, height: 844});
        await page.screenshot({path: "tests/.tmp/workspace-mobile.png", fullPage: true});
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), true);
        assert.deepEqual(errors, []);

        const commander = page.locator("#incident-participants-list .incidents-collection-row").filter({hasText: "Commander"});
        await commander.getByRole("button", {name: "Remove", exact: true}).click();
        await waitForText("#incident-participants-list", "Responder");
        await commander.waitFor({state: "detached"});
        for (const selector of ["#incident-stakeholders-list", "#incident-services-list"]) {
            await page.locator(selector).getByRole("button", {name: "Remove", exact: true}).click();
            await page.waitForFunction(target => document.querySelectorAll(target + " button").length === 0
                && !document.querySelector(target).textContent.includes("Loading..."), selector);
        }

        // Explicit browser timezones, including both sides of the DST fallback.
        for (const [timezone, expected] of [["UTC", [0, 1]], ["Europe/Moscow", [3, 4]], ["Europe/Berlin", [2, 2]]]) {
            const zone = await browser.newContext({timezoneId: timezone, locale: "en-GB"});
            const zonePage = await zone.newPage();
            await zonePage.addScriptTag({path: "app/static/js/core/dates.js"});
            const times = await zonePage.evaluate(() => ["2026-10-25T00:30:00Z", "2026-10-25T01:30:00Z"].map(value => formatDateTimeMinutes(value)));
            times.forEach((time, index) => assert(time.endsWith(String(expected[index]).padStart(2, "0") + ":30")));
            await zone.close();
        }

        await page.setViewportSize(desktop);
        async function classifyAsIncident(groupId, mode) {
            await page.goto("/alerts/" + groupId);
            await review.locator("[data-review-edit]").click();
            await selectOutcome("incident");
            await review.locator("[name=mode]").selectOption(mode);
        }
        await classifyAsIncident(fixture.declarationGroupId, "create_incident");
        await review.locator("[type=submit]").click();
        const resultLink = review.locator("[data-review-summary] a");
        await resultLink.waitFor({state: "visible"});
        const destination = await resultLink.getAttribute("href");
        assert.match(destination, /^\/incidents\/\d+$/);
        const declaredId = Number(destination.split("/").pop());
        assert.notEqual(declaredId, fixture.incidentId);

        await classifyAsIncident(fixture.relatedGroupId, "incident_target");
        await targetPicker.locator(".ts-control input").fill("#" + declaredId);
        await page.locator('#alert-review-target-ts-dropdown .option[data-value="' + declaredId + '"]').click();
        await review.locator("[type=submit]").click();
        await resultLink.waitFor({state: "visible"});
        assert.equal(await resultLink.getAttribute("href"), destination);
        await resultLink.click();
        await page.waitForURL(fixture.baseUrl + destination);
        const linkedGroups = page.locator("#incident-linked-alert-groups .incident-relation-editor");
        await alertsTab.click();
        await linkedGroups.nth(1).waitFor();
        assert.deepEqual((await linkedGroups.evaluateAll(selects => selects.map(select => select.value))).sort(),
            ["primary", "related"]);

        await context.addCookies([{name: "incidentrelay_jwt", value: fixture.readerToken, url: fixture.baseUrl}]);
        await page.goto(url);
        await ready();
        assert.equal(await page.locator("#incident-participant-add").isVisible(), false);
        assert.equal(await page.locator("#incident-merge").isVisible(), false);
        assert.equal(await page.locator("#incident-split").isVisible(), false);
        await page.locator("#incident-team-help summary").click();
        await waitForText("#incident-help-requests", "Database response · Accepted");
        assert.equal(await page.locator("#incident-help-form button").isVisible(), false);
        assert.equal(await page.locator("#incident-root-cause").isDisabled(), true);
        assert.equal(await relationEditor.count(), 0);
        assert.equal((await context.request.post(`/api/incidents/${fixture.incidentId}/comments`, {data: {body: "forbidden"}})).status(), 403);
        await page.goto("/alerts/" + fixture.relatedGroupId);
        await resultLink.waitFor({state: "visible"});
        assert.equal(await resultLink.getAttribute("href"), destination);
        assert.equal(await review.locator("[data-review-edit]").isVisible(), false);
        await context.addCookies([{name: "incidentrelay_jwt", value: fixture.token, url: fixture.baseUrl}]);
        await page.goto("/incidents/" + fixture.mergeSource);
        const mergePanel = page.locator("#incident-merge");
        await mergePanel.locator("summary").click();
        await mergePanel.locator(".ts-control input").fill("Merge browser target");
        await page.locator('#incident-merge-target-ts-dropdown .option[data-value="' + fixture.mergeTarget + '"]').click();
        await mergePanel.getByRole("button", {name: "Preview merge"}).click();
        const mergeConfirm = mergePanel.getByRole("button", {name: "Confirm merge"});
        await mergeConfirm.waitFor();
        assert.equal(await mergeConfirm.isDisabled(), true);
        const canonicalPath = "/api/incidents/" + fixture.mergeTarget;
        const canonical = await (await context.request.get(canonicalPath)).json();
        const edit = await context.request.patch(canonicalPath, {
            data: {title: "Updated canonical incident", row_version: canonical.row_version},
        });
        assert.equal(edit.status(), 200);
        await mergePanel.getByRole("checkbox").check();
        await mergeConfirm.click();
        await waitForText("#incident-merge-result", "Preview the merge again");
        await mergePanel.getByRole("button", {name: "Preview merge"}).click();
        await waitForText("#incident-merge-result", "Updated canonical incident");
        await mergePanel.getByRole("checkbox").check();
        await mergeConfirm.click();
        await page.waitForURL(url => url.pathname === "/incidents/" + fixture.mergeTarget);
        await waitForText("#incident-events", "Source incident merged here");
        await page.locator("#incident-events").getByRole("link", {name: "#" + fixture.mergeSource, exact: true}).click();
        await page.locator("#incident-details-summary").getByRole("link", {
            name: "Open canonical incident #" + fixture.mergeTarget,
        }).waitFor();
        assert.equal(await mergePanel.isVisible(), false);
        const split = page.locator("#incident-split");
        assert.equal(await split.isVisible(), false);
        const added = await context.request.post(canonicalPath + "/affected-services", {
            data: {service_id: fixture.serviceId},
        });
        assert(added.ok());
        await page.goto("/incidents/" + fixture.mergeTarget);
        await split.locator("summary").click();
        const previewSplit = split.getByRole("button", {name: "Preview transfer"});
        const confirmSplit = split.getByRole("button", {name: "Create incident and move links"});
        const splitTitle = split.getByLabel("New incident title");
        await split.locator("#incident-split-services input").waitFor();
        await splitTitle.fill("Independent outage");
        assert.equal(await previewSplit.isDisabled(), true);
        await split.locator("#incident-split-groups input").first().check();
        await previewSplit.click();
        await confirmSplit.waitFor();
        assert.equal(await previewSplit.isVisible(), false);
        await waitForText("#incident-split-result", "Firing");
        await split.locator("#incident-split-services input").check();
        assert.equal(await confirmSplit.count(), 0);
        assert.equal(await previewSplit.isVisible(), true);
        await previewSplit.click();
        await waitForText("#incident-split-result", "Workspace service");
        assert.equal(await split.locator("#incident-split-result a").count(), 2);
        const latest = await (await context.request.get(canonicalPath)).json();
        const revision = await context.request.patch(canonicalPath, {
            data: {title: "Concurrent change", row_version: latest.row_version},
        });
        assert(revision.ok());
        await confirmSplit.click();
        await waitForText("#incident-split-result", "Reload the incident");
        assert.equal(await confirmSplit.count(), 0);
        await split.locator("#incident-split-result button").click();
        await waitForText("#incident-details-title", "Concurrent change");
        await split.locator("summary").click();
        await splitTitle.fill("Independent outage");
        await split.locator("#incident-split-groups input").first().check();
        await split.locator("#incident-split-services input").check();
        await previewSplit.click();
        await confirmSplit.click();
        await waitForText("#incident-details-title", "Independent outage");
        await waitForText("#incident-services-list", "Workspace service");
        await waitForText("#incident-events", "Split from incident");
        await page.locator("#incident-events").getByRole("link", {name: "#" + fixture.mergeTarget, exact: true}).click();
        await waitForText("#incident-events", "Links moved to a new incident");
        await waitForText("#incident-linked-alert-groups-count", "1");
        assert.deepEqual(errors, []);
        console.log("Workspace browser scenarios passed");
    } catch (error) {
        console.error("Browser errors:", errors);
        console.error("Failed static assets:", failedAssets);
        if (page) { await page.screenshot({path: "tests/.tmp/workspace-failure.png", fullPage: true}); }
        throw error;
    } finally {
        await browser.close();
    }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
