let dashboardLoadGeneration = 0;
let dashboardActiveLoadGeneration = 0;
let dashboardCharts = {};
let dashboardLastAlerts = [];
let dashboardLastServiceRows = [];

const dashboardDoughnutCenterPlugin = {
    id: "dashboardDoughnutCenter",
    afterDraw: function (chart, args, options) {
        if (!options || options.text === undefined || options.text === null) {
            return;
        }

        const area = chart.chartArea;
        if (!area) {
            return;
        }

        const ctx = chart.ctx;
        const centerX = (area.left + area.right) / 2;
        const centerY = (area.top + area.bottom) / 2;
        const textColor = dashboardThemeToken("--md-text", "#0f172a");
        const mutedColor = dashboardThemeToken("--md-muted", "#64748b");

        ctx.save();
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillStyle = textColor;
        ctx.font = "800 24px system-ui, -apple-system, BlinkMacSystemFont, sans-serif";
        ctx.fillText(String(options.text), centerX, centerY - 7);

        if (options.label) {
            ctx.fillStyle = mutedColor;
            ctx.font = "700 11px system-ui, -apple-system, BlinkMacSystemFont, sans-serif";
            ctx.fillText(String(options.label), centerX, centerY + 15);
        }
        ctx.restore();
    },
};

function dashboardAsArray(value) {
    /*
     * Return alerts from both old array responses and new paginated responses.
     */
    if (Array.isArray(value)) {
        return value;
    }
    if (value && Array.isArray(value.items)) {
        return value.items;
    }
    return [];
}

function dashboardDateValue(alert) {
    return alert.updated_at || alert.last_seen_at || alert.first_seen_at || alert.created_at || null;
}

function dashboardGroupCount(alerts, fieldName, fallback) {
    const result = Object.create(null);
    alerts.forEach(function (alert) {
        const key = alert[fieldName] || fallback || "-";
        result[key] = (result[key] || 0) + 1;
    });
    return result;
}

function dashboardSeverityDisplayLabel(severity) {
    const normalized = normalizeAlertValue(severity);
    if (!normalized || normalized === "unknown") {
        return i18n.t("overview.labels.unknown");
    }
    return typeof severityLabel === "function" ? severityLabel(severity) : severity;
}

function dashboardAlertStatusLabel(status) {
    return typeof statusLabel === "function" ? statusLabel(status) : (status || "-");
}


function dashboardActiveAlerts(alerts) {
    return alerts.filter(function (alert) {
        return alert.status === "firing" || alert.status === "acknowledged";
    });
}

function dashboardAlertIsShelved(alert) {
    return Boolean(
        alert
        && (
            alert.shelved
            || (alert.shelve && alert.shelve.active)
        )
    );
}

function dashboardRunAlertAction(alertId, action) {
    apiPost(
        "/api/alert-groups/" + encodeURIComponent(alertId) + "/" + action,
        {},
        function () {
            loadDashboard();
        },
        function (xhr) {
            showApiError(xhr);
        }
    );
}

function dashboardShelveAlert(alert) {
    if (typeof window.openAlertShelveModal !== "function") {
        return;
    }

    window.openAlertShelveModal(alert.id, {
        canRespond: true,
        onSuccess: function () {
            loadDashboard();
        },
    });
}
function dashboardEscalationText(alert) {
    if (alert.escalation_policy_name) {
        const rule = alert.escalation_rule_position
            ? i18n.t("overview.escalation.rule", {position: alert.escalation_rule_position})
            : "";
        return i18n.t("overview.escalation.policy", {
            name: alert.escalation_policy_name,
            rule: rule,
        });
    }
    return alert.rotation_name ? i18n.t("overview.escalation.rotation", {name: alert.rotation_name}) : "";
}
function dashboardThemeToken(name, fallback) {
    const value = window.getComputedStyle(document.body)
        .getPropertyValue(name)
        .trim();

    return value || fallback;
}

function dashboardDestroyChart(key) {
    if (dashboardCharts[key]) {
        dashboardCharts[key].destroy();
        delete dashboardCharts[key];
    }
}

function dashboardChartState(selector, hasData, message = "overview.empty.no_data") {
    const canvas = $(selector);
    const empty = $(selector + "-empty");

    canvas.toggleClass("is-hidden", !hasData);
    empty.toggleClass("is-hidden", hasData).text(hasData ? "" : i18n.t(message));
}

function dashboardChartOptions() {
    return {
        responsive: true,
        maintainAspectRatio: false,
        animation: {
            duration: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 240,
        },
        interaction: {
            mode: "index",
            intersect: false,
        },
        plugins: {
            legend: {
                display: true,
                position: "bottom",
                labels: {
                    color: dashboardThemeToken("--md-text-soft", "#475569"),
                    usePointStyle: true,
                    pointStyle: "circle",
                    boxWidth: 8,
                    boxHeight: 8,
                    padding: 16,
                },
            },
            tooltip: {
                enabled: true,
            },
        },
    };
}

function dashboardDoughnutOptions(total, label) {
    const options = dashboardChartOptions();

    options.cutout = "72%";
    options.interaction = {
        mode: "nearest",
        intersect: true,
    };
    options.plugins.dashboardDoughnutCenter = {
        text: total,
        label: label,
    };

    return options;
}

function dashboardRenderChart(key, selector, config, hasData) {
    const canvas = $(selector).get(0);

    dashboardDestroyChart(key);
    dashboardChartState(selector, Boolean(hasData) && typeof Chart !== "undefined",
        hasData ? "overview.unavailable" : "overview.empty.no_data");

    if (!hasData || !canvas || typeof Chart === "undefined") {
        return;
    }

    dashboardCharts[key] = new Chart(canvas, config);
}

function dashboardActivityBuckets(alerts) {
    const points = alerts.map(function (alert) {
        return {
            alert: alert,
            time: new Date(dashboardDateValue(alert) || 0).getTime(),
        };
    }).filter(function (item) {
        return Number.isFinite(item.time) && item.time > 0;
    });

    if (!points.length) {
        return null;
    }

    const bucketCount = 8;
    const windowMs = 24 * 60 * 60 * 1000;
    const end = Math.max(...points.map(item => item.time));
    const start = end - windowMs;
    const bucketMs = windowMs / bucketCount;
    const labels = [];
    const data = {
        firing: Array(bucketCount).fill(0),
        acknowledged: Array(bucketCount).fill(0),
        resolved: Array(bucketCount).fill(0),
        silenced: Array(bucketCount).fill(0),
    };
    for (let index = 0; index < bucketCount; index += 1) {
        labels.push(formatBrowserDate(new Date(start + (index + 1) * bucketMs).toISOString(), "timeMinutes"));
    }

    points.forEach(function (item) {
        if (item.time < start || item.time > end) {
            return;
        }

        const index = Math.min(
            bucketCount - 1,
            Math.max(0, Math.floor((item.time - start) / bucketMs))
        );
        const status = normalizeAlertValue(item.alert.status);

        if (Object.hasOwn(data, status)) {
            data[status][index] += 1;
        }
    });

    return {
        end: new Date(end).toISOString(),
        labels: labels,
        data: data,
    };
}

