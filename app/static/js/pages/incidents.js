let incidentsCurrentPage = 1;
let incidentsPageSize = 25;
let incidentsPagination = {page: 1, pages: 0, total: 0};
let incidentsLoadGeneration = 0;
let incidentDetailsGeneration = 0;
let incidentDetailsRequestedId = null;
let incidentsSearchTimer = null;
let incidentsTeams = [];
let incidentsPriorities = [];
let currentIncident = null;
let currentIncidentLinks = [];
let currentIncidentEvents = [];
let incidentDetailsScope = "";
let incidentLinksGeneration = 0;
let incidentEventsGeneration = 0;
const incidentDrafts = new Map();
const incidentResolutionFields = {
    root_cause: "#incident-root-cause",
    resolution_summary: "#incident-resolution-summary",
};

const INCIDENT_ACTIVE_STATUSES = ["declared", "investigating", "identified", "monitoring"];
const INCIDENT_STATUSES = ["declared", "investigating", "identified", "monitoring", "resolved", "closed", "cancelled"];

function incidentAsArray(value) {
    if (Array.isArray(value)) {
        return value;
    }
    if (value && Array.isArray(value.items)) {
        return value.items;
    }
    return [];
}

function incidentCanRespond(incident) {
    const permissions = (incident && incident.permissions) || {};
    return Boolean(permissions.can_respond && !incident.merged_into_id);
}

function incidentCanCreateForTeam(team) {
    const permissions = (team && team.permissions) || {};
    return Boolean(
        permissions.can_create_incident
        || permissions.can_create_manual_alert_group
    );
}

function incidentStatusLabel(status) {
    return i18n.t("incidents.status." + String(status || "declared"), {}, status || "-");
}

function incidentStatusPill(status) {
    const icons = {
        declared: "fa-circle-exclamation", investigating: "fa-magnifying-glass",
        identified: "fa-crosshairs", monitoring: "fa-eye", resolved: "fa-check",
        cancelled: "fa-ban", closed: "fa-lock",
    };
    return $("<span>")
        .addClass("incident-status-pill")
        .toggleClass("is-resolved", status === "resolved")
        .toggleClass("is-closed", status === "closed")
        .toggleClass("is-cancelled", status === "cancelled")
        .text(incidentStatusLabel(status))
        .prepend($("<i>").addClass("fa-solid " + (icons[status] || "fa-circle")).attr("aria-hidden", "true"));
}

function incidentPriorityBadge(priority) {
    const slug = String(priority || "p3").toLowerCase();
    const cls = typeof priorityBadgeClass === "function"
        ? priorityBadgeClass({priority_slug: slug})
        : "badge-info";
    return makeAlertBadge(slug.toUpperCase(), cls).addClass("ir-priority").attr("data-priority", slug);
}

function incidentSelectedTeamId() {
    if (typeof selectedTeamId !== "function") {
        return null;
    }
    const value = selectedTeamId();
    return value ? Number(value) : null;
}

function incidentListParams() {
    const params = new URLSearchParams();
    const teamId = incidentSelectedTeamId();
    const status = $("#incidents-status-filter").val();
    const search = $.trim($("#incidents-search").val() || "");

    params.set("page", incidentsCurrentPage);
    params.set("page_size", incidentsPageSize);
    if (teamId) {
        params.set("team_id", teamId);
    }
    if (status) {
        params.set("status", status);
    }
    if (search) {
        params.set("search", search);
    }
    return params;
}

function loadIncidents() {
    clearTimeout(incidentsSearchTimer);
    const generation = ++incidentsLoadGeneration;
    if (incidentIdFromLocation()) {
        OpenP1.refresh();
        syncIncidentDetailsFromUrl();
        return;
    }
    restoreIncidentListFilters();
    const params = incidentListParams();

    if (window.AppLoading) {
        AppLoading.showTableSkeleton("#incidents-table-body", {columns: 9, rows: 6});
    }

    apiGet("/api/incidents?" + params.toString(), function (response) {
        if (generation !== incidentsLoadGeneration) {
            return;
        }
        const items = incidentAsArray(response);
        incidentsPagination = response.pagination || {page: 1, pages: 0, total: items.length};
        incidentsPageSize = Number(incidentsPagination.page_size || incidentsPageSize || 25);
        renderIncidentsTable(items);
        renderIncidentsPagination();
        restoreIncidentListPosition();
        loadIncidentsSummary(generation);
        loadIncidentCreatePermissions();
        syncIncidentDetailsFromUrl();
    }, function (xhr) {
        if (generation !== incidentsLoadGeneration) {
            return;
        }
        $("#incidents-table-body").empty().append(
            $("<tr>").append(
                $("<td>")
                    .attr("colspan", 9)
                    .addClass("empty-table-cell")
                    .text(i18n.t("incidents.empty.failed"))
            )
        );
        ["total", "active", "resolved", "closed"].forEach(function (name) {
            $("#incidents-summary-" + name).text("—");
        });
        showApiError(xhr);
    });
}

function loadIncidentsSummary(generation) {
    // Every summary counter uses the same team scope, independently of list
    // search/status filters and pagination. Never subtract unfiltered counts
    // from a filtered list total.
    const base = new URLSearchParams({page: "1", page_size: "1"});
    const teamId = incidentSelectedTeamId();
    if (teamId) { base.set("team_id", teamId); }

    const statuses = ["total", "resolved", "closed", "cancelled"];
    const counts = {};
    let pending = statuses.length;
    let failed = false;
    ["total", "active", "resolved", "closed"].forEach(function (name) {
        $("#incidents-summary-" + name).text("—");
    });

    function finish() {
        if (generation !== incidentsLoadGeneration) { return; }
        pending -= 1;
        if (pending !== 0 || failed) { return; }
        $("#incidents-summary-total").text(counts.total);
        $("#incidents-summary-active").text(Math.max(
            counts.total - counts.resolved - counts.closed - counts.cancelled, 0
        ));
        $("#incidents-summary-resolved").text(counts.resolved);
        $("#incidents-summary-closed").text(counts.closed);
    }

    statuses.forEach(function (status) {
        const params = new URLSearchParams(base.toString());
        if (status !== "total") { params.set("status", status); }
        apiGet("/api/incidents?" + params.toString(), function (response) {
            if (generation !== incidentsLoadGeneration) { return; }
            counts[status] = Number((response.pagination || {}).total || 0);
            finish();
        }, function () {
            failed = true;
            finish();
        });
    });
}

function renderIncidentsTable(items) {
    const body = $("#incidents-table-body");
    body.empty();

    if (!items.length) {
        body.append(
            $("<tr>").append(
                $("<td>")
                    .attr("colspan", 9)
                    .addClass("empty-table-cell")
                    .text(i18n.t("incidents.empty.none"))
            )
        );
        return;
    }

    items.forEach(function (incident) {
        const row = $("<tr>").attr("data-incident-id", incident.id);
        row.append(
            $("<td>").append(
                $("<a>")
                    .attr("href", buildIncidentDetailsUrl(incident.id))
                    .attr("title", i18n.t("incidents.actions.open"))
                    .addClass("alerts-id-link")
                    .text("#" + incident.id)
                    .on("click", function (event) {
                        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
                        event.preventDefault();
                        openIncidentDetailsPage(incident.id);
                    })
            )
        );
        row.append($("<td>").append(incidentStatusPill(incident.workflow_status)));
        row.append(
            $("<td>").append(
                $("<button>")
                    .attr("type", "button")
                    .addClass("incident-title-button")
                    .text(incident.title || "-")
                    .on("click", function () {
                        openIncidentDetailsPage(incident.id);
                    })
            )
        );
        row.append($("<td>").append(incidentPriorityBadge(incident.priority)));
        row.append($("<td>").text(incident.team_name || incident.team_slug || "-"));
        row.append($("<td>").text(incident.service_name || incident.service_slug || "-"));
        row.append($("<td>").append(UserAppearance.label(incident.assignee,
            incident.assignee ? incidentUserLabel(incident.assignee) : i18n.t("incidents.labels.unassigned"))));
        row.append($("<td>").text(formatDateTimeMinutes(incident.updated_at)));
        row.append(
            $("<td>")
                .addClass("actions-cell")
                .append(
                    $("<button>")
                        .attr("type", "button")
                        .addClass("btn btn-small")
                        .text(i18n.t("incidents.actions.open"))
                        .on("click", function () {
                            openIncidentDetailsPage(incident.id);
                        })
                )
        );
        body.append(row);
    });
}

function renderIncidentsPagination() {
    const page = Number(incidentsPagination.page || incidentsCurrentPage || 1);
    const pages = Number(incidentsPagination.pages || 0);
    const total = Number(incidentsPagination.total || 0);
    incidentsCurrentPage = page;

    $("#incidents-list-subtitle").text(
        i18n.t("incidents.pagination.total", {count: total})
    );
    $("#incidents-page-size").val(String(incidentsPageSize));
    $("#incidents-pagination-page").text(
        pages
            ? i18n.t("incidents.pagination.page", {page: page, pages: pages})
            : ""
    );
    $("#incidents-prev-page").prop("disabled", page <= 1);
    $("#incidents-next-page").prop("disabled", !pages || page >= pages);
}

function loadIncidentCreatePermissions() {
    apiGet("/api/teams", function (response) {
        incidentsTeams = incidentAsArray(response);
        $("#open-incident-create-modal").toggleClass(
            "is-hidden",
            !incidentsTeams.some(incidentCanCreateForTeam)
        );
    });
}

function loadIncidentPriorities(callback) {
    apiGet("/api/incidents/priorities", function (items) {
        incidentsPriorities = incidentAsArray(items);
        if (typeof callback === "function") {
            callback(incidentsPriorities);
        }
    });
}

function renderIncidentCreateTeamOptions() {
    const select = $("#incident-create-team");
    const teams = incidentsTeams.filter(incidentCanCreateForTeam);
    select.empty().append(
        $("<option>").val("").text(i18n.t("incidents.form.select_team"))
    );
    teams.forEach(function (team) {
        select.append(
            $("<option>").val(team.id).text(team.name || team.slug || ("#" + team.id))
        );
    });
    const selected = incidentSelectedTeamId();
    if (selected && teams.some(function (team) { return Number(team.id) === selected; })) {
        select.val(String(selected));
    } else if (teams.length === 1) {
        select.val(String(teams[0].id));
    }
}

