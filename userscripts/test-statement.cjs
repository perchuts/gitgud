// Offline tests of the statement extractor in gitgud-statement.user.js. They need only Node: the
// extractor reads childNodes / nodeType / tagName / getAttribute, so a tiny HTML parser stands in for
// the browser. They check the extraction and when the script touches the page, not Codeforces' current markup.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {extract, targetOf, filename} = require("./gitgud-statement.user.js");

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
function visit(html, {clipboard = async () => {}} = {}) {
    const seen = {shown: [], added: 0, copied: [], downloads: [], timers: []};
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
    const context = {document, location: {pathname: "/contest/1817/problem/C", origin: "https://codeforces.com"}, Blob: class {},
        URL: {createObjectURL: () => "blob:x", revokeObjectURL() {}}, setTimeout: f => seen.timers.push(f),
        navigator: {clipboard: {writeText: async text => { await clipboard(); seen.copied.push(text); }}}};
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
