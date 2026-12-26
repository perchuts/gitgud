// Offline tests of the statement extractor in gitgud-statement.user.js. They need only Node: the
// extractor reads childNodes / nodeType / tagName / getAttribute, so a tiny HTML parser stands in for
// the browser. They check the extraction and when the script touches the page, not Codeforces' current markup.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {extract, extractPage, targetOf, filename, connection} = require("./gitgud-statement.user.js");

const VOID = new Set(["br", "img", "hr", "input", "meta", "link"]);
const ENTITIES = {"&lt;": "<", "&gt;": ">", "&amp;": "&", "&nbsp;": " ", "&quot;": '"', "&#39;": "'"};
const decode = text => text.replace(/&(?:lt|gt|amp|nbsp|quot|#39);/g, e => ENTITIES[e]);

function parse(html) {
    const root = {nodeType: 9, childNodes: []};
    const stack = [root];
    const pattern = /<!--[\s\S]*?-->|<(\/?)([a-zA-Z][\w-]*)([^>]*?)(\/?)>|([^<]+)/g;
    let match;
    while ((match = pattern.exec(html))) {
        const top = stack[stack.length - 1];
        if (match[5] !== undefined) {
            top.childNodes.push({nodeType: 3, nodeValue: decode(match[5])});
        } else if (match[2]) {
            const name = match[2].toLowerCase();
            if (match[1]) {
                while (stack.length > 1 && stack.pop().tagName !== name);
                continue;
            }
            const attrs = {};
            for (const a of match[3].matchAll(/([\w-]+)="([^"]*)"/g)) attrs[a[1]] = a[2];
            const element = {nodeType: 1, tagName: name.toUpperCase(), childNodes: [], getAttribute: k => attrs[k] ?? null};
            element.tagName = name;
            top.childNodes.push(element);
            if (name === "script") {  // raw text up to the closing tag
                const end = html.indexOf("</script>", pattern.lastIndex);
                element.childNodes.push({nodeType: 3, nodeValue: html.slice(pattern.lastIndex, end)});
                pattern.lastIndex = end + 9;
            } else if (!VOID.has(name) && !match[4]) stack.push(element);
        }
    }
    return root;
}

const page = `<html><body>
<div class="roundbox sidebox"><div class="caption">Problem tags</div><span class="tag-box">dp, *2400</span></div>
<div class="problem-statement">
  <div class="header">
    <div class="title">C. Trees and Segments</div>
    <div class="time-limit"><div class="property-title">time limit per test</div>2 seconds</div>
    <div class="memory-limit"><div class="property-title">memory limit per test</div>256 megabytes</div>
    <div class="input-file"><div class="property-title">input</div>standard input</div>
  </div>
  <div>
    <p>You are given an array <span class="MathJax_Preview">a</span><span class="MathJax" id="x">garbled</span><script type="math/tex">a_1, \\dots, a_n</script>
    with <span class="tex-span">10<sup>9</sup></span> elements. See the figure:</p>
    <p><img src="https://espresso.codeforces.com/fig.png" alt="figure"></p>
    <ul><li>first <i>rule</i></li><li>second</li></ul>
    <p>Display: <span class="MathJax_Display">garbled</span><script type="math/tex; mode=display">\\sum_{i=1}^n a_i</script></p>
  </div>
  <div class="input-specification"><div class="section-title">Input</div><p>The first line has <script type="math/tex">n</script>.</p></div>
  <div class="output-specification"><div class="section-title">Output</div><p>Print one integer.</p></div>
  <div class="sample-tests"><div class="section-title">Examples</div>
    <div class="sample-test">
      <div class="input"><div class="title">Input</div><pre><div class="test-example-line test-example-line-even test-example-line-0">3</div><div class="test-example-line test-example-line-odd test-example-line-1">1 2 3</div></pre></div>
      <div class="output"><div class="title">Output</div><pre>6<br>7</pre></div>
      <div class="input"><div class="title">Input</div><pre>1
5</pre></div>
      <div class="output"><div class="title">Output</div><pre>5</pre></div>
    </div>
  </div>
  <div class="note"><div class="section-title">Note</div><p>In the first example, it is $$$6$$$.</p></div>
</div></body></html>`;

const url = "https://codeforces.com/contest/1817/problem/C";

test("a problem page becomes Markdown with TeX, samples, limits and warnings", () => {
    const capture = extract(parse(page), "/contest/1817/problem/C", url, 1700000000);
    assert.deepEqual(capture.target, {kind: "problem", contestId: 1817, index: "C"});
    assert.equal(capture.title, "Trees and Segments");
    assert.equal(capture.time_limit, "2 seconds");
    assert.equal(capture.memory_limit, "256 megabytes");
    assert.match(capture.statement_markdown, /array \$a_1, \\dots, a_n\$/);
    assert.match(capture.statement_markdown, /\$10\^\{9\}\$ elements/);
    assert.match(capture.statement_markdown, /\$\$\\sum_\{i=1\}\^n a_i\$\$/);
    assert.match(capture.statement_markdown, /- first \*rule\*\n- second/);
    assert.doesNotMatch(capture.statement_markdown, /garbled/);
    assert.equal(capture.input_spec, "The first line has $n$.");
    assert.equal(capture.output_spec, "Print one integer.");
    assert.equal(capture.notes_section, "In the first example, it is $6$.");
    assert.deepEqual(capture.samples, [{input: "3\n1 2 3", output: "6\n7"}, {input: "1\n5", output: "5"}]);
    assert.equal(capture.flags.has_images, true);
    assert.deepEqual(capture.flags.image_urls, ["https://espresso.codeforces.com/fig.png"]);
    assert.ok(capture.warnings.some(w => /image/.test(w)));
    assert.equal(capture.flags.incomplete, false);
    assert.equal(capture.flags.is_interactive, false);
    assert.equal(filename(capture), "gitgud-statement-problem-1817-C.json");
});

// The script as the browser runs it, on a page that records what is added to it, copied and downloaded.
function visit(html, {clipboard = async () => {}, code = "", pathname = "/contest/1817/problem/C", respond = () => 200, invalid = 0} = {}) {
    const seen = {shown: [], added: 0, copied: [], downloads: [], timers: [], sent: [], stored: code, menu: null};
    const root = parse(html);
    let onKey;
    const document = {
        childNodes: root.childNodes, nodeType: 9,
        body: {append: node => { seen.added++; seen.shown.push(node); }},
        createElement: () => {
            const node = {style: {}, setAttribute() {}, click: () => seen.downloads.push(node.download),
                remove: () => { seen.shown = seen.shown.filter(n => n !== node); }};
            return node;
        },
        addEventListener: (type, handler) => { assert.equal(type, "keydown"); onKey = handler; }
    };
    const context = {document, location: {pathname, origin: "https://codeforces.com"}, Blob: class {},
        URL: {createObjectURL: () => "blob:x", revokeObjectURL() {}}, setTimeout: f => seen.timers.push(f),
        navigator: {clipboard: {writeText: async text => { await clipboard(); seen.copied.push(text); }}},
        GM_getValue: () => seen.stored, GM_setValue: (_, value) => { seen.stored = value; },
        GM_registerMenuCommand: (_, action) => { seen.menu = action; }, prompt: () => seen.typed,
        GM_xmlhttpRequest: request => {
            seen.sent.push(request);
            const status = respond(seen.sent.length);
            if (status) request.onload({status, responseText: JSON.stringify({saved: 1, invalid})}); else request.onerror();
        }};
    context.window = context;
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, "gitgud-statement.user.js"), "utf8"), context);
    seen.press = async keys => {
        let prevented = false;
        await onKey({altKey: true, code: "KeyG", preventDefault: () => { prevented = true; }, ...keys});
        return prevented;
    };
    return seen;
}