function renderIncidentPriorityOptions(selectSelector, selectedPriority) {
    const select = $(selectSelector);
    select.empty();
    incidentsPriorities
        .filter(function (priority) { return priority.enabled !== false; })
        .forEach(function (priority) {
            select.append(
                $("<option>")
                    .val(priority.slug)
                    .text(String(priority.slug || "").toUpperCase() + (priority.name ? " — " + priority.name : ""))
            );
        });
    select.val(selectedPriority || "p3");
}

function incidentPeopleGroups(onCall, members, excludedIds = []) {
    const seen = new Set(excludedIds);
    return [onCall, members].map(people => people.filter(person => {
        if (!person || seen.has(person.id)) { return false; }
        seen.add(person.id);
        return true;
    }));
}

function fillIncidentAssignees(select, onCall, members) {
    select.empty().append($("<option>").val("").text(i18n.t("incidents.labels.unassigned")));
    const groups = incidentPeopleGroups(onCall, members);
    const showGroups = groups.every(people => people.length > 0);
    groups.forEach(function (people, index) {
        const label = index === 0 ? "incidents.assignment.on_call" : "incidents.assignment.others";
        const target = showGroups ? $("<optgroup>").attr("label", i18n.t(label)).appendTo(select) : select;
        people.forEach(person => target.append($("<option>").val(person.id).text(incidentUserLabel(person))));
    });
}

function participantDuty(incident, role, keepSelection) {
    const options = incident.assignmentOptions;
    const select = $("#incident-participant-duty");
    const duties = options.duties.filter(duty => duty.team_id === incident.team_id || role === "commander");
    const selected = keepSelection ? select.val() : options.default_duties[role];
    const teams = new Map();
    select.empty();
    $("#incident-duty-field").toggleClass("is-hidden", !duties.length);
    if (!selected) {
        select.append($("<option>").val("").text(i18n.t("shared.coordinator.none")).prop("disabled", true));
    }
    const severalTeams = new Set(duties.map(duty => duty.team_id)).size > 1;
    for (const duty of duties) {
        if (!teams.has(duty.team_id)) {
            teams.set(duty.team_id, severalTeams
                ? $("<optgroup>").attr("label", duty.team_name).appendTo(select) : select);
        }
        teams.get(duty.team_id).append($("<option>").val(duty.id).text(rotationRoleLabel(duty.slug, duty.name)));
    }
    select.val(selected || "").prop("disabled", false);
    return duties.find(duty => duty.id === Number(selected));
}

function incidentDutySchedules(person) {
    if (!person.rotations?.length) { return ""; }
    return $("<small>").addClass("incident-duty-schedules")
        .text(person.rotations.map(rotation => rotation.name).join(", "));
}

function renderParticipantOptions(incident, keepSelection = false) {
    const options = incident.assignmentOptions;
    if (!options || !incident.assignedParticipants) { return; }
    const role = $("#incident-participant-role").val();
    const commander = role === "commander";
    const duty = participantDuty(incident, role, keepSelection);
    const onCall = duty ? duty.users : [];
    const assigned = incident.assignedParticipants.filter(item => item.role === role);
    const members = commander ? options.coordinator_members.concat(options.members) : options.members;
    const groups = incidentPeopleGroups(onCall, members, assigned.map(item => item.user_id));
    const people = groups.flat();
    const picker = $("#incident-participant-user").empty();
    const status = $("#incident-participant-duty-status").empty();
    $("#incident-participant-choices").prop("disabled", false);
    $("#incident-participant-role").prop("disabled", false);
    $("#incident-participant-add").prop("disabled", true);
    if (commander && assigned.length) {
        $("#incident-duty-field").addClass("is-hidden");
        status.text(i18n.t("incidents.assignment.commander_assigned"));
        return;
    }
    if (!people.length) {
        status.text(i18n.t("incidents.assignment.no_candidates"));
        return;
    }
    if (groups[0].length) {
        status.text(i18n.t("incidents.assignment.as_of", {time: formatDateTimeMinutes(options.at)}));
    } else if (duty) {
        status.text(i18n.t("incidents.assignment.empty"));
    } else if (!options.duties.length && commander) {
        status.text(i18n.t("shared.coordinator.none"));
    }
    if (people.length === 1) {
        picker.append(UserAppearance.label(people[0], incidentUserLabel(people[0])),
            incidentDutySchedules(people[0]),
            $("<input>").attr("type", "hidden").val(people[0].id));
        $("#incident-participant-add").prop("disabled", false);
        return;
    }
    const showGroups = groups.every(group => group.length > 0);
    groups.forEach(function (group, index) {
        if (showGroups) {
            const key = index === 0 ? "incidents.assignment.on_call" : "incidents.assignment.others";
            picker.append($("<div>").addClass("incident-choice-heading").text(i18n.t(key)));
        }
        group.forEach(function (person) {
            const input = $("<input>").attr({type: commander ? "radio" : "checkbox", name: "incident-participant"})
                .val(person.id);
            picker.append($("<label>").addClass("incident-person-choice")
                .append(input, $("<span>").text(incidentUserLabel(person)).append(incidentDutySchedules(person))));
        });
    });
}

function loadIncidentTeamOptions(teamId, serviceSelector, assigneeSelector, callback) {
    const services = $(serviceSelector);
    const assignees = $(assigneeSelector);
    services.empty().append($("<option>").val("").text(i18n.t("incidents.form.no_service")));
    assignees.empty().append($("<option>").val("").text(i18n.t("incidents.labels.unassigned")));

    if (!teamId) {
        if (typeof callback === "function") { callback(); }
        return;
    }

    let pending = 2;
    function done() {
        pending -= 1;
        if (!pending && typeof callback === "function") { callback(); }
    }

    apiGet("/api/services?team_id=" + encodeURIComponent(teamId), function (response) {
        incidentAsArray(response).filter(function (service) {
            return service.enabled !== false;
        }).forEach(function (service) {
            services.append($("<option>").val(service.id).text(service.name || service.slug || ("#" + service.id)));
        });
        done();
    }, done);

    apiGet("/api/teams/" + encodeURIComponent(teamId) + "/users", function (memberships) {
        incidentAsArray(memberships).filter(function (membership) {
            return membership.active !== false;
        }).forEach(function (membership) {
            assignees.append(
                $("<option>")
                    .val(membership.user_id)
                    .text(membership.display_name || membership.username || ("#" + membership.user_id))
            );
        });
        done();
    }, done);
}

function openIncidentCreateModal() {
    $("#incident-create-error").addClass("is-hidden").text("");
    $("#incident-create-title").val("");
    $("#incident-create-description").val("");

    const afterTeams = function () {
        renderIncidentCreateTeamOptions();
        loadIncidentPriorities(function () {
            renderIncidentPriorityOptions("#incident-create-priority", "p3");
            const teamId = Number($("#incident-create-team").val() || 0);
            loadIncidentTeamOptions(teamId, "#incident-create-service", "#incident-create-assignee", function () {
                openAppModal("#incident-create-modal");
                $("#incident-create-title").trigger("focus");
            });
        });
    };

    if (incidentsTeams.length) {
        afterTeams();
        return;
    }
    apiGet("/api/teams", function (response) {
        incidentsTeams = incidentAsArray(response);
        afterTeams();
    });
}

function saveIncidentCreate() {
    const payload = {
        team_id: Number($("#incident-create-team").val() || 0),
        service_id: $("#incident-create-service").val() ? Number($("#incident-create-service").val()) : null,
        title: $.trim($("#incident-create-title").val() || ""),
        description: $.trim($("#incident-create-description").val() || "") || null,
        priority: $("#incident-create-priority").val() || null,
        assignee_id: $("#incident-create-assignee").val() ? Number($("#incident-create-assignee").val()) : null,
    };

    if (!payload.team_id || !payload.title) {
        $("#incident-create-error")
            .removeClass("is-hidden")
            .text(i18n.t("incidents.create.required"));
        return;
    }

    const button = $("#save-incident-create");
    if (window.AppLoading) { AppLoading.setButtonLoading(button, true); }
    apiPost("/api/incidents", payload, function (incident) {
        if (window.AppLoading) { AppLoading.setButtonLoading(button, false); }
        closeAppModal("#incident-create-modal");
        if (incident && incident.id) {
            openIncidentDetailsPage(incident.id);
        } else {
            loadIncidents();
        }
    }, function (xhr) {
        if (window.AppLoading) { AppLoading.setButtonLoading(button, false); }
        $("#incident-create-error").removeClass("is-hidden").text(getApiErrorMessage(xhr));
    });
}

function incidentPageUrl(path) {
    const url = new URL(appUrlWithGlobalTeamScope(path), window.location.origin);
    const current = new URLSearchParams(window.location.search);
    ["search", "status", "page", "page_size"].forEach(function (key) {
        if (current.has(key)) { url.searchParams.set(key, current.get(key)); }
    });
    return url.pathname + url.search;
}

function restoreIncidentListFilters() {
    const params = new URLSearchParams(window.location.search);
    $("#incidents-search").val(params.get("search") || "");
    $("#incidents-status-filter").val(params.get("status") || "");
    incidentsCurrentPage = Math.max(1, Number(params.get("page")) || 1);
    incidentsPageSize = Math.min(100, Math.max(1, Number(params.get("page_size")) || 25));
}

function saveIncidentListFilters() {
    const url = new URL(window.location.href);
    const params = incidentListParams();
    ["search", "status", "page", "page_size"].forEach(function (key) {
        if (params.has(key)) { url.searchParams.set(key, params.get(key)); }
        else { url.searchParams.delete(key); }
    });
    history.replaceState({path: url.pathname + url.search}, "", url.pathname + url.search);
}

function buildIncidentDetailsUrl(incidentId) {
    return incidentPageUrl("/incidents/" + encodeURIComponent(incidentId));
}

