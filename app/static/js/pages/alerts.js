let currentDetailsAlertId = null;
let alertDetailsRequest = 0;
let currentDetailsAlertCanRespond = false;
let currentDetailsAlertShelved = false;
let currentShelveAlertId = null;
let currentShelveBatch = null;
let currentShelveAlertCanRespond = false;
let currentShelveBulkMode = false;
let currentShelveSuccessCallback = null;
const ALERT_EVENTS_PAGE_SIZE = 50;
let currentDetailsActiveTab = "summary";
let pinnedExplainTraceId = null;
let explainLoadGeneration = 0;
let alertsCache = [];
let alertsAutoRefreshTimer = null;
let alertsHasLoaded = false;
let alertsLoadGeneration = 0;
let alertsLastCheck = null;
// The URL and chips describe the rows on screen. Only the input holds an unfinished expression.
let inboxSearch = new URLSearchParams();
let inboxSearchScope = null;
let pendingLabelSearch = null;
let alertsCurrentPage = 1;
let alertsPageSize = 25;
let alertsSortState = createTableSortState("activity", "desc");
let alertsServiceFilterApplying = false;
let selectedAlertGroupIds = new Set();
let manualIncidentTeams = [];
let manualIncidentPermissionsLoaded = false;
let manualIncidentPriorities = [];
let manualIncidentServices = [];
let alertsPagination = {
    page: 1,
    page_size: 25,
    total_items: 0,
    total_pages: 1,
    from: 0,
    to: 0,
    has_prev: false,
    has_next: false,
};
let alertsSummary = {
    firing: 0,
    acknowledged: 0,
    resolved: 0,
    silenced: 0,
    reminders: 0,
    total: 0,
};

const alertsSortColumns = {
    status: { type: "rank", defaultDirection: "asc" },
    id: { path: "id", type: "number", defaultDirection: "desc" },
    title: { path: "title", type: "text", defaultDirection: "asc" },
    severity: { type: "rank", defaultDirection: "desc" },
    priority: {
        value: function (alert) {
            return alertPriorityOrder(alert);
        },
        type: "number",
        defaultDirection: "asc",
    },
    team: {
        value: function (alert) { return alert.team_slug || ""; },
        type: "text",
        defaultDirection: "asc",
    },
    assignee: {
        value: function (alert) { return alert.assignee || ""; },
        type: "text",
        defaultDirection: "asc",
    },
    created: {
        value: function (alert) { return alertCreatedValue(alert); },
        type: "datetime",
        defaultDirection: "desc",
    },
    last_seen: { path: "last_seen_at", type: "datetime", defaultDirection: "desc" },
    reminders: { path: "reminder_count", type: "number", defaultDirection: "desc" },
    activity: {
        value: function (alert) { return alertActivityValue(alert); },
        type: "datetime",
        defaultDirection: "desc",
    },
};
function configureAlertShelveModal(isBulk, count) {
    $("#alert-shelve-title").text(
        isBulk
            ? i18n.t("alerts.bulk.shelve_title")
            : i18n.t("alert_details.shelve.title")
    );
    $("#alert-shelve-help").text(
        isBulk
            ? i18n.t("alerts.bulk.shelve_help", {count: count || 0})
            : i18n.t("alert_details.shelve.help")
    );
    $("#confirm-alert-shelve").text(
        isBulk
            ? i18n.t("alerts.bulk.shelve_confirm")
            : i18n.t("alert_details.actions.shelve")
    );
}

function resetAlertShelveContext() {
    currentShelveAlertId = null;
    currentShelveBatch = null;
    currentShelveAlertCanRespond = false;
    currentShelveBulkMode = false;
    currentShelveSuccessCallback = null;
    $("#alert-shelve-reason").val("");
    configureAlertShelveModal(false, 0);
}

function openAlertShelveModal(alertId, options) {
    const settings = $.extend({
        canRespond: true,
        onSuccess: null,
    }, options || {});
    const targetId = Number(alertId) || null;

    if (!targetId || !settings.canRespond) {
        return;
    }

    currentShelveAlertId = targetId;
    currentShelveBatch = null;
    currentShelveAlertCanRespond = true;
    currentShelveBulkMode = false;
    currentShelveSuccessCallback = (
        typeof settings.onSuccess === "function"
            ? settings.onSuccess
            : null
    );

    configureAlertShelveModal(false, 1);
    $("#alert-shelve-duration").val("3600");
    $("#alert-shelve-reason").val("");
    openAppModal("#alert-shelve-modal");
}

window.openAlertShelveModal = openAlertShelveModal;

function isAlertGroup(alert) {
    return alert && alert.type === "alert_group";
}

function alertGroupCountLabel(alert) {
    const total = Number(alert.alert_count || 0);
    const firing = Number(alert.firing_count || 0);
    const resolved = Number(alert.resolved_count || 0);
    const silenced = Number(alert.silenced_count || 0);

    if (!isAlertGroup(alert)) {
        return "";
    }

    const parts = [i18n.t("alerts.group_count.total", {count: total})];

    if (firing) {
        parts.push(i18n.t("alerts.group_count.firing", {count: firing}));
    }
    if (resolved) {
        parts.push(i18n.t("alerts.group_count.resolved", {count: resolved}));
    }
    if (silenced) {
        parts.push(i18n.t("alerts.group_count.silenced", {count: silenced}));
    }

    return parts.join(" / ");
}

function alertGroupTargetIdFromSelection() {
    const selected = alertsCache
        .filter(function (item) {
            return selectedAlertGroupIds.has(Number(item.id));
        })
        .sort(function (left, right) {
            const leftDate = new Date(left.first_seen_at || left.created_at || 0).getTime();
            const rightDate = new Date(right.first_seen_at || right.created_at || 0).getTime();

            if (leftDate !== rightDate) {
                return leftDate - rightDate;
            }

            return Number(left.id || 0) - Number(right.id || 0);
        });

    return selected.length ? Number(selected[0].id) : null;
}

function selectedAlertGroups() {
    return alertsCache.filter(function (item) {
        return selectedAlertGroupIds.has(Number(item.id));
    });
}

function alertGroupIsShelved(alert) {
    return Boolean(
        alert
        && (alert.shelved || (alert.shelve && alert.shelve.active))
    );
}

function selectedAlertGroupsForBulkAction(action) {
    return selectedAlertGroups().filter(function (alert) {
        const status = normalizeAlertValue(alert.status);

        if (!canSelectAlertGroup(alert)) {
            return false;
        }

        const shelved = alertGroupIsShelved(alert);

        if (action === "ack") {
            return status === "firing" && !shelved;
        }

        if (action === "resolve") {
            return status !== "resolved" && status !== "merged";
        }

        if (action === "shelve") {
            return status !== "resolved" && status !== "merged" && !shelved;
        }

        if (action === "unshelve") {
            return status !== "resolved" && status !== "merged" && shelved;
        }

        return false;
    });
}

function canSelectAlertGroup(alert) {
    return isAlertGroup(alert) && Number(alert.id) > 0 && canRespondObject(alert)
        && !alert.merged_into_id && normalizeAlertValue(alert.status) !== "merged";
}

function pruneAlertGroupSelectionToCurrentPage(alerts) {
    const selectableIds = new Set(alerts.filter(canSelectAlertGroup).map(row => Number(row.id)));

    selectedAlertGroupIds.forEach(function (id) {
        if (!selectableIds.has(Number(id))) {
            selectedAlertGroupIds.delete(id);
        }
    });
}

function updateAlertsPageSelectAllState() {
    const checkbox = $("#alerts-select-page");

    if (!checkbox.length) {
        return;
    }

    const ids = displayedAlertGroupIds();
    const selectedCount = ids.filter(function (id) {
        return selectedAlertGroupIds.has(Number(id));
    }).length;

    checkbox
        .prop("disabled", alertBulkBusy || !!pendingLabelSearch || !ids.length || $("#alerts-freshness").is("[data-unavailable]"))
        .prop("checked", ids.length > 0 && selectedCount === ids.length)
        .prop("indeterminate", selectedCount > 0 && selectedCount < ids.length)
        .attr(
            "title",
            ids.length > 0
                ? i18n.t("alerts.select_all.page")
                : i18n.t("alerts.select_all.none")
        );
}

let alertBulkBusy = false;
let alertSelectionVersion = 0;
let pendingAlertBatch = null;

function canMergeSelectedGroups(groups) {
    return groups.length >= 2 && groups.every(group => group.team_id === groups[0].team_id);
}

function renderAlertsBulkActions() {
    const bar = $("#alerts-bulk-actions");
    const groups = selectedAlertGroups();
    const count = groups.length;
    bar.prop("hidden", !count);
    bar.find("#alerts-bulk-selected-count").text(i18n.t("alerts.bulk.selected", {count}));
    bar.find("button").prop("disabled", alertBulkBusy || !!pendingLabelSearch);
    for (const action of ["ack", "shelve", "unshelve", "resolve"]) {
        const eligible = selectedAlertGroupsForBulkAction(action).length;
        const key = action === "ack" ? "acknowledge" : action;
        bar.find("#alerts-" + action + "-selected")
            .prop("hidden", !eligible)
            .text(i18n.t("alert_details.actions." + key) + " (" + eligible + ")");
    }
    const canMerge = canMergeSelectedGroups(groups);
    bar.find("#alerts-merge-selected")
        .prop("hidden", count < 2)
        .prop("disabled", alertBulkBusy || !!pendingLabelSearch || !canMerge)
        .attr("title", canMerge ? "" : i18n.t("alerts.bulk.same_team"));
    $("#alerts-table .alerts-group-select")
        .prop("disabled", alertBulkBusy || !!pendingLabelSearch || $("#alerts-freshness").is("[data-unavailable]"));
    updateAlertsPageSelectAllState();
}

function clearAlertGroupSelection() {
    $("#alerts-bulk-results").empty();
    selectedAlertGroupIds.clear();
    $("#alerts-table .alerts-group-select").prop("checked", false);
    renderAlertsBulkActions();
}
function initAlertsTableSorting() {
    bindSortableTableHeaders(
        "#alerts-table-view",
        alertsSortState,
        alertsSortColumns,
        function () {
            resetAlertsPagination();
            writeAlertsQueryParams();
            loadAlerts();
        }
    );
}

function normalizeAlertValue(value) {
    return String(value || "").toLowerCase();
}

function alertCreatedValue(alert) {
    return alert.first_seen_at || alert.created_at || null;
}

function alertActivityValue(alert) {
    return alert.last_seen_at || alert.updated_at || alert.created_at || alert.first_seen_at || null;
}

function getAlertIdFromPath(pathname) {
    const match = String(pathname || "").match(/^\/alerts\/(\d+)\/?$/);
    if (!match) {
        return null;
    }
    return Number(match[1]);
}

function buildAlertDetailsUrl(alertId) {
    const query = window.location.search || buildAlertsQueryString();

    return "/alerts/" + encodeURIComponent(alertId) + query;
}
function buildAlertListUrl() {
    const query = (
        normalizeAlertsQueryString(window.location.search || "") ||
        readStoredAlertsQueryString() ||
        buildAlertsQueryString()
    );

    return "/alerts" + query;
}

function isAlertBoolQueryParamEnabled(params, name) {
    return ["1", "true", "yes", "on"].indexOf(
        String(params.get(name) || "").toLowerCase()
    ) !== -1;
}
function normalizeAlertsQueryString(queryString) {
    queryString = String(queryString || "");

    if (!queryString) {
        return "";
    }

    return queryString.charAt(0) === "?"
        ? queryString
        : "?" + queryString;
}

function readStoredAlertsQueryString() {
    return normalizeAlertsQueryString(AlertFilterState.saved("alerts").toString());
}

function getAlertsQueryStringForApply() {
    return normalizeAlertsQueryString(AlertFilterState.resolve("alerts").toString());
}

function buildAlertsStateParams(options) {
    options = options || {};
    const params = new URLSearchParams();

    appendTableFilterParams(params, "status", getTableFilterValues("#status-filter"));
    appendTableFilterParams(params, "severity", getTableFilterValues("#severity-filter"));
    appendTableFilterParams(params, "priority", getTableFilterValues("#priority-filter"));
    appendTableFilterParams(params, "classification", getTableFilterValues("#alerts-classification-filter"));
    appendTableFilterParams(params, "service_id", getTableFilterValues("#alerts-service-filter"));

    inboxSearch.forEach((value, key) => params.append(key, value));

    const involvement = $("#alerts-involvement-filter").val();
    if (involvement) {
        params.set("involvement", involvement);
    }

    if ($("#shelved-only-filter").is(":checked")) {
        params.set("shelved", "1");
    }
    if ($("#incident-draft-filter").is(":checked")) {
        params.set("incident_draft", "1");
    }

    params.set("page", String(alertsCurrentPage || 1));
    params.set("page_size", String(alertsPageSize || 25));
    params.set("sort", alertsSortState.column || "activity");
    params.set("order", alertsSortState.direction || "desc");

    if (options.includeUrlTeam && typeof selectedTeamId === "function" && selectedTeamId()) {
        params.set("team", String(selectedTeamId()));
    }

    return params;
}


function buildAlertsQueryString() {
    const query = buildAlertsStateParams({includeUrlTeam: true}).toString();

    return query ? "?" + query : "";
}


function buildAlertsApiUrl(expression) {
    const params = buildAlertsStateParams();
    if (expression !== undefined) {
        params.set("search_mode", "labels");
        params.set("search", expression);
        params.set("page", "1");
    }

    if (typeof selectedTeamId === "function" && selectedTeamId()) {
        params.set("team_id", selectedTeamId());
    }

    const query = params.toString();

    return "/api/alert-groups" + (query ? "?" + query : "");
}


function writeAlertsQueryParams(confirmed = false) {
    if (!AlertFilterState.isActive("alerts")) return;
    const params = buildAlertsStateParams({includeUrlTeam: true});
    // A malformed shared link must not become a saved filter when another control changes.
    if (!confirmed && params.has("search_mode")) AlertFilterState.writeUrl("alerts", params);
    else AlertFilterState.remember("alerts", params);
}

function openAlertDetailsPage(alertId) {
    writeAlertsQueryParams();

    const url = buildAlertDetailsUrl(alertId);

    history.pushState(
        {
            path: url,
            alert_id: alertId,
            alerts_state: true
        },
        "",
        url
    );

    showAlertDetails(alertId);
}

function syncAlertDetailsFromUrl() {
    const params = new URLSearchParams(window.location.search);
    const traceId = params.get("trace_id") || params.get("explain_trace_id");
    if (traceId) {
        openAlertDetailsForTrace(traceId);
        return;
    }
    const alertId = getAlertIdFromPath(window.location.pathname);
    if (!alertId) {
        if (alertDetailsModal().hasClass("is-open")) {
            closeAlertDetailsModal({ updateUrl: false });
        }
        return;
    }
    const childMatch = /^#alert-(\d+)$/.exec(window.location.hash);
    const childId = childMatch ? Number(childMatch[1]) : null;
    if (currentDetailsAlertId === alertId && alertDetailsModal().hasClass("is-open")) {
        if (childId) focusAlertChildOccurrence(childId);
        return;
    }
    showAlertDetails(alertId, childId);
}

function alertDuration(alert) {
    const startedRaw = alertCreatedValue(alert);
    if (!startedRaw) {
        return "-";
    }

    const started = new Date(startedRaw);
    if (Number.isNaN(started.getTime())) {
        return "-";
    }

    let seconds = Math.max(0, Math.floor((Date.now() - started.getTime()) / 1000));
    const days = Math.floor(seconds / 86400);
    seconds -= days * 86400;
    const hours = Math.floor(seconds / 3600);
    seconds -= hours * 3600;
    const minutes = Math.floor(seconds / 60);

    if (days > 0) {
        return days + "d " + hours + "h";
    }
    if (hours > 0) {
        return hours + "h " + minutes + "m";
    }
    return Math.max(minutes, 1) + "m";
}

function severityLabel(severity) {
    const value = normalizeAlertValue(severity);
    const labels = {
        critical: "alerts.severity.critical",
        high: "alerts.severity.high",
        warning: "alerts.severity.warning",
        medium: "alerts.severity.medium",
        low: "alerts.severity.low",
        info: "alerts.severity.info",
    };

    return labels[value] ? i18n.t(labels[value]) : (severity || "-");
}
function alertPrioritySlug(alert) {
    if (!alert) {
        return "p3";
    }

    if (alert.priority && alert.priority.slug) {
        return normalizeAlertValue(alert.priority.slug);
    }

    const slug = typeof alert.priority === "string" ? alert.priority : null;
    return normalizeAlertValue(alert.priority_slug || slug || "p3");
}


function alertPriorityLabel(alert) {
    const slug = alertPrioritySlug(alert);
    const priority = alert && (alert.priority_details || alert.priority);

    if (priority && priority.name) {
        return slug.toUpperCase() + " " + priority.name;
    }

    const labels = {
        p1: "alerts.priority.p1",
        p2: "alerts.priority.p2",
        p3: "alerts.priority.p3",
        p4: "alerts.priority.p4",
        p5: "alerts.priority.p5",
    };

    return labels[slug] ? i18n.t(labels[slug]) : slug.toUpperCase();
}


function alertPriorityShortLabel(alert) {
    return alertPrioritySlug(alert).toUpperCase();
}


function alertPriorityOrder(alert) {
    if (alert && alert.priority && alert.priority.level) {
        return Number(alert.priority.level) || 3;
    }

    if (alert && alert.priority_order) {
        return Number(alert.priority_order) || 3;
    }

    const slug = alertPrioritySlug(alert);
    const match = slug.match(/^p([1-5])$/);

    return match ? Number(match[1]) : 3;
}


function priorityBadgeClass(alert) {
    const slug = alertPrioritySlug(alert);

    if (slug === "p1") {
        return "ui-pill-critical";
    }
    if (slug === "p2") {
        return "ui-pill-high";
    }
    if (slug === "p3") {
        return "ui-pill-medium";
    }
    if (slug === "p4") {
        return "ui-pill-low";
    }
    if (slug === "p5") {
        return "ui-pill-info";
    }

    return "ui-pill-muted";
}


function priorityFilterLabel(priority) {
    const slug = normalizeAlertValue(priority);
    const labels = {
        p1: "alerts.priority.p1",
        p2: "alerts.priority.p2",
        p3: "alerts.priority.p3",
        p4: "alerts.priority.p4",
        p5: "alerts.priority.p5",
    };

    return labels[slug] ? i18n.t(labels[slug]) : (priority || "-");
}


function statusLabel(status) {
    const value = normalizeAlertValue(status);
    const labels = {
        firing: "alerts.status.firing",
        acknowledged: "alerts.status.acknowledged",
        resolved: "alerts.status.resolved",
        silenced: "alerts.status.silenced",
    };

    return labels[value] ? i18n.t(labels[value]) : (status || "-");
}

function severityBadgeClass(severity) {
    const value = normalizeAlertValue(severity);
    if (value === "critical") {
        return "ui-pill-critical";
    }
    if (value === "high") {
        return "ui-pill-high";
    }
    if (value === "warning" || value === "medium") {
        return "ui-pill-medium";
    }
    if (value === "low") {
        return "ui-pill-low";
    }
    if (value === "info") {
        return "ui-pill-info";
    }
    return "ui-pill-muted";
}

