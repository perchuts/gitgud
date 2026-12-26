// ==UserScript==
// @name         gitgud · Codeforces statements
// @namespace    https://github.com/perchuts/gitgud
// @version      1.0.0
// @description  Save the statement of the problem page you are viewing for gitgud: a local file or the clipboard.
// @match        https://codeforces.com/contest/*/problem/*
// @match        https://codeforces.com/problemset/problem/*/*
// @match        https://codeforces.com/gym/*/problem/*
// @run-at       document-idle
// @noframes
// @grant        none
// @license      MIT
// ==/UserScript==

// Reads only what the page shows inside `.problem-statement` (never the sidebar, which has tags and
// ratings), writes nothing to Codeforces and sends nothing anywhere: the statement leaves the page as
// a file the browser downloads (`gitgud statement import` reads it) or as text on the clipboard
// (`gitgud statement save -`). The extractor only uses childNodes / nodeType / tagName /
// getAttribute / nodeValue, so test-statement.cjs can run it on a small DOM, without a browser.

(() => {
    "use strict";

    const ELEMENT = 1, TEXT = 3;
    const FORMAT = 1;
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

    const filename = capture => capture.target
        ? `gitgud-statement-${capture.target.kind}-${capture.target.contestId}-${capture.target.index}.json`
        : "gitgud-statement.json";

    if (typeof module !== "undefined" && module.exports) {
        module.exports = {extract, targetOf, filename};
    }
    if (typeof window === "undefined" || typeof document === "undefined") return;

    function capture() {
        return extract(document, location.pathname, location.origin + location.pathname, Math.floor(Date.now() / 1000));
    }

    function save() {
        const result = capture();
        const link = document.createElement("a");
        link.href = URL.createObjectURL(new Blob([JSON.stringify(result, null, 2)], {type: "application/json"}));
        link.download = filename(result);
        document.body.append(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(link.href), 10000);
        return result;
    }

    function status(bar, message) {
        bar.querySelector("span").textContent = message;
    }

    function button(label, handler) {
        const element = document.createElement("button");
        element.type = "button";
        element.textContent = label;
        element.style.cssText = "font:12px system-ui;margin-left:6px;padding:3px 8px;cursor:pointer";
        element.addEventListener("click", handler);
        return element;
    }

    const bar = document.createElement("div");
    bar.style.cssText = "position:fixed;right:8px;bottom:8px;z-index:9999;background:#f7f9fb;border:1px solid #bbc8d4;" +
        "border-radius:5px;padding:4px 8px;font:12px system-ui;color:#183757";
    bar.append("gitgud ", document.createElement("span"),
        button("Save (Alt+G)", () => { const r = save(); status(bar, r.warnings.length ? r.warnings.length + " warning(s)" : "saved"); }),
        button("Copy", async () => {
            const r = capture();
            try {
                await navigator.clipboard.writeText(JSON.stringify(r));
                status(bar, r.warnings.length ? "copied, " + r.warnings.length + " warning(s)" : "copied");
            } catch { status(bar, "the clipboard was refused"); }
        }));
    document.body.append(bar);
    document.addEventListener("keydown", event => {
        if (event.altKey && !event.ctrlKey && !event.metaKey && event.code === "KeyG") {
            event.preventDefault();
            const r = save();
            status(bar, r.warnings.length ? r.warnings.length + " warning(s)" : "saved");
        }
    });
})();
