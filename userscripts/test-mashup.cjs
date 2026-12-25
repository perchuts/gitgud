// Optional browser tests. All navigations are intercepted, including the Codeforces-looking URLs.
// The fixture models the desktop editor, not a capture of an authenticated user or a live contest.
const {test, before, after} = require("node:test");
const assert = require("node:assert/strict");
const {chromium} = require("playwright-core");
const {execFileSync} = require("node:child_process");
const path = require("node:path");

const creator = "https://codeforces.com/mashup/new";
const manifest = {
    v: 1, id: "a1234567890b1234", name: "gitgud a1234567890b1234", durationMinutes: 105,
    problems: [{letter: "A", contestId: 121, index: "F1"}, {letter: "B", contestId: 417, index: "C"}]
};
const url = (m = manifest) => creator + "#gitgud=" + Buffer.from(JSON.stringify(m)).toString("base64url");
const form = `<!doctype html><meta charset="utf-8"><title>Codeforces</title>
<body>
<div class="_MashupContestEditFrame_frame">
  <form class="_MashupContestEditFrame_createMashup">
    <input id="contestName"><input id="contestDuration"><input type="checkbox" id="cloneContest">
  </form>
  <table class="problemTable">
    <tr><th>#</th><th>Name</th></tr>
    <tr><td><a class="_MashupContestEditFrame_addProblemLink" href="#">+</a></td>
      <td><form class="_MashupContestEditFrame_addProblem">
        <input name="problemQuery" class="ac_input">
      </form></td></tr>
  </table>
  <form class="_MashupContestEditFrame_saveMashup">
    <input class="submit" type="submit" value="Create Mashup Contest">
  </form>
</div>
<script>
const input = document.querySelector('[name=problemQuery]');
const table = input.closest("table");
window.calls = [];
window.saves = 0;
function insert(code, letter) {
    const row = table.insertRow(table.rows.length-1);
    row.className = "_MashupContestEditFrame_problemRow";
    row.insertCell().textContent = letter;
    const [_, id, index] = code.match(/^([0-9]+)([A-Z][0-9]*)$/);
    const link = document.createElement("a");
    link.href = letter === "A" ? "/contest/" + id + "/problem/" + index : "/problemset/problem/" + id + "/" + index;
    link.textContent = "Spoiler title";
    row.insertCell().append(link, " topic spoiler · rating spoiler");
}
document.querySelector("._MashupContestEditFrame_addProblemLink").onclick = e => {
    e.preventDefault();
    if (input.disabled) throw new Error("Concurrent insertion");
    const code = input.value;
    calls.push(code);
    input.disabled = true;
    setTimeout(() => {
        if (window.fixture === "stuck") return;
        const letter = String.fromCharCode(64 + table.rows.length - 1);
        insert(window.fixture === "wrong" ? "123X" : code, window.fixture === "letter" ? "W" : letter);
        input.disabled = false;
        input.value = "";
    }, 35);
};
document.querySelector("._MashupContestEditFrame_saveMashup").onsubmit = e => {
    e.preventDefault();
    saves++;
};
</script>`;

let browser;
before(async () => {
    // No name resolves, so a request that escapes the interception fails instead of leaving.
    browser = await chromium.launch({executablePath: process.env.CHROME || "/usr/bin/google-chrome",
        args: ["--host-resolver-rules=MAP * ~NOTFOUND"]});
});
after(() => browser?.close());

async function editor(t, address = url(), options = {}) {
    const page = await browser.newPage();
    t.after(() => page.close());
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    t.after(() => assert.deepEqual(errors, []));
    await page.route("**/*", route => {
        const target = new URL(route.request().url());
        if (target.origin !== "https://codeforces.com") return route.abort();
        const body = options.once || (target.pathname === "/mashup/new" ? form + (options.extra || "") :
            target.pathname.startsWith("/gymRegistration/") ? registration :
            '<body><h1>' + manifest.name + '</h1><table class="problems"><tr><td>Hidden</td></tr></table>');
        delete options.once;
        return route.fulfill({contentType: "text/html", body});
    });
    await page.addInitScript({path: path.join(__dirname, "gitgud-mashup.user.js")});
    if (options.fixture) await page.addInitScript(f => window.fixture = f, options.fixture);
    await page.goto(address);
    return page;
}

