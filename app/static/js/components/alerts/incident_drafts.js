function renderIncidentDraft(alert, modal) {
    const section = modal.find("#alert-incident-draft");
    const draft = alert?.incident_draft;
    const form = section.find("form");
    const editable = Boolean(draft && canRespondObject(alert));
    const key = draft ? draft.id + ":" + editable : null;
    // Keep unsaved edits if another action refreshes this same proposal.
    if (key && key === section.data("draftKey")) return;
    section.data("draftKey", key).toggleClass("is-hidden", !draft);
    form.off(".draft").toggleClass("is-hidden", !editable);
    const conflict = section.find("[data-draft-conflict]").addClass("is-hidden");
    conflict.find("button").off("click.draft");
    form.find("input, textarea").val("");
    section.find("[data-draft-preview], [data-draft-context]").empty();
    if (!draft) return;

    const roles = (draft.participant_roles || []).map(role => i18n.t("incidents.workspace.role." + role));
    section.find("[data-draft-roles]").toggleClass("is-hidden", !roles.length)
        .text(roles.length ? i18n.t("orchestrations.participant.draft", {roles: roles.join(", ")}) : "");
    section.find("[data-draft-context]").text([
        alert.team_name || alert.team_slug,
        alert.service_id ? alertServiceLabel(alert) : "",
        formatDateTimeMinutes(draft.created_at),
    ].filter(Boolean).join(" · "));
    section.find("[data-draft-preview]").text(editable ? "" :
        [draft.title, draft.priority?.toUpperCase()].filter(Boolean).join(" · "));
    if (!editable) return;

    const t = key => i18n.t("alert_details.draft." + key);
    const current = () => currentDetailsAlertId === alert.id && section.data("draftKey") === key;
    const buttons = form.find("button").prop("disabled", false);
    const title = form.find("#alert-draft-title").val(draft.title);
    const description = form.find("#alert-draft-description");
    const priority = form.find("#alert-draft-priority").empty();
    const initial = $("<option>").val(draft.priority || "").text(draft.priority?.toUpperCase() || t("default_priority"));
    priority.append(initial);
    loadIncidentPriorities(function () {
        if (!current()) return;
        renderIncidentPriorityOptions(priority, draft.priority);
        if (!draft.priority || !priority.val()) priority.prepend(initial).val(initial.val());
    });

    function reload() {
        showAlertDetails(alert.id);
        loadAlerts();
    }

    function decide(decision, payload) {
        if (!current() || buttons.is(":disabled")) return;
        buttons.prop("disabled", true);
        conflict.addClass("is-hidden");
        apiPost("/api/alert-groups/" + alert.id + "/incident-drafts/" + draft.id + "/" + decision, payload,
            function (result) {
                if (!current()) return;
                if (result.incident_id) {
                    closeAlertDetailsModal({updateUrl: false});
                    navigate("/incidents/" + result.incident_id, true);
                } else {
                    reload();
                }
            },
            function (xhr) {
                if (!current()) return;
                buttons.prop("disabled", false);
                if (xhr.status === 409) {
                    conflict.removeClass("is-hidden");
                } else {
                    showApiError(xhr);
                }
            }
        );
    }

    conflict.find("button").on("click.draft", reload);
    form.on("submit.draft", function (event) {
        event.preventDefault();
        decide("confirm", {
            title: title.val().trim(),
            description: description.val().trim() || null,
            priority: priority.val() || null,
        });
    });
    form.on("click.draft", "[data-draft-dismiss]", function () {
        showAppConfirm({
            title: t("title"), message: t("dismiss_prompt"), confirmText: t("dismiss"), confirmClass: "btn-warning",
        }).done(() => decide("dismiss", {}));
    });
}
