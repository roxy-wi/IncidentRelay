/* Label actions share the same literal syntax as completion in the inbox. */
function alertLabelLiteral(value) {
    const text = String(value);
    return /^[^\s()"\\\u0000-\u001f]+$/u.test(text) ? text : JSON.stringify(text);
}

function alertLabelCondition(key, value) {
    if (!/^[\p{L}\p{N}_][\p{L}\p{N}_./:-]*$/u.test(key)) return null;
    if (typeof value !== "string" && typeof value !== "boolean" && !Number.isFinite(value)) return null;
    if (/[\0\uD800-\uDFFF]/u.test(String(value))) return null;
    const condition = key + "=" + alertLabelLiteral(value);
    return Array.from(condition).length <= 300 ? condition : null;
}

// Only combine an already applied expression. Skip quoted literals when counting
// conditions and grouping, including values containing parentheses or equals signs.
function combineAlertLabelCondition(previous, operator, condition) {
    if (!operator || !previous) return {expression: condition};
    let depth = 0;
    let maxDepth = 0;
    let count = 0;
    let compound = false;
    const tokens = /[()]|[^\s()=]+\s*=\s*(?:"(?:[^"\\]|\\.)*"|[^\s()"\\]+)|[^\s()=]+/gu;
    for (const [token] of previous.matchAll(tokens)) {
        if (token === "(") maxDepth = Math.max(maxDepth, ++depth);
        else if (token === ")") depth--;
        else if (token.includes("=")) count++;
        else if (!depth && /^(AND|OR)$/i.test(token)) compound = true;
    }
    if (count >= 20) return {error: i18n.t("alerts.search.limit")};
    if (compound && maxDepth >= 5) return {error: i18n.t("alerts.search.depth")};
    const left = compound ? "(" + previous + ")" : previous;
    const expression = left + " " + operator + " " + condition;
    if (Array.from(expression).length > 300) return {error: i18n.t("alerts.search.length")};
    return {expression};
}

function searchFromAlertLabel(condition, operator, status) {
    const input = $("#alerts-search");
    const previous = inboxSearch.get("search") || "";
    const appliedLabels = inboxSearch.has("search_mode");
    const request = alertDetailsRequest;
    const selection = inboxSelection();

    function apply() {
        if (request !== alertDetailsRequest || !AlertFilterState.isActive("alerts")
                || selection !== inboxSelection() || !status[0].isConnected) return;
        if (pendingLabelSearch || input.val() !== previous || (operator && input.is('[aria-invalid="true"]'))) {
            status.text(i18n.t("alert_details.label.draft"));
            return;
        }
        const result = combineAlertLabelCondition(previous, operator, condition);
        if (result.error) {
            status.text(result.error);
            return;
        }
        closeAlertDetailsModal();
        input.val(result.expression);
        setLabelMode(true);
        input.trigger("focus");
        applyLabelSearch();
    }

    if (previous && !appliedLabels) {
        showAppConfirm({
            title: i18n.t("alert_details.label.replace"),
            message: condition,
            confirmText: i18n.t("alerts.filters.search")
        }).done(apply);
    } else {
        apply();
    }
}

async function copyAlertLabelText(text, status) {
    status.empty();
    try {
        await navigator.clipboard.writeText(text);
        status.text(i18n.t("alert_details.label.copied"));
    } catch (error) {
        // Clipboard access may be disabled or require HTTPS.
        const field = $("<textarea>").prop("readOnly", true).val(text);
        status.text(i18n.t("alert_details.label.manual")).append(field);
        field[0].select();
    }
}

function alertLabelButton(label, action) {
    return $("<button type='button'>").addClass("btn btn-secondary").text(label).on("click", action);
}

function renderAlertLabelChip(key, value) {
    const condition = alertLabelCondition(key, value);
    if (!condition || !AlertFilterState.isActive("alerts")) {
        return $("<span>").addClass("alert-label-chip").text(key + "=" + JSON.stringify(value));
    }
    const chip = $("<button type='button'>").addClass("alert-label-chip")
        .attr("aria-expanded", "false").text(condition).append($("<span aria-hidden='true'>").text("▾"));
    chip.on("click", function () {
        const expanded = chip.attr("aria-expanded") === "true";
        const group = chip.parent();
        group.children(".alert-label-actions").remove();
        group.children("button.alert-label-chip").attr("aria-expanded", "false");
        if (expanded) return;
        chip.attr("aria-expanded", "true");
        const actions = $("<div>").addClass("alert-label-actions");
        const status = $("<span role='status'>").addClass("alert-label-status");
        function search(label, operator) {
            const button = alertLabelButton(label, () => searchFromAlertLabel(condition, operator, status));
            if (!operator) button.removeClass("btn-secondary").addClass("btn-primary");
            actions.append(button);
        }
        search(i18n.t("alerts.filters.search"));
        if (inboxSearch.has("search_mode")) {
            search(i18n.t("alert_details.label.and"), "AND");
            search(i18n.t("alert_details.label.or"), "OR");
        }
        actions.append(alertLabelButton(i18n.t("alert_details.label.copy"), () => copyAlertLabelText(condition, status)), status);
        chip.after(actions);
    });
    return chip;
}

function alertLabelJsonActions(pre) {
    const status = $("<span role='status'>").addClass("alert-label-status");
    return $("<div>").addClass("alert-label-json-actions").append(
        alertLabelButton(i18n.t("alert_details.label.json"), () => copyAlertLabelText(pre.text(), status)), status
    );
}

function renderChildAlertLabels(labels) {
    const keys = Object.keys(labels);
    if (!keys.length) return $();
    const details = $("<details>").addClass("alert-child-label-details")
        .append($("<summary>").text(i18n.t("alert_details.labels") + " (" + keys.length + ")"));
    details.one("toggle", function () {
        const chips = $("<div>").addClass("alert-primary-labels");
        for (const key of keys.sort()) chips.append(renderAlertLabelChip(key, labels[key]));
        const pre = $("<pre>").addClass("alert-child-labels").text(JSON.stringify(labels, null, 2));
        details.append(chips, alertLabelJsonActions(pre), pre);
    });
    return details;
}