const confirm = page => page.getByRole("button", {name: "Create mashup on Codeforces", exact: true});
const cover = page => page.locator("#gitgud-cover");
const calls = page => page.evaluate(() => [calls.slice(), saves]);

test("fragment, asynchronous ordering, blind cover, trusted confirmation and Gym landing", async t => {
    const transfer = execFileSync("python3", ["-c",
        "import sys,json,gitgud_mashup as m; print(m.CREATOR + m.FRAGMENT + m.encode_manifest(json.load(sys.stdin)))"],
        {cwd: path.resolve(__dirname, ".."), input: JSON.stringify(manifest), encoding: "utf8"});
    const page = await editor(t, transfer.trim());
    await confirm(page).waitFor();
    assert.equal(page.url(), creator);
    assert.equal(await page.locator("#contestName").inputValue(), manifest.name);
    assert.equal(await page.locator("#contestDuration").inputValue(), "105");
    assert.equal(await page.evaluate(() => getComputedStyle(document.body).opacity), "0");
    assert.equal(await page.evaluate(() => document.body.inert), true);
    assert.doesNotMatch(await cover(page).innerText(), /Spoiler|spoiler|121F1|417C/);
    assert.deepEqual(await calls(page), [["121F1", "417C"], 0]);
    await confirm(page).evaluate(button => button.click());
    assert.deepEqual(await calls(page), [["121F1", "417C"], 0]);
    await confirm(page).click();
    assert.deepEqual(await calls(page), [["121F1", "417C"], 1]);
    await page.goto(gym);
    await page.waitForURL(start);
    await page.getByRole("button", {name: "Register"}).waitFor();
    assert.equal(await cover(page).count(), 0);
});

// How the native pages may leave manager mode. `serve` answers the Gym and registration pages
// from `state`, which counts the clicks on the control and the visits to the registration page.
const gym = "https://codeforces.com/gym/111111";
const start = "https://codeforces.com/gymRegistration/111111/virtual/true";
const problems = '<table class="problems"><tr><td>Hidden</td></tr></table>';
const registration = '<body><form><button>Register</button></form>';
const managed = control => "<body><h1>" + manifest.name + "</h1>" + control + problems;

async function created(t, serve) {
    const state = {manager: true, clicks: 0, visits: 0};
    const page = await browser.newPage();
    t.after(() => page.close());
    page.setDefaultTimeout(4000);
    // page.route doesn't see the request that follows a redirect. Chrome's own interception does.
    const chrome = await page.context().newCDPSession(page);
    chrome.on("Fetch.requestPaused", ({requestId, request}) => {
        const {origin, pathname} = new URL(request.url);
        if (pathname === "/toggle") ++state.clicks;
        if (pathname.startsWith("/gymRegistration/")) ++state.visits;
        const reply = origin !== "https://codeforces.com" || pathname === "/favicon.ico" ? "" :
            pathname === "/mashup/new" ? form : serve(pathname, state);
        // The page may already be closing.
        chrome.send("Fetch.fulfillRequest", {requestId, responseCode: reply.to ? 302 : 200,
            responseHeaders: [reply.to ? {name: "Location", value: reply.to} :
                {name: "Content-Type", value: "text/html; charset=utf-8"}],
            body: Buffer.from(reply.to ? "" : reply).toString("base64")}).catch(() => {});
    });
    await chrome.send("Fetch.enable");
    await page.addInitScript({path: path.join(__dirname, "gitgud-mashup.user.js")});
    await page.goto(creator);
    await page.evaluate(m => sessionStorage.setItem("gitgud.mashup.v1",
        JSON.stringify({m, stage: "submitted", at: Date.now()})), manifest);
    await page.goto(gym).catch(error => {
        if (!/interrupted|ERR_ABORTED/.test(error.message)) throw error;  // The script moved on first.
    });
    return {page, state};
}