function statusBadgeClass(status) {
    const value = normalizeAlertValue(status);
    if (value === "firing") {
        return "ui-pill-firing";
    }
    if (value === "acknowledged") {
        return "ui-pill-acknowledged";
    }
    if (value === "resolved") {
        return "ui-pill-resolved";
    }
    if (value === "silenced") {
        return "ui-pill-silenced";
    }
    return "ui-pill-muted";
}

function makeAlertBadge(text, cssClass) {
    return makeUiPill(text, cssClass);
}

function alertCorrelationSummary(alert) {
    return alert && alert.correlation_summary
        ? alert.correlation_summary
        : {
            total: 0,
            root_candidates: 0,
            downstream_impacts: 0,
            best_score: 0,
            roles: [],
            has_correlation: false
        };
}


function renderAlertCorrelationBadges(alert) {
    const summary = alertCorrelationSummary(alert);
    const wrapper = $("<div>").addClass("alert-correlation-badges");

    if (!summary.has_correlation) {
        return wrapper;
    }

    if (Number(summary.root_candidates || 0) > 0) {
        wrapper.append(
            makeAlertBadge(
                i18n.t("alert_details.correlation.symptom"),
                "ui-pill-medium"
            ).attr(
                "title",
                i18n.t("alert_details.correlation.symptom_help")
            )
        );
    }

    if (Number(summary.downstream_impacts || 0) > 0) {
        wrapper.append(
            makeAlertBadge(
                i18n.t("alert_details.correlation.root_cause"),
                "ui-pill-critical"
            ).attr(
                "title",
                i18n.t("alert_details.correlation.root_cause_help")
            )
        );
    }

    wrapper.append(
        makeAlertBadge(
            i18n.t("alert_details.correlation.correlated", {count: Number(summary.total || 0)}),
            "ui-pill-info"
        ).attr(
            "title",
            i18n.t("alert_details.correlation.best_score", {score: Number(summary.best_score || 0)})
        )
    );

    return wrapper;
}


function alertBusinessImpactSummary(alert) {
    return alert && alert.business_impact_summary
        ? alert.business_impact_summary
        : {
            has_business_impact: false,
            total: 0,
            highest_status: null,
            highest_score: 0,
            services: []
        };
}


function businessImpactBadgeLabel(status) {
    const labels = {
        unknown: i18n.t("alert_details.business.unknown"),
        operational: i18n.t("alert_details.business.operational"),
        degraded: i18n.t("alert_details.business.degraded"),
        partial_outage: i18n.t("alert_details.business.partial_outage"),
        major_outage: i18n.t("alert_details.business.major_outage"),
        maintenance: i18n.t("alert_details.business.maintenance")
    };

    return labels[status] || status || i18n.t("alert_details.business.impact");
}


function businessImpactBadgeClass(status) {
    const value = normalizeAlertValue(status);

    if (value === "major_outage") {
        return "ui-pill-critical";
    }

    if (value === "partial_outage") {
        return "ui-pill-high";
    }

    if (value === "degraded" || value === "maintenance") {
        return "ui-pill-medium";
    }

    return "ui-pill-info";
}


function renderAlertBusinessImpactBadges(alert) {
    const summary = alertBusinessImpactSummary(alert);
    const wrapper = $("<div>").addClass("alert-correlation-badges alert-business-impact-badges");

    if (!summary.has_business_impact) {
        return wrapper;
    }

    const services = asArray(summary.services);
    const first = services.length ? services[0] : null;
    const title = services.map(function (item) {
        return (item.public_name || item.business_service_name || item.business_service_slug || "-")
            + " / "
            + businessImpactBadgeLabel(item.impact_status)
            + i18n.t("alert_details.business.score_separator")
            + Number(item.impact_score || 0);
    }).join("\n");

    wrapper.append(
        makeAlertBadge(
            first
                ? i18n.t("alert_details.business.badge", {name: first.public_name || first.business_service_name || first.business_service_slug})
                : i18n.t("alert_details.business.impact"),
            businessImpactBadgeClass(summary.highest_status)
        ).attr("title", title || i18n.t("alert_details.business.impact"))
    );

    if (Number(summary.total || 0) > 1) {
        wrapper.append(
            makeAlertBadge(i18n.t("alert_details.business.impacted", {count: Number(summary.total || 0)}), "ui-pill-info")
                .attr("title", title || i18n.t("alert_details.business.impact"))
        );
    }

    return wrapper;
}

function showInboxFreshness(available) {
    const label = $("#alerts-freshness");
    const time = alertsLastCheck ? i18n.t("alerts.checked", {time: alertsLastCheck.time}) : "";
    label.text([time, available ? "" : i18n.t("alerts.refresh_failed")].filter(Boolean).join(" · "));
    label.attr("data-unavailable", available ? null : "");
    $("#alerts-menu-freshness").text(available ? time : "");
}

function clearInboxSnapshot() {
    inboxOrder.reset();
    dismissPendingAlertBatch();
    ++alertSelectionVersion;
    $("#alerts-bulk-results").empty();
    alertsLastCheck = null;
    alertsCache = [];
    alertsSummary = null;
    selectedAlertGroupIds.clear();
    $("#alerts-table").empty();
    // The shared renderer only builds controls when the container is absent.
    $("#alerts-pagination").remove();
    $("#alerts-inbox-counter [data-alerts-counter]").text("—");
    renderInboxStatuses(null);
    $("#alerts-freshness").empty().removeAttr("data-unavailable");
    $("#alerts-menu-freshness").empty();
    renderAlertsBulkActions();
}

function discardAlertDrawer() {
    if (currentShelveAlertId && !currentShelveBatch) {
        closeAppModal("#alert-shelve-modal");
    }
    const modal = alertDetailsModal();
    closeAlertDetailsModal({updateUrl: false});
    resetAlertDrawerContent(modal);
    modal.find("#alert-details-title, #alert-details-subtitle, #alert-details-action-bar strong, " +
        "#alert-explain-summary, #alert-explain-steps").empty();
    if (getAlertIdFromPath(location.pathname)) {
        const path = buildAlertListUrl();
        history.replaceState({path, alerts_state: true}, "", path);
    }
}

function invalidateAlertsAccess() {
    ++alertsLoadGeneration;
    inboxSearchScope = null;
    setInboxTextSearch("");
    clearInboxSnapshot();
    renderActiveAlertFilters();
    OpenP1.reset();
    discardAlertDrawer();
}

function loadAlerts(options = {}) {
    if (!AlertFilterState.isActive("alerts")) return;
    const expression = options?.labelExpression;
    // A background refresh must not supersede an explicit submission.
    if (pendingLabelSearch && expression === undefined && pendingLabelSearch.selection === inboxSelection()) return;
    applyAlertsQueryParams();
    initAlertsTableSorting();

    const generation = ++alertsLoadGeneration;
    const selection = inboxSelection();
    labelSuggestions.checkScope();
    pendingLabelSearch = expression === undefined ? null : {selection};
    if (pendingLabelSearch) {
        dismissPendingAlertBatch();
        renderAlertsBulkActions();
    }
    if (alertsLastCheck && alertsLastCheck.selection !== selection) clearInboxSnapshot();
    if (!alertsLastCheck) {
        renderInboxStatuses(null);
        renderActiveAlertFilters();
    }
    function isCurrent() {
        return generation === alertsLoadGeneration && AlertFilterState.isActive("alerts")
            && selection === inboxSelection();
    }
    let delayedIndicator = null;

    if (window.AppLoading) {
        if (!alertsHasLoaded) {
            AppLoading.showTableSkeleton("#alerts-table", {columns: 8, rows: 7});
        } else {
            AppLoading.clear("#alerts-loading-indicator");
            delayedIndicator = AppLoading.delayed(function () {
                if (isCurrent()) {
                    AppLoading.showInline(
                        "#alerts-loading-indicator",
                        i18n.t("common.updating")
                    );
                }
            });
        }
    }

    function finishAlertsLoading() {
        if (!isCurrent() || !window.AppLoading) {
            return;
        }

        AppLoading.clearTableBusy("#alerts-table");

        if (delayedIndicator) {
            delayedIndicator.finish(function () {
                AppLoading.clear("#alerts-loading-indicator");
            });
        } else {
            AppLoading.clear("#alerts-loading-indicator");
        }
    }

    function inboxFailed(xhr) {
        finishAlertsLoading();
        pendingLabelSearch = null;
        if ((expression !== undefined || inboxSearch.has("search_mode")) && showLabelError(xhr, expression)) {
            if (!alertsLastCheck) clearInboxSnapshot();
            renderAlertsBulkActions();
            return;
        }
        if (xhr.status === 401 || xhr.status === 403) {
            invalidateAlertsAccess();
        } else if (!alertsLastCheck) {
            clearInboxSnapshot();
        } else {
            // Same authorized query: keep the readable rows but require a new
            // selection from a successful response before sending bulk writes.
            dismissPendingAlertBatch();
            ++alertSelectionVersion;
            selectedAlertGroupIds.clear();
            renderAlertsBulkActions();
            $("#alerts-select-page, #alerts-table input[data-alert-group-id]")
                .prop("checked", false).prop("disabled", true);
        }
        showInboxFreshness(false);
        showApiError(xhr);
    }

    loadAlertServiceFilter(function (error) {
        if (!isCurrent()) {
            return;
        }

        if (error) {
            if (error.status === 401 || error.status === 403) OpenP1.reset();
            else OpenP1.refresh();
            inboxFailed(error);
            return;
        }

        const url = buildAlertsApiUrl(expression);
        const signal = OpenP1.refresh(url);
        apiGet(url, function (response) {
            if (!isCurrent()) {
                return;
            }

            if (!response || !Array.isArray(response.items) || !response.pagination
                || !Number.isSafeInteger(response.summary?.total) || response.summary.total < 0
                || response.summary.total !== response.pagination.total_items) {
                const error = {status: 502, responseJSON: {message: i18n.t("alerts.refresh_failed")}};
                signal?.error(error);
                inboxFailed(error);
                return;
            }
            signal?.success(response);
            pendingLabelSearch = null;
            if (expression !== undefined) {
                inboxSearch = new URLSearchParams({search: expression, search_mode: "labels"});
                if ($("#alerts-search").val().trim() === expression) restoreInboxSearch();
                if (alertsLastCheck) clearInboxSnapshot();
            }
            // A group resolved while selected should not become an accidental merge target.
            const previousDrawer = alertsCache.find(row => row.id === currentDetailsAlertId);
            const openSelection = new Set(selectedAlertGroups()
                .filter(row => row.status !== "resolved").map(row => Number(row.id)));
            alertsCache = alertsResponseItems(response);
            for (const row of alertsCache) {
                if (row.status === "resolved" && openSelection.has(Number(row.id))) {
                    selectedAlertGroupIds.delete(Number(row.id));
                }
            }
            const drawer = alertsCache.find(row => row.id === currentDetailsAlertId);
            if (drawer && (drawer.status === "merged" || drawer.merged_into_id
                || (!canRespondObject(drawer) && (currentDetailsAlertCanRespond
                    || (previousDrawer && canRespondObject(previousDrawer)))))) {
                discardAlertDrawer();
                $("#alerts-bulk-results").text(i18n.t("alerts.bulk.ineligible"));
            } else {
                syncOpenAlertPriority(alertsCache);
            }
            alertsPagination = alertsResponsePagination(response);
            alertsSummary = alertsResponseSummary(response);

            alertsCurrentPage = alertsPagination.page || alertsCurrentPage || 1;
            alertsPageSize = alertsPagination.page_size || alertsPageSize || 25;
            alertsHasLoaded = true;

            finishAlertsLoading();
            writeAlertsQueryParams(true);
            alertsLastCheck = {
                selection: inboxSelection(),
                time: new Date().toLocaleTimeString(i18n.locale, {hour: "2-digit", minute: "2-digit"})
            };
            showInboxFreshness(true);
            renderAlertsPage();
            checkPendingAlertBatch();
            updateSortableTableHeaders("#alerts-table-view", alertsSortState);
        }, function (xhr) {
            if (!isCurrent()) {
                return;
            }

            signal?.error(xhr);
            inboxFailed(xhr);
        });
    });
}

function renderInboxStatuses(summary) {
    const statuses = getTableFilterValues("#status-filter");
    $("#alerts-alerts-summary button").each(function () {
        const status = this.dataset.inboxStatus;
        const selected = status ? statuses.includes(status) : !statuses.length;
        this.setAttribute("aria-pressed", String(selected));
        // A filtered summary has no counts for excluded statuses, including All.
        const count = !statuses.length || selected ? summary?.[status || "total"] : null;
        $(this).find("[data-summary-value]").text(count ?? "");
    });
    $("#alerts-reminders [data-summary-value]").text(summary?.reminders ?? "");
    $("#alerts-mine").attr("aria-pressed", String($("#alerts-involvement-filter").val() === "assigned"));
}

function renderAlertsPage() {
    const restore = inboxOrder.anchor();
    renderInboxStatuses(alertsSummary);

    renderActiveAlertFilters();
    renderAlertsTable(alertsCache);
    renderAlertsPagination(alertsPagination);

    // Pagination renderer may recreate elements using
    // the same "alerts" prefix, so update the counter last.
    renderAlertsInboxCounter(alertsPagination);

    renderAlertsBulkActions();
    renderManualIncidentCreateButton();
    restore?.();
}

function renderAlertsPagination(pagination) {
    pagination = pagination || {};

    renderTablePaginationControls({
        id: "alerts-pagination",
        prefix: "alerts",
        tableSelector: "#alerts-table-view",
        pagination: pagination,
        pageSize: alertsPageSize,
        rowsLabel: i18n.t("alerts.table.rows_per_page"),
        pageSizeOptions: [10, 25, 50, 100],
        alwaysVisible: true,
    });
}

function resetAlertsPagination() {
    alertsCurrentPage = 1;
}

function renderActiveAlertFilters() {
    const chips = [];
    const search = inboxSearch.get("search");
    const statuses = getTableFilterValues("#status-filter");
    const severities = getTableFilterValues("#severity-filter");
    const priorities = getTableFilterValues("#priority-filter");
    const classifications = getTableFilterValues("#alerts-classification-filter");
    const serviceIds = getTableFilterValues("#alerts-service-filter");
    const involvement = $("#alerts-involvement-filter").val();
    const shelvedOnly = $("#shelved-only-filter").is(":checked");

    if (search) {
        const label = inboxSearch.has("search_mode") ? i18n.t("alerts.search.labels") : i18n.t("alerts.filters.search");
        chips.push({label, value: search});
    }

    if (statuses.length) {
        chips.push({
            label: i18n.t("alerts.filters.status"),
            value: statuses
                .map(function (status) {
                    return statusLabel(status);
                })
                .join(", ")
        });
    }

    if (severities.length) {
        chips.push({
            label: i18n.t("alerts.filters.severity"),
            value: severities
                .map(function (severity) {
                    return severityLabel(severity);
                })
                .join(", ")
        });
    }

    if (priorities.length) {
        chips.push({
            label: i18n.t("alerts.filters.priority"),
            value: priorities
                .map(function (priority) {
                    return priorityFilterLabel(priority);
                })
                .join(", ")
        });
    }

    if (classifications.length) {
        chips.push({
            label: i18n.t("alert_details.review.title"),
            value: classifications.map(value => i18n.t("alert_details.review." + value)).join(", ")
        });
    }
    if (serviceIds.length) {
        chips.push({
            label: i18n.t("alerts.filters.service"),
            value: serviceIds
                .map(function (serviceId) {
                    return tableSelectOptionLabel("#alerts-service-filter", serviceId);
                })
                .join(", ")
        });
    }
    if (involvement) {
        chips.push({
            label: i18n.t("alerts.filters.involvement"),
            value: tableSelectOptionLabel("#alerts-involvement-filter", involvement)
        });
    }

    if (shelvedOnly) {
        chips.push({
            label: i18n.t("alerts.filters.status"),
            value: i18n.t("alerts.status.shelved")
        });
    }
    if ($("#incident-draft-filter").is(":checked")) {
        chips.push({label: i18n.t("alerts.filters.status"), value: i18n.t("alert_details.draft.title")});
    }

    renderTableFilterChips("#alerts-active-filters", chips);
    $(".inbox-chips").prop("hidden", !chips.length);
    $("#alerts-filter-count").text(chips.length || "");
}
function focusInboxLink(alertId) {
    const link = alertId && document.querySelector(
        '#alerts-table .alerts-id-link[data-alert-id="' + Number(alertId) + '"]'
    );
    (link || document.getElementById("page-title")).focus({preventScroll: true});
}

const inboxOrder = createAlertInboxOrder(document.getElementById("alerts-table"), () => {
    // alertsCache always contains the newest accepted response, including
    // values received while the user was interacting with the previous order.
    if (!AlertFilterState.isActive("alerts") || !alertsLastCheck) return;
    if (alertsLastCheck.selection !== inboxSelection()) return;
    const restore = inboxOrder.anchor();
    renderAlertsTable(alertsCache);
    restore?.();
}, inboxSelectionKey);

function inboxSelectionKey(target) {
    // Read the model because the browser tentatively toggles checkboxes
    // before dispatching click. The order of eligible IDs is immaterial.
    if (target.matches(".alerts-group-select")) {
        const id = Number(target.dataset.alertGroupId);
        const group = alertsCache.find(row => row.id === id);
        return [id, selectedAlertGroupIds.has(id), group?.status === "resolved"].join("|");
    }
    if (target.id === "alerts-select-page") {
        return displayedAlertGroupIds().map(id => [id, selectedAlertGroupIds.has(id)]).sort().join("|");
    }
    if (target.closest("#alerts-bulk-actions")) {
        const action = target.dataset.bulkAction;
        const groups = action ? selectedAlertGroupsForBulkAction(action) : selectedAlertGroups();
        return groups.map(row => row.id).sort().join("|");
    }
    return null;
}

function inboxSelection() {
    return [AlertFilterState.scope(), selectedTeamId(), getAlertsQueryStringForApply()].join("|");
}

function inboxRowKey(alert) {
    return (isAlertGroup(alert) ? "group:" : "alert:") + alert.id;
}

