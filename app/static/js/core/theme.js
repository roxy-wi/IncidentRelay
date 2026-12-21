(function (window, document) {
    "use strict";

    const root = document.documentElement;
    const supportedThemes = ["system", "light", "dark"];
    const mediaQuery = window.matchMedia
        ? window.matchMedia("(prefers-color-scheme: dark)")
        : null;
    let preference = normalizeTheme(root.dataset.theme || window.__INCIDENTRELAY_UI__?.theme) || "system";

    function normalizeTheme(value) {
        const normalized = String(value || "").trim().toLowerCase();
        return supportedThemes.indexOf(normalized) >= 0 ? normalized : null;
    }

    function resolveColorScheme(value) {
        const normalized = normalizeTheme(value) || "system";

        if (normalized === "dark") {
            return "dark";
        }

        if (normalized === "light") {
            return "light";
        }

        return mediaQuery && mediaQuery.matches ? "dark" : "light";
    }

    function themeToken(name, fallback) {
        const value = window.getComputedStyle(document.documentElement)
            .getPropertyValue(name)
            .trim();
        return value || fallback;
    }

    function updateThemeColor(colorScheme) {
        const element = document.querySelector('meta[name="theme-color"]');
        if (element) {
            element.setAttribute(
                "content",
                themeToken("--md-browser-theme-color", colorScheme === "dark" ? "#0f172a" : "#0b5cff")
            );
        }
    }

    function applyChartDefaults() {
        if (!window.Chart || !window.Chart.defaults) {
            return;
        }

        window.Chart.defaults.color = themeToken("--md-text-soft", "#334155");
        window.Chart.defaults.borderColor = themeToken(
            "--md-chart-grid",
            "rgba(100, 116, 139, 0.18)"
        );
    }

    function applyTheme(nextPreference) {
        preference = normalizeTheme(nextPreference) || "system";
        const colorScheme = resolveColorScheme(preference);

        root.dataset.theme = preference;
        root.dataset.colorScheme = colorScheme;
        root.style.colorScheme = colorScheme;
        updateThemeColor(colorScheme);
        applyChartDefaults();

        document.dispatchEvent(
            new CustomEvent("incidentrelay:theme-change", {
                detail: {
                    preference: preference,
                    colorScheme: colorScheme,
                },
            })
        );

        return colorScheme;
    }

    function handleSystemThemeChange() {
        if (preference === "system") {
            applyTheme(preference);
        }
    }

    if (mediaQuery) {
        if (typeof mediaQuery.addEventListener === "function") {
            mediaQuery.addEventListener("change", handleSystemThemeChange);
        } else if (typeof mediaQuery.addListener === "function") {
            mediaQuery.addListener(handleSystemThemeChange);
        }
    }

    window.AppTheme = Object.freeze({
        apply: applyTheme,
        applyChartDefaults: function () {
            applyChartDefaults();
        },
        getPreference: function () {
            return preference;
        },
        getColorScheme: function () {
            return resolveColorScheme(preference);
        },
        normalize: normalizeTheme,
        supportedThemes: supportedThemes.slice(),
    });

    applyTheme(preference);
    // Login and the static offline page can restore the look without account data.
    if (root.dataset.interfaceStyle) {
        const appearance = root.dataset.interfaceStyle + "." + preference;
        document.cookie = "incidentrelay_appearance=" + encodeURIComponent(appearance) +
            "; Path=/; Max-Age=31536000; SameSite=Lax";
    }
})(window, document);