function dashboardTrendFill({chart}) {
    const area = chart.chartArea;
    if (!area) return "transparent";
    const gradient = chart.ctx.createLinearGradient(0, area.top, 0, area.bottom);
    const color = dashboardThemeToken("--md-primary", "#007a59");
    if (!/^#[a-f0-9]{6}$/i.test(color)) return "transparent";
    gradient.addColorStop(0, color + "30");
    gradient.addColorStop(1, color + "02");
    return gradient;
}

function renderDashboardActivityTrend(alerts) {
    const series = dashboardActivityBuckets(alerts);
    const options = dashboardChartOptions();
    const muted = dashboardThemeToken("--md-muted", "#64748b");
    const ticks = {color: muted, maxRotation: 0, autoSkip: true, maxTicksLimit: 5};
    options.scales = {
        x: {grid: {display: false}, border: {display: false}, ticks},
        y: {
            beginAtZero: true,
            ticks: {...ticks, precision: 0},
            grid: {color: dashboardThemeToken("--md-border", "#dce1de")},
            border: {display: false, dash: [3, 4]},
        },
    };
    options.plugins.legend.position = "top";
    options.plugins.legend.align = "start";
    options.plugins.legend.labels.padding = 12;
    const colors = {
        firing: dashboardThemeToken("--md-primary", "#007a59"),
        acknowledged: dashboardThemeToken("--md-warning", "#b45309"),
        resolved: dashboardThemeToken("--md-info", "#0284c7"),
        silenced: muted,
    };
    const datasets = series ? Object.entries(series.data)
        .filter(([, values]) => values.some(Boolean))
        .map(([status, values]) => ({
            label: dashboardAlertStatusLabel(status),
            data: values,
            borderColor: colors[status],
            backgroundColor: status === "firing" ? dashboardTrendFill : colors[status],
            pointBackgroundColor: colors[status],
            fill: status === "firing",
            // Monotone interpolation keeps each segment inside its measured endpoints.
            cubicInterpolationMode: "monotone",
            borderWidth: 2,
            pointRadius: 0,
            pointHoverRadius: 4,
            pointHitRadius: 8,
        })) : [];
    $("#dashboard-activity-sample").text(series
        ? i18n.t("overview.charts.activity_subtitle", {
            count: alerts.length, end: formatDateTimeMinutes(series.end)
        }) : "");
    dashboardRenderChart("activity", "#dashboard-activity-chart", {
        type: "line",
        data: {labels: series ? series.labels : [], datasets},
        options,
    }, datasets.length > 0);
}

function dashboardErrorKey(xhr) {
    return xhr?.status === 403 || xhr?.status === 401
        ? "shared.api.access_denied" : "overview.unavailable";
}

function dashboardMessage(selector, key) {
    $(selector).empty().append(
        $("<div>").addClass("overview-empty").attr("role", "status").text(i18n.t(key))
    );
}

// A response is usable only for this visit, access group and selected team.
// The local alert filters have a separate lifetime and never change these widgets.
function dashboardRequest(path, params, render, fail) {
    const generation = dashboardLoadGeneration;
    const scope = AlertFilterState.scope();
    const team = selectedTeamId();
    if (team) params.set("team_id", team);
    const current = () => generation === dashboardLoadGeneration && AlertFilterState.isActive("dashboard")
        && scope === AlertFilterState.scope() && team === selectedTeamId();

    apiGet(path + (params.size ? "?" + params : ""), function (response) {
        if (!current()) return;
        const items = Array.isArray(response) ? response : response?.items;
        if (!Array.isArray(items) || items.some(item => !item || typeof item !== "object")) {
            fail("overview.unavailable");
            return;
        }
        render(items, response);
    }, function (xhr) {
        if (current()) fail(dashboardErrorKey(xhr));
    });
}

function dashboardAlertState(key) {
    dashboardLastAlerts = [];
    $("#overview-alerts-summary [data-summary-value]").text("—");
    $("#dashboard-system-status").text(i18n.t(key));
    $("#dashboard-activity-sample, .dashboard-sample").empty();
    for (const name of ["activity", "severity", "priority", "team"]) {
        dashboardDestroyChart(name);
        dashboardChartState("#dashboard-" + name + "-chart", false, key);
    }
}

function renderDashboardAlertCharts(alerts) {
    renderDashboardActivityTrend(alerts);
    renderDashboardSeveritySplit(alerts);
    renderDashboardPrioritySplit(alerts);
    renderDashboardTeamSummary(alerts);
}

function loadDashboardSummary() {
    dashboardAlertState("common.loading");
    const params = new URLSearchParams({page: 1, page_size: 100, sort: "activity", order: "desc"});
    dashboardRequest("/api/alert-groups", params, function (items, response) {
        const summary = response.summary;
        const fields = ["total", "alerts", "firing", "acknowledged", "silenced", "resolved", "reminders"];
        if (!fields.every(key => Number.isSafeInteger(summary?.[key]) && summary[key] >= 0)
            || items.length !== Math.min(summary.total, 100)) {
            dashboardAlertState("overview.unavailable");
            return;
        }
        dashboardLastAlerts = items;
        renderAlertsSummaryGrid("#overview-alerts-summary", summary);
        for (const key of ["silenced", "alerts"]) {
            $("#overview-alerts-summary [data-summary-value=" + key + "]").text(summary[key]);
        }
        $("#dashboard-system-status").text(summary.total ? "" : i18n.t("overview.system.no_alerts"));
        if (items.length) {
            $(".dashboard-sample").text(i18n.t("overview.charts.sample", {count: items.length}));
        }
        renderDashboardAlertCharts(items);
    }, dashboardAlertState);
}

function dashboardIncidentAge(declaredAt) {
    if (!declaredAt) return "—";
    const minutes = Math.floor((Date.now() - Date.parse(declaredAt)) / 60000);
    if (!Number.isFinite(minutes)) return "—";
    const locale = document.documentElement.lang || undefined;
    const label = (value, unit) => new Intl.NumberFormat(locale, {
        style: "unit", unit, unitDisplay: "short"
    }).format(value);
    if (minutes >= 1440) return label(Math.floor(minutes / 1440), "day") + " " + label(Math.floor(minutes / 60) % 24, "hour");
    if (minutes >= 60) return label(Math.floor(minutes / 60), "hour") + " " + label(minutes % 60, "minute");
    return label(Math.max(0, minutes), "minute");
}

function dashboardIncidentRow(incident) {
    const owner = incident.assignee;
    const ownerName = owner ? incidentUserLabel(owner) : i18n.t("incidents.labels.unassigned");
    const meta = ["#" + incident.id, incident.service_name || incident.service_slug,
        incident.team_name || incident.team_slug].filter(Boolean).join(" · ");
    const row = $("<a>").addClass("dashboard-incident")
        .attr("href", appUrlWithGlobalTeamScope("/incidents/" + incident.id));
    const status = incident.workflow_status;
    const icons = {
        declared: "fa-circle-exclamation", investigating: "fa-magnifying-glass",
        identified: "fa-crosshairs", monitoring: "fa-eye"
    };
    return row.append(
        incident.priority ? incidentPriorityBadge(incident.priority) : $("<span>").text("—"),
        $("<span>").addClass("dashboard-incident-copy").append(
            $("<strong>").text(incident.title),
            $("<small>").text(meta)
        ),
        $("<span>").addClass("dashboard-incident-state").append(
            $("<i>").addClass("fa-solid " + icons[status]).attr("aria-hidden", "true"),
            document.createTextNode(incidentStatusLabel(status))
        ),
        $("<span>").addClass("dashboard-incident-owner").append(
            $("<span>").addClass("dashboard-owner-label").text(i18n.t("alerts.drawer.owner")),
            UserAppearance.label(owner, ownerName)
        ),
        $("<time>").attr({datetime: incident.declared_at, title: formatDateTimeMinutes(incident.declared_at)})
            .text(dashboardIncidentAge(incident.declared_at)),
        $("<i>").addClass("fa-solid fa-chevron-right").attr("aria-hidden", "true")
    );
}

function loadDashboardIncidents() {
    const target = $("#dashboard-incidents");
    const counters = $("#dashboard-incident-count, #dashboard-active-incidents-total");
    const params = new URLSearchParams({page: 1, page_size: 5});
    INCIDENT_ACTIVE_STATUSES.forEach(status => params.append("status", status));
    counters.text("—");
    dashboardMessage(target, "common.loading");
    dashboardRequest("/api/incidents", params, function (items, response) {
        const total = response.pagination?.total;
        if (!Number.isSafeInteger(total) || total < 0 || items.length !== Math.min(total, 5)
            || items.some(item => !Number.isSafeInteger(item.id)
                || !INCIDENT_ACTIVE_STATUSES.includes(item.workflow_status))) {
            dashboardMessage(target, "overview.unavailable");
            return;
        }
        counters.text(total);
        if (total > items.length) $("#dashboard-incident-count").text(items.length + " / " + total);
        if (!total) {
            dashboardMessage(target, "overview.empty.no_active_incidents");
            return;
        }
        target.empty().append(items.map(dashboardIncidentRow));
    }, key => dashboardMessage(target, key));
}

function loadDashboard() {
    ++dashboardLoadGeneration;
    OpenP1.refresh();
    $(".dashboard-page a[href^='/']").each(function () {
        this.setAttribute("href", appUrlWithGlobalTeamScope(this.getAttribute("href")));
    });
    loadDashboardIncidents();
    loadDashboardSummary();
    loadDashboardServiceImpact();
    loadDashboardOncall();
    loadDashboardActivity();
    initTableMultiSelects("#dashboard-alert-filters");
    const filters = AlertFilterState.resolve("dashboard");
    setSelectValue("#dashboard-involvement-filter", filters.get("involvement") || "");
    loadDashboardActiveAlerts(getTableFilterParamValues(filters, "service_id", ["service_ids"]));
}

$(document).on("click", ".dashboard-page a[href^='/']", function (event) {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button > 0) return;
    event.preventDefault();
    navigate(this.getAttribute("href"), true);
});

