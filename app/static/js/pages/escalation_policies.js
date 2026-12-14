let escalationPoliciesCache = [];
let selectedEscalationPolicyRulesId = null;
let selectedEscalationPolicyRulesName = "";
let escalationPolicyRulesCache = [];
let escalationRuleTargetRotationsCache = [];
let escalationRuleTargetUsersCache = [];
let escalationRuleTargetRolesCache = [];
let expandedEscalationRuleId = null;
let unsavedEscalationRuleCounter = 0;

function isUnsavedEscalationRule(ruleOrId) {
    const value = typeof ruleOrId === "object" ? ruleOrId.id : ruleOrId;

    return String(value || "").indexOf("new-") === 0;
}

function isSameEscalationRuleId(left, right) {
    return String(left) === String(right);
}

function getEscalationRuleTargetName(targetType, targetId) {
    if (targetType === "on_call_role") {
        const role = escalationRuleTargetRolesCache.find(item => Number(item.id) === Number(targetId));
        return role ? rotationRoleLabel(role.slug, role.name) : null;
    }

    if (targetType === "rotation") {
        const rotation = escalationRuleTargetRotationsCache.find(function (item) {
            return Number(item.id) === Number(targetId);
        });

        return rotation ? rotation.name : null;
    }

    if (targetType === "user") {
        const member = escalationRuleTargetUsersCache.find(function (item) {
            return Number(item.user_id) === Number(targetId);
        });

        return member
            ? (member.display_name || member.username || i18n.t("escalations.target.user_number", {id: member.user_id}))
            : null;
    }

    return null;
}

function escalationPolicyStatusLabel(enabled) {
    return i18n.t(enabled ? "escalations.status.enabled" : "escalations.status.disabled");
}

function escalationRuleTargetTypeLabel(targetType) {
    if (targetType === "on_call_role") {
        return i18n.t("escalations.rules.on_call_role");
    }

    if (targetType === "rotation") {
        return i18n.t("escalations.rules.rotation");
    }

    if (targetType === "user") {
        return i18n.t("escalations.rules.user");
    }

    return targetType || "-";
}

function createUnsavedEscalationRule() {
    const target = getDefaultEscalationRuleTarget();

    if (!target) {
        return null;
    }

    unsavedEscalationRuleCounter += 1;

    return {
        id: "new-" + unsavedEscalationRuleCounter,
        position: getNextEscalationRulePosition(),
        delay_seconds: 300,
        target_type: target.target_type,
        target_id: target.target_id,
        target_name: getEscalationRuleTargetName(target.target_type, target.target_id),
        enabled: true,
        is_new: true,
    };
}

function loadEscalationPolicies() {
    fillTeamSelect("#escalation-policy-team", false, function () {
        resetEscalationPolicyForm();
    }, "can_manage_policies");

    refreshEscalationPolicies();
    updateEscalationPolicyCreateButtonState();
}

function buildEscalationPoliciesApiUrl() {
    return "/api/escalation-policies" + selectedTeamQuery();
}

function updateEscalationPolicyCreateButtonState() {
    const allowed = currentUserCanCreateUiObjects("can_manage_policies");

    $("#open-escalation-policy-create-modal")
        .toggleClass("is-hidden", !allowed)
        .prop("disabled", !allowed);
}

function refreshEscalationPolicies() {
    apiGet(buildEscalationPoliciesApiUrl(), function (policies) {
        escalationPoliciesCache = asArray(policies);
        renderEscalationPoliciesSummary(escalationPoliciesCache);
        renderEscalationPoliciesTable();
        updateEscalationPolicyCreateButtonState();
    });
}

function renderEscalationPoliciesSummary(policies) {
    policies = asArray(policies);

    const enabled = policies.filter(function (policy) {
        return !!policy.enabled;
    }).length;

    const rulesCount = policies.reduce(function (total, policy) {
        return total + asArray(policy.rules).length;
    }, 0);

    $("#escalation-policies-summary-total").text(policies.length);
    $("#escalation-policies-summary-enabled").text(enabled);
    $("#escalation-policies-summary-disabled").text(policies.length - enabled);
    $("#escalation-policies-summary-rules").text(rulesCount);
}