function openIncidentDetailsPage(incidentId) {
    const row = {
        id: incidentId, path: incidentPageUrl("/incidents"), top: window.scrollY,
        cell: document.activeElement?.closest("td")?.cellIndex, scope: incidentWorkspaceScope(),
    };
    history.replaceState({...history.state, incidentRow: row}, "");
    navigate(buildIncidentDetailsUrl(incidentId), true);
    history.replaceState({...history.state, incidentRow: row}, "");
}

function restoreIncidentListPosition() {
    const last = history.state?.incidentRow;
    if (!last || last.scope !== incidentWorkspaceScope() || last.path !== incidentPageUrl("/incidents")) return;
    const row = document.querySelector('#incidents-table-body [data-incident-id="' + last.id + '"]');
    const trigger = row?.cells[last.cell]?.querySelector("a, button");
    const target = trigger?.getClientRects().length ? trigger : row?.querySelector(".incident-title-button");
    if (!target) {
        document.getElementById("incidents-search").focus();
        return;
    }
    window.scrollTo(0, last.top);
    target.focus({preventScroll: true});
    target.scrollIntoView({block: "nearest"});
}

$(document).on("click", "#incident-back", function (event) {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const row = history.state?.incidentRow;
    navigate(incidentPageUrl("/incidents"), true);
    if (row) history.replaceState({...history.state, incidentRow: row}, "");
});

function incidentIdFromLocation() {
    const match = String(window.location.pathname || "").match(/^\/incidents\/(\d+)\/?$/);
    return match ? Number(match[1]) : null;
}

function incidentWorkspaceScope() {
    return AlertFilterState.scope() + ":" + (incidentSelectedTeamId() || "");
}

function selectIncidentTab(name, focus = false) {
    const tabs = [...document.querySelectorAll(".incident-tabs [role=tab]")];
    const active = tabs.find(tab => tab.id === "incident-tab-" + name) || tabs[0];
    for (const tab of tabs) {
        const selected = tab === active;
        tab.setAttribute("aria-selected", String(selected));
        tab.tabIndex = selected ? 0 : -1;
        document.getElementById(tab.getAttribute("aria-controls")).hidden = !selected;
    }
    $("#incident-comments-controls").toggleClass("is-hidden",
        active.id === "incident-tab-links" || !incidentCanRespond(currentIncident));
    if (focus) {
        active.focus();
        history.replaceState({...history.state, incidentTab: name}, "");
    }
}

$(document).on("click keydown", ".incident-tabs [role=tab]", function (event) {
    let tab = this;
    if (event.type === "keydown") {
        const tabs = [...this.parentElement.children];
        const index = tabs.indexOf(this);
        const positions = {Home: 0, End: tabs.length - 1, ArrowLeft: index - 1, ArrowRight: index + 1};
        if (!Object.hasOwn(positions, event.key)) return;
        event.preventDefault();
        tab = tabs[(positions[event.key] + tabs.length) % tabs.length];
    }
    selectIncidentTab(tab.id.slice("incident-tab-".length), true);
});

// Keep unsent text in this document only. Never put it in URLs or browser storage.
function incidentDraftKey(id) {
    return incidentDetailsScope + ":" + id;
}

$(document).on("input", "#incident-comment-input, #incident-root-cause, #incident-resolution-summary", function () {
    if (!currentIncident || !incidentIsCurrent(currentIncident) || !incidentCanRespond(currentIncident)) return;
    const key = incidentDraftKey(currentIncident.id);
    const draft = incidentDrafts.get(key) || {};
    if (this.id === "incident-comment-input") {
        if (this.value) draft.comment = this.value;
        else delete draft.comment;
    } else {
        const field = this.id === "incident-root-cause" ? "root_cause" : "resolution_summary";
        const base = currentIncident[field] || "";
        if (this.value !== base) draft[field] = {base, text: this.value};
        else delete draft[field];
    }
    if (Object.keys(draft).length) incidentDrafts.set(key, draft);
    else incidentDrafts.delete(key);
});

function renderIncidentWorkspaceDraft(incident, canRespond) {
    const key = incidentDraftKey(incident.id);
    if (!canRespond) incidentDrafts.delete(key);
    const draft = incidentDrafts.get(key) || {};
    const input = $("#incident-comment-input");
    if (input.val() !== (draft.comment || "")) input.val(draft.comment || "");
    const warning = $("#incident-resolution-draft").addClass("is-hidden");
    warning.find("pre").remove();
    for (const [field, selector] of Object.entries(incidentResolutionFields)) {
        const current = incident[field] || "";
        const entry = draft[field];
        if (entry && entry.text === current) delete draft[field];
        const conflict = draft[field] && entry.base !== current;
        if (conflict) {
            warning.removeClass("is-hidden");
            $("<pre>").text(i18n.t("incidents.workspace." + field) + "\n" + entry.text)
                .insertBefore("#incident-restore-draft");
        }
        const text = draft[field] && !conflict ? entry.text : current;
        if ($(selector).val() !== text) $(selector).val(text);
        $(selector).prop("disabled", !canRespond);
    }
}

$(document).on("click", "#incident-restore-draft", function () {
    if (!currentIncident || !incidentIsCurrent(currentIncident) || !incidentCanRespond(currentIncident)) return;
    const draft = incidentDrafts.get(incidentDraftKey(currentIncident.id));
    for (const field of Object.keys(incidentResolutionFields)) {
        if (draft?.[field]) draft[field].base = currentIncident[field] || "";
    }
    renderIncidentWorkspaceDraft(currentIncident, true);
});

function syncIncidentDetailsFromUrl() {
    const incidentId = incidentIdFromLocation();
    if (!incidentId) {
        closeIncidentDetails({updateUrl: false});
        return;
    }
    if (incidentDetailsScope !== incidentWorkspaceScope()
        || (Number(currentIncident?.id) !== incidentId && incidentDetailsRequestedId !== incidentId)) {
        loadIncidentDetails(incidentId);
    }
}

function closeIncidentDetails(options) {
    RelatedChanges.clear("incident");
    const settings = $.extend({updateUrl: true}, options || {});
    incidentDetailsGeneration += 1;
    incidentDetailsRequestedId = null;
    if (window.AppLoading) { AppLoading.clear("#incidents-loading-indicator"); }
    $("#incident-details-modal").addClass("is-hidden");
    $("#incidents-list-view").removeClass("is-hidden");
    currentIncident = null;
    currentIncidentLinks = [];
    currentIncidentEvents = [];
    if (settings.updateUrl && incidentIdFromLocation()) {
        navigate(incidentPageUrl("/incidents"), true);
    }
}

function loadIncidentDetails(incidentId) {
    RelatedChanges.clear("incident");
    const generation = ++incidentDetailsGeneration;
    const scope = incidentWorkspaceScope();
    const newVisit = !currentIncident || Number(currentIncident.id) !== Number(incidentId)
        || incidentDetailsScope !== scope;
    incidentDetailsScope = scope;
    incidentDetailsRequestedId = Number(incidentId);
    if (newVisit) {
        currentIncident = null;
        currentIncidentLinks = [];
        currentIncidentEvents = [];
        $("#incident-details-modal").addClass("is-hidden");
        $("#incidents-list-view").addClass("is-hidden");
        $("#incident-comment-input").val("");
        $("#incident-team-help").prop("open", false);
        $("#incident-help-requests").empty();
        $("#incident-help-team, #incident-help-message").val("");
        $("#incident-workspace-stakeholder-email").val("");
    }
    clearIncidentDetailsErrors();
    if (window.AppLoading) {
        AppLoading.showInline("#incidents-loading-indicator", i18n.t("common.loading"));
    }
    apiGet("/api/incidents/" + encodeURIComponent(incidentId), function (incident) {
        if (generation !== incidentDetailsGeneration || incidentIdFromLocation() !== Number(incidentId)
            || scope !== incidentWorkspaceScope()) { return; }
        incidentDetailsRequestedId = null;
        if (window.AppLoading) { AppLoading.clear("#incidents-loading-indicator"); }
        currentIncident = incident;
        renderIncidentDetails(incident);
        loadIncidentDetailCollections(incident);
        $("#incidents-list-view").addClass("is-hidden");
        $("#incident-details-modal").removeClass("is-hidden");
        if (newVisit) {
            $(".incident-critical").prop("open", !window.matchMedia("(max-width: 920px)").matches);
            selectIncidentTab(history.state?.incidentTab || "history");
            window.scrollTo(0, 0);
            document.getElementById("incident-details-title").focus({preventScroll: true});
        }
    }, function (xhr) {
        if (generation !== incidentDetailsGeneration || incidentIdFromLocation() !== Number(incidentId)
            || scope !== incidentWorkspaceScope()) { return; }
        incidentDetailsRequestedId = null;
        if (window.AppLoading) { AppLoading.clear("#incidents-loading-indicator"); }
        if ([401, 403, 404].includes(xhr.status)) incidentDrafts.delete(incidentDraftKey(incidentId));
        if (!newVisit && ![401, 403, 404].includes(xhr.status)) {
            requireIncidentReload(incidentInlineErrorMessage(xhr));
            return;
        }
        showApiError(xhr);
        const path = incidentPageUrl("/incidents");
        history.replaceState({path}, "", path);
        navigate(path, false);
    });
}

function incidentIsCurrent(incident) {
    return currentIncident === incident && incidentDetailsScope === incidentWorkspaceScope()
        && incidentIdFromLocation() === Number(incident.id);
}

function loadIncidentDetailCollections(incident) {
    const incidentId = Number(incident && incident.id);
    if (!incidentId) {
        return;
    }

    const canRespond = incidentCanRespond(incident);
    RelatedChanges.mount("incident", incidentId, {
        title: incident.title, canManage: canRespond,
        isCurrent: () => incidentIsCurrent(incident), onSaved: refreshCurrentIncident,
    });
    loadIncidentLinks(incident);
    loadIncidentEvents(incident, !currentIncidentEvents.length);
    loadIncidentCollaboration(incident);
}

