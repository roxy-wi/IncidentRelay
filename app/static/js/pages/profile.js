let lastGeneratedProfileToken = "";
let currentProfileData = null;
let shiftPreferencesSaving = false;
let shiftPreferencesChanged = false;

function setProfileStatus(selector, message, isError) {
    /*
     * Render a small inline status message.
     */
    const element = $(selector);
    element
        .text(message || "")
        .toggleClass("status-firing", !!isError)
        .toggleClass("status-resolved", !!message && !isError);
}

function setProfileInlineStatus(selector, message, isError) {
    /*
     * Render inline profile status.
     */
    $(selector)
        .text(message || "")
        .toggleClass("status-firing", !!isError)
        .toggleClass("status-resolved", !!message && !isError);
}

function renderProfileHeader(profile) {
    /*
     * Render profile summary header.
     */
    const title = profile.display_name || profile.username || i18n.t("profile.title");
    const metaItems = [];

    if (profile.username) {
        metaItems.push("@" + profile.username);
    }
    if (profile.email) {
        metaItems.push(profile.email);
    }

    $("#profile-avatar").replaceWith(UserAppearance.avatar(profile, "person-avatar").attr("id", "profile-avatar"));
    $("#profile-display-title").text(title);
    $("#profile-display-meta").text(metaItems.join(" · ") || i18n.t("profile.header.no_contact"));
    renderProfileGroupsSummary(profile.groups || []);
    renderUserTeamMemberships("#profile-teams", profile.teams);
}

function renderProfileGroupsSummary(groups) {
    /*
     * Render group badges in the profile hero.
     */
    const container = $("#profile-groups-summary");
    container.empty();

    if (!groups.length) {
        container.append(
            $("<span>")
                .addClass("badge")
                .addClass("badge-info")
                .text(i18n.t("profile.groups.none"))
        );
        return;
    }

    groups.forEach(function (membership) {
        const groupName = membership.group_name || membership.group_slug || i18n.t("profile.groups.fallback", {id: membership.group_id});
        container.append(
            $("<span>")
                .addClass("badge")
                .addClass("badge-info")
                .text(groupName + " · " + RbacRoles.groupLabel(membership.role))
        );
    });
}

function fillProfileGroupSelects(profile) {
    /*
     * Fill token group and active group selects from profile memberships.
     */
    const tokenGroupSelect = $("#profile-token-group");
    const activeGroupSelect = $("#profile-active-group");

    tokenGroupSelect.empty();
    activeGroupSelect.empty();

    tokenGroupSelect.append($("<option>").val("").text(i18n.t("profile.groups.no_limit")));
    activeGroupSelect.append($("<option>").val("").text(i18n.t("profile.groups.all")));

    (profile.groups || []).forEach(function (membership) {
        const groupName = membership.group_name || membership.group_slug || i18n.t("profile.groups.fallback", {id: membership.group_id});
        const label = groupName + " (" + RbacRoles.groupLabel(membership.role) + ")";
        tokenGroupSelect.append(
            $("<option>")
                .val(String(membership.group_id))
                .text(label)
        );
        activeGroupSelect.append(
            $("<option>")
                .val(String(membership.group_id))
                .text(label)
        );
    });

    if (profile.active_group_id) {
        activeGroupSelect.val(String(profile.active_group_id));
    }
}

function getProfileTokenScopeValues() {
    const element = document.getElementById("profile-token-scopes");

    if (!element) {
        return [];
    }

    const value = element.tomselect
        ? element.tomselect.getValue()
        : $(element).val();

    if (Array.isArray(value)) {
        return value;
    }

    return value ? [value] : [];
}

function setProfileTokenScopeValues(values) {
    const element = document.getElementById("profile-token-scopes");
    const normalized = (values || []).map(String);

    if (!element) {
        return;
    }

    if (element.tomselect) {
        element.tomselect.setValue(normalized, true);
        return;
    }

    $(element).val(normalized);
}