function dashboardActiveFilterParams(serviceValues) {
    const params = new URLSearchParams();
    const involvement = $("#dashboard-involvement-filter").val();
    if (involvement) params.set("involvement", involvement);
    appendTableFilterParams(params, "service_id",
        serviceValues === undefined ? getTableFilterValues("#dashboard-service-filter") : serviceValues);
    if (selectedTeamId()) params.set("team", selectedTeamId());
    return params;
}

function updateDashboardActiveFilters(serviceValues) {
    const params = dashboardActiveFilterParams(serviceValues);
    const involvement = params.get("involvement");
    $("#dashboard-my-alerts").toggleClass("btn-primary", !!involvement).attr("aria-pressed", String(!!involvement));
    $("#dashboard-all-alerts").toggleClass("btn-primary", !involvement).attr("aria-pressed", String(!involvement));
    const chips = [];
    if (involvement) {
        chips.push({label: i18n.t("alerts.filters.involvement"),
            value: tableSelectOptionLabel("#dashboard-involvement-filter", involvement)});
    }
    const services = params.getAll("service_id");
    if (services.length) {
        chips.push({label: i18n.t("alerts.filters.service"),
            value: services.map(id => tableSelectOptionLabel("#dashboard-service-filter", id)).join(", ")});
    }
    renderTableFilterChips("#dashboard-active-filters", chips);
    if (window.location.pathname === "/") {
        AlertFilterState.remember("dashboard", params);
    }
    params.append("status", "firing");
    params.append("status", "acknowledged");
    $("#dashboard-view-alerts").attr("href", "/alerts?" + params.toString());
}

function renderDashboardActiveMessage(key, isError) {
    $("#dashboard-alerts").empty().append(
        $("<tr>").append($("<td>").attr("colspan", 9)
            .attr("role", isError ? "alert" : "status")
            .addClass("empty-table-cell").text(i18n.t(key)))
    );
}

