/* One page-local observation shared by the page and its open alert dialog. */
window.OpenP1 = (function () {
    "use strict";

    const strips = Array.from(document.querySelectorAll(".open-p1"));
    const enabled = strips[0].dataset.enabled === "true";
    const statuses = ["firing", "acknowledged", "silenced"];
    let scope = "";
    let request = null;
    let snapshot = null;
    let unavailable = false;
    let previousInbox = null;
    let changes = [];
    let linked = null;

    // The topbar scrolls away on phones. Desktop height depends on the
    // theme, title wrapping and zoom, so a fixed offset can hide a P1.
    const header = document.querySelector("header.topbar");
    const pageStrip = document.querySelector("section.page > .open-p1");
    if (header && pageStrip && window.ResizeObserver) {
        const observer = new ResizeObserver(() => {
            const sticky = getComputedStyle(header).position === "sticky";
            const style = document.documentElement.style;
            style.setProperty("--ir-alerts-header", (sticky ? header.getBoundingClientRect().height : 0) + "px");
            style.setProperty("--ir-alerts-strip", pageStrip.getBoundingClientRect().height + "px");
        });
        observer.observe(header, {box: "border-box"});
        observer.observe(pageStrip, {box: "border-box"});
    }

    function currentScope() {
        const path = location.pathname.replace(/\/$/, "") || "/";
        const page = /^\/alerts(?:\/\d+)?$/.test(path) ? "/alerts" : path;
        if (!AlertFilterState.scope() || !(page === "/" || page === "/alerts" || /^\/incidents\/\d+$/.test(page))) {
            return "";
        }
        return [page, AlertFilterState.scope(), selectedTeamId() || ""].join("|");
    }

    function params(forApi) {
        const result = new URLSearchParams();
        statuses.forEach(status => result.append("status", status));
        result.set("priority", "p1");
        if (selectedTeamId()) result.set(forApi ? "team_id" : "team", selectedTeamId());
        return result;
    }

    function matchesInbox(url) {
        if (!url) return false;
        const actual = new URL(url, location.origin).searchParams;
        for (const [key, value] of Object.entries({page: "1", page_size: "25", sort: "activity", order: "desc"})) {
            if (actual.getAll(key).length === 1 && actual.get(key) === value) actual.delete(key);
        }
        const canonical = query => JSON.stringify(Array.from(query.entries()).sort());
        return canonical(actual) === canonical(params(true));
    }

    function reset() {
        scope = "";
        request = snapshot = previousInbox = linked = null;
        unavailable = false;
        changes = [];
        for (const strip of strips) {
            strip.hidden = true;
            strip.querySelector("details").open = false;
            strip.querySelector(".open-p1-viewed").onclick = null;
            strip.querySelector(".open-p1-scope").removeAttribute("title");
            strip.querySelector("a").removeAttribute("href");
            strip.querySelectorAll("a, span, summary, .open-p1-changes, .open-p1-list")
                .forEach(node => node.replaceChildren());
        }
    }

    function syncScope() {
        const next = currentScope();
        if (next !== scope) {
            reset();
            scope = next;
            if (scope) render();
        }
    }

    function active(cycle) {
        return request === cycle && scope === currentScope();
    }

    function failed(xhr) {
        if (xhr && (xhr.status === 401 || xhr.status === 403)) {
            reset();
            return;
        }
        unavailable = true;
        previousInbox = null;
        render();
    }

    function receive(response, cycle) {
        const total = response?.summary?.total;
        const items = response?.items;
        if (!Number.isSafeInteger(total) || total < 0 || !Array.isArray(items)
            || response.pagination?.total_items !== total || items.length !== Math.min(total, 25)
            || items.some(item => !Number.isSafeInteger(item?.id) || item.priority_slug !== "p1"
                || !statuses.includes(item.status)
                || (selectedTeamId() && String(item.team_id) !== String(selectedTeamId())))) {
            failed();
            return;
        }

        syncOpenAlertPriority(items);
        const batch = [];
        if (snapshot && !unavailable && snapshot.url === cycle.url) {
            if (total > snapshot.total) {
                batch.push({text: i18n.t("alerts.p1.increase", {old: snapshot.total, count: total})});
            }
            if (previousInbox && cycle.url === previousInbox.url) {
                for (const item of items) {
                    const old = previousInbox.priorities.get(item.id);
                    if (old && old !== "p1" && !snapshot.items.some(row => row.id === item.id)) {
                        batch.push({id: item.id, text: "#" + item.id + " · " + old.toUpperCase() + " → P1"});
                    }
                }
            }
        }
        snapshot = {
            total, items, url: cycle.url,
            time: new Date().toLocaleTimeString(i18n.locale, {hour: "2-digit", minute: "2-digit"})
        };
        unavailable = false;
        cycle.received = true;
        rememberInbox(cycle);
        changes.push(...batch);
        render(batch);
    }

    // Only pair completed observations from one refresh. The two responses
    // can arrive in either order and need not contain the same groups.
    function rememberInbox(cycle) {
        if (!cycle.received) return;
        previousInbox = cycle.inbox ? {url: cycle.url, priorities: cycle.inbox} : null;
    }

    function fetchPreview(cycle) {
        cycle.pending = true;
        function finish(response, error) {
            cycle.pending = false;
            if (!active(cycle)) return;
            if (cycle.repeat && error?.status !== 401 && error?.status !== 403) {
                // A newer inbox read overtook this preview. Coalesce any number
                // of waiting refreshes into a single up-to-date observation.
                cycle.repeat = false;
                fetchPreview(cycle);
            } else if (error) {
                failed(error);
            } else {
                receive(response, cycle);
            }
        }
        apiGet("/api/alert-groups?" + params(true), response => finish(response), xhr => finish(null, xhr));
    }

    function refresh(url) {
        syncScope();
        if (!scope || !enabled) return;
        const reuse = matchesInbox(url);
        const cycle = request?.pending && request.url === url ? request : {url};
        request = cycle;
        if (cycle.pending && url) {
            cycle.repeat = true;
            cycle.inbox = null;
        } else if (!reuse && !cycle.pending) {
            fetchPreview(cycle);
        }
        return {
            success(response) {
                if (!active(cycle)) return;
                const items = Array.isArray(response?.items) ? response.items : [];
                cycle.inbox = new Map(items.map(item => [item.id, item.priority_slug]));
                if (reuse) receive(response, cycle);
                else rememberInbox(cycle);
            },
            error(xhr) {
                if (!active(cycle)) return;
                if (reuse || xhr.status === 401 || xhr.status === 403) failed(xhr);
                else previousInbox = null;
            }
        };
    }

    function render(batch = []) {
        const team = selectedTeamId()
            ? document.querySelector("#global-team-filter").selectedOptions[0].text
            : i18n.t("alerts.p1.all");
        const auto = AlertFilterState.isActive("alerts") && document.querySelector("#alerts-auto-refresh").checked;
        const mode = i18n.t(auto ? "alerts.p1.auto" : "alerts.p1.manual");
        const time = snapshot ? i18n.t("alerts.checked", {time: snapshot.time}) : "";
        const status = unavailable ? "⚠ " + i18n.t("alerts.refresh_failed") : mode;
        const inDialog = document.getElementById("alert-details-modal").classList.contains("is-open");
        for (const strip of strips) {
            strip.hidden = false;
            strip.classList.toggle("is-stale", unavailable);
            strip.classList.toggle("has-changes", changes.length > 0);
            const label = strip.querySelector(".open-p1-scope");
            label.textContent = team;
            label.title = team;
            const total = strip.querySelector(".open-p1-total");
            total.textContent = enabled
                ? i18n.t("alerts.p1.open", {count: snapshot?.total ?? "—"}) : i18n.t("alerts.p1.disabled");
            if (enabled) total.href = "/alerts?" + params(false);
            const preview = strip.querySelector("details");
            preview.hidden = !snapshot;
            const message = changes.at(-1)?.text || i18n.t("alerts.p1.preview");
            preview.querySelector("summary").textContent = message;
            strip.querySelector(".open-p1-freshness").textContent =
                [linked === null ? "" : i18n.t("alerts.p1.linked", {count: linked}), time, status].filter(Boolean).join(" · ");
            strip.querySelector(".open-p1-refresh").hidden = !enabled;
            if (batch.length && Boolean(strip.closest("#alert-details-modal")) === inDialog) {
                strip.querySelector(".open-p1-announcement").textContent = batch.map(item => item.text).join(". ");
            }
        }
    }

    function showPreview(details) {
        const reviewed = changes.slice();
        const log = details.querySelector(".open-p1-changes");
        const list = details.querySelector(".open-p1-list");
        function line(parent, message, id) {
            const node = document.createElement(id ? "a" : "div");
            node.textContent = message;
            if (id) {
                node.href = "/alerts/" + id + "?" + params(false);
                node.target = "_blank";
                node.rel = "noopener";
            }
            parent.append(node);
        }
        log.replaceChildren();
        list.replaceChildren();
        for (const change of reviewed) line(log, change.text, change.id);
        const button = details.querySelector(".open-p1-viewed");
        button.hidden = reviewed.length === 0;
        button.onclick = function () {
            changes = changes.filter(change => !reviewed.includes(change));
            details.open = false;
            details.querySelector("summary").focus();
            render();
        };
        line(list, i18n.t("alerts.checked", {time: snapshot.time}));
        for (const item of snapshot.items) line(list, "#" + item.id + " · " + item.title, item.id);
    }

    for (const strip of strips) {
        const details = strip.querySelector("details");
        details.addEventListener("toggle", () => {
            if (details.open && snapshot) showPreview(details);
        });
        details.addEventListener("keydown", event => {
            if (event.key === "Escape" && details.open) {
                event.preventDefault();
                event.stopPropagation();
                details.open = false;
                details.querySelector("summary").focus();
            }
        });
        strip.querySelector(".open-p1-refresh").addEventListener("click", () => {
            if (AlertFilterState.isActive("alerts")) loadAlerts();
            else refresh();
        });
    }
    document.addEventListener("click", event => {
        for (const strip of strips) {
            const details = strip.querySelector("details");
            if (!details.contains(event.target)) details.open = false;
        }
    });
    function updateLinked(links) {
        if (scope !== currentScope() || !scope || !enabled) return null;
        const groups = new Map();
        for (const link of links || []) {
            const group = link.alert_group;
            if (link.active && group?.priority === "p1" && statuses.includes(group.status)) {
                groups.set(link.alert_group_id, group);
            }
        }
        linked = links ? groups.size : null;
        render();
        return links ? [...groups.values()] : null;
    }

    return {syncScope, reset, refresh, updateLinked, updateMode() { if (scope) render(); }};
})();
