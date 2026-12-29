// Headless browser test of ui.html, driven over the Chrome DevTools Protocol.
//
// No dependencies: needs Node >= 22 (built-in WebSocket) and Chromium/Chrome.
//   node tools/ui_test.mjs [--chrome /usr/bin/chromium] [--screenshots DIR]
//
// Starts its own local server on a free port and never sends OS keystrokes:
// in that server every keyboard backend except "dryrun" is replaced by an
// in-memory fake that only sleeps for each key's hold time (so live progress
// can be tested in real time), and global hotkeys are disabled. Exits
// non-zero on any failure, JavaScript error or console error.

import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const args = process.argv.slice(2);
const opt = (name, def) => {
  const i = args.indexOf(name);
  return i >= 0 ? args[i + 1] : def;
};
const CHROME = opt("--chrome", process.env.CHROME || "chromium");
const SHOTS = opt("--screenshots", null);
const PYTHON = opt("--python", process.env.PYTHON || "python3");

const results = [];
let consoleErrors = [];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function check(name, cond, detail = "") {
  results.push({ name, ok: !!cond, detail });
  console.log(`${cond ? "PASS" : "FAIL"}  ${name}${cond || !detail ? "" : `  -- ${detail}`}`);
}

function startServer() {
  return new Promise((resolveP, reject) => {
    const proc = spawn(PYTHON, ["-c",
      "import sys, time; sys.path.insert(0, '.');\n" +
      "import autotyper, server\n" +
      "from backends import DryRunBackend\n" +
      "class FakeKeyboard:\n" +
      "    name = 'fake'\n" +
      "    def __init__(self): self.keys = 0\n" +
      "    def type_char(self, c, dwell, settle): time.sleep(dwell); self.keys += 1\n" +
      "    def press_key(self, k, dwell): time.sleep(dwell); self.keys += 1\n" +
      "    def press_combo(self, k, dwell, settle): time.sleep(dwell); self.keys += 1\n" +
      "server.create_backend = lambda name: DryRunBackend() if name == 'dryrun' else FakeKeyboard()\n" +
      "autotyper.start_hotkey_listener = lambda *a: None\n" +
      "s = server.create_http_server(port=0)\n" +
      "print(s.server_address[1], flush=True)\n" +
      "s.serve_forever()"], { cwd: ROOT, stdio: ["ignore", "pipe", "inherit"] });
    proc.stdout.once("data", (d) => resolveP({ proc, port: Number(String(d).trim()) }));
    proc.once("exit", (code) => reject(new Error(`server exited ${code}`)));
  });
}

function startChrome() {
  const profile = mkdtempSync(join(tmpdir(), "autotyper-ui-"));
  const proc = spawn(CHROME, [
    "--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`,
    "--no-first-run", "--no-default-browser-check", "--disable-gpu", "about:blank",
  ], { stdio: ["ignore", "ignore", "pipe"] });
  return new Promise((resolveP, reject) => {
    let buf = "";
    proc.stderr.on("data", (d) => {
      buf += d;
      const m = buf.match(/DevTools listening on (ws:\/\/\S+)/);
      if (m) resolveP({ proc, ws: m[1], profile });
    });
    proc.once("exit", (code) => reject(new Error(`chrome exited ${code}: ${buf}`)));
  });
}

class CDP {
  constructor(url) {
    this.ws = new WebSocket(url);
    this.id = 0;
    this.pending = new Map();
    this.handlers = [];
    this.ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { res, rej } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        msg.error ? rej(new Error(JSON.stringify(msg.error))) : res(msg.result);
      } else if (msg.method) {
        for (const h of this.handlers) h(msg);
      }
    };
  }
  open() { return new Promise((r, j) => { this.ws.onopen = r; this.ws.onerror = j; }); }
  send(method, params = {}, sessionId) {
    const id = ++this.id;
    this.ws.send(JSON.stringify({ id, method, params, sessionId }));
    return new Promise((res, rej) => this.pending.set(id, { res, rej }));
  }
}

let cdp, sid;
async function evaluate(expr) {
  const r = await cdp.send("Runtime.evaluate", {
    expression: `(async () => { ${expr} })()`, awaitPromise: true, returnByValue: true,
  }, sid);
  if (r.exceptionDetails) throw new Error(`${r.exceptionDetails.text} ${JSON.stringify(r.exceptionDetails.exception?.description || "")}`);
  return r.result.value;
}
// Evaluate in another tab's session (multi-tab tests).
async function evaluateIn(session, expr) {
  const r = await cdp.send("Runtime.evaluate", {
    expression: `(async () => { ${expr} })()`, awaitPromise: true, returnByValue: true,
  }, session);
  if (r.exceptionDetails) throw new Error(`${r.exceptionDetails.text} ${JSON.stringify(r.exceptionDetails.exception?.description || "")}`);
  return r.result.value;
}
async function waitForIn(session, expr, timeout = 8000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    if (await evaluateIn(session, `return !!(${expr});`)) return true;
    await sleep(50);
  }
  return false;
}
// Like evaluate(), but gives up after `ms` (the page may be stuck in a loop).
async function evaluateWithin(expr, ms) {
  return Promise.race([evaluate(expr), sleep(ms).then(() => { throw new Error(`timed out after ${ms} ms`); })]);
}
async function waitFor(expr, timeout = 8000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    if (await evaluate(`return !!(${expr});`)) return true;
    await sleep(40);
  }
  return false;
}
async function navigate(url) {
  await cdp.send("Page.navigate", { url }, sid);
  await sleep(300);
  return waitFor("window.__behaviourReady", 10000);
}
async function screenshot(name) {
  if (!SHOTS) return;
  mkdirSync(SHOTS, { recursive: true });
  const r = await cdp.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true }, sid);
  writeFileSync(join(SHOTS, `${name}.png`), Buffer.from(r.data, "base64"));
}
async function viewport(width, height) {
  await cdp.send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: width < 600 }, sid);
}

// Page-side helpers injected after each navigation.
const HELPERS = `
  if (!window.__fetchLog) {
    window.__fetchLog = [];
    const realFetch = window.fetch.bind(window);
    window.fetch = (url, opts) => { window.__fetchLog.push(String(url)); return realFetch(url, opts); };
  }
  window.T = {
    count(path) { return window.__fetchLog.filter((u) => u === path).length; },
    setText(text) { const c = document.getElementById("codeInput"); c.value = text; c.dispatchEvent(new Event("input")); },
    estState() { return window.__estimateState(); },
    setField(prefix, name, value) {
      const el = document.getElementById(prefix + "_" + name) || document.getElementById("m_" + name);
      if (!el) throw new Error("no control " + prefix + "_" + name);
      if (el.type === "checkbox") { if (el.checked !== value) el.click(); }
      else { el.value = String(value); el.dispatchEvent(new Event("change", { bubbles: true })); }
    },
    payload() { return window.__buildPayload("x"); },
    async closeDialog(id, value, text) {
      const d = document.getElementById(id);
      for (let i = 0; i < 50 && !d.open; i++) await new Promise((r) => setTimeout(r, 20));
      if (!d.open) throw new Error("dialog not open: " + id);
      if (text !== undefined) document.getElementById("nameInput").value = text;
      const btn = value === "ok" ? d.querySelector("button[value=ok]") : d.querySelector("button[value=cancel]");
      btn.click();
      await new Promise((r) => setTimeout(r, 30));
    },
  };
  return true;
`;

