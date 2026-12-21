"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const root = path.resolve(__dirname, "../..");

function extractFunction(filename, name, nextName) {
    const src = fs.readFileSync(path.join(root, filename), "utf8");
    const start = src.indexOf("function " + name + "(");
    const end = src.indexOf("\nfunction " + nextName + "(", start);
    assert.ok(start >= 0 && end > start, name + " must be present");
    return src.slice(start, end);
}

const groupSelection = extractFunction(
    "app/static/js/pages/orchestrations.js", "orchestrationGroupId", "orchestrationClone"
);
const groupRole = extractFunction(
    "app/static/js/core/rbac_roles.js", "getCurrentUserGroupRole", "canEditGroup"
);

function scope(user, explicitGroupId = null) {
    const context = {
        currentUser: user,
        orchestrationExplicitGroupId: explicitGroupId,
        asArray: value => Array.isArray(value) ? value : [],
    };
    vm.createContext(context);
    vm.runInContext(groupSelection + "\n" + groupRole, context);
    return context;
}

// Membership id 6 and group id 2 must never be confused.
const membership = {id: 6, group_id: 2, role: "user_admin", active: true};
const user = {is_admin: false, active_group_id: null, groups: [membership]};
assert.equal(scope(user).orchestrationGroupId(), 2);
assert.equal(scope(user).getCurrentUserGroupRole(2), "user_admin");
assert.equal(scope(user).getCurrentUserGroupRole(6), null);

// Explicit active choice and persisted active group keep their precedence.
const multi = {...user, is_admin: true, groups: [
    {id: null, group_id: 1, role: "admin", active: true}, membership
]};
assert.equal(scope(multi).orchestrationGroupId(), null);
assert.equal(scope({...multi, groups: [...multi.groups].reverse()}).orchestrationGroupId(), null);
assert.equal(scope({...multi, active_group_id: 1}, 2).orchestrationGroupId(), 2);
assert.equal(scope({...multi, active_group_id: 1}).orchestrationGroupId(), 1);
assert.equal(scope(multi, 99).orchestrationGroupId(), null);
assert.equal(scope({...user, groups: []}).orchestrationGroupId(), null);

// Returning to the page follows a changed profile default until the operator chooses a group.
const returning = scope({...multi, active_group_id: 1});
assert.equal(returning.orchestrationGroupId(), 1);
returning.currentUser.active_group_id = 2;
assert.equal(returning.orchestrationGroupId(), 2);
returning.orchestrationExplicitGroupId = 1;
assert.equal(returning.orchestrationGroupId(), 1);
returning.currentUser.groups = [membership];
assert.equal(returning.orchestrationGroupId(), 2);
returning.currentUser.groups = multi.groups;
assert.equal(returning.orchestrationGroupId(), 2);

// Prevent false-positive permissions if a membership id equals another group id.
const second = {id: 7, group_id: 6, role: "viewer", active: true};
assert.equal(
    scope({...user, groups: [membership, second]}).getCurrentUserGroupRole(6),
    "viewer"
);

// Synthetic admin profile groups carry group_id even without a membership id.
assert.equal(
    scope({is_admin: true, active_group_id: null, groups: [
        {id: null, group_id: 9, role: "admin", active: true},
    ]}).orchestrationGroupId(),
    9
);

const loadWebhooks = extractFunction(
    "app/static/js/pages/orchestrations.js", "loadOrchestrationWebhooks", "openOrchestrationWebhookEditor"
);
const original = {id: 10, group_id: 2};
for (const current of [{id: 11, group_id: 3}, {id: 11, group_id: 2}, {id: 10, group_id: 3}, null]) {
    let respond;
    const currentActions = [{id: 42}];
    const context = {
        orchestrationCurrent: original,
        orchestrationCatalogCache: {webhook_actions: currentActions},
        apiGet: (url, callback) => {
            assert.equal(url, "/api/orchestration-webhook-actions?group_id=2");
            assert.ok(tableCleared);
            respond = callback;
        },
        asArray: value => value,
        $: selector => {
            assert.equal(selector, "#orchestration-webhook-table");
            assert.ok(!respond, "A stale webhook response must not touch the table");
            return {empty: () => { tableCleared = true; }};
        },
    };
    let tableCleared = false;
    vm.runInNewContext(loadWebhooks + "\nloadOrchestrationWebhooks();", context);
    context.orchestrationCurrent = current;
    respond({items: [{id: 99}]});
    assert.equal(context.orchestrationCatalogCache.webhook_actions, currentActions);
}

const page = "app/static/js/pages/orchestrations.js";
const openWorkspace = extractFunction(page, "openOrchestration", "closeOrchestrationWorkspace");
const loadCatalog = extractFunction(page, "loadOrchestrationCatalog", "loadOrchestrations");
for (const waitingForCatalog of [false, true]) {
    const requests = [];
    const context = {
        $: {extend: Object.assign},
        apiGet: (url, callback) => requests.push(callback),
        orchestrationOpenRequest: 0,
        orchestrationCatalogCache: null,
        orchestrationCurrent: null,
    };
    vm.runInNewContext(openWorkspace + "\n" + loadCatalog, context);
    context.openOrchestration(10);
    const firstItem = {id: 10, group_id: 2};
    if (waitingForCatalog) { requests[0](firstItem); }
    context.openOrchestration(11);
    if (waitingForCatalog) {
        requests[1]({group: {id: 2}});
    } else {
        requests[0](firstItem);
    }
    assert.equal(requests.length, waitingForCatalog ? 3 : 2);
    assert.equal(context.orchestrationCatalogCache, null);
    assert.equal(context.orchestrationCurrent, null);
}

