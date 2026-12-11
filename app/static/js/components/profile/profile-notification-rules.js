(function () {
    const RULES_URL = "/api/profile/notification-rules";
    let notificationRulesCache = [];

    document.addEventListener("DOMContentLoaded", function () {
        if (!document.getElementById("notification-rules-card")) {
            return;
        }

        bindNotificationRuleEvents();
        loadNotificationRules();
    });

    function toggleResponderEvent() {
        const available = ["telegram", "mattermost", "max", "slack"].includes($("#notification-rule-method").val());
        const box = $(".notification-rule-event-type[value=responder_requested]");
        box.closest("label").toggle(available);
        if (!available) box.prop("checked", false);
    }

    function bindNotificationRuleEvents() {
        $("#notification-rule-method").on("change", toggleResponderEvent);
        $("#open-notification-rule-modal").off("click").on("click", function () {
            resetNotificationRuleForm();
            openNotificationRuleModal();
        });

        $("#reload-notification-rules-btn").off("click").on("click", function () {
            loadNotificationRules();
        });

        $("#save-notification-rule-btn").off("click").on("click", function () {
            saveNotificationRule();
        });

        $("#close-notification-rule-modal, #cancel-notification-rule")
            .off("click")
            .on("click", function () {
                closeNotificationRuleModal();
            });
    }

    function openNotificationRuleModal(priorities = []) {
        const select = $("#notification-rule-priorities").empty();
        // Preserve saved slugs even if loading the catalog fails or a priority was retired.
        priorities.forEach(slug => select.append(new Option(slug.toUpperCase(), slug, true, true)));
        const ruleId = $("#notification-rule-id").val();
        apiGet("/api/alert-groups/priorities", function (items) {
            if (ruleId !== $("#notification-rule-id").val()) return;
            for (const item of items) {
                if (!Array.from(select[0].options).some(option => option.value === item.slug)) {
                    select.append(new Option(item.name || item.slug, item.slug));
                }
            }
        });
        toggleResponderEvent();
        if (typeof openAppModal === "function") {
            openAppModal("#notification-rule-modal");
            return;
        }

        $("#notification-rule-modal").removeClass("is-hidden").addClass("is-open");
    }

    function closeNotificationRuleModal(selector) {
        selector = selector || "#notification-rule-modal";

        if (typeof closeAppModal === "function") {
            closeAppModal(selector);
            return;
        }

        $(selector).addClass("is-hidden").removeClass("is-open");
    }

    function loadNotificationRules() {
        const tbody = $("#notification-rules-body");

        tbody.empty().append(
            $("<tr>").append(
                $("<td>")
                    .attr("colspan", "7")
                    .addClass("empty-cell")
                    .text(i18n.t("profile.rules.loading"))
            )
        );

        apiGet(RULES_URL, function (rules) {
            notificationRulesCache = asArray(rules);
            renderNotificationRulesTable();
        });
    }

    function renderNotificationRulesTable() {
        const tbody = $("#notification-rules-body");
        tbody.empty();

        if (!notificationRulesCache.length) {
            tbody.append(
                $("<tr>").append(
                    $("<td>")
                        .attr("colspan", "7")
                        .addClass("empty-cell")
                        .text(i18n.t("profile.rules.none"))
                )
            );
            return;
        }

        notificationRulesCache.forEach(function (rule) {
            tbody.append(renderNotificationRuleRow(rule));
        });
    }

    function renderNotificationRuleRow(rule) {
        const row = $("<tr>");

        row.append($("<td>").text(rule.position || "-"));
        row.append($("<td>").text(formatMethod(rule.method)));
        row.append($("<td>").text(formatDelay(rule.delay_seconds)));
        row.append($("<td>").text([formatSeverities(rule.severities), ...(rule.priorities || []).map(p => p.toUpperCase())].join(" · ")));
        row.append($("<td>").text(formatEventTypes(rule.event_types)));
        row.append(
            $("<td>").append(
                renderStatusBadge(Boolean(rule.enabled), i18n.t("profile.common.enabled"), i18n.t("profile.common.disabled"))
            )
        );
        row.append(
            $("<td>")
                .addClass("actions-cell")
                .append(renderNotificationRuleActions(rule))
        );

        return row;
    }

    function renderNotificationRuleActions(rule) {
        return makeActionMenu({
            object: rule,
            items: [
                {
                    label: i18n.t("profile.actions.edit"),
                    icon: "fas fa-edit",
                    onClick: function () {
                        editNotificationRule(rule.id);
                    }
                },
                {
                    label: rule.enabled ? i18n.t("profile.actions.disable") : i18n.t("profile.actions.enable"),
                    icon: rule.enabled ? "fas fa-pause" : "fas fa-play",
                    danger: rule.enabled,
                    onClick: function () {
                        updateNotificationRule(rule.id, {
                            enabled: !rule.enabled
                        });
                    }
                },
                {
                    label: i18n.t("profile.actions.delete"),
                    icon: "fas fa-trash",
                    danger: true,
                    onClick: function () {
                        deleteNotificationRule(rule);
                    }
                }
            ]
        });
    }

    function resetNotificationRuleForm() {
        $("#notification-rule-modal-title").text(i18n.t("profile.rules.create"));
        $("#notification-rule-id").val("");
        $("#notification-rule-method").val("browser_push");
        $("#notification-rule-delay").val("0");
        $("#notification-rule-enabled").prop("checked", true);
        $(".notification-rule-severity").prop("checked", false);
        $(".notification-rule-event-type").prop("checked", false);
    }

    function editNotificationRule(ruleId) {
        const rule = notificationRulesCache.find(function (item) {
            return Number(item.id) === Number(ruleId);
        });

        if (!rule) {
            return;
        }

        $("#notification-rule-modal-title").text(i18n.t("profile.rules.edit", {id: rule.id}));
        $("#notification-rule-id").val(rule.id);
        $("#notification-rule-method").val(rule.method || "browser_push");
        $("#notification-rule-delay").val(String(rule.delay_seconds || 0));
        $("#notification-rule-enabled").prop("checked", Boolean(rule.enabled));

        setCheckedValues(".notification-rule-severity", rule.severities || []);
        setCheckedValues(".notification-rule-event-type", rule.event_types || []);

        openNotificationRuleModal(rule.priorities || []);
    }

    function saveNotificationRule() {
        const id = $("#notification-rule-id").val();
        const payload = collectNotificationRulePayload();

        if (id) {
            apiPut(RULES_URL + "/" + id, payload, function () {
                closeNotificationRuleModal();
                loadNotificationRules();
            });
            return;
        }

        apiPost(RULES_URL, payload, function () {
            closeNotificationRuleModal();
            loadNotificationRules();
        });
    }

    function collectNotificationRulePayload() {
        return {
            method: $("#notification-rule-method").val(),
            delay_seconds: Number($("#notification-rule-delay").val() || 0),
            priorities: $("#notification-rule-priorities").val() || [],
            severities: getCheckedValues(".notification-rule-severity"),
            event_types: getCheckedValues(".notification-rule-event-type"),
            enabled: $("#notification-rule-enabled").is(":checked")
        };
    }

    function updateNotificationRule(ruleId, payload) {
        apiPut(RULES_URL + "/" + ruleId, payload, function () {
            loadNotificationRules();
        });
    }

    function deleteNotificationRule(rule) {
        showAppConfirm({
            title: i18n.t("profile.rules.delete_title"),
            message: i18n.t("profile.rules.delete_message", {id: rule.id}),
            confirmText: i18n.t("profile.actions.delete"),
            confirmClass: "btn-danger"
        }).done(function () {
            apiDelete(RULES_URL + "/" + rule.id, function () {
                loadNotificationRules();
            });
        });
    }

    function getCheckedValues(selector) {
        return $(selector + ":checked").map(function () {
            return this.value;
        }).get();
    }

    function setCheckedValues(selector, values) {
        values = asArray(values).map(String);

        $(selector).each(function () {
            $(this).prop("checked", values.includes(String(this.value)));
        });
    }

    function formatMethod(method) {
        if (method === "browser_push") {
            return i18n.t("profile.rules.browser_push");
        }

        if (method === "voice_call") {
            return i18n.t("profile.rules.voice_call");
        }

        if (method === "email") {
            return i18n.t("profile.fields.email");
        }

        return method || "-";
    }

    function formatDelay(seconds) {
        const value = Number(seconds || 0);

        if (value <= 0) {
            return i18n.t("profile.rules.immediately");
        }

        if (value < 60) {
            return i18n.t("profile.rules.seconds", {count: value});
        }

        const minutes = Math.round(value / 60);

        if (minutes === 1) {
            return i18n.t("profile.rules.after_1m");
        }

        return i18n.t("profile.rules.after_minutes", {count: minutes});
    }

    function formatList(values, emptyLabel) {
        values = asArray(values);

        if (!values.length) {
            return emptyLabel;
        }

        return values.join(", ");
    }

    function formatSeverities(values) {
        const labels = {
            critical: i18n.t("profile.severity.critical"),
            warning: i18n.t("profile.severity.warning"),
            info: i18n.t("profile.severity.info"),
            unknown: i18n.t("profile.common.unknown")
        };
        values = asArray(values);
        if (!values.length) {
            return i18n.t("profile.rules.all_severities");
        }
        return values.map(function (value) {
            return labels[value] || value;
        }).join(", ");
    }

    function formatEventTypes(values) {
        values = asArray(values);

        if (!values.length) {
            return i18n.t("profile.rules.default_events");
        }

        return values.map(function (value) {
            const labels = {
                responder_requested: i18n.t("profile.events.responder_requested"),
                notification: i18n.t("profile.events.notification"),
                reminder: i18n.t("profile.events.reminder"),
                escalation: i18n.t("profile.events.escalation"),
                acknowledged: i18n.t("profile.events.acknowledged"),
                resolved: i18n.t("profile.events.resolved")
            };
            return labels[value] || value;
        }).join(", ");
    }
})();