function incidentLinksMessage(key) {
    currentIncidentLinks = [];
    OpenP1.updateLinked(null);
    $(".incident-critical").toggleClass("is-hidden", key === "common.loading");
    $("#incident-linked-alert-groups-count, #incident-critical-count").empty();
    incidentCollectionMessage("#incident-linked-alert-groups", i18n.t(key));
    incidentCollectionMessage("#incident-critical-links", i18n.t(key));
    if (key !== "common.loading") {
        $(".incident-critical").prop("open", true);
        $("#incident-linked-alert-groups").append($("<button>").attr("type", "button")
            .addClass("btn btn-small btn-reload").text(i18n.t("common.reload"))
            .on("click", () => loadIncidentLinks(currentIncident)));
    }
    $("#incident-link-controls").addClass("is-hidden");
    renderIncidentSplitChoices("groups", []);
}

function loadIncidentLinks(incident, background = false) {
    const generation = ++incidentLinksGeneration;
    const current = () => generation === incidentLinksGeneration && incidentIsCurrent(incident);
    if (!background) incidentLinksMessage("common.loading");

    function failed(xhr) {
        if (!current()) return;
        incidentLinksMessage([401, 403].includes(xhr?.status) ? "shared.api.access_denied" : "incidents.links.unavailable");
        if (currentIncidentEvents.length) renderIncidentEvents(currentIncidentEvents);
    }

    apiGet("/api/incidents/" + encodeURIComponent(incident.id) + "/alert-groups", function (links) {
        if (!current()) return;
        if (!Array.isArray(links) || links.some(link => !link || typeof link.active !== "boolean"
            || !Number.isSafeInteger(link.alert_group_id) || link.alert_group?.id !== link.alert_group_id
            || link.incident_id !== incident.id)) {
            failed();
            return;
        }
        const visible = links.filter(link => link.active);
        if (background && currentIncidentLinks.length && JSON.stringify(visible) === JSON.stringify(currentIncidentLinks)) {
            OpenP1.updateLinked(visible);
            return;
        }
        currentIncidentLinks = visible;
        renderIncidentLinks(currentIncidentLinks, incidentCanRespond(incident));
        // Reopened events only offer navigation to a currently visible source.
        if (currentIncidentEvents.length) renderIncidentEvents(currentIncidentEvents);
    }, failed);
}

$(document).on("click", ".open-p1-refresh", function () {
    if (currentIncident && incidentIsCurrent(currentIncident)) loadIncidentLinks(currentIncident, true);
});

function incidentGroupLink(group) {
    const href = appUrlWithGlobalTeamScope("/alerts/" + encodeURIComponent(group.id));
    return $("<a>").attr("href", href).on("click", function (event) {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        navigate(href, true);
    });
}

function incidentRecipient(group) {
    return $("<span>").addClass("incident-recipient").append(
        document.createTextNode(i18n.t("alerts.drawer.recipient") + " "),
        $("<strong>").attr("data-recipient-id", group.assignee_id || "")
    );
}

function updateIncidentRecipients() {
    // The link resource only includes assignee_id. Reuse authorized names already on the page.
    const options = currentIncident.assignmentOptions;
    const people = [currentIncident.assignee, ...(options?.members || []), ...(options?.on_call?.assignee || [])];
    const byId = new Map(people.filter(Boolean).map(person => [person.id, person]));
    $("#incident-details-modal [data-recipient-id]").each(function () {
        const id = Number(this.dataset.recipientId);
        this.textContent = id ? incidentUserLabel(byId.get(id), id) : i18n.t("incidents.labels.unassigned");
    });
}

function renderIncidentCriticalLinks(links) {
    const groups = OpenP1.updateLinked(links);
    const target = $("#incident-critical-links").empty();
    $(".incident-critical").toggleClass("is-hidden", !groups?.length);
    $("#incident-critical-count").text(groups?.length || "");
    for (const group of groups || []) {
        target.append(incidentGroupLink(group).addClass("incident-critical-link").append(
            $("<strong>").text("#" + group.id + " " + group.title),
            alertHandlingPill(group),
            incidentRecipient(group)
        ));
    }
}

function loadIncidentEvents(incident, showLoading) {
    const generation = ++incidentEventsGeneration;
    const incidentId = Number(incident && incident.id);
    if (!incidentId) {
        return;
    }

    if (showLoading !== false) {
        $("#incident-events")
            .empty()
            .append($("<div>").addClass("overview-empty").text(i18n.t("common.loading")));
    }

    apiGet(
        "/api/incidents/" + encodeURIComponent(incidentId) + "/activity",
        function (events) {
            if (generation !== incidentEventsGeneration || !incidentIsCurrent(incident)) {
                return;
            }
            currentIncidentEvents = Array.isArray(events) ? events : [];
            renderIncidentEvents(currentIncidentEvents);
        },
        function (xhr) {
            if (generation !== incidentEventsGeneration || !incidentIsCurrent(incident)) {
                return;
            }
            currentIncidentEvents = [];
            $("#incident-events")
                .empty()
                .append($("<div>").addClass("overview-empty").text(getApiErrorMessage(xhr)));
        }
    );
}

function incidentDetailItem(label, value) {
    return $("<div>")
        .addClass("details-card")
        .append($("<div>").addClass("details-label").text(label))
        .append($("<div>").addClass("details-value").text(value === null || value === undefined || value === "" ? "-" : value));
}

function renderIncidentDetails(incident) {
    $("#incident-back").attr("href", incidentPageUrl("/incidents"));
    $("#incident-details-priority").empty().append(incident.priority ? incidentPriorityBadge(incident.priority) : null);
    $("#incident-details-title").text("#" + incident.id + " " + (incident.title || i18n.t("incidents.details.title")));
    $("#incident-details-subtitle").text(i18n.t("incidents.details.declared_at") + " · " + formatDateTimeMinutes(incident.declared_at));
    $("#incident-description").text(incident.description || "");

    const summary = $("#incident-context").empty();
    if (incident.merged_into_id) {
        summary.append($("<a>").addClass("incidents-service-link")
            .attr("href", buildIncidentDetailsUrl(incident.merged_into_id))
            .text(i18n.t("incidents.merge.open", {id: incident.merged_into_id})));
    }
    renderIncidentMergeControls(incident);
    renderIncidentSplitControls(incident);
    summary.append(incidentDetailItem(i18n.t("incidents.form.team"), incident.team_name || incident.team_slug || "-"));
    if (incident.coordinator) {
        const duty = incident.coordinator;
        const source = duty.source && i18n.t("incidents.assignment.source." + duty.source);
        summary.append(incidentDetailItem(i18n.t("shared.coordinator.label"),
            [duty.team_name, duty.role_name, source].filter(Boolean).join(" · ")));
    }
    summary.append(incidentDetailItem(i18n.t("incidents.form.service"), incident.service_name || incident.service_slug || "-"));
    const canRespond = incidentCanRespond(incident);
    renderIncidentWorkspaceDraft(incident, canRespond);
    $("#incident-resolution-save").toggleClass("is-hidden", !canRespond).prop("disabled", false);
    ["#incident-participants-controls", "#incident-stakeholders-controls", "#incident-services-controls",
        ".incidents-operation-actions"]
        .forEach(function (selector) { $(selector).toggleClass("is-hidden", !canRespond); });
    $("#incident-comments-controls").toggleClass("is-hidden",
        !canRespond || $("#incident-tab-links").attr("aria-selected") === "true");
    renderIncidentStatusControl(incident, canRespond);
    renderIncidentAssignmentControl(incident, canRespond);

    if (canRespond && !["closed", "cancelled"].includes(incident.workflow_status)) {
        const picker = initIncidentAlertGroupLinkPicker();
        if (picker) {
            picker.clear(true);
            picker.clearOptions();
            picker.loadedSearches = {};
        }
    }
    $("#incident-close-action").prop("disabled", false).toggle(canRespond && incident.workflow_status !== "closed" && incident.workflow_status !== "cancelled");
    $("#incident-reopen-action").prop("disabled", false).toggle(canRespond && (incident.workflow_status === "closed" || incident.workflow_status === "resolved"));
}

function renderIncidentStatusControl(incident, canRespond) {
    const select = $("#incident-details-status").empty();
    INCIDENT_STATUSES.forEach(function (status) {
        select.append($("<option>").val(status).text(incidentStatusLabel(status)));
    });
    select.val(incident.workflow_status).prop("disabled", !canRespond);
}

function renderIncidentAssignmentControl(incident, canRespond) {
    const name = incident.assignee ? incidentUserLabel(incident.assignee) : i18n.t("incidents.labels.unassigned");
    const owner = $("#incident-owner-name").empty();
    if (canRespond) {
        if (incident.assignee) owner.append(UserAppearance.avatar(incident.assignee, "user-avatar", name));
    } else {
        owner.append(UserAppearance.label(incident.assignee, name));
    }
    const select = $("#incident-details-assignee").toggleClass("is-hidden", !canRespond).attr("title", name);
    fillIncidentAssignees(select, [], [incident.assignee]);
    select.val(incident.assignee_id || "").prop("disabled", true);
    $("#incident-participant-user").empty();
    $("#incident-duty-field").addClass("is-hidden");
    $("#incident-participant-duty").empty().prop("disabled", true);
    $("#incident-participant-choices").prop("disabled", true);
    $("#incident-participant-role").prop("disabled", true);
    $("#incident-participant-duty-status").empty();
    $("#incident-participant-add").prop("disabled", true);
    $("#incident-assign-me, #incident-unassign").prop("disabled", !canRespond);
    if (!canRespond) { return; }
    apiGet("/api/incidents/" + incident.id + "/assignment-options", function (options) {
        if (!incidentIsCurrent(incident)) { return; }
        incident.assignmentOptions = options;
        updateIncidentRecipients();
        fillIncidentAssignees(select, options.on_call.assignee, options.members.concat([incident.assignee]));
        select.val(incident.assignee_id || "").prop("disabled", Boolean(incident.reloadRequired));
        renderParticipantOptions(incident);
    }, function (xhr) {
        if (incidentIsCurrent(incident)) { showIncidentDetailsError(xhr); }
    });
}