const pending = page => page.evaluate(() => sessionStorage.getItem("gitgud.mashup.v1"));

for (const [kind, control] of [
    ["form", '<form action="/toggle"><input type="submit" value="Disable manager mode"></form>'],
    ["link", '<a href="/toggle">Disable manager mode</a>'],
    ["in-page", `<button onclick="fetch('/toggle').then(() => this.textContent = 'Enable manager mode')">` +
        'Disable manager mode</button>']
]) {
    test("a new contest leaves manager mode (" + kind + ") and opens the start page", async t => {
        const {page, state} = await created(t, (path, state) => {
            if (path === "/toggle") {
                state.manager = false;
                return {to: gym};
            }
            if (path.startsWith("/gymRegistration/")) return state.manager ? {to: gym} : registration;
            return managed(state.manager ? control : "");
        });
        await page.waitForURL(start);
        await page.getByRole("button", {name: "Register"}).waitFor();
        assert.deepEqual(state, {manager: false, clicks: 1, visits: 1});
        assert.equal(await cover(page).count(), 0);
        assert.equal(await pending(page), null);
        // Registering leads back to the Gym page, which must stay native from now on.
        await page.goto(gym);
        assert.equal(await cover(page).count(), 0);
        assert.equal(await page.locator("table.problems").isVisible(), true);
        assert.equal(page.url(), gym);
    });
}

test("an unrecognized manager control still reaches the start page when Codeforces leaves the mode", async t => {
    const {page, state} = await created(t, (path, state) => {
        if (!path.startsWith("/gymRegistration/")) return managed("<b>Режим менеджера</b>");
        if (!state.manager) return registration;
        state.manager = false;
        return {to: gym};
    });
    await page.getByRole("button", {name: "Register"}).waitFor();
    assert.deepEqual(state, {manager: false, clicks: 0, visits: 2});
});

test("a manager mode that stays on ends on the covered Gym page without a loop", async t => {
    const {page, state} = await created(t, path => path === "/gym/111111" ?
        managed('<a href="/toggle">Disable manager mode</a>') : {to: gym});
    await page.getByText("Problems covered on this page").waitFor();
    assert.deepEqual(state, {manager: true, clicks: 1, visits: 2});
    assert.equal(page.url(), gym);
    assert.equal(await page.locator("table.problems").isVisible(), false);
    assert.equal(await page.getByText("Disable manager mode", {exact: true}).isVisible(), true);
    assert.equal(await pending(page), null);
    await page.getByText("Stop and reveal page").click();
    assert.equal(await page.locator("table.problems").isVisible(), true);
});

test("an old or different pending start never redirects a Gym page", async t => {
    const page = await editor(t, creator);
    for (const [id, age] of [["111111", 3 * 60 * 1000], ["222222", 0]]) {
        await page.evaluate(([m, id, age]) => sessionStorage.setItem("gitgud.mashup.v1",
            JSON.stringify({m, stage: "starting", gym: id, visits: 1, at: Date.now() - age})), [manifest, id, age]);
        await page.goto(gym);
        assert.equal(await cover(page).count(), 0);
        assert.equal(page.url(), gym);
    }
});

test("manual JSON import and reload recover without a new selection", async t => {
    const page = await editor(t, creator);
    assert.deepEqual(await calls(page), [[], 0]);
    await page.locator('input[type="file"]').setInputFiles({
        name: "mashup.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(manifest))
    });
    await confirm(page).waitFor();
    assert.equal(await page.evaluate(() => document.body.inert), true);
    await page.reload();
    await confirm(page).waitFor();
    assert.deepEqual(await calls(page), [["121F1", "417C"], 0]);
});