function renderProfileTokenScopes(profile) {
    const element = document.getElementById("profile-token-scopes");

    if (!element) {
        return;
    }

    const selected = getProfileTokenScopeValues();
    let scopes = asArray(profile.available_token_scopes);

    if (!scopes.length) {
        scopes = $(element).find("option").map(function () {
            return String($(this).val());
        }).get();

        if (!profile.is_admin) {
            scopes = scopes.filter(function (scope) { return scope !== "*"; });
        }
    }

    if (element.tomselect) {
        element.tomselect.destroy();
    }

    const select = $(element);
    select.empty();

    scopes.forEach(function (scope) {
        select.append($("<option>").val(scope).text(scope));
    });

    const allowed = new Set(scopes);
    let nextSelected = selected.filter(function (scope) {
        return allowed.has(scope);
    });

    if (!nextSelected.length && allowed.has("alerts:read")) {
        nextSelected = ["alerts:read"];
    }

    select.val(nextSelected);

    if (typeof window.TomSelect !== "undefined") {
        new TomSelect(element, {
            create: false,
            persist: false,
            closeAfterSelect: false,
            maxOptions: 200,
            plugins: ["remove_button"],
            searchField: ["text", "value"]
        });
        setProfileTokenScopeValues(nextSelected);
    }
}

// Both controls write the same account field. Keep only the latest pending
// choice and never start a full form save while the shortcut is in flight.
let savingAccountTheme = false;
let profileSaving = false;
let savedAccountTheme = AppTheme.getPreference();

function syncAccountTheme(theme) {
    savedAccountTheme = theme || "system";
    $("#account-theme, #profile-theme").val(savedAccountTheme);
    if (currentUser) currentUser.theme = savedAccountTheme;
    if (currentProfileData) currentProfileData.theme = savedAccountTheme;
    AppTheme.apply(savedAccountTheme);
}

function saveAccountTheme() {
    if (savingAccountTheme || profileSaving) return;
    const requested = $("#account-theme").val();
    if (requested === savedAccountTheme) {
        $("#profile-theme").val(savedAccountTheme);
        return;
    }
    savingAccountTheme = true;
    $("#save-profile, #save-profile-top").prop("disabled", true);

    function finish(profile, error) {
        savingAccountTheme = false;
        const latest = $("#account-theme").val();
        if (profile) savedAccountTheme = profile.theme;
        if (error) showApiError(error);
        if (latest !== requested && latest !== savedAccountTheme) {
            saveAccountTheme();
            return;
        }
        $("#save-profile, #save-profile-top").prop("disabled", false);
        syncAccountTheme(savedAccountTheme);
    }

    apiPut("/api/profile", {theme: requested},
        profile => finish(profile, null), xhr => finish(null, xhr));
}

$(document).on("change", "#account-theme", saveAccountTheme);
$(document).on("change", "#profile-interface-style", function () {
    $(this).data("missingOverride", false);
});