test("nothing is added to the page until Alt+G, which copies without downloading", async () => {
    const seen = visit(page);
    assert.equal(seen.added, 0);
    for (const keys of [{altKey: false}, {code: "KeyH"}, {ctrlKey: true}, {metaKey: true}, {repeat: true}]) {
        assert.equal(await seen.press(keys), false);
    }
    assert.deepEqual([seen.added, seen.copied.length, seen.downloads.length], [0, 0, 0]);

    assert.equal(await seen.press(), true);
    assert.equal(JSON.parse(seen.copied[0]).target.contestId, 1817);
    assert.deepEqual(seen.shown.map(n => n.textContent), ["gitgud: statement copied"]);
    await seen.press();
    assert.equal(seen.shown.length, 1, "a second answer replaces the first");
    assert.deepEqual(seen.downloads, []);
    seen.timers.forEach(f => f());
    assert.deepEqual(seen.shown, [], "and it goes away by itself");
});

test("only Alt+Shift+G downloads, and an unusable page or clipboard is said, not hidden", async () => {
    const file = visit(page);
    await file.press({shiftKey: true});
    assert.deepEqual([file.downloads, file.copied], [["gitgud-statement-problem-1817-C.json"], []]);

    const empty = visit("<html><body><p>Please log in</p></body></html>");
    await empty.press();
    assert.deepEqual([empty.copied, empty.shown[0].textContent], [[], "gitgud: no statement on this page"]);

    const refused = visit(page, {clipboard: async () => { throw new Error("denied"); }});
    await refused.press();
    assert.match(refused.shown[0].textContent, /refused the clipboard/);
});