function getEscalationPolicySearchText(policy) {
    const rules = asArray(policy.rules).map(function (rule) {
        return [
            rule.position,
            rule.target_type,
            rule.target_name,
            rule.enabled ? "enabled" : "disabled",
        ].join(" ");
    }).join(" ");

    return [
        policy.id,
        policy.team_slug,
        policy.team_name,
        policy.name,
        policy.description,
        policy.enabled ? "enabled" : "disabled",
        rules,
    ].join(" ").toLowerCase();
}

function getFilteredEscalationPolicies() {
    const query = String($("#escalation-policies-search").val() || "").trim().toLowerCase();
    const status = String($("#escalation-policies-status-filter").val() || "");

    return escalationPoliciesCache.filter(function (policy) {
        if (status === "enabled" && !policy.enabled) {
            return false;
        }

        if (status === "disabled" && policy.enabled) {
            return false;
        }

        if (!query) {
            return true;
        }

        return getEscalationPolicySearchText(policy).indexOf(query) !== -1;
    });
}

function applyEscalationPolicyFilters() {
    renderEscalationPoliciesTable();
}

function renderEscalationPoliciesCounter(filteredPolicies, allPolicies) {
    filteredPolicies = asArray(filteredPolicies);
    allPolicies = asArray(allPolicies);

    $("#escalation-policies-filtered-count").text(filteredPolicies.length);
    $("#escalation-policies-total-count").text(allPolicies.length);
}

function renderEscalationPoliciesTable() {
    const tbody = $("#escalation-policies-table");
    const policies = getFilteredEscalationPolicies();

    tbody.empty();
    renderEscalationPoliciesCounter(policies, escalationPoliciesCache);

    if (!policies.length) {
        tbody.append(
            $("<tr>").append(
                $("<td>")
                    .attr("colspan", "6")
                    .addClass("empty-cell")
                    .text(i18n.t("escalations.empty.found"))
            )
        );
        return;
    }

    policies.forEach(function (policy) {
        tbody.append(renderEscalationPolicyRow(policy));
    });
}

function renderEscalationPolicyRow(policy) {
    const row = $("<tr>").toggleClass("row-disabled", !policy.enabled);

    row.append(
        $("<td>")
            .addClass("escalation-policy-name-cell")
            .append(
                $("<strong>")
                    .text(policy.name || "-")
            )
            .append(
                $("<div>")
                    .addClass("row-subtitle escalation-policy-description")
                    .text(policy.description || i18n.t("escalations.policy.number", {id: policy.id}))
            )
    );

    row.append(
        $("<td>").append(
            $("<span>")
                .addClass("pill")
                .text(policy.team_slug || policy.team_name || "-")
        )
    );
    row.append(
        $("<td>").addClass("escalation-policy-rules-cell").append(renderEscalationPolicyRules(policy))
    );
    row.append($("<td>").text(policy.repeat_count || 0));
    row.append($("<td>").append(renderStatusBadge(policy.enabled, i18n.t("escalations.status.enabled"), i18n.t("escalations.status.disabled"))));
    row.append($("<td>").addClass("actions-cell").append(renderEscalationPolicyActions(policy)));

    return row;
}

function renderEscalationPolicyActions(policy) {
    return makeActionMenu({
        object: policy,
        items: [
            {
                label: i18n.t("escalations.actions.edit"),
                icon: "fas fa-edit",
                required: "write",
                denyMessage: i18n.t("escalations.permissions.edit"),
                onClick: function () {
                    editEscalationPolicy(policy.id);
                }
            },
            {
                label: i18n.t("escalations.actions.rules"),
                icon: "fas fa-list-ol",
                required: "write",
                denyMessage: i18n.t("escalations.permissions.rules"),
                onClick: function () {
                    openEscalationRulesModal(policy.id);
                }
            },
            {
                label: policy.enabled ? i18n.t("escalations.actions.disable") : i18n.t("escalations.actions.enable"),
                icon: policy.enabled ? "fas fa-pause" : "fas fa-play",
                required: "write",
                danger: policy.enabled,
                denyMessage: i18n.t("escalations.permissions.toggle"),
                onClick: function () {
                    setEscalationPolicyEnabled(policy, !policy.enabled);
                }
            },
            {
                label: i18n.t("escalations.actions.remove"),
                icon: "fas fa-trash",
                required: "delete",
                danger: true,
                denyMessage: i18n.t("escalations.permissions.remove"),
                onClick: function () {
                    removeEscalationPolicy(policy);
                }
            }
        ]
    });
}