function renderAlertsTable(alerts) {
    const table = document.getElementById("alerts-table");
    const rows = new Map(Array.from(table.querySelectorAll(".alerts-row"),
        row => [row.dataset.alertKey, row]));
    const displayedKeys = Array.from(rows.keys());
    const next = new Map(alerts.map(alert => [inboxRowKey(alert), alert]));
    const hold = (rows.size > 0 || !!table.querySelector(".inbox-gap")) && inboxOrder.busy();
    const focused = table.contains(document.activeElement) ? document.activeElement : null;
    const expandable = getComputedStyle(document.documentElement)
        .getPropertyValue("--ir-alert-title-layout").trim() === "expandable";

    pruneAlertGroupSelectionToCurrentPage(alerts);
    if (!hold) $(table).children(".inbox-gap, .ui-skeleton-row, .inbox-empty").remove();
    // Drop ineligible targets immediately. A spacer retains geometry without
    // keeping their text, links or checkboxes available during a gesture.
    for (const [key, row] of rows) {
        if (next.has(key)) continue;
        const details = $(row).next(".alert-row-details");
        if (hold) {
            const height = row.getBoundingClientRect().height + (details[0]?.getBoundingClientRect().height || 0);
            $(row).before($("<tr>").addClass("inbox-gap").attr("aria-hidden", "true").height(height)
                .append($("<td>").attr("colspan", 8)));
        }
        details.remove();
        $(row).remove();
    }

    let cursor = table.firstElementChild;
    for (const [key, alert] of next) {
        const row = rows.get(key);
        if (hold && !row) continue;
        const node = renderAlertPageRow(alert, row, expandable);
        if (hold) continue;
        // Move only out-of-order nodes. Never detach an active control to refresh a value.
        if (node !== cursor) table.insertBefore(node, cursor);
        cursor = node.nextElementSibling;
    }

    if (!hold && !alerts.length) {
        $(table).append($("<tr>").addClass("inbox-empty").append(
            $("<td>").attr("colspan", 8).addClass("empty-table-cell").text(i18n.t("alerts.table.empty"))
        ));
    }
    const outstanding = hold && (table.querySelector(".inbox-gap") ||
        alerts.some((alert, index) => displayedKeys[index] !== inboxRowKey(alert)));
    inboxOrder.showPending(Boolean(outstanding));
    if (focused && document.activeElement !== focused) {
        if (focused.isConnected && !focused.disabled) focused.focus({preventScroll: true});
        else focusInboxLink(null);
    }
    updateAlertsPageSelectAllState();
    inboxOrder.settle();
}

function alertHandlingPill(alert) {
    const icons = {
        firing: "fa-tower-broadcast",
        acknowledged: "fa-check-double",
        resolved: "fa-circle-check",
        silenced: "fa-bell-slash",
    };
    const icon = icons[normalizeAlertValue(alert.status)] || "fa-circle-info";
    return makeAlertBadge(statusLabel(alert.status), statusBadgeClass(alert.status))
        .addClass("ir-handling")
        .prepend($("<i>").addClass("fa-solid " + icon).attr("aria-hidden", "true"));
}

function alertShelvedPill() {
    return makeAlertBadge(i18n.t("alerts.status.shelved"), "ui-pill-shelved")
        .addClass("ir-handling")
        .prepend($("<i>").addClass("fa-solid fa-clock").attr("aria-hidden", "true"));
}

function renderInboxDetailsRow(alert) {
    const extra = $("<div>").addClass("inbox-row-extra");
    if (alert.message) extra.append($("<p>").addClass("alert-row-message").text(alert.message));
    extra.append(
        $("<div>").text(buildAlertSubtitle(alert)),
        isAlertGroup(alert) ? $("<div>").text(alertGroupCountLabel(alert)) : null,
        $("<div>").text(alert.team_name || alert.team_slug || "-"),
        $("<div>").text(alert.route_name || i18n.t("alerts.table.no_route")),
        $("<div>").text(i18n.t("alerts.table.service", {name: alertServiceLabel(alert)})),
        $("<div>").text(i18n.t("alerts.table.created") + " · " + formatDateTimeMinutes(alertCreatedValue(alert))),
        $("<div>").text(i18n.t("alerts.table.age", {value: alertDuration(alert)})),
        $("<div>").text(i18n.t("alerts.table.last_seen") + " · " + formatDateTimeMinutes(alert.last_seen_at)),
        renderEscalationCell(alert)
    );
    return $("<tr>").addClass("alert-row-details").append($("<td>").attr("colspan", 8).append(extra));
}

function createAlertPageRow(alert, expandable) {
    const key = inboxRowKey(alert);
    const row = $("<tr>").attr("data-alert-key", key);
    const id = Number(alert.id);
    const link = $("<a>").addClass("alerts-id-link").attr("data-alert-id", id)
        .attr("title", i18n.t("alerts.table.view_details")).text("#" + id)
        .on("click", function (event) {
            if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            openAlertDetailsPage(id);
        });
    const title = $("<td>").addClass("alert-title-cell");
    const toggle = $("<button>").addClass("alert-row-toggle").attr({
        type: "button", "data-alert-key": key, "aria-expanded": "false"
    }).append($("<i>").addClass("fa-solid fa-chevron-down").attr("aria-hidden", "true"))
        .on("click", function () {
            const current = alertsCache.find(item => inboxRowKey(item) === key);
            if (!current) return;
            const open = this.getAttribute("aria-expanded") === "true";
            this.setAttribute("aria-expanded", String(!open));
            if (open) row.next(".alert-row-details").remove();
            else row.after(renderInboxDetailsRow(current));
            inboxOrder.settle();
        });
    const name = $("<span>").addClass("inbox-title");
    if (expandable) toggle.addClass("inbox-title-toggle").prepend(name);
    else title.append(name);
    title.append(toggle);
    return row.append(
        $("<td>").addClass("inbox-id").append($("<span>").addClass("alerts-id-content").append(link)),
        $("<td>").addClass("inbox-priority"), title
    )[0];
}

function renderAlertPageRow(alert, existing, expandable) {
    const row = $(existing || createAlertPageRow(alert, expandable));
    row.attr("class", "alerts-row alerts-row-" + normalizeAlertValue(alert.status));
    const idContent = row.find(".alerts-id-content");
    idContent.find("a").attr("href", buildAlertDetailsUrl(alert.id));
    let checkbox = idContent.find("input");
    if (!canSelectAlertGroup(alert)) {
        checkbox.remove();
    } else {
        if (!checkbox.length) {
            checkbox = $("<input>").attr("type", "checkbox").addClass("alerts-group-select")
                .attr("aria-label", i18n.t("alerts.inbox.select", {id: alert.id}))
                .attr("data-alert-group-id", alert.id)
                .on("click", event => event.stopPropagation())
                .on("change", function () {
                    const id = Number(this.dataset.alertGroupId);
                    if (this.checked) selectedAlertGroupIds.add(id);
                    else selectedAlertGroupIds.delete(id);
                    renderAlertsBulkActions();
                });
            idContent.prepend(checkbox);
        }
        checkbox.prop("checked", selectedAlertGroupIds.has(Number(alert.id)))
            .prop("disabled", alertBulkBusy || $("#alerts-freshness").is("[data-unavailable]"));
    }
    row.find(".inbox-priority").empty().append(
        makeAlertBadge(alertPriorityShortLabel(alert), priorityBadgeClass(alert))
            .addClass("ir-priority").attr("data-priority", alertPrioritySlug(alert))
            .attr("title", alertPriorityLabel(alert))
    );
    const title = row.find(".alert-title-cell");
    const label = i18n.t("alerts.inbox.expand", {id: alert.id});
    const name = title.find(".inbox-title");
    if (name.text() !== (alert.title || "-")) name.text(alert.title || "-");
    const toggle = title.find(".alert-row-toggle").attr("title", label)
        .attr("aria-label", expandable ? name.text() + " · " + label : label);
    if (toggle.attr("aria-expanded") === "true") {
        const details = row.next(".alert-row-details");
        const updated = renderInboxDetailsRow(alert);
        if (!updated[0].isEqualNode(details[0])) details.empty().append(updated.children());
    }
    title.children().not(".inbox-title, .alert-row-toggle").remove();
    title.append(
        alert.classification ? alertClassificationBadge(alert.classification,
            i18n.t("alert_details.review." + alert.classification)) : null,
        alert.review_required ? uiStatusBadge(i18n.t("alert_details.review.review_required"), "warning") : null,
        alert.has_incident_draft ? uiStatusBadge(i18n.t("alert_details.draft.title"), "warning") : null,
        renderAlertCorrelationBadges(alert),
        renderAlertBusinessImpactBadges(alert)
    );
    const status = window.AppMaintenanceBadges.statusCell(
        [
            alertHandlingPill(alert),
            ...(alertGroupIsShelved(alert) ? [alertShelvedPill()] : []),
        ],
        alert
    ).addClass("inbox-state");
    const service = alertServiceLabel(alert);
    const team = alert.team_name || alert.team_slug || "-";
    const assignee = alert.assignee || i18n.t("incidents.labels.unassigned");
    const activity = parseDisplayDate(alertActivityValue(alert));
    const updated = activity && formatDate(activity) === formatDate(new Date())
        ? formatBrowserDate(activity, "timeMinutes", {hourCycle: "h23"})
        : formatShortDate(activity);

    title.nextAll().remove();
    row.append(
        $("<td>").addClass("inbox-severity").append(
            makeAlertBadge(severityLabel(alert.severity), severityBadgeClass(alert.severity)).addClass("ir-severity")
        ),
        status,
        $("<td>").addClass("inbox-service").append(
            $("<div>").attr("title", service).text(service),
            $("<div>").addClass("alerts-team").attr("title", team).text(team)
        ),
        $("<td>").addClass("inbox-assignee").attr("title", assignee)
            .append(UserAppearance.label(alert.assignee_details, assignee)),
        $("<td>").addClass("inbox-time ir-time").append(
            $("<time>").attr("title", formatDateTimeMinutes(activity)).text(updated)
        )
    );
    return row[0];
}

function buildAlertSubtitle(alert) {
    const parts = [];

    if (isAlertGroup(alert)) {
        parts.push(i18n.t("alerts.table.group"));
    }
    if (alert.source) {
        parts.push(alert.source);
    }
    if (alert.group_key) {
        parts.push(alert.group_key);
    }

    return parts.length ? parts.join(" · ") : i18n.t("alerts.table.routed_alert");
}

function alertServiceLabel(alert) {
    if (!alert.service_id) {
        return i18n.t("alerts.table.no_service");
    }

    return (
        alert.service_name
        || alert.service_slug
        || i18n.t("alerts.table.service_number", {id: alert.service_id})
    );
}


function alertServiceDetailsLabel(alert) {
    if (!alert.service_id) {
        return "-";
    }

    const parts = [];

    parts.push(alertServiceLabel(alert));

    if (alert.service_criticality) {
        parts.push(alert.service_criticality);
    }

    if (alert.service_status) {
        parts.push(alert.service_status);
    }

    return parts.join(" / ");
}
// function renderReminderCount(alert) {
//     const count = alert.reminder_count || 0;
//     return $("<span>")
//         .addClass("counter-badge")
//         .toggleClass("is-active", count > 0)
//         .text(count);
// }
function renderEscalationModeBadge(alert) {
    const isPolicy = !!alert.escalation_policy_name;
    const label = isPolicy ? i18n.t("alert_details.escalation.policy") : i18n.t("alert_details.target.rotation");

    return $("<span>")
        .addClass("pill")
        .addClass(isPolicy ? "alerts-badge-info" : "badge-muted")
        .attr("title", isPolicy
            ? i18n.t("alert_details.escalation.policy_title", {name: alert.escalation_policy_name})
            : i18n.t("alert_details.escalation.simple"))
        .text(label);
}
function renderEscalationCell(alert) {
    const wrapper = $("<div>").addClass("alerts-escalation-cell");

    wrapper.append(renderEscalationModeBadge(alert));

    if (alert.escalation_policy_name) {
        wrapper.append(
            $("<div>")
                .addClass("alerts-subtitle")
                .text(alert.escalation_policy_name)
        );

        if (alert.escalation_rule_position) {
            wrapper.append(
                $("<div>")
                    .addClass("alerts-subtitle")
                    .text(
                        i18n.t("alert_details.escalation.rule", {position: alert.escalation_rule_position, target: alertEscalationTargetLabel(alert)})
                    )
            );
        }

        if (alert.next_escalation_at) {
            wrapper.append(
                $("<div>")
                    .addClass("alerts-age")
                    .text(i18n.t("alert_details.escalation.next", {time: formatDateTimeMinutes(alert.next_escalation_at)}))
            );
        }

        return wrapper;
    }

    wrapper.append(
        $("<div>")
            .addClass("alerts-subtitle")
            .text(i18n.t("alert_details.escalation.level", {level: alert.escalation_level || 0}))
    );

    if (alert.team_escalation_enabled) {
        wrapper.append(
            $("<div>")
                .addClass("alerts-age")
                .text(i18n.t("alert_details.escalation.after_reminders", {count: alert.team_escalation_after_reminders || 0}))
        );
    }

    return wrapper;
}
function alertEscalationModeLabel(alert) {
    if (alert.escalation_policy_name) {
        return i18n.t("alert_details.escalation.policy");
    }

    return i18n.t("alert_details.escalation.simple_rotation");
}

function alertEscalationTargetLabel(alert) {
    if (!alert.escalation_rule_role) {
        return alert.escalation_rule_target_type || "-";
    }
    const role = rotationRoleLabel(alert.escalation_rule_role);
    const count = Array.isArray(alert.escalation_recipient_ids) ? " (" + alert.escalation_recipient_ids.length + ")" : "";
    return i18n.t("escalations.rules.on_call_role") + " · " + role + count;
}

function alertPolicyRuleLabel(alert) {
    if (!alert.escalation_rule_position) {
        return "-";
    }

    const targetType = alertEscalationTargetLabel(alert);

    return "#" + alert.escalation_rule_position + " / " + targetType;
}
function alertTeamEscalationLabel(alert) {
    if (alert.escalation_policy_name) {
        return i18n.t("alert_details.escalation.rotation_only");
    }

    if (alert.team_escalation_enabled) {
        return i18n.t("alert_details.escalation.after_reminders", {count: alert.team_escalation_after_reminders || 0});
    }

    return i18n.t("alert_details.status.disabled");
}

function setAlertDetailsTab(tabName) {
    tabName = tabName || "summary";
    currentDetailsActiveTab = tabName;

    const modal = alertDetailsModal();
    modal.find("#alert-details-tabs").removeAttr("inert aria-busy");

    modal.find("[data-alert-details-tab]").each(function () {
        const button = $(this);
        const isActive = button.data("alert-details-tab") === tabName;

        button
            .attr("id", "alert-tab-" + button.data("alert-details-tab"))
            .attr("tabindex", isActive ? "0" : "-1")
            .toggleClass("is-active", isActive)
            .toggleClass("active", isActive)
            .attr("aria-selected", isActive ? "true" : "false");
    });

    modal.find("[data-alert-details-panel]").each(function () {
        const panel = $(this);
        const isActive = panel.data("alert-details-panel") === tabName;

        panel
            .attr("aria-labelledby", "alert-tab-" + panel.data("alert-details-panel"))
            .attr("tabindex", "0")
            .toggleClass("is-active", isActive)
            .toggleClass("active", isActive)
            .prop("hidden", !isActive);
    });

    if (tabName === "explain" && !pinnedExplainTraceId) {
        loadAlertExplainForCurrentDetails();
    }
}

function resetAlertDetailsTabs(alertId) {
    currentDetailsActiveTab = "summary";
    ++explainLoadGeneration;
    pinnedExplainTraceId = null;

    renderAlertExplainEmpty(i18n.t("alert_details.explain.open_tab"));
    setAlertDetailsTab("summary");
}

function renderAlertExplainEmpty(message) {
    const modal = alertDetailsModal();

    modal.find("#alert-explain-summary")
        .empty()
        .append(
            $("<div>")
                .addClass("help-text")
                .text(message || i18n.t("alert_details.explain.empty"))
        );

    modal.find("#alert-explain-steps").empty();
}

function renderAlertExplainLoading(message) {
    renderAlertExplainEmpty(message || i18n.t("alert_details.explain.loading"));
}

function alertExplainStatusBadge(status) {
    const normalized = normalizeAlertValue(status);

    if (normalized === "success" || normalized === "completed") {
        return makeUiPill(i18n.t("alert_details.explain.status.success"), "ui-pill-resolved");
    }

    if (normalized === "warning") {
        return makeUiPill(i18n.t("alert_details.explain.status.warning"), "ui-pill-medium");
    }

    if (normalized === "error" || normalized === "failed") {
        return makeUiPill(i18n.t("alert_details.explain.status.error"), "ui-pill-critical");
    }

    if (normalized === "scheduled") {
        return makeUiPill(i18n.t("alert_details.explain.status.scheduled"), "ui-pill-info");
    }

    if (normalized === "stopped" || normalized === "skipped") {
        return makeUiPill(i18n.t("alert_details.explain.status." + normalized, {}, status || normalized), "ui-pill-muted");
    }

    return makeUiPill(i18n.t("alert_details.explain.status.info"), "ui-pill-muted");
}

function renderAlertExplainSummary(trace) {
    const modal = alertDetailsModal();
    const target = modal.find("#alert-explain-summary");

    target.empty();
    target.append(detailItem(i18n.t("alert_details.explain.trace"), trace.trace_id));
    if (trace.trace_level) {
        target.append(
            detailItem(
                i18n.t("alert_details.explain.level"),
                i18n.t(
                    "alert_details.explain.level." + trace.trace_level,
                    {},
                    trace.trace_level
                )
            )
        );
    }
    target.append(
        $("<div>")
            .addClass("detail-item")
            .append($("<div>").addClass("detail-label").text(i18n.t("alert_details.explain.status")))
            .append(
                $("<div>")
                    .addClass("detail-value")
                    .append(alertExplainStatusBadge(trace.status))
            )
    );
    target.append(detailItem(i18n.t("alert_details.explain.outcome"), trace.outcome));
    target.append(detailItem(i18n.t("alert_details.explain.source"), trace.source));
    target.append(detailItem(i18n.t("alert_details.explain.dedup_key"), trace.dedup_key));
    target.append(detailItem(i18n.t("alert_details.explain.started"), formatDateTimeMinutes(trace.started_at)));
    target.append(detailItem(i18n.t("alert_details.explain.finished"), formatDateTimeMinutes(trace.finished_at)));

    if (trace.reason) {
        target.append(detailItem(i18n.t("alert_details.explain.reason"), trace.reason));
    }

    if (trace.trace_level === "compact") {
        target.append(
            $("<div>")
                .addClass("help-text")
                .text(i18n.t("alert_details.explain.compact_notice"))
        );
    }
}