const CODE = "24680." + "ab".repeat(32);
const every = page.replace("C. Trees and Segments", "A. Trees and Segments") +
    page.replace("C. Trees and Segments", "B1. Harder Trees") + page.replace("C. Trees and Segments", "Announcement");

test("the page with all problems gives each of them, as its own page would", () => {
    const root = parse(every), base = "https://codeforces.com/gym/104000";
    const result = extractPage(root, "/gym/104000/problems", base + "/problems", 5);
    assert.deepEqual(result.captures.map(c => [c.target.index, c.title, c.samples.length]),
        [["A", "Trees and Segments", 2], ["B1", "Harder Trees", 2]], "a statement without a letter can't be told apart: left out");
    const alone = extract(parse(page.replace("C. Trees and Segments", "B1. Harder Trees")), "/gym/104000/problem/B1", base + "/problem/B1", 5);
    assert.deepEqual(result.captures[1], alone, "so both pages open at once save the same");
    assert.equal(filename(result), "gitgud-statement-gym-104000-all.json");
    assert.deepEqual(extractPage(parse(page), "/contest/1817/problem/C", url, 1), extract(parse(page), "/contest/1817/problem/C", url, 1));
});

test("nothing is sent until connected, and then every opened problem is, silently and only to this computer", async () => {
    const before = visit(page);
    assert.deepEqual([before.sent.length, before.added], [0, 0]);

    const seen = visit(page, {code: CODE});
    assert.deepEqual([seen.sent.length, seen.added, seen.copied.length, seen.downloads.length], [1, 0, 0, 0]);
    const [request] = seen.sent;
    assert.deepEqual([request.method, request.url, request.anonymous], ["POST", "http://127.0.0.1:24680/statements", true]);
    assert.equal(request.headers["X-Gitgud-Key"], "ab".repeat(32));
    assert.doesNotMatch(request.data, /abababab|tag-box|2400/);

    const all = visit(every.slice(0, every.lastIndexOf("<html>")), {code: CODE, pathname: "/gym/104000/problems"});
    assert.equal(all.added, 0);
    assert.deepEqual(JSON.parse(all.sent[0].data).captures.map(c => c.target), [
        {kind: "gym", contestId: 104000, index: "A"}, {kind: "gym", contestId: 104000, index: "B1"}]);
    await all.press();
    assert.equal(all.shown[0].textContent, "gitgud: 2 statements copied");
});

test("whatever wasn't saved is said, so nobody counts on it", () => {
    for (const pathname of ["/gym/104000/problems", "/gym/104000/problem/A"]) {
        const empty = visit("<html><body><p>Please log in</p></body></html>", {code: CODE, pathname});
        assert.equal(empty.sent.length, 0);
        assert.match(empty.shown[0].textContent, /no statement found/);
    }
    const unnamed = visit(every, {code: CODE, pathname: "/gym/104000/problems"});
    assert.equal(unnamed.shown[0].textContent, "gitgud: 1 statement on this page not saved");
    const refused = visit(every, {code: CODE, pathname: "/gym/104000/problems", invalid: 1});
    assert.equal(refused.shown[0].textContent, "gitgud: 2 statements on this page not saved");
});

