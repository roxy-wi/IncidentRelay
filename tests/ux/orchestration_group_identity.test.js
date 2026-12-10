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

console.log("Orchestration group ID and group role identity regression passed");