function renderAlertExplainOrchestration(item, runtime, shownExecutions) {
    const records = new Map(asArray(runtime.executions).map(run => [run.execution_id, run]));
    const runs = asArray(runtime.steps).map(step => {
        const record = records.get(step.execution_id);
        records.delete(step.execution_id);
        return {...step, ...record};
    });
    if (Array.isArray(runtime.steps) && !runs.length && !records.size) {
        item.append($("<div>").addClass("help-text").text(i18n.t("orchestrations.simulator.no_rules")));
        return;
    }
    // Older traces may contain just the summaries. Service-phase snapshots
    // may repeat executions already included in the global phase.
    for (const run of [...runs, ...records.values()]) {
        const trace = run.trace;
        const rules = trace?.result?.rules;
        const evaluated = orchestrationSimulationFlattenRules(rules);
        const hasRules = evaluated.length > 0;
        if (run.execution_id != null) {
            if (shownExecutions.has(run.execution_id) && (!hasRules || shownExecutions.get(run.execution_id))) continue;
            shownExecutions.set(run.execution_id, hasRules);
        }

        const title = i18n.t("alert_details.explain.orchestration_run") +
            (run.orchestration_id == null ? "" : " #" + run.orchestration_id);
        const card = $("<div>").addClass("alert-explain-execution");
        const summary = $("<div>").append($("<strong>").text(title));
        const facts = [];
        if (run.version_number != null || run.version_id) {
            facts.push(i18n.t("orchestrations.table.version") + " " + orchestrationVersionLabel(run));
        }
        if (run.created_at) {
            facts.push(i18n.t("orchestrations.executions.processed_at") + " " + formatDateTime(run.created_at));
        }
        if (run.scope) facts.push(i18n.t("orchestrations.scope." + run.scope, {}, run.scope));
        const mode = run.mode || trace?.mode;
        if (mode) facts.push(i18n.t("orchestrations.mode." + mode, {}, mode));
        const applied = run.applied ?? trace?.applied;
        if (typeof applied === "boolean") {
            facts.push(i18n.t(applied ? "orchestrations.executions.applied" : "orchestrations.executions.not_applied"));
        }
        summary.append($("<div>").addClass("row-subtitle").text(facts.join(" · ")));
        const count = run.matched_rule_count ?? trace?.result?.matched_rule_count;
        if (Number.isInteger(count)) {
            const names = evaluated.filter(entry => entry.rule.matched === true && entry.rule.name)
                .slice(0, 3).map(entry => entry.rule.name);
            const preview = names.length ? " · " + names.join(", ") + (count > names.length ? "…" : "") : "";
            summary.append($("<div>").text(i18n.t("orchestrations.executions.matches") + ": " + count + preview));
        }
        const reason = trace?.rejected_reason || trace?.error || run.error;
        if (reason) summary.append($("<div>").text(reason));
        card.append(summary);
        if (hasRules) {
            card.append($("<button>").attr({type: "button", "aria-haspopup": "dialog"})
                .addClass("btn btn-compact").text(i18n.t("alert_details.explain.inspect_rules"))
                .on("click", function () { openOrchestrationExecutionTrace(run, "rules", this); }));
        } else {
            const hint = Array.isArray(rules) && !rules.length
                ? "orchestrations.simulator.no_rules" : "alert_details.explain.rules_unavailable";
            summary.append($("<div>").addClass("help-text").text(i18n.t(hint)));
        }
        item.append(card);
    }
}

function renderAlertExplainSteps(steps) {
    const modal = alertDetailsModal();
    const target = modal.find("#alert-explain-steps");

    steps = asArray(steps);
    target.empty();

    if (!steps.length) {
        target.append($("<div>").addClass("help-text").text(i18n.t("alert_details.explain.steps_empty")));
        return;
    }

    const shownExecutions = new Map();
    steps.forEach(function (step) {
        const item = $("<div>").addClass("event-item");
        const header = $("<div>")
            .addClass("alert-explain-step-header")
            .append(
                $("<strong>").text(
                    "#" + (step.position || "-") + " " + (step.title || step.code || i18n.t("alert_details.explain.step"))
                )
            )
            .append(" ")
            .append(alertExplainStatusBadge(step.status));

        item.append(header);
        item.append(
            $("<div>")
                .addClass("table-subtitle")
                .text([
                    step.stage || null,
                    step.code || null,
                    formatDateTimeMinutes(step.created_at) || null,
                ].filter(Boolean).join(" / ") || "-")
        );

        // Never infer a policy from a missing/compact trace. Display the
        // recorded effective policy only when the backend supplied it.
        if (step.code === "reopen_policy" && step.data
            && Number.isInteger(step.data.reopen_window_seconds)) {
            const seconds = step.data.reopen_window_seconds;
            const policy = seconds > 0
                ? i18n.t("alert_details.explain.reopen_enabled", {seconds: seconds})
                : i18n.t("alert_details.explain.reopen_disabled");
            const eligibility = seconds > 0 && step.data.eligible === false
                ? " · " + i18n.t("alert_details.explain.reopen_not_eligible")
                : "";
            item.append(
                $("<div>")
                    .addClass("alert-reopen-policy")
                    .text(i18n.t("alert_details.explain.reopen_policy") + ": " + policy + eligibility)
            );
        } else if (step.code === "reopen_candidate_not_found") {
            item.append(
                $("<div>")
                    .addClass("alert-reopen-policy")
                    .text(i18n.t("alert_details.explain.reopen_not_found"))
            );
        }

        if (step.message && step.code !== "reopen_policy"
            && step.code !== "reopen_candidate_not_found") {
            item.append($("<div>").text(step.message));
        }

        if (step.data && Object.keys(step.data).length) {
            const runtime = step.stage === "orchestration" && step.data.orchestration;
            if (runtime) renderAlertExplainOrchestration(item, runtime, shownExecutions);
            const details = $("<details>").addClass("alert-explain-step-data")
                .append($("<summary>").text(i18n.t(runtime ? "orchestrations.simulator.raw_json" : "alert_details.explain.data")));
            details.one("toggle", function () {
                details.append($("<pre>").addClass("details-code").text(JSON.stringify(step.data, null, 2)));
            });
            item.append(details);
        }

        target.append(item);
    });
}

function pickLatestAlertExplainTrace(traces) {
    traces = asArray(traces);

    if (!traces.length) {
        return null;
    }

    return traces
        .slice()
        .sort(function (left, right) {
            return Number(right.id || 0) - Number(left.id || 0);
        })[0];
}

function loadAlertExplainTrace(traceId, generation) {
    if (!traceId) {
        renderAlertExplainEmpty(i18n.t("alert_details.explain.none_selected"));
        return;
    }

    renderAlertExplainLoading(i18n.t("alert_details.explain.loading"));

    apiGet("/api/alert-groups/explain/" + encodeURIComponent(traceId), function (trace) {
        if (generation !== explainLoadGeneration) return;
        renderAlertExplainSummary(trace);
        renderAlertExplainSteps(trace.steps || []);
    });
}

function loadAlertExplainForCurrentDetails() {
    const generation = ++explainLoadGeneration;
    if (!currentDetailsAlertId) {
        if (pinnedExplainTraceId) {
            loadAlertExplainTrace(pinnedExplainTraceId, generation);
        } else {
            renderAlertExplainEmpty(i18n.t("alert_details.explain.no_incident"));
        }
        return;
    }

    pinnedExplainTraceId = null;
    renderAlertExplainLoading(i18n.t("alert_details.explain.loading_many"));

    apiGet("/api/alert-groups/" + encodeURIComponent(currentDetailsAlertId) + "/explain", function (traces) {
        if (generation !== explainLoadGeneration) return;
        const latestTrace = pickLatestAlertExplainTrace(traces);

        if (!latestTrace) {
            renderAlertExplainEmpty(i18n.t("alert_details.explain.no_recorded"));
            return;
        }

        loadAlertExplainTrace(latestTrace.trace_id, generation);
    });
}

function resetAlertDrawerContent(modal) {
    currentDetailsAlertCanRespond = false;
    modal.find(".incident-management-section, .operational-incident-link-section").remove();
    modal.find("#alert-comment-form, #alert-comments-refresh").removeAttr("data-group-id");
    modal.find("#alert-comment-form").removeData("submission").hide();
    modal.find("#alert-comment-body").val("");
    modal.find(".app-modal-body").scrollTop(0);
    modal.find([
        "#alert-details-overview", "#alert-details-summary", "#alert-group-children",
        "#alert-details-events", "#alert-details-notifications", "#alert-details-labels",
        "#alert-label-json-actions", "#alert-details-payload", "#alert-comments-list"
    ].join(", ")).empty();
    modal.find("#alert-details-action-bar").addClass("is-hidden");
    modal.find(".alert-details-action-buttons button").hide();
    renderAlertReview(null, modal);
    renderIncidentDraft(null, modal);
}

function showAlertDetails(alertId, childId) {
    const request = ++alertDetailsRequest;
    RelatedChanges.clear("alert");
    const isDifferentAlert = currentDetailsAlertId !== alertId;
    currentDetailsAlertId = alertId;

    const initialModal = alertDetailsModal();

    if (
        initialModal.length
        && (isDifferentAlert || !initialModal.hasClass("is-open"))
    ) {
        resetAlertDrawerContent(initialModal);
        resetAlertDetailsTabs(alertId);

        initialModal.find("#alert-details-title").text(
            i18n.t("alert_details.entity.alert_number", {id: alertId})
        );
        initialModal.find("#alert-details-subtitle").text(i18n.t("alert_details.loading"));
        if (window.AppLoading) {
            AppLoading.showBlock(
                initialModal.find("#alert-details-overview"),
                i18n.t("alert_details.loading"),
                {compact: true}
            );
        } else {
            initialModal.find("#alert-details-overview").empty().append(
                $("<div>").addClass("help-text").text(i18n.t("alert_details.loading"))
            );
        }

        openAlertDetailsModal();
    }

    apiGet(
        "/api/alert-groups/" + alertId
        + "?events_page=1&events_page_size=" + ALERT_EVENTS_PAGE_SIZE,
        function (alert) {
        if (request !== alertDetailsRequest || currentDetailsAlertId !== alertId) {
            return;
        }

        const modal = alertDetailsModal();

        if (!modal.length) {
            console.error(i18n.t("alert_details.console.modal_not_found"));
            return;
        }

        const overview = modal.find("#alert-details-overview");
        overview.removeAttr("aria-busy");
        overview.children(".ui-loading-state, .help-text").remove();

        currentDetailsAlertId = alert.id;
        currentDetailsAlertCanRespond = canRespondObject(alert);
        RelatedChanges.mount("alert", alert.id, {
            isCurrent: () => currentDetailsAlertId === alert.id && alertDetailsModal().hasClass("is-open"),
        });
        renderAlertDetailsActionBar(alert, modal);
        renderAlertReview(alert, modal);
        renderIncidentDraft(alert, modal);
        currentDetailsAlertShelved = Boolean(alert.shelved || (alert.shelve && alert.shelve.active));

        modal.find("#alert-details-title").text(alert.title || i18n.t("alert_details.entity.alert_number", {id: alert.id}));
        modal.find("#alert-details-subtitle").text(buildAlertDetailsSubtitle(alert));

        renderAlertPrimaryDetails(alert, modal);
        renderAlertServiceContext(alert, modal);
        renderAlertCorrelation(alert, modal);
        renderAlertBusinessImpact(alert, modal);
        renderAlertDetailsSummary(alert, modal);

        const labelJson = modal.find("#alert-details-labels").text(
            JSON.stringify(alert.common_labels || alert.labels || {}, null, 2)
        );

        modal.find("#alert-label-json-actions").empty().append(alertLabelJsonActions(labelJson));

        modal.find("#alert-details-payload").text(
            JSON.stringify(alert.payload_summary || alert.payload || {}, null, 2)
        );

        renderAlertGroupChildren(alert.alerts || [], modal, alert.events || []);
        renderEvents(
            alert.events || [],
            modal,
            alert.events_pagination || null,
            false
        );
        renderNotifications(alert.notifications || [], modal);
        prepareAlertComments(alert, modal);

        if (window.AlertIncidentManagement) {
            window.AlertIncidentManagement.render(alert, modal, {
                onChange: loadAlerts,
            });
        } else {
            modal.find("#modal-alert-create-incident").toggle(currentDetailsAlertCanRespond && !alert.incident_draft);
        }

        if (!currentDetailsAlertCanRespond || normalizeAlertValue(alert.status) === "resolved") {
            modal.find("#modal-alert-ack").hide();
            modal.find("#modal-alert-shelve").hide();
            modal.find("#modal-alert-unshelve").hide();
            modal.find("#modal-alert-resolve").hide();
        } else {
            modal.find("#modal-alert-ack").toggle(
                normalizeAlertValue(alert.status) === "firing" && !currentDetailsAlertShelved
            );
            modal.find("#modal-alert-shelve").toggle(!currentDetailsAlertShelved);
            modal.find("#modal-alert-unshelve").toggle(currentDetailsAlertShelved);
            modal.find("#modal-alert-resolve").show();
        }

        if (childId) focusAlertChildOccurrence(childId);
    }, function (xhr) {
        if (request !== alertDetailsRequest || currentDetailsAlertId !== alertId) {
            return;
        }

        if (xhr.status === 401 || xhr.status === 403) invalidateAlertsAccess();
        else closeAlertDetailsModal({updateUrl: false});
        showApiError(xhr);
    });
}

function ensureAlertBusinessImpact(modal) {
    let target = modal.find("#alert-business-impact");

    if (target.length) {
        return target;
    }

    target = $("<div>")
        .attr("id", "alert-business-impact")
        .addClass("alert-service-context alert-business-impact");

    const correlation = modal.find("#alert-correlation-context");
    const serviceContext = modal.find("#alert-service-context");
    const primary = modal.find("#alert-primary-details");
    const overview = modal.find("#alert-details-overview");

    if (correlation.length) {
        correlation.after(target);
    } else if (serviceContext.length) {
        serviceContext.after(target);
    } else if (primary.length) {
        primary.after(target);
    } else if (overview.length) {
        overview.append(target);
    } else {
        modal.find("#alert-details-summary").before(target);
    }

    return target;
}


function businessImpactStatusLabel(status) {
    const labels = {
        unknown: i18n.t("alert_details.business.unknown"),
        operational: i18n.t("alert_details.business.operational"),
        degraded: i18n.t("alert_details.business.degraded"),
        partial_outage: i18n.t("alert_details.business.partial_outage"),
        major_outage: i18n.t("alert_details.business.major_outage"),
        maintenance: i18n.t("alert_details.business.maintenance")
    };

    return labels[status] || status || "-";
}


function businessImpactStatusBadgeClass(status) {
    const value = normalizeAlertValue(status);

    if (value === "major_outage") {
        return "ui-pill-critical";
    }

    if (value === "partial_outage") {
        return "ui-pill-high";
    }

    if (value === "degraded" || value === "maintenance") {
        return "ui-pill-medium";
    }

    if (value === "operational") {
        return "ui-pill-low";
    }

    return "ui-pill-muted";
}


function businessImpactTitle(impact) {
    return (
        impact.public_name
        || impact.business_service_name
        || impact.business_service_slug
        || (i18n.t("alert_details.entity.business_service_number", {id: impact.business_service_id}))
    );
}


function businessImpactMeta(impact) {
    return [
        impact.impact_status ? i18n.t("alert_details.business.status_prefix") + businessImpactStatusLabel(impact.impact_status) : null,
        Number.isFinite(Number(impact.impact_score)) ? i18n.t("alert_details.business.score_prefix") + Number(impact.impact_score) : null,
        impact.service_name ? i18n.t("alert_details.business.via_prefix") + impact.service_name : null,
        impact.relation || null,
    ].filter(Boolean).join(" / ");
}


function renderBusinessImpactComponentSnapshot(impact) {
    const snapshot = asArray(impact.component_snapshot);
    const affected = snapshot.filter(function (item) {
        return item.impact_score > 0 || normalizeAlertValue(item.service_status) !== "operational";
    });

    const list = $("<div>").addClass("alert-service-context-list");

    if (!affected.length) {
        return list.append($("<div>").addClass("help-text").text(i18n.t("alert_details.business.no_components")));
    }

    affected.slice(0, 5).forEach(function (item) {
        list.append(
            $("<div>")
                .addClass("alert-service-context-link")
                .append(
                    $("<div>")
                        .addClass("alert-service-context-title")
                        .text(item.service_name || item.service_slug || i18n.t("alert_details.entity.service_number", {id: item.service_id}))
                )
                .append(
                    $("<div>")
                        .addClass("alert-service-context-meta")
                        .text([
                            item.service_status ? i18n.t("alert_details.business.status_prefix") + item.service_status : null,
                            item.criticality ? i18n.t("alert_details.business.criticality_prefix") + item.criticality : null,
                            Number.isFinite(Number(item.impact_score)) ? i18n.t("alert_details.business.score_prefix") + Number(item.impact_score) : null,
                            Number.isFinite(Number(item.impact_weight)) ? i18n.t("alert_details.business.weight_prefix") + Number(item.impact_weight) : null,
                        ].filter(Boolean).join(" / "))
                )
        );
    });

    if (affected.length > 5) {
        list.append(
            $("<div>")
                .addClass("help-text")
                .text(i18n.t("alert_details.business.more_components", {count: affected.length - 5}))
        );
    }

    return list;
}


function renderAlertBusinessImpact(alert, modal) {
    const target = ensureAlertBusinessImpact(modal);
    const impacts = asArray(alert.business_impacts);

    target.empty();

    if (!impacts.length) {
        target.hide();
        return;
    }

    target.show();

    target.append(
        $("<div>")
            .addClass("alert-service-context-header")
            .append($("<h3>").text(i18n.t("alert_details.business.impact")))
            .append(
                $("<div>")
                    .addClass("card-subtitle")
                    .text(i18n.t("alert_details.business.help"))
            )
    );

    const grid = $("<div>").addClass("alert-service-context-grid");

    impacts.forEach(function (impact) {
        const section = $("<div>")
            .addClass("alert-service-context-section")
            .append(
                $("<div>")
                    .addClass("alert-correlation-title")
                    .append(
                        makeAlertBadge(
                            businessImpactStatusLabel(impact.impact_status),
                            businessImpactStatusBadgeClass(impact.impact_status)
                        )
                    )
                    .append(
                        $("<strong>")
                            .text(businessImpactTitle(impact))
                    )
            )
            .append(
                $("<div>")
                    .addClass("alert-service-context-meta")
                    .text(businessImpactMeta(impact))
            );

        if (impact.reason) {
            section.append(
                $("<div>")
                    .addClass("table-subtitle")
                    .text(impact.reason)
            );
        }

        section.append(renderBusinessImpactComponentSnapshot(impact));
        grid.append(section);
    });

    target.append(grid);
}

function syncOpenAlertPriority(rows) {
    if (!currentDetailsAlertId) return;
    const alert = rows.find(row => row.id === Number(currentDetailsAlertId));
    if (!alert) return;
    const modal = alertDetailsModal();
    modal.find("#alert-details-subtitle").text(buildAlertDetailsSubtitle(alert));
    modal.find("#alert-details-priority").replaceWith(alertDetailsPriority(alert));
    window.AlertIncidentManagement?.syncPriority(alert, modal);
}

function alertDetailsPriority(alert) {
    return detailItem(i18n.t("alert_details.form.priority"), alertPriorityLabel(alert))
        .attr("id", "alert-details-priority");
}

function buildAlertDetailsSubtitle(alert) {
    return [
        "#" + alert.id,
        alert.source || null,
        alert.team_name || alert.team_slug || null,
        alertPriorityShortLabel(alert)
    ].filter(Boolean).join(" · ");
}


function ensureAlertPrimaryDetails(modal) {
    let target = modal.find("#alert-primary-details");

    if (target.length) {
        return target;
    }

    target = $("<section>")
        .attr("id", "alert-primary-details")
        .addClass("alert-primary-details");

    const overview = modal.find("#alert-details-overview");

    if (overview.length) {
        overview.append(target);
    } else {
        modal.find("#alert-details-summary").before(target);
    }

    return target;
}


