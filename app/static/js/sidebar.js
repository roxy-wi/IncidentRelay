function normalizeSidebarPath(path) {
    const normalized = String(path || "/").replace(/\/+$/, "");
    return normalized || "/";
}

function setSidebarMenuGroupExpanded(group, expanded, persist) {
    const toggle = group.querySelector(".menu-group-toggle");

    group.classList.toggle("is-expanded", expanded);

    if (toggle) {
        toggle.setAttribute("aria-expanded", expanded ? "true" : "false");
    }

    if (persist === false) {
        return;
    }

    const groupName = group.dataset.menuGroup;

    if (groupName) {
        localStorage.setItem(
            "incidentrelay_menu_group_" + groupName + "_expanded",
            expanded ? "1" : "0"
        );
    }
}

function initSidebar() {
    const storageKey = "incidentrelay_sidebar_collapsed";
    const sidebar = document.getElementById("app-sidebar");
    const toggle = document.getElementById("sidebar-toggle");

    if (!sidebar || !toggle) {
        return;
    }

    const mobile = window.matchMedia("(max-width: 980px)");
    const trigger = document.getElementById("mobile-nav-open");
    const dismiss = document.getElementById("mobile-nav-close");
    const shade = document.getElementById("mobile-nav-shade");
    const content = document.querySelector("main.content");
    const account = document.getElementById("account-menu");

    function setDrawer(open, restoreFocus = true) {
        const wasOpen = sidebar.classList.contains("drawer-open");
        sidebar.classList.toggle("drawer-open", open);
        document.body.classList.toggle("nav-open", open);
        trigger.setAttribute("aria-expanded", String(open));
        shade.hidden = !open;
        content.inert = open;
        if (open) {
            sidebar.setAttribute("role", "dialog");
            sidebar.setAttribute("aria-modal", "true");
            dismiss.focus();
        } else {
            sidebar.removeAttribute("role");
            sidebar.removeAttribute("aria-modal");
            if (restoreFocus && wasOpen && mobile.matches) trigger.focus({preventScroll: true});
        }
    }

    trigger.addEventListener("click", () => setDrawer(true));
    dismiss.addEventListener("click", () => setDrawer(false));
    shade.addEventListener("click", () => setDrawer(false));
    sidebar.addEventListener("click", event => {
        if (mobile.matches && event.target.closest("a[href]")) setDrawer(false);
    }, true);
    window.addEventListener("popstate", () => setDrawer(false));
    function dismissAccountMenu(event) {
        if (account.open && !account.contains(event.target)) account.open = false;
    }
    document.addEventListener("click", dismissAccountMenu);
    document.addEventListener("focusin", dismissAccountMenu);
    document.addEventListener("keydown", event => {
        if (event.key !== "Escape") return;
        if (account.open) {
            account.open = false;
            account.querySelector("summary").focus();
        } else if (sidebar.classList.contains("drawer-open")) {
            setDrawer(false);
        } else {
            return;
        }
        event.preventDefault();
        event.stopPropagation();
    }, true);
    sidebar.addEventListener("keydown", event => {
        if (event.key !== "Tab" || !sidebar.classList.contains("drawer-open")) return;
        const items = Array.from(sidebar.querySelectorAll("a[href], button:enabled"))
            .filter(item => item.getClientRects().length);
        const first = items[0];
        const last = items[items.length - 1];
        if ((event.shiftKey && event.target === first) || (!event.shiftKey && event.target === last)) {
            event.preventDefault();
            (event.shiftKey ? last : first).focus();
        }
    });

    function setCollapsed(collapsed) {
        sidebar.classList.toggle("is-collapsed", collapsed);

        toggle.setAttribute(
            "aria-expanded",
            collapsed ? "false" : "true"
        );
        const toggleLabel = collapsed
            ? i18n.t("common.expand_sidebar", {}, "Expand sidebar")
            : i18n.t("common.collapse_sidebar", {}, "Collapse sidebar");

        toggle.setAttribute("aria-label", toggleLabel);
        toggle.setAttribute("title", toggleLabel);

        const icon = toggle.querySelector(".sidebar-toggle-icon");

        if (icon) {
            icon.textContent = collapsed ? "›" : "‹";
        }
    }

    function syncViewport() {
        setDrawer(false, false);
        setCollapsed(!mobile.matches && localStorage.getItem(storageKey) === "1");
    }

    syncViewport();
    mobile.addEventListener("change", syncViewport);
    toggle.addEventListener("click", function () {
        setCollapsed(!sidebar.classList.contains("is-collapsed"));
        localStorage.setItem(storageKey, sidebar.classList.contains("is-collapsed") ? "1" : "0");
    });

    const currentPath = normalizeSidebarPath(window.location.pathname);

    sidebar.querySelectorAll(".menu-group").forEach(function (group) {
        const groupName = group.dataset.menuGroup;
        const groupToggle = group.querySelector(".menu-group-toggle");

        if (!groupToggle) {
            return;
        }

        const containsCurrentPath = Array.from(
            group.querySelectorAll(".menu-link[href]")
        ).some(function (link) {
            return normalizeSidebarPath(link.getAttribute("href"))
                === currentPath;
        });

        if (containsCurrentPath) {
            group.classList.add("is-active");
        }

        const storedValue = groupName
            ? localStorage.getItem(
                "incidentrelay_menu_group_"
                + groupName
                + "_expanded"
            )
            : null;

        setSidebarMenuGroupExpanded(
            group,
            containsCurrentPath || storedValue === "1",
            false
        );

        groupToggle.addEventListener("click", function () {
            if (sidebar.classList.contains("is-collapsed")) {
                setCollapsed(false);
                localStorage.setItem(storageKey, "0");
                setSidebarMenuGroupExpanded(group, true);
                return;
            }

            setSidebarMenuGroupExpanded(
                group,
                !group.classList.contains("is-expanded")
            );
        });
    });

    document.querySelectorAll(".brand-link[data-page]").forEach(function (link) {
        link.addEventListener("click", function (event) {
            event.preventDefault();

            if (typeof navigate === "function") {
                navigate(appUrlWithGlobalTeamScope("/"), true);
                return;
            }

            window.location.href = "/";
        });
    });
}

document.addEventListener("DOMContentLoaded", initSidebar);
