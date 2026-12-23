let alertCommentsRequest = 0;

function loadAlertComments(groupId) {
    const list = $("#alert-comments-list");

    if (!list.length) {
        return;
    }

    list.empty().append(
        $("<div>")
            .addClass("help-text")
            .text(i18n.t("alert_details.loading.comments"))
    );

    const request = ++alertCommentsRequest;
    const isCurrent = () => request === alertCommentsRequest && Number(groupId) === currentDetailsAlertId;
    apiGet("/api/alert-groups/" + groupId + "/comments", function (comments) {
        if (!isCurrent()) return;
        comments = asArray(comments);
        list.empty();

        if (!comments.length) {
            list.append(
                $("<div>")
                    .addClass("alert-comments-empty")
                    .text(i18n.t("alert_details.comments.empty"))
            );
            return;
        }

        comments.forEach(function (comment) {
            list.append(renderAlertComment(comment));
        });
    }, function (xhr) {
        if (isCurrent()) list.empty().append($("<div>").attr("role", "alert").text(getApiErrorMessage(xhr)));
    });
}

function renderAlertComment(comment) {
    const user = comment.user || {};
    const author = (
        user.display_name ||
        user.username ||
        user.email ||
        i18n.t("alert_details.comments.unknown_user")
    );

    const article = $("<article>")
        .addClass("alert-comment")
        .attr("data-comment-id", comment.id);

    const meta = $("<div>")
        .addClass("alert-comment-meta")
        .append(UserAppearance.label(comment.user, author));

    const timeText = comment.edited
        ? formatDateTimeMinutes(comment.created_at) + " · " + i18n.t("alert_details.comments.edited") + " " + formatDateTimeMinutes(comment.updated_at)
        : formatDateTimeMinutes(comment.created_at);

    meta.append($("<span>").text(timeText));
    if (comment.source === "max") {
        meta.append($("<span>").addClass("muted").text(comment.author_is_fallback
            ? i18n.t("alert_details.comments.max_unknown_author")
            : "MAX"));
    }

    const body = $("<div>")
        .addClass("alert-comment-body")
        .text(comment.body || "");

    article.append(meta);
    article.append(body);

    if (currentDetailsAlertCanRespond) {
        article.append(renderAlertCommentActions(comment));
    }

    return article;
}
$(document)
    .off("submit.alertComments", "#alert-comment-form")
    .on("submit.alertComments", "#alert-comment-form", function (event) {
        event.preventDefault();

        const form = $(this);
        const groupId = form.attr("data-group-id");
        const textarea = form.find("#alert-comment-body");
        const body = textarea.val() || "";

        if (!groupId) {
            showAppError(i18n.t("alert_details.comments.group_missing"));
            return;
        }
        if (!currentDetailsAlertCanRespond || Number(groupId) !== currentDetailsAlertId) return;

        if (!body.trim()) {
            showAppError(i18n.t("alert_details.comments.empty_error"), i18n.t("alert_details.validation_error"));
            return;
        }

        const submit = form.find('button[type="submit"]');
        if (submit.prop("disabled")) return;
        const submission = {};
        form.data("submission", submission);
        const isCurrent = () => form.data("submission") === submission && Number(groupId) === currentDetailsAlertId;
        submit.prop("disabled", true);
        apiPost(
            "/api/alert-groups/" + groupId + "/comments",
            {
                body: body
            },
            function () {
                if (!isCurrent()) return;
                submit.prop("disabled", false);
                if (textarea.val() === body) textarea.val("");
                refreshAlertCommentsAndEvents(groupId);
                loadAlerts();
            },
            function (xhr) {
                if (!isCurrent()) return;
                submit.prop("disabled", false);
                showApiError(xhr);
            }
        );
    });
function prepareAlertComments(alert, modal) {
    const form = modal.find("#alert-comment-form");
    const refreshButton = modal.find("#alert-comments-refresh");

    if (!form.length) {
        return;
    }

    if (Number(form.attr("data-group-id")) !== alert.id) {
        form.find("#alert-comment-body").val("");
        form.find('button[type="submit"]').prop("disabled", false);
    }
    form.attr("data-group-id", alert.id);

    refreshButton.attr("data-group-id", alert.id);

    form.toggle(currentDetailsAlertCanRespond);

    loadAlertComments(alert.id);
}
function refreshAlertCommentsAndEvents(groupId) {
    if (!groupId || Number(groupId) !== currentDetailsAlertId) {
        return;
    }

    loadAlertComments(groupId);

    loadAlertEventsPage(groupId, 1, false);
}
function renderAlertCommentActions(comment) {
    return $("<div>")
        .addClass("alert-comment-actions")
        .append(
            $("<button>")
                .attr("type", "button")
                .addClass("btn btn-secondary btn-small alert-comment-edit")
                .text(i18n.t("alert_details.actions.edit"))
        )
        .append(
            $("<button>")
                .attr("type", "button")
                .addClass("btn btn-danger btn-small alert-comment-delete")
                .text(i18n.t("alert_details.actions.delete"))
        );
}
function startEditAlertComment(article) {
    const body = article.find(".alert-comment-body").first();
    const actions = article.find(".alert-comment-actions").first();
    const currentBody = body.text();

    body
        .addClass("is-editing")
        .empty()
        .append(
            $("<textarea>")
                .addClass("form-control alert-comment-edit-body")
                .attr("rows", "3")
                .attr("maxlength", "5000")
                .val(currentBody)
        );

    actions
        .empty()
        .append(
            $("<button>")
                .attr("type", "button")
                .addClass("btn btn-primary btn-small alert-comment-save")
                .text(i18n.t("alert_details.actions.save"))
        )
        .append(
            $("<button>")
                .attr("type", "button")
                .addClass("btn btn-secondary btn-small alert-comment-cancel")
                .attr("data-original-body", currentBody)
                .text(i18n.t("alert_details.actions.cancel"))
        );
}