function renderAlertPrimaryDetails(alert, modal) {
    const target = ensureAlertPrimaryDetails(modal);
    const message = alert.message || alert.description || alert.summary || "";
    const labels = alert.common_labels || alert.labels || {};
    const eventLink = alert.event_link || (labels && labels.event_link);

    target.empty();

    const header = $("<div>").addClass("alert-primary-header");

    const primaryBadges = $("<div>").addClass("alert-primary-badges")
        .append(alertGroupIsShelved(alert) ? alertShelvedPill() : null)
        .append(makeAlertBadge(severityLabel(alert.severity), severityBadgeClass(alert.severity)));

    window.AppMaintenanceBadges.appendTo(primaryBadges, alert);

    header.append(primaryBadges);

    header.append(
        $("<div>")
            .addClass("alert-primary-time")
            .text(buildAlertPrimaryTimeLine(alert))
    );

    target.append(header);

    if (alert.recovery_notification_due_at && alert.status === "resolved") {
        target.append(
            $("<div>")
                .addClass("help-text alert-recovery-notification-pending")
                .attr("role", "status")
                .text(i18n.t("alert_details.recovery.technical_resolved_pending", {
                    time: formatDateTimeMinutes(alert.recovery_notification_due_at)
                }))
        );
    }

    if (alert.shelved && alert.shelve) {
        const shelfSummary = $("<div>").addClass("help-text alert-shelve-summary");
        const until = formatDateTimeMinutes(alert.shelve.until);
        shelfSummary.append(
            $("<strong>").text(i18n.t("alerts.status.shelved"))
        );
        if (until) {
            shelfSummary.append(
                document.createTextNode(
                    " · " + i18n.t("alert_details.shelve.until", {time: until})
                )
            );
        }
        if (alert.shelve.reason) {
            shelfSummary.append(
                document.createTextNode(
                    " · " + i18n.t("alert_details.shelve.reason") + ": " + alert.shelve.reason
                )
            );
        }
        target.append(shelfSummary);
    }

    if (message) {
        target.append(
            $("<pre>")
                .addClass("alert-primary-message")
                .text(message)
        );
    } else {
        target.append(
            $("<div>")
                .addClass("help-text")
                .text(i18n.t("alert_details.primary.no_message"))
        );
    }

    const resourceLinks = Array.isArray(alert.resource_links)
        ? alert.resource_links : (eventLink ? [{kind: "source", url: eventLink}] : []);
    const linkLabels = {
        source: "alert_details.primary.open_source",
        dashboard: "alert_details.primary.open_dashboard",
        panel: "alert_details.primary.open_panel",
        runbook: "alert_details.primary.open_runbook"
    };
    const links = $("<div>").addClass("alert-primary-links");
    const seenUrls = new Set();
    resourceLinks.forEach(function (link) {
        if (!link || !Object.hasOwn(linkLabels, link.kind) || typeof link.url !== "string") { return; }
        let url;
        try { url = new URL(link.url); } catch (_) { return; }
        if (!["http:", "https:"].includes(url.protocol) || seenUrls.has(url.href)) { return; }
        seenUrls.add(url.href);
        links.append(
            $("<a>")
                .attr("href", link.url)
                .attr("target", "_blank")
                .attr("rel", "noopener noreferrer")
                .attr("data-alert-resource", link.kind)
                .append(
                    $("<span>").text(i18n.t(linkLabels[link.kind])),
                    $("<i>").addClass("fas fa-external-link-alt").attr("aria-hidden", "true")
                )
        );
    });
    if (links.children().length) {
        target.append(links);
    }

    target.append(renderAlertPrimaryLabels(labels));

    const context = buildAlertPrimaryContext(alert);

    if (context.length) {
        const contextGrid = $("<div>").addClass("alert-primary-context");

        context.forEach(function (item) {
            contextGrid.append(
                $("<div>")
                    .addClass("alert-primary-context-item")
                    .append($("<span>").addClass("detail-label").text(item.label))
                    .append($("<span>").addClass("detail-value").text(item.value || "-"))
            );
        });

        target.append(contextGrid);
    }
}


function buildAlertPrimaryTimeLine(alert) {
    const parts = [];

    if (alert.first_seen_at || alert.created_at) {
        parts.push(i18n.t("alert_details.primary.created", {time: formatDateTimeMinutes(alert.first_seen_at || alert.created_at)}));
    }

    if (alert.last_seen_at) {
        parts.push(i18n.t("alert_details.primary.last_seen", {time: formatDateTimeMinutes(alert.last_seen_at)}));
    }

    return parts.join(" · ");
}


function buildAlertPrimaryContext(alert) {
    const context = [
        {
            label: i18n.t("alert_details.detail.route"),
            value: alert.route_name || "-"
        },
        {
            label: i18n.t("alert_details.detail.service"),
            value: alertServiceDetailsLabel(alert)
        }
    ];

    if (window.AppMaintenanceBadges && window.AppMaintenanceBadges.has(alert)) {
        context.push({
            label: i18n.t("alert_details.business.maintenance"),
            value: window.AppMaintenanceBadges.text(alert)
        });
    }

    return context;
}


function renderAlertPrimaryLabels(labels) {
    const wrapper = $("<div>").addClass("alert-primary-labels");
    const preferredKeys = [
        "alertname",
        "event_name",
        "problem_name",
        "instance",
        "host",
        "hostname",
        "job",
        "service",
        "team",
        "severity"
    ];

    const rendered = new Set();

    preferredKeys.forEach(function (key) {
        if (labels[key] === undefined || labels[key] === null || labels[key] === "") {
            return;
        }

        rendered.add(key);
        wrapper.append(renderAlertLabelChip(key, labels[key]));
    });

    const remaining = [];
    Object.keys(labels).sort().forEach(function (key) {
        if (rendered.has(key)) {
            return;
        }

        if (wrapper.children().length < 12) {
            wrapper.append(renderAlertLabelChip(key, labels[key]));
        } else {
            remaining.push(key);
        }
    });

    if (remaining.length) {
        const more = $("<details>").addClass("alert-label-more")
            .append($("<summary>").text("+" + remaining.length + " " + i18n.t("alert_details.labels")));
        more.one("toggle", function () {
            const chips = $("<div>").addClass("alert-primary-labels");
            for (const key of remaining) chips.append(renderAlertLabelChip(key, labels[key]));
            more.append(chips);
        });
        wrapper.append(more);
    }
    if (!wrapper.children().length) {
        wrapper.append(
            $("<span>")
                .addClass("help-text")
                .text(i18n.t("alert_details.primary.no_labels"))
        );
    }

    return wrapper;
}


function ensureAlertServiceContext(modal) {
    let target = modal.find("#alert-service-context");

    if (target.length) {
        return target;
    }

    target = $("<div>")
        .attr("id", "alert-service-context")
        .addClass("alert-service-context");

    const primary = modal.find("#alert-primary-details");
    const overview = modal.find("#alert-details-overview");

    if (primary.length) {
        primary.after(target);
    } else if (overview.length) {
        overview.append(target);
    } else {
        modal.find("#alert-details-summary").before(target);
    }

    return target;
}


function renderAlertServiceContext(alert, modal) {
    const target = ensureAlertServiceContext(modal);
    target.empty();

    if (!alert.service_id) {
        target.hide();
        return;
    }

    target.show();

    target.append(
        $("<div>")
            .addClass("alert-service-context-header")
            .append($("<h3>").text(i18n.t("alert_details.service_context.title")))
            .append(
                $("<div>")
                    .addClass("card-subtitle")
                    .text(alertServiceDetailsLabel(alert))
            )
    );

    const linksList = $("<div>")
        .attr("id", "alert-service-links")
        .addClass("alert-service-context-list")
        .append($("<div>").addClass("help-text").text(i18n.t("alert_details.loading.links")));

    const runbooksList = $("<div>")
        .attr("id", "alert-service-runbooks")
        .addClass("alert-service-context-list")
        .append($("<div>").addClass("help-text").text(i18n.t("alert_details.loading.runbooks")));

    target.append(
        $("<div>")
            .addClass("alert-service-context-grid")
            .append(
                $("<section>")
                    .addClass("alert-service-context-section")
                    .append($("<h4>").text(i18n.t("alert_details.service_context.links")))
                    .append(linksList)
            )
            .append(
                $("<section>")
                    .addClass("alert-service-context-section")
                    .append($("<h4>").text(i18n.t("alert_details.service_context.runbooks")))
                    .append(runbooksList)
            )
    );

    apiGet("/api/services/" + alert.service_id + "/links", function (links) {
        renderAlertServiceLinks(asArray(links));
    });

    apiGet("/api/services/" + alert.service_id + "/runbooks", function (runbooks) {
        renderAlertServiceRunbooks(alert, asArray(runbooks));
    });
}


function renderAlertServiceLinks(links) {
    const target = $("#alert-service-links");
    target.empty();

    const enabledLinks = links.filter(function (link) {
        return !!link.enabled;
    });

    if (!enabledLinks.length) {
        target.append($("<div>").addClass("help-text").text(i18n.t("alert_details.service_context.no_links")));
        return;
    }

    enabledLinks.forEach(function (link) {
        target.append(
            $("<a>")
                .addClass("alert-service-context-link")
                .attr("href", link.url)
                .attr("target", "_blank")
                .attr("rel", "noopener noreferrer")
                .append($("<span>").addClass("alert-service-context-title").text(link.label || link.url))
                .append(
                    $("<span>")
                        .addClass("alert-service-context-meta")
                        .text(link.link_type || "other")
                )
        );
    });
}


function renderAlertServiceRunbooks(alert, runbooks) {
    const target = $("#alert-service-runbooks");
    target.empty();

    const matchedRunbooks = runbooks.filter(function (runbook) {
        return !!runbook.enabled && alertMatchesRunbook(alert, runbook);
    });

    if (!matchedRunbooks.length) {
        target.append($("<div>").addClass("help-text").text(i18n.t("alert_details.service_context.no_runbooks")));
        return;
    }

    matchedRunbooks.forEach(function (runbook) {
        target.append(
            $("<a>")
                .addClass("alert-service-context-link")
                .attr("href", runbook.url)
                .attr("target", "_blank")
                .attr("rel", "noopener noreferrer")
                .append($("<span>").addClass("alert-service-context-title").text(runbook.title || runbook.url))
                .append(
                    $("<span>")
                        .addClass("alert-service-context-meta")
                        .text(
                            [
                                runbook.severity ? i18n.t("alert_details.service_context.severity_prefix") + runbook.severity : null,
                                runbook.description || null,
                            ].filter(Boolean).join(" / ") || "runbook"
                        )
                )
        );
    });
}


function alertMatchesRunbook(alert, runbook) {
    if (
        runbook.severity &&
        normalizeAlertValue(runbook.severity) !==
        normalizeAlertValue(alert.severity)
    ) {
        return false;
    }

    const preset = runbook.matcher_preset;

    if (preset) {
        if (!preset.enabled) {
            return false;
        }

        if (!alertMatchesSimpleMatchers(alert, preset.matchers || {})) {
            return false;
        }
    }

    return alertMatchesSimpleMatchers(alert, runbook.matchers || {});
}


function alertMatchesSimpleMatchers(alert, matchers) {
    const matcherKeys = Object.keys(matchers || {});

    if (!matcherKeys.length) {
        return true;
    }

    const labels = alert.labels || {};
    const expectedLabels = matchers.labels || {};

    for (const key in expectedLabels) {
        if (!Object.prototype.hasOwnProperty.call(expectedLabels, key)) {
            continue;
        }

        const expected = expectedLabels[key];
        const actual = labels[key];

        if (Array.isArray(expected)) {
            if (expected.map(String).indexOf(String(actual)) === -1) {
                return false;
            }
            continue;
        }

        if (String(actual) !== String(expected)) {
            return false;
        }
    }

    return true;
}

function ensureAlertCorrelationContext(modal) {
    let target = modal.find("#alert-correlation-context");

    if (target.length) {
        return target;
    }

    target = $("<section>")
        .attr("id", "alert-correlation-context")
        .addClass("card alert-correlation-context");

    const serviceContext = modal.find("#alert-service-context");
    const overview = modal.find("#alert-details-overview");

    if (serviceContext.length) {
        serviceContext.after(target);
    } else if (overview.length) {
        overview.append(target);
    } else {
        modal.find("#alert-details-summary").before(target);
    }

    return target;
}


function alertCorrelationRoleLabel(role) {
    const labels = {
        possible_symptom: i18n.t("alert_details.correlation.possible_symptom"),
        possible_root_cause: i18n.t("alert_details.correlation.possible_root"),
        related: i18n.t("alert_details.correlation.related")
    };

    return labels[role] || role || i18n.t("alert_details.correlation.related");
}


function alertCorrelationRelationLabel(relationType) {
    const labels = {
        possible_root_cause: i18n.t("alert_details.correlation.possible_root"),
        possible_downstream_impact: i18n.t("alert_details.correlation.downstream"),
        same_dependency_chain: i18n.t("alert_details.correlation.same_chain")
    };

    return labels[relationType] || relationType || "-";
}


function alertCorrelationGroupLabel(group) {
    if (!group) {
        return "-";
    }

    return [
        "#" + group.id,
        group.service_name || group.service_slug || null,
        group.title || null
    ].filter(Boolean).join(" · ");
}


function alertCorrelationGroupMeta(group) {
    if (!group) {
        return "-";
    }

    return [
        statusLabel(group.status) || null,
        severityLabel(group.severity) || null,
        alertPriorityLabel(group) || null,
        group.source || null,
        formatDateTimeMinutes(group.last_seen_at) || null
    ].filter(Boolean).join(" / ");
}


function buildAlertCorrelationItem(item) {
    const peer = item.peer_group || null;

    const row = $("<div>")
        .addClass("event-item alert-correlation-item");

    const title = $("<div>")
        .addClass("alert-correlation-title")
        .append(
            $("<strong>").text(alertCorrelationRoleLabel(item.role))
        )
        .append(
            $("<span>")
                .addClass("pill badge-muted")
                .text(i18n.t("alert_details.correlation.score_prefix") + (item.score || 0))
        );

    row.append(title);

    const groupLink = $("<button>")
        .attr("type", "button")
        .addClass("btn-link")
        .text(alertCorrelationGroupLabel(peer));

    if (peer && peer.id) {
        groupLink.on("click", function () {
            openAlertDetailsPage(peer.id);
        });
    } else {
        groupLink.prop("disabled", true);
    }

    row.append(
        $("<div>")
            .addClass("table-subtitle")
            .text(alertCorrelationGroupMeta(peer))
    );

    row.append(
        $("<div>")
            .addClass("alert-correlation-peer")
            .append(groupLink)
    );

    row.append(
        $("<div>")
            .addClass("table-subtitle")
            .text(
                [
                    alertCorrelationRelationLabel(item.relation_type),
                    item.dependency_type || null,
                    item.criticality || null,
                    item.depth ? i18n.t("alert_details.correlation.depth_prefix") + item.depth : null
                ].filter(Boolean).join(" / ")
            )
    );

    if (item.reason) {
        row.append(
            $("<div>")
                .addClass("help-text")
                .text(item.reason)
        );
    }

    return row;
}


function renderAlertCorrelation(alert, modal) {
    const target = ensureAlertCorrelationContext(modal);
    const correlations = alert.correlations || {};
    const rootCandidates = asArray(correlations.root_candidates);
    const downstreamImpacts = asArray(correlations.downstream_impacts);
    const total = rootCandidates.length + downstreamImpacts.length;

    target.empty();

    if (!total) {
        target.addClass("is-hidden");
        return;
    }

    target.removeClass("is-hidden");

    target.append(
        $("<div>")
            .addClass("card-header")
            .append(
                $("<div>")
                    .append($("<h2>").text(i18n.t("alert_details.correlation.title")))
                    .append(
                        $("<div>")
                            .addClass("card-subtitle")
                            .text(i18n.t("alert_details.correlation.help"))
                    )
            )
    );

    const body = $("<div>").addClass("form-body");

    if (rootCandidates.length) {
        body.append(
            $("<h3>").text(i18n.t("alert_details.correlation.possible_root"))
        );

        rootCandidates.forEach(function (item) {
            body.append(buildAlertCorrelationItem(item));
        });
    }

    if (downstreamImpacts.length) {
        body.append(
            $("<h3>").text(i18n.t("alert_details.correlation.downstream"))
        );

        downstreamImpacts.forEach(function (item) {
            body.append(buildAlertCorrelationItem(item));
        });
    }

    target.append(body);
}

function renderAlertDetailsActionBar(alert, modal) {
    modal.find("#alert-details-context-status").empty().append(alertHandlingPill(alert));
    modal.find("#alert-details-context-assignee").empty().append(
        UserAppearance.label(alert.assignee_details, alert.assignee || i18n.t("incidents.labels.unassigned"))
    );
    modal.find("#alert-details-context-acknowledged").parent().toggle(Boolean(alert.acknowledged_by));
    modal.find("#alert-details-context-escalation").parent().toggle(Boolean(alert.next_escalation_at));
    modal.find("#alert-details-context-acknowledged").empty().append(UserAppearance.label(alert.acknowledged_by_details, alert.acknowledged_by || "-"));
    modal.find("#alert-details-context-escalation")
        .text(alert.next_escalation_at ? formatDateTimeMinutes(alert.next_escalation_at) : "-");
    modal.find("#alert-details-action-bar").removeClass("is-hidden");
}

