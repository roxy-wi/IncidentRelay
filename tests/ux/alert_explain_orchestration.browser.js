"use strict";

const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const fixture = JSON.parse(process.env.ALERT_EXPLAIN_FIXTURE);

async function checkIncidentAutomation(page) {
    await page.goto("/incidents/" + fixture.automatedIncidentId);
    const activity = page.locator("#incident-events .event-item");
    for (const title of ["Incident declared", "AlertGroup linked", "Participant added"]) {
        const event = activity.filter({has: page.getByText(title, {exact: true})});
        await event.waitFor();
        const text = await event.innerText();
        assert.match(text, /Event Orchestration/);
        assert.match(text, /Orchestration #\d+ · .+ · execution #\d+/);
    }
}

async function checkParticipantAudit(page) {
    const action = "incident.participant_add";
    const label = "Incident participant added";
    await page.goto("/admin/audit-log");
    const filter = page.locator("#audit-log-action");
    const [response] = await Promise.all([
        page.waitForResponse(result => {
            const url = new URL(result.url());
            return url.pathname === "/api/admin/audit-logs" && url.searchParams.get("action") === action;
        }),
        filter.selectOption({label}),
    ]);
    const {items} = await response.json();
    assert.ok(items.length && items.every(item => item.action === action));
    await page.waitForURL(url => url.searchParams.get("action") === action);
    assert.equal(await filter.inputValue(), action);
    const row = page.locator("#audit-log-table tr").first();
    await row.getByText(label, {exact: true}).waitFor();
    assert.deepEqual(await page.locator("#audit-log-table .audit-log-action").allTextContents(),
        items.map(() => label));
    await row.locator(".audit-log-view-details").click();
    assert.equal(await page.locator("#audit-log-details-subtitle").textContent(), label);
    await page.locator("#audit-log-details-summary").getByText(label, {exact: true}).waitFor();
    assert.equal(await page.evaluate(() => auditLogActionLabel("future.action")), "future.action");
}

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
        // The second delivery becomes visible after the operator first opens Explain.
        await page.route("**/api/alert-groups/" + fixture.alertId + "/explain", async route => {
            const response = await route.fetch();
            const traces = await response.json();
            await route.fulfill({json: traces.filter(trace => trace.trace_id === fixture.firstTrace)});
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
        const run = saved.orchestration.executions[0];
        const processedAt = await page.evaluate(value => formatDateTime(value), run.created_at);
        const subtitle = details.locator("#orchestration-execution-modal-subtitle");
        assert.equal(await subtitle.innerText(), "#" + run.execution_id + " · Version v1 · Processed at " + processedAt);
        assert.ok((await shadow.innerText()).includes("Processed at " + processedAt));
        const skipped = rules.locator("article").filter({hasText: "Stage only"});
        assert.match(await skipped.innerText(), /Not matched/i);
        assert.match(await skipped.innerText(), /labels.environment.*stage.*actual.*prod/);
        assert.match(await rules.innerText(), /set_title.*original.*→.*Proposed title/);
        await details.getByRole("tab", {name: "Summary"}).click();
        assert.match(await details.locator("#orchestration-execution-summary").innerText(), /Known issue · Planned only/);
        assert.match(await details.locator("#orchestration-execution-summary").innerText(), /Escalation level · 2 · Planned only/);
        await details.locator(".orchestration-simulation-kv").filter({hasText: "Responder"})
            .getByText("Planned only", {exact: true}).waitFor();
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
        await details.getByRole("tab", {name: "Summary"}).click();
        assert.match(await details.locator("#orchestration-execution-summary").innerText(), /Incident created #\d+/);
        assert.match(await details.locator("#orchestration-execution-summary").innerText(), /Incident · Classification applied/);
        assert.match(await details.locator("#orchestration-execution-summary").innerText(), /Participants assigned: 1/);
        await details.locator(".app-modal-close").click();
        const summary = page.locator("#alert-explain-summary");
        await page.locator('[data-alert-details-tab="summary"]').click();
        await page.locator('[data-alert-details-tab="explain"]').click();
        await summary.getByText(fixture.latestTrace, {exact: true}).waitFor();
        assert.equal(await runs.count(), 0);

        await page.goto("/alerts?trace_id=" + fixture.firstTrace);
        await summary.getByText(fixture.firstTrace, {exact: true}).waitFor();
        await page.locator('[data-alert-details-tab="summary"]').click();
        await page.locator('[data-alert-details-tab="explain"]').click();
        assert.match(await shadow.innerText(), /Production <API>/);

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
        await page.setViewportSize({width: 1280, height: 900});
        const workspace = "/event-orchestration?orchestration_id=" + fixture.orchestrationId;
        await page.goto(workspace);
        await page.locator('[data-orchestration-tab="versions"]').click();
        const versionMenu = page.locator("#orchestration-version-table .app-action-menu-toggle").first();
        await versionMenu.click();
        assert.equal(await page.getByRole("menuitem", {name: "Rollback"}).count(), 0);
        await page.getByRole("menuitem", {name: "View", exact: true}).click();
        await page.locator("#orchestration-version-definition").getByText(/Production <API>/).waitFor();

        await page.locator('[data-orchestration-tab="executions"]').click();
        const href = "/alerts/" + fixture.alertId + "#alert-" + fixture.childId;
        const alertLink = page.locator("#orchestration-execution-table a").filter({hasText: "#" + fixture.childId + " ·"}).first();
        await alertLink.waitFor();
        assert.equal(await alertLink.innerText(), "#" + fixture.childId + " · original");
        const orphan = page.getByRole("cell", {name: "orphan-resolve · original", exact: true});
        await orphan.waitFor();
        assert.equal(await orphan.locator("a").count(), 0);
        assert.equal(await alertLink.getAttribute("href"), href);
        const executionMenu = alertLink.locator("..").locator("..").getByRole("button", {name: "Actions"});
        await executionMenu.click();
        await page.getByRole("menuitem", {name: "Trace", exact: true}).click();
        assert.match(await subtitle.innerText(), /Version v1 · Processed at/);
        await details.locator(".app-modal-close").click();
        assert.ok(await executionMenu.evaluate(el => el === document.activeElement));
        await alertLink.click();
        await page.locator('.alert-child-item.is-highlighted[data-child-alert-id="' + fixture.childId + '"]').waitFor();

        await page.goto("/alerts/" + fixture.draftId);
        await page.locator("[data-draft-preview]").filter({hasText: "Disk full"}).waitFor();
        await page.locator("[data-draft-roles]").filter({hasText: "Responder"}).waitFor();
        assert.equal(await page.locator("#alert-draft-form").isVisible(), false);
        await context.addCookies([{name: "incidentrelay_jwt", value: fixture.adminToken, url: fixture.baseUrl}]);
        await checkIncidentAutomation(page);
        await page.goto(workspace);
        await page.locator('[data-orchestration-tab="simulator"]').click();
        await page.locator("#orchestration-simulation-payload").fill(JSON.stringify({
            source: fixture.source, forced_route_id: fixture.routeId, dedup_key: "preview",
            title: "Test", labels: {environment: "prod"}
        }));
        await page.locator("#orchestration-run-simulation").click();
        await page.locator("#orchestration-simulation-view").getByText("Would create an incident for a new alert group", {exact: true}).first().waitFor();
        await page.locator("#orchestration-simulation-summary").getByText("Known issue · Would classify a new alert group").waitFor();
        await page.locator("#orchestration-simulation-summary").getByText("Participants to assign: 1").waitFor();
        await page.locator("#orchestration-simulation-summary").getByText("Escalation level · 2 · Would schedule").waitFor();
        await page.locator('[data-orchestration-tab="rules"]').click();
        await page.locator('[data-rule-edit="1"]').click();
        const classification = page.locator(".orchestration-action-classification");
        assert.equal(await classification.inputValue(), "known_issue");
        assert.equal(await classification.locator("option").count(), 9);
        await classification.selectOption("planned_activity");
        await page.locator("#orchestration-rule-save").click();
        const definition = JSON.parse(await page.locator("#orchestration-definition-json").inputValue());
        assert.deepEqual(definition.rules[1].actions.at(-3).trigger, {type: "escalation", level: 2});
        assert.deepEqual(definition.rules[1].actions.at(-2), {type: "assign_incident_participant", role: "responder"});
        assert.deepEqual(definition.rules[1].actions.at(-1), {
            type: "set_alert_group_classification", classification: "planned_activity"
        });
        await page.locator("#orchestration-add-rule").click();
        await page.locator("#orchestration-action-add").click();
        const search = page.locator("#orchestration-action-editor .ts-control input");
        await search.fill("set_alert_group_classification");
        await page.locator('.option[data-value="set_alert_group_classification"]:visible').click();
        await page.locator("#orchestration-rule-save").click();
        assert.ok(await classification.evaluate(select => select.validity.valueMissing));
        await classification.selectOption("test_alert");
        await page.locator("#orchestration-action-add").click();
        await search.last().fill("create_incident_draft");
        await page.locator('.option[data-value="create_incident_draft"]:visible').click();
        await page.locator(".orchestration-action-trigger").last().selectOption("duration");
        const threshold = page.locator(".orchestration-trigger-value:visible");
        await page.locator("#orchestration-rule-save").click();
        assert.ok(await threshold.evaluate(input => input.validity.valueMissing));
        await threshold.fill("600");
        await page.locator("#orchestration-action-add").click();
        await search.last().fill("assign_incident_participant");
        await page.locator('.option[data-value="assign_incident_participant"]:visible').click();
        const participant = page.locator(".orchestration-participant-role");
        await page.locator("#orchestration-rule-save").click();
        assert.ok(await participant.evaluate(select => select.validity.valueMissing));
        await participant.selectOption("communications");
        await page.locator("#orchestration-action-editor .ts-control").last().click();
        await page.locator('.option[data-value="' + fixture.dutyId + '"]:visible').click();
        await page.locator("#orchestration-rule-save").click();
        const added = JSON.parse(await page.locator("#orchestration-definition-json").inputValue());
        assert.deepEqual(added.rules.at(-1).actions, [
            {type: "set_alert_group_classification", classification: "test_alert"},
            {type: "create_incident_draft", trigger: {type: "duration", seconds: 600}},
            {type: "assign_incident_participant", role: "communications", on_call_role_id: fixture.dutyId}
        ]);
        await page.locator('[data-orchestration-tab="versions"]').click();
        await versionMenu.click();
        await page.getByRole("menuitem", {name: "Rollback"}).waitFor();
        await versionMenu.click();
        await page.locator('[data-orchestration-tab="webhooks"]').click();
        await page.locator("#orchestration-webhook-table .app-action-menu-toggle").click();
        await page.getByRole("menuitem", {name: "Delete", exact: true}).waitFor();
        await page.getByRole("menuitem", {name: "Edit", exact: true}).click();
        assert.equal(await page.locator("#orchestration-webhook-name").inputValue(), "Page responder");
        await page.goto("/incidents");
        await page.locator('a[href="/alerts?incident_draft=1"]').click();
        const inbox = page.locator("#alerts-table-view tbody tr").filter({hasText: "Incident draft"});
        await inbox.nth(1).waitFor();
        assert.ok(await page.locator("#incident-draft-filter").isChecked());
        assert.equal(await page.locator("#alerts-table-view tbody tr").count(), 2);
        await inbox.filter({hasText: "Slow requests"}).locator(".alerts-id-link").click();
        await page.locator("[data-draft-dismiss]").click();
        await page.locator("#app-dialog-confirm").click();
        await page.locator("#alert-incident-draft").waitFor({state: "hidden"});
        await page.locator("#close-alert-details").click();
        await inbox.nth(1).waitFor({state: "detached"});
        await inbox.filter({hasText: "Disk full"}).locator(".alerts-id-link").click();
        const title = page.locator("#alert-draft-title");
        await title.waitFor();
        assert.ok(await page.locator("[data-draft-reload]").evaluate(button => button.classList.contains("btn-reload")));
        assert.equal(await title.inputValue(), "Disk full");
        assert.equal(await page.locator("#modal-alert-create-incident").isVisible(), false);
        await title.fill("Storage outage");
        await page.locator("#alert-draft-priority").selectOption("p1");
        await page.locator("#alert-draft-description").fill("Writes blocked");
        await page.locator('#alert-draft-form button[type="submit"]').click();
        await page.waitForURL(/\/incidents\/\d+/);
        await page.locator("#incident-events .event-item").filter({hasText: "Participant added"})
            .getByText(fixture.participant + " · Responder", {exact: true}).waitFor();
        await page.goto("/alerts?incident_draft=1");
        await page.locator("#alerts-table .empty-table-cell").waitFor();
        assert.equal(await inbox.count(), 0);
        await checkParticipantAudit(page);
        assert.deepEqual(errors, []);
    } finally {
        await browser.close();
    }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