function cancelEditAlertComment(article) {
    const body = article.find(".alert-comment-body").first();
    const actions = article.find(".alert-comment-actions").first();
    const originalBody = article.find(".alert-comment-cancel").attr("data-original-body") || "";

    body
        .removeClass("is-editing")
        .empty()
        .text(originalBody);

    actions
        .empty()
        .append(
            $("<button>")
                .attr("type", "button")
                .addClass("btn btn-secondary btn-small alert-comment-edit")
                .text(i18n.t("alert_details.actions.edit"))
        )
        .append(
            $("<button>")
                .attr("type", "button")
                .addClass("btn btn-danger btn-small alert-comment-delete")
                .text(i18n.t("alert_details.actions.delete"))
        );
}
function confirmDeleteAlertComment(onConfirm) {
    if (typeof showAppDialog === "function") {
        showAppDialog({
            type: "warning",
            title: i18n.t("alert_details.comments.delete_title"),
            message: i18n.t("alert_details.comments.delete_message"),
            confirmText: i18n.t("alert_details.actions.delete"),
            cancelText: i18n.t("alert_details.actions.cancel")
        }).done(function () {
            onConfirm();
        });

        return;
    }

    if (window.confirm(i18n.t("alert_details.comments.delete_message"))) {
        onConfirm();
    }
}
$(document)
    .off("click.alertCommentsRefresh", "#alert-comments-refresh")
    .on("click.alertCommentsRefresh", "#alert-comments-refresh", function () {
        const groupId = $(this).attr("data-group-id")
            || $("#alert-comment-form").attr("data-group-id")
            || currentDetailsAlertId;

        loadAlertComments(groupId);
    });


$(document)
    .off("click.alertCommentEdit", ".alert-comment-edit")
    .on("click.alertCommentEdit", ".alert-comment-edit", function () {
        const article = $(this).closest(".alert-comment");
        startEditAlertComment(article);
    });


$(document)
    .off("click.alertCommentCancel", ".alert-comment-cancel")
    .on("click.alertCommentCancel", ".alert-comment-cancel", function () {
        const article = $(this).closest(".alert-comment");
        cancelEditAlertComment(article);
    });


$(document)
    .off("click.alertCommentSave", ".alert-comment-save")
    .on("click.alertCommentSave", ".alert-comment-save", function () {
        const article = $(this).closest(".alert-comment");
        const commentId = article.attr("data-comment-id");
        const groupId = $("#alert-comment-form").attr("data-group-id") || currentDetailsAlertId;
        const textarea = article.find(".alert-comment-edit-body").first();
        const body = textarea.val() || "";

        if (!groupId || !commentId) {
            showAppError(i18n.t("alert_details.comments.id_missing"));
            return;
        }

        if (!body.trim()) {
            showAppError(i18n.t("alert_details.comments.empty_error"), i18n.t("alert_details.validation_error"));
            return;
        }

        apiPut(
            "/api/alert-groups/" + groupId + "/comments/" + commentId,
            {
                body: body
            },
            function () {
                refreshAlertCommentsAndEvents(groupId);
            }
        );
    });


$(document)
    .off("click.alertCommentDelete", ".alert-comment-delete")
    .on("click.alertCommentDelete", ".alert-comment-delete", function () {
        const article = $(this).closest(".alert-comment");
        const commentId = article.attr("data-comment-id");
        const groupId = $("#alert-comment-form").attr("data-group-id") || currentDetailsAlertId;

        if (!groupId || !commentId) {
            showAppError(i18n.t("alert_details.comments.id_missing"));
            return;
        }

        confirmDeleteAlertComment(function () {
            apiDelete(
                "/api/alert-groups/" + groupId + "/comments/" + commentId,
                function () {
                    refreshAlertCommentsAndEvents(groupId);
                }
            );
        });
    });