function renderAlertDetailsSummary(alert, modal) {
    const summary = modal.find("#alert-details-summary");

    summary.empty();

    summary.append(detailItem(i18n.t("alert_details.explain.source"), alert.source));
    summary.append(detailItem(i18n.t("alert_details.detail.external_id"), alert.external_id));
    summary.append(detailItem(i18n.t("alert_details.detail.group_key"), alert.group_key));
    summary.append(detailItem(i18n.t("alert_details.explain.dedup_key"), alert.dedup_key));

    summary.append(detailItem(i18n.t("alert_details.target.team"), alert.team_name || alert.team_slug));
    summary.append(detailItem(i18n.t("alert_details.detail.route"), alert.route_name));
    summary.append(detailItem(i18n.t("alert_details.detail.service"), alertServiceDetailsLabel(alert)));
    summary.append(alertDetailsPriority(alert));
    summary.append(detailItem(i18n.t("alert_details.detail.service_status"), alert.service_status));
    summary.append(detailItem(i18n.t("alert_details.detail.service_criticality"), alert.service_criticality));

    summary.append(detailItem(i18n.t("alert_details.detail.escalation_mode"), alertEscalationModeLabel(alert)));
    const policies = alert.policy_context || {};
    const escalation = policies.escalation || {};
    const priority = policies.priority || {};
    const notification = policies.notification || {};
    summary.append(detailItem(
        i18n.t("alert_details.target.escalation_policy"),
        (escalation.name || alert.escalation_policy_name)
            ? (escalation.name || alert.escalation_policy_name) + " (" + i18n.t("alert_details.policy.selected_on_group") + ")"
            : "-"
    ));
    summary.append(detailItem(
        i18n.t("alert_details.policy.current_priority"),
        (priority.name || i18n.t("alert_details.policy.severity_fallback"))
            + " (" + (priority.source === "service_override"
                ? i18n.t("alert_details.policy.service_override")
                : priority.source === "team_default"
                    ? i18n.t("alert_details.policy.team_default")
                    : i18n.t("alert_details.policy.severity_fallback")) + ")"
    ));
    summary.append(detailItem(
        i18n.t("alert_details.policy.current_notification"),
        (notification.name || notification.mode || "-")
            + " (" + (notification.source === "orchestration_override"
                ? i18n.t("alert_details.policy.orchestration_override")
                : notification.source === "service_policy"
                    ? i18n.t("alert_details.policy.service_override")
                    : i18n.t("alert_details.policy.route_channels")) + ")"
    ));
    summary.append(detailItem(i18n.t("alert_details.detail.policy_rule"), alertPolicyRuleLabel(alert)));
    summary.append(detailItem(i18n.t("alert_details.target.rotation"), alert.rotation_name));
    const assigneeCard = detailItem(i18n.t("alert_details.detail.assignee"), "");
    assigneeCard.find(".detail-value").empty().append(UserAppearance.label(alert.assignee_details, alert.assignee || "-"));
    summary.append(assigneeCard);
    summary.append(detailItem(i18n.t("alert_details.detail.next_escalation"), formatDateTimeMinutes(alert.next_escalation_at)));
    summary.append(detailItem(i18n.t("alert_details.detail.last_escalated"), formatDateTimeMinutes(alert.last_escalated_at)));
    summary.append(detailItem(i18n.t("alert_details.detail.escalation_level"), alert.escalation_level || 0));
    summary.append(detailItem(i18n.t("alert_details.detail.policy_repeat"), alert.escalation_repeat_count || 0));
    summary.append(detailItem(i18n.t("alert_details.detail.default_rotation"), alertTeamEscalationLabel(alert)));

    summary.append(detailItem(i18n.t("alert_details.detail.acknowledged_by"), alert.acknowledged_by));
    summary.append(detailItem(i18n.t("alert_details.detail.created"), formatDateTimeMinutes(alert.first_seen_at || alert.created_at)));
    summary.append(detailItem(i18n.t("alert_details.detail.last_seen"), formatDateTimeMinutes(alert.last_seen_at)));
    summary.append(detailItem(i18n.t("alert_details.detail.last_notification"), formatDateTimeMinutes(alert.last_notification_at)));
    summary.append(detailItem(i18n.t("alert_details.detail.reminder_count"), alert.reminder_count || 0));
    summary.append(detailItem(
        i18n.t("alert_details.detail.reminder_interval"),
        alert.rotation_reminder_interval_seconds
            ? alert.rotation_reminder_interval_seconds + "s"
            : "-"
    ));
}
function ensureAlertGroupChildrenSection(modal) {
    return modal.find("#alert-group-children-section");
}


function renderAlertGroupChildren(alerts, modal, events) {
    const section = ensureAlertGroupChildrenSection(modal);
    const target = modal.find("#alert-group-children");

    alerts = asArray(alerts);
    // A reopened occurrence is identified by a persisted event, not guessed
    // from the current child status or the AlertGroup's previous_status.
    const reopenedChildIds = new Set(asArray(events).filter(function (event) {
        return event.event_type === "reopened" && event.alert_id;
    }).map(function (event) { return Number(event.alert_id); }));

    target.empty();
    section.prop("hidden", false);

    if (!alerts.length) {
        target.append(
            $("<div>").addClass("help-text").text(i18n.t("alert_details.children.empty"))
        );
        return;
    }

    alerts.forEach(function (alert) {
        const labels = alert.labels || {};
        const createdAt = alert.first_seen_at || alert.created_at || null;
        const lastSeenAt = alert.last_seen_at || alert.updated_at || null;

        const subtitle = [
            statusLabel(alert.status) || null,
            severityLabel(alert.severity) || null,
            createdAt ? i18n.t("alert_details.children.created_prefix") + formatDateTimeMinutes(createdAt) : null,
            lastSeenAt ? i18n.t("alert_details.children.last_seen_prefix") + formatDateTimeMinutes(lastSeenAt) : null,
            labels.instance ? i18n.t("alert_details.children.instance_prefix") + labels.instance : null,
            alert.dedup_key ? i18n.t("alert_details.children.dedup_prefix") + alert.dedup_key : null,
        ].filter(Boolean).join(" · ");

        target.append(
            $("<div>")
                .addClass("alert-child-item")
                .attr("data-child-alert-id", alert.id)
                .attr("tabindex", "-1")
                .append(
                    $("<div>")
                        .addClass("alert-child-header")
                        .append(
                            $("<div>")
                                .addClass("alert-child-identification")
                                .append(
                                    $("<strong>").text("#" + alert.id + " " + (alert.title || i18n.t("alert_details.entity.alert")))
                                )
                                .append(reopenedChildIds.has(Number(alert.id))
                                    ? $("<span>")
                                        .addClass("alert-child-occurrence-note")
                                        .text(i18n.t("alert_details.children.reopened_occurrence"))
                                    : $())
                        )
                        .append(
                            $("<span>")
                                .addClass("alert-child-status")
                                .append(makeAlertBadge(statusLabel(alert.status), statusBadgeClass(alert.status)))
                        )
                )
                .append(
                    $("<div>")
                        .addClass("table-subtitle")
                        .text(subtitle || "-")
                )
                .append(
                    $("<div>")
                        .addClass("alert-child-time-row")
                        .append(
                            $("<span>")
                                .addClass("alert-child-time-item")
                                .text(i18n.t("alert_details.primary.created", {time: formatDateTimeMinutes(createdAt) || "-"}))
                        )
                        .append(
                            $("<span>")
                                .addClass("alert-child-time-item")
                                .text(i18n.t("alert_details.primary.last_seen", {time: formatDateTimeMinutes(lastSeenAt) || "-"}))
                        )
                )
                .append(renderChildAlertLabels(labels))
        );
    });
}

function focusAlertChildOccurrence(childAlertId) {
    const id = Number(childAlertId);
    if (!Number.isSafeInteger(id) || id <= 0) { return; }

    const card = alertDetailsModal().find("#alert-group-children .alert-child-item")
        .filter(function () {
            return Number($(this).attr("data-child-alert-id")) === id;
        }).first();
    if (!card.length) { return; }

    setAlertDetailsTab("alerts");
    alertDetailsModal().find(".alert-child-item").removeClass("is-highlighted");
    card.addClass("is-highlighted").trigger("focus");
    if (card[0] && typeof card[0].scrollIntoView === "function") {
        card[0].scrollIntoView({block: "nearest"});
    }
}

function alertEventTypeLabel(eventType) {
    const labels = {
        incident_draft_created: i18n.t("alert_details.draft.created"),
        incident_draft_confirmed: i18n.t("alert_details.draft.confirmed"),
        incident_draft_dismissed: i18n.t("alert_details.draft.dismissed"),
        alert_classification_set: i18n.t("alert_details.events.classification_set"),
        alert_classification_changed: i18n.t("alert_details.events.classification_changed"),
        alert_classification_cleared: i18n.t("alert_details.events.classification_cleared"),
        correlation_detected: i18n.t("alert_details.events.correlation_detected"),
        correlation_deactivated: i18n.t("alert_details.events.correlation_deactivated"),
        business_impact_detected: i18n.t("alert_details.events.business_detected"),
        business_impact_updated: i18n.t("alert_details.events.business_updated"),
        business_impact_deactivated: i18n.t("alert_details.events.business_deactivated"),
        merged: i18n.t("alert_details.events.merged"),
        merge_target_updated: i18n.t("alert_details.events.merge_target_updated"),
        acknowledged: i18n.t("alert_details.events.acknowledged"),
        reopened: i18n.t("alert_details.events.reopened"),
        recovery_notification_scheduled: i18n.t("alert_details.recovery.scheduled"),
        recovery_notification_cancelled: i18n.t("alert_details.recovery.cancelled"),
        recovery_notification_sent: i18n.t("alert_details.recovery.sent"),
        recovery_notification_skipped: i18n.t("alert_details.recovery.skipped"),
        recovery_notification_retry_scheduled: i18n.t("alert_details.recovery.retry_scheduled"),
        recovery_notification_partial: i18n.t("alert_details.recovery.partial"),
        recovery_notification_failed: i18n.t("alert_details.recovery.failed"),
        recovery_delivery_exhausted: i18n.t("alert_details.recovery.exhausted"),
        resolved: i18n.t("alert_details.responder.resolved"),
        notification: i18n.t("alert_details.events.notification"),
        reminder: i18n.t("alert_details.events.reminder"),
        escalation: i18n.t("alert_details.events.escalation")
    };

    return labels[eventType] || eventType || "-";
}

function loadAlertEventsPage(groupId, page, append) {
    if (!groupId) {
        return;
    }

    apiGet(
        "/api/alert-groups/" + groupId
        + "/events?page=" + encodeURIComponent(page || 1)
        + "&page_size=" + ALERT_EVENTS_PAGE_SIZE,
        function (response) {
            if (Number(groupId) !== currentDetailsAlertId) return;
            const items = Array.isArray(response)
                ? response
                : asArray(response && response.items);
            const pagination = Array.isArray(response)
                ? null
                : (response && response.pagination) || null;

            renderEvents(
                items,
                alertDetailsModal(),
                pagination,
                !!append
            );
        }
    );
}

function renderEvents(events, modal, pagination, append) {
    const target = modal.find("#alert-details-events");

    if (!append) {
        target.empty();
    }
    target.find(".alert-events-load-more").remove();

    events = asArray(events);

    if (!events.length && !append) {
        target.append(
            $("<div>")
                .addClass("help-text")
                .text(i18n.t("alert_details.events.empty"))
        );
        return;
    }

    events.forEach(function (event) {
        const row = $("<div>")
            .addClass("event-item")
            .append(
                $("<div>")
                    .addClass("event-title")
                    .text("#" + event.id + " " + alertEventTypeLabel(event.event_type))
            )
            .append(
                $("<div>")
                    .addClass("table-subtitle")
                    .text(formatDateTimeMinutes(event.created_at) + " " + (event.message || ""))
            );

        if (event.user) { row.prepend(UserAppearance.label(event.user)); }

        if (event.event_type === "reopened" && event.alert_id) {
            row.append(
                $("<button>")
                    .attr("type", "button")
                    .addClass("btn btn-secondary btn-small alert-event-child-link")
                    .text(i18n.t("alert_details.events.view_child", {id: event.alert_id}))
                    .on("click", function () { focusAlertChildOccurrence(event.alert_id); })
            );
        }
        target.append(row);
    });

    if (pagination && pagination.has_next) {
        target.append(
            $("<button>")
                .attr("type", "button")
                .addClass("btn btn-secondary btn-small alert-events-load-more")
                .text(i18n.t("alert_details.events.load_older"))
                .on("click", function () {
                    $(this).prop("disabled", true);
                    loadAlertEventsPage(
                        currentDetailsAlertId,
                        Number(pagination.page || 1) + 1,
                        true
                    );
                })
        );
    }
}

function renderNotifications(notifications, modal) {
    const target = modal.find("#alert-details-notifications");
    target.empty();

    if (!notifications.length) {
        target.append($("<div>").addClass("help-text").text(i18n.t("alert_details.delivery.empty")));
        return;
    }

    notifications.forEach(function (item) {
        const channel = item.channel ? item.channel.name + " (" + item.channel.channel_type + ")" : "-";
        const status = item.last_error ? i18n.t("alert_details.delivery.failed_prefix") + item.last_error : (item.last_event_type || i18n.t("alert_details.delivery.sent"));
        const requestedChannelId = item.provider_payload && item.provider_payload.requested_channel_id ? item.provider_payload.requested_channel_id : item.configured_channel_id;

        target.append(
            $("<div>")
                .addClass("event-item")
                .append($("<strong>").text("#" + item.id + " " + channel))
                .append($("<div>").text((item.provider || "-") + " / " + status))
                .append($("<div>").text(i18n.t("alert_details.delivery.configured_channel") + ": " + (item.configured_channel_id || "-")))
                .append($("<div>").text(i18n.t("alert_details.delivery.requested_channel") + ": " + (requestedChannelId || "-")))
                .append($("<div>").text(i18n.t("alert_details.delivery.external_channel") + ": " + (item.external_channel_id || "-")))
                .append($("<div>").text(i18n.t("alert_details.delivery.message_id") + ": " + (item.external_message_id || "-")))
        );
    });
}

function detailItem(label, value) {
    return $("<div>")
        .addClass("detail-item")
        .append($("<div>").addClass("detail-label").text(label))
        .append($("<div>").addClass("detail-value").text(value || "-"));
}

function setAlertsAutoRefresh(enabled) {
    if (alertsAutoRefreshTimer) {
        clearInterval(alertsAutoRefreshTimer);
        alertsAutoRefreshTimer = null;
    }
    if (enabled) {
        alertsAutoRefreshTimer = setInterval(loadAlerts, 30000);
    }
}

function alertDetailsModal() {
    return $("#alert-details-modal");
}


function openAlertDetailsModal() {
    const modal = openAppModal("#alert-details-modal");
    if (!modal[0].contains(document.activeElement)) {
        modal.find(".app-modal-body").scrollTop(0);
        document.getElementById("close-alert-details").focus({preventScroll: true});
    }
}

function closeAlertDetailsModal(options) {
    ++alertDetailsRequest;
    RelatedChanges.clear("alert");
    options = options || {};

    const alertId = currentDetailsAlertId;
    const openedFromList = history.state?.alert_id === alertId;
    const onList = !getAlertIdFromPath(location.pathname);
    closeAppModal("#alert-details-modal");

    currentDetailsAlertId = null;
    currentDetailsAlertCanRespond = false;
    currentDetailsActiveTab = "summary";
    ++explainLoadGeneration;
    pinnedExplainTraceId = null;

    if (alertId && AlertFilterState.isActive("alerts") && (options.updateUrl !== false || onList)) {
        focusInboxLink(openedFromList || onList ? alertId : null);
    }
    if (!AlertFilterState.isActive("alerts")) {
        pendingLabelSearch = null;
        inboxOrder.reset();
    }
    else if (alertId) inboxOrder.endKeyboardInteraction();
    if (options.updateUrl === false) {
        return;
    }
    if (getAlertIdFromPath(window.location.pathname)) {
        const url = buildAlertListUrl();

        history.pushState(
            {
                path: url,
                alerts_state: true
            },
            "",
            url
        );
    }
}

function alertsResponseItems(response) {
    if (Array.isArray(response)) {
        return response;
    }
    return asArray(response.items);
}

function alertsResponsePagination(response) {
    if (!response || !response.pagination) {
        return {
            page: alertsCurrentPage,
            page_size: alertsPageSize,
            total_items: 0,
            total_pages: 1,
            from: 0,
            to: 0,
            has_prev: false,
            has_next: false,
        };
    }
    return response.pagination;
}

function alertsResponseSummary(response) {
    if (!response || !response.summary) {
        return {
            firing: 0,
            acknowledged: 0,
            resolved: 0,
            silenced: 0,
            reminders: 0,
            total: 0,
        };
    }
    return response.summary;
}

function renderAlertsInboxCounter(pagination) {
    const counter = $("#alerts-inbox-counter");
    counter.find('[data-alerts-counter="from"]').text(pagination?.from ?? 0);
    counter.find('[data-alerts-counter="to"]').text(pagination?.to ?? 0);
    counter.find('[data-alerts-counter="filtered"]').text(pagination?.total_items ?? 0);
}

function applyAlertsQueryParams() {
    const queryString = getAlertsQueryStringForApply();
    const params = new URLSearchParams(queryString);

    setTableFilterValues(
        "#status-filter",
        getTableFilterParamValues(params, "status", ["statuses"])
    );

    setTableFilterValues(
        "#severity-filter",
        getTableFilterParamValues(params, "severity", ["severities"])
    );

    setTableFilterValues(
        "#priority-filter",
        getTableFilterParamValues(params, "priority", ["priorities"])
    );
    setTableFilterValues("#alerts-classification-filter", getTableFilterParamValues(params, "classification"));

    setTableFilterValues(
        "#alerts-service-filter",
        getTableFilterParamValues(params, "service_id", ["service_ids"])
    );

    syncInboxSearch(params);

    setSelectValue("#alerts-involvement-filter",
        params.get("involvement")
        || (isAlertBoolQueryParamEnabled(params, "assigned_to_me") ? "assigned" : "")
    );

    $("#shelved-only-filter").prop(
        "checked",
        isAlertBoolQueryParamEnabled(params, "shelved")
    );
    $("#incident-draft-filter").prop("checked", isAlertBoolQueryParamEnabled(params, "incident_draft"));

    alertsCurrentPage = parseInt(params.get("page") || "1", 10) || 1;
    alertsPageSize = parseInt(params.get("page_size") || "25", 10) || 25;

    alertsSortState.column = params.get("sort") || "activity";
    alertsSortState.direction = params.get("order") === "asc" ? "asc" : "desc";
    $("#alerts-sort").val(alertsSortState.column + ":" + alertsSortState.direction);
}

$(document).on("click", "#reload-alerts", function () {
    loadAlerts();
});
const alertFilterSelector = [
    "#status-filter", "#severity-filter", "#priority-filter", "#alerts-classification-filter",
    "#alerts-service-filter", "#alerts-involvement-filter", "#shelved-only-filter", "#incident-draft-filter"
].join(", ");
$(document)
    .off("change.tableFilters", alertFilterSelector)
    .on(
        "change.tableFilters",
        alertFilterSelector,
        function () {
            if (
                typeof isTableFilterSilent === "function"
                && isTableFilterSilent(this)
            ) {
                return;
            }

            if (alertsServiceFilterApplying) {
                return;
            }

            applyInboxFilters();
        }
    );
const labelSuggestions = createAlertLabelSuggestions(document.getElementById("alerts-search"));

function labelModeEnabled() {
    return $("#alerts-label-mode").attr("aria-pressed") === "true";
}

function clearLabelError() {
    $("#alerts-search-error").empty();
    $("#alerts-search").removeAttr("aria-invalid");
}

function setLabelMode(enabled) {
    labelSuggestions.close();
    const search = $("#alerts-search");
    if (enabled) {
        search.attr({
            role: "combobox", "aria-autocomplete": "list", "aria-expanded": "false",
            "aria-controls": "alerts-suggestion-list", autocapitalize: "off", autocorrect: "off"
        });
    } else {
        search.removeAttr("role aria-autocomplete aria-expanded aria-controls autocapitalize autocorrect");
    }
    clearLabelError();
    $("#alerts-label-mode").attr("aria-pressed", String(enabled));
    $("#alerts-search").attr("placeholder", enabled ? "env=prod AND region=eu" : i18n.t("alerts.search.placeholder"));
    $("#alerts-search-help, #alerts-search-apply").prop("hidden", !enabled);
    $("#alerts-search-cancel").prop("hidden", !enabled || (
        inboxSearch.has("search_mode") && $("#alerts-search").val() === inboxSearch.get("search")
    ));
}

function restoreInboxSearch() {
    $("#alerts-search").val(inboxSearch.get("search") || "");
    setLabelMode(inboxSearch.has("search_mode"));
}