function renderIncidentLinks(links, canRespond) {
    ++incidentLinksGeneration;
    renderIncidentCriticalLinks(links);
    canRespond = canRespond && !currentIncident.reloadRequired;
    $("#incident-link-controls").toggleClass("is-hidden",
        !canRespond || ["closed", "cancelled"].includes(currentIncident.workflow_status));
    renderIncidentSplitChoices("groups", links.filter(link => link.permissions?.can_change_relation_type
        && link.alert_group && link.alert_group.status !== "merged").map(link => ({
        id: link.alert_group_id, title: link.alert_group.title, relation_type: link.relation_type,
        status: link.alert_group.status,
    })));
    const target = $("#incident-linked-alert-groups").empty();
    $("#incident-linked-alert-groups-count").text(String(links.length));
    if (!links.length) {
        target.append($("<div>").addClass("overview-empty").text(i18n.t("incidents.links.none")));
        return;
    }
    const hasPrimary = links.some(link => link.relation_type === "primary");
    links.forEach(function (link) {
        const group = link.alert_group;
        const item = $("<div>").addClass("incident-linked-group");
        item.append(
            $("<div>")
                .addClass("incident-linked-group-main")
                .append($("<div>").addClass("incident-linked-group-title").text("#" + link.alert_group_id + " " + (group.title || "")))
                .append($("<div>").addClass("incident-linked-group-meta").append(
                    group.priority ? incidentPriorityBadge(group.priority) : null,
                    alertHandlingPill(group),
                    $("<span>").text(i18n.t("incidents.links." + link.relation_type) + " · " + (group.source || "-")),
                    incidentRecipient(group)
                ))
        );
        item.append(
            incidentGroupLink(group)
                .addClass("btn btn-small")
                .text(i18n.t("incidents.actions.open_alert"))
        );
        if (canRespond && link.permissions && link.permissions.can_change_relation_type) {
            const select = $("#incident-link-relation").clone().removeAttr("id")
                .addClass("incident-relation-editor")
                .attr("aria-label", i18n.t("incidents.links.relation_type") + " #" + link.alert_group_id)
                .val(link.relation_type);
            select.find("option[value=primary]").prop("disabled", hasPrimary && link.relation_type !== "primary");
            select.on("change", function () { changeIncidentRelation(link, select); });
            item.append(select);
        }
        if (canRespond && link.permissions && link.permissions.can_unlink) {
            item.append(
                $("<button>")
                    .attr("type", "button")
                    .addClass("btn btn-danger btn-small")
                    .text(i18n.t("incidents.actions.unlink"))
                    .on("click", function () {
                        previewIncidentLinkChange(this, group, link.relation_type, link);
                    })
            );
        }
        target.append(item);
    });
    updateIncidentRecipients();
}

function renderIncidentEvents(events) {
    const target = $("#incident-events").empty();
    if (!events.length) {
        target.append($("<div>").addClass("overview-empty").text(i18n.t("incidents.activity.none")));
        return;
    }
    events.forEach(function (event) {
        const reopened = event.event_type === "incident_reopened_by_alert_group";
        const automated = event.data?.source === "orchestration";
        const actor = automated ? i18n.t("incidents.activity.orchestration") : event.actor_id
            ? incidentUserLabel(event.actor, event.actor_id)
            : i18n.t("incidents.activity.system");
        const title = event.record_type === "comment" ? event.message
            : i18n.t("incidents.activity.events." + event.event_type, {},
                event.message || i18n.t("incidents.activity.event"));
        const data = event.data || {};
        const detail = $("<div>")
            .addClass("event-content")
            .append($("<div>")
                .addClass("event-title")
                .text(reopened
                    ? i18n.t("incidents.activity.reopened_by_alert")
                    : title))
            .append($("<div>").addClass("event-time").text(
                (event.source_type || "Incident") + " #" + (event.source_id || currentIncident.id)
                + " · " + actor + " · " + formatDateTimeMinutes(event.created_at)
            ));

        if (event.source_type === "Incident" && ["participant_added", "participant_removed"].includes(event.event_type)) {
            detail.append($("<div>").addClass("table-subtitle").text(
                incidentUserLabel(data.participant, data.user_id) + " · " + i18n.t("incidents.workspace.role." + data.role)
            ));
        }
        if (automated && data.execution_id && data.rule_path) {
            detail.append($("<div>").addClass("table-subtitle").text(
                i18n.t("incidents.activity.automation_origin", {
                    orchestration: data.orchestration_id, rule: data.rule_path, execution: data.execution_id
                })
            ));
        }
        if ((reopened || event.event_type === "incident_status_changed") && data.from && data.to) {
            detail.append($("<div>").addClass("table-subtitle")
                .text(incidentStatusLabel(data.from) + " → " + incidentStatusLabel(data.to)));
        }
        if (event.event_type === "incident_group_relation_changed" && data.from && data.to) {
            const groupLabel = data.alert_group_id ? "#" + data.alert_group_id + " · " : "";
            detail.append($("<div>").addClass("table-subtitle").text(groupLabel
                + i18n.t("incidents.links." + data.from) + " → " + i18n.t("incidents.links." + data.to)));
        }
        const otherIncident = ["incident_merged_into", "incident_split_to"].includes(event.event_type)
            ? data.target_incident_id
            : ["incident_merged_from", "incident_split_from"].includes(event.event_type) ? data.source_incident_id : null;
        if (otherIncident) {
            detail.append($("<a>").addClass("incidents-service-link").attr("href", buildIncidentDetailsUrl(otherIncident))
                .text("#" + otherIncident));
        }
        if (event.source_type === "AlertGroup") {
            detail.append(incidentGroupLink({id: event.source_id})
                .text(i18n.t("incidents.actions.open_alert")));
        }
        if (reopened) {
            const linkedGroup = currentIncidentLinks.find(function (link) {
                return Number(link.alert_group_id) === Number(data.alert_group_id);
            });
            if (linkedGroup && linkedGroup.alert_group) {
                detail.append(
                    $("<button>")
                        .attr("type", "button")
                        .addClass("btn btn-secondary btn-small")
                        .text(i18n.t("incidents.activity.open_reopened_alert", {id: data.alert_group_id}))
                        .on("click", function () {
                            navigate(appUrlWithGlobalTeamScope("/alerts/" + encodeURIComponent(data.alert_group_id)), true);
                        })
                );
            }
        }
        target.append(
            $("<div>").addClass("event-item").toggleClass("incident-event-comment", event.record_type === "comment")
                .append($("<div>").addClass("event-dot").attr("aria-hidden", "true")
                    .append($("<i>").addClass("fa-solid " + (event.record_type === "comment"
                        ? "fa-comment" : automated ? "fa-gears" : "fa-circle"))))
                .append(detail)
        );
    });
}

// Incident-owned collaboration. Every mutation is permission-checked by the API.
function incidentUserLabel(user, fallbackId) {
    if (user) {
        const name = user.display_name || user.username || user.email;
        if (name) { return name; }
    }
    return fallbackId ? i18n.t("incidents.workspace.user_number", {id: fallbackId}) : i18n.t("incidents.workspace.unknown_user");
}

function loadIncidentStakeholderUsers(incident) {
    const select = $("#incident-stakeholder-user");
    destroyTomSelectIfExists(select[0]);
    select.empty().append($("<option>").val("").text(i18n.t("incidents.workspace.picker_placeholder")));
    if (!incident.team_id) { return; }
    apiGet("/api/teams/" + encodeURIComponent(incident.team_id) + "/users", function (memberships) {
        if (!incidentIsCurrent(incident)) { return; }
        select.prop("disabled", false);
        const seen = new Set();
        incidentAsArray(memberships).forEach(function (member) {
            const user = member.user || member;
            const id = Number(member.user_id || user.id);
            if (!id || member.active === false || seen.has(id)) { return; }
            seen.add(id);
            const label = user.display_name || member.display_name || user.username || member.username || i18n.t("incidents.workspace.user_number", {id: id});
            const email = user.email || member.email || "";
            select.append($("<option>").val(String(id))
                .attr("data-color", UserAppearance.color(user))
                .attr("data-display_name", label)
                .text(label + (email ? " · " + email : "")));
        });
        // Tom Select supports searching names and email within option text.
        if (select[0] && typeof TomSelect !== "undefined") {
            destroyTomSelectIfExists(select[0]);
            new TomSelect(select[0], {create: false, allowEmptyOption: true, maxOptions: 1000,
                placeholder: i18n.t("incidents.workspace.picker_search"), searchField: ["text"],
                render: {
                    option: function (data) { return UserAppearance.option(data); },
                    item: function (data) { return UserAppearance.option(data); }
                }});
        }
    }, function (xhr) {
        if (!incidentIsCurrent(incident)) { return; }
        select.prop("disabled", true);
        showIncidentDetailsError(xhr);
    });
}
function incidentCollectionMessage(selector, message) {
    $(selector).empty().append($("<div>").addClass("overview-empty").text(message));
}

function incidentCollaborationGet(incident, suffix, selector, render) {
    const id = Number(incident.id);
    incidentCollectionMessage(selector, i18n.t("common.loading"));
    apiGet("/api/incidents/" + encodeURIComponent(id) + suffix, function (items) {
        if (!incidentIsCurrent(incident)) { return; }
        render(incidentAsArray(items));
    }, function (xhr) {
        if (!incidentIsCurrent(incident)) { return; }
        incidentCollectionMessage(selector, getApiErrorMessage(xhr));
    });
}

function incidentListRows(selector, items, title, canDelete, onDelete) {
    const target = $(selector).empty();
    if (!items.length) { incidentCollectionMessage(selector, i18n.t("incidents.workspace.empty_entries")); return; }
    items.forEach(function (item) {
        const row = $("<div>").addClass("incidents-collection-row");
        row.append(UserAppearance.label(item.user, title(item)).addClass("incidents-collection-label"));
        if (canDelete) {
            row.append($("<button>").attr("type", "button").addClass("btn btn-small")
                .text(i18n.t("incidents.workspace.remove")).on("click", function () { onDelete(item); }));
        }
        target.append(row);
    });
}
function confirmIncidentComment(key, body) {
    const draft = incidentDrafts.get(key);
    if (draft?.comment?.trim() === body) delete draft.comment;
    if (!currentIncident || incidentDraftKey(currentIncident.id) !== key || !incidentIsCurrent(currentIncident)) return;
    const input = $("#incident-comment-input");
    if (input.val().trim() === body) input.val("");
}