// Drive both pickers through their registered change handlers.
const changes = new Map();
const fields = new Map();
function field(selector) {
    if (!fields.has(selector)) {
        fields.set(selector, {
            val(value) {
                if (!arguments.length) { return this.value; }
                this.value = value;
                return this;
            },
            on(event, target, handler) {
                if (event === "change") { changes.set(target, handler); }
            },
            append() { return this; }, empty() { return this; }, text() { return this; },
            prop() { return this; }, toggleClass() {}, addClass() {}, removeClass() {},
        });
    }
    return fields.get(selector);
}
field.extend = Object.assign;
const ui = vm.createContext({
    window: {}, document: {}, $: field, currentUser: {...multi, active_group_id: 1},
    asArray: value => Array.isArray(value) ? value : [], i18n: {t: key => key},
});
vm.runInContext(fs.readFileSync(path.join(root, "app/static/js/core/table_pagination.js"), "utf8"), ui);
vm.runInContext(fs.readFileSync(path.join(root, page), "utf8"), ui);
ui.loadOrchestrationCreateGroup = () => {};
ui.setOrchestrationRulesView = () => {};
const loadList = ui.loadOrchestrations;
ui.loadOrchestrations = () => {};
ui.finishOrchestrationEditor = () => {};
ui.apiGet = () => {};
const createPicker = "#orchestration-create-group";
const listPicker = "#orchestration-group";

// Cancelling a manual choice and then submitting an untouched default must follow the profile.
ui.configureOrchestrationEditor(null);
field(createPicker).val(2);
changes.get(createPicker).call(field(createPicker));
ui.configureOrchestrationEditor(null);
ui.apiPost = (url, data, done) => {
    assert.equal(data.group_id, Number(field(createPicker).val()));
    assert.equal(data.compatibility_mode, "hybrid");
    done({id: 10});
};
ui.submitOrchestrationCreate();
ui.currentUser.active_group_id = 2;
assert.equal(ui.orchestrationGroupId(), 2);

// A manual choice in a successfully submitted form still takes precedence.
ui.configureOrchestrationEditor(null);
field(createPicker).val(1);
changes.get(createPicker).call(field(createPicker));
ui.submitOrchestrationCreate();
assert.equal(ui.orchestrationGroupId(), 1);

// A metadata-only edit must never turn a previously inactive rule on.
ui.populateOrchestrationServiceSelect = () => {};
for (const mode of ["active", "disabled", "shadow"]) {
    const stored = {id: 41, group_id: 1, mode, compatibility_mode: "legacy", permissions: {publish: true}};
    const visible = ui.orchestrationForDisplay(stored);
    assert.equal(visible.mode, mode === "shadow" ? "shadow" : "disabled");
    assert.equal(visible.enabled, mode === "shadow");
    assert.equal(visible.compatibility_mode, "hybrid");
    assert.equal(stored.compatibility_mode, "legacy");
    const patches = [];
    ui.apiRequest = (method, url, data, done) => {
        assert.equal(method, "PATCH");
        patches.push({url, data});
        done(stored);
    };
    ui.configureOrchestrationEditor(visible);
    field("#orchestration-create-name").val("Renamed");
    ui.submitOrchestrationCreate();
    assert.deepEqual(patches.map(p => p.url), ["/api/event-orchestrations/41"]);
    field("#orchestration-create-mode").val("active");
    ui.submitOrchestrationCreate();
    assert.equal(patches.at(-1).url, "/api/event-orchestrations/41/runtime");
    assert.equal(patches.at(-1).data.compatibility_mode, "hybrid");
    assert.equal(patches.at(-1).data.mode, "active");
}
const active = {id: 41, group_id: 1, mode: "active", compatibility_mode: "orchestration"};
assert.equal(ui.orchestrationForDisplay(active), active);

// Changing the list filter invalidates an outstanding detail or catalog response.
for (const waitingForCatalog of [false, true]) {
    let respond;
    let linkedId;
    ui.updateOrchestrationLocation = id => { linkedId = id; };
    changes.get(listPicker).call({value: "1"});
    linkedId = 10;
    ui.apiGet = (url, done) => { respond = done; };
    const item = {id: 10, group_id: 1};
    ui.openOrchestration(10);
    if (waitingForCatalog) { respond(item); }
    const lateResponse = respond;
    changes.get(listPicker).call({value: "2"});
    ui.apiGet = () => assert.fail("A stale detail must not request its catalog");
    lateResponse(waitingForCatalog ? {group: {id: 1}} : item);
    assert.equal(vm.runInContext("orchestrationCurrent", ui), null);
    assert.equal(vm.runInContext("orchestrationCatalogCache", ui), null);
    assert.equal(linkedId, null);
}

// Opening the newly created item supersedes a pending refresh of the list's catalog.
ui.renderOrchestrationTable = () => {};
ui.renderOrchestrationSummary = () => {};
const pending = [];
ui.apiGet = (url, done) => pending.push({url, done});
loadList();
ui.openOrchestration(10);
assert.equal(pending[0].url, "/api/event-orchestrations/catalog?group_id=2");
pending[0].done({group: {id: 2}});
assert.equal(vm.runInContext("orchestrationCatalogCache", ui), null);
assert.equal(pending.length, 2);

console.log("Orchestration group ID and group role identity regression passed");