function loadDashboardActiveAlerts(serviceValues) {
    const generation = ++dashboardActiveLoadGeneration;
    const scope = AlertFilterState.scope();
    const team = selectedTeamId();
    function isCurrent() {
        return generation === dashboardActiveLoadGeneration && AlertFilterState.isActive("dashboard")
            && scope === AlertFilterState.scope() && team === selectedTeamId();
    }
    // Preserve a deep-linked selection even while its service options load.
    if (serviceValues === undefined) {
        serviceValues = getTableFilterParamValues(new URLSearchParams(window.location.search), "service_id");
    }
    // Clear old rows immediately: they belong to a different filter selection.
    renderDashboardActiveMessage("common.loading");
    updateDashboardActiveFilters(serviceValues);
    loadTableServiceFilter("#dashboard-service-filter", serviceValues,
        function (error) {
            if (!isCurrent()) return;
            if (error) {
                renderDashboardActiveMessage(dashboardErrorKey(error), true);
                showApiError(error);
                return;
            }
            updateDashboardActiveFilters();
            const params = dashboardActiveFilterParams();
            params.delete("team");
            if (selectedTeamId()) params.set("team_id", selectedTeamId());
            params.append("status", "firing");
            params.append("status", "acknowledged");
            params.set("page_size", "8");
            params.set("sort", "activity");
            params.set("order", "desc");
            apiGet("/api/alert-groups?" + params.toString(), function (response) {
                if (!isCurrent()) return;
                if (!Array.isArray(response) && !Array.isArray(response?.items)) {
                    renderDashboardActiveMessage("overview.filters.load_error", true);
                    return;
                }
                renderDashboardAlertsTable(dashboardAsArray(response));
            }, function (xhr) {
                if (!isCurrent()) return;
                renderDashboardActiveMessage(xhr.status === 403 ? "shared.api.access_denied" : "overview.filters.load_error", true);
                showApiError(xhr);
            });
        });
}

$(document).on("click", "#dashboard-my-alerts, #dashboard-all-alerts", function () {
    setSelectValue("#dashboard-involvement-filter", this.id === "dashboard-my-alerts" ? "any" : "");
    loadDashboardActiveAlerts();
});
$(document).on("change", "#dashboard-involvement-filter, #dashboard-service-filter", function () {
    if (isTableFilterSilent(this)) return;
    loadDashboardActiveAlerts(this.id === "dashboard-service-filter" ? getTableFilterValues(this) : undefined);
});
$(document).on("click", "#dashboard-toggle-filters", function () {
    const expanded = $(this).attr("aria-expanded") !== "true";
    $(this).attr("aria-expanded", String(expanded));
    $("#dashboard-alert-filters").prop("hidden", !expanded);
});
$(document).on("click", "#dashboard-reset-filters", function () {
    setSelectValue("#dashboard-involvement-filter", "");
    setTableFilterValues("#dashboard-service-filter", []);
    loadDashboardActiveAlerts([]);
});

function renderDashboardAlertsTable(alerts) {
    const tbody = $("#dashboard-alerts");
    tbody.empty();

    if (!alerts.length) {
        tbody.append(
            $("<tr>").append(
                $("<td>")
                    .attr("colspan", "9")
                    .addClass("empty-table-cell")
                    .text(i18n.t(
                        $("#dashboard-involvement-filter").val() || getTableFilterValues("#dashboard-service-filter").length
                            ? "overview.filters.empty" : "overview.empty.no_active_groups"
                    ))
            )
        );
        return;
    }

    alerts.forEach(function (alert) {
        tbody.append(renderDashboardAlertRow(alert));
    });
}

function renderDashboardAlertRow(alert) {
    const row = $("<tr>");

    row.append(
        $("<td>").append(
            $("<button>")
                .attr("type", "button")
                .attr("title", i18n.t("overview.alert.show_details"))
                .addClass("overview-id-link")
                .text("#" + alert.id)
                .on("click", function () {
                    if (typeof showAlertDetails === "function") {
                        showAlertDetails(alert.id);
                    }
                })
        )
    );
    row.append(
        $("<td>")
            .addClass("overview-alert-title-cell")
            .append($("<div>").addClass("overview-alert-title").text(alert.title || "-"))
            .append($("<div>").addClass("overview-alert-meta").text([
                alert.service_name || alert.service_slug, alert.source || alert.route_name
                    || i18n.t("overview.alert.fallback"), dashboardEscalationText(alert)
            ].filter(Boolean).join(" · ")))
    );
    row.append(
        $("<td>").append(
            makeAlertBadge(
                dashboardSeverityDisplayLabel(alert.severity),
                severityBadgeClass(alert.severity)
            ).addClass("ir-severity")
        )
    );

    row.append(
        $("<td>").append(
            makeAlertBadge(alertPriorityShortLabel(alert), priorityBadgeClass(alert))
                .addClass("ir-priority").attr("data-priority", alertPrioritySlug(alert))
                .attr("title", alertPriorityLabel(alert))
        )
    );

    row.append($("<td>").append(alertHandlingPill(alert)));
    row.append($("<td>").text(alert.team_name || alert.team_slug || "-"));
    row.append($("<td>").addClass("overview-duration-cell").text(alertDuration(alert)));
    row.append($("<td>").text(formatDateTimeMinutes(dashboardDateValue(alert))));

    const actionsCell = $("<td>").addClass("actions-cell");
    const actions = $("<div>").addClass("table-actions");

    if (canRespondObject(alert) && typeof makeActionMenu === "function") {
        const shelved = dashboardAlertIsShelved(alert);
        const items = [];

        if (alert.status === "firing" && !shelved) {
            items.push({
                label: i18n.t("overview.actions.ack"),
                icon: "fas fa-check",
                onClick: function () {
                    dashboardRunAlertAction(alert.id, "acknowledge");
                },
            });
        }

        if (shelved) {
            items.push({
                label: i18n.t("alert_details.actions.unshelve"),
                icon: "fas fa-box-open",
                onClick: function () {
                    dashboardRunAlertAction(alert.id, "unshelve");
                },
            });
        } else {
            items.push({
                label: i18n.t("alert_details.actions.shelve"),
                icon: "fas fa-box-archive",
                onClick: function () {
                    dashboardShelveAlert(alert);
                },
            });
        }

        if (alert.status !== "resolved") {
            items.push({
                label: i18n.t("overview.actions.resolve"),
                icon: "fas fa-check-double",
                onClick: function () {
                    dashboardRunAlertAction(alert.id, "resolve");
                },
            });
        }

        actions.append(
            makeActionMenu({
                object: alert,
                label: i18n.t("shared.actions"),
                items: items,
            })
        );
    }

    actionsCell.append(actions);
    row.append(actionsCell);
    return row;
}

