// ==UserScript==
// @name         gitgud · Codeforces mashups
// @namespace    https://github.com/perchuts/gitgud
// @version      1.1.0
// @description  Fill a new native mashup under a spoiler cover. You confirm creation, then it opens the virtual start page.
// @match        https://codeforces.com/mashup/new*
// @include      /^https:\/\/codeforces\.com\/gym\/\d+\/?(?:[?#].*)?$/
// @include      /^https:\/\/codeforces\.com\/gymRegistration\/\d+(?:[\/?#].*)?$/
// @run-at       document-start
// @noframes
// @grant        none
// @license      MIT
// ==/UserScript==

(() => {
    "use strict";

    const CREATOR = "/mashup/new";
    const FRAGMENT = "#gitgud=";
    const STORAGE = "gitgud.mashup.v1";
    const MAX_BYTES = 16384;
    const MAX_AGE = 60 * 60 * 1000; // Same tab only. Reopen or import after a long interruption.
    const WAIT_MS = 20000;
    const START_AGE = 2 * 60 * 1000; // Never redirect a Gym page opened long after creation.
    const START_VISITS = 2; // Codeforces can answer the first visit by only leaving manager mode.
    const FRAME = "._MashupContestEditFrame_frame";
    const creating = location.pathname === CREATOR;
    const gym = /^\/gym\/(\d+)\/?$/.exec(location.pathname);
    const registration = /^\/gymRegistration\/\d+(?:\/|$)/.test(location.pathname);
    if (location.origin !== "https://codeforces.com" || (!creating && !gym && !registration) ||
        window.top !== window) return;

    function fields(value, keys) {
        return value && typeof value === "object" && !Array.isArray(value) &&
            Object.keys(value).sort().join(",") === keys;
    }

    function positive(value) {
        return Number.isInteger(value) && value > 0 && value <= 2147483647;
    }

    function validate(m) {
        const invalid = new Error("Invalid gitgud manifest. Export it again from the CLI.");
        if (!fields(m, "durationMinutes,id,name,problems,v") || m.v !== 1 ||
            typeof m.id !== "string" || !/^[0-9a-f]{16}$/.test(m.id) || m.name !== "gitgud " + m.id ||
            !positive(m.durationMinutes) || !Array.isArray(m.problems) ||
            !m.problems.length || m.problems.length > 26) throw invalid;
        const seen = new Set();
        m.problems.forEach((p, i) => {
            if (!fields(p, "contestId,index,letter") || p.letter !== String.fromCharCode(65 + i) ||
                !positive(p.contestId) || typeof p.index !== "string" || !/^[A-Z][0-9]{0,2}$/.test(p.index) ||
                seen.has(p.contestId + p.index)) throw invalid;
            seen.add(p.contestId + p.index);
        });
        return m;
    }

    function decode(raw) {
        if (raw.length > MAX_BYTES) throw new Error();
        let text = raw.trim();
        if (!text.startsWith("{")) {
            if (!/^[A-Za-z0-9_-]+$/.test(text)) throw new Error();
            text = atob(text.replace(/-/g, "+").replace(/_/g, "/"));
        }
        return validate(JSON.parse(text));
    }

    // Stages: editing -> submitted (creation confirmed) -> starting (on the way to the start page,
    // with the Gym ID, whether manager mode was already clicked and the visits so far).
    function remember(m, stage, progress = {}) {
        sessionStorage.setItem(STORAGE, JSON.stringify({m, stage, at: Date.now(), ...progress}));
    }

    function restore() {
        try {
            const state = JSON.parse(sessionStorage.getItem(STORAGE));
            const age = state?.stage === "starting" ? START_AGE : MAX_AGE;
            if (state && Date.now() - state.at < age && ["editing", "submitted", "starting"].includes(state.stage)) {
                validate(state.m);
                return state;
            }
        } catch { /* Disabled storage or a broken entry must never authorize a click. */ }
        return null;
    }

    function forget() {
        try { sessionStorage.removeItem(STORAGE); } catch { /* storage disabled */ }
    }

    // Start at document-start, before the editor or the first Gym problem table can paint.
    // A cover outside body keeps native layout and event handlers intact.
    let cover, panel, curtain, maskedBody, cancelled = false;

    function button(label, handler) {
        const element = document.createElement("button");
        element.type = "button";
        element.textContent = label;
        element.style.cssText = "font:inherit;padding:8px 14px;margin:6px;cursor:pointer;border-radius:5px;" +
            "border:1px solid #bbc8d4;background:#fff;color:#183757";
        element.addEventListener("click", handler);
        return element;
    }

    function hide() {
        if (cover) return;
        curtain = document.createElement("style");
        curtain.textContent = "body { opacity:0 !important; pointer-events:none !important; }";
        cover = document.createElement("div");
        cover.id = "gitgud-cover";
        cover.style.cssText = "position:fixed;inset:0;z-index:2147483647;background:#f7f9fb;color:#183757;" +
            "display:grid;place-items:center;text-align:center;font:16px/1.5 system-ui;overflow:auto";
        panel = document.createElement("div");
        panel.style.cssText = "box-sizing:border-box;width:min(580px,100vw);padding:24px";
        panel.setAttribute("role", "status");
        cover.append(panel);
        document.documentElement.append(curtain, cover);
        show("Opening the native mashup editor…");
    }

    function removeCover() {
        if (maskedBody) maskedBody.inert = false;
        maskedBody = null;
        curtain?.remove();
        cover?.remove();
        curtain = cover = panel = null;
    }

    function reveal() {
        cancelled = true;
        forget();
        removeCover();
    }

    function show(message, ...actions) {
        const title = document.createElement("strong");
        title.textContent = "gitgud / mashup";
        const text = document.createElement("p");
        text.style.cssText = "text-wrap:balance;white-space:pre-line;margin:12px 0 16px";
        text.textContent = message;
        panel.replaceChildren(title, text, ...actions, button("Stop and reveal page", reveal));
    }

    function retry(message) {
        if (cancelled) return;
        // A slow request might still finish. Discard this unsaved editor before repeating
        // an insertion, then verify anything restored by the browser from the very first row.
        show(message, button("Reload and retry", () => location.reload()));
    }

    function whenRoot(fn) {
        if (document.documentElement) return fn();
        const observer = new MutationObserver(() => {
            if (document.documentElement) {
                observer.disconnect();
                fn();
            }
        });
        observer.observe(document, {childList: true});
    }

    function ready(fn) {
        if (document.readyState === "complete") fn();
        else window.addEventListener("load", fn, {once: true});
    }

    function onEditor(fn) {
        whenRoot(() => {
            hide();
            // Codeforces renders the form in the page. Don't cover an intervening login,
            // access-denied or security page. A later navigation can recover the same draft.
            function checkPage() {
                if (!document.querySelector(FRAME)) removeCover();
            }
            if (document.readyState === "loading") {
                document.addEventListener("DOMContentLoaded", checkPage, {once: true});
            } else checkPage();
            ready(() => {
                if (cancelled || !document.querySelector(FRAME)) return;
                hide();
                fn();
            });
        });
    }

    class FormError extends Error {}

    function fail(error) {
        // Native exceptions can include problem codes and search results.
        retry(error instanceof FormError ? error.message :
            "Couldn't use the editor. Check session storage and the desktop layout.");
    }

    async function until(check, message) {
        const deadline = Date.now() + WAIT_MS;
        while (!cancelled) {
            const result = check();
            if (result) return result;
            if (Date.now() >= deadline) throw new FormError(message);
            await new Promise(resolve => setTimeout(resolve, 100));
        }
        throw new Error("Stopped.");
    }

    // These are the native MashupContestEditFrame controls, including the green plus.
    // Never generalize the save action to an arbitrary form or submit button.
    function controls() {
        const frame = document.querySelector(FRAME);
        if (!frame) return null;
        const name = frame.querySelector("#contestName");
        const duration = frame.querySelector("#contestDuration");
        const query = frame.querySelector('._MashupContestEditFrame_addProblem input[name="problemQuery"]');
        const add = frame.querySelector("._MashupContestEditFrame_addProblemLink");
        const save = frame.querySelector("form._MashupContestEditFrame_saveMashup input.submit");
        const table = query?.closest("table");
        if (!name || !duration || !query || !add || !save || !table) return null;
        if (frame.querySelector("#cloneContest")?.checked || location.pathname !== CREATOR) {
            throw new FormError("Use a blank new mashup with cloning disabled.");
        }
        return {name, duration, query, add, save, table};
    }

    function change(input, value) {
        input.value = String(value);
        input.dispatchEvent(new Event("input", {bubbles: true}));
        input.dispatchEvent(new Event("change", {bubbles: true}));
    }

    function problemCode(link) {
        const url = new URL(link.href, location.href);
        if (url.origin !== location.origin) return null;
        const match = /^\/contest\/(\d+)\/problem\/([A-Z]\d*)\/?$/.exec(url.pathname) ||
            /^\/problemset\/problem\/(\d+)\/([A-Z]\d*)\/?$/.exec(url.pathname);
        return match ? match[1] + match[2] : null;
    }

    function verifyPrefix(ui, m, inserting = false) {
        const rows = Array.from(ui.table.rows).filter(row =>
            row !== ui.query.closest("tr") && (row.classList.contains("_MashupContestEditFrame_problemRow") ||
                row.cells[0]?.tagName === "TD" && row.querySelector("a[href]")));
        for (let i = 0; i < rows.length; ++i) {
            const row = rows[i], p = m.problems[i];
            const letter = row.cells[0]?.textContent.trim();
            const codes = new Set(Array.from(row.querySelectorAll("a[href]"), problemCode).filter(Boolean));
            if (inserting && p && (!letter || !codes.size)) return null;
            if (!p || letter !== p.letter || codes.size !== 1 || !codes.has(p.contestId + p.index)) {
                throw new FormError("Could not verify the original link and letter of row " + (i + 1) +
                    ". No more problems will be added. Check the editor or retry from a fresh page.");
            }
        }
        return rows.length;
    }

    function verifySettings(ui, m, inserting = false) {
        if (!ui || ui.name.value !== m.name || ui.duration.value !== String(m.durationMinutes)) {
            throw new FormError("The native form changed. Open a blank mashup and retry.");
        }
        return verifyPrefix(ui, m, inserting);
    }

    async function populate(m) {
        try {
            if (cancelled) return;
            // Opacity alone leaves the hidden form reachable by Tab, Enter and screen
            // readers. The confirmation and stop buttons live outside body.
            if (!document.body.inert) {
                maskedBody = document.body;
                maskedBody.inert = true;
            }
            remember(m, "editing");
            let ui = await until(controls, "The new mashup form isn't available. Check sign-in, access and the desktop layout.");
            if (ui.name.value.trim() && ui.name.value !== m.name) {
                throw new FormError("This editor already has a different contest. Open a blank mashup.");
            }
            let count = verifyPrefix(ui, m);
            if (cancelled) return;
            change(ui.name, m.name);
            change(ui.duration, m.durationMinutes);
            while (count < m.problems.length) {
                const p = m.problems[count];
                show("Adding " + p.letter + " · " + count + " of " + m.problems.length + " verified");
                ui = await until(() => {
                    const current = controls();
                    return current && !current.query.disabled && current;
                }, "The native search field is still busy.");
                if (cancelled) return;
                if (verifySettings(ui, m) !== count) throw new FormError("The problem list changed. Retry from a fresh page.");
                change(ui.query, p.contestId + p.index);
                ui.add.click();
                await until(() => {
                    const current = controls();
                    if (!current || current.query.disabled) return false;
                    const inserted = verifySettings(current, m, true);
                    if (inserted > count + 1) throw new FormError("Unexpected extra problems. Stopped before creation.");
                    return inserted === count + 1;
                }, "Codeforces did not confirm " + p.letter + ". Check your connection or retry.");
                ++count;
            }
            if (cancelled) return;
            const confirm = button("Create mashup on Codeforces", event => {
                if (!event.isTrusted || cancelled || confirm.disabled) return;
                try {
                    const current = controls();
                    if (verifySettings(current, m) !== m.problems.length || current.save.disabled) {
                        throw new FormError("The native problem list or save control changed. Creation stopped.");
                    }
                    confirm.disabled = true;
                    remember(m, "submitted");
                    show("Waiting for Codeforces. If it stays here, check Gym before trying again.");
                    // Only this explicit, trusted user gesture invokes Codeforces' creation control.
                    current.save.click();
                } catch (error) {
                    fail(error);
                }
            });
            confirm.style.cssText += ";background:#18416c;color:white";
            show(m.name + "\n" + m.durationMinutes + " minutes · " + count + " problems verified in order.", confirm);
        } catch (error) {
            fail(error);
        }
    }

    function offerImport() {
        const frame = document.querySelector(FRAME);
        if (!frame) return;
        const file = document.createElement("input");
        file.type = "file";
        file.accept = ".json,application/json";
        file.hidden = true;
        const label = button("Import gitgud mashup", () => file.click());
        file.addEventListener("change", async () => {
            const chosen = file.files[0];
            if (!chosen) return;
            try {
                if (chosen.size > MAX_BYTES) throw new Error();
                const m = decode(await chosen.text());
                label.remove();
                file.remove();
                cancelled = false;
                hide();
                populate(m);
            } catch {
                label.textContent = "Invalid gitgud file · try another";
                file.value = "";
            }
        });
        frame.prepend(label, file);
    }

    // Match the visible label only: the native markup of this control isn't documented.
    function managerSwitch() {
        return Array.from(document.querySelectorAll("a, button, input")).find(element =>
            /^\W*disable manager mode\W*$/i.test(element.value || element.textContent));
    }

    // The way out when the start page can't be reached: the native Gym page without its problems.
    function coverProblems() {
        forget();
        curtain.textContent = "table.problems { visibility:hidden !important; }";
        cover.style.cssText = "position:fixed;bottom:0;left:0;right:0;z-index:2147483647;background:#edf5ff;" +
            "color:#183757;display:grid;place-items:center;text-align:center;font:14px system-ui";
        panel.style.padding = "0.3rem";
        show("Gym " + gym[1] + " · Problems covered on this page. Turn off manager mode if needed and start a" +
            " native participation. If needed, run gitgud mashup attach " + gym[1] + ".");
    }

    // The creator lands in manager mode, which shows the problems and blocks a participation.
    // Leave it with the native control, then open the page where the user picks the start.
    // Either step can come back here through a reload or a redirect, so the progress is saved
    // before each one: the control is clicked once and the visits are bounded.
    async function openStart(m, {clicked = false, visits = 0}) {
        try {
            const control = managerSwitch();
            if (control && !clicked) {
                show("Turning off manager mode…");
                clicked = true;
                remember(m, "starting", {gym: gym[1], clicked, visits});
                control.click();
                // A reload resumes from the saved progress. This only matters without one.
                await until(() => !managerSwitch(), "").catch(() => {});
            }
            if (cancelled) return;
            if (visits >= START_VISITS) return coverProblems();
            show("Opening the virtual participation page…");
            remember(m, "starting", {gym: gym[1], clicked, visits: visits + 1});
            // Keep the Gym page, which can list the problems, out of the Back button.
            location.replace("/gymRegistration/" + gym[1] + "/virtual/true");
        } catch {
            if (!cancelled) coverProblems();
        }
    }

    // The direct creator accepts all problems before the confirmation. Never write to a Gym
    // editor. After creation only leave manager mode and open the registration page. The start
    // time, the registration itself and the timer stay native.
    const previous = restore();
    if (registration) {
        // Arrived (a redirect wouldn't run this). Registering must lead to an untouched contest.
        if (previous?.stage === "starting") forget();
        return;
    }
    if (gym) {
        const starting = previous?.stage === "starting" && previous.gym === gym[1];
        if (!starting && previous?.stage !== "submitted") return;
        whenRoot(() => {
            hide();
            show("Opening the new contest…");
            ready(() => {
                if (cancelled) return;
                if (!starting && !document.body.textContent.includes(previous.m.name) &&
                    !document.title.includes(previous.m.name)) {
                    removeCover();
                    return;
                }
                openStart(previous.m, starting ? previous : {});
            });
        });
        return;
    }

    const hasFragment = location.hash.startsWith(FRAGMENT);
    let manifest;
    if (hasFragment) {
        const text = location.hash.slice(FRAGMENT.length);
        history.replaceState(history.state, "", location.pathname + location.search);
        try {
            manifest = decode(text);
            remember(manifest, "editing");
        } catch {
            forget();
            onEditor(() => {
                show("Invalid manifest or session storage unavailable. Reopen with gitgud mashup open or import an export.");
                offerImport();
            });
            return;
        }
    } else if (previous?.stage === "editing") {
        manifest = previous.m;
    }

    if (!manifest) {
        ready(offerImport);
        return;
    }
    onEditor(() => populate(manifest));
})();
