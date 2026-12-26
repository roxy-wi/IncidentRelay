"use strict";

const assert = require("node:assert/strict");
const {chromium} = require("playwright");
const fixture = JSON.parse(process.env.TEAM_CREATE_FIXTURE);

async function main() {
    const browser = await chromium.launch({
        headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
    });
    try {
        const context = await browser.newContext({
            baseURL: fixture.baseUrl, serviceWorkers: "block",
            viewport: {width: 1440, height: 1080},
        });
        await context.addCookies([
            {name: "incidentrelay_jwt", value: fixture.token, url: fixture.baseUrl},
            {name: "incidentrelay_locale", value: "en", url: fixture.baseUrl},
        ]);
        const page = await context.newPage();
        page.setDefaultTimeout(10000);
        const errors = [];
        page.on("pageerror", error => errors.push(error.message));
        await page.route("**/*", route => new URL(route.request().url()).origin === fixture.baseUrl
            ? route.continue() : route.abort());

        for (const [route, object] of [
            ["rotations", "rotation"], ["routes", "route"],
            ["channels", "channel"], ["silences", "silence"],
            ["escalation-policies", "escalation-policy"],
            ["notification-policies", "notification-policy"],
            ["priority-policies", "priority-policy"], ["matcher-presets", "matcher-preset"],
        ]) {
            // A read-only team in the global filter must not clear the form's
            // writable default, particularly when a policy form is reset.
            await page.goto(`/${route}?team=${fixture.readOnlyTeamId}`);
            if (fixture.imported && ["rotation", "matcher-preset"].includes(object)) {
                await page.waitForFunction(() => currentUserUiTeams !== null);
                assert.equal(await page.locator(`#open-${object}-create-modal`).isVisible(), false,
                    object + " must not gain write access to the imported team");
                continue;
            }
            await page.locator(`#${object}-team option[value='${fixture.teamId}']`).waitFor({state: "attached"});
            await page.locator(`#open-${object}-create-modal`).click();
            const modal = page.locator(`#${object}-form-modal`);
            await modal.waitFor({state: "visible"});
            const options = await page.locator(`#${object}-team option`).evaluateAll(
                nodes => nodes.map(node => node.value).filter(Boolean)
            );
            assert.deepEqual(options, [String(fixture.teamId)], object + " writable targets");
            assert.equal(await page.locator(`#${object}-team`).inputValue(), String(fixture.teamId));

            if (object === "channel") {
                assert.deepEqual(await page.locator("#channel-group option").evaluateAll(
                    nodes => nodes.map(node => node.value).filter(Boolean)
                ), [String(fixture.groupId)], "channel groups must have writable teams");
            }
            if (object === "matcher-preset") continue;

            await page.locator(`#${object}-name`).fill("Managed " + object);
            if (object === "rotation") {
                await page.waitForFunction(() => document.querySelector("#rotation-role").value === "primary");
                assert.equal(await page.locator("#rotation-edit-role").isVisible(), false);
                await page.locator("#rotation-custom-role summary").click();
                await page.locator("#rotation-role-name").fill("Temporary duty");
                await page.locator("#rotation-role-slug").fill("temp_duty");
                await page.locator("#create-rotation-role").click();
                await page.waitForFunction(() => document.querySelector("#rotation-role").value === "temp_duty");
                await page.locator("#rotation-edit-role summary").click();
                await page.locator("#rotation-edit-role-name").fill("Renamed duty");
                await page.locator("#rename-rotation-role").click();
                await page.waitForFunction(() => document.querySelector("#rotation-role option:checked")?.textContent === "Renamed duty");
                await page.locator("#rotation-edit-role summary").click();
                await page.locator("#delete-rotation-role").click();
                await page.locator("#app-dialog-confirm").click();
                await page.waitForFunction(() => document.querySelector("#rotation-role").value === "primary");
                assert.equal(await page.locator("#rotation-role option[value=temp_duty]").count(), 0);
                await page.locator("#rotation-custom-role summary").click();
                await page.locator("#rotation-role-name").fill("Database support");
                await page.locator("#rotation-role-slug").fill("database_support");
                await page.locator("#create-rotation-role").click();
                await page.waitForFunction(() => document.querySelector("#rotation-role").value === "database_support");
                await page.locator("#rotation-start").fill("2026-01-01T09:00");
            } else if (object === "channel") {
                await page.locator("#channel-type").selectOption("webhook");
                await page.locator("#cfg-webhook-url").fill("https://hooks.example.com/incidentrelay");
            } else if (object === "priority-policy") {
                await page.locator("#priority-policy-source-priority-mode").selectOption("prefer");
                await page.locator("#priority-policy-fallback-mode").selectOption("fixed_priority");
                await page.locator("#priority-policy-fallback-priority").selectOption({index: 1});
            } else if (object === "silence") {
                await page.locator("#silence-starts-at").fill("2098-01-01T09:00");
                await page.locator("#silence-ends-at").fill("2098-01-01T10:00");
            }
            const [response] = await Promise.all([
                page.waitForResponse(response => new URL(response.url()).pathname === `/api/${route}`
                    && response.request().method() === "POST"),
                page.locator(`#save-${object}`).click(),
            ]);
            assert.equal(response.status(), 201, object + ": " + await response.text());
            assert.equal((await response.json()).team_id, fixture.teamId);
            await modal.waitFor({state: "hidden"});

            if (object === "rotation") {
                const rotation = await response.json();
                assert.equal(rotation.on_call_role, "database_support");
                await page.goto(`/rotations?team=${fixture.teamId}`);
                const row = page.locator(`#rotations-table tr[data-rotation-id='${rotation.id}']`);
                await row.getByText("Database support", {exact: true}).waitFor();
                await row.getByRole("button", {name: rotation.name}).click();
                await page.locator("#rotation-details-modal").getByRole("button", {name: "Edit", exact: true}).click();
                await page.waitForFunction(() => document.querySelector("#rotation-role").value === "database_support");
                await page.locator("#rotation-role").selectOption("incident_commander");
                const [updated] = await Promise.all([
                    page.waitForResponse(r => r.url().endsWith(`/api/rotations/${rotation.id}`)
                        && r.request().method() === "PUT"),
                    page.locator("#save-rotation").click(),
                ]);
                assert.equal(updated.status(), 200);
                assert.equal((await updated.json()).on_call_role, "incident_commander");
                await row.getByText("Incident commander", {exact: true}).waitFor();
            }
            if (object === "priority-policy") {
                const policy = await response.json();
                await page.goto(`/${route}?team=${fixture.teamId}`);
                const row = page.locator("#priority-policies-table tr").filter({hasText: policy.name});
                await row.getByRole("cell", {name: "Prefer source priority", exact: true}).waitFor();
                const priority = policy.fallback_priority;
                await row.getByRole("cell", {name: `${priority.name} (${priority.slug})`, exact: true}).waitFor();
            }

            const forbidden = await context.request.post(`/api/${route}`, {
                data: {...response.request().postDataJSON(), team_id: fixture.readOnlyTeamId},
            });
            assert.equal(forbidden.status(), 403, object + " must stay forbidden in a read-only team");
        }

        await page.goto("/teams");
        await page.waitForFunction(() => typeof currentUser !== "undefined" && currentUser);
        assert.equal(await page.locator("#open-team-create-modal").isVisible(), false,
            "team manager must not gain group-level team creation");

        async function switchGroup(groupId) {
            await page.locator("#topbar-profile").click();
            await page.locator("#profile-active-group").selectOption(String(groupId));
            const [response] = await Promise.all([
                page.waitForResponse(response => new URL(response.url()).pathname === "/api/profile/active-group"
                    && response.request().method() === "POST"),
                page.locator("#save-active-group").click(),
            ]);
            assert.equal(response.status(), 200);
            await page.waitForFunction(group => currentUser.active_group_id === group, groupId);
            // Stay in the same SPA session to exercise cached permission invalidation.
            const onCall = page.locator("#on-call-menu-toggle");
            if (await onCall.getAttribute("aria-expanded") === "false") await onCall.click();
            await page.locator("a.menu-link[href='/escalation-policies']").click();
            await page.locator("#escalation-policy-team").waitFor({state: "attached"});
        }
        async function checkCreateControls(groupId, teamWrite, groupWrite) {
            await page.waitForFunction(id => currentUserUiTeams?.user === currentUser
                && currentUserUiTeams.groupId === id, groupId);
            for (const [id, allowed] of [
                ["open-service-create-modal", teamWrite],
                ["open-business-service-create-modal", groupWrite],
                ["open-heartbeat-create-modal", teamWrite || groupWrite],
                ["run-heartbeat-overdue-check", teamWrite],
                ["open-maintenance-create-modal", groupWrite || teamWrite],
            ]) {
                const control = page.locator("#" + id);
                assert.equal(await control.isDisabled(), !allowed, id + " disabled");
                assert.equal(await control.evaluate(el => el.classList.contains("is-hidden")), !allowed, id);
            }
        }

        await checkCreateControls(fixture.groupId, true, false);
        await switchGroup(fixture.otherGroupId);
        await checkCreateControls(fixture.otherGroupId, false, false);
        await page.waitForFunction(groupId => currentUser.active_group_id === groupId &&
            document.querySelector("#open-escalation-policy-create-modal").disabled, fixture.otherGroupId);
        assert.equal(await page.locator("#open-escalation-policy-create-modal").isVisible(), false);
        // Check the actual pages as well as the controls in the inactive SPA panels.
        if (!fixture.imported) {
            for (const [path, name] of [
                ["services", "service"], ["business-services", "business-service"],
                ["heartbeats", "heartbeat"], ["maintenance-windows", "maintenance"],
            ]) {
                const query = name === "maintenance" ? "?team_id=" + fixture.otherTeamId : "";
                await Promise.all([
                    page.waitForResponse(r => new URL(r.url()).pathname === "/api/" + path && r.ok()),
                    page.goto("/" + path + query),
                ]);
                await page.locator("#reload-" + path).waitFor({state: "visible"});
                assert.equal(await page.locator("#open-" + name + "-create-modal").isVisible(), false, name);
                if (name === "heartbeat") {
                    assert.equal(await page.locator("#run-heartbeat-overdue-check").isVisible(), false);
                }
                if (name === "maintenance") {
                    assert.equal(await page.locator("#maintenance-window-modal").isVisible(), false,
                        "URL parameters must not open the create form for a viewer");
                }
            }
        }
        await switchGroup(fixture.editorGroupId);
        await checkCreateControls(fixture.editorGroupId, false, true);
        await switchGroup(fixture.groupId);
        await checkCreateControls(fixture.groupId, true, false);
        await page.locator("#open-escalation-policy-create-modal").waitFor({state: "visible"});
        await page.locator("#open-escalation-policy-create-modal").click();
        assert.equal(await page.locator("#escalation-policy-team").inputValue(), String(fixture.teamId));
        if (fixture.imported) {
            const team = await (await context.request.get(`/api/teams/${fixture.teamId}`)).json();
            assert.equal(team.sync.editable, false, "creating policies does not enable local edits");
            assert.equal(team.permissions.can_write, false);
        }
        assert.deepEqual(errors, [], "no browser JavaScript errors");
        console.log("Create forms, policy POSTs and group switching passed for group viewer + team manager");
    } finally {
        await browser.close();
    }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