function dashboardActivityEventLabel(eventType) {
    if (typeof alertEventTypeLabel === "function") {
        const existing = alertEventTypeLabel(eventType);
        if (existing && existing !== eventType) {
            return existing;
        }
    }

    return String(eventType || "-")
        .replace(/_/g, " ")
        .replace(/\b\w/g, function (letter) {
            return letter.toUpperCase();
        });
}

function dashboardActivityDotClass(eventType) {
    const normalized = String(eventType || "").toLowerCase();

    if (["resolved", "alert_group_unshelved"].includes(normalized)) {
        return "overview-dot-resolved";
    }
    if ([
        "acknowledged",
        "priority_changed",
        "priority_auto_updated",
        "priority_auto_recalculated",
        "maintenance_applied",
        "maintenance_released",
    ].includes(normalized)) {
        return "overview-dot-acknowledged";
    }
    if (["reopened", "escalated", "routing_error"].includes(normalized)) {
        return "overview-dot-firing";
    }
    if ([
        "alert_group_shelved",
        "alert_group_shelve_expired",
        "silenced",
        "unsilenced",
        "merged",
        "merge_target_updated",
    ].includes(normalized)) {
        return "overview-dot-silenced";
    }

    return "overview-dot-activity";
}

function dashboardActivityActor(event) {
    const user = event && event.user ? event.user : {};
    return user.display_name || user.username || i18n.t("overview.activity.system");
}

function loadDashboardActivity() {
    const target = "#dashboard-recent-activity";
    dashboardMessage(target, "common.loading");
    dashboardRequest("/api/alert-groups/activity", new URLSearchParams({limit: 6}),
        renderDashboardActivity, key => dashboardMessage(target, key));
}

function renderDashboardActivity(events) {
    const target = $("#dashboard-recent-activity").empty();
    if (!events.length) {
        dashboardMessage(target, "overview.activity.none");
        return;
    }
    events.forEach(function (event) {
        const group = event.alert_group || {};
        const item = $("<button>")
            .attr("type", "button")
            .addClass("overview-list-item overview-list-button dashboard-activity-item")
            .on("click", function () {
                if (group.id && typeof showAlertDetails === "function") {
                    showAlertDetails(group.id);
                }
            });

        item.append(
            event.user ? UserAppearance.avatar(event.user) : $("<span>")
                .addClass("overview-list-dot")
                .addClass(dashboardActivityDotClass(event.event_type))
        );

        const main = $("<div>").addClass("list-main dashboard-activity-copy");
        main.append(
            $("<div>")
                .addClass("list-title")
                .text((group.id ? "#" + group.id + " " : "") + (group.title || i18n.t("overview.alert.fallback")))
        );
        main.append(
            $("<div>")
                .addClass("list-subtitle")
                .text(
                    dashboardActivityEventLabel(event.event_type)
                    + " · "
                    + dashboardActivityActor(event)
                )
        );

        if (event.message) {
            main.append(
                $("<div>")
                    .addClass("dashboard-activity-message")
                    .text(event.message)
            );
        }

        item.append(main);
        item.append(
            $("<span>")
                .addClass("overview-list-time dashboard-activity-time")
                .text(formatDateTimeMinutes(event.created_at))
        );
        target.append(item);
    });
}

function loadDashboardOncall() {
    const target = "#dashboard-oncall-now";
    dashboardMessage(target, "common.loading");
    dashboardRequest("/api/rotations", new URLSearchParams(),
        renderDashboardOncall, key => dashboardMessage(target, key));
}

function renderDashboardOncall(rotations) {
    const target = $("#dashboard-oncall-now");
    target.empty();

    const items = dashboardAsArray(rotations)
        .filter(function (rotation) {
            return rotation && rotation.enabled !== false;
        })
        .sort(function (left, right) {
            return String(left.team_name || left.team_slug || "").localeCompare(
                String(right.team_name || right.team_slug || "")
            ) || String(left.name || "").localeCompare(String(right.name || ""));
        });

    if (!items.length) {
        target.append(
            $("<div>")
                .addClass("overview-empty")
                .text(i18n.t("overview.oncall.none"))
        );
        return;
    }

    items.slice(0, 6).forEach(function (rotation) {
        const userName = rotation.current_oncall || i18n.t("overview.oncall.unassigned");
        const hasOncall = Boolean(rotation.current_oncall);
        const teamName = rotation.team_name || rotation.team_slug || "-";
        const rotationName = rotation.name || i18n.t(
            "overview.oncall.rotation_fallback",
            {id: rotation.id}
        );

        target.append(
            $("<button>")
                .attr("type", "button")
                .addClass("list-item overview-list-button dashboard-oncall-item")
                .on("click", function () {
                    navigate(
                        "/calendar?team_id="
                        + encodeURIComponent(rotation.team_id)
                        + "&rotation_id="
                        + encodeURIComponent(rotation.id),
                        true
                    );
                })
                .append(
                    UserAppearance.avatar(rotation.current_oncall_user, "avatar", userName)
                )
                .append(
                    $("<span>")
                        .addClass("list-main")
                        .append(
                            $("<span>")
                                .addClass("list-title")
                                .text(userName)
                        )
                        .append(
                            $("<span>")
                                .addClass("list-subtitle")
                                .text(teamName + " · " + rotationName)
                        )
                )
                .append(
                    $("<span>")
                        .addClass("dashboard-oncall-status")
                        .toggleClass("is-gap", !hasOncall)
                        .text(
                            hasOncall
                                ? i18n.t("overview.oncall.now")
                                : i18n.t("overview.oncall.gap")
                        )
                )
        );
    });

    if (items.length > 6) {
        target.append(
            $("<button>")
                .attr("type", "button")
                .addClass("overview-list-item overview-list-button dashboard-impact-more")
                .text(i18n.t("overview.oncall.more", {count: items.length - 6}))
                .on("click", function () {
                    navigate(appUrlWithGlobalTeamScope("/calendar"), true);
                })
        );
    }
}

function dashboardDoughnutData(counts, order, labelFunction, colorFunction) {
    const labels = [];
    const values = [];
    const colors = [];

    order.forEach(function (key) {
        const count = Number(counts[key] || 0);
        if (!count) {
            return;
        }
        labels.push(labelFunction(key));
        values.push(count);
        colors.push(colorFunction(key));
    });

    return {
        labels: labels,
        values: values,
        colors: colors,
    };
}