function formatEscalationPolicyRule(rule) {
    const target = formatRuleTargetSummary(rule);
    const delay = formatSeconds(rule.delay_seconds || 0);
    const status = escalationPolicyStatusLabel(rule.enabled);

    return i18n.t("escalations.rules.formatted", {
        position: rule.position,
        target: target,
        delay: delay,
        status: status,
    });
}

function renderEscalationPolicyRules(policy) {
    const wrapper = $("<div>").addClass("compact-list");
    const rules = asArray(policy.rules).slice().sort(function (left, right) {
        return Number(left.position || 0) - Number(right.position || 0);
    });

    wrapper.append(
        $("<div>")
            .addClass("row-subtitle")
            .text(rules.length ? i18n.t("escalations.details.configured", {count: rules.length}) : i18n.t("escalations.details.no_rules"))
    );

    rules.forEach(function (rule) {
        wrapper.append(
            $("<div>")
                .append(UserAppearance.label(rule.target_user, formatEscalationPolicyRule(rule)))
        );
    });

    return wrapper;
}

function getEscalationPolicyById(id) {
    return escalationPoliciesCache.find(function (policy) {
        return Number(policy.id) === Number(id);
    }) || null;
}

function rememberEscalationPolicyInCache(policy) {
    /*
     * Update cached policy after loading it from the rule modal.
     */
    if (!policy || !policy.id) {
        return;
    }

    const index = escalationPoliciesCache.findIndex(function (item) {
        return Number(item.id) === Number(policy.id);
    });

    if (index >= 0) {
        escalationPoliciesCache[index] = policy;
        return;
    }

    escalationPoliciesCache.push(policy);
}

function collectEscalationPolicyPayload() {
    return {
        team_id: Number($("#escalation-policy-team").val()),
        name: $("#escalation-policy-name").val(),
        description: $("#escalation-policy-description").val(),
        repeat_count: Number($("#escalation-policy-repeat-count").val() || 0),
        enabled: $("#escalation-policy-enabled").is(":checked"),
    };
}

function saveEscalationPolicy() {
    const id = $("#escalation-policy-id").val();
    const payload = collectEscalationPolicyPayload();

    if (id) {
        delete payload.team_id;

        apiPut("/api/escalation-policies/" + id, payload, function () {
            closeAppModal("#escalation-policy-form-modal");
            resetEscalationPolicyForm();
            refreshEscalationPolicies();
        });
        return;
    }

    apiPost("/api/escalation-policies", payload, function () {
        closeAppModal("#escalation-policy-form-modal");
        resetEscalationPolicyForm();
        refreshEscalationPolicies();
    });
}

function resetEscalationPolicyForm() {
    $("#escalation-policy-form-title").text(i18n.t("escalations.form.create_title"));
    $("#escalation-policy-id").val("");
    $("#escalation-policy-name").val("");
    $("#escalation-policy-description").val("");
    $("#escalation-policy-repeat-count").val("0");
    $("#escalation-policy-enabled").prop("checked", true);
    $("#escalation-policy-team").prop("disabled", false);

    selectPreferredTeam("#escalation-policy-team");
}

function openCreateEscalationPolicyModal() {
    if (!currentUserCanCreateUiObjects("can_manage_policies")) {
        showAppError(i18n.t("escalations.errors.create"), i18n.t("escalations.errors.access_denied"));
        return;
    }

    resetEscalationPolicyForm();
    openAppModal("#escalation-policy-form-modal");
}

function editEscalationPolicy(id) {
    const policy = getEscalationPolicyById(id);

    if (!policy) {
        showAppError(i18n.t("escalations.errors.not_found"));
        return;
    }

    if (!canWriteObject(policy)) {
        showAppError(i18n.t("escalations.errors.edit"), i18n.t("escalations.errors.access_denied"));
        return;
    }

    $("#escalation-policy-form-title").text(i18n.t("escalations.form.edit_title", {id: id}));
    $("#escalation-policy-id").val(policy.id);
    $("#escalation-policy-team").val(policy.team_id).prop("disabled", true);
    $("#escalation-policy-name").val(policy.name || "");
    $("#escalation-policy-description").val(policy.description || "");
    $("#escalation-policy-repeat-count").val(policy.repeat_count || 0);
    $("#escalation-policy-enabled").prop("checked", !!policy.enabled);

    openAppModal("#escalation-policy-form-modal");
}

