/* Channel assignment uses the owner's templates. The library lists every accessible team. */
const templateEndpoint = "/api/channels/templates";
let assignmentTemplates = [];
let assignmentRequest = 0;
let libraryRequest = 0;
let editorTemplate = null;
let previewRequest = 0;
let previewChannelsRequest = 0;

function fillTemplateAssignment(selected) {
    const picker = $("#channel-template").empty()
        .append($("<option>").val("").text(i18n.t("channels.templates.default")));
    const channel = channelsCache.find(row => row.id === Number($("#channel-id").val()));
    const type = $("#channel-type").val();
    assignmentTemplates.filter(row => (row.enabled || row.id === channel?.template_id)
        && row.channel_types.includes(type)).forEach(row => {
        const name = row.enabled ? row.name : row.name + " (" + i18n.t("channels.status.disabled") + ")";
        picker.append($("<option>").val(row.id).text(name));
    });
    picker.val(String(selected || ""));
    if (picker.val() === null) picker.val("");
}

function loadChannelTemplates(selected) {
    const teamId = Number($("#channel-team").val());
    const request = ++assignmentRequest;
    assignmentTemplates = [];
    fillTemplateAssignment();
    $("#save-channel, #channel-form-templates").prop("disabled", true);
    if (!teamId) return;
    apiGet(templateEndpoint + "?team_id=" + teamId, rows => {
        if (request !== assignmentRequest || teamId !== Number($("#channel-team").val())) return;
        assignmentTemplates = rows;
        fillTemplateAssignment(selected);
        $("#save-channel, #channel-form-templates").prop("disabled", false);
    }, xhr => { if (request === assignmentRequest) showApiError(xhr); });
}

function refreshTemplateList(focusId) {
    const request = ++libraryRequest;
    const body = $("#channel-template-rows").empty();
    const status = $("#channel-templates-status").text(i18n.t("common.loading"));
    const newButton = $("#template-create").prop("disabled", true);
    loadUiTeams(teams => {
        if (request !== libraryRequest) return;
        channelTeamsCache = teams;
        newButton.prop("disabled", !teams.some(team => canCreateTeamObject(team, "can_write_resources")));
        apiGet(templateEndpoint, rows => {
            if (request !== libraryRequest) return;
            status.text(rows.length ? "" : i18n.t("channels.templates.empty"));
            rows.forEach(row => {
                let name = $("<span>");
                if (row.can_edit) {
                    name = $("<button>").attr({type: "button", "aria-haspopup": "dialog", "data-template-id": row.id})
                        .addClass("name-button").on("click", () => openTemplateEditor(row));
                }
                body.append($("<tr>").append(
                    $("<td>").append(name.text(row.name)),
                    $("<td>").text(row.team_name),
                    $("<td>").text(row.kind === "json" ? "Webhook JSON" : i18n.t("channels.templates.message")),
                    $("<td>").append(renderStatusBadge(row.enabled, i18n.t("channels.status.enabled"),
                        i18n.t("channels.status.disabled")))
                ));
            });
            if (focusId) body.find('[data-template-id="' + focusId + '"]').trigger("focus");
        }, xhr => { if (request === libraryRequest) status.text(getApiErrorMessage(xhr)); });
    });
}

function openTemplateList(event) {
    const opener = $(event.currentTarget);
    const channelForm = opener.closest("#channel-form-modal").prop("inert", true);
    const list = openAppModal("#channel-templates-modal");
    list.one("appmodal:closed", () => {
        ++libraryRequest;
        if (channelForm.length) {
            channelForm.prop("inert", false);
            loadChannelTemplates($("#channel-template").val());
        }
        opener.trigger("focus");
    });
    list.find(".app-modal-close").trigger("focus");
    refreshTemplateList();
}

function setTemplateKind() {
    const json = $("#template-kind").val() === "json";
    $("#template-subject-field, #template-help-message").prop("hidden", json);
    $("#template-help-json").prop("hidden", !json);
}

function loadTemplatePreviewChannels() {
    const request = ++previewChannelsRequest;
    const teamId = Number($("#template-team").val());
    const json = $("#template-kind").val() === "json";
    const picker = $("#template-channel").empty()
        .append($("<option>").val("").text(i18n.t("channels.templates.generic_preview")));
    if ($("#channel-form-modal").hasClass("is-open") && teamId === Number($("#channel-team").val())
        && (!json || $("#channel-type").val() === "webhook")) {
        picker.append($("<option>").val("draft").text(i18n.t("channels.form.channel"))).val("draft");
    }
    apiGet("/api/channels?team_id=" + teamId, rows => {
        if (request !== previewChannelsRequest) return;
        rows.filter(row => !json || row.channel_type === "webhook").forEach(row => {
            picker.append($("<option>").val(row.id).text(row.name));
        });
    }, xhr => { if (request === previewChannelsRequest) showApiError(xhr); });
}

