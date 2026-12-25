"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const source = fs.readFileSync("app/static/js/pages/incidents.js", "utf8");
const requests = [];
const rendered = [];
const errors = [];
const clearedRelations = [];
const elements = new Map();
function $(selector) {
    if (elements.has(selector)) { return elements.get(selector); }
    const values = {};
    const element = {};
    for (const method of ["on", "addClass", "removeClass", "toggleClass", "empty", "append"]) {
        element[method] = () => element;
    }
    element.val = value => value === undefined ? values.value : (values.value = value, element);
    element.text = value => value === undefined ? values.text : (values.text = value, element);
    element.prop = (key, value) => value === undefined ? values[key] : (values[key] = value, element);
    elements.set(selector, element);
    return element;
}
$.extend = Object.assign;
$.trim = value => value.trim();
const context = {
    $, document: {getElementById: () => ({focus() {}, scrollIntoView() {}})}, URL, URLSearchParams,
    AlertFilterState: {scope: () => "1:2"},
    window: {scrollTo() {}, matchMedia: () => ({matches: false}),
        location: {pathname: "/incidents/1", search: "", origin: "http://localhost"}},
    i18n: {t: key => key},
    RelatedChanges: {clear: kind => clearedRelations.push(kind)},
    apiGet: (url, ok, fail) => requests.push({url, ok, fail}),
    apiRequest: (method, url, payload, ok, fail) => requests.push({method, url, payload, ok, fail}),
    showApiError: xhr => errors.push(xhr),
    getApiErrorMessage: xhr => xhr.responseJSON.message,
    history: {pushState: () => {}, replaceState: () => {}},
    appUrlWithGlobalTeamScope: path => path,
};
vm.createContext(context);
vm.runInContext(source, context);
context.renderIncidentDetails = incident => rendered.push(incident.id);
context.selectIncidentTab = () => {};
context.loadIncidentDetailCollections = () => {};
const incident = id => ({id, permissions: {can_respond: true}});

// An older success cannot replace a newer Incident or refresh.
context.loadIncidentDetails(1);
context.window.location.pathname = "/incidents/2";
context.loadIncidentDetails(2);
assert.deepEqual(clearedRelations, ["incident", "incident"]);
requests[1].ok(incident(2));
requests[0].ok(incident(1));
assert.deepEqual(rendered, [2]);
context.loadIncidentDetails(2);
context.loadIncidentDetails(2);
requests[3].ok(incident(2));
requests[2].fail({responseJSON: {message: "stale failure"}});
assert.deepEqual(errors, []);

// Router and list callbacks must not launch duplicate detail loads.
const before = requests.length;
context.syncIncidentDetailsFromUrl();
assert.equal(requests.length, before);
context.window.location.pathname = "/incidents/3";
context.syncIncidentDetailsFromUrl();
context.syncIncidentDetailsFromUrl();
assert.equal(requests.length, before + 1);
const clearsBeforeClose = clearedRelations.length;
context.closeIncidentDetails({updateUrl: false});
assert.equal(clearedRelations.length, clearsBeforeClose + 1);
assert.equal(clearedRelations.at(-1), "incident");
context.window.location.pathname = "/incidents";
requests.at(-1).ok(incident(3));
assert.equal(vm.runInContext("currentIncident", context), null);

// Detail and list URLs preserve filters through navigation and reload.
context.window.location.search = "?search=cpu%20high&status=resolved&page=3&page_size=50";
assert.equal(context.buildIncidentDetailsUrl(7), "/incidents/7?search=cpu+high&status=resolved&page=3&page_size=50");
context.restoreIncidentListFilters();
assert.equal($("#incidents-search").val(), "cpu high");
assert.equal(vm.runInContext("incidentsCurrentPage", context), 3);

// Failed saves retain draft text and do not automatically load/overwrite it.
context.window.location.pathname = "/incidents/7";
context.loadIncidentDetails(7);
requests.at(-1).ok(incident(7));
$("#incident-root-cause").val("unsaved draft");
context.mutateIncident("PATCH", "", {row_version: 1, root_cause: "unsaved draft"});
const save = requests.at(-1);
const count = requests.length;
save.fail({status: 409, responseJSON: {message: "conflict"}});
assert.equal(requests.length, count);
assert.equal($("#incident-root-cause").val(), "unsaved draft");
assert.equal($("#incident-resolution-save").prop("disabled"), false);
assert.equal($("#incident-details-error").text(), "incidents.workspace.conflict");

// Only a new comment by this user on this incident can confirm a lost reply.
context.currentUser = {id: 1};
context.renderIncidentComments = () => {};
const workspace = vm.runInContext("currentIncident", context);
const drafts = vm.runInContext("incidentDrafts", context);
const key = context.incidentDraftKey(7);
const input = $("#incident-comment-input");
const own = {id: 11, incident_id: 7, author_id: 1, body: "Same text"};
function checkComment(items, expected) {
    const draft = {comment: own.body, unconfirmed: {body: own.body, afterId: 10}};
    drafts.set(key, draft);
    input.val(own.body);
    context.loadIncidentComments(workspace);
    requests.at(-1).ok(items);
    assert.equal(input.val(), expected);
    assert.equal(draft.comment || "", expected);
    assert.equal(draft.unconfirmed, undefined);
}
checkComment([{...own, id: 10}, {...own, author_id: 2}, {...own, id: 12, body: "Other"}], own.body);
checkComment([own], "");

// A read already in flight cannot be used to retry an ambiguous write.
const draft = {comment: own.body, posting: true};
drafts.set(key, draft);
context.loadIncidentComments(workspace);
delete draft.posting;
draft.unconfirmed = {body: own.body, afterId: 10};
requests.at(-1).ok([]);
assert.ok(draft.unconfirmed);
assert.equal($("#incident-comment-add").prop("disabled"), true);
console.log("Workspace navigation, conflict and comment recovery regressions passed");