function loadProfile() {
    /*
     * Load current user profile and render all profile sections.
     */
    apiGet("/api/profile", function (profile) {
        currentProfileData = profile;
        $("#profile-username").val(profile.username || "");
        $("#profile-display-name").val(profile.display_name || "");
        $("#profile-email").val(profile.email || "");
        $("#profile-phone").val(profile.phone || "");
        $("#profile-timezone").val(profile.timezone || "");
        $("#profile-language").val(profile.locale || i18n.locale || "en");
        $("#profile-theme").val(savedAccountTheme);
        $("#profile-interface-density").val(profile.interface_density || "normal");
        const styles = $("#profile-interface-style");
        styles.val(profile.interface_style_override || "");
        // An unavailable personal style can be reinstalled. Preserve its ID on unrelated saves.
        styles.data("missingOverride", styles.val() === null);
        if (styles.val() === null) styles.val("");
        $("#profile-color").val(UserAppearance.color(profile));
        $("#profile-telegram").val(profile.telegram_user_id || "");
        $("#profile-max").val(profile.max_user_id || "");
        $("#profile-max-status").text(profile.max_user_id ? i18n.t(
            profile.max_user_verified ? "profile.max.verified" : "profile.max.unverified"
        ) : "");
        $("#profile-slack").val(profile.slack_user_id || "");
        $("#profile-mattermost").val(profile.mattermost_user_id || "");
        $(".profile-shift-messenger").each(function () { this.checked = (profile.shift_messengers || []).includes(this.value); });
        $("#profile-shift-reminder").val(String(profile.shift_reminder_minutes || 0));
        $("#profile-notify-shift-start-email").prop(
            "checked",
            profile.notify_oncall_shift_start_email !== false
        );

        $("#profile-notify-shift-end-email").prop(
            "checked",
            profile.notify_oncall_shift_end_email !== false
        );

        if (window.AppTimezones) {
            AppTimezones.initOptionalSelect("#profile-timezone", profile.timezone);
            AppTimezones.setOptionalSelectValue("#profile-timezone", profile.timezone);
        }

        renderProfileTokenScopes(profile);
        renderProfileCaldav(profile);
        renderProfileHeader(profile);
        fillProfileGroupSelects(profile);
    });
}

function saveProfile() {
    if (profileSaving || savingAccountTheme) return;
    const previousLocale = i18n.locale;
    profileSaving = true;
    $("#save-profile, #save-profile-top, #account-theme").prop("disabled", true);
    function finishSave() {
        profileSaving = false;
        $("#save-profile, #save-profile-top, #account-theme").prop("disabled", false);
    }

    setProfileStatus("#profile-save-status", i18n.t("profile.status.saving"), false);
    apiPut(
        "/api/profile",
        {
            display_name: $("#profile-display-name").val() || null,
            email: $("#profile-email").val() || null,
            phone: $("#profile-phone").val() || null,
            timezone: window.AppTimezones
                ? AppTimezones.getOptionalSelectValue("#profile-timezone")
                : ($("#profile-timezone").val() || null),
            locale: $("#profile-language").val() || previousLocale,
            theme: $("#profile-theme").val() || "system",
            interface_density: $("#profile-interface-density").val(),
            interface_style: $("#profile-interface-style").data("missingOverride")
                ? undefined : ($("#profile-interface-style").val() || null),
            color: $("#profile-color").val(),
            telegram_user_id: $("#profile-telegram").val() || null,
            slack_user_id: $("#profile-slack").val() || null,
            mattermost_user_id: $("#profile-mattermost").val() || null
        },
        function (profile) {
            finishSave();
            currentProfileData = profile;
            setProfileStatus("#profile-save-status", i18n.t("profile.status.saved"), false);
            currentUser = profile;
            updateAuthUi();
            UserAppearance.refresh(profile);
            renderProfileHeader(profile);

            syncAccountTheme(profile.theme);
            document.documentElement.dataset.interfaceDensity = profile.interface_density || "normal";

            if (profile.locale && profile.locale !== previousLocale) {
                i18n.setLocale(profile.locale);
                return;
            }

            if (profile.interface_style !== document.documentElement.dataset.interfaceStyle) {
                window.location.reload();
            }
        },
        function (xhr) {
            finishSave();
            $("#profile-theme").val(savedAccountTheme);
            $("#profile-interface-density").val(document.documentElement.dataset.interfaceDensity);
            setProfileStatus("#profile-save-status", getApiErrorMessage(xhr), true);
            showApiError(xhr);
        }
    );
}