function dashboardSeverityColor(value) {
    const normalized = normalizeAlertValue(value);
    const colors = {
        critical: dashboardThemeToken("--md-danger", "#dc2626"),
        high: dashboardThemeToken("--md-warning", "#d97706"),
        warning: dashboardThemeToken("--md-warning", "#d97706"),
        medium: dashboardThemeToken("--md-info", "#0284c7"),
        info: dashboardThemeToken("--md-info", "#0284c7"),
        low: dashboardThemeToken("--md-primary", "#2563eb"),
        unknown: dashboardThemeToken("--md-muted", "#64748b"),
    };

    return colors[normalized] || colors.unknown;
}

function renderDashboardSeveritySplit(alerts) {
    const counts = dashboardGroupCount(alerts, "severity", "unknown");
    const order = ["critical", "high", "warning", "medium", "info", "low", "unknown"];
    order.push(...Object.keys(counts).filter(key => !order.includes(key)));
    const chartData = dashboardDoughnutData(
        counts,
        order,
        dashboardSeverityDisplayLabel,
        dashboardSeverityColor
    );
    const total = chartData.values.reduce(function (sum, value) { return sum + value; }, 0);

    dashboardRenderChart(
        "severity",
        "#dashboard-severity-chart",
        {
            type: "doughnut",
            data: {
                labels: chartData.labels,
                datasets: [{
                    data: chartData.values,
                    backgroundColor: chartData.colors,
                    borderWidth: 0,
                    hoverOffset: 5,
                }],
            },
            options: dashboardDoughnutOptions(
                total,
                i18n.t("overview.charts.alerts_label")
            ),
            plugins: [dashboardDoughnutCenterPlugin],
        },
        total > 0
    );
}

function dashboardPriorityColor(value) {
    const colors = {
        p1: dashboardThemeToken("--md-danger", "#dc2626"),
        p2: dashboardThemeToken("--md-warning", "#d97706"),
        p3: dashboardThemeToken("--md-info", "#0284c7"),
        p4: dashboardThemeToken("--md-primary", "#2563eb"),
        p5: dashboardThemeToken("--md-muted", "#64748b"),
    };

    return colors[normalizeAlertValue(value)] || colors.p5;
}

function renderDashboardPrioritySplit(alerts) {
    const counts = Object.create(null);
    const priorities = new Map();
    for (const alert of alerts) {
        const slug = alertPrioritySlug(alert);
        counts[slug] = (counts[slug] || 0) + 1;
        priorities.set(slug, alert);
    }
    const order = [...priorities.keys()].sort((a, b) =>
        alertPriorityOrder(priorities.get(a)) - alertPriorityOrder(priorities.get(b))
        || a.localeCompare(b)
    );
    const chartData = dashboardDoughnutData(
        counts,
        order,
        slug => alertPriorityLabel(priorities.get(slug)),
        dashboardPriorityColor
    );
    const total = chartData.values.reduce(function (sum, value) { return sum + value; }, 0);

    dashboardRenderChart(
        "priority",
        "#dashboard-priority-chart",
        {
            type: "doughnut",
            data: {
                labels: chartData.labels,
                datasets: [{
                    data: chartData.values,
                    backgroundColor: chartData.colors,
                    borderWidth: 0,
                    hoverOffset: 5,
                }],
            },
            options: dashboardDoughnutOptions(
                total,
                i18n.t("overview.charts.alerts_label")
            ),
            plugins: [dashboardDoughnutCenterPlugin],
        },
        total > 0
    );
}

function renderDashboardTeamSummary(alerts) {
    const unknownTeam = i18n.t("overview.labels.unknown_team");
    const teamCounts = Object.create(null);

    dashboardActiveAlerts(alerts).forEach(function (alert) {
        const team = alert.team_slug || alert.team_name || unknownTeam;
        if (!teamCounts[team]) {
            teamCounts[team] = {firing: 0, acknowledged: 0, total: 0};
        }

        if (alert.status === "firing") {
            teamCounts[team].firing += 1;
        } else if (alert.status === "acknowledged") {
            teamCounts[team].acknowledged += 1;
        }
        teamCounts[team].total += 1;
    });

    const order = Object.keys(teamCounts).sort(function (left, right) {
        return teamCounts[right].total - teamCounts[left].total;
    }).slice(0, 8);
    const options = dashboardChartOptions();

    options.indexAxis = "y";
    options.scales = {
        x: {
            beginAtZero: true,
            stacked: true,
            ticks: {precision: 0},
        },
        y: {
            stacked: true,
            grid: {display: false},
        },
    };

    dashboardRenderChart(
        "team",
        "#dashboard-team-chart",
        {
            type: "bar",
            data: {
                labels: order,
                datasets: [
                    {
                        label: i18n.t("alerts.status.firing"),
                        data: order.map(function (team) { return teamCounts[team].firing; }),
                        backgroundColor: dashboardThemeToken("--md-danger", "#dc2626"),
                        borderRadius: 7,
                        borderSkipped: false,
                        barThickness: 18,
                    },
                    {
                        label: i18n.t("alerts.status.acknowledged"),
                        data: order.map(function (team) { return teamCounts[team].acknowledged; }),
                        backgroundColor: dashboardThemeToken("--md-warning", "#d97706"),
                        borderRadius: 7,
                        borderSkipped: false,
                        barThickness: 18,
                    },
                ],
            },
            options: options,
        },
        order.length > 0
    );
}

function dashboardServiceHealthColor(status) {
    const colors = {
        operational: dashboardThemeToken("--md-operational", "#16a34a"),
        degraded: dashboardThemeToken("--md-degraded", "#f59e0b"),
        partial_outage: dashboardThemeToken("--md-partial-outage", "#f97316"),
        major_outage: dashboardThemeToken("--md-major-outage", "#dc2626"),
        maintenance: dashboardThemeToken("--md-maintenance", "#7c3aed"),
        unknown: dashboardThemeToken("--md-muted", "#64748b"),
    };

    return colors[status] || colors.unknown;
}

const dashboardHealthStates = [
    "operational", "degraded", "partial_outage", "major_outage", "maintenance", "unknown",
];