function syncInboxSearch(params) {
    // A direct link renders the toolbar before authentication and team selection finish.
    $("#alerts-search, #alerts-label-mode").prop("disabled", false);
    const next = new URLSearchParams();
    for (const key of ["search", "search_mode"]) {
        for (const value of params.getAll(key)) next.append(key, value);
    }
    const scope = AlertFilterState.scope() + ":" + selectedTeamId();
    if (scope !== inboxSearchScope || next.toString() !== inboxSearch.toString()) {
        inboxSearchScope = scope;
        inboxSearch = next;
        restoreInboxSearch();
    }
}

function setInboxTextSearch(value) {
    inboxSearch = new URLSearchParams();
    if (value.trim()) inboxSearch.set("search", value.trim());
    pendingLabelSearch = null;
    if ($("#alerts-search").val() !== value) $("#alerts-search").val(value);
    setLabelMode(false);
}

function showLabelError(xhr, draft) {
    const detail = xhr.responseJSON?.details?.find(item => ["search", "search_mode"].includes(item.field));
    if (xhr.status !== 400 || !detail) return false;
    if (draft !== undefined && $("#alerts-search").val().trim() !== draft) return true;
    const reasons = {
        expected_condition: i18n.t("alerts.search.condition"),
        expected_equals: i18n.t("alerts.search.equals"),
        expected_value: i18n.t("alerts.search.value"),
        expected_closing_parenthesis: i18n.t("alerts.search.parenthesis"),
        invalid_string: i18n.t("alerts.search.string"),
        too_deep: i18n.t("alerts.search.depth"),
        too_many_conditions: i18n.t("alerts.search.limit"),
        unexpected_token: i18n.t("alerts.search.token")
    };
    const reason = detail.type === "string_too_long" ? i18n.t("alerts.search.length")
        : reasons[detail.code] || i18n.t("alerts.search.invalid");
    labelSuggestions.close();
    $("#alerts-search-error").text(detail.position
        ? i18n.t("alerts.search.position", {reason, position: detail.position}) : reason);
    $("#alerts-search-cancel").prop("hidden", false);
    const input = $("#alerts-search").attr("aria-invalid", "true")[0];
    if (draft !== undefined && detail.position) {
        const offset = input.value.length - input.value.trimStart().length
            + Array.from(draft).slice(0, detail.position - 1).join("").length;
        input.focus();
        input.setSelectionRange(offset, offset);
    }
    return true;
}

function applyLabelSearch() {
    labelSuggestions.close();
    const expression = $("#alerts-search").val().trim();
    clearLabelError();
    if (expression) {
        $("#alerts-search-cancel").prop("hidden", false);
        loadAlerts({labelExpression: expression});
    } else {
        setInboxTextSearch("");
        applyInboxFilters();
    }
}

function cancelLabelSearch() {
    if (!alertsLastCheck && inboxSearch.has("search_mode") && $("#alerts-search").is('[aria-invalid="true"]')) {
        setInboxTextSearch("");
        applyInboxFilters();
    } else {
        restoreInboxSearch();
        if (pendingLabelSearch) {
            pendingLabelSearch = null;
            loadAlerts();
        }
    }
    $("#alerts-search").trigger("focus");
}

$(document).on("click", "#alerts-label-mode", function () {
    if (labelModeEnabled()) {
        setInboxTextSearch($("#alerts-search").val());
        applyInboxFilters();
    } else {
        setLabelMode(true);
    }
    $("#alerts-search").trigger("focus");
    if (labelModeEnabled()) labelSuggestions.update();
});
$(document).on("click", "#alerts-search-apply", applyLabelSearch);
$(document).on("click", "#alerts-search-cancel", cancelLabelSearch);
$(document).on("keydown", "#alerts-search", function (event) {
    if (!labelModeEnabled() || event.originalEvent?.isComposing) return;
    if (labelSuggestions.keydown(event)) {
        event.preventDefault();
        return;
    }
    if (event.key === "Enter" || event.key === "Escape") {
        event.preventDefault();
        if (event.key === "Enter") applyLabelSearch();
        else cancelLabelSearch();
    }
});
$(document).on("input", "#alerts-search", function (event) {
    if (labelModeEnabled()) {
        // The native clear button sends an input event without an editing operation.
        if (!this.value && !event.originalEvent?.inputType && inboxSearch.has("search")) {
            applyLabelSearch();
            return;
        }
        clearLabelError();
        $("#alerts-search-cancel").prop("hidden", false);
        if (event.originalEvent?.isComposing) labelSuggestions.close();
        else labelSuggestions.update();
        return;
    }
    setInboxTextSearch(this.value);
    applyInboxFilters();
});
$(document)
    .off("change.alertsPageSize", "#alerts-page-size")
    .on("change.alertsPageSize", "#alerts-page-size", function () {
        alertsPageSize = parseInt(
            $(this).val(),
            10
        ) || 25;

        alertsCurrentPage = 1;

        writeAlertsQueryParams();
        loadAlerts();
    });

$(document)
    .off("click.alertsPrevPage", "#alerts-prev-page")
    .on("click.alertsPrevPage", "#alerts-prev-page", function () {
        if (
            !alertsPagination
            || !alertsPagination.has_prev
        ) {
            return;
        }

        alertsCurrentPage = Math.max(
            1,
            alertsCurrentPage - 1
        );

        writeAlertsQueryParams();
        loadAlerts();
    });

$(document)
    .off("click.alertsNextPage", "#alerts-next-page")
    .on("click.alertsNextPage", "#alerts-next-page", function () {
        if (
            !alertsPagination
            || !alertsPagination.has_next
        ) {
            return;
        }

        alertsCurrentPage += 1;

        writeAlertsQueryParams();
        loadAlerts();
    });
function applyInboxFilters() {
    labelSuggestions.close();
    resetAlertsPagination();
    writeAlertsQueryParams();
    loadAlerts();
}

function setInboxPanel(button, expanded) {
    button.setAttribute("aria-expanded", String(expanded));
    if (!expanded) inboxOrder.settle();
}

$(document).on("click", "#alerts-toggle-filters, #alerts-toggle-actions", function () {
    setInboxPanel(this, this.getAttribute("aria-expanded") !== "true");
});

$(document).on("keydown", ".inbox-toolbar, .alerts-tools", function (event) {
    if (event.key !== "Escape" || event.isDefaultPrevented() || $(event.target).closest(".dropdown-active").length) return;
    const button = this.querySelector('button[aria-expanded="true"]');
    if (!button) return;
    event.preventDefault();
    setInboxPanel(button, false);
    button.focus();
});

$(document).on("click", function (event) {
    if (!$(event.target).closest("#alerts-toggle-actions, #alerts-actions label").length) {
        $("#alerts-toggle-actions").attr("aria-expanded", "false");
    }
});

$(document).on("click", "#alerts-alerts-summary [data-inbox-status]", function () {
    const status = this.dataset.inboxStatus;
    setTableFilterValues("#status-filter", status ? [status] : []);
    applyInboxFilters();
});

$(document).on("click", "#alerts-mine", function () {
    const mine = $("#alerts-involvement-filter").val() === "assigned";
    setSelectValue("#alerts-involvement-filter", mine ? "" : "assigned");
    applyInboxFilters();
});

$(document).on("click", "#alerts-reset-filters", function () {
    $("#alerts-filters select[multiple]").each(function () { setTableFilterValues(this, []); });
    setSelectValue("#alerts-involvement-filter", "");
    setInboxTextSearch("");
    $("#alerts-search").trigger("focus");
    $("#shelved-only-filter, #incident-draft-filter").prop("checked", false);
    applyInboxFilters();
});

$(document).on("change", "#alerts-sort", function () {
    const [column, direction] = this.value.split(":");
    alertsSortState.column = column;
    alertsSortState.direction = direction;
    applyInboxFilters();
});

$(document).on("click", "#alerts-reminders", function () {
    $("#alerts-sort").val("reminders:desc").trigger("change");
});
$(document).on("change", "#alerts-auto-refresh", function () {
    setAlertsAutoRefresh($(this).is(":checked"));
    OpenP1.updateMode();
});
$(document).on("click", "[data-alert-details-tab]", function () {
    setAlertDetailsTab($(this).data("alert-details-tab"));
});
$(document).on("keydown", "[data-alert-details-tab]", function (event) {
    const tabs = $("#alert-details-tabs [role=tab]:visible");
    const index = tabs.index(this);
    const offsets = {
        ArrowLeft: (index + tabs.length - 1) % tabs.length,
        ArrowRight: (index + 1) % tabs.length,
        Home: 0,
        End: tabs.length - 1
    };
    if (!Object.hasOwn(offsets, event.key)) return;
    event.preventDefault();
    const tab = tabs.get(offsets[event.key]);
    tab.focus();
    setAlertDetailsTab(tab.dataset.alertDetailsTab);
});
$(document).on("keydown", "#alert-details-modal", function (event) {
    if (event.key !== "Tab" || event.isDefaultPrevented()) return;
    if (!$(".app-modal.is-open, .modal.is-open").last().is(this)) return;
    const controls = $(this).find("a[href], button, input, select, textarea, summary, [tabindex]")
        .filter(":visible").filter(function () {
            return this.tabIndex >= 0 && !this.disabled && !this.closest("[inert]");
        });
    const first = controls.get(0);
    const last = controls.get(-1);
    if ((event.shiftKey && this.ownerDocument.activeElement === first)
        || (!event.shiftKey && this.ownerDocument.activeElement === last)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
    }
});
$(document).on("click", "#alert-explain-refresh", function () {
    loadAlertExplainForCurrentDetails();
});
$(document).on("click", "#close-alert-details", closeAlertDetailsModal);
$(document).on("click", "#close-alert-details-footer", closeAlertDetailsModal);
$(document).on("click", "#alert-details-modal", function (event) {
    if (event.target === this) {
        closeAlertDetailsModal();
    }
});
// The generic Escape handler would only hide the modal, leaving the detail URL active.
document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (!$(".app-modal.is-open, .modal.is-open").last().is("#alert-details-modal")) return;
    if ($(event.target).closest(".dropdown-active, .select2-container--open, .open-p1-preview[open]").length) return;
    event.preventDefault();
    event.stopPropagation();
    closeAlertDetailsModal();
}, true);
$(document).on("click", "#modal-alert-create-incident", function () {
    if (!currentDetailsAlertId || !currentDetailsAlertCanRespond) {
        return;
    }
    const button = $(this);
    if (window.AppLoading) {
        AppLoading.setButtonLoading(button, true);
    }
    const alertId = currentDetailsAlertId;
    apiPost(
        "/api/alert-groups/" + alertId + "/create-incident",
        {},
        function (incident) {
            if (window.AppLoading) {
                AppLoading.setButtonLoading(button, false);
            }
            if (currentDetailsAlertId !== alertId) return;
            closeAlertDetailsModal({updateUrl: false});
            if (incident && incident.id) {
                navigate("/incidents/" + incident.id, true);
            }
        },
        function (xhr) {
            if (window.AppLoading) {
                AppLoading.setButtonLoading(button, false);
            }
            showApiError(xhr);
        }
    );
});

$(document).on("click", "#modal-alert-ack", function () {
    if (!currentDetailsAlertId) {
        return;
    }
    if (!currentDetailsAlertCanRespond) {
        showAppError(i18n.t("alert_details.permissions.ack"));
        return;
    }

    const button = $(this);
    if (window.AppLoading) {
        AppLoading.setButtonLoading(button, true);
    }

    const alertId = currentDetailsAlertId;
    apiPost("/api/alert-groups/" + alertId + "/acknowledge", {}, function () {
        if (window.AppLoading) {
            AppLoading.setButtonLoading(button, false);
        }
        if (currentDetailsAlertId === alertId) showAlertDetails(alertId);
        loadAlerts();
    }, function (xhr) {
        if (window.AppLoading) {
            AppLoading.setButtonLoading(button, false);
        }
        showApiError(xhr);
    });
});
$(document).on("click", "#modal-alert-shelve", function () {
    if (!currentDetailsAlertId || !currentDetailsAlertCanRespond) {
        return;
    }

    openAlertShelveModal(currentDetailsAlertId, {
        canRespond: currentDetailsAlertCanRespond,
    });
});
// Escape and backdrop dismissal follow the same cleanup path as Cancel.
$("#alert-shelve-modal").on("appmodal:closed", resetAlertShelveContext);
$(document).on("click", "#close-alert-shelve, #cancel-alert-shelve", function () {
    closeAppModal("#alert-shelve-modal");
});
$(document).on("click", "#confirm-alert-shelve", function () {
    if (!currentShelveAlertId || !currentShelveAlertCanRespond) {
        return;
    }

    const button = $(this);
    const targetId = currentShelveAlertId;
    const batch = currentShelveBatch;
    const isBulk = currentShelveBulkMode;
    const onSuccess = currentShelveSuccessCallback;
    const durationSeconds = Number($("#alert-shelve-duration").val() || 3600);
    const reason = String($("#alert-shelve-reason").val() || "").trim();
    const payload = {duration_seconds: durationSeconds, reason: reason || null};

    if (isBulk) {
        closeAppModal("#alert-shelve-modal");
        runAlertGroupBulkAction("shelve", batch, payload);
        return;
    }

    if (window.AppLoading) {
        AppLoading.setButtonLoading(button, true);
    }

    apiPost(
        "/api/alert-groups/" + targetId + "/shelve",
        payload,
        function () {
            if (window.AppLoading) {
                AppLoading.setButtonLoading(button, false);
            }

            closeAppModal("#alert-shelve-modal");

            if (onSuccess) {
                onSuccess(targetId);
                return;
            }

            if (currentDetailsAlertId === targetId) showAlertDetails(targetId);
            loadAlerts();
        },
        function (xhr) {
            if (window.AppLoading) {
                AppLoading.setButtonLoading(button, false);
            }
            showApiError(xhr);
        }
    );
});
$(document).on("click", "#modal-alert-unshelve", function () {
    if (!currentDetailsAlertId || !currentDetailsAlertCanRespond) {
        return;
    }

    const button = $(this);
    if (window.AppLoading) {
        AppLoading.setButtonLoading(button, true);
    }

    const alertId = currentDetailsAlertId;
    apiPost("/api/alert-groups/" + alertId + "/unshelve", {}, function () {
        if (window.AppLoading) {
            AppLoading.setButtonLoading(button, false);
        }
        if (currentDetailsAlertId === alertId) showAlertDetails(alertId);
        loadAlerts();
    }, function (xhr) {
        if (window.AppLoading) {
            AppLoading.setButtonLoading(button, false);
        }
        showApiError(xhr);
    });
});
$(document).on("click", "#modal-alert-resolve", function () {
    if (!currentDetailsAlertId) {
        return;
    }
    if (!currentDetailsAlertCanRespond) {
        showAppError(i18n.t("alert_details.permissions.resolve"));
        return;
    }

    const button = $(this);
    if (window.AppLoading) {
        AppLoading.setButtonLoading(button, true);
    }

    const alertId = currentDetailsAlertId;
    apiPost("/api/alert-groups/" + alertId + "/resolve", {}, function () {
        if (window.AppLoading) {
            AppLoading.setButtonLoading(button, false);
        }
        if (currentDetailsAlertId === alertId) showAlertDetails(alertId);
        loadAlerts();
    }, function (xhr) {
        if (window.AppLoading) {
            AppLoading.setButtonLoading(button, false);
        }
        if (currentDetailsAlertId !== alertId) return;
        if (xhr.responseJSON?.error === "classification_required") {
            setAlertDetailsTab("summary");
            const section = $("#alert-review");
            const edit = section.find("[data-review-edit]:visible");
            if (edit.length) {
                if (edit.attr("aria-expanded") !== "true") edit.trigger("click");
                section.find("[data-review-error]").text(i18n.t("alert_details.review.before_resolve")).removeClass("is-hidden");
                section[0].scrollIntoView({block: "center"});
                return;
            }
        }
        showApiError(xhr);
    });
});
function loadAlertServiceFilter(callback) {
    alertsServiceFilterApplying = true;
    const params = new URLSearchParams(getAlertsQueryStringForApply());
    loadTableServiceFilter(
        "#alerts-service-filter",
        getTableFilterParamValues(params, "service_id", ["service_ids"]),
        function (error) {
            alertsServiceFilterApplying = false;
            callback(error);
        }
    );
}
// The router handles Back, including alert detail sync and a single inbox refresh.
initTableMultiSelects(document);
loadManualIncidentPermissions();

$(document).on("click", "#alerts-select-page", function (event) {
    event.stopPropagation();
});

function displayedAlertGroupIds() {
    return $("#alerts-table .alerts-group-select").map(function () {
        return Number(this.dataset.alertGroupId);
    }).get();
}

$(document).on("change", "#alerts-select-page", function (event) {
    event.stopPropagation();

    const checked = $(this).is(":checked");
    const ids = displayedAlertGroupIds();

    ids.forEach(function (id) {
        if (checked) {
            selectedAlertGroupIds.add(Number(id));
        } else {
            selectedAlertGroupIds.delete(Number(id));
        }
    });

    $("#alerts-table .alerts-group-select").prop("checked", checked);
    renderAlertsBulkActions();
});

$(document).on("click", "#alerts-clear-selection", function () {
    clearAlertGroupSelection();
});


$(document).on("click", "#alerts-ack-selected", function () {
    bulkUpdateSelectedAlertGroups("ack");
});

$(document).on("click", "#alerts-shelve-selected", function () {
    bulkShelveSelectedAlertGroups();
});

$(document).on("click", "#alerts-unshelve-selected", function () {
    bulkUnshelveSelectedAlertGroups();
});

$(document).on("click", "#alerts-resolve-selected", function () {
    bulkUpdateSelectedAlertGroups("resolve");
});

$(document).on("click", "#alerts-merge-selected", function () {
    mergeSelectedAlertGroups();
});

// A confirmation belongs to one query and one exact set of eligible targets.
function alertBatch(action, ids) {
    return {
        action, ids,
        version: alertSelectionVersion,
        selection: alertsLastCheck?.selection,
        target: action === "merge" ? alertGroupTargetIdFromSelection() : null
    };
}

function isCurrentAlertBatch(batch) {
    return !pendingLabelSearch && batch && batch.version === alertSelectionVersion && alertsLastCheck
        && AlertFilterState.isActive("alerts") && batch.selection === alertsLastCheck.selection
        && batch.selection === inboxSelection() && !$("#alerts-freshness").is("[data-unavailable]")
        && !$("#alerts-inbox-panel").hasClass("is-hidden");
}

function alertBatchMatches(batch) {
    if (!isCurrentAlertBatch(batch)) return false;
    const merge = batch.action === "merge";
    const groups = merge ? selectedAlertGroups() : selectedAlertGroupsForBulkAction(batch.action);
    if (merge && (!canMergeSelectedGroups(groups) || batch.target !== alertGroupTargetIdFromSelection())) {
        return false;
    }
    const ids = new Set(groups.map(group => Number(group.id)));
    return ids.size === batch.ids.length && batch.ids.every(id => ids.has(id));
}

function confirmAlertBatch(batch, options, submit) {
    pendingAlertBatch = batch;
    batch.confirmation = showAppConfirm(options);
    batch.confirmation.always(() => {
        if (pendingAlertBatch === batch) pendingAlertBatch = null;
    }).done(submit);
}

