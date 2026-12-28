/* Interaction state for the Alerts inbox. The caller owns the latest server order. */
function createAlertInboxOrder(table, applyLatest, selectionKey) {
    const notes = document.querySelectorAll(".inbox-order-note");
    let pending = false;
    let pointer = null;
    let releaseTimer;
    let scrollTimer;
    let restoredScrollY;
    let keyboardTarget = null;
    let spacePress = null;
    let settleTimer;

    function busy() {
        return Boolean(pointer?.target || spacePress?.target || scrollTimer || keyboardTarget?.isConnected
            || table.querySelector('.alert-row-toggle[aria-expanded="true"]')
            || document.querySelector('#alerts-toggle-actions[aria-expanded="true"], ' +
                '.open-p1-preview[open], #alert-details-modal.is-open'));
    }

    function showPending(value) {
        pending = value;
        for (const note of notes) note.hidden = !value;
    }

    function settle() {
        if (!pending || settleTimer) return;
        // Let the click handler open its drawer or expand the row first.
        settleTimer = setTimeout(() => {
            settleTimer = null;
            if (!pending || busy()) return;
            showPending(false);
            applyLatest();
        }, 0);
    }

    function release() {
        clearTimeout(releaseTimer);
        pointer = null;
        settle();
    }

    function targetOf(node) {
        return node.closest("a, button, input") || node.closest(".alerts-row");
    }

    function capture(node) {
        const target = targetOf(node);
        if (!target || !(table.contains(target) || target.closest("#alerts-select-page, #alerts-bulk-actions"))) {
            return null;
        }
        return {target, selection: selectionKey(target)};
    }

    function validate(press, event) {
        const target = press.target;
        if (target?.isConnected && target === targetOf(event.target)
            && press.selection === selectionKey(target)) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        if (target && press.selection !== null) {
            document.getElementById("alerts-bulk-results").textContent = i18n.t("alerts.bulk.ineligible");
        }
    }

    // Keep the pressed control in place even when a label above it wraps.
    // On release keep the first visible surviving row at its reading offset.
    function anchor() {
        let node = pointer?.target || keyboardTarget;
        if (!node && window.scrollY) {
            node = Array.from(table.querySelectorAll(".alerts-row")).find(row => {
                const rect = row.getBoundingClientRect();
                return rect.bottom > 0 && rect.top < window.innerHeight;
            });
        }
        if (!node) return null;
        const top = node.getBoundingClientRect().top;
        return function restore() {
            if (!node.isConnected) return;
            const delta = node.getBoundingClientRect().top - top;
            if (Math.abs(delta) < 1) return;
            window.scrollBy({top: delta, behavior: "instant"});
            restoredScrollY = window.scrollY;
        };
    }

    document.addEventListener("pointerdown", event => {
        if (!event.isPrimary) return;
        release();
        keyboardTarget = null;
        pointer = capture(event.target);
        if (pointer) pointer.id = event.pointerId;
    }, true);

    document.addEventListener("pointerup", event => {
        if (pointer?.id !== event.pointerId) return;
        // A compatibility click can follow touchend later. Also release a drag
        // or a long press for which the browser does not generate a click.
        releaseTimer = setTimeout(release, event.pointerType === "touch" ? 500 : 100);
    }, true);
    document.addEventListener("pointercancel", event => {
        if (event.pointerId === pointer?.id) release();
    }, true);
    document.addEventListener("click", event => {
        if (pointer && event.detail) {
            // A removed row, replaced control or changed query invalidates this gesture.
            validate(pointer, event);
            release();
        }
        settle();
    }, true);

    // Buttons and checkboxes activate on Space release. Selection or
    // eligibility can change while the key is held even on the same node.
    document.addEventListener("keydown", event => {
        if (event.key === " " && !event.repeat) spacePress = capture(event.target);
    }, true);
    document.addEventListener("keyup", event => {
        if (event.key !== " " || !spacePress) return;
        validate(spacePress, event);
        spacePress = null;
        settle();
    }, true);

    table.addEventListener("focusin", event => {
        if (!pointer && event.target.matches(":focus-visible")) keyboardTarget = event.target;
    });
    table.addEventListener("focusout", () => {
        keyboardTarget = null;
        settle();
    });
    table.addEventListener("keydown", event => {
        if (event.key !== "Escape") {
            keyboardTarget = event.target;
            return;
        }
        const toggle = event.target.closest(".alerts-row")?.querySelector('.alert-row-toggle[aria-expanded="true"]');
        if (toggle) {
            toggle.click();
            toggle.focus({preventScroll: true});
        }
        keyboardTarget = null;
        settle();
    });

    window.addEventListener("scroll", () => {
        // Restoring our own anchor must not start another interaction.
        if (window.scrollY === restoredScrollY) {
            restoredScrollY = undefined;
            return;
        }
        restoredScrollY = undefined;
        if (!table.getClientRects().length) return;
        clearTimeout(scrollTimer);
        scrollTimer = setTimeout(() => {
            scrollTimer = null;
            settle();
        }, 700);
    }, {passive: true});

    function cancel() {
        spacePress = null;
        clearTimeout(scrollTimer);
        scrollTimer = null;
        keyboardTarget = null;
        release();
    }
    window.addEventListener("blur", cancel);
    document.addEventListener("toggle", event => {
        if (event.target.matches(".open-p1-preview") && !event.target.open) settle();
    }, true);

    function reset() {
        // Keep a cancelled press until its matching release so that it cannot
        // activate a replacement row in the new query.
        if (pointer) pointer.target = null;
        if (spacePress) spacePress.target = null;
        clearTimeout(scrollTimer);
        scrollTimer = null;
        keyboardTarget = null;
        showPending(false);
    }

    function endKeyboardInteraction() {
        keyboardTarget = null;
        settle();
    }

    return {busy, showPending, settle, reset, endKeyboardInteraction, anchor};
}
