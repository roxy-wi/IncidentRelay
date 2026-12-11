/* Merge controls belong to the Incident currently open in the workspace. */
function renderIncidentMergeControls(incident) {
    const panel = $("#incident-merge").prop("open", false);
    const select = $("#incident-merge-target");
    const result = $("#incident-merge-result").empty();
    const preview = $("#incident-merge-preview").prop("disabled", true);
    const available = incidentCanRespond(incident) && incident.team_id &&
        !["closed", "cancelled"].includes(incident.workflow_status);
    panel.toggleClass("is-hidden", !available);
    destroyTomSelectIfExists(select[0]);
    select.empty().append($("<option>").val(""));
    if (!available) return;

    let attempt = 0;
    const t = (key, params) => i18n.t("incidents.merge." + key, params);
    const label = row => "#" + row.id + " " + row.title;
    initSearchableSelect(select, {
        valueField: "id", labelField: "label", searchField: ["label"], maxItems: 1,
        placeholder: t("target"), loadThrottle: 250,
        shouldLoad: query => query.trim().length >= 2 || /^#?\d+$/.test(query.trim()),
        onType() {
            this.clearOptions();
            this.loadedSearches = {};
            result.children(".merge-search-error").remove();
        },
        load(query, callback) {
            const term = query.trim();
            const current = () => incidentIsCurrent(incident) && select[0].tomselect === this &&
                this.control_input.value.trim() === term;
            const id = /^#?(\d+)$/.exec(term);
            const params = new URLSearchParams({team_id: incident.team_id, search: term, page_size: 40});
            [...INCIDENT_ACTIVE_STATUSES, "resolved"].forEach(status => params.append("status", status));
            apiGet(id ? "/api/incidents/" + id[1] : "/api/incidents?" + params, data => {
                if (!current()) return callback([]);
                const options = (id ? [data] : data.items).filter(row => row.id !== incident.id &&
                    row.team_id === incident.team_id && !["closed", "cancelled"].includes(row.workflow_status));
                callback(options.map(row => ({id: row.id, label: label(row)})));
            }, xhr => {
                if (current() && xhr.status !== 404) {
                    result.children(".merge-search-error").remove();
                    result.append($("<p>").addClass("merge-search-error").attr("role", "alert")
                        .text(getApiErrorMessage(xhr)));
                }
                callback([]);
            });
        },
    });
    select.off("change.merge").on("change.merge", function () {
        attempt++;
        result.empty();
        preview.prop("disabled", !select.val());
    });
    preview.off("click.merge").on("click.merge", function () {
        const targetId = Number(select.val());
        const generation = ++attempt;
        const current = () => incidentIsCurrent(incident) && generation === attempt;
        const url = "/api/incidents/" + incident.id + "/merge";
        const failed = xhr => {
            if (!current()) return;
            const reason = xhr.responseJSON?.message;
            const key = {
                "The merge preview is out of date. Refresh it before confirming.": "stale",
                "Only open incidents can be merged": "terminal",
                "Merge resources changed or are busy. Refresh the preview.": "stale",
            }[reason];
            result.empty().append($("<p>").attr("role", "alert").text(key ? t(key) : getApiErrorMessage(xhr)));
            preview.prop("disabled", false);
        };
        preview.prop("disabled", true);
        result.empty();
        apiPost(url + "/preview", {target_incident_id: targetId}, plan => {
            if (!current()) return;
            preview.prop("disabled", false);
            result.append($("<p>").text(t("summary", {source: label(plan.source), target: label(plan.target)})));
            function list(title, rows) {
                if (!rows.length) return;
                const items = $("<ul>");
                rows.forEach(text => items.append($("<li>").text(text)));
                result.append($("<strong>").text(title), items);
            }
            list(i18n.t("incidents.links.title"), plan.alert_groups.map(row => {
                const types = [row.relation_type];
                if (row.result_type !== row.relation_type) types.push(row.result_type);
                return label(row) + " · " + types.map(type => i18n.t("incidents.links." + type)).join(" → ");
            }));
            list(i18n.t("incidents.workspace.affected_services"), plan.services.map(row =>
                "#" + row.id + " " + row.name + (row.already_linked ? " · " + t("existing") : "")));
            if (plan.pending_request_count) {
                result.append($("<p>").text(t("requests", {count: plan.pending_request_count})));
            }
            const confirm = $("<button>").attr("type", "button").addClass("btn btn-danger").text(t("confirm"));
            let acknowledge;
            if (plan.primary_conflict) {
                acknowledge = $("<input>").attr("type", "checkbox")
                    .on("change", () => confirm.prop("disabled", !acknowledge.prop("checked")));
                confirm.prop("disabled", true);
                result.append($("<p>").append($("<label>").append(acknowledge, " " + t("primary", {
                    source: plan.primary_conflict.source_id, target: plan.primary_conflict.target_id,
                }))));
            }
            result.append(confirm.on("click", () => {
                if (!current()) return;
                confirm.prop("disabled", true);
                preview.prop("disabled", true);
                apiPost(url, {target_incident_id: targetId, preview_token: plan.preview_token,
                    keep_target_primary: Boolean(acknowledge?.prop("checked"))}, saved => {
                    if (current()) openIncidentDetailsPage(saved.merged_into_id);
                }, failed);
            }));
        }, failed);
    });
}