function dismissPendingAlertBatch() {
    if (currentShelveBatch) {
        closeAppModal("#alert-shelve-modal");
    }
    if (pendingAlertBatch && $("#app-dialog-modal").data("appDialogResult") === pendingAlertBatch.confirmation) {
        $("#app-dialog-cancel").trigger("click");
    }
    pendingAlertBatch = null;
}

function checkPendingAlertBatch() {
    const batch = pendingAlertBatch || currentShelveBatch;
    if (!batch || alertBatchMatches(batch)) return;
    dismissPendingAlertBatch();
    $("#alerts-bulk-results").text(i18n.t("alerts.bulk.ineligible"));
}

function startAlertBatch(batch) {
    if (alertBulkBusy) return false;
    if (!alertBatchMatches(batch)) {
        showAppError(i18n.t("alerts.bulk.ineligible"));
        return false;
    }
    alertBulkBusy = true;
    $("#alerts-bulk-results").empty();
    renderAlertsBulkActions();
    return true;
}

function finishAlertBatch(batch, failures) {
    alertBulkBusy = false;
    if (!isCurrentAlertBatch(batch)) {
        if (batch.version === alertSelectionVersion) $("#alerts-bulk-results").empty();
        if (!$("#alerts-freshness").is("[data-unavailable]")) renderAlertsBulkActions();
        return;
    }
    const results = $("#alerts-bulk-results").empty();
    if (failures.length) {
        const list = $("<ul>");
        failures.forEach(({id, message}) => list.append($("<li>").text("#" + id + " · " + message)));
        results.append(
            $("<strong>").text(i18n.t("alerts.bulk.failed", {count: failures.length, total: batch.ids.length})),
            list,
            $("<button>").attr("type", "button").addClass("btn btn-secondary btn-small")
                .text(i18n.t("common.close")).on("click", () => results.empty())
        );
    }
    $("#alerts-table .alerts-group-select").each(function () {
        this.checked = selectedAlertGroupIds.has(Number(this.dataset.alertGroupId));
    });
    renderAlertsBulkActions();
    loadAlerts();
}

function runAlertGroupBulkAction(action, batch, payload = {}) {
    if (!startAlertBatch(batch)) return;
    const queue = batch.ids.slice();
    const failures = [];
    const endpoint = action === "ack" ? "acknowledge" : action;

    function next() {
        if (!queue.length || !isCurrentAlertBatch(batch)) {
            finishAlertBatch(batch, failures);
            return;
        }
        $("#alerts-bulk-results").text(i18n.t("alerts.bulk.progress", {
            count: batch.ids.length - queue.length, total: batch.ids.length
        }));
        const id = queue.shift();
        const eligible = selectedAlertGroupsForBulkAction(action).some(group => Number(group.id) === id);
        if (!eligible) {
            failures.push({id, message: i18n.t("alerts.bulk.ineligible")});
            next();
            return;
        }
        apiPost("/api/alert-groups/" + id + "/" + endpoint, payload, function () {
            if (isCurrentAlertBatch(batch)) selectedAlertGroupIds.delete(id);
            next();
        }, function (xhr) {
            if (!isCurrentAlertBatch(batch)) {
                finishAlertBatch(batch, failures);
                return;
            }
            if (xhr.status === 401) {
                alertBulkBusy = false;
                invalidateAlertsAccess();
                showApiError(xhr);
                return;
            }
            failures.push({id, message: getApiErrorMessage(xhr)});
            if (xhr.status === 403) {
                // A denied write may affect just this group. Stop sending,
                // report the unsent IDs and revalidate the rest with a read.
                selectedAlertGroupIds.delete(id);
                for (const remaining of queue) {
                    failures.push({id: remaining, message: i18n.t("alerts.bulk.ineligible")});
                }
                finishAlertBatch(batch, failures);
                return;
            }
            next();
        });
    }

    next();
}

function bulkShelveSelectedAlertGroups() {
    const candidates = selectedAlertGroupsForBulkAction("shelve");
    const ids = candidates.map(function (alert) {
        return Number(alert.id);
    }).filter(Boolean);

    if (!ids.length) {
        showAppError(i18n.t("alerts.bulk.shelve_required"));
        return;
    }

    currentShelveAlertId = ids[0];
    currentShelveBatch = alertBatch("shelve", ids);
    currentShelveAlertCanRespond = true;
    currentShelveBulkMode = true;
    currentShelveSuccessCallback = null;
    configureAlertShelveModal(true, ids.length);
    $("#alert-shelve-duration").val("3600");
    $("#alert-shelve-reason").val("");
    openAppModal("#alert-shelve-modal");
}

function bulkUnshelveSelectedAlertGroups() {
    const candidates = selectedAlertGroupsForBulkAction("unshelve");
    const ids = candidates.map(function (alert) {
        return Number(alert.id);
    }).filter(Boolean);

    if (!ids.length) {
        showAppError(i18n.t("alerts.bulk.unshelve_required"));
        return;
    }

    const batch = alertBatch("unshelve", ids);
    confirmAlertBatch(batch, {
        title: i18n.t("alerts.bulk.unshelve_title"),
        message: i18n.t("alert_details.bulk.message", {
            action: i18n.t("alerts.bulk.unshelve_action"),
            count: ids.length
        }),
        confirmText: i18n.t("alerts.bulk.unshelve_confirm"),
        confirmClass: "btn-warning"
    }, function () {
        runAlertGroupBulkAction("unshelve", batch);
    });
}

function bulkUpdateSelectedAlertGroups(action) {
    const candidates = selectedAlertGroupsForBulkAction(action);
    const ids = candidates.map(function (alert) {
        return Number(alert.id);
    }).filter(Boolean);

    if (!ids.length) {
        showAppError(
            action === "ack"
                ? i18n.t("alert_details.bulk.ack_required")
                : i18n.t("alert_details.bulk.resolve_required")
        );
        return;
    }

    const label = action === "ack" ? i18n.t("alert_details.bulk.ack_action") : i18n.t("alert_details.bulk.resolve_action");
    const title = action === "ack" ? i18n.t("alert_details.bulk.ack_title") : i18n.t("alert_details.bulk.resolve_title");
    const confirmText = action === "ack" ? i18n.t("alert_details.bulk.ack_confirm") : i18n.t("alert_details.bulk.resolve_confirm");
    const message = i18n.t("alert_details.bulk.message", {action: label, count: ids.length});

    const batch = alertBatch(action, ids);
    confirmAlertBatch(batch, {
        title: title,
        message: message,
        confirmText: confirmText,
        confirmClass: action === "ack" ? "btn-warning" : "btn-resolve"
    }, function () {
        runAlertGroupBulkAction(action, batch);
    });
}

function mergeSelectedAlertGroups() {
    const ids = Array.from(selectedAlertGroupIds).map(Number).filter(Boolean);

    if (ids.length < 2) {
        showAppError(i18n.t("alert_details.merge.minimum"));
        return;
    }

    const targetId = alertGroupTargetIdFromSelection();

    if (!targetId) {
        showAppError(i18n.t("alert_details.merge.no_target"));
        return;
    }

    const sourceIds = ids.filter(function (id) {
        return id !== targetId;
    });

    const target = alertsCache.find(function (item) {
        return Number(item.id) === Number(targetId);
    });

    const message = [
        i18n.t("alert_details.merge.target_group", {id: targetId}),
        target && target.title ? i18n.t("alert_details.merge.target", {title: target.title}) : null,
        i18n.t("alert_details.merge.children"),
    ].filter(Boolean).join("\n\n");

    const batch = alertBatch("merge", ids);
    confirmAlertBatch(batch, {
        title: i18n.t("alert_details.merge.title"),
        message: message,
        confirmText: i18n.t("alert_details.merge.confirm"),
        confirmClass: "btn-warning"
    }, function () {
        if (!startAlertBatch(batch)) return;
        apiPost("/api/alert-groups/" + targetId + "/merge", {
            source_group_ids: sourceIds,
            reason: i18n.t("alert_details.merge.reason")
        }, function () {
            if (isCurrentAlertBatch(batch)) selectedAlertGroupIds.clear();
            finishAlertBatch(batch, []);
        }, function (xhr) {
            if (isCurrentAlertBatch(batch) && xhr.status === 401) {
                alertBulkBusy = false;
                invalidateAlertsAccess();
                showApiError(xhr);
                return;
            }
            if (isCurrentAlertBatch(batch) && xhr.status === 403) selectedAlertGroupIds.clear();
            const message = getApiErrorMessage(xhr);
            finishAlertBatch(batch, ids.map(id => ({id, message})));
        });
    });
}
function openAlertExplainLookupModal() {
    $("#alert-explain-trace-id").val("");
    $("#alert-explain-lookup-error").addClass("is-hidden").text("");
    $("#alert-explain-lookup-modal").show();
    $("#alert-explain-trace-id").trigger("focus");
}

function closeAlertExplainLookupModal() {
    $("#alert-explain-lookup-modal").hide();
}

function showAlertExplainLookupError(message) {
    $("#alert-explain-lookup-error")
        .removeClass("is-hidden")
        .text(message || i18n.t("alert_details.trace.open_failed"));
}

function openAlertDetailsForTrace(traceId) {
    if (!traceId) {
        showAlertExplainLookupError(i18n.t("alert_details.trace.required"));
        return;
    }

    const generation = ++explainLoadGeneration;
    $.getJSON(`/api/alert-groups/explain/${encodeURIComponent(traceId)}`)
        .done((trace) => {
            if (generation !== explainLoadGeneration) return;
            closeAlertExplainLookupModal();

            const modal = alertDetailsModal();

            ++alertDetailsRequest;
            currentDetailsAlertId = trace.group_id || null;
            resetAlertDrawerContent(modal);
            currentDetailsActiveTab = "explain";
            pinnedExplainTraceId = trace.trace_id;
            modal.find("#alert-details-title").text(i18n.t("alert_details.trace.details_title"));
            modal.find("#alert-details-subtitle").text(
                trace.group_id
                    ? `Alert group #${trace.group_id}`
                    : i18n.t("alert_details.trace.no_group")
            );


            renderAlertExplainSummary(trace);
            renderAlertExplainSteps(trace.steps || []);

            openAlertDetailsModal();
            setAlertDetailsTab("explain");

            const url = new URL(window.location.href);
            url.searchParams.delete("trace_id");
            url.searchParams.delete("explain_trace_id");
            window.history.replaceState({}, document.title, url.toString());
        })
        .fail((xhr) => {
            if (generation !== explainLoadGeneration) return;
            const payload = xhr.responseJSON || {};
            showAlertExplainLookupError(
                payload.message || i18n.t("alert_details.trace.not_found")
            );
        });
}
$(document).on("click", "#open-alert-explain-trace", function () {
    openAlertExplainLookupModal();
});

$(document).on("click", "[data-alert-explain-lookup-close]", function () {
    closeAlertExplainLookupModal();
});

$(document).on("click", "#alert-explain-lookup-submit", function () {
    openAlertDetailsForTrace(
        $.trim($("#alert-explain-trace-id").val())
    );
});

$(document).on("keydown", "#alert-explain-trace-id", function (event) {
    if (event.key === "Enter") {
        event.preventDefault();

        openAlertDetailsForTrace(
            $.trim($("#alert-explain-trace-id").val())
        );
    }
});
function showManualIncidentError(message) {
    $("#manual-incident-error")
        .removeClass("is-hidden")
        .text(message || i18n.t("alert_details.manual.failed"));
}

function clearManualIncidentError() {
    $("#manual-incident-error")
        .addClass("is-hidden")
        .text("");
}

function selectedManualIncidentTeamId() {
    const value = $("#manual-incident-team").val();

    if (!value) {
        return null;
    }

    return Number(value) || null;
}

function renderManualIncidentTeamOptions() {
    const select = $("#manual-incident-team");

    select.empty();

    const allowedTeams = manualIncidentTeams.filter(canCreateManualIncidentForTeam);

    if (!allowedTeams.length) {
        select.append(
            $("<option>")
                .attr("value", "")
                .text(i18n.t("alert_details.manual.no_teams"))
        );
        select.prop("disabled", true);
        return;
    }

    select.prop("disabled", false);

    select.append(
        $("<option>")
            .attr("value", "")
            .text(i18n.t("alert_details.manual.select_team"))
    );

    allowedTeams.forEach(function (team) {
        select.append(
            $("<option>")
                .attr("value", team.id)
                .text(team.name || team.slug || i18n.t("alert_details.entity.team_number", {id: team.id}))
        );
    });

    const activeTeamId = (
        typeof selectedTeamId === "function"
        && selectedTeamId()
    )
        ? Number(selectedTeamId())
        : null;

    if (
        activeTeamId
        && allowedTeams.some(function (team) {
            return Number(team.id) === Number(activeTeamId);
        })
    ) {
        select.val(String(activeTeamId));
    } else if (allowedTeams.length === 1) {
        select.val(String(allowedTeams[0].id));
    }
}

function renderManualIncidentPriorityOptions() {
    const select = $("#manual-incident-priority");

    select.empty();

    select.append(
        $("<option>")
            .attr("value", "")
            .text(i18n.t("alert_details.priority.automatic"))
    );

    manualIncidentPriorities
        .filter(function (priority) {
            return priority.enabled !== false;
        })
        .forEach(function (priority) {
            const slug = priority.slug || "";
            const label = [
                slug ? String(slug).toUpperCase() : null,
                priority.name || null
            ].filter(Boolean).join(" ");

            select.append(
                $("<option>")
                    .attr("value", slug)
                    .text(label || slug || i18n.t("alert_details.form.priority"))
            );
        });
}

function renderManualIncidentServiceOptions() {
    const select = $("#manual-incident-service");

    select.empty();

    select.append(
        $("<option>")
            .attr("value", "")
            .text(i18n.t("alert_details.manual.no_service"))
    );

    manualIncidentServices
        .filter(function (service) {
            return service.enabled !== false;
        })
        .forEach(function (service) {
            select.append(
                $("<option>")
                    .attr("value", service.id)
                    .text(service.name || service.slug || i18n.t("alert_details.entity.service_number", {id: service.id}))
            );
        });
}

function loadManualIncidentTeams(callback) {
    apiGet("/api/teams", function (response) {
        manualIncidentTeams = asArray(response && response.items ? response.items : response);
        renderManualIncidentTeamOptions();

        if (typeof callback === "function") {
            callback();
        }
    });
}

function loadManualIncidentPriorities(callback) {
    apiGet("/api/alert-groups/priorities", function (response) {
        manualIncidentPriorities = asArray(response);
        renderManualIncidentPriorityOptions();

        if (typeof callback === "function") {
            callback();
        }
    });
}

function loadManualIncidentServices(teamId, callback) {
    manualIncidentServices = [];
    renderManualIncidentServiceOptions();

    if (!teamId) {
        if (typeof callback === "function") {
            callback();
        }
        return;
    }

    apiGet("/api/services?team_id=" + encodeURIComponent(teamId), function (response) {
        manualIncidentServices = asArray(response && response.items ? response.items : response);
        renderManualIncidentServiceOptions();

        if (typeof callback === "function") {
            callback();
        }
    });
}

function resetManualIncidentForm() {
    clearManualIncidentError();

    $("#manual-incident-title").val("");
    $("#manual-incident-message").val("");
    $("#manual-incident-severity").val("critical");
    $("#manual-incident-priority").val("");
    $("#manual-incident-notify").prop("checked", true);
    $("#manual-incident-service").empty().append(
        $("<option>")
            .attr("value", "")
            .text(i18n.t("alert_details.manual.no_service"))
    );
}

function openManualIncidentModal() {
    resetManualIncidentForm();

    loadManualIncidentTeams(function () {
        loadManualIncidentPriorities(function () {
            loadManualIncidentServices(selectedManualIncidentTeamId(), function () {
                openAppModal("#manual-incident-modal");
                $("#manual-incident-title").trigger("focus");
            });
        });
    });
}

function validateManualIncidentPayload(payload) {
    if (!payload.team_id) {
        return i18n.t("alert_details.manual.select_team_error");
    }

    if (!payload.title) {
        return i18n.t("alert_details.manual.title_required");
    }

    const team = manualIncidentTeams.find(function (item) {
        return Number(item.id) === Number(payload.team_id);
    });

    if (!canCreateManualIncidentForTeam(team)) {
        return i18n.t("alert_details.manual.permission");
    }

    return null;
}

function collectManualIncidentPayload() {
    const serviceValue = $("#manual-incident-service").val();
    const priorityValue = $("#manual-incident-priority").val();

    return {
        team_id: selectedManualIncidentTeamId(),
        service_id: serviceValue ? Number(serviceValue) : null,
        title: $.trim($("#manual-incident-title").val()),
        message: $.trim($("#manual-incident-message").val()),
        severity: $("#manual-incident-severity").val() || "critical",
        priority: priorityValue || null,
        notify: $("#manual-incident-notify").is(":checked")
    };
}

function saveManualIncident() {
    clearManualIncidentError();

    const payload = collectManualIncidentPayload();
    const validationError = validateManualIncidentPayload(payload);

    if (validationError) {
        showManualIncidentError(validationError);
        return;
    }

    apiPost("/api/alert-groups", payload, function (incident) {
        closeAppModal("#manual-incident-modal");

        if (incident && incident.id) {
            openAlertDetailsPage(incident.id);
            loadAlerts();
            return;
        }

        loadAlerts();
    });
}
$(document).on("click", "#open-manual-incident-modal", function () {
    openManualIncidentModal();
});

$(document).on("click", "#close-manual-incident-modal", function () {
    closeAppModal("#manual-incident-modal");
});

$(document).on("click", "#manual-incident-modal", function (event) {
    if (event.target === this) {
        closeAppModal("#manual-incident-modal");
    }
});

$(document).on("keydown", function (event) {
    if (
        event.key === "Escape"
        && $("#manual-incident-modal").hasClass("is-open")
    ) {
        closeAppModal("#manual-incident-modal");
    }
});

$(document).on("click", "#reset-manual-incident-form", function () {
    resetManualIncidentForm();
});

$(document).on("click", "#save-manual-incident", function () {
    saveManualIncident();
});

$(document).on("keydown", "#manual-incident-title, #manual-incident-message", function (event) {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        saveManualIncident();
    }
});

function canCreateManualIncidentForTeam(team) {
    const permissions = (team && team.permissions) || {};

    return Boolean(permissions.can_create_manual_alert_group);
}

function loadManualIncidentPermissions(callback) {
    apiGet("/api/teams", function (response) {
        manualIncidentTeams = asArray(
            response && response.items ? response.items : response
        );

        manualIncidentPermissionsLoaded = true;
        renderManualIncidentCreateButton();

        if (typeof callback === "function") {
            callback();
        }
    });
}

function userCanCreateManualIncident() {
    return manualIncidentTeams.some(canCreateManualIncidentForTeam);
}

function renderManualIncidentCreateButton() {
    const button = $("#open-manual-incident-modal");

    if (!button.length) {
        return;
    }

    button.toggleClass(
        "is-hidden",
        !manualIncidentPermissionsLoaded || !userCanCreateManualIncident()
    );
}