function loadIncidentComments(incident) {
    const key = incidentDraftKey(incident.id);
    const draft = incidentDrafts.get(key);
    // Only a read started after a lost reply can settle that attempt.
    const attempt = draft?.unconfirmed;
    const submit = $("#incident-comment-add").prop("disabled", true);
    $("#incident-comments-count").empty();
    incidentCollectionMessage("#incident-comments-list", i18n.t("common.loading"));

    function failed(xhr) {
        if (!incidentIsCurrent(incident)) return;
        incidentCollectionMessage("#incident-comments-list", getApiErrorMessage(xhr));
        if (attempt) {
            requireIncidentReload();
        } else {
            $("#incident-comments-list").append($("<button>").attr("type", "button")
                .addClass("btn btn-small btn-reload").text(i18n.t("common.reload"))
                .on("click", refreshCurrentIncident));
        }
    }

    apiGet("/api/incidents/" + incident.id + "/comments", function (items) {
        if (!incidentIsCurrent(incident)) return;
        if (!Array.isArray(items) || items.some(item => !Number.isSafeInteger(item?.id)
            || item.incident_id !== incident.id)) {
            failed();
            return;
        }
        incident.lastCommentId = items.reduce((last, item) => Math.max(last, item.id), 0);
        if (attempt && draft.unconfirmed === attempt) {
            if (items.some(item => item.id > attempt.afterId && item.author_id === currentUser.id
                && item.body === attempt.body)) {
                confirmIncidentComment(key, attempt.body);
            }
            delete draft.unconfirmed;
        }
        renderIncidentComments(items);
        submit.prop("disabled", !incidentCanRespond(incident) || Boolean(incident.reloadRequired
            || draft?.posting || draft?.unconfirmed));
    }, failed);
}

function renderIncidentComments(items) {
    const target = $("#incident-comments-list").empty();
    $("#incident-comments-count").text(items.length);
    if (!items.length) { incidentCollectionMessage("#incident-comments-list", i18n.t("incidents.workspace.empty_comments")); return; }
    items.forEach(function (item) {
        const author = incidentUserLabel(item.author, item.author_id);
        const article = $("<article>").addClass("incidents-comment");
        article.append(UserAppearance.avatar(item.author, "incidents-comment-avatar", author));
        const content = $("<div>").addClass("incidents-comment-content");
        const header = $("<div>").addClass("incidents-comment-meta");
        header.append($("<strong>").text(author));
        if (item.created_at) { header.append($("<time>").attr("datetime", item.created_at).text(formatDateTimeMinutes(item.created_at))); }
        content.append(header).append($("<div>").addClass("incidents-comment-text").text(item.body || ""));
        article.append(content);
        target.append(article);
    });
}

function loadIncidentCollaboration(incident) {
    const canWrite = incidentCanRespond(incident);
    $("#incident-help-form").toggleClass("is-hidden", !canWrite);
    if ($("#incident-team-help").prop("open")) { loadIncidentTeamHelp(incident); }
    incidentCollaborationGet(incident, "/participants", "#incident-participants-list", function (items) {
        incident.assignedParticipants = items;
        if (canWrite) { renderParticipantOptions(incident); }
        incidentListRows("#incident-participants-list", items, function (item) {
            return incidentUserLabel(item.user, item.user_id || item.target_user_id)
                + " · " + i18n.t("incidents.workspace.role." + (item.role || "responder"));
        }, canWrite, function (item) {
            incidentCollaborationDelete("/participants/" + item.id);
        });
    });
    incidentCollaborationGet(incident, "/stakeholders", "#incident-stakeholders-list", function (items) {
        incidentListRows("#incident-stakeholders-list", items, function (item) {
            return (item.user ? incidentUserLabel(item.user, item.user_id) : (item.display_name || item.email || "—"))
                + " · " + i18n.t("incidents.workspace.role." + (item.role || "stakeholder"));
        }, canWrite, function (item) { incidentCollaborationDelete("/stakeholders/" + item.id); });
    });
    incidentCollaborationGet(incident, "/affected-services", "#incident-services-list", function (items) {
        renderIncidentSplitChoices("services", items.filter(item => item.permissions?.can_remove)
            .map(item => ({id: item.service_id, name: item.service_name})));
        const target = $("#incident-services-list").empty();
        if (!items.length) { incidentCollectionMessage("#incident-services-list", i18n.t("incidents.workspace.empty_services")); return; }
        items.forEach(function (item) {
            const id = Number(item.service_id);
            const row = $("<div>").addClass("incidents-collection-row incidents-service-context");
            const content = $("<div>").addClass("incidents-service-context-main");
            const name = item.service_name || item.service_slug || (i18n.t("incidents.workspace.service") + " #" + id);
            const heading = $("<div>").addClass("incidents-service-context-heading");
            if (id > 0) {
                heading.append($("<a>").addClass("incidents-service-link")
                    .attr("href", "/services?service_id=" + encodeURIComponent(id))
                    .text(name).on("click", function (event) {
                        event.preventDefault(); navigate("/services?service_id=" + encodeURIComponent(id), true);
                    }));
            } else { heading.append($("<span>").text(name)); }
            const meta = [item.status, item.criticality, item.tier, item.environment].filter(Boolean);
            if (meta.length) { heading.append($("<span>").addClass("incidents-service-meta").text(meta.join(" · "))); }
            content.append(heading);
            if (item.impact) {
                content.append($("<div>").addClass("incidents-service-impact").text(
                    i18n.t("incidents.workspace.impact") + ": "
                    + i18n.t("incidents.workspace.impact_status." + item.impact.effective_status, {}, item.impact.effective_status)
                    + " · " + item.impact.effective_impact_score + "/100"
                ));
            }
            const resources = $("<div>").addClass("incidents-service-resources");
            (item.runbooks || []).forEach(function (resource) {
                resources.append($("<a>").attr({href: resource.url, target: "_blank", rel: "noopener noreferrer"})
                    .text(i18n.t("incidents.workspace.runbook") + ": " + resource.title));
            });
            (item.links || []).forEach(function (resource) {
                resources.append($("<a>").attr({href: resource.url, target: "_blank", rel: "noopener noreferrer"})
                    .text(resource.label || resource.type || i18n.t("incidents.workspace.service_link")));
            });
            (item.dependencies || []).forEach(function (dependency) {
                const url = "/services?service_id=" + encodeURIComponent(dependency.service_id);
                resources.append($("<a>").attr("href", url)
                    .text(i18n.t("incidents.workspace.depends_on") + ": " + dependency.name).on("click", function (event) {
                        event.preventDefault(); navigate(url, true);
                    }));
            });
            if (resources.children().length) { content.append(resources); }
            row.append(content);
            if (canWrite && item.permissions && item.permissions.can_remove) {
                row.append($("<button>").attr("type", "button").addClass("btn btn-small")
                    .text(i18n.t("incidents.workspace.remove")).on("click", function () { incidentCollaborationDelete("/affected-services/" + id); }));
            }
            target.append(row);
        });
    });
    loadIncidentComments(incident);
    if (canWrite) {
        loadIncidentStakeholderUsers(incident);
        const select = $("#incident-service-select").empty().append($("<option>").val("").text(i18n.t("incidents.workspace.choose_service")));
        select.prop("disabled", true);
        apiGet("/api/services", function (response) {
            if (!incidentIsCurrent(incident)) { return; }
            incidentAsArray(response).filter(function (service) { return service.enabled !== false && service.permissions && service.permissions.can_respond; })
                .forEach(function (service) {
                    select.append($("<option>").val(service.id).text(service.name || service.slug || ("#" + service.id)));
                });
            select.prop("disabled", false);
        }, function (xhr) {
            if (incidentIsCurrent(incident)) { showIncidentDetailsError(xhr); }
        });
    }
}

function loadIncidentTeamHelp(incident) {
    const form = $("#incident-help-form");
    const team = $("#incident-help-team").empty();
    const submit = form.find("button").prop("disabled", true);
    const list = $("#incident-help-requests");
    incidentCollectionMessage(list, i18n.t("common.loading"));
    const url = "/api/incidents/" + incident.id + "/responders?include_team_options=1";
    apiGet(url, function (data) {
        if (!incidentIsCurrent(incident)) { return; }
        list.empty();
        const activeTeams = new Set();
        data.items.filter(item => item.target_type === "team").forEach(function (item) {
            if (["requested", "accepted"].includes(item.status)) { activeTeams.add(item.target_team_id); }
            const status = i18n.t("alert_details.responder." + item.status);
            const row = $("<div>").addClass("incidents-collection-row");
            const label = [item.target.label, status];
            if (item.accepted_by) { label.push(incidentUserLabel(item.accepted_by)); }
            if (item.message) { label.push(item.message); }
            list.append(row.text(label.join(" · ")));
        });
        if (!list.children().length) {
            incidentCollectionMessage(list, i18n.t("incidents.workspace.empty_entries"));
        }
        const available = data.teams.filter(team => !activeTeams.has(team.id));
        team.append($("<option>").val("").text(i18n.t(
            available.length ? "incidents.form.select_team" : "alert_details.target.none"
        )));
        available.sort((a, b) => a.name.localeCompare(b.name)).forEach(function (item) {
            team.append($("<option>").val(item.id).text(item.name));
        });
        team.prop("disabled", !available.length);
        submit.prop("disabled", !available.length);
    }, function (xhr) {
        if (incidentIsCurrent(incident)) { incidentCollectionMessage(list, getApiErrorMessage(xhr)); }
    });
}

$("#incident-team-help").on("toggle", function () {
    if (this.open && currentIncident) { loadIncidentTeamHelp(currentIncident); }
});

