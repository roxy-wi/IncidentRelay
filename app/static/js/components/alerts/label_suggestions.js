/* Completion edits only the token at the caret. The server validates the expression. */
function alertLabelCompletion(text, caret) {
    if (Array.from(text).length > 300) return null;
    const before = text.slice(0, caret);
    const after = text.slice(caret);
    const keyPattern = /^[\p{L}\p{N}_][\p{L}\p{N}_./:-]*/u;
    const bare = /^[^\s()"\\]+/u;
    const quoted = /^"(?:[^"\\]|\\.)*"/u;
    let pos = 0;
    function consume(pattern) {
        const token = before.slice(pos).match(pattern)?.[0] || "";
        pos += token.length;
        return token;
    }
    function space() { consume(/^\s+/u); }

    while (true) {
        space();
        while (consume(/^\(/)) space();
        const start = pos;
        const key = consume(keyPattern);
        if (pos === caret) {
            const tail = after.match(/^[\p{L}\p{N}_./:-]*\s*=?/u)[0];
            const length = tail.endsWith("=") ? tail.length : tail.trimEnd().length;
            return {kind: "key", prefix: key, start, end: caret + length};
        }
        if (!key) return null;
        space();
        if (!consume(/^=/)) return null;
        space();
        const valueStart = pos;
        if (before[pos] === '"') {
            if (!consume(quoted)) {
                let prefix;
                try {
                    prefix = JSON.parse(before.slice(valueStart) + '"');
                } catch (error) {
                    if (error instanceof SyntaxError) return null;
                    throw error;
                }
                const length = text.slice(valueStart).match(quoted)?.[0].length;
                return {kind: "value", key, prefix, start: valueStart, end: length ? valueStart + length : caret};
            }
        } else {
            const prefix = consume(bare);
            if (pos === caret) {
                const remaining = after.match(bare)?.[0] || after.match(quoted)?.[0] || "";
                return {kind: "value", key, prefix, start: valueStart, end: caret + remaining.length};
            }
            if (!prefix) return null;
        }
        space();
        while (consume(/^\)/)) space();
        if (pos === caret && /^\s+(AND|OR)\b/i.test(after)) return null;
        const opStart = pos;
        const op = consume(/^[a-z]+/i).toUpperCase();
        if (pos === caret) {
            return {kind: "operator", prefix: op, start: opStart, end: caret + (after.match(/^[a-z]+/i)?.[0].length || 0)};
        }
        if (!["AND", "OR"].includes(op) || !/[\s(]/u.test(before[pos])) return null;
    }
}