function setEscalationPolicyEnabled(policy, enabled) {
    if (!canWriteObject(policy)) {
        showAppError(i18n.t("escalations.errors.update"), i18n.t("escalations.errors.access_denied"));
        return;
    }

    apiPut("/api/escalation-policies/" + policy.id, { enabled: !!enabled }, refreshEscalationPolicies);
}

function removeEscalationPolicy(policy) {
    if (!canDeleteObject(policy)) {
        showAppError(i18n.t("escalations.errors.remove"), i18n.t("escalations.errors.access_denied"));
        return;
    }

    showAppConfirm({
        title: i18n.t("escalations.confirm.remove_title"),
        message: i18n.t("escalations.confirm.remove_message", {name: policy.name}),
        confirmText: i18n.t("escalations.confirm.remove_button"),
        confirmClass: "btn-danger",
    }).done(function () {
        apiDelete("/api/escalation-policies/" + policy.id, refreshEscalationPolicies);
    });
}

function closeEscalationRulesModal() {
    closeAppModal("#escalation-rules-modal");

    selectedEscalationPolicyRulesId = null;
    selectedEscalationPolicyRulesName = "";
    escalationPolicyRulesCache = [];
    escalationRuleTargetRotationsCache = [];
    escalationRuleTargetUsersCache = [];
    escalationRuleTargetRolesCache = [];
    expandedEscalationRuleId = null;
    unsavedEscalationRuleCounter = 0;

    $("#escalation-rule-cards")
        .empty()
        .append(
            $("<div>")
                .addClass("empty-cell")
                .text(i18n.t("escalations.rules.no_policy"))
        );
}

function openEscalationRulesModal(policyId, ruleIdToExpand) {
    const policy = getEscalationPolicyById(policyId);

    if (!policy) {
        showAppError(i18n.t("escalations.errors.not_found"));
        return;
    }

    if (!canWriteObject(policy)) {
        showAppError(i18n.t("escalations.errors.manage_rules"), i18n.t("escalations.errors.access_denied"));
        return;
    }

    selectedEscalationPolicyRulesId = policy.id;
    selectedEscalationPolicyRulesName = policy.name || i18n.t("escalations.policy.number", {id: policy.id});
    expandedEscalationRuleId = ruleIdToExpand || null;
    escalationPolicyRulesCache = [];
    escalationRuleTargetRotationsCache = [];
    escalationRuleTargetUsersCache = [];
    escalationRuleTargetRolesCache = [];

    $("#escalation-rules-title").text(i18n.t("escalations.rules.title_named", {name: selectedEscalationPolicyRulesName}));
    $("#escalation-rules-subtitle").text(
        (policy.team_slug || policy.team_name || "-") + " / " + escalationPolicyStatusLabel(policy.enabled)
    );

    openAppModal("#escalation-rules-modal");

    loadEscalationRuleTargetsForPolicy(policy, function () {
        loadEscalationRuleCards(policy.id);
    });
}

function loadEscalationRuleTargetsForPolicy(policy, callback) {
    if (!policy) {
        escalationRuleTargetRotationsCache = [];
        escalationRuleTargetUsersCache = [];
        escalationRuleTargetRolesCache = [];

        if (typeof callback === "function") {
            callback();
        }
        return;
    }

    let rotations;
    let users;
    let roles;

    function finishWhenReady() {
        if (!rotations || !users || !roles || policy.id !== selectedEscalationPolicyRulesId) {
            return;
        }
        escalationRuleTargetRotationsCache = rotations;
        escalationRuleTargetUsersCache = users;
        escalationRuleTargetRolesCache = roles;
        if (typeof callback === "function") {
            callback();
        }
    }

    const teamId = encodeURIComponent(policy.team_id);
    apiGet("/api/rotations?team_id=" + teamId, function (items) {
        rotations = asArray(items).filter(rotation => rotation.enabled !== false);
        finishWhenReady();
    });
    apiGet("/api/teams/" + teamId + "/users", function (members) {
        users = asArray(members).filter(member => member.active !== false);
        finishWhenReady();
    });
    apiGet("/api/on-call-roles?team_id=" + teamId, function (items) {
        roles = asArray(items);
        finishWhenReady();
    });
}