test("saving on load doesn't depend on whether MathJax has drawn the formulas yet", () => {
    const body = tex => `<div class="problem-statement"><div class="header"><div class="title">A. X</div></div><div><p>Given ${tex}</p></div></div>`;
    const at = html => extract(parse(html), "/contest/1/problem/A", url, 1);
    const drawn = '<span class="MathJax_Preview"></span><span class="MathJax">n2</span><script type="math/tex">n^2</script> and ' +
        '<span class="MathJax_Display">s</span><script type="math/tex; mode=display">s</script>';
    const halfway = '<span class="MathJax_Preview"></span><script type="math/tex">n^2</script> and $$$$$$s$$$$$$';
    for (const html of [halfway, drawn]) assert.deepEqual(at(body(html)), at(body("$$$n^2$$$ and $$$$$$s$$$$$$")));
    assert.equal(at(body(drawn)).statement_markdown, "Given $n^2$ and $$s$$");
});

test("a busy receiver is tried again, and a failure is said once", () => {
    const busy = visit(page, {code: CODE, respond: n => n === 1 ? 0 : 200});
    assert.equal(busy.added, 0);
    busy.timers.shift()();
    assert.deepEqual([busy.sent.length, busy.added], [2, 0]);

    const gone = visit(page, {code: CODE, respond: () => 0});
    gone.timers.shift()();
    gone.timers.shift()();
    assert.equal(gone.sent.length, 3);
    assert.match(gone.shown[0].textContent, /not saved/);

    const revoked = visit(page, {code: CODE, respond: () => 403});
    assert.deepEqual([revoked.sent.length, revoked.timers.length], [1, 1], "a wrong key isn't tried again");
    assert.match(revoked.shown[0].textContent, /connect again/);
});

test("the menu connects with the code, refuses anything else and disconnects", () => {
    assert.equal(connection("1.2"), null);
    const seen = visit(page);
    seen.typed = "hello";
    seen.menu();
    assert.deepEqual([seen.stored, seen.sent.length], ["", 0]);
    seen.typed = " " + CODE + "\n";
    seen.menu();
    assert.deepEqual([seen.stored, seen.sent.length, seen.shown[0].textContent], [CODE, 1, "gitgud: connected, and this page was saved"]);
    seen.typed = null;
    seen.menu();
    assert.equal(seen.stored, CODE);
    seen.typed = "";
    seen.menu();
    assert.equal(seen.stored, "");
});

test("the sidebar's tags and ratings never enter the capture", () => {
    const capture = extract(parse(page), "/contest/1817/problem/C", url, 1);
    assert.doesNotMatch(JSON.stringify(capture), /tag-box|2400|Problem tags/);
});

test("Gym pages are a different target kind, and the problemset form works", () => {
    assert.deepEqual(targetOf("/gym/104000/problem/B"), {kind: "gym", contestId: 104000, index: "B"});
    assert.deepEqual(targetOf("/problemset/problem/1817/F2"), {kind: "problem", contestId: 1817, index: "F2"});
    assert.equal(targetOf("/contest/1817"), null);
    const capture = extract(parse(page), "/gym/104000/problem/B", "https://codeforces.com/gym/104000/problem/B", 1);
    assert.equal(filename(capture), "gitgud-statement-gym-104000-B.json");
});

test("interactive problems, formulas without TeX and empty pages are flagged", () => {
    const interactive = page.replace('<div class="input-specification">',
        '<div class="interaction"><div class="section-title">Interaction</div><p>Ask queries.</p></div><div class="input-specification">');
    const flagged = extract(parse(interactive), "/contest/1/problem/A", url, 1);
    assert.equal(flagged.flags.is_interactive, true);
    assert.match(flagged.statement_markdown, /## Interaction\n\nAsk queries\./);
    assert.ok(flagged.warnings.some(w => /Interactive/.test(w)));

    const lost = extract(parse(page.replace('<script type="math/tex">a_1, \\dots, a_n</script>', "")),
        "/contest/1/problem/A", url, 1);
    assert.equal(lost.flags.incomplete, true);
    assert.ok(lost.warnings.some(w => /formula/.test(w)));

    const empty = extract(parse("<html><body><p>Please log in</p></body></html>"), "/contest/1/problem/A", url, 1);
    assert.equal(empty.flags.incomplete, true);
    assert.equal(empty.statement_markdown, "");
});
