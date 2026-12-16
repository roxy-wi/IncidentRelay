/* Reuse the workspace's permission-filtered links for the split selection. */
function incidentSplitLabel(row) {
    const name = "#" + row.id + " " + (row.title || row.name);
    return row.relation_type
        ? [name, i18n.t("incidents.links." + row.relation_type), statusLabel(row.status)].join(" · ")
        : name;
}

function renderIncidentSplitChoices(kind, rows) {
    const choices = $("#incident-split-" + kind).empty();
    choices.closest("fieldset").toggleClass("is-hidden", !rows.length);
    for (const row of rows) {
        const input = $("<input>").attr("type", "checkbox").val(row.id);
        choices.append($("<label>").append(input, $("<span>").text(incidentSplitLabel(row))));
    }
    choices.trigger("split:changed");
}

function renderIncidentSplitControls(incident) {
    const panel = $("#incident-split").off(".split").prop("open", false).addClass("is-hidden");
    const title = $("#incident-split-title").val("").prop("disabled", false);
    const preview = $("#incident-split-preview").off(".split").removeClass("is-hidden").prop("disabled", true);
    const result = $("#incident-split-result").empty();
    panel.find("fieldset").addClass("is-hidden").children("div").empty();
    if (!incidentCanRespond(incident) || !incident.team_id ||
        ["closed", "cancelled"].includes(incident.workflow_status)) return;

    const t = (key, params) => i18n.t("incidents.split." + key, params);
    const url = "/api/incidents/" + incident.id + "/split";
    const selected = kind => $("#incident-split-" + kind + " input:checked").get().map(el => Number(el.value));
    let attempt = 0;
    let saving = false;
    panel.on("input.split split:changed.split", () => {
        if (saving) return;
        attempt++;
        result.empty();
        panel.toggleClass("is-hidden", !panel.find("input:checkbox").length);
        preview.removeClass("is-hidden").prop("disabled", !title.val().trim() || !panel.find("input:checked").length);
    });

    preview.on("click.split", () => {
        const generation = ++attempt;
        const current = () => incidentIsCurrent(incident) && generation === attempt;
        const data = {title: title.val().trim(), alert_group_ids: selected("groups"), service_ids: selected("services")};
        preview.prop("disabled", true);
        result.empty();
        const failed = xhr => {
            if (!current()) return;
            saving = false;
            panel.find("input").prop("disabled", false);
            const conflict = xhr.status === 409;
            result.empty().append($("<p>").attr("role", "alert").text(conflict ? t("stale") : getApiErrorMessage(xhr)));
            result.append($("<button>").attr("type", "button").addClass("btn btn-secondary")
                .text(i18n.t("incidents.workspace.reload")).on("click", refreshCurrentIncident));
            preview.toggleClass("is-hidden", conflict).prop("disabled", conflict);
        };
        apiPost(url + "/preview", data, plan => {
            if (!current()) return;
            preview.addClass("is-hidden");
            result.append($("<p>").text(t("summary", {
                source: "#" + plan.source.id + " " + plan.source.title, target: plan.target.title,
            })));
            function list(key, rows, path) {
                if (!rows.length) return;
                const items = $("<ul>");
                for (const row of rows) {
                    items.append($("<li>").append($("<a>").attr({
                        href: path + row.id, target: "_blank", rel: "noopener",
                    }).text(incidentSplitLabel(row))));
                }
                result.append($("<strong>").text(i18n.t(key)), items);
            }
            list("incidents.links.title", plan.alert_groups, "/alerts/");
            list("incidents.workspace.affected_services", plan.services, "/services?service_id=");
            const confirm = $("<button>").attr("type", "button").addClass("btn btn-primary").text(t("confirm"));
            result.append(confirm.on("click", () => {
                if (!current() || saving) return;
                saving = true;
                confirm.prop("disabled", true);
                panel.find("input").prop("disabled", true);
                apiPost(url, {...data, preview_token: plan.preview_token}, saved => {
                    if (current()) openIncidentDetailsPage(saved.target_incident_id);
                }, failed);
            }));
        }, failed);
    });
}