$("#incident-help-form").on("submit", function (event) {
    event.preventDefault();
    const incident = currentIncident;
    const teamId = Number($("#incident-help-team").val());
    const submit = $(this).find("button");
    if (!incident || !incidentCanRespond(incident) || !teamId || submit.prop("disabled")) { return; }
    submit.prop("disabled", true);
    apiPost("/api/incidents/" + incident.id + "/responders", {
        target_type: "team", target_team_id: teamId, message: $("#incident-help-message").val().trim() || null,
    }, function () {
        if (!incidentIsCurrent(incident)) { return; }
        $("#incident-help-form")[0].reset();
        refreshCurrentIncident();
    }, function (xhr) {
        if (!incidentIsCurrent(incident)) { return; }
        submit.prop("disabled", false);
        showIncidentDetailsError(xhr);
        if (xhr.status === 409) { loadIncidentTeamHelp(incident); }
    });
});

function incidentCollaborationPost(suffix, payload, onSuccess, onFailure) {
    if (!currentIncident || !incidentCanRespond(currentIncident)) { return; }
    const incident = currentIncident;
    const id = Number(incident.id);
    apiPost("/api/incidents/" + encodeURIComponent(id) + suffix, payload, function () {
        if (!incidentIsCurrent(incident)) { return; }
        if (typeof onSuccess === "function") { onSuccess(); }
        refreshCurrentIncident();
    }, function (xhr) {
        if (incidentIsCurrent(incident)) {
            if (onFailure) { onFailure(); }
            showIncidentDetailsError(xhr);
        }
    });
}

function incidentCollaborationDelete(suffix) {
    if (!currentIncident || !incidentCanRespond(currentIncident)) { return; }
    const incident = currentIncident;
    const id = Number(incident.id);
    apiDelete("/api/incidents/" + encodeURIComponent(id) + suffix, function () {
        if (incidentIsCurrent(incident)) { refreshCurrentIncident(); }
    }, function (xhr) {
        if (incidentIsCurrent(incident)) { showIncidentDetailsError(xhr); }
    });
}

$(document).on("change", "#incident-participant-role", function () {
    if (currentIncident) { renderParticipantOptions(currentIncident); }
});
$(document).on("change", "#incident-participant-duty", function () {
    if (currentIncident) { renderParticipantOptions(currentIncident, true); }
});
$(document).on("change", "#incident-participant-user input", function () {
    $("#incident-participant-add").prop("disabled", !$("#incident-participant-user input:checked").length);
});
$(document).on("click", "#incident-participant-add", function () {
    const userIds = $("#incident-participant-user input").filter(":checked, [type=hidden]")
        .map(function () { return Number(this.value); }).get();
    if (!userIds.length || !currentIncident || !incidentCanRespond(currentIncident)) { return; }
    const role = $("#incident-participant-role").val();
    const controls = $("#incident-participant-add, #incident-participant-role, #incident-participant-duty, #incident-participant-choices");
    controls.prop("disabled", true);
    const batch = userIds.length > 1;
    const payload = batch ? {user_ids: userIds, role: role} : {user_id: userIds[0], role: role};
    incidentCollaborationPost(batch ? "/participants/batch" : "/participants", payload, null,
        function () { controls.prop("disabled", false); });
});
$(document).on("click", "#incident-stakeholder-add", function () {
    const userId = Number($("#incident-stakeholder-user").val() || 0);
    const email = String($("#incident-workspace-stakeholder-email").val() || "").trim();
    if (!userId && !email) {
        showIncidentDetailsError({responseJSON: {message: i18n.t("incidents.workspace.select_user_or_email")}});
        return;
    }
    if (!userId && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
        $("#incident-workspace-stakeholder-email").trigger("focus");
        showIncidentDetailsError({responseJSON: {message: i18n.t("incidents.workspace.invalid_email")}});
        return;
    }
    incidentCollaborationPost("/stakeholders", userId
        ? {user_id: userId, role: "stakeholder"}
        : {email: email, role: "stakeholder"});
});
$(document).on("click", "#incident-service-add", function () {
    const serviceId = Number($("#incident-service-select").val());
    if (serviceId) { incidentCollaborationPost("/affected-services", {service_id: serviceId}); }
});
$(document).on("click", "#incident-resolution-save", function () {
    if (!currentIncident || !incidentCanRespond(currentIncident)) { return; }
    mutateIncident("PATCH", "", {
        row_version: currentIncident.row_version,
        root_cause: String($("#incident-root-cause").val() || ""),
        resolution_summary: String($("#incident-resolution-summary").val() || "")
    });
});
$(document).on("click", "#incident-comment-add", function () {
    if (!currentIncident || !incidentIsCurrent(currentIncident) || !incidentCanRespond(currentIncident)) return;
    const body = String($("#incident-comment-input").val() || "").trim();
    if (!body) { return; }
    const submit = $("#incident-comment-add");
    if (submit.prop("disabled")) { return; }
    const id = currentIncident.id;
    const key = incidentDraftKey(id);
    const draft = incidentDrafts.get(key) || {comment: body};
    const afterId = currentIncident.lastCommentId;
    if (draft.posting || draft.unconfirmed || afterId === undefined) return;
    draft.posting = true;
    incidentDrafts.set(key, draft);
    submit.prop("disabled", true);
    const active = () => currentIncident && incidentDraftKey(currentIncident.id) === key
        && incidentIsCurrent(currentIncident) && incidentDrafts.get(key) === draft;
    apiPost("/api/incidents/" + id + "/comments", {body}, function () {
        delete draft.posting;
        if (incidentDrafts.get(key) !== draft) return;
        confirmIncidentComment(key, body);
        if (active()) refreshCurrentIncident();
    }, function (xhr) {
        delete draft.posting;
        if (incidentWriteUnconfirmed(xhr)) draft.unconfirmed = {body, afterId};
        if (!active()) return;
        if (draft.unconfirmed) {
            requireIncidentReload();
        } else {
            submit.prop("disabled", Boolean(currentIncident.reloadRequired));
            showIncidentDetailsError(xhr);
        }
    });
});

function refreshCurrentIncident() {
    if (currentIncident && currentIncident.id) { loadIncidentDetails(currentIncident.id); }
}

function incidentInlineErrorMessage(xhr) {
    const data = xhr && xhr.responseJSON ? xhr.responseJSON : null;
    let message = data && data.message
        ? data.message
        : (data && data.error ? data.error : getApiErrorMessage(xhr));

    message = String(message || i18n.t("shared.api.request_failed")).trim();
    if (!message) {
        return message;
    }

    message = message.charAt(0).toUpperCase() + message.slice(1);
    if (!/[.!?]$/.test(message)) {
        message += ".";
    }
    return message;
}

function incidentWriteUnconfirmed(xhr) {
    return xhr.status === 0 || xhr.status === 408 || xhr.status >= 500;
}

function requireIncidentReload(message = i18n.t("incidents.workspace.unconfirmed")) {
    currentIncident.reloadRequired = true;
    $("#incident-link-controls").addClass("is-hidden");
    $("#incident-comment-add, #incident-resolution-save, #incident-assign-me, #incident-unassign, "
        + "#incident-linked-alert-groups button, #incident-linked-alert-groups .incident-relation-editor, "
        + "#incident-details-assignee, #incident-details-status, #incident-close-action, #incident-reopen-action")
        .prop("disabled", true);
    $("#incident-details-error").text(message).removeClass("is-hidden");
    $("#incident-details-reload").removeClass("is-hidden");
    document.getElementById("incident-details-error").scrollIntoView({block: "nearest"});
}

function clearIncidentDetailsErrors() {
    $("#incident-details-error").addClass("is-hidden").text("");
    $("#incident-status-error").addClass("is-hidden").text("");
    $("#incident-details-reload").addClass("is-hidden");
}

function showIncidentDetailsError(xhr, conflictKey = "incidents.workspace.conflict", conflictParams = {}) {
    if (currentIncident?.reloadRequired) return;
    $("#incident-details-error")
        .removeClass("is-hidden")
        .text(xhr && xhr.status === 409 ? i18n.t(conflictKey, conflictParams) : incidentInlineErrorMessage(xhr));
    $("#incident-details-reload").toggleClass("is-hidden", !xhr || xhr.status !== 409);
}

function showIncidentStatusError(xhr) {
    $("#incident-status-error")
        .removeClass("is-hidden")
        .text(incidentInlineErrorMessage(xhr));
    if (xhr && xhr.status === 409) { showIncidentDetailsError(xhr); }
}

function mutateIncident(method, suffix, payload) {
    if (!currentIncident || !incidentCanRespond(currentIncident)) { return; }
    const incident = currentIncident;
    const save = $("#incident-resolution-save");
    if (save.prop("disabled")) { return; }
    clearIncidentDetailsErrors();
    save.prop("disabled", true);
    apiRequest(method, "/api/incidents/" + encodeURIComponent(incident.id) + suffix, payload,
        function () {
            if (!incidentIsCurrent(incident)) { return; }
            refreshCurrentIncident();
        }, function (xhr) {
            if (!incidentIsCurrent(incident)) { return; }
            if (method === "PUT") $("#incident-details-assignee").val(incident.assignee_id || "");
            if (incidentWriteUnconfirmed(xhr)) return requireIncidentReload();
            save.prop("disabled", Boolean(incident.reloadRequired));
            showIncidentDetailsError(xhr);
        });
}

function transitionIncident(suffix, payload) {
    if (!currentIncident || !incidentCanRespond(currentIncident)) { return; }
    const controls = $("#incident-details-status, #incident-close-action, #incident-reopen-action");
    if (controls.prop("disabled")) return;
    controls.prop("disabled", true);
    const incident = currentIncident;
    const statusBeforeRequest = currentIncident.workflow_status;
    clearIncidentDetailsErrors();

    apiRequest(
        "POST",
        "/api/incidents/" + encodeURIComponent(currentIncident.id) + suffix,
        payload,
        function () { if (incidentIsCurrent(incident)) { refreshCurrentIncident(); } },
        function (xhr) {
            if (!incidentIsCurrent(incident)) { return; }
            $("#incident-details-status").val(statusBeforeRequest);
            if (incidentWriteUnconfirmed(xhr)) return requireIncidentReload();
            controls.prop("disabled", Boolean(incident.reloadRequired));
            showIncidentStatusError(xhr);
        }
    );
}