function loadEscalationRuleCards(policyId, callback) {
    const container = $("#escalation-rule-cards");

    container
        .empty()
        .append(
            $("<div>")
                .addClass("layer-card-loading")
                .text(i18n.t("escalations.rules.loading"))
        );

    apiGet("/api/escalation-policies/" + policyId, function (policy) {
        if (Number(policyId) !== Number(selectedEscalationPolicyRulesId)) {
            return;
        }
        rememberEscalationPolicyInCache(policy);
        selectedEscalationPolicyRulesId = policy.id;
        selectedEscalationPolicyRulesName = policy.name || i18n.t("escalations.policy.number", {id: policy.id});
        escalationPolicyRulesCache = asArray(policy.rules).slice().sort(function (left, right) {
            return Number(left.position || 0) - Number(right.position || 0);
        });

        $("#escalation-rules-title").text(i18n.t("escalations.rules.title_named", {name: selectedEscalationPolicyRulesName}));
        $("#escalation-rules-subtitle").text(
            (policy.team_slug || policy.team_name || "-") + " / " + escalationPolicyStatusLabel(policy.enabled)
        );

        renderEscalationRuleCards();
        renderEscalationPoliciesSummary(escalationPoliciesCache);
        renderEscalationPoliciesTable();

        if (typeof callback === "function") {
            callback(policy);
        }
    });
}

function renderEscalationRuleCards() {
    const container = $("#escalation-rule-cards");

    container.find("select.js-user-select").each(function () {
        destroyTomSelectIfExists(this);
    });

    container.empty();

    if (!escalationPolicyRulesCache.length) {
        container.append(
            $("<div>")
                .addClass("empty-cell")
                .text(i18n.t("escalations.rules.empty"))
        );
        return;
    }

    escalationPolicyRulesCache.forEach(function (rule, index) {
        container.append(renderEscalationRuleCard(rule, index + 1));
    });

    initUserTomSelects(container);

    escalationPolicyRulesCache.forEach(function (rule) {
        updateEscalationRuleTargetTypeUi(rule.id);
    });
}

function renderEscalationRuleCard(rule, number) {
    const isExpanded = isSameEscalationRuleId(expandedEscalationRuleId, rule.id);

    const card = $("<div>")
        .addClass("rotation-layer-card escalation-rule-card")
        .toggleClass("is-editing", isExpanded)
        .toggleClass("is-disabled", !rule.enabled)
        .toggleClass("is-unsaved", isUnsavedEscalationRule(rule))
        .attr("data-rule-id", rule.id);

    card.append(renderEscalationRuleCardHeader(rule, number));
    card.append(renderEscalationRuleSummary(rule));
    card.append(renderEscalationRuleEditor(rule));

    return card;
}

function renderEscalationRuleCardHeader(rule, number) {
    const header = $("<div>").addClass("rotation-layer-card-header");
    const actions = $("<div>").addClass("rotation-layer-header-actions");
    const isExpanded = isSameEscalationRuleId(expandedEscalationRuleId, rule.id);
    const isUnsaved = isUnsavedEscalationRule(rule);

    header.append(
        $("<div>")
            .addClass("rotation-layer-number")
            .text(number)
    );

    const title = $("<div>")
        .addClass("rotation-layer-title")
        .append(
            $("<strong>").text(
                i18n.t("escalations.rules.card_title", {
                    position: rule.position || number,
                    suffix: isUnsaved ? " · " + i18n.t("escalations.rules.unsaved") : "",
                })
            )
        )
        .append(
            $("<span>").text(
                i18n.t("escalations.rules.card_summary", {
                    target: formatRuleTargetSummary(rule),
                    delay: formatSeconds(rule.delay_seconds || 0),
                    status: escalationPolicyStatusLabel(rule.enabled),
                })
            )
        );

    header.append(title);

    actions.append(
        $("<button>")
            .attr("type", "button")
            .addClass("btn btn-small")
            .text(isExpanded ? i18n.t("escalations.actions.collapse") : i18n.t("escalations.actions.edit"))
            .on("click", function () {
                toggleEscalationRuleEditor(rule.id);
            })
    );

    actions.append(
        $("<button>")
            .attr("type", "button")
            .addClass("btn btn-danger btn-small")
            .text(isUnsaved ? i18n.t("escalations.actions.remove") : i18n.t("escalations.actions.delete"))
            .on("click", function () {
                deleteEscalationRule(rule.id);
            })
    );

    header.append(actions);

    return header;
}

