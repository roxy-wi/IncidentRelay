(function () {
    let loadSequence = 0;

    function clearFocusedRequest() {
        const url = new URL(window.location.href);
        if (!url.searchParams.has("responder_request")) { return false; }
        url.searchParams.delete("responder_request");
        history.replaceState({...history.state, path: url.pathname + url.search + url.hash}, "", url);
        return true;
    }

    function notificationCenterRoot() {
        let root = $("#notification-center-root");

        if (root.length) {
            return root;
        }

        const mount = $("#notification-center-mount");

        root = $("<div>")
            .attr("id", "notification-center-root")
            .addClass("notification-center-root");

        if (mount.length) {
            mount.empty().append(root);
        } else {
            root.appendTo("body");
        }

        return root;
    }

    function renderNotificationButton(payload, open) {
        const root = notificationCenterRoot();
        const count = Number(payload.unread_count || 0);
        const wasOpen = root.find(".notification-center-panel").is(":visible");
        const bellFocused = root.find(".notification-center-button").is(":focus");
        root.empty();

        const button = $("<button>")
            .attr("type", "button")
            .attr("aria-controls", "notification-center-panel")
            .attr("aria-expanded", String(open || wasOpen))
            .attr("aria-label", i18n.t("notification_center.notifications"))
            .attr("title", i18n.t("notification_center.notifications"))
            .addClass("btn btn-icon notification-center-button")
            .append(
                $("<i>")
                    .addClass(count > 0 ? "fa-solid fa-bell" : "fa-regular fa-bell")
                    .attr("aria-hidden", "true")
            );

        if (count > 0) {
            button.append(
                $("<span>")
                    .addClass("notification-center-badge")
                    .text(count > 99 ? "99+" : String(count))
            );
        }

        const panel = $("<div>")
            .attr("id", "notification-center-panel")
            .addClass("notification-center-panel")
            .toggle(open || wasOpen);

        renderNotificationItems(panel, payload.items || []);

        function closePanel() {
            panel.hide();
            button.attr("aria-expanded", "false");
            if (clearFocusedRequest()) { loadNotificationCenter(); }
        }

        button.on("click", function (event) {
            event.stopPropagation();
            if (panel.is(":visible")) return closePanel();
            panel.show();
            button.attr("aria-expanded", "true");
        });

        panel.on("click", function (event) {
            event.stopPropagation();
        });

        $(document)
            .off(".notificationCenter")
            .on("click.notificationCenter", closePanel)
            .on("keydown.notificationCenter", function (event) {
                if (event.key !== "Escape" || !panel.is(":visible")) return;
                closePanel();
                button.trigger("focus");
            });

        root.append(button).append(panel);
        if (bellFocused) button[0].focus({preventScroll: true});
    }

    function notificationCenterUserLabel(user) {
        if (!user) {
            return i18n.t("notification_center.unknown_user");
        }

        return (
            user.display_name ||
            user.username ||
            user.email ||
            i18n.t("notification_center.user_id", {id: user.id || "-"})
        );
    }

    function notificationCenterItemTitle(item) {
        if (item && item.type === "responder_request") {
            return i18n.t("notification_center.responder_requested");
        }

        return item && item.title
            ? item.title
            : i18n.t("notification_center.notification");
    }

    function notificationCenterItemBody(item) {
        if (!item || item.type !== "responder_request" || !item.responder) {
            return item && item.body ? item.body : "";
        }

        const responder = item.responder;
        const requester = notificationCenterUserLabel(responder.requested_by);

        if (responder.message) {
            return requester + ": " + responder.message;
        }

        return i18n.t("notification_center.help_requested", {
            requester: requester,
        });
    }

    function notificationCenterActionLabel(action) {
        if (!action) {
            return "";
        }

        if (action.id === "accept") {
            return i18n.t("notification_center.accept");
        }

        if (action.id === "decline") {
            return i18n.t("notification_center.decline");
        }

        return action.label || "";
    }

    function notificationCenterIncidentStatus(status) {
        const normalized = String(status || "").toLowerCase();

        const keys = {
            firing: "notification_center.status.firing",
            acknowledged: "notification_center.status.acknowledged",
            resolved: "notification_center.status.resolved",
            maintenance: "notification_center.status.maintenance",
            open: "notification_center.status.open",
            closed: "notification_center.status.closed",
        };

        return keys[normalized]
            ? i18n.t(keys[normalized])
            : (status || "-");
    }

    function renderNotificationItems(panel, items) {
        panel.empty();

        $("<div>")
            .addClass("notification-center-title")
            .text(i18n.t("notification_center.title"))
            .appendTo(panel);

        if (!items.length) {
            $("<div>")
                .addClass("notification-center-empty")
                .text(i18n.t("notification_center.empty"))
                .appendTo(panel);
            return;
        }

        items.forEach(function (item) {
            panel.append(renderNotificationItem(item));
        });
    }

    function renderNotificationItem(item) {
        const row = $("<div>").addClass("notification-center-item");

        $("<div>")
            .addClass("notification-center-item-title")
            .text(notificationCenterItemTitle(item))
            .appendTo(row);

        $("<div>")
            .addClass("notification-center-item-body")
            .text(notificationCenterItemBody(item))
            .appendTo(row);

        if (item.responder && item.responder.requested_by) {
            row.find(".notification-center-item-body").prepend(UserAppearance.avatar(item.responder.requested_by));
        }

        if (item.responder && item.responder.target_type === "team") {
            $("<div>").addClass("notification-center-item-meta")
                .text("#" + item.incident_id + " · " + item.responder.target.label).appendTo(row);
        }

        if (item.alert_group) {
            $("<div>")
                .addClass("notification-center-item-meta")
                .text([
                    item.alert_group.team_name || i18n.t("notification_center.no_team"),
                    item.alert_group.service_name || i18n.t("notification_center.no_service"),
                    notificationCenterIncidentStatus(item.alert_group.status),
                ].join(" · "))
                .appendTo(row);
        }

        const actions = $("<div>").addClass("notification-center-actions");

        (item.actions || []).forEach(function (action) {
            if (!action.url || !action.status) {
                return;
            }

            $("<button>")
                .attr("type", "button")
                .addClass(
                    action.status === "accepted"
                        ? "btn btn-sm btn-success"
                        : "btn btn-sm btn-secondary"
                )
                .text(notificationCenterActionLabel(action))
                .on("click", function () {
                    updateResponderFromNotification(action.url, action.status);
                })
                .appendTo(actions);
        });

        if (actions.children().length) {
            row.append(actions);
        }

        if (item.url) {
            $("<a>")
                .attr("href", item.url)
                .addClass("notification-center-open")
                .text(i18n.t("notification_center.open_incident"))
                .appendTo(row);
        }

        return row;
    }

    function updateResponderFromNotification(url, status) {
        apiPut(
            url,
            {
                status: status,
            },
            function () {
                clearFocusedRequest();
                loadNotificationCenter();

                if (
                    window.AlertIncidentManagement &&
                    window.AlertIncidentManagement.refreshCurrent
                ) {
                    window.AlertIncidentManagement.refreshCurrent();
                }
            }
        );
    }

    function loadNotificationCenter() {
        const sequence = ++loadSequence;
        const url = new URL(window.location.href);
        const id = url.searchParams.get("responder_request");
        const focused = /^\d+$/.test(id || "");
        apiGet("/api/notification-center" + (focused ? "?responder_id=" + id : ""), function (payload) {
            if (sequence !== loadSequence) { return; }
            if (focused && new URLSearchParams(window.location.search).get("responder_request") !== id) { return; }
            renderNotificationButton(payload || {}, focused);
        });
    }

    window.NotificationCenter = {
        load: loadNotificationCenter,
    };

    $(function () {
        loadNotificationCenter();
        window.setInterval(loadNotificationCenter, 30000);
    });
})();