function changeIncidentRelation(link, select) {
    const incident = currentIncident;
    const relationType = select.val();
    if (!incident || incident.reloadRequired || relationType === link.relation_type) { return; }
    select.prop("disabled", true);
    clearIncidentDetailsErrors();
    apiRequest("PATCH", "/api/incidents/" + incident.id + "/alert-groups/" + link.alert_group_id,
        {link_id: link.id, row_version: incident.row_version, relation_type: relationType},
        function (updated) {
            if (!incidentIsCurrent(incident)) { return; }
            incident.row_version = updated.incident_row_version;
            currentIncidentLinks = currentIncidentLinks.map(item => item.id === updated.id ? updated : item);
            renderIncidentLinks(currentIncidentLinks, incidentCanRespond(incident));
            loadIncidentEvents(incident, false);
        }, function (xhr) {
            if (!incidentIsCurrent(incident)) { return; }
            select.val(link.relation_type).prop("disabled", Boolean(incident.reloadRequired));
            if (incidentWriteUnconfirmed(xhr)) return requireIncidentReload();
            showIncidentDetailsError(xhr, "incidents.links.conflict");
        });
}

function initIncidentAlertGroupLinkPicker() {
    const element = document.getElementById("incident-link-alert-group-id");
    if (!element || typeof window.TomSelect === "undefined") {
        return null;
    }
    if (element.tomselect) {
        return element.tomselect;
    }

    return new TomSelect(element, {
        create: false,
        allowEmptyOption: false,
        valueField: "id",
        labelField: "label",
        searchField: ["label"], // Never show unrelated cached results.
        maxItems: 1,
        maxOptions: 40,
        loadThrottle: 250,
        placeholder: i18n.t("incidents.links.search_alert_group"),
        shouldLoad: function (query) {
            const text = String(query || "").trim();
            return text.length >= 2 || /^#?\d+$/.test(text);
        },
        onType: function () {
            // Tom Select caches remote results, which otherwise stay in the
            // dropdown after a different search query is entered.
            this.clearOptions();
            this.loadedSearches = {};
        },
        render: {
            no_results: function () {
                return '<div class="no-results">'
                    + escapeIncidentAlertGroupPickerText(i18n.t("incidents.links.no_matches"))
                    + '</div>';
            },
            not_loading: function () {
                return '<div class="no-results">'
                    + escapeIncidentAlertGroupPickerText(i18n.t("incidents.links.type_to_search"))
                    + '</div>';
            },
        },
        load: function (query, callback) {
            const incident = currentIncident;
            if (!incident || !incident.team_id) {
                callback([]);
                return;
            }
            const incidentId = Number(incident.id);
            const search = String(query || "").trim();
            const exactIdSearch = /^#?\d+$/.test(search);
            const params = new URLSearchParams({
                team_id: String(incident.team_id),
                page: "1",
                page_size: "40",
                search: search.replace(/^#(?=\d+$)/, ""),
            });
            const picker = this;
            // A numeric ID is an exact lookup. List search can match many
            // unrelated payload fields before reaching a particular ID.
            const url = exactIdSearch
                ? "/api/alert-groups/" + encodeURIComponent(search.replace(/^#/, ""))
                    + "?events_page=1&events_page_size=1"
                : "/api/alert-groups?" + params.toString();
            $.getJSON(url)
                .done(function (response) {
                    if (!currentIncident || Number(currentIncident.id) !== incidentId
                        || String(picker.control_input.value || "").trim() !== search) {
                        callback([]);
                        return;
                    }
                    const linked = new Set(currentIncidentLinks.map(function (item) {
                        return Number(item.alert_group_id);
                    }));
                    const queryText = search.replace(/^#/, "").toLocaleLowerCase();
                    const candidates = exactIdSearch ? [response] : incidentAsArray(response);
                    const options = candidates.filter(function (group) {
                        return Number(group.team_id) === Number(incident.team_id)
                            && !linked.has(Number(group.id))
                            && !group.merged_into_id;
                    }).map(function (group) {
                        const label = "#" + group.id + " · " + (group.title || "-")
                            + " · " + (group.status || "-")
                            + " · " + (group.service_name || group.service_slug || "-");
                        return {id: String(group.id), label: label, title: group.title};
                    }).filter(function (option) {
                        // Backend search also matches payload/labels which are
                        // not shown here; visible matches are less confusing.
                        return exactIdSearch
                            ? option.id === queryText
                            : option.label.toLocaleLowerCase().includes(queryText);
                    });
                    callback(options);
                })
                .fail(function () { callback([]); });
        },
    });
}

function escapeIncidentAlertGroupPickerText(value) {
    return String(value || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
}

function previewIncidentLinkChange(button, group, relationType, existingLink) {
    const incident = currentIncident;
    if (!incident || !group || !incidentCanRespond(incident)) { return; }
    const version = incident.row_version;
    const action = existingLink ? "unlink" : "link";
    const actionLabel = i18n.t("incidents.actions." + action);
    showAppConfirm({
        title: actionLabel,
        message: i18n.t("incidents.links.preview_" + action, {
            group: "#" + group.id + " " + group.title,
            incident: "#" + incident.id + " " + incident.title,
            relation: i18n.t("incidents.links." + relationType),
        }),
        confirmText: actionLabel,
        type: existingLink ? "warning" : "info",
        confirmClass: existingLink ? "btn-danger" : "btn-primary",
    }).done(function () {
        if (!incidentIsCurrent(incident) || incident.reloadRequired) return;
        clearIncidentDetailsErrors();
        window.AppLoading?.setButtonLoading(button, true);
        const url = "/api/incidents/" + incident.id + "/alert-groups";
        const saved = response => {
            window.AppLoading?.setButtonLoading(button, false);
            if (!incidentIsCurrent(incident)) return;
            incident.row_version = (existingLink ? response.link : response).incident_row_version;
            if (existingLink) {
                currentIncidentLinks = currentIncidentLinks.filter(item => item.id !== existingLink.id);
            } else {
                currentIncidentLinks = currentIncidentLinks.filter(item => item.alert_group_id !== response.alert_group_id);
                currentIncidentLinks.push(response);
                const picker = initIncidentAlertGroupLinkPicker();
                if (picker && picker.getValue() === String(group.id)) {
                    picker.clear(true);
                    picker.clearOptions();
                    picker.loadedSearches = {};
                }
            }
            renderIncidentLinks(currentIncidentLinks, incidentCanRespond(incident));
            loadIncidentEvents(incident, false);
        };
        const failed = xhr => {
            window.AppLoading?.setButtonLoading(button, false);
            if (!incidentIsCurrent(incident)) return;
            if (incidentWriteUnconfirmed(xhr)) return requireIncidentReload();
            const reason = translateKnownApiMessage(xhr.responseJSON?.message) || i18n.t("shared.api.request_failed");
            showIncidentDetailsError(xhr, "incidents.links.preview_conflict", {reason});
            if (xhr.status === 404) $("#incident-details-reload").removeClass("is-hidden");
        };
        if (existingLink) {
            const params = new URLSearchParams({link_id: existingLink.id, row_version: version});
            apiDelete(url + "/" + group.id + "?" + params, saved, failed);
        } else {
            apiPost(url, {alert_group_id: Number(group.id), relation_type: relationType, row_version: version}, saved, failed);
        }
    });
}

$(document).on("click", "#reload-incidents", function () { loadIncidents(); });
$(document).on("input", "#incidents-search", function () {
    clearTimeout(incidentsSearchTimer);
    incidentsSearchTimer = setTimeout(function () {
        incidentsCurrentPage = 1;
        saveIncidentListFilters(); loadIncidents();
    }, 250);
});
$(document).on("change", "#incidents-status-filter", function () { incidentsCurrentPage = 1; saveIncidentListFilters(); loadIncidents(); });
$(document).on("change", "#incidents-page-size", function () {
    incidentsPageSize = parseInt($(this).val(), 10) || 25;
    incidentsCurrentPage = 1;
    saveIncidentListFilters(); loadIncidents();
});
$(document).on("click", "#incidents-prev-page", function () { if (incidentsCurrentPage > 1) { incidentsCurrentPage -= 1; saveIncidentListFilters(); loadIncidents(); } });
$(document).on("click", "#incidents-next-page", function () { if (incidentsCurrentPage < Number(incidentsPagination.pages || 0)) { incidentsCurrentPage += 1; saveIncidentListFilters(); loadIncidents(); } });

$(document).on("click", "#open-incident-create-modal", openIncidentCreateModal);
$(document).on("click", "#close-incident-create-modal, #cancel-incident-create", function () { closeAppModal("#incident-create-modal"); });
$(document).on("change", "#incident-create-team", function () {
    loadIncidentTeamOptions(Number($(this).val() || 0), "#incident-create-service", "#incident-create-assignee");
});
$(document).on("click", "#save-incident-create", saveIncidentCreate);

// The Incident workspace is a page, not a dismissible modal overlay.

$(document).on("change", "#incident-details-status", function () {
    if (!currentIncident || $(this).val() === currentIncident.workflow_status) { return; }
    transitionIncident("/status", {
        row_version: currentIncident.row_version,
        status: $(this).val(),
    });
});
$(document).on("change", "#incident-details-assignee", function () {
    mutateIncident("PUT", "/assignee", {
        row_version: currentIncident.row_version,
        assignee_id: $(this).val() ? Number($(this).val()) : null,
    });
});
$(document).on("click", "#incident-assign-me", function () {
    mutateIncident("PUT", "/assignee/me", {row_version: currentIncident.row_version});
});
$(document).on("click", "#incident-unassign", function () {
    mutateIncident("PUT", "/assignee", {row_version: currentIncident.row_version, assignee_id: null});
});
$(document).on("click", "#incident-close-action", function () {
    transitionIncident("/close", {row_version: currentIncident.row_version});
});
$(document).on("click", "#incident-reopen-action", function () {
    transitionIncident("/reopen", {row_version: currentIncident.row_version});
});
$(document).on("click", "#incident-link-alert-group", function () {
    const picker = initIncidentAlertGroupLinkPicker();
    if (picker) {
        previewIncidentLinkChange(this, picker.options[picker.getValue()], $("#incident-link-relation").val());
    }
});

$(document).on("click", "#incident-details-reload", refreshCurrentIncident);