function renderEscalationRuleSummary(rule) {
    const summary = $("<div>").addClass("rotation-layer-summary");

    summary.append(
        $("<div>")
            .addClass("rotation-layer-summary-item")
            .append($("<span>").text(i18n.t("escalations.rules.target")))
            .append(UserAppearance.label(rule.target_user, formatRuleTargetSummary(rule)))
    );

    summary.append(
        $("<div>")
            .addClass("rotation-layer-summary-item")
            .append($("<span>").text(i18n.t("escalations.rules.escalate_after")))
            .append($("<strong>").text(formatSeconds(rule.delay_seconds || 0)))
    );

    summary.append(
        $("<div>")
            .addClass("rotation-layer-summary-item")
            .append($("<span>").text(i18n.t("escalations.details.status")))
            .append($("<strong>").text(escalationPolicyStatusLabel(rule.enabled)))
    );

    return summary;
}

function renderEscalationRuleEditor(rule) {
    const editor = $("<div>").addClass("rotation-layer-editor escalation-rule-editor");
    const section = $("<section>").addClass("layer-editor-section");
    const grid = $("<div>").addClass("form-grid-4");

    section.append($("<h4>").text(i18n.t("escalations.rules.settings")));
    section.append(
        $("<div>")
            .addClass("layer-editor-section-subtitle")
            .text(i18n.t("escalations.rules.settings_hint"))
    );

    grid.append(ruleNumberField(rule.id, "position", i18n.t("escalations.rules.position"), rule.position || 1, 1));
    grid.append(ruleNumberField(rule.id, "delay-seconds", i18n.t("escalations.rules.delay_seconds"), rule.delay_seconds || 0, 0));
    grid.append(ruleTargetTypeField(rule));
    grid.append(ruleScheduleTargetField(rule, "rotation", escalationRuleTargetRotationsCache));
    grid.append(ruleScheduleTargetField(rule, "on_call_role", escalationRuleTargetRolesCache));
    grid.append(ruleUserTargetField(rule));
    grid.append(ruleCheckboxField(rule.id, "enabled", i18n.t("escalations.form.enabled"), rule.enabled !== false));

    section.append(grid);
    section.append(
        $("<div>")
            .addClass("layer-editor-actions")
            .append(
                $("<button>")
                    .attr("type", "button")
                    .addClass("btn btn-primary btn-small")
                    .text(i18n.t("escalations.actions.save_rule"))
                    .on("click", function () {
                        saveEscalationRuleFromCard(rule.id);
                    })
            )
            .append(
                $("<button>")
                    .attr("type", "button")
                    .addClass("btn btn-danger btn-small")
                    .text(i18n.t("escalations.actions.delete_rule"))
                    .on("click", function () {
                        deleteEscalationRule(rule.id);
                    })
            )
    );

    editor.append(section);

    return editor;
}

function ruleFieldId(ruleId, field) {
    return "escalation-rule-" + ruleId + "-" + field;
}

function ruleNumberField(ruleId, field, label, value, min) {
    return $("<div>")
        .addClass("app-field")
        .append($("<label>").attr("for", ruleFieldId(ruleId, field)).text(label))
        .append(
            $("<input>")
                .attr("id", ruleFieldId(ruleId, field))
                .attr("type", "number")
                .attr("min", min)
                .addClass("input")
                .val(value)
        );
}

function ruleCheckboxField(ruleId, field, label, checked) {
    return $("<label>")
        .addClass("md-checkbox app-field")
        .append(
            $("<input>")
                .attr("id", ruleFieldId(ruleId, field))
                .attr("type", "checkbox")
                .prop("checked", !!checked)
        )
        .append($("<span>").text(label));
}

function ruleTargetTypeField(rule) {
    return $("<div>")
        .addClass("app-field")
        .append($("<label>").attr("for", ruleFieldId(rule.id, "target-type")).text(i18n.t("escalations.rules.target_type")))
        .append(
            $("<select>")
                .attr("id", ruleFieldId(rule.id, "target-type"))
                .addClass("input")
                .append($("<option>").val("rotation").text(i18n.t("escalations.rules.rotation")))
                .append($("<option>").val("on_call_role").text(i18n.t("escalations.rules.on_call_role")))
                .append($("<option>").val("user").text(i18n.t("escalations.rules.user")))
                .val(rule.target_type || "rotation")
                .on("change", function () {
                    updateEscalationRuleTargetTypeUi(rule.id);
                })
        );
}