function renderDashboardServiceHealth(rows) {
    const counts = dashboardGroupCount(rows, "effective_status", "unknown");
    const legend = $("#dashboard-health-legend").empty();
    const chartData = dashboardDoughnutData(
        counts, dashboardHealthStates, dashboardImpactStatusLabel, dashboardServiceHealthColor
    );
    const options = dashboardDoughnutOptions(rows.length, i18n.t("overview.charts.services_label"));
    options.plugins.legend.display = false;
    options.cutout = "76%";

    for (const status of dashboardHealthStates) {
        if (!counts[status]) continue;
        const marker = $("<i>").attr("aria-hidden", "true")
            .css("color", dashboardServiceHealthColor(status));
        if (status === "unknown") marker.addClass("fa-solid fa-circle-question");
        else if (status === "maintenance") marker.addClass("fa-solid fa-wrench");
        else marker.addClass("fa-solid fa-circle");
        legend.append($("<div>").attr("data-health", status).append(
            $("<dt>").append(marker, document.createTextNode(dashboardImpactStatusLabel(status))),
            $("<dd>").text(counts[status])
        ));
    }
    dashboardRenderChart("serviceHealth", "#dashboard-service-health-chart", {
        type: "doughnut",
        data: {
            labels: chartData.labels,
            datasets: [{
                data: chartData.values,
                backgroundColor: chartData.colors,
                borderColor: dashboardThemeToken("--md-surface", "#ffffff"),
                borderWidth: 2,
                hoverOffset: 3,
            }],
        },
        options,
        plugins: [dashboardDoughnutCenterPlugin],
    }, rows.length > 0);
}

$(document).on("click", "#reload-dashboard", loadDashboard);

function dashboardDisplayName(name, slug, fallback) {
    return name || slug || fallback || "-";
}

function dashboardImpactStatusRank(status) {
    const ranks = {
        disabled: 0,
        operational: 1,
        unknown: 2,
        maintenance: 3,
        degraded: 4,
        partial_outage: 5,
        major_outage: 6,
    };

    return ranks[status || "unknown"] || 0;
}

function dashboardImpactStatusLabel(status) {
    const normalized = String(status || "unknown").toLowerCase();
    const key = "overview.impact.status." + normalized;
    return i18n.t(key, {}, normalized.replace(/_/g, " "));
}

function dashboardImpactStatusCssClass(status) {
    const normalized = status || "unknown";

    return {
        major_outage: "impact-status-major",
        partial_outage: "impact-status-partial",
        degraded: "impact-status-degraded",
        maintenance: "impact-status-maintenance",
        operational: "impact-status-operational",
        disabled: "impact-status-neutral",
        unknown: "impact-status-neutral"
    }[normalized] || "impact-status-neutral";
}

function dashboardImpactBadge(status) {
    const normalized = status || "unknown";

    return $("<span>")
        .addClass("status-pill impact-status-pill")
        .addClass(dashboardImpactStatusCssClass(normalized))
        .text(dashboardImpactStatusLabel(normalized));
}

function dashboardImpactIssueRootCause(issue) {
    return dashboardDisplayName(
        issue.root_cause_service_name,
        issue.root_cause_service_slug,
        issue.root_cause_service_display
    );
}

function dashboardImpactIssuePath(issue) {
    const path = dashboardAsArray(issue.path);

    if (!path.length) {
        return dashboardDisplayName(
            issue.service_name,
            issue.service_slug,
            issue.service_display
        );
    }

    return path.map(function (node) {
        return dashboardDisplayName(
            node.service_name,
            node.service_slug,
            node.service_display
        );
    }).join(" → ");
}

function dashboardBestImpactIssue(row) {
    const issues = dashboardImpactIssues(row);

    if (!issues.length) {
        return null;
    }

    return issues
        .slice()
        .sort(function (left, right) {
            return dashboardImpactStatusRank(right.impact_status || right.status)
                - dashboardImpactStatusRank(left.impact_status || left.status);
        })[0];
}

function dashboardImpactRows(rows) {
    return dashboardAsArray(rows)
        .filter(function (row) {
            return row.effective_status
                && row.effective_status !== "operational"
                && row.effective_status !== "disabled";
        })
        .sort(function (left, right) {
            return dashboardImpactStatusRank(right.effective_status)
                - dashboardImpactStatusRank(left.effective_status)
                || Number(right.critical_open_alert_groups || 0) - Number(left.critical_open_alert_groups || 0)
                || Number(right.open_alert_groups || 0) - Number(left.open_alert_groups || 0);
        });
}

function dashboardImpactState(key) {
    dashboardLastServiceRows = [];
    $("#dashboard-impact-ratio, #dashboard-impacted-services-count").text("—");
    $("#dashboard-health-legend, #dashboard-health-limit").empty();
    dashboardDestroyChart("serviceHealth");
    dashboardChartState("#dashboard-service-health-chart", false, key);
    dashboardMessage("#dashboard-service-impact", key);
}

function loadDashboardServiceImpact() {
    dashboardImpactState("common.loading");
    // Impact v2 truncates the result before computing its summary.
    const limit = 500;
    const params = new URLSearchParams({limit, include_blast_radius: false});
    dashboardRequest("/api/services/impact", params, function (items) {
        const rows = items.filter(row => row.enabled !== false && row.effective_status !== "disabled")
            .map(row => dashboardHealthStates.includes(row.effective_status)
                ? row : {...row, effective_status: "unknown"});
        const affected = dashboardImpactRows(rows);
        dashboardLastServiceRows = rows;
        const limited = items.length === limit;
        if (limited) {
            $("#dashboard-health-limit").text(i18n.t("overview.charts.limit", {count: limit}));
        }
        $("#dashboard-impact-ratio").text(affected.length).append(
            $("<small>").text(" / " + rows.length + (limited ? "+" : ""))
        );
        renderDashboardServiceHealth(rows);
        renderDashboardServiceImpact(affected);
    }, dashboardImpactState);
}

function renderDashboardServiceImpact(rows) {
    const target = $("#dashboard-service-impact");
    target.empty();

    $("#dashboard-impacted-services-count").text(rows.length);

    if (!rows.length) {
        target.append(
            $("<div>")
                .addClass("overview-empty")
                .text(i18n.t("overview.impact.none"))
        );
        return;
    }

    rows.slice(0, 5).forEach(function (row) {
        target.append(renderDashboardServiceImpactItem(row));
    });

    if (rows.length > 5) {
        target.append(
            $("<button>")
                .attr("type", "button")
                .addClass("overview-list-item overview-list-button dashboard-impact-more")
                .text(i18n.t("overview.impact.more", {count: rows.length - 5}))
                .on("click", function () {
                    navigate(appUrlWithGlobalTeamScope("/services"), true);
                })
        );
    }
}