function createAlertLabelSuggestions(input) {
    const panel = document.getElementById("alerts-suggestions");
    const list = document.getElementById("alerts-suggestion-list");
    const title = document.getElementById("alerts-suggestion-title");
    const status = document.getElementById("alerts-suggestion-status");
    let timer;
    let current = null;
    let selected = -1;

    function params() {
        const query = new URLSearchParams();
        if (selectedTeamId()) query.set("team_id", selectedTeamId());
        appendTableFilterParams(query, "service_id", getTableFilterValues("#alerts-service-filter"));
        return query;
    }

    function scope() {
        return AlertFilterState.scope() + "|" + params().toString();
    }

    function close() {
        clearTimeout(timer);
        const pending = current?.xhr;
        current = null;
        pending?.abort();
        selected = -1;
        panel.hidden = true;
        list.replaceChildren();
        title.textContent = "";
        status.textContent = "";
        input.removeAttribute("aria-activedescendant");
        if (input.hasAttribute("role")) input.setAttribute("aria-expanded", "false");
    }

    function enabled() {
        return labelModeEnabled() && AlertFilterState.isActive("alerts") && document.activeElement === input;
    }

    function matches(request) {
        return request && request === current && enabled() && request.scope === scope()
            && request.text === input.value && request.caret === input.selectionStart
            && input.selectionStart === input.selectionEnd;
    }

    function highlight(index) {
        list.children[selected]?.setAttribute("aria-selected", "false");
        selected = index;
        const option = list.children[index];
        input.setAttribute("aria-activedescendant", option.id);
        option.setAttribute("aria-selected", "true");
        option.scrollIntoView({block: "nearest", inline: "nearest"});
    }

    function render(request, items) {
        if (!matches(request)) return;
        const {token, text, caret} = request;
        if (token.kind === "value" && token.prefix && text[token.start] !== '"' && caret === text.length
                && items.length === 1 && items[0] === token.prefix) {
            request.token = {kind: "operator", prefix: "", start: caret, end: caret};
        }
        const {kind, prefix, key, start, end} = request.token;
        const options = [];
        function add(label, replacement) {
            const next = request.text.slice(0, start) + replacement + request.text.slice(end);
            if (Array.from(next.trim()).length <= 300) options.push({label, replacement});
        }
        if (kind === "operator") {
            for (const op of ["AND", "OR"]) {
                if (!op.startsWith(prefix)) continue;
                const left = start && !/\s/u.test(request.text[start - 1]) ? " " : "";
                const right = /^\s/u.test(request.text.slice(end)) ? "" : " ";
                add(op, left + op + right);
            }
        } else {
            for (const value of items) {
                if (typeof value !== "string" || !value.startsWith(prefix)) continue;
                const label = kind === "key" ? value : alertLabelLiteral(value);
                add(label, kind === "key" ? value + "=" : label);
            }
        }
        if (!options.length) return close();
        const previous = request.options;
        if (previous && previous.length === options.length
                && previous.every((item, index) => item.label === options[index].label)) return;
        const active = previous?.[selected]?.label;
        selected = -1;
        input.removeAttribute("aria-activedescendant");
        request.options = options;
        title.textContent = kind === "operator" ? i18n.t("alerts.search.operators")
            : kind === "key" ? i18n.t("alerts.search.keys") : i18n.t("alerts.search.values", {key});
        list.replaceChildren(...options.map(({label}, index) => {
            const option = document.createElement("span");
            option.id = "alerts-suggestion-" + index;
            option.setAttribute("role", "option");
            option.setAttribute("aria-selected", "false");
            option.textContent = label;
            return option;
        }));
        panel.hidden = false;
        input.setAttribute("aria-expanded", "true");
        status.textContent = title.textContent + " · " + options.length;
        const restored = options.findIndex(item => item.label === active);
        if (restored >= 0) highlight(restored);
        else if (!previous && request.arrow) highlight(request.arrow === "ArrowUp" ? options.length - 1 : 0);
    }

    function update() {
        close();
        if (!enabled() || input.selectionStart !== input.selectionEnd || input.hasAttribute("aria-invalid")) return;
        const text = input.value;
        const caret = input.selectionStart;
        const token = alertLabelCompletion(text, caret);
        if (!token) return;
        const request = {text, caret, token, scope: scope()};
        current = request;
        if (token.kind === "operator") return render(request, []);
        timer = setTimeout(() => fetchOptions(request), 250);
    }

    function fetchOptions(request) {
        const {token} = request;
        if (!matches(request)) return;
        const query = params();
        if (token.key) query.set("key", token.key);
        if (token.prefix) query.set("prefix", token.prefix);
        request.xhr = apiGet("/api/alert-groups/label-suggestions?" + query, response => {
            if (matches(request)) render(request, Array.isArray(response?.items) ? response.items : []);
        }, xhr => {
            if (!matches(request)) return;
            if (xhr.status === 401 || xhr.status === 403) {
                close();
                invalidateAlertsAccess();
                return;
            }
            close();
            current = {text: request.text, caret: request.caret, scope: request.scope, token};
            title.textContent = status.textContent = i18n.t("alerts.search.retry");
            panel.hidden = false;
        });
    }

    function accept(index) {
        if (!matches(current) || !current.options?.[index]) return close();
        const {token, options, text} = current;
        let replacement = options[index].replacement;
        if (token.kind === "value" && token.end === text.length) replacement += " ";
        input.setRangeText(replacement, token.start, token.end, "end");
        input.dispatchEvent(new Event("input", {bubbles: true}));
    }

    function keydown(event) {
        if (event.key === "Escape" && current) {
            close();
            return true;
        }
        if (event.key === "Enter" && selected !== -1) {
            accept(selected);
            return true;
        }
        if (!["ArrowDown", "ArrowUp"].includes(event.key)) return false;
        if (!matches(current) || (!panel.hidden && !current.options)) update();
        const count = list.children.length;
        if (!count) {
            if (!current) return false;
            current.arrow = event.key;
            return true;
        }
        const index = event.key === "ArrowDown" ? selected + 1 : selected < 0 ? count - 1 : selected - 1;
        highlight((index + count) % count);
        return true;
    }

    list.addEventListener("mousedown", event => event.preventDefault());
    list.addEventListener("click", event => {
        const option = event.target.closest('[role="option"]');
        if (option) accept(Array.from(list.children).indexOf(option));
    });
    input.addEventListener("blur", close);
    input.addEventListener("focus", update);
    input.addEventListener("click", update);
    input.addEventListener("compositionend", update);
    input.addEventListener("keyup", event => {
        if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key) && !event.isComposing) update();
    });
    function checkScope() {
        if (!current) return;
        if (!matches(current)) return close();
        // Access to a team can change while the global team filter stays the same.
        if (current.options && current.token.kind !== "operator" && current.xhr?.readyState === 4) {
            fetchOptions(current);
        }
    }
    return {close, update, keydown, checkScope};
}
