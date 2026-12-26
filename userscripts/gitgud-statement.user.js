// ==UserScript==
// @name         gitgud · Codeforces statements
// @namespace    https://github.com/perchuts/gitgud
// @version      1.2.0
// @description  Saves the statement of the problems you open for gitgud on this computer (once connected). Alt+G copies it.
// @match        https://codeforces.com/contest/*/problem/*
// @match        https://codeforces.com/problemset/problem/*/*
// @match        https://codeforces.com/gym/*/problem/*
// @match        https://codeforces.com/contest/*/problems*
// @match        https://codeforces.com/gym/*/problems*
// @run-at       document-idle
// @noframes
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_registerMenuCommand
// @connect      127.0.0.1
// @license      MIT
// ==/UserScript==

// Reads only what the page shows inside `.problem-statement` (never the sidebar, which has tags and
// ratings) and writes nothing to Codeforces. Once connected to `gitgud receiver` (its code is pasted in the
// Tampermonkey menu, once), it sends the statement of every problem page the user opens to this computer
// and nowhere else, silently; until then it sends nothing. It loads no page by itself. By hand, Alt+G puts the
// statement on the clipboard (`gitgud statement save --clipboard` reads it) and Alt+Shift+G downloads it as
// a file (`gitgud statement import`, --statement-inbox). Nothing is ever added to the page but a short
// message after a key or a problem. The extractor only uses childNodes / nodeType / tagName /
// getAttribute / nodeValue, so test-statement.cjs can run it on a small DOM, without a browser.