function renderDashboardServiceImpactItem(row) {
    const serviceName = dashboardDisplayName(
        row.service_name,
        row.service_slug,
        i18n.t("overview.impact.service_number", {id: row.service_id})
    );

    const teamName = dashboardDisplayName(row.team_name, row.team_slug);
    const issue = dashboardBestImpactIssue(row);

    const item = $("<button>")
        .attr("type", "button")
        .addClass("overview-list-item overview-list-button dashboard-impact-item")
        .addClass(
            "dashboard-impact-item-"
            + String(row.effective_status || "unknown").replace(/_/g, "-")
        )
        .on("click", function () {
            navigate(appUrlWithGlobalTeamScope("/services"), true);
        });

    item.append(
        $("<span>")
            .addClass("overview-list-dot")
            .addClass("overview-dot-" + String(row.effective_status || "unknown").replace(/_/g, "-"))
    );

    const main = $("<div>").addClass("list-main");

    main.append(
        $("<div>")
            .addClass("overview-list-title dashboard-impact-title")
            .text(serviceName)
    );

    const subtitleParts = [
        teamName,
        i18n.t("overview.impact.open", {count: Number(row.open_alert_groups || 0)}),
    ];

    if (Number(row.critical_open_alert_groups || 0) > 0) {
        subtitleParts.push(i18n.t("overview.impact.critical", {count: Number(row.critical_open_alert_groups || 0)}));
    }

    main.append(
        $("<div>")
            .addClass("list-subtitle")
            .text(subtitleParts.join(" · "))
    );

    if (issue) {
        main.append(
            $("<div>")
                .addClass("dashboard-impact-root")
                .text(i18n.t("overview.impact.root_cause", {
                    root: dashboardImpactIssueRootCause(issue),
                    path: dashboardImpactIssuePath(issue),
                }))
        );
    } else if (dashboardHasAlertImpact(row)) {
        main.append(
            $("<div>")
                .addClass("dashboard-impact-root")
                .text(i18n.t("overview.impact.caused_by_alerts"))
        );
    }

    item.append(main);

    item.append(
        $("<div>")
            .addClass("dashboard-impact-status")
            .append(dashboardImpactBadge(row.effective_status))
    );

    return item;
}
function dashboardHasAlertImpact(row) {
    return !!(
        row &&
        row.alert_impact_status &&
        row.alert_impact_status !== "operational"
    );
}


function dashboardImpactIssues(row) {
    const rootCauses = dashboardAsArray(row.root_causes);
    const paths = row.explanation ? dashboardAsArray(row.explanation.paths) : [];

    if (paths.length) {
        return paths.map(function (path, index) {
            const nodes = dashboardNormalizeImpactPath(path);
            const rootCause = dashboardFindRootCauseForPath(rootCauses, nodes) ||
                rootCauses[index] ||
                rootCauses[0] ||
                {};

            return dashboardBuildImpactIssue(row, rootCause, nodes, index);
        });
    }

    return rootCauses.map(function (rootCause, index) {
        const path = dashboardNormalizeImpactPath(rootCause.path);

        return dashboardBuildImpactIssue(
            row,
            rootCause,
            path.length ? path : [dashboardRootCauseToPathNode(rootCause)],
            index
        );
    });
}


function dashboardNormalizeImpactPath(path) {
    return dashboardAsArray(path).map(function (node) {
        node = node || {};

        return {
            service_id: node.service_id,
            service_name: node.service_name,
            service_slug: node.service_slug,
            service_display: node.service_name || node.service_slug,
            status: node.effective_status || node.status || "unknown",
            dependency_type: node.dependency_type || null,
            criticality: node.dependency_criticality || node.criticality || null,
        };
    });
}


function dashboardFindRootCauseForPath(rootCauses, nodes) {
    if (!rootCauses.length || !nodes.length) {
        return null;
    }

    const lastNode = nodes[nodes.length - 1];

    return rootCauses.find(function (cause) {
        return Number(cause.service_id) === Number(lastNode.service_id);
    }) || null;
}


function dashboardRootCauseToPathNode(rootCause) {
    rootCause = rootCause || {};

    return {
        service_id: rootCause.service_id,
        service_name: rootCause.service_name,
        service_slug: rootCause.service_slug,
        service_display: rootCause.service_name || rootCause.service_slug,
        status: rootCause.effective_status || rootCause.status || "unknown",
        dependency_type: null,
        criticality: null,
    };
}


function dashboardBuildImpactIssue(row, rootCause, path, index) {
    path = dashboardNormalizeImpactPath(path);
    rootCause = rootCause || {};

    const directNode = path.length ? path[0] : dashboardRootCauseToPathNode(rootCause);

    return {
        service_id: directNode.service_id || rootCause.service_id || row.service_id,
        service_name: directNode.service_name || rootCause.service_name || row.service_name,
        service_slug: directNode.service_slug || rootCause.service_slug || row.service_slug,
        service_display: directNode.service_display ||
            directNode.service_name ||
            directNode.service_slug ||
            rootCause.service_name ||
            rootCause.service_slug,

        status: rootCause.effective_status ||
            rootCause.status ||
            directNode.status ||
            row.effective_status ||
            "unknown",

        impact_status: row.dependency_impact_status ||
            row.effective_status ||
            "unknown",

        dependency_type: directNode.dependency_type || "dependency",
        criticality: directNode.criticality || "important",

        root_cause_service_id: rootCause.service_id || directNode.service_id || row.service_id,
        root_cause_service_name: rootCause.service_name || directNode.service_name || row.service_name,
        root_cause_service_slug: rootCause.service_slug || directNode.service_slug || row.service_slug,
        root_cause_service_display: rootCause.service_name || rootCause.service_slug,

        path: path,
        depth: Math.max(path.length - 1, 0),

        cycle_detected: !!row.cycle_detected,
        depth_limited: !!row.depth_limited,
        contributes_to_impact: row.primary_reason !== "none",

        description: row.explanation ? row.explanation.message : null,
        _index: index,
    };
}

document.addEventListener("incidentrelay:theme-change", function () {
    if (!AlertFilterState.isActive("dashboard")) return;
    if (dashboardLastAlerts.length) {
        renderDashboardAlertCharts(dashboardLastAlerts);
    }

    if (dashboardLastServiceRows.length) {
        renderDashboardServiceHealth(dashboardLastServiceRows);
    }
});