function saveProfileShiftNotificationPreferences() {
    /*
     * Save shift notification preferences immediately when a switch changes.
     */
    if (shiftPreferencesSaving) {
        shiftPreferencesChanged = true;
        return;
    }
    shiftPreferencesSaving = true;
    function finish() {
        shiftPreferencesSaving = false;
        if (shiftPreferencesChanged) {
            shiftPreferencesChanged = false;
            saveProfileShiftNotificationPreferences();
        }
    }
    setProfileInlineStatus("#profile-shift-notification-status", i18n.t("profile.status.saving"), false);

    apiPut(
        "/api/profile",
        {
            shift_messengers: $(".profile-shift-messenger:checked").map(function () { return this.value; }).get(),
            shift_reminder_minutes: Number($("#profile-shift-reminder").val() || 0),
            notify_oncall_shift_start_email: $("#profile-notify-shift-start-email").is(":checked"),
            notify_oncall_shift_end_email: $("#profile-notify-shift-end-email").is(":checked")
        },
        function (profile) {
            currentProfileData = profile;
            setProfileInlineStatus("#profile-shift-notification-status", i18n.t("profile.status.saved"), false);
            renderProfileHeader(profile);
            finish();
        },
        function (xhr) {
            setProfileInlineStatus(
                "#profile-shift-notification-status",
                getApiErrorMessage(xhr, i18n.t("profile.status.save_notifications_failed")),
                true
            );
            finish();
        }
    );
}

function loadProfileTokens() {
    /*
     * Load current user's personal API tokens.
     */
    apiGet("/api/profile/tokens", function (tokens) {
        renderProfileTokens(asArray(tokens));
    });
}

function renderProfileTokens(tokens) {
    /*
     * Render token metadata table.
     */
    const tbody = $("#profile-tokens-table");
    tbody.empty();

    if (!tokens.length) {
        tbody.append(
            $("<tr>").append(
                $("<td>")
                    .attr("colspan", "9")
                    .addClass("empty-table-cell")
                    .text(i18n.t("profile.tokens.none"))
            )
        );
        return;
    }

    tokens.forEach(function (token) {
        tbody.append(renderProfileTokenRow(token));
    });
}

function renderProfileTokenRow(token) {
    /*
     * Render one token metadata row.
     */
    const row = $("<tr>").toggleClass("row-disabled", !token.active || token.expired);

    row.append($("<td>").text(token.name || "-"));
    row.append($("<td>").text(token.token_prefix || "-"));
    row.append($("<td>").text(token.group_name || token.group_slug || i18n.t("profile.groups.no_limit")));
    row.append($("<td>").text((token.scopes || []).join(", ") || "-"));
    row.append($("<td>").text(formatDateTime24(token.created_at, { seconds: false })));
    row.append($("<td>").text(token.expires_at ? formatDateTime24(token.expires_at, { seconds: false }) : i18n.t("profile.tokens.never")));
    row.append($("<td>").text(token.last_used_at ? formatDateTime24(token.last_used_at, { seconds: false }) : i18n.t("profile.tokens.never")));
    row.append(
        $("<td>").append(
            $("<span>")
                .addClass("badge")
                .addClass(token.active && !token.expired ? "badge-success" : "badge-muted")
                .text(token.expired ? i18n.t("profile.tokens.expired") : (token.active ? i18n.t("profile.tokens.active") : i18n.t("profile.tokens.revoked")))
        )
    );

    const actions = $("<div>").addClass("table-actions");
    if (token.active && !token.expired) {
        actions.append(
            $("<button>")
                .attr("type", "button")
                .addClass("btn btn-danger btn-small")
                .text(i18n.t("profile.tokens.revoke"))
                .on("click", function () {
                    revokeProfileToken(token);
                })
        );
    }
    row.append($("<td>").addClass("actions-cell").append(actions));
    return row;
}

function revokeProfileToken(token) {
    /*
     * Revoke a personal API token.
     */
    showAppConfirm({
        title: i18n.t("profile.tokens.revoke_title"),
        message: i18n.t("profile.tokens.revoke_message", {name: token.name || token.id}),
        confirmText: i18n.t("profile.tokens.revoke"),
        confirmClass: "btn-danger",
    }).done(function () {
        apiDelete("/api/profile/tokens/" + token.id, function () {
            loadProfileTokens();
        });
    });
}