async function main() {
  const { proc: server, port } = await startServer();
  const chrome = await startChrome();
  const base = `http://127.0.0.1:${port}/`;
  try {
    cdp = new CDP(chrome.ws);
    await cdp.open();
    const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
    ({ sessionId: sid } = await cdp.send("Target.attachToTarget", { targetId, flatten: true }));
    cdp.handlers.push((m) => {
      if (m.sessionId !== sid) return;
      if (m.method === "Runtime.exceptionThrown") consoleErrors.push(`exception: ${m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text}`);
      if (m.method === "Runtime.consoleAPICalled" && m.params.type === "error") consoleErrors.push(`console.error: ${m.params.args.map((a) => a.value ?? a.description).join(" ")}`);
      if (m.method === "Log.entryAdded" && m.params.entry.level === "error") {
        // 400 responses are expected: the tests deliberately submit invalid profiles.
        // 409 too: a start cancelled by Stop, and estimates replaced by newer ones.
        const expected400 = m.params.entry.source === "network" && /status of (400|409)/.test(m.params.entry.text);
        if (!expected400) consoleErrors.push(`log: ${m.params.entry.text}`);
      }
    });
    for (const d of ["Runtime.enable", "Page.enable", "Log.enable"]) await cdp.send(d, {}, sid);
    await viewport(1280, 900);

    check("page loads and behaviour section initialises", await navigate(base));
    await evaluate(HELPERS);
    const schema = await evaluate(`return await (await fetch("/pacing/schema")).json();`);

    // --- profiles listed, defaults ---
    const opts = await evaluate(`return [...document.querySelectorAll("#profileSelect option")].map(o => o.value);`);
    check("9 built-in profiles listed", opts.length === 9 && opts.includes("classic") && opts.includes("remote_safe"), opts.join(","));
    check("default profile is Natural Balanced", (await evaluate(`return T.payload().typing_profile;`)) === "natural_balanced");

    // --- every control changes the matching payload field ---
    await evaluate(`document.getElementById("mode").value = "raw"; document.getElementById("mode").dispatchEvent(new Event("change"));`);
    let controlFailures = [];
    for (const f of schema.fields) {
      // Turn the feature's parent on first so the control is enabled.
      if (f.depends_on) await evaluate(`T.setField("a", ${JSON.stringify(f.depends_on)}, true);`);
      if (f.name.startsWith("typo_")) await evaluate(`for (const k of ["typo_substitution", "typo_repetition", "typo_transposition"]) T.setField("a", k, true);`);
      await evaluate(`T.setField("a", "enabled", true);`);
      let target;
      if (f.kind === "bool") target = !(await evaluate(`return T.payload().pacing[${JSON.stringify(f.name)}];`));
      else if (f.kind === "enum") target = f.choices.find((c) => c !== f.default);
      else {
        // A value inside range that also keeps ordered pairs valid.
        const span = f.max - f.min;
        target = f.kind === "int" ? Math.round(f.min + span * 0.37) : Number((f.min + span * 0.37).toFixed(3));
        if (f.step && f.kind !== "int") target = Math.round(target / f.step) * f.step;
        target = Number(target.toFixed(4));
      }
      const prefix = await evaluate(`return document.getElementById("a_${f.name}") ? "a" : "m";`);
      const disabled = await evaluate(`return document.getElementById("${prefix}_${f.name}").disabled;`);
      if (disabled) { controlFailures.push(`${f.name}: disabled`); continue; }
      await evaluate(`T.setField("${prefix}", ${JSON.stringify(f.name)}, ${JSON.stringify(target)});`);
      const got = await evaluate(`return T.payload().pacing[${JSON.stringify(f.name)}];`);
      const ok = typeof target === "number" ? Math.abs(got - target) < 1e-6 : got === target;
      if (!ok) controlFailures.push(`${f.name}: set ${target}, payload ${got}`);
      const shown = await evaluate(`const c = document.querySelector('[data-field="${f.name}"]'); const v = c.querySelector('.ctl-val'); const i = c.querySelector('input, select'); return v.hidden ? (i.type === "checkbox" ? c.querySelector('.switch span').textContent : i.value) : v.textContent;`);
      if (!shown) controlFailures.push(`${f.name}: no visible value`);
    }
    check(`all ${schema.fields.length} settings controls update the request payload`, controlFailures.length === 0, controlFailures.join("; "));

    // The server must accept whatever the UI now sends (constraint handling).
    let res = await evaluate(`const r = await fetch("/preview", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({...T.payload(), code: "abc def", stats_only: true})}); return [r.status, await r.json()];`);
    check("payload after editing every control is valid server-side", res[0] === 200, JSON.stringify(res[1].details || res[1].error || ""));

    // --- main and advanced controls stay in sync; slider <-> number ---
    await evaluate(`const r = document.querySelector('#mainControls [data-field="burst_speed"] input[type=range]'); r.value = "1.5"; r.dispatchEvent(new Event("input"));`);
    const sync = await evaluate(`return [document.getElementById("m_burst_speed").value, document.getElementById("a_burst_speed").value, document.querySelector('#advancedBody [data-field="burst_speed"] input[type=range]').value, T.payload().pacing.burst_speed];`);
    check("slider, number input and duplicate controls stay in sync", sync[0] === "1.5" && sync[1] === "1.5" && sync[2] === "1.5" && sync[3] === 1.5, sync.join(","));
    await evaluate(`T.setField("a", "mistakes_enabled", true); T.setField("a", "typo_substitution", true); T.setField("a", "typo_repetition", false); T.setField("a", "typo_transposition", false); T.setField("a", "typo_substitution", false);`);
    check("turning off the last mistake type is prevented", await evaluate(`return T.payload().pacing.typo_substitution === true;`));

    // --- invalid numeric input ---
    await evaluate(`const el = document.getElementById("a_thinking_frequency"); el.value = "abc"; el.dispatchEvent(new Event("change"));`);
    const afterBad = await evaluate(`return [document.getElementById("a_thinking_frequency").value, T.payload().pacing.thinking_frequency];`);
    check("non-numeric input is rejected and reverted", afterBad[0] !== "abc" && typeof afterBad[1] === "number", afterBad.join(","));
    await evaluate(`T.setField("a", "mistake_rate", 5);`);
    check("out-of-range input is clamped to the maximum", (await evaluate(`return T.payload().pacing.mistake_rate;`)) === 0.2);
    await evaluate(`T.setField("a", "thinking_min_ms", 9000); T.setField("a", "thinking_max_ms", 600);`);
    const pair = await evaluate(`const p = T.payload().pacing; return [p.thinking_min_ms, p.thinking_max_ms];`);
    check("reversed min/max is prevented", pair[0] <= pair[1], pair.join(","));

    // --- dependent controls ---
    await evaluate(`T.setField("a", "burst_enabled", false);`);
    check("dependent controls disabled when feature is off", await evaluate(`return document.getElementById("m_burst_speed").disabled && document.getElementById("a_burst_max_chars").disabled;`));
    await evaluate(`T.setField("a", "burst_enabled", true);`);
    await evaluate(`T.setField("m", "enabled", false);`);
    check("master switch disables all other controls", await evaluate(`return document.getElementById("m_strength").disabled && document.getElementById("a_timing_variation").disabled && !document.getElementById("m_enabled").disabled;`));
    check("master switch maps to natural_pacing", (await evaluate(`return T.payload().natural_pacing;`)) === false);
    await evaluate(`T.setField("m", "enabled", true);`);
    await evaluate(`document.getElementById("mode").value = "vscode"; document.getElementById("mode").dispatchEvent(new Event("change"));`);
    check("mistake simulation disabled in Smart mode", await evaluate(`return document.getElementById("m_mistakes_enabled").disabled && document.getElementById("a_mistake_rate").disabled;`));
    await evaluate(`document.getElementById("mode").value = "raw"; document.getElementById("mode").dispatchEvent(new Event("change"));`);
    check("mistake simulation available in Raw mode", await evaluate(`return !document.getElementById("m_mistakes_enabled").disabled;`));

    // --- profile selection & reset ---
    await evaluate(`const s = document.getElementById("profileSelect"); s.value = "fast_programmer"; s.dispatchEvent(new Event("change"));`);
    // We had unsaved changes, so a discard confirmation appears.
    await evaluate(`await T.closeDialog("confirmDialog", "ok");`);
    let p = await evaluate(`return T.payload();`);
    check("selecting a preset populates its settings", p.typing_profile === "fast_programmer" && p.pacing.burst_speed === 1.6 && p.pacing.keyword_speed === 1.35, JSON.stringify([p.typing_profile, p.pacing.burst_speed]));
    await evaluate(`T.setField("m", "thinking_frequency", 0.5);`);
    check("editing marks the profile as modified", await evaluate(`return !!document.querySelector("#profileNote .modified") && !document.getElementById("profReset").disabled;`));
    await evaluate(`document.getElementById("profReset").click();`);
    check("Reset restores preset values", (await evaluate(`return T.payload().pacing.thinking_frequency;`)) === 0.12);
    await evaluate(`T.setField("m", "strength", 0.4); document.querySelector('#mainControls [data-field="strength"] .reset-btn').click();`);
    check("per-control reset button works", (await evaluate(`return T.payload().pacing.strength;`)) === 1);

    // --- classic ---
    await evaluate(`const s = document.getElementById("profileSelect"); s.value = "classic"; s.dispatchEvent(new Event("change"));`);
    p = await evaluate(`return T.payload();`);
    check("Classic sends no pacing object and disables advanced controls", p.typing_profile === "classic" && p.pacing === undefined && await evaluate(`return document.getElementById("a_timing_variation").disabled;`));

    // --- save / rename / duplicate / delete ---
    await evaluate(`const s = document.getElementById("profileSelect"); s.value = "careful_programmer"; s.dispatchEvent(new Event("change"));`);
    await evaluate(`T.setField("m", "burst_speed", 2.2);`);
    await evaluate(`document.getElementById("profSave").click(); await T.closeDialog("nameDialog", "ok", "UI Test Profile");`);
    let sel = await evaluate(`return [document.getElementById("profileSelect").value, document.getElementById("profileSelect").selectedOptions[0].textContent];`);
    check("Save creates a custom profile", sel[0].startsWith("user:") && sel[1] === "UI Test Profile", sel.join(","));
    await evaluate(`document.getElementById("nameInput").value = "";`);
    await evaluate(`document.getElementById("profRename").click(); await T.closeDialog("nameDialog", "ok", "Renamed Profile");`);
    sel = await evaluate(`return document.getElementById("profileSelect").selectedOptions[0].textContent;`);
    check("Rename works", sel === "Renamed Profile", sel);
    await evaluate(`document.getElementById("profRename").click(); await T.closeDialog("nameDialog", "ok", "   ");`);
    check("empty profile name is rejected", await evaluate(`const d = document.getElementById("nameDialog"); const open = d.open; if (open) d.close("cancel"); return open && document.getElementById("nameDialogError").textContent.length > 0;`));
    await evaluate(`document.getElementById("profDuplicate").click(); await T.closeDialog("nameDialog", "ok", "Dup Profile");`);
    const count = await evaluate(`return document.querySelectorAll("#profileSelect optgroup[label='My profiles'] option").length;`);
    check("Duplicate creates a second custom profile", count === 2, String(count));
    await evaluate(`document.getElementById("profDelete").click(); await T.closeDialog("confirmDialog", "ok");`);
    const count2 = await evaluate(`return document.querySelectorAll("#profileSelect optgroup[label='My profiles'] option").length;`);
    check("Delete removes the custom profile", count2 === 1, String(count2));

    // select the saved one and change a setting, then reload
    const hasRenamed = await waitFor(`[...document.getElementById("profileSelect").options].some(o => o.textContent === "Renamed Profile")`, 3000);
    check("renamed profile remains after deleting the duplicate", hasRenamed,
          JSON.stringify(await evaluate(`return [...document.getElementById("profileSelect").options].map(o => o.textContent);`)));
    if (!hasRenamed) throw new Error("cannot continue without the saved profile");
    await evaluate(`const s = document.getElementById("profileSelect"); s.value = [...s.options].find(o => o.textContent === "Renamed Profile").value; s.dispatchEvent(new Event("change"));`);
    await evaluate(`document.getElementById("codeInput").value = "SECRET_CODE_TOKEN = 42"; document.getElementById("codeInput").dispatchEvent(new Event("input"));`);
    await sleep(400);
    await navigate(base);
    await evaluate(HELPERS);
    sel = await evaluate(`return [document.getElementById("profileSelect").selectedOptions[0].textContent, T.payload().pacing.burst_speed];`);
    check("custom profile and last selection persist after reload", sel[0] === "Renamed Profile" && sel[1] === 2.2, sel.join(","));
    check("pasted code is never stored in localStorage", await evaluate(`return !Object.keys(localStorage).some(k => (localStorage.getItem(k) || "").includes("SECRET_CODE_TOKEN"));`));

    // --- export / import ---
    await evaluate(`document.getElementById("profExport").click();`);
    const exported = await evaluate(`return window.__lastExport;`);
    check("Export produces a versioned profile document", exported && exported.format === "code-autotyper-profile" && exported.schema_version === 1 && exported.settings.burst_speed === 2.2 && !("code" in exported));
    const imported = await evaluate(`const doc = {...window.__lastExport, name: "Imported One"}; return await window.__importProfileText(JSON.stringify(doc));`);
    sel = await evaluate(`return [document.getElementById("profileSelect").selectedOptions[0].textContent, T.payload().pacing.burst_speed];`);
    check("Import adds and selects the profile", imported === true && sel[0] === "Imported One" && sel[1] === 2.2, sel.join(","));
    const badJson = await evaluate(`const ok = await window.__importProfileText("{not json"); return [ok, document.getElementById("behaviourMsg").className, document.getElementById("behaviourMsg").textContent];`);
    check("malformed JSON import shows an error", badJson[0] === false && badJson[1].includes("error"), badJson[2]);
    const badVer = await evaluate(`const ok = await window.__importProfileText(JSON.stringify({format: "code-autotyper-profile", schema_version: 99, name: "x", settings: {}})); return [ok, document.getElementById("behaviourMsg").textContent];`);
    check("incompatible profile version is rejected", badVer[0] === false && /schema version/.test(badVer[1]), badVer[1]);

    // --- estimate ---
    await evaluate(`const s = document.getElementById("profileSelect"); s.value = "natural_balanced"; s.dispatchEvent(new Event("change"));`);
    await evaluate(`document.getElementById("codeInput").value = "int main() {\\n    return 0;\\n}\\n"; document.getElementById("codeInput").dispatchEvent(new Event("input"));`);
    check("estimate updates from the server plan", await waitFor(`document.getElementById("estimateText").textContent.includes("Predicted")`));
    const est1 = await evaluate(`return document.getElementById("estimateText").textContent;`);
    await evaluate(`document.getElementById("wpm").value = "40"; document.getElementById("wpm").dispatchEvent(new Event("input"));`);
    await waitFor(`document.getElementById("estimateText").textContent !== ${JSON.stringify(est1)}`);
    const est2 = await evaluate(`return document.getElementById("estimateText").textContent;`);
    check("estimate reacts to WPM changes", est1 !== est2, `${est1} | ${est2}`);
    await evaluate(`document.getElementById("wpm").value = "95"; document.getElementById("wpm").dispatchEvent(new Event("input"));`);

    // --- preview: instant, exact output (Raw mode: the mode is not remembered across reloads) ---
    await evaluate(`document.getElementById("mode").value = "raw"; document.getElementById("mode").dispatchEvent(new Event("change"));`);
    const code = "for (int i = 0; i < n; i++) {\n    total += values[i];\n}\nreturn total;\n";
    await evaluate(`document.getElementById("codeInput").value = ${JSON.stringify(code)}; document.getElementById("codeInput").dispatchEvent(new Event("input"));`);
    await evaluate(`T.setField("m", "mistakes_enabled", true); T.setField("a", "mistake_rate", 0.2);`);
    await evaluate(`document.getElementById("pvSpeed").value = "instant"; document.getElementById("pvPlay").click();`);
    await waitFor(`document.getElementById("pvStatus").textContent.includes("finished")`);
    const out = await evaluate(`return [document.getElementById("pvText").textContent + document.getElementById("pvTypo").textContent, window.__lastPreview.stats.corrections];`);
    check("instant preview shows exactly the intended text (mistakes on)", out[0] === code, JSON.stringify(out[0]));
    check("preview plan includes simulated corrections", out[1] > 0, String(out[1]));
    const stats = await evaluate(`return [...document.querySelectorAll("#pvStats .pv-stat .k")].map(e => e.textContent);`);
    check("preview statistics are shown", ["Target WPM", "Predicted effective WPM", "Predicted duration", "Characters", "Thinking pauses", "Corrections", "Total pause time"].every((k) => stats.includes(k)), stats.join(","));

    // --- preview: corrections visible while playing, pause/resume/stop ---
    await evaluate(`T.setField("a", "mistake_rate", 0.2); T.setField("a", "immediate_correction", 0);`);
    await evaluate(`document.getElementById("pvSpeed").value = "10"; document.getElementById("pvSource").value = "prose"; document.getElementById("pvPlay").click();`);
    let sawTypo = false, sawCursor = false;
    for (let i = 0; i < 400 && !sawTypo; i++) {
      sawTypo = await evaluate(`return document.getElementById("pvTypo").textContent.length > 0;`);
      sawCursor = sawCursor || await evaluate(`return getComputedStyle(document.querySelector("#pvOut .cursor")).animationName === "blink";`);
      await sleep(15);
    }
    check("typos are displayed before being corrected", sawTypo);
    check("blinking cursor is shown", sawCursor);
    await evaluate(`document.getElementById("pvPause").click();`);
    const pos1 = await evaluate(`return document.getElementById("pvText").textContent.length;`);
    await sleep(400);
    const pos2 = await evaluate(`return document.getElementById("pvText").textContent.length;`);
    check("preview pause stops progress", pos1 === pos2 && await evaluate(`return !document.getElementById("pvResume").disabled;`), `${pos1} vs ${pos2}`);
    await evaluate(`document.getElementById("pvResume").click();`);
    await sleep(500);
    const pos3 = await evaluate(`return document.getElementById("pvText").textContent.length;`);
    check("preview resume continues", pos3 > pos2, `${pos2} -> ${pos3}`);
    await evaluate(`document.getElementById("pvStop").click();`);
    check("preview stop", await evaluate(`return document.getElementById("pvStatus").textContent.includes("stopped") && document.getElementById("pvStop").disabled;`));
    await evaluate(`document.getElementById("pvSpeed").value = "instant"; document.getElementById("pvRestart").click();`);
    await waitFor(`document.getElementById("pvStatus").textContent.includes("finished")`);
    const prose = await evaluate(`return document.getElementById("pvText").textContent;`);
    check("preview restart replays to the full sample", prose.startsWith("Typing is rarely") && prose.endsWith("unusual ones.\n"), JSON.stringify(prose.slice(-30)));
    check("timing graph drawn", await evaluate(`const c = document.getElementById("ikiGraph"); const d = c.getContext("2d").getImageData(0, 0, c.width, c.height).data; return d.some((v, i) => i % 4 === 3 && v > 0);`));
    await screenshot("preview");

    // --- start a dry-run job through the UI (no keystrokes) ---
    await evaluate(`T.setField("m", "mistakes_enabled", false);`);
    await evaluate(`const b = document.getElementById("backend"); const o = document.createElement("option"); o.value = "dryrun"; o.textContent = "Dry run (test)"; b.appendChild(o); b.value = "dryrun"; document.getElementById("countdown").value = "0";`);
    await sleep(500);
    await evaluate(`document.getElementById("startBtn").click();`);
    check("dry-run job starts from the UI and reports the prediction without a fake measurement", await waitFor(`document.getElementById("statusText").textContent.includes("Dry run completed") && document.getElementById("statusText").textContent.includes("was predicted")`, 10000), await evaluate(`return document.getElementById("statusText").textContent;`));
    const st = await evaluate(`return window.__lastStart;`);
    check("start response carries the plan seed and profile", st && st.plan && st.plan.profile === "natural_balanced" && Number.isInteger(st.plan.seed));


    // =================================================================
    // Audit regression tests (profile names, request ordering, job
    // lifecycle in the browser) and the duration estimate panel.
    // =================================================================

    // --- BUG 4: unique profile names always terminate ---
    const sixty = "a".repeat(60);
    let dupResult;
    try {
      dupResult = await evaluateWithin(`
        const doc = {...window.__lastExport, name: ${JSON.stringify(sixty)}};
        const a = await window.__importProfileText(JSON.stringify(doc));
        const b = await window.__importProfileText(JSON.stringify(doc));
        const names = Object.values(window.__profileStore().profiles).map((p) => p.name);
        return [a, b, names.filter((n) => n.startsWith("aaaa"))];`, 8000);
    } catch (e) { dupResult = [false, false, [String(e.message)]]; }
    check("importing a duplicate 60-character name terminates with a unique name",
      dupResult[0] && dupResult[1] && dupResult[2].length === 2 && dupResult[2].includes(sixty) && dupResult[2].some((n) => n.length === 60 && n.endsWith(" (2)")),
      JSON.stringify(dupResult[2]));
    const lens = await evaluate(`
      const st = window.__profileStore();
      const saved = st.profiles; const out = [];
      for (let len = 55; len <= 60; len++) {
        const base = "b".repeat(len);
        st.profiles = { x: { name: base } };
        const u = window.__uniqueName(base);
        out.push([len, u.length, u.endsWith(" (2)"), u !== base]);
      }
      st.profiles = saved;
      return out;`);
    check("55-60 character duplicates keep the full suffix within 60 characters",
      lens.every(([, l, suf, diff]) => l <= 60 && suf && diff), JSON.stringify(lens));
    const multi = await evaluate(`
      const st = window.__profileStore(); const saved = st.profiles;
      st.profiles = {};
      const base = "c".repeat(60); const made = [];
      for (let i = 0; i < 14; i++) { const n = window.__uniqueName(base); made.push(n); st.profiles["p" + i] = { name: n }; }
      st.profiles = saved;
      return made;`);
    check("many duplicates get distinct names with multi-digit suffixes",
      new Set(multi).size === 14 && multi.every((n) => n.length <= 60) && multi[13].endsWith(" (14)") && multi[9].endsWith(" (10)"), multi.slice(8).join(" | "));
    const uni = await evaluate(`
      const st = window.__profileStore(); const saved = st.profiles;
      const base = "😀".repeat(30);   // 60 UTF-16 units
      st.profiles = { x: { name: base } };
      const u = window.__uniqueName(base);
      st.profiles = saved;
      const lone = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(^|[^\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(u);
      return [u, u.length, lone];`);
    check("Unicode (emoji) names are shortened without splitting characters", uni[1] <= 60 && !uni[2] && uni[0].endsWith(" (2)"), JSON.stringify(uni));
    const big = await evaluate(`
      const st = window.__profileStore(); const saved = st.profiles;
      st.profiles = { base: { name: "x" } };
      for (let i = 2; i <= 3000; i++) st.profiles["p" + i] = { name: "x (" + i + ")" };
      const t0 = performance.now(); const u = window.__uniqueName("x"); const ms = performance.now() - t0;
      st.profiles = saved;
      return [u, ms];`);
    check("unique name among 3,000 duplicates is found quickly", big[0] === "x (3001)" && big[1] < 500, JSON.stringify(big));
    // Rename to an existing name, through the dialog.
    await evaluate(`document.getElementById("profDuplicate").click();`);
    await evaluate(`await T.closeDialog("nameDialog", "ok", "Rename Target");`);
    await evaluate(`document.getElementById("profDuplicate").click();`);
    await evaluate(`await T.closeDialog("nameDialog", "ok", "Second Profile");`);
    await evaluate(`document.getElementById("profRename").click();`);
    await evaluate(`await T.closeDialog("nameDialog", "ok", "Rename Target");`);
    const renamed = await evaluate(`return [document.getElementById("profileSelect").selectedOptions[0].textContent, document.getElementById("behaviourMsg").textContent];`);
    check("renaming to an existing name picks a free name and says so", renamed[0] === "Rename Target (2)" && renamed[1].includes("already used"), JSON.stringify(renamed));
    await evaluate(`document.getElementById("profRename").click();`);
    await evaluate(`await T.closeDialog("nameDialog", "ok", "Rename Target (2)");`);
    check("renaming a profile to its own name keeps it", (await evaluate(`return document.getElementById("profileSelect").selectedOptions[0].textContent;`)) === "Rename Target (2)");
    await evaluate(`const s = document.getElementById("profileSelect"); s.value = "natural_balanced"; s.dispatchEvent(new Event("change"));`);
    await sleep(100);
    if (await evaluate(`return document.getElementById("confirmDialog").open;`)) await evaluate(`await T.closeDialog("confirmDialog", "ok");`);

    // --- review: dwell settings stay consistent ---
    await evaluate(`T.setField("a", "dwell_mean_ms", 40); T.setField("a", "dwell_max_ms", 30);`);
    let dw = await evaluate(`const p = T.payload().pacing; return [p.dwell_mean_ms, p.dwell_min_ms, p.dwell_max_ms];`);
    const dwOk1 = dw[0] === 30 && dw[2] === 30;
    await evaluate(`T.setField("a", "dwell_min_ms", 35);`);
    dw = await evaluate(`const p = T.payload().pacing; return [p.dwell_mean_ms, p.dwell_min_ms, p.dwell_max_ms];`);
    const valid = await evaluate(`const r = await fetch("/pacing/validate", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({typing_profile: "custom", pacing: T.payload().pacing})}); return r.status;`);
    check("changing hold-time min/max after a custom mean keeps the settings valid", dwOk1 && dw[0] >= dw[1] && dw[0] <= dw[2] && valid === 200, JSON.stringify([dw, valid]));
    await evaluate(`document.getElementById("profReset").click();`);

    // --- review: settings that apply with natural timing off stay editable ---
    await evaluate(`T.setField("m", "enabled", false);`);
    const offState = await evaluate(`return ["a_min_delay_ms", "a_max_delay_ms", "a_dwell_min_ms", "a_dwell_max_ms", "a_dwell_mean_ms", "a_modifier_dwell_factor", "m_wpm_mode", "a_timing_variation", "m_strength"].map((id) => document.getElementById(id).disabled);`);
    check("with natural timing off, only settings that still apply are editable",
      offState.slice(0, 7).every((d) => !d) && offState[7] && offState[8], JSON.stringify(offState));
    await evaluate(`T.setField("m", "enabled", true);`);

    // --- estimate panel: content, countdown, breakdown ---
    await evaluate(`document.getElementById("backend").value = "dryrun"; document.getElementById("mode").value = "raw"; document.getElementById("mode").dispatchEvent(new Event("change")); document.getElementById("countdown").value = "10"; document.getElementById("countdown").dispatchEvent(new Event("input"));`);
    const sampleCode = "def total(values):\n    s = 0\n    for v in values:\n        s += v\n    return s\n";
    await evaluate(`T.setText(${JSON.stringify(sampleCode)});`);
    check("pasting text recalculates the estimate automatically", await waitFor(`T.estState().state === "fresh" && T.estState().chars === ${sampleCode.length}`));
    const panel = await evaluate(`
      const e = T.estState();
      const rows = Object.fromEntries([...document.querySelectorAll("#estGrid > div")].map((d) => [d.dataset.stat, d.querySelector("dd").textContent]));
      return { total: document.getElementById("estTotal").textContent, finish: document.getElementById("estFinish").textContent,
               rows, expectTotal: window.__fmtDuration(e.estimated + 10), expectTyping: window.__fmtDuration(e.estimated) };`);
    check("panel shows total completion time = typing + countdown, prominently",
      panel.total === panel.expectTotal && panel.rows["Estimated typing time"] === panel.expectTyping && panel.rows["Countdown"] === "10s", JSON.stringify(panel));
    check("panel shows characters, lines, target and predicted WPM",
      panel.rows["Characters · lines"] === `${sampleCode.length} · ${sampleCode.split("\n").length}` && /^95 \(base\)$/.test(panel.rows["Target WPM"]) && /^\d+\.\d$/.test(panel.rows["Predicted effective WPM"]), JSON.stringify(panel.rows));
    check("panel shows the expected local finish time", /Expected finish if started now: \d{1,2}:\d{2}:\d{2}/.test(panel.finish), panel.finish);
    const bd = await evaluate(`
      document.getElementById("estDetails").open = true;
      const e = T.estState();
      const sum = Object.values(e.breakdown).reduce((a, b) => a + b, 0);
      const labels = [...document.querySelectorAll("#estBreakdown tr td:first-child")].map((t) => t.textContent);
      return [sum, e.estimated, labels];`);
    check("duration breakdown has every category and sums to the total",
      Math.abs(bd[0] - bd[1]) < 0.01 && ["Active typing (key gaps and holds)", "Thinking pauses", "Burst recovery pauses", "Contextual pauses", "Mistake corrections", "Newlines and editor helpers", "Shift and modifier settle", "Total completion time"].every((l) => bd[2].includes(l)), JSON.stringify(bd));
    const nPrev = await evaluate(`return T.count("/preview");`);
    await evaluate(`document.getElementById("countdown").value = "25"; document.getElementById("countdown").dispatchEvent(new Event("input"));`);
    await sleep(500);
    const cdPanel = await evaluate(`const e = T.estState(); return [document.getElementById("estTotal").textContent, window.__fmtDuration(e.estimated + 25), T.count("/preview")];`);
    check("countdown change updates the totals without replanning", cdPanel[0] === cdPanel[1] && cdPanel[2] === nPrev, JSON.stringify([cdPanel, nPrev]));

    // --- every duration-affecting change recalculates ---
    const triggers = [
      ["manual edit", `T.setText(document.getElementById("codeInput").value + "x = 1\\n");`],
      ["Tab key in the editor", `const c = document.getElementById("codeInput"); c.focus(); c.selectionStart = c.selectionEnd = c.value.length; c.dispatchEvent(new KeyboardEvent("keydown", {key: "Tab", bubbles: true, cancelable: true}));`],
      ["WPM", `document.getElementById("wpm").value = "70"; document.getElementById("wpm").dispatchEvent(new Event("input"));`],
      ["profile", `const s = document.getElementById("profileSelect"); s.value = "careful_programmer"; s.dispatchEvent(new Event("change"));`],
      ["timing parameter", `T.setField("a", "thinking_frequency", 0.6);`],
      ["mistake settings", `T.setField("m", "mistakes_enabled", true);`],
      ["mistake rate", `T.setField("a", "mistake_rate", 0.1);`],
      ["newline delay", `document.getElementById("newlineMs").value = "300"; document.getElementById("newlineMs").dispatchEvent(new Event("input"));`],
      ["Raw/Smart mode", `document.getElementById("mode").value = "vscode"; document.getElementById("mode").dispatchEvent(new Event("change"));`],
      ["editor option", `document.getElementById("clearIndent").click();`],
    ];
    const trigFail = [];
    for (const [name, js] of triggers) {
      const before = await evaluate(`return [T.count("/preview"), T.estState().plan_id];`);
      await evaluate(js);
      const ok = await waitFor(`T.count("/preview") > ${before[0]} && T.estState().state === "fresh" && T.estState().plan_id !== ${JSON.stringify(before[1])}`, 5000);
      if (!ok) trigFail.push(name);
      if (name === "profile" && await evaluate(`return document.getElementById("confirmDialog").open;`)) await evaluate(`await T.closeDialog("confirmDialog", "ok");`);
    }
    check("estimate recalculates after every duration-affecting change (incl. Tab key)", trigFail.length === 0, trigFail.join(", "));
    await evaluate(`document.getElementById("clearIndent").click(); document.getElementById("mode").value = "raw"; document.getElementById("mode").dispatchEvent(new Event("change")); const s = document.getElementById("profileSelect"); s.value = "natural_balanced"; s.dispatchEvent(new Event("change"));`);
    await sleep(100);
    if (await evaluate(`return document.getElementById("confirmDialog").open;`)) await evaluate(`await T.closeDialog("confirmDialog", "ok");`);
    await evaluate(`document.getElementById("wpm").value = "95"; document.getElementById("wpm").dispatchEvent(new Event("input")); document.getElementById("newlineMs").value = "160"; document.getElementById("newlineMs").dispatchEvent(new Event("input"));`);
    await waitFor(`T.estState().state === "fresh"`);

    // File open and drag-and-drop.
    await evaluate(`
      const dt = new DataTransfer(); dt.items.add(new File(["print('from file')\\n"], "f.py", {type: "text/plain"}));
      const fi = document.getElementById("fileInput"); fi.files = dt.files; fi.dispatchEvent(new Event("change"));`);
    check("opening a file recalculates the estimate", await waitFor(`T.estState().state === "fresh" && T.estState().chars === "print('from file')\\n".length`));
    await evaluate(`
      const dt = new DataTransfer(); dt.items.add(new File(["dropped = True\\n"], "d.py", {type: "text/plain"}));
      document.getElementById("codeInput").dispatchEvent(new DragEvent("drop", {dataTransfer: dt, bubbles: true, cancelable: true}));`);
    check("dropping a file recalculates the estimate", await waitFor(`T.estState().state === "fresh" && T.estState().chars === "dropped = True\\n".length`));
    await evaluate(`document.getElementById("clearBtn").click();`);
    check("clearing the text clears the estimate", await waitFor(`T.estState().state === "empty" && document.getElementById("estTotal").textContent === "—"`));

    // Short and long jobs.
    await evaluate(`document.getElementById("countdown").value = "0"; document.getElementById("countdown").dispatchEvent(new Event("input")); T.setText("a");`);
    await waitFor(`T.estState().state === "fresh" && T.estState().chars === 1`);
    const shortTotal = await evaluate(`return document.getElementById("estTotal").textContent;`);
    check("a one-character job does not show a misleading 0s", shortTotal !== "0s" && /^(<0\.01s|0\.\d\ds)$/.test(shortTotal), shortTotal);
    await evaluate(`document.getElementById("wpm").value = "25"; document.getElementById("wpm").dispatchEvent(new Event("input")); T.setText("word ".repeat(12000));`);
    await waitFor(`T.estState().state === "fresh" && T.estState().chars === 60000`, 15000);
    const longTotal = await evaluate(`return document.getElementById("estTotal").textContent;`);
    check("long jobs are shown in hours, minutes and seconds", /^\d+h \d\dm \d\ds$/.test(longTotal), longTotal);
    await screenshot("estimate-panel");

    // --- review: stale estimates, debouncing and duplicate requests ---
    const n0 = await evaluate(`return T.count("/preview");`);
    await evaluate(`for (let i = 0; i < 10; i++) T.setText("burst " + i);`);
    await waitFor(`T.estState().state === "fresh" && T.estState().chars === "burst 9".length`);
    const n1 = await evaluate(`return T.count("/preview");`);
    check("ten quick edits produce a single estimate request", n1 - n0 === 1, String(n1 - n0));
    await evaluate(`document.getElementById("wpm").value = "25"; document.getElementById("wpm").dispatchEvent(new Event("input"));`);
    await sleep(700);
    check("an unchanged request is not sent again", (await evaluate(`return T.count("/preview");`)) === n1);
    // A slow estimate (large text) must not overwrite a newer, quick one.
    await evaluate(`document.getElementById("wpm").value = "95"; document.getElementById("wpm").dispatchEvent(new Event("input")); T.setText("let value = compute(a, b) + 1;\\n".repeat(9000));`);
    await waitFor(`T.estState().inflight`, 5000);
    await evaluate(`T.setText("tiny");`);
    let staleSeen = false;
    for (let i = 0; i < 60; i++) {
      const st = await evaluate(`return T.estState();`);
      if (st.state === "fresh" && st.chars !== 4) staleSeen = true;
      await sleep(50);
    }
    const finalEst = await evaluate(`return T.estState();`);
    check("a slow, older estimate never replaces a newer one", !staleSeen && finalEst.state === "fresh" && finalEst.chars === 4, JSON.stringify(finalEst));
    const markedStale = await evaluate(`
      document.getElementById("wpm").value = "60"; document.getElementById("wpm").dispatchEvent(new Event("input"));
      return [T.estState().state, document.getElementById("estBadge").textContent, document.getElementById("estPanel").classList.contains("is-stale")];`);
    check("an estimate is marked outdated the moment the input changes", markedStale[0] === "outdated" && markedStale[1] === "outdated" && markedStale[2], JSON.stringify(markedStale));
    await waitFor(`T.estState().state === "fresh"`);

    // --- review: preview request ordering and Stop while pending ---
    await evaluate(`document.getElementById("pvSpeed").value = "instant"; document.getElementById("pvSource").value = "input"; T.setText("x = 1  # long\\n".repeat(12000)); document.getElementById("pvPlay").click();`);
    await sleep(60);
    await evaluate(`document.getElementById("pvSource").value = "prose"; document.getElementById("pvPlay").click();`);
    await waitFor(`document.getElementById("pvStatus").textContent.includes("finished")`, 10000);
    await sleep(1500);
    const pvOrder = await evaluate(`return document.getElementById("pvText").textContent.slice(0, 16);`);
    check("an older preview request never replaces a newer one", pvOrder === "Typing is rarely", JSON.stringify(pvOrder));
    await evaluate(`document.getElementById("pvSource").value = "input"; document.getElementById("pvSpeed").value = "1"; document.getElementById("pvPlay").click();`);
    await sleep(40);
    const stopEnabled = await evaluate(`return !document.getElementById("pvStop").disabled;`);
    await evaluate(`document.getElementById("pvStop").click();`);
    await sleep(2500);
    const pvAfterStop = await evaluate(`return [document.getElementById("pvStatus").textContent, document.getElementById("pvPause").disabled];`);
    check("Stop while a preview is still being planned cancels it", stopEnabled && /stopped|cancelled/.test(pvAfterStop[0]) && pvAfterStop[1], JSON.stringify([stopEnabled, pvAfterStop]));

    // --- Finish within (time budget) ---
    await evaluate(`T.setText(${JSON.stringify(sampleCode.repeat(4))}); document.getElementById("countdown").value = "5"; document.getElementById("countdown").dispatchEvent(new Event("input"));`);
    await waitFor(`T.estState().state === "fresh"`);
    await evaluate(`document.getElementById("budgetBox").open = true; document.getElementById("budgetH").value = "0"; document.getElementById("budgetM").value = "1"; document.getElementById("budgetS").value = "0"; document.getElementById("budgetCalc").click();`);
    await waitFor(`window.__lastBudget && window.__lastBudget.budget_seconds === 60`, 15000);
    const bud = await evaluate(`return [window.__lastBudget, document.getElementById("budgetResult").textContent, document.getElementById("budgetApply").disabled];`);
    check("finish-within reports the required WPM, prediction and minimum", bud[0].achievable && bud[0].predicted_total_seconds <= 60 && bud[0].countdown === 5 && /Required speed: \d+ WPM/.test(bud[1]) && /Fastest possible/.test(bud[1]), JSON.stringify(bud));
    await evaluate(`document.getElementById("budgetApply").click();`);
    await waitFor(`T.estState().state === "fresh" && Number(document.getElementById("wpm").value) === ${bud[0].required_wpm || -1}`);
    const applied = await evaluate(`return [Number(document.getElementById("wpm").value), T.estState().estimated];`);
    check("Apply sets the WPM and the new estimate fits the budget", applied[0] === bud[0].required_wpm && applied[1] + 5 <= 60 + 1e-6, JSON.stringify(applied));
    await evaluate(`document.getElementById("budgetM").value = "0"; document.getElementById("budgetS").value = "3"; document.getElementById("budgetCalc").click();`);
    await waitFor(`window.__lastBudget.budget_seconds === 3`, 15000);
    const imp = await evaluate(`return [window.__lastBudget.achievable, document.getElementById("budgetResult").textContent];`);
    check("an impossible budget is explained", imp[0] === false && /countdown/i.test(imp[1]), imp[1]);
    await evaluate(`document.getElementById("countdown").value = "0"; document.getElementById("countdown").dispatchEvent(new Event("input")); document.getElementById("budgetS").value = "2"; document.getElementById("budgetCalc").click();`);
    await waitFor(`window.__lastBudget.budget_seconds === 2`, 15000);
    const imp2 = await evaluate(`return [window.__lastBudget.achievable, document.getElementById("budgetResult").textContent];`);
    check("a budget below the fastest possible plan reports the minimum duration", imp2[0] === false && /Minimum achievable/.test(imp2[1]) && /pauses/.test(imp2[1]), imp2[1]);
    await evaluate(`document.getElementById("budgetBox").open = false; document.getElementById("wpm").value = "95"; document.getElementById("wpm").dispatchEvent(new Event("input"));`);

    // --- Compare typing times ---
    await evaluate(`document.getElementById("compareBox").open = true;`);
    await waitFor(`window.__lastCompare && document.querySelectorAll("#compareTable tr").length > 5`, 15000);
    const cmpRows = await evaluate(`return [...document.querySelectorAll("#compareTable tr")].slice(1).map((tr) => [tr.cells[0].textContent, tr.className, tr.cells[1].textContent]);`);
    check("comparison lists every built-in profile and highlights the current one",
      cmpRows.length === 8 && cmpRows.filter((r) => r[1] === "current").length === 1 && cmpRows.find((r) => r[1] === "current")[0] === "Natural Balanced", JSON.stringify(cmpRows));
    await waitFor(`T.estState().state === "fresh"`);
    const cmpEst = await evaluate(`return [window.__lastCompare.rows.find((r) => r.profile === "natural_balanced").estimated_seconds, T.estState().estimated, window.__lastCompare.rows.find((r) => r.profile === "current").estimated_seconds];`);
    check("comparison uses the same plan as the estimate", Math.abs(cmpEst[0] - cmpEst[1]) < 0.002 && Math.abs(cmpEst[2] - cmpEst[1]) < 0.002, JSON.stringify(cmpEst));
    await evaluate(`[...document.querySelectorAll("#compareTable button")].find((b) => b.getAttribute("aria-label") === "Use Careful Programmer").click();`);
    await sleep(150);
    if (await evaluate(`return document.getElementById("confirmDialog").open;`)) await evaluate(`await T.closeDialog("confirmDialog", "ok");`);
    check("a profile can be selected from the comparison", await waitFor(`document.getElementById("profileSelect").value === "careful_programmer"`));
    await evaluate(`document.getElementById("compareBox").open = false; const s = document.getElementById("profileSelect"); s.value = "natural_balanced"; s.dispatchEvent(new Event("change"));`);

    // --- BUG 1 in the browser: planning state, Start disabled at once, Stop during planning ---
    await evaluate(`document.getElementById("countdown").value = "0"; document.getElementById("countdown").dispatchEvent(new Event("input")); document.getElementById("backend").value = "auto";
      T.setField("m", "wpm_mode", "overall"); T.setText("value = compute(a, b) + offset * 2;\\n".repeat(7000));`);
    await waitFor(`T.estState().state !== "calculating"`, 20000);
    await sleep(400);
    const typeBefore = await evaluate(`return T.count("/type");`);
    const instant = await evaluate(`const b = document.getElementById("startBtn"); b.click(); b.click(); return [b.disabled, document.getElementById("stopBtn").disabled];`);
    check("Start is disabled immediately and Stop is enabled while the job is planned", instant[0] === true && instant[1] === false, JSON.stringify(instant));
    const sawPlanning = await waitFor(`document.getElementById("stateBadge").textContent === "planning"`, 5000);
    await evaluate(`document.getElementById("stopBtn").click();`);
    const stoppedMsg = await waitFor(`document.getElementById("statusText").textContent.includes("Stopped before typing started")`, 10000);
    const afterStop = await evaluate(`const r = await fetch("/status"); const s = await r.json(); return [s.state, s.current_action, T.count("/type") - ${typeBefore}];`);
    check("Stop during planning cancels the job before anything is typed (double click sends one request)",
      sawPlanning && stoppedMsg && afterStop[0] === "stopped" && afterStop[1] === 0 && afterStop[2] === 1, JSON.stringify([sawPlanning, stoppedMsg, afterStop]));
    await evaluate(`T.setField("m", "wpm_mode", "base");`);

    // --- live remaining time (fake keyboard, real time) ---
    const liveText = "Typing quickly, then slowing at commas. Another sentence follows here.\n".repeat(3);
    await evaluate(`document.getElementById("wpm").value = "400"; document.getElementById("wpm").dispatchEvent(new Event("input")); document.getElementById("countdown").value = "2"; document.getElementById("countdown").dispatchEvent(new Event("input")); T.setText(${JSON.stringify(liveText)});`);
    await waitFor(`T.estState().state === "fresh" && T.estState().chars === ${liveText.length}`, 8000);
    const predicted = await evaluate(`return T.estState().estimated;`);
    await evaluate(`document.getElementById("startBtn").click();`);
    const sawCountdown = await waitFor(`document.getElementById("estBadge").textContent === "countdown"`, 4000);
    const cdView = await evaluate(`return [document.getElementById("estTitle").textContent, document.getElementById("estTotal").textContent, document.getElementById("estFinish").textContent];`);
    await waitFor(`document.getElementById("estBadge").textContent === "live"`, 5000);
    await sleep(800);
    const live1 = await evaluate(`const r = await fetch("/status"); return await r.json();`);
    const liveRows = await evaluate(`return Object.fromEntries([...document.querySelectorAll("#estGrid > div")].map((d) => [d.dataset.stat, d.querySelector("dd").textContent]));`);
    check("countdown view counts down to the expected finish", sawCountdown && /countdown/.test(cdView[0]) && /Expected finish/.test(cdView[2]), JSON.stringify(cdView));
    check("live view shows elapsed, remaining, progress, WPM, characters and finish time",
      ["Elapsed typing time", "Estimated remaining", "Progress", "Current effective WPM", "Characters done", "Characters remaining"].every((k) => k in liveRows) && /Expected finish: /.test(await evaluate(`return document.getElementById("estFinish").textContent;`)),
      JSON.stringify(liveRows));
    check("remaining time comes from the plan (elapsed + remaining ≈ predicted)",
      live1.remaining_seconds !== null && Math.abs(live1.elapsed_seconds + live1.remaining_seconds - predicted) < Math.max(1.0, 0.15 * predicted),
      JSON.stringify([live1.elapsed_seconds, live1.remaining_seconds, predicted]));
    await evaluate(`document.getElementById("pauseBtn").click();`);
    await waitFor(`document.getElementById("estBadge").textContent === "paused"`, 3000);
    const p1 = await evaluate(`const r = await fetch("/status"); return await r.json();`);
    await sleep(1200);
    const p2 = await evaluate(`const r = await fetch("/status"); return await r.json();`);
    check("while paused the remaining time is frozen and paused time is excluded",
      p1.state === "paused" && Math.abs(p1.remaining_seconds - p2.remaining_seconds) < 0.05 && Math.abs(p1.elapsed_seconds - p2.elapsed_seconds) < 0.05 && p2.paused_seconds >= 1.0,
      JSON.stringify([p1.remaining_seconds, p2.remaining_seconds, p1.elapsed_seconds, p2.elapsed_seconds, p2.paused_seconds]));
    await evaluate(`document.getElementById("resumeBtn").click();`);
    await sleep(300);
    check("resume countdown is included in the expected finish", /Resuming in \d+s/.test(await evaluate(`return document.getElementById("estFinish").textContent;`)));
    const done = await waitFor(`document.getElementById("estBadge").textContent === "completed"`, 30000);
    const result = await evaluate(`const r = await fetch("/status"); const s = await r.json(); return [s, Object.fromEntries([...document.querySelectorAll("#estGrid > div")].map((d) => [d.dataset.stat, d.querySelector("dd").textContent]))];`);
    check("after completion the predicted and actual durations and the error are shown",
      done && result[0].state === "completed" && "Predicted duration" in result[1] && "Actual duration" in result[1] && /vs estimate/.test(result[1]["Estimation error"]),
      JSON.stringify(result[1]));
    check("measured duration in the browser run is within 15% of the prediction (fake keyboard, not a real one)",
      Math.abs(result[0].estimate_error_percent) < 15, String(result[0].estimate_error_percent));
    await screenshot("live-result");
    await evaluate(`document.getElementById("wpm").value = "95"; document.getElementById("wpm").dispatchEvent(new Event("input")); document.getElementById("countdown").value = "0"; document.getElementById("countdown").dispatchEvent(new Event("input"));`);
    check("editing after completion switches back to the next estimate", await waitFor(`document.getElementById("estBadge").textContent === "estimate"`, 5000));


    // --- Final audit: several browser tabs at once (estimation channels are per tab) ---
    const { targetId: tidB } = await cdp.send("Target.createTarget", { url: "about:blank" });
    const { sessionId: sidB } = await cdp.send("Target.attachToTarget", { targetId: tidB, flatten: true });
    for (const d of ["Runtime.enable", "Page.enable"]) await cdp.send(d, {}, sidB);
    await cdp.send("Page.navigate", { url: base }, sidB);
    await waitForIn(sidB, "window.__behaviourReady", 10000);
    await evaluateIn(sidB, HELPERS);
    const ids = [await evaluate(`return window.__pageId;`), await evaluateIn(sidB, `return window.__pageId;`)];
    check("each tab has its own page id", ids[0] && ids[1] && ids[0] !== ids[1] && ids[0].length <= 16, JSON.stringify(ids));
    const both = async (js) => Promise.all([evaluate(js), evaluateIn(sidB, js)]);
    await both(`document.getElementById("countdown").value = "0"; document.getElementById("countdown").dispatchEvent(new Event("input")); document.getElementById("wpm").value = "95"; document.getElementById("wpm").dispatchEvent(new Event("input")); return 1;`);
    await waitFor(`T.estState().state === "fresh" || T.estState().state === "empty"`);
    await waitForIn(sidB, `T.estState().state === "fresh" || T.estState().state === "empty"`);
    // Estimates in both tabs at the same moment.
    await Promise.all([
      evaluate(`T.setText("alpha = beta + 1;\\n".repeat(16000)); return 1;`),
      evaluateIn(sidB, `T.setText("gamma(delta);\\n".repeat(15000)); return 1;`),
    ]);
    const estA = await waitFor(`T.estState().state === "fresh" && T.estState().chars === ${16000 * 18}`, 20000);
    const estB = await waitForIn(sidB, `T.estState().state === "fresh" && T.estState().chars === ${15000 * 14}`, 20000);
    check("two tabs estimating at once both get their own estimate", estA && estB,
      JSON.stringify([await evaluate(`return T.estState().state;`), await evaluateIn(sidB, `return T.estState().state;`)]));
    // Previews in both tabs at the same moment.
    await both(`document.getElementById("pvSpeed").value = "instant"; document.getElementById("pvSource").value = "input"; T.setText("x = 1\\n".repeat(3000)); return 1;`);
    await sleep(400);
    await both(`document.getElementById("pvPlay").click(); return 1;`);
    const pvA = await waitFor(`document.getElementById("pvStatus").textContent.includes("finished")`, 15000);
    const pvB = await waitForIn(sidB, `document.getElementById("pvStatus").textContent.includes("finished")`, 15000);
    check("two tabs previewing at once both finish", pvA && pvB);
    // Comparisons and time budgets in both tabs at the same moment.
    await both(`T.setText("def f(x):\\n    return x * 2\\n".repeat(40)); return 1;`);
    await waitFor(`T.estState().state === "fresh"`, 10000);
    await waitForIn(sidB, `T.estState().state === "fresh"`, 10000);
    await both(`window.__lastCompare = null; window.__lastBudget = null; document.getElementById("compareBox").open = true;
      document.getElementById("budgetBox").open = true; document.getElementById("budgetH").value = "0"; document.getElementById("budgetM").value = "2"; document.getElementById("budgetS").value = "0";
      document.getElementById("budgetCalc").click(); return 1;`);
    const cmpBoth = (await waitFor(`window.__lastCompare && window.__lastBudget`, 20000)) && (await waitForIn(sidB, `window.__lastCompare && window.__lastBudget`, 20000));
    check("two tabs comparing profiles and solving budgets at once both get results", cmpBoth,
      JSON.stringify([await evaluate(`return document.getElementById("compareStatus").textContent + " | " + document.getElementById("budgetResult").textContent.slice(0, 60);`),
                      await evaluateIn(sidB, `return document.getElementById("compareStatus").textContent + " | " + document.getElementById("budgetResult").textContent.slice(0, 60);`)]));
    await both(`document.getElementById("compareBox").open = false; document.getElementById("budgetBox").open = false; return 1;`);
    // Within one tab a newer request still replaces an older one.
    await evaluate(`T.setText("x".repeat(250000));`);
    await waitFor(`T.estState().inflight`, 5000);
    await evaluate(`T.setText("tiny one");`);
    check("within one tab a newer estimate still replaces the older one", await waitFor(`T.estState().state === "fresh" && T.estState().chars === 8`, 20000));
    await sleep(300);
    const inflight = await evaluate(`const r = await fetch("/health"); return (await r.json()).estimates_in_flight;`);
    check("the server keeps no channel entries once requests finish", inflight === 0, String(inflight));
    await cdp.send("Target.closeTarget", { targetId: tidB });

    // --- recovery from an unexpected "superseded" reply and from a network failure ---
    await evaluate(`
      window.__inject = ["superseded", "fail"];
      const realFetch = window.fetch;
      window.fetch = async (u, o) => {
        if (String(u) === "/preview" && window.__inject.length) {
          const kind = window.__inject.shift();
          if (kind === "fail") throw new TypeError("Failed to fetch");
          return new Response(JSON.stringify({error: "Superseded by a newer request.", superseded: true}), {status: 409, headers: {"Content-Type": "application/json"}});
        }
        return realFetch(u, o);
      };
      T.setText("recover = True\\n");`);
    check("an estimate recovers from an unexpected superseded reply and a network failure",
      await waitFor(`T.estState().state === "fresh" && T.estState().chars === "recover = True\\n".length && window.__inject.length === 0`, 10000),
      JSON.stringify(await evaluate(`return [T.estState(), window.__inject];`)));

    // =================================================================
    // Final UI fixes: stale completion panel, countdown percentages, retry failure state.
    // =================================================================
    const panelState = `return { title: document.getElementById("estTitle").textContent, total: document.getElementById("estTotal").textContent,
      badge: document.getElementById("estBadge").textContent, finish: document.getElementById("estFinish").textContent,
      retryVisible: !!document.getElementById("estRetry") && !document.getElementById("estRetry").hidden };`;
    // UI-1a: the input changes while a job runs -> after it finishes, the new estimate is shown.
    await evaluate(`window.fetch = window.__origFetch || window.fetch; T.setField("m", "wpm_mode", "base");
      document.getElementById("backend").value = "auto"; document.getElementById("countdown").value = "0"; document.getElementById("countdown").dispatchEvent(new Event("input"));
      document.getElementById("wpm").value = "600"; document.getElementById("wpm").dispatchEvent(new Event("input"));
      T.setText("short job text\\n");`);
    await waitFor(`T.estState().state === "fresh" && T.estState().chars === "short job text\\n".length`, 10000);
    await evaluate(`document.getElementById("startBtn").click();`);
    await waitFor(`document.getElementById("stateBadge").textContent === "typing"`, 8000);
    const replacement = "def replacement(values):\n    return sorted(values)\n".repeat(6);
    await evaluate(`T.setText(${JSON.stringify(replacement)}); document.getElementById("countdown").value = "10"; document.getElementById("countdown").dispatchEvent(new Event("input"));
      document.getElementById("wpm").value = "95"; document.getElementById("wpm").dispatchEvent(new Event("input"));`);
    await waitFor(`document.getElementById("stateBadge").textContent === "completed"`, 20000);
    const freshAfterJob = await waitFor(`T.estState().state === "fresh" && T.estState().chars === ${replacement.length}`, 15000);
    await sleep(800);   // several status polls after the new estimate arrived
    const ps1 = await evaluate(panelState);
    const want1 = await evaluate(`return window.__fmtDuration(T.estState().estimated + 10);`);
    check("after a job finishes, a change made during the job shows the new estimate (not the old result)",
      freshAfterJob && ps1.title === "Total completion time" && ps1.total === want1 && ps1.badge === "estimate", JSON.stringify([ps1, want1]));
    // UI-1b: nothing changed during the job -> the completion summary stays.
    await evaluate(`document.getElementById("countdown").value = "0"; document.getElementById("countdown").dispatchEvent(new Event("input"));
      document.getElementById("wpm").value = "600"; document.getElementById("wpm").dispatchEvent(new Event("input")); T.setText("second short job\\n");`);
    await waitFor(`T.estState().state === "fresh" && T.estState().chars === "second short job\\n".length`, 10000);
    await evaluate(`document.getElementById("startBtn").click();`);
    await waitFor(`document.getElementById("stateBadge").textContent === "completed" && document.getElementById("estBadge").textContent === "completed"`, 20000);
    await sleep(1500);  // the next job's estimate (new seed) runs in the background meanwhile
    const ps2 = await evaluate(panelState);
    check("with no change during the job, the completion summary stays after polling and the background estimate", ps2.title === "Finished" && ps2.badge === "completed", JSON.stringify(ps2));
    await evaluate(`document.getElementById("wpm").value = "95"; document.getElementById("wpm").dispatchEvent(new Event("input"));`);
    check("editing after completion still switches to the next estimate", await waitFor(`document.getElementById("estTitle").textContent === "Total completion time"`, 5000));

    // UI-2: breakdown percentages are shares of the total completion time (countdown included).
    await evaluate(`document.getElementById("countdown").value = "10"; document.getElementById("countdown").dispatchEvent(new Event("input")); T.setText("ab");
      document.getElementById("estDetails").open = true;`);
    await waitFor(`T.estState().state === "fresh" && T.estState().chars === 2`, 10000);
    const pct = await evaluate(`
      const rows = [...document.querySelectorAll("#estBreakdown tr")].map((tr) => [...tr.cells].map((c) => c.textContent));
      return rows;`);
    const num = (v) => (v && v.endsWith("%") ? parseFloat(v) : null);
    const catRows = pct.filter((r) => r.length === 3 && !["Total typing time", "Total completion time", "Countdown"].includes(r[0]) && num(r[2]) !== null);
    const cdRow = pct.find((r) => r[0] === "Countdown");
    const sumParts = catRows.reduce((a, r) => a + num(r[2]), 0) + (cdRow ? num(cdRow[2]) : 0);
    const header = await evaluate(`return document.getElementById("estBreakdown").textContent;`);
    check("breakdown percentages include the countdown, stay at or below 100% and add up to 100%",
      cdRow && num(cdRow[2]) <= 100 && Math.abs(sumParts - 100) < 0.6 && catRows.every((r) => num(r[2]) <= 100) && /share of total completion time/i.test(header),
      JSON.stringify(pct));
    const zero = await evaluate(`
      if (typeof window.__renderBreakdown !== "function") return "NaN (test hook missing)";
      window.__renderBreakdown({ estimated_seconds: 0, breakdown: { typing: 0, modifier: 0, thinking: 0, recovery: 0, context: 0, corrections: 0, newline_helpers: 0 } }, 0);
      const t = document.getElementById("estBreakdown").textContent; window.__renderBreakdown(window.__estimateState().breakdown ? { estimated_seconds: T.estState().estimated, breakdown: T.estState().breakdown } : null, 10);
      return t;`);
    check("a zero-duration breakdown shows no NaN or Infinity percentages", !/NaN|Infinity/.test(zero), zero);
    await evaluate(`document.getElementById("estDetails").open = false;`);

    // UI-3: retry failures are shown, with a Retry control; a successful retry clears them.
    await evaluate(`window.__origFetch = window.__origFetch || window.fetch; window.__failPreview = false;
      window.fetch = (u, o) => (window.__failPreview && String(u) === "/preview") ? Promise.reject(new TypeError("Failed to fetch")) : window.__origFetch(u, o);
      T.setText("");`);
    await waitFor(`T.estState().state === "empty"`, 5000);
    await evaluate(`window.__failPreview = true; T.setText("no previous estimate here\\n");`);
    const failedNoPrev = await waitFor(`document.getElementById("estFinish").textContent.includes("did not answer") && document.getElementById("estRetry") && !document.getElementById("estRetry").hidden`, 12000);
    const ps3 = await evaluate(panelState);
    check("after all retries fail with no previous estimate, the failure and a Retry button are shown", failedNoPrev && ps3.total === "—", JSON.stringify(ps3));
    await evaluate(`window.__failPreview = false; (document.getElementById("estRetry") || document.getElementById("estPanel")).click();`);
    const recovered1 = await waitFor(`T.estState().state === "fresh" && (!document.getElementById("estRetry") || document.getElementById("estRetry").hidden)`, 10000);
    check("a successful retry clears the failure (no previous estimate)", recovered1, JSON.stringify(await evaluate(panelState)));
    const prevTotal = await evaluate(`return document.getElementById("estTotal").textContent;`);
    await evaluate(`window.__failPreview = true; T.setText("a different text that will fail to estimate\\n");`);
    const failedWithPrev = await waitFor(`document.getElementById("estFinish").textContent.includes("did not answer") && document.getElementById("estRetry") && !document.getElementById("estRetry").hidden`, 12000);
    await sleep(1500);   // no further automatic retry may replace the message
    const ps4 = await evaluate(panelState);
    check("after all retries fail with a previous estimate, it is marked outdated with the failure message and Retry",
      failedWithPrev && ps4.retryVisible && /outdated|failed/i.test(ps4.badge) && !ps4.finish.includes("recalculating shortly") && ps4.total === prevTotal
      && (await evaluate(`return document.getElementById("estPanel").classList.contains("is-stale");`)), JSON.stringify(ps4));
    await evaluate(`window.__failPreview = false; (document.getElementById("estRetry") || document.getElementById("estPanel")).click();`);
    const recovered2 = await waitFor(`T.estState().state === "fresh" && T.estState().chars === "a different text that will fail to estimate\\n".length && (!document.getElementById("estRetry") || document.getElementById("estRetry").hidden)`, 10000);
    check("a successful retry clears the failure (previous estimate)", recovered2 && (await evaluate(panelState)).badge === "estimate", JSON.stringify(await evaluate(panelState)));
    await evaluate(`window.fetch = window.__origFetch; document.getElementById("countdown").value = "0"; document.getElementById("countdown").dispatchEvent(new Event("input"));`);

    // --- the page stays responsive during a large time-budget calculation ---
    await evaluate(`T.setText("x".repeat(100000)); document.getElementById("countdown").value = "10"; document.getElementById("countdown").dispatchEvent(new Event("input"));`);
    await waitFor(`T.estState().state === "fresh"`, 20000);
    await evaluate(`window.__lastBudget = null; document.getElementById("budgetBox").open = true; document.getElementById("budgetM").value = "40"; document.getElementById("budgetS").value = "0"; document.getElementById("budgetCalc").click();`);
    await sleep(200);
    let worstPage = 0, worstStatus = 0, polls = 0;
    while (!(await evaluate(`return !!window.__lastBudget;`)) && polls < 400) {
      const t0 = Date.now();
      await evaluate(`return document.getElementById("wpm").value;`);
      worstPage = Math.max(worstPage, Date.now() - t0);
      const t1 = Date.now();
      await evaluate(`await fetch("/status"); return 1;`);
      worstStatus = Math.max(worstStatus, Date.now() - t1);
      polls += 1;
      await sleep(100);
    }
    const budgetDone = await evaluate(`return window.__lastBudget;`);
    console.log(`INFO  budget calculation (100,000 chars): ${polls} polls, worst page round-trip ${worstPage} ms, worst /status ${worstStatus} ms, ${budgetDone && budgetDone.plans_evaluated} plans`);
    check("page and /status stay responsive during a 100,000-character budget calculation",
      budgetDone && polls >= 3 && worstPage < 250 && worstStatus < 400,
      JSON.stringify({ polls, worstPage, worstStatus, plans: budgetDone && budgetDone.plans_evaluated }));
    await evaluate(`document.getElementById("budgetBox").open = false; document.getElementById("countdown").value = "0"; document.getElementById("countdown").dispatchEvent(new Event("input")); T.setText("");`);

    // --- accessibility basics ---
    const unlabeled = await evaluate(`return [...document.querySelectorAll(".behaviour input, .behaviour select, #previewCard select, #previewCard button, .behaviour button")].filter(el => el.type !== "file" && !(el.labels && el.labels.length) && !el.getAttribute("aria-label") && !el.textContent.trim()).map(el => el.id || el.outerHTML.slice(0, 60));`);
    check("every behaviour/preview control has an accessible name", unlabeled.length === 0, unlabeled.join(" | "));
    await evaluate(`document.querySelector("#advanced > summary").focus();`);
    check("advanced section is keyboard focusable", await evaluate(`return document.activeElement === document.querySelector("#advanced > summary");`));
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, text: "\r" }, sid);
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 }, sid);
    await sleep(100);
    check("Enter on the summary opens advanced settings (page-level key event only)", await evaluate(`return document.getElementById("advanced").open;`));
    await evaluate(`document.querySelectorAll("#advancedBody details").forEach(d => d.open = true);`);
    await screenshot("advanced-desktop");

    // --- layout overflow ---
    for (const [w, h] of [[1280, 900], [820, 1000], [390, 900]]) {
      await viewport(w, h);
      await sleep(150);
      const ov = await evaluate(`return [document.documentElement.scrollWidth, document.documentElement.clientWidth];`);
      const culprits = ov[0] <= ov[1] + 1 ? "" : await evaluate(`
        const cw = document.documentElement.clientWidth;
        return [...document.querySelectorAll("body *")].filter((e) => e.getBoundingClientRect().right > cw + 1 && e.offsetParent !== null)
          .slice(0, 6).map((e) => (e.id ? "#" + e.id : e.tagName.toLowerCase() + "." + e.className) + "=" + Math.round(e.getBoundingClientRect().right)).join(", ");`);
      check(`no horizontal overflow at ${w}px`, ov[0] <= ov[1] + 1, `${ov.join(" > ")} ${culprits}`);
      if (w === 390) await screenshot("mobile");
    }
    await viewport(1280, 900);
    await evaluate(`document.querySelectorAll("#advancedBody details").forEach(d => d.open = false); document.getElementById("advanced").open = false; window.scrollTo(0, 0);`);
    await screenshot("main-desktop");

    check("no JavaScript errors or console errors", consoleErrors.length === 0, consoleErrors.join(" | "));
  } finally {
    try { chrome.proc.kill(); } catch (_) {}
    try { server.kill(); } catch (_) {}
    await sleep(200);
    try { rmSync(chrome.profile, { recursive: true, force: true }); } catch (_) {}
  }
  const failed = results.filter((r) => !r.ok);
  console.log(`\n${results.length - failed.length}/${results.length} UI checks passed.`);
  process.exit(failed.length ? 1 : 0);
}

main().catch((e) => { console.error(e); process.exit(2); });