test("resume verifies a restored prefix without a duplicate click", async t => {
    const page = await editor(t, url(), {extra: '<script>insert("121F1", "A")</script>'});
    await confirm(page).waitFor();
    assert.deepEqual(await calls(page), [["417C"], 0]);
});

test("a non-editor page stays usable and the next editor recovers the pending manifest", async t => {
    const page = await editor(t, url(), {once: '<body>Sign in to Codeforces</body>'});
    assert.equal(await cover(page).count(), 0);
    assert.equal(await page.evaluate(() => getComputedStyle(document.body).opacity), "1");
    await page.goto(creator);
    await confirm(page).waitFor();
    assert.deepEqual(await calls(page), [["121F1", "417C"], 0]);
});

test("timeout retries only in a fresh editor and can finish", async t => {
    const page = await editor(t, url(), {fixture: "stuck",
        extra: '<script>if (sessionStorage.recover) window.fixture = ""</script>'});
    await page.waitForFunction(() => calls.length === 1);
    await page.evaluate(() => {
        sessionStorage.recover = "yes";
        const later = Date.now() + 21000;
        Date.now = () => later;
    });
    const retry = page.getByText("Reload and retry");
    await retry.waitFor();
    assert.deepEqual(await calls(page), [["121F1"], 0]);
    await retry.click();
    await confirm(page).waitFor();
    assert.deepEqual(await calls(page), [["121F1", "417C"], 0]);
});

test("changed rows cannot be confirmed", async t => {
    const page = await editor(t);
    await confirm(page).waitFor();
    await page.evaluate(() => insert("111Z", "C"));
    await confirm(page).click();
    await page.getByText("Reload and retry").waitFor();
    assert.deepEqual(await calls(page), [["121F1", "417C"], 0]);
});

test("stopping releases the editor, clears pending state and prevents a later add", async t => {
    const page = await editor(t, url(), {fixture: "stuck"});
    await page.waitForFunction(() => calls.length === 1);
    await page.getByText("Stop and reveal page").click();
    assert.equal(await page.evaluate(() => document.body.inert), false);
    assert.deepEqual(await calls(page), [["121F1"], 0]);
    await page.reload();
    assert.equal(await cover(page).count(), 0);
    assert.deepEqual(await calls(page), [[], 0]);
});

for (const fixture of ["wrong", "letter"]) {
    test("unexpected " + fixture + " stops under cover and offers retry", async t => {
        const page = await editor(t, url(), {fixture});
        await page.getByText("Reload and retry").waitFor();
        assert.deepEqual(await calls(page), [["121F1"], 0]);
        assert.doesNotMatch(await cover(page).innerText(), /123X|121F1|417C/);
    });
}

test("invalid or duplicate manifests cannot drive the form", async t => {
    for (const bad of [{...manifest, v: 2}, {...manifest, rating: 1500},
                       {...manifest, problems: [manifest.problems[0], {...manifest.problems[0], letter: "B"}]},
                       {...manifest, problems: manifest.problems.slice().reverse()}]) {
        const page = await editor(t, url(bad));
        assert.deepEqual(await calls(page), [[], 0]);
        assert.equal(page.url(), creator);
        assert.equal(await page.locator("#contestName").inputValue(), "");
    }
});

test("unrelated drafts and existing contests remain alone", async t => {
    const page = await editor(t, url(), {extra: '<script>document.querySelector("#contestName").value = "My draft"</script>'});
    assert.deepEqual(await calls(page), [[], 0]);
    assert.equal(await page.locator("#contestName").inputValue(), "My draft");
    await page.goto("https://codeforces.com/gym/222222");
    assert.equal(await cover(page).count(), 0);
    assert.equal(await page.locator("table.problems").isVisible(), true);
});