function resetProfileTokenModal() {
    /*
     * Reset token generation modal output.
     */
    lastGeneratedProfileToken = "";
    $("#profile-token-result").text(i18n.t("profile.tokens.none_generated"));
    $("#copy-profile-token").addClass("is-hidden");
    setProfileInlineStatus("#profile-token-status", "", false);
}

function createProfileToken() {
    /*
     * Generate a personal API token.
     */
    const groupId = $("#profile-token-group").val();
    const days = Number($("#profile-token-days").val() || 0);
    const name = $("#profile-token-name").val().trim() || "personal-api-token";
    const scopes = getProfileTokenScopeValues();

    if (days < 0) {
        setProfileInlineStatus("#profile-token-status", i18n.t("profile.tokens.days_negative"), true);
        return;
    }

    apiPost(
        "/api/profile/tokens",
        {
            name: name,
            group_id: groupId ? Number(groupId) : null,
            scopes: scopes.length ? scopes : ["alerts:read"],
            days: days,
        },
        function (data) {
            lastGeneratedProfileToken = data.token || "";
            $("#profile-token-result").text(lastGeneratedProfileToken || JSON.stringify(data, null, 2));
            $("#copy-profile-token").toggleClass("is-hidden", !lastGeneratedProfileToken);
            setProfileInlineStatus("#profile-token-status", i18n.t("profile.tokens.generated_status"), false);
            loadProfileTokens();
        }
    );
}

function copyProfileToken() {
    /*
     * Copy the last generated token to clipboard.
     */
    if (!lastGeneratedProfileToken) {
        return;
    }

    navigator.clipboard.writeText(lastGeneratedProfileToken).then(function () {
        setProfileInlineStatus("#profile-token-status", i18n.t("profile.tokens.copied"), false);
    });
}

function changeProfilePassword() {
    /*
     * Change current user password from modal.
     */
    const oldPassword = $("#profile-old-password").val();
    const newPassword = $("#profile-new-password").val();

    if (!oldPassword || !newPassword) {
        setProfileInlineStatus(
            "#profile-password-modal-status",
            i18n.t("profile.password.required"),
            true
        );
        return;
    }

    apiPost(
        "/api/profile/change-password",
        {
            old_password: oldPassword,
            new_password: newPassword,
        },
        function () {
            $("#profile-old-password").val("");
            $("#profile-new-password").val("");
            setProfileInlineStatus("#profile-password-modal-status", i18n.t("profile.password.changed"), false);
            setProfileInlineStatus("#profile-password-status", i18n.t("profile.password.changed"), false);
            closeAppModal("#profile-password-modal");
        }
    );
}

function saveActiveGroup() {
    /*
     * Set the active group from the profile page.
     */
    const groupId = $("#profile-active-group").val();
    setProfileStatus("#profile-active-group-status", i18n.t("profile.access.updating"), false);

    apiPost(
        "/api/profile/active-group",
        {
            group_id: groupId ? Number(groupId) : null,
        },
        function (user) {
            invalidateAlertsAccess();
            currentUser = user;
            if (user.interface_style !== document.documentElement.dataset.interfaceStyle) {
                window.location.reload();
                return;
            }
            updateAuthUi();
            renderProfileHeader(user);
            fillTeamSelect("#global-team-filter", true, function () {
                navigate(window.location.pathname, false);
            });
            setProfileStatus("#profile-active-group-status", i18n.t("profile.access.updated"), false);
        }
    );
}