function openTemplateEditor(row = null) {
    editorTemplate = row;
    const teamPicker = $("#template-team").empty().prop("disabled", !!row);
    if (row) {
        teamPicker.append($("<option>").val(row.team_id).text(row.team_name));
    } else {
        channelTeamsCache.filter(team => canCreateTeamObject(team, "can_write_resources"))
            .forEach(team => teamPicker.append($("<option>").val(team.id).text(team.name)));
        if ($("#channel-form-modal").hasClass("is-open")) teamPicker.val($("#channel-team").val());
        else selectPreferredTeam("#template-team");
    }
    if (!teamPicker.val()) return;

    const kind = row?.kind || "message";
    $("#template-editor-title").text(i18n.t(row ? "channels.templates.edit" : "channels.templates.new"));
    $("#template-name").val(row?.name || "");
    $("#template-kind").val(kind).prop("disabled", !!row);
    $("#template-enabled").prop("checked", row?.enabled ?? true);
    $("#template-subject").val(row?.subject || "");
    $("#template-body").val(kind === "json" ? JSON.stringify(row.body, null, 2) : row?.body || "{{ title }}");
    $("#template-event").val("notification");
    $("#template-group").val("");
    $("#template-output").empty();
    $("#template-delete").toggle(!!row);
    setTemplateKind();
    loadTemplatePreviewChannels();
    const list = $("#channel-templates-modal").prop("inert", true);
    const editor = openAppModal("#channel-template-editor");
    editor.one("appmodal:closed", () => {
        ++previewRequest;
        ++previewChannelsRequest;
        list.prop("inert", false);
        const previous = row && list.find('[data-template-id="' + row.id + '"]');
        (previous?.length ? previous : $("#template-create")).trigger("focus");
    });
    $("#template-name").trigger("focus");
}

function submitTemplate(preview) {
    const editor = $("#channel-template-editor");
    const kind = $("#template-kind").val();
    const draft = {team_id: Number($("#template-team").val()), kind, body: $("#template-body").val(),
        subject: kind === "message" ? $("#template-subject").val() : ""};
    if (!preview && !$("#template-name")[0].reportValidity()) return;
    const output = $("#template-output").empty();
    const request = ++previewRequest;
    if (kind === "json") {
        try { draft.body = JSON.parse(draft.body); }
        catch (error) { output.text(error.message); return; }
    }
    if (preview) {
        if (!$("#template-group")[0].reportValidity()) return;
        draft.alert_group_id = Number($("#template-group").val()) || null;
        draft.event_type = $("#template-event").val();
        if ($("#template-channel").val() === "draft") {
            draft.channel_type = $("#channel-type").val();
            if (draft.channel_type === "email") draft.email_recipient_mode = $("#cfg-email-recipient-mode").val();
        } else {
            draft.channel_id = Number($("#template-channel").val()) || null;
        }
        apiPost(templateEndpoint + "/preview", draft, data => {
            if (request !== previewRequest) return;
            output.text(kind === "json" ? JSON.stringify(data.result, null, 2)
                : [data.result.subject, data.result.body].filter(Boolean).join("\n\n"));
        }, xhr => { if (request === previewRequest) output.text(getApiErrorMessage(xhr)); });
        return;
    }
    draft.name = $("#template-name").val();
    draft.enabled = $("#template-enabled").is(":checked");
    draft.version = editorTemplate?.version || 0;
    setAppModalSaving(editor, true);
    const saved = data => {
        setAppModalSaving(editor, false);
        closeAppModal(editor);
        refreshTemplateList(data.id);
    };
    const failed = xhr => {
        setAppModalSaving(editor, false);
        output.text(getApiErrorMessage(xhr));
    };
    if (editorTemplate) apiPut(templateEndpoint + "/" + editorTemplate.id, draft, saved, failed);
    else apiPost(templateEndpoint, draft, saved, failed);
}

$(document).on("change", "#channel-team", () => loadChannelTemplates());
$(document).on("change", "#channel-type", () => fillTemplateAssignment($("#channel-template").val()));
$(document).on("click", "#open-channel-templates, #channel-form-templates", openTemplateList);
$(document).on("click", "#template-create", () => openTemplateEditor());
$(document).on("keydown", "#channel-templates-modal, #channel-template-editor", function (event) {
    if (event.key !== "Tab" || $("#app-dialog-modal").hasClass("is-open")) return;
    const controls = $(this).find(":input:enabled:visible");
    const edge = event.shiftKey ? controls.first() : controls.last();
    if (document.activeElement === edge[0]) {
        event.preventDefault();
        (event.shiftKey ? controls.last() : controls.first()).trigger("focus");
    }
});
$(document).on("change", "#template-team, #template-kind", function () {
    if (this.id === "template-team") $("#template-group").val("");
    if (this.id === "template-kind") {
        const body = $("#template-body");
        const jsonExample = $("#template-help-json code").text();
        if (this.value === "json" && body.val() === "{{ title }}") body.val(jsonExample);
        if (this.value === "message" && body.val() === jsonExample) body.val("{{ title }}");
        setTemplateKind();
    }
    loadTemplatePreviewChannels();
});
$(document).on("input change", "#channel-template-editor :input", () => {
    ++previewRequest;
    $("#template-output").empty();
});
$(document).on("click", "#template-preview", () => submitTemplate(true));
$(document).on("click", "#template-save", () => submitTemplate(false));
$(document).on("click", "#template-delete", () => {
    const row = editorTemplate;
    if (!row) return;
    confirmChannelAction({title: i18n.t("channels.actions.delete"), message: row.name,
        confirmText: i18n.t("channels.actions.delete"), confirmClass: "btn-danger"}, () => {
        const editor = $("#channel-template-editor");
        setAppModalSaving(editor, true);
        apiDelete(templateEndpoint + "/" + row.id + "?team_id=" + row.team_id + "&version=" + row.version, () => {
            setAppModalSaving(editor, false);
            closeAppModal(editor);
            refreshTemplateList();
        }, xhr => {
            setAppModalSaving(editor, false);
            $("#template-output").text(getApiErrorMessage(xhr));
        });
    });
});