(() => {
    "use strict";

    const ELEMENT = 1, TEXT = 3;
    const FORMAT = 1;
    const NOTE_MS = 1500, PROBLEM_MS = 5000;  // how long a message stays on the page
    const RETRY_MS = [1000, 4000];  // many tabs opened at once can find the receiver busy
    const CODE = "receiver";  // where Tampermonkey keeps the code, also through updates of the script
    const MATH_CLASSES = ["MathJax", "MathJax_Preview", "MathJax_Display", "MathJax_Processing", "MJX_Assistive_MathML"];
    const SECTIONS = ["input-specification", "output-specification", "sample-tests", "note"];

    const classes = node => ((node.getAttribute && node.getAttribute("class")) || "").split(/\s+/).filter(Boolean);
    const has = (node, name) => node.nodeType === ELEMENT && classes(node).includes(name);
    const tag = node => node.nodeType === ELEMENT ? String(node.tagName).toLowerCase() : "";
    const kids = node => Array.from(node.childNodes || []);
    const textOf = node => node.nodeType === TEXT ? node.nodeValue : kids(node).map(textOf).join("");

    function find(node, test, found = []) {
        for (const child of kids(node)) {
            if (child.nodeType !== ELEMENT) continue;
            if (test(child)) found.push(child);
            find(child, test, found);
        }
        return found;
    }

    // A formula MathJax drew has its TeX in the script right after it. Without one it can't be recovered.
    const drawn = node => node.nodeType === ELEMENT &&
        (classes(node).some(c => c === "MathJax" || c === "MathJax_Display") || tag(node) === "mjx-container");

    function renderList(nodes, state, inTex) {
        nodes.forEach((node, i) => {
            if (!drawn(node)) return;
            const next = nodes.slice(i + 1).find(n => n.nodeType === ELEMENT);
            if (!next || tag(next) !== "script" || !/^math\/tex/.test(next.getAttribute("type") || "")) state.lost++;
        });
        return nodes.map(node => render(node, state, inTex)).join("");
    }

    // Markdown of one node. `state` collects what could not be captured as text.
    function render(node, state, inTex = false) {
        if (node.nodeType === TEXT) return node.nodeValue.replace(/\$\$\$/g, "$");
        if (node.nodeType !== ELEMENT) return "";
        const name = tag(node), own = classes(node);
        if (name === "script") {
            const type = node.getAttribute("type") || "";
            if (!/^math\/tex/.test(type)) return "";
            const tex = textOf(node).trim();
            return /mode=display/.test(type) ? "$$" + tex + "$$" : "$" + tex + "$";
        }
        if (name === "style" || name === "noscript") return "";
        if (name.startsWith("mjx-") || own.some(c => MATH_CLASSES.includes(c))) return "";
        const inner = (tex = inTex) => renderList(kids(node), state, tex);
        switch (name) {
            case "p": return "\n\n" + inner().trim() + "\n\n";
            case "br": return "\n";
            case "ul": case "ol": {
                let number = 0;
                return "\n\n" + kids(node).filter(k => tag(k) === "li").map(li =>
                    (name === "ol" ? ++number + ". " : "- ") + render(li, state, inTex).trim()).join("\n") + "\n\n";
            }
            case "li": return inner();
            case "pre": return "\n\n```\n" + preText(node) + "\n```\n\n";
            case "img": {
                const src = node.getAttribute("src") || "";
                state.images.push(src);
                return "![" + (node.getAttribute("alt") || "figure") + "](" + src + ")";
            }
            case "table": {
                state.tables++;
                const rows = find(node, n => tag(n) === "tr").map(tr =>
                    "| " + kids(tr).filter(c => ["td", "th"].includes(tag(c))).map(c => render(c, state, inTex).trim().replace(/\|/g, "\\|")).join(" | ") + " |");
                return "\n\n" + rows.join("\n") + "\n\n";
            }
            case "b": case "strong": return inTex ? inner() : "**" + inner() + "**";
            case "i": case "em": return inTex ? inner() : "*" + inner() + "*";
            case "sup": return "^{" + inner() + "}";
            case "sub": return "_{" + inner() + "}";
            default: {
                const tex = own.includes("tex-span") && !inTex;
                const content = inner(tex || inTex);
                return tex && content.trim() && !content.includes("$") ? "$" + content.trim() + "$" : content;
            }
        }
    }

    function preText(pre) {
        const lines = kids(pre).filter(k => has(k, "test-example-line"));
        if (lines.length) return lines.map(textOf).join("\n").replace(/\s+$/, "");
        const walk = n => n.nodeType === TEXT ? n.nodeValue : tag(n) === "br" ? "\n" : kids(n).map(walk).join("");
        return walk(pre).replace(/^\n+|\s+$/g, "");
    }

    function tidy(text) {
        return text.replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
    }

    function markdownOf(nodes, state) {
        return tidy(renderList(nodes, state, false));
    }

    function sectionTitle(node) {
        const title = find(node, n => has(n, "section-title"))[0];
        return title ? textOf(title).trim() : "";
    }

    // "https://codeforces.com/contest/1/problem/A" -> {kind: "problem", contestId: 1, index: "A"}; Gym pages
    // are {kind: "gym"}: a mashup's problems, which are blind until solved, are only known by their letter.
    function targetOf(pathname) {
        const match = /^\/(contest|problemset\/problem|gym)\/(\d+)\/(?:problem\/)?([A-Z][0-9]*)\/?$/.exec(pathname);
        if (!match) return null;
        return {kind: match[1] === "gym" ? "gym" : "problem", contestId: Number(match[2]), index: match[3]};
    }

    function extract(root, pathname, url, now) {
        const target = targetOf(pathname);
        const page = find(root, n => has(n, "problem-statement"))[0];
        const warnings = [];
        const state = {images: [], lost: 0, tables: 0};
        const capture = {v: FORMAT, kind: "gitgud-statement", captured_at: now, source_url: url, target,
            title: "", time_limit: "", memory_limit: "", statement_markdown: "", input_spec: "", output_spec: "",
            samples: [], notes_section: "", warnings, flags: {has_images: false, image_urls: [], is_interactive: false, incomplete: false}};
        if (!target) warnings.push("The address isn't a problem page, so the capture has no target.");
        if (!page) {
            capture.flags.incomplete = true;
            warnings.push("No statement found on this page.");
            return capture;
        }
        const children = kids(page).filter(k => k.nodeType === ELEMENT);
        const header = children.find(n => has(n, "header"));
        if (header) {
            const field = name => {
                const box = find(header, n => has(n, name))[0];
                return box ? kids(box).filter(k => !has(k, "property-title")).map(textOf).join("").trim() : "";
            };
            const heading = find(header, n => has(n, "title"))[0];
            capture.title = heading ? textOf(heading).replace(/^\s*[A-Z][0-9]*\.\s*/, "").trim() : "";
            capture.time_limit = field("time-limit");
            capture.memory_limit = field("memory-limit");
        }
        const legend = [], extra = [];
        for (const child of children) {
            if (child === header) continue;
            const known = SECTIONS.find(name => has(child, name));
            if (!known) {
                const heading = sectionTitle(child);
                if (heading) extra.push("## " + heading + "\n\n" + markdownOf(kids(child).filter(k => !has(k, "section-title")), state));
                else legend.push(child);
                continue;
            }
            const body = kids(child).filter(k => !has(k, "section-title"));
            if (known === "input-specification") capture.input_spec = markdownOf(body, state);
            else if (known === "output-specification") capture.output_spec = markdownOf(body, state);
            else if (known === "note") capture.notes_section = markdownOf(body, state);
            else {
                const inputs = find(child, n => has(n, "input") && find(n, p => tag(p) === "pre").length);
                const outputs = find(child, n => has(n, "output") && find(n, p => tag(p) === "pre").length);
                inputs.forEach((input, i) => capture.samples.push({
                    input: preText(find(input, p => tag(p) === "pre")[0]),
                    output: outputs[i] ? preText(find(outputs[i], p => tag(p) === "pre")[0]) : ""}));
            }
        }
        capture.statement_markdown = tidy([markdownOf(legend, state), ...extra].filter(Boolean).join("\n\n"));
        capture.flags.image_urls = state.images;
        capture.flags.has_images = state.images.length > 0;
        capture.flags.is_interactive = /interactive problem/i.test(textOf(page)) || children.some(n => /^interaction$/i.test(sectionTitle(n)));
        if (capture.flags.has_images) warnings.push(state.images.length + " image(s) in the statement are only linked, not captured: a figure may be needed.");
        if (capture.flags.is_interactive) warnings.push("Interactive problem: the statement doesn't show how the judge answers.");
        if (state.tables) warnings.push("The statement has a table, converted to plain rows.");
        if (state.lost) warnings.push(state.lost + " formula(s) were drawn by MathJax without their TeX source and are missing.");
        if (!capture.statement_markdown) {
            capture.flags.incomplete = true;
            warnings.push("The statement text is empty.");
        }
        if (!capture.samples.length) warnings.push("No examples found.");
        if (state.lost) capture.flags.incomplete = true;
        return capture;
    }

    // Everything a page shows: one capture, or, for the page with all the problems of a contest, each of them as if
    // its own page were open. There the title says which letter it is ("A. Name"), wherever on the page it stands.
    function extractPage(root, pathname, url, now) {
        const all = /^\/(contest|gym)\/(\d+)\/problems\/?$/.exec(pathname);
        if (!all) return extract(root, pathname, url, now);
        const captures = [], pages = find(root, n => has(n, "problem-statement"));
        for (const page of pages) {
            const heading = find(page, n => has(n, "title"))[0];
            const letter = /^\s*([A-Z][0-9]*)\.\s/.exec(heading ? textOf(heading) : "");
            if (!letter) continue;
            const own = "/" + all[1] + "/" + all[2] + "/problem/" + letter[1];
            captures.push(extract({nodeType: ELEMENT, tagName: "div", childNodes: [page], getAttribute: () => null},
                own, url.slice(0, url.length - pathname.length) + own, now));
        }
        return {v: FORMAT, kind: "gitgud-statements", page: {kind: all[1] === "gym" ? "gym" : "problem", contestId: Number(all[2])},
            unnamed: pages.length - captures.length, captures};
    }

    const several = result => Array.isArray(result.captures);
    const usable = result => several(result) ? result.captures.length > 0 : Boolean(result.statement_markdown);

    const filename = result => {
        const from = several(result) ? result.page : result.target;
        return from ? `gitgud-statement-${from.kind}-${from.contestId}${from.index ? "-" + from.index : "-all"}.json` : "gitgud-statement.json";
    };

    // "PORT.KEY", as `gitgud receiver install` prints it.
    function connection(code) {
        const match = /^\s*(\d{4,5})\.([0-9a-f]{64})\s*$/.exec(code || "");
        return match ? {url: "http://127.0.0.1:" + match[1] + "/statements", key: match[2]} : null;
    }

    if (typeof module !== "undefined" && module.exports) {
        module.exports = {extract, extractPage, targetOf, filename, connection};
    }
    if (typeof window === "undefined" || typeof document === "undefined") return;

    function capture() {
        return extractPage(document, location.pathname, location.origin + location.pathname, Math.floor(Date.now() / 1000));
    }

    // The only thing ever shown: a short message, which goes away by itself and can't be clicked.
    let note = null;
    function tell(message, ms = NOTE_MS) {
        if (note) note.remove();
        const shown = note = document.createElement("div");
        shown.textContent = "gitgud: " + message;
        shown.setAttribute("role", "status");
        shown.style.cssText = "position:fixed;right:12px;bottom:12px;z-index:9999;pointer-events:none;padding:4px 8px;" +
            "border-radius:4px;background:#333;color:#fff;opacity:.8;font:12px system-ui";
        document.body.append(shown);
        setTimeout(() => shown.remove(), ms);
    }

    // Send what the page shows to the receiver of this computer. Silent only when all of it was saved: otherwise
    // the user would count on a statement that isn't there. GM_xmlhttpRequest, not fetch: the page never sees
    // the key, and a website that isn't this script can't make the request.
    function send(result, saved = () => {}, retries = [...RETRY_MS]) {
        const to = connection(GM_getValue(CODE, ""));
        if (!to) return;
        if (!usable(result)) return tell("no statement found on this page, so none was saved");
        const failed = () => {
            if (retries.length) setTimeout(() => send(result, saved, retries), retries.shift());
            else tell("statement not saved (see `gitgud receiver status`)", PROBLEM_MS);
        };
        GM_xmlhttpRequest({method: "POST", url: to.url, anonymous: true, timeout: 10000, data: JSON.stringify(result),
            headers: {"Content-Type": "application/json", "X-Gitgud-Key": to.key},
            onload: response => {
                if (response.status === 200) {
                    const missed = JSON.parse(response.responseText).invalid + (result.unnamed || 0);
                    if (missed) tell(missed + (missed === 1 ? " statement" : " statements") + " on this page not saved", PROBLEM_MS);
                    else saved();
                } else if (response.status === 403) tell("the code is no longer valid: connect again", PROBLEM_MS);
                else failed();
            }, onerror: failed, ontimeout: failed});
    }

    GM_registerMenuCommand("Connect to gitgud on this computer", () => {
        const code = prompt("Paste the code from `gitgud receiver install` (empty: disconnect)");
        if (code === null) return;
        if (code.trim() && !connection(code)) return tell("that isn't the code: nothing was changed", PROBLEM_MS);
        GM_setValue(CODE, code.trim());
        if (!code.trim()) return tell("disconnected");
        const result = capture();
        if (usable(result)) send(result, () => tell("connected, and this page was saved"));
        else tell("code stored");
    });

    function download(result) {
        const link = document.createElement("a");
        link.href = URL.createObjectURL(new Blob([JSON.stringify(result, null, 2)], {type: "application/json"}));
        link.download = filename(result);
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 10000);
    }

    document.addEventListener("keydown", async event => {
        if (!event.altKey || event.ctrlKey || event.metaKey || event.repeat || event.code !== "KeyG") return;
        event.preventDefault();
        const result = capture();
        if (!usable(result)) return tell("no statement on this page");
        const what = several(result) ? result.captures.length + " statements" : "statement";
        const partial = (several(result) ? result.captures : [result]).some(c => c.flags.incomplete) ? ", but incomplete" : "";
        if (event.shiftKey) {
            download(result);
            return tell(what + " saved to a file" + partial);
        }
        try {
            await navigator.clipboard.writeText(JSON.stringify(result));
            tell(what + " copied" + partial);
        } catch { tell("the browser refused the clipboard (Alt+Shift+G saves a file)", PROBLEM_MS); }
    });

    send(capture());
})();