$(document).on("click", "#open-profile-token-modal", function () {
    resetProfileTokenModal();
    setProfileTokenScopeValues(["alerts:read"]);
    openAppModal("#profile-token-modal");
});
$(document).on("click", "#close-profile-token-modal, #close-profile-token-modal-footer", function () {
    closeAppModal("#profile-token-modal");
});
$(document).on("click", "#open-profile-password-modal", function () {
    setProfileInlineStatus("#profile-password-modal-status", "", false);
    $("#profile-old-password").val("");
    $("#profile-new-password").val("");
    openAppModal("#profile-password-modal");
});
$(document).on("click", "#close-profile-password-modal, #close-profile-password-modal-footer", function () {
    closeAppModal("#profile-password-modal");
});
$(document).on("click", "#profile-token-modal, #profile-password-modal", function (event) {
    if (event.target === this || $(event.target).hasClass("app-modal")) {
        closeAppModal("#" + $(this).attr("id"));
    }
});
$(document).on("keydown", function (event) {
    if (event.key !== "Escape") {
        return;
    }
    if ($("#profile-token-modal").hasClass("is-open")) {
        closeAppModal("#profile-token-modal");
    }
    if ($("#profile-password-modal").hasClass("is-open")) {
        closeAppModal("#profile-password-modal");
    }
});

$(document).on("click", "#create-profile-token", createProfileToken);
$(document).on("click", "#profile-max-link", function () {
    apiPost("/api/profile/max-link", {}, function (data) {
        $("#profile-max-command").text(data.command);
    });
});
$(document).on("click", "#profile-max-unlink", function () {
    apiDelete("/api/profile/max-link", function () {
        $("#profile-max").val("");
        $("#profile-max-command, #profile-max-status").text("");
    });
});
$(document).on("click", "#copy-profile-token", copyProfileToken);
$(document).on("click", "#change-profile-password", changeProfilePassword);
$(document).on("click", "#save-profile", saveProfile);
$(document).on("click", "#save-profile-top", saveProfile);
$(document).on("click", "#save-active-group", saveActiveGroup);
$(document).on(
    "change",
    "#profile-notify-shift-start-email, #profile-notify-shift-end-email, .profile-shift-messenger, #profile-shift-reminder",
    saveProfileShiftNotificationPreferences
);

loadProfileTokens();
function profileOncallDisplayName(name, slug, fallback) {
    return name || slug || fallback || "-";
}


function renderProfileOncallSlot(slot) {
    const item = $("<div>").addClass("profile-oncall-slot");

    const sourceTimezone = slot.timezone || "UTC";
    const displayTimezone = window.AppTimezones
        ? AppTimezones.getDisplayTimezone(currentUser)
        : sourceTimezone;

    const title = $("<div>")
        .addClass("profile-oncall-slot-title")
        .text(profileOncallDisplayName(
            slot.team_name,
            slot.team_slug,
            i18n.t("profile.oncall.team")
        ));

    const meta = [
        slot.rotation_name || i18n.t("profile.oncall.rotation", {id: slot.rotation_id}),
        slot.layer_name || (
            slot.type === "override"
                ? i18n.t("profile.oncall.override")
                : i18n.t("profile.oncall.layer")
        ),
        i18n.t("profile.oncall.shown_in", {timezone: displayTimezone}),
        sourceTimezone !== displayTimezone
            ? i18n.t("profile.oncall.source", {timezone: sourceTimezone})
            : null,
    ].filter(Boolean).join(" · ");

    item.append(title);

    item.append(
        $("<div>")
            .addClass("profile-oncall-slot-meta")
            .text(meta)
    );

    item.append(
        $("<div>")
            .addClass("profile-oncall-slot-time")
            .text(
                formatShortDateTimeMinutesInTimezone(
                    slot.start,
                    displayTimezone
                ) +
                " → " +
                formatShortDateTimeMinutesInTimezone(
                    slot.end,
                    displayTimezone
                )
            )
    );

    if (slot.type === "override" && slot.reason) {
        item.append(
            $("<div>")
                .addClass("profile-oncall-slot-reason")
                .text(slot.reason)
        );
    }

    return item;
}