function ruleScheduleTargetField(rule, type, items) {
    const isRole = type === "on_call_role";
    const id = ruleFieldId(rule.id, "target-" + type);
    const select = $("<select>").attr("id", id).addClass("input");
    items.forEach(function (item) {
        const name = isRole ? rotationRoleLabel(item.slug, item.name) : item.name;
        select.append($("<option>").val(String(item.id)).text(name));
    });
    if (!items.length) {
        const key = isRole ? "escalations.rules.no_roles" : "escalations.rules.no_rotations";
        select.append($("<option>").val("").text(i18n.t(key)));
    }
    if (rule.target_type === type) {
        select.val(String(rule.target_id || ""));
    }
    const field = $("<div>").addClass("app-field")
        .attr("id", ruleFieldId(rule.id, type + "-target-group"))
        .append($("<label>").attr("for", id).text(escalationRuleTargetTypeLabel(type)))
        .append(select);
    if (isRole) {
        field.append($("<small>").text(i18n.t("escalations.rules.role_hint")));
    }
    return field;
}

function ruleUserTargetField(rule) {
    const field = $("<div>")
        .addClass("app-field")
        .attr("id", ruleFieldId(rule.id, "user-target-group"));
    const select = $("<select>")
        .attr("id", ruleFieldId(rule.id, "target-user"))
        .addClass("js-user-select")
        .attr("data-placeholder", i18n.t("escalations.rules.select_user"));

    if (!escalationRuleTargetUsersCache.length) {
        select.append(
            $("<option>")
                .val("")
                .text(i18n.t("escalations.rules.no_users"))
        );
    } else {
        select.append(
            $("<option>")
                .val("")
                .text("")
        );

        escalationRuleTargetUsersCache.forEach(function (member) {
            select.append(
                $("<option>")
                    .val(String(member.user_id))
                    .text(getUserOptionText(member))
            );
        });
    }

    if (rule.target_type === "user") {
        select.val(String(rule.target_id || ""));
    }

    field.append($("<label>").attr("for", ruleFieldId(rule.id, "target-user")).text(i18n.t("escalations.rules.user")));
    field.append(select);

    return field;
}

function updateEscalationRuleTargetTypeUi(ruleId) {
    const targetType = $("#" + ruleFieldId(ruleId, "target-type")).val() || "rotation";
    ["rotation", "on_call_role", "user"].forEach(function (type) {
        const disabled = targetType !== type;
        $("#" + ruleFieldId(ruleId, type + "-target-group")).toggleClass("is-hidden", disabled);
        const selector = "#" + ruleFieldId(ruleId, "target-" + type);
        if (type === "user") {
            setEnhancedSelectDisabled(selector, disabled);
        } else {
            $(selector).prop("disabled", disabled);
        }
    });
}

function formatRuleTargetSummary(rule) {
    const name = rule.target_role_slug
        ? rotationRoleLabel(rule.target_role_slug, rule.target_name)
        : rule.target_name || getEscalationRuleTargetName(rule.target_type, rule.target_id);
    return i18n.t("escalations.rules.target_summary", {
        type: escalationRuleTargetTypeLabel(rule.target_type),
        name: name || rule.target_id || "-",
    });
}

function getNextEscalationRulePosition() {
    return escalationPolicyRulesCache.reduce(function (maxPosition, rule) {
        return Math.max(maxPosition, Number(rule.position || 0));
    }, 0) + 1;
}

function getDefaultEscalationRuleTarget() {
    if (escalationRuleTargetRotationsCache.length) {
        return {
            target_type: "rotation",
            target_id: Number(escalationRuleTargetRotationsCache[0].id),
        };
    }

    if (escalationRuleTargetUsersCache.length) {
        return {
            target_type: "user",
            target_id: Number(escalationRuleTargetUsersCache[0].user_id),
        };
    }

    if (escalationRuleTargetRolesCache.length) {
        return {
            target_type: "on_call_role",
            target_id: Number(escalationRuleTargetRolesCache[0].id),
        };
    }

    return null;
}