function renderProfileOncallStatus(data) {
    const current = asArray(data.current);
    const next = asArray(data.next);

    const status = $("#profile-oncall-status");
    const currentList = $("#profile-oncall-current");
    const nextList = $("#profile-oncall-next");

    currentList.empty();
    nextList.empty();

    if (data.is_oncall) {
        status
            .removeClass("profile-oncall-status-idle")
            .addClass("profile-oncall-status-active")
            .text(i18n.t("profile.oncall.now"));

        current.forEach(function (slot) {
            currentList.append(renderProfileOncallSlot(slot));
        });
    } else {
        status
            .removeClass("profile-oncall-status-active")
            .addClass("profile-oncall-status-idle")
            .text(i18n.t("profile.oncall.not_now"));
    }

    if (!next.length) {
        nextList.append(
            $("<div>")
                .addClass("profile-oncall-empty")
                .text(i18n.t("profile.oncall.no_upcoming", {days: data.lookahead_days || 30}))
        );
        return;
    }

    next.forEach(function (slot) {
        nextList.append(renderProfileOncallSlot(slot));
    });
}

function loadProfileOncallStatus() {
    $("#profile-oncall-status").text(i18n.t("profile.oncall.loading"));

    apiGet("/api/profile/oncall?days=30", function (data) {
        renderProfileOncallStatus(data || {});
    });
}
$(document).on("click", "#refresh-profile-oncall", loadProfileOncallStatus);

loadProfileOncallStatus();
function switchProfileTab(tabName) {
    const normalized = tabName || "details";

    $("[data-profile-tab]")
        .removeClass("is-active")
        .filter("[data-profile-tab='" + normalized + "']")
        .addClass("is-active");

    $(".profile-tab-panel").hide();
    $("#profile-tab-" + normalized).show();

    if (normalized === "oncall") {
        loadOncallStatusPanel("#profile-oncall-panel", {
            days: 30,
            endpoint: "/api/profile/oncall"
        });
    }
}

$(document).on("click", "[data-profile-tab]", function () {
    switchProfileTab($(this).data("profile-tab"));
});

switchProfileTab("details");
function getProfileCaldavUrl() {
    return window.location.origin + "/caldav/";
}

function renderProfileCaldav(profile) {
    const username = profile.email || profile.username || "";

    $("#profile-caldav-url").val(getProfileCaldavUrl());
    $("#profile-caldav-username").val(username);
}

function copyProfileField(selector, statusSelector, successMessage) {
    const value = $(selector).val() || "";

    if (!value) {
        setProfileInlineStatus(statusSelector, i18n.t("profile.copy.nothing"), true);
        return;
    }

    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(value).then(function () {
            setProfileInlineStatus(statusSelector, successMessage, false);
        });
        return;
    }

    const field = $(selector);
    field.trigger("select");
    document.execCommand("copy");
    setProfileInlineStatus(statusSelector, successMessage, false);
}

function openCreateCaldavTokenModal() {
    resetProfileTokenModal();

    $("#profile-token-name").val("caldav-calendar");
    $("#profile-token-days").val("");
    $("#profile-token-group").val("");

    setProfileTokenScopeValues(["calendar:read"]);

    if (getProfileTokenScopeValues().indexOf("calendar:read") === -1) {
        setProfileInlineStatus(
            "#profile-caldav-status",
            i18n.t("profile.caldav.scope_missing"),
            true
        );
        return;
    }

    setProfileInlineStatus(
        "#profile-token-status",
        i18n.t("profile.caldav.token_info"),
        false
    );

    openAppModal("#profile-token-modal");
}
$(document).on("click", "#copy-profile-caldav-url", function () {
    copyProfileField(
        "#profile-caldav-url",
        "#profile-caldav-status",
        i18n.t("profile.caldav.url_copied")
    );
});

$(document).on("click", "#copy-profile-caldav-username", function () {
    copyProfileField(
        "#profile-caldav-username",
        "#profile-caldav-status",
        i18n.t("profile.caldav.username_copied")
    );
});

$(document).on("click", "#create-profile-caldav-token", openCreateCaldavTokenModal);