function addEscalationRuleCard() {
    if (!selectedEscalationPolicyRulesId) {
        showAppError(i18n.t("escalations.errors.select_policy"));
        return;
    }

    const rule = createUnsavedEscalationRule();

    if (!rule) {
        showAppError(i18n.t("escalations.errors.no_targets"));
        return;
    }

    escalationPolicyRulesCache.push(rule);
    expandedEscalationRuleId = rule.id;

    renderEscalationRuleCards();

    scrollToAndHighlight("[data-rule-id='" + rule.id + "']", {
        highlight: "[data-rule-id='" + rule.id + "']",
        block: "nearest",
        container: "#escalation-rules-modal"
    });
}

function collectEscalationRulePayloadFromCard(ruleId) {
    const targetType = $("#" + ruleFieldId(ruleId, "target-type")).val() || "rotation";
    const targetId = $("#" + ruleFieldId(ruleId, "target-" + targetType)).val();

    return {
        position: Number($("#" + ruleFieldId(ruleId, "position")).val() || 1),
        delay_seconds: Number($("#" + ruleFieldId(ruleId, "delay-seconds")).val() || 0),
        target_type: targetType,
        target_id: Number(targetId),
        enabled: $("#" + ruleFieldId(ruleId, "enabled")).is(":checked"),
    };
}

function saveEscalationRuleFromCard(ruleId) {
    const payload = collectEscalationRulePayloadFromCard(ruleId);

    if (!payload.target_id) {
        showAppError(i18n.t("escalations.errors.select_target"));
        return;
    }

    if (isUnsavedEscalationRule(ruleId)) {
        apiPost(
            "/api/escalation-policies/" + selectedEscalationPolicyRulesId + "/rules",
            payload,
            function (rule) {
                expandedEscalationRuleId = rule.id;

                loadEscalationRuleCards(selectedEscalationPolicyRulesId, function () {});
            }
        );

        return;
    }

    apiPut("/api/escalation-policies/rules/" + ruleId, payload, function () {
        expandedEscalationRuleId = ruleId;

        loadEscalationRuleCards(selectedEscalationPolicyRulesId, function () {});
    });
}

function deleteEscalationRule(ruleId) {
    if (isUnsavedEscalationRule(ruleId)) {
        escalationPolicyRulesCache = escalationPolicyRulesCache.filter(function (rule) {
            return !isSameEscalationRuleId(rule.id, ruleId);
        });

        if (isSameEscalationRuleId(expandedEscalationRuleId, ruleId)) {
            expandedEscalationRuleId = null;
        }

        renderEscalationRuleCards();
        return;
    }

    showAppConfirm({
        title: i18n.t("escalations.confirm.delete_rule_title"),
        message: i18n.t("escalations.confirm.delete_rule_message", {id: ruleId}),
        confirmText: i18n.t("escalations.actions.delete_rule"),
        confirmClass: "btn-danger",
    }).done(function () {
        apiDelete("/api/escalation-policies/rules/" + ruleId, function () {
            if (isSameEscalationRuleId(expandedEscalationRuleId, ruleId)) {
                expandedEscalationRuleId = null;
            }

            loadEscalationRuleCards(selectedEscalationPolicyRulesId);
        });
    });
}

function toggleEscalationRuleEditor(ruleId) {
    expandedEscalationRuleId = isSameEscalationRuleId(expandedEscalationRuleId, ruleId)
        ? null
        : ruleId;

    renderEscalationRuleCards();
}

$(document).on("input", "#escalation-policies-search", applyEscalationPolicyFilters);
$(document).on("change", "#escalation-policies-status-filter", applyEscalationPolicyFilters);
$(document).on("click", "#reload-escalation-policies", refreshEscalationPolicies);
$(document).on("click", "#open-escalation-policy-create-modal", openCreateEscalationPolicyModal);
$(document).on("click", "#save-escalation-policy", saveEscalationPolicy);
$(document).on("click", "#reset-escalation-policy-form", resetEscalationPolicyForm);
$(document).on("click", "#close-escalation-policy-form-modal", function () {
    closeAppModal("#escalation-policy-form-modal");
});

$(document).on("click", "#add-escalation-rule-card", addEscalationRuleCard);
$(document).on("click", "#reload-escalation-rules", function () {
    if (selectedEscalationPolicyRulesId) {
        loadEscalationRuleCards(selectedEscalationPolicyRulesId);
    }
});
$(document).on("click", "#close-escalation-rules-modal, #close-escalation-rules-modal-footer", closeEscalationRulesModal);
