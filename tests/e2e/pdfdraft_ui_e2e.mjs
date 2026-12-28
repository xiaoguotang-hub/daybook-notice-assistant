// Isolated browser E2E for DEVELOPMENT_LOG #12 (PDF timetable diff/update)
// and #13 (stale tab draft overwrite / conflict handling).
//
// Runs against tests/e2e/pdfdraft_demo.py: a brand-new temp SQLite database on
// a loopback-only ephemeral port.  Uses a throw-away Edge profile and its own
// CDP port.  Never touches the formal 8765 service, data/ or the user profile.
//
// Usage (workdir = repository root):
//   node tests/e2e/pdfdraft_ui_e2e.mjs
//
// Optional env: PDFDRAFT_PYTHON (default ../../../.venv/Scripts/python.exe),
//               PDFDRAFT_EDGE, PDFDRAFT_OUT.

import { spawn } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "..", "..");
const OUT = process.env.PDFDRAFT_OUT || path.join(ROOT, ".runtime", "pdfdraft-e2e");
const PYTHON = process.env.PDFDRAFT_PYTHON || path.resolve(ROOT, "..", "..", "..", ".venv", "Scripts", "python.exe");
const EDGE = process.env.PDFDRAFT_EDGE || "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe";
const STORE_KEY = "notice_assistant.planner.draft.v1";
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
fs.mkdirSync(OUT, { recursive: true });

const checks = [];
const artifacts = { scenarios: {} };
function check(ok, label) {
  const item = { ok: Boolean(ok), label };
  checks.push(item);
  console.log((ok ? "PASS " : "FAIL ") + label);
  if (!ok) throw new Error("check failed: " + label);
}
function note(key, value) {
  artifacts.scenarios[key] = value;
}

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

async function waitHttp(url, label, timeout = 20000) {
  const start = Date.now();
  while (Date.now() - start < timeout) {
    try {
      const response = await fetch(url);
      if (response.ok) return true;
    } catch (_) { /* retry */ }
    await sleep(200);
  }
  throw new Error("timeout waiting for " + label);
}

async function startDemo(port) {
  const child = spawn(PYTHON, ["-B", "-X", "utf8", path.join(HERE, "pdfdraft_demo.py")], {
    cwd: ROOT,
    env: { ...process.env, PDFDRAFT_DEMO_PORT: String(port), PYTHONIOENCODING: "utf-8" },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  let errors = "";
  child.stdout.on("data", (chunk) => { output += chunk.toString("utf8"); });
  child.stderr.on("data", (chunk) => { errors += chunk.toString("utf8"); });
  const start = Date.now();
  while (Date.now() - start < 25000) {
    if (output.includes("PDFDRAFT_DEMO_READY")) break;
    if (child.exitCode !== null) throw new Error("demo server exited: " + errors);
    await sleep(120);
  }
  if (!output.includes("PDFDRAFT_DEMO_READY")) throw new Error("demo server did not become ready: " + errors);
  await waitHttp(`http://127.0.0.1:${port}/api/health`, "demo health");
  return child;
}

async function startBrowser(debugPort, profileName) {
  const profile = path.join(OUT, profileName + "-" + Date.now());
  fs.mkdirSync(profile, { recursive: true });
  const browser = spawn(EDGE, [
    "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    "--disable-background-networking", "--disable-component-update",
    "--remote-debugging-port=" + debugPort,
    "--user-data-dir=" + profile,
    "about:blank",
  ], { stdio: "ignore" });
  await waitHttp(`http://127.0.0.1:${debugPort}/json/version`, "Edge CDP");
  return browser;
}

class CdpPage {
  constructor(ws, name) {
    this.ws = ws;
    this.name = name;
    this.next = 0;
    this.pending = new Map();
    this.exceptions = [];
    this.consoleErrors = [];
    this.badResponses = [];
    this.previewRequests = [];
    this.pdfQueue = [];
    ws.addEventListener("message", (event) => this.onMessage(event));
  }

  static async open(debugPort, name) {
    const response = await fetch(`http://127.0.0.1:${debugPort}/json/new?about:blank`, { method: "PUT" });
    const info = await response.json();
    const ws = new WebSocket(info.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
      ws.addEventListener("open", resolve, { once: true });
      ws.addEventListener("error", reject, { once: true });
    });
    const page = new CdpPage(ws, name);
    await page.send("Page.enable");
    await page.send("Runtime.enable");
    await page.send("Network.enable");
    await page.send("DOM.enable");
    return page;
  }

  send(method, params = {}) {
    return new Promise((resolve, reject) => {
      const id = ++this.next;
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  onMessage(event) {
    const message = JSON.parse(event.data);
    if (message.id && this.pending.has(message.id)) {
      const waiter = this.pending.get(message.id);
      this.pending.delete(message.id);
      if (message.error) waiter.reject(new Error(JSON.stringify(message.error)));
      else waiter.resolve(message.result);
      return;
    }
    const params = message.params || {};
    if (message.method === "Runtime.exceptionThrown") this.exceptions.push(params.exceptionDetails?.text || params);
    if (message.method === "Runtime.consoleAPICalled" && params.type === "error") this.consoleErrors.push(params);
    if (message.method === "Network.responseReceived" && params.response?.status >= 400) {
      this.badResponses.push({ url: params.response.url, status: params.response.status });
    }
    if (message.method === "Network.requestWillBeSent" &&
        params.request?.url?.endsWith("/api/planner/preview") && params.request.method === "POST") {
      try { this.previewRequests.push(JSON.parse(params.request.postData || "{}")); } catch (_) { this.previewRequests.push({}); }
    }
    if (message.method === "Fetch.requestPaused") {
      const payload = this.pdfQueue.shift() || { ok: false, error: "no queued preview in E2E" };
      const body = Buffer.from(JSON.stringify(payload), "utf8").toString("base64");
      this.send("Fetch.fulfillRequest", {
        requestId: params.requestId,
        responseCode: 200,
        responseHeaders: [
          { name: "Content-Type", value: "application/json; charset=utf-8" },
          { name: "Cache-Control", value: "no-store" },
        ],
        body,
      }).catch((error) => console.error("Fetch.fulfillRequest failed", error.message));
    }
  }

  async eval(expression) {
    const result = await this.send("Runtime.evaluate", {
      expression, returnByValue: true, awaitPromise: true, userGesture: true,
    });
    if (result.exceptionDetails) throw new Error("page eval failed: " + JSON.stringify(result.exceptionDetails).slice(0, 800));
    return result.result?.value;
  }

  async waitFor(expression, label, timeout = 15000) {
    const start = Date.now();
    while (Date.now() - start < timeout) {
      try {
        if (await this.eval(expression)) return true;
      } catch (_) { /* navigation in progress */ }
      await sleep(120);
    }
    throw new Error(`timeout waiting for ${this.name}: ${label}`);
  }

  async addInitScript(source) {
    await this.send("Page.addScriptToEvaluateOnNewDocument", { source });
  }

  async goto(url) {
    await this.send("Page.navigate", { url });
    await this.waitFor("document.readyState === 'complete'", "document complete");
  }

  async reload() {
    await this.send("Page.reload");
    await sleep(250);
    await this.waitFor("document.readyState === 'complete'", "document complete after reload");
  }

  async enableFetch() {
    await this.send("Fetch.enable", { patterns: [{ urlPattern: "*api/planner/timetable/pdf*", requestStage: "Request" }] });
  }

  async uploadPreview(filePath, payload) {
    this.pdfQueue.push(payload);
    const doc = await this.send("DOM.getDocument", { depth: 1 });
    const found = await this.send("DOM.querySelector", { nodeId: doc.root.nodeId, selector: "#planner-m2-pdf-file" });
    if (!found.nodeId) throw new Error("file input missing");
    await this.send("DOM.setFileInputFiles", { files: [filePath], nodeId: found.nodeId });
  }

  close() { try { this.ws.close(); } catch (_) {} }
}

const WRITE_RECORDER = `
(() => {
  window.__draftWrites = window.__draftWrites || [];
  try {
    const original = Storage.prototype.setItem;
    Storage.prototype.setItem = function(key, value) {
      if (key === ${JSON.stringify(STORE_KEY)}) window.__draftWrites.push({ at: Date.now(), length: String(value).length });
      return original.call(this, key, value);
    };
  } catch (_) {}
})();`;

function withStorageListenerDropped(source) {
  return `(() => {
    const originalAdd = window.addEventListener.bind(window);
    window.addEventListener = function(type, listener, options) {
      if (type === "storage") return;
      return originalAdd(type, listener, options);
    };
  })();
  ` + source;
}

// ---------------------------------------------------------------------------
// Synthetic timetable previews.  The page still performs its real FileReader
// + fetch("/api/planner/timetable/pdf") flow; CDP fulfils that one route.
// ---------------------------------------------------------------------------
const BELL_SCHEDULE = [
  { period: 1, start: "08:00", end: "08:45" },
  { period: 2, start: "08:50", end: "09:35" },
  { period: 3, start: "10:05", end: "10:50" },
  { period: 4, start: "10:55", end: "11:40" },
  { period: 5, start: "13:30", end: "14:15" },
  { period: 6, start: "14:20", end: "15:05" },
];

function pdfRule(overrides = {}) {
  return {
    id: "pdf-gaoshu-1",
    title: "高等数学 A",
    weekday: 1,
    weekday_label: "周一",
    start: "08:00",
    end: "09:35",
    weeks: "all",
    week_list: [1, 2],
    week_text: "1–2周",
    week_sources: ["1~2周"],
    period_start: 1,
    period_end: 2,
    period_label: "1-2节",
    skip_exam_weeks: false,
    location: "综合一号 A101",
    teachers: ["张老师"],
    resources: [],
    source: "pdf",
    ...overrides,
  };
}

function previewPayload(filename, rules) {
  return {
    ok: true,
    source: "dlut-undergrad-pdf",
    filename,
    title: "2026-2027学年第一学期",
    term: {
      title: "2026-2027学年第一学期", academic_year: "2026-2027", semester: "第一学期",
      grade: "2025", college: "测试学院", major: "测试专业", class_name: "测试班",
    },
    counts: { pages: 1, tables: 1, offerings: rules.length, rules: rules.length, warnings: 0 },
    weekly_classes: rules,
    warnings: [],
    bell_schedule: BELL_SCHEDULE,
    bell_note: "PDF 只提供节次，不提供钟点；以上为默认 Lingshui 作息，请核对。",
  };
}

async function readStoredDraft(page) {
  return await page.eval(`JSON.parse(localStorage.getItem(${JSON.stringify(STORE_KEY)}) || "null")`);
}

async function openPlannerToCalendar(page) {
  await page.waitFor("!!document.querySelector('#open-planner') || !!document.querySelector('#planner-entry-open')", "planner entry");
  await page.eval("(document.querySelector('#open-planner') || document.querySelector('#planner-entry-open')).click()");
  await page.waitFor("document.querySelector('#planner-dialog')?.hidden === false", "planner dialog open");
  await page.waitFor("!!document.querySelector('#planner-m2-term')", "M2 editor exists");
  await page.eval("document.querySelector('[data-tab=calendar]').click()");
  await page.waitFor("!!document.querySelector('#planner-m2-pdf-file')", "PDF import controls");
}

async function setTermStart(page, value) {
  await page.eval(`(() => {
    const term = document.querySelector('#planner-m2-term');
    term.value = ${JSON.stringify(value)};
    term.dispatchEvent(new Event('change', { bubbles: true }));
  })()`);
}

function dummyFiles(dir) {
  const files = [];
  for (let index = 0; index < 12; index += 1) {
    const filePath = path.join(dir, `synthetic-${index}.pdf`);
    fs.writeFileSync(filePath, "%PDF-1.4\n% pdfdraft e2e placeholder, network response is stubbed\n%%EOF\n");
    files.push(filePath);
  }
  return files;
}

// ---------------------------------------------------------------------------
// Scenario 1: #12 PDF timetable content diff, confirmation, manual protection
// ---------------------------------------------------------------------------
async function runPdfSyncScenario() {
  const port = await freePort();
  const debugPort = await freePort();
  const demo = await startDemo(port);
  const browser = await startBrowser(debugPort, "edge-pdf-sync");
  const tmp = fs.mkdtempSync(path.join(OUT, "files-"));
  const files = dummyFiles(tmp);
  let page = null;
  try {
    page = await CdpPage.open(debugPort, "pdf-sync");
    await page.addInitScript(WRITE_RECORDER);
    await page.enableFetch();
    await page.goto(`http://127.0.0.1:${port}/`);
    await openPlannerToCalendar(page);
    await setTermStart(page, "2026-08-31");
    await sleep(200);
    check((await readStoredDraft(page)).m2.term_start === "2026-08-31", "#12 term start is in the draft");

    // --- manual course created through the UI: must survive every PDF sync ---
    await page.eval(`(() => {
      const button = [...document.querySelectorAll('#planner-m2-editor button')]
        .find((item) => item.textContent.includes('添加周课表规则'));
      if (!button) throw new Error('add manual rule button not found');
      button.click();
    })()`);
    await page.waitFor("document.querySelectorAll('#planner-m2-rules .planner-m2-rule-row').length === 1", "manual rule row");
    await page.eval(`(() => {
      const row = document.querySelector('#planner-m2-rules .planner-m2-rule-row');
      const set = (selector, value) => {
        const input = row.querySelector(selector);
        input.value = value;
        input.dispatchEvent(new Event('input', { bubbles: true }));
      };
      set('input[aria-label="课表名称"]', '手填课程');
      set('input[aria-label="课表地点"]', '手填教室 101');
    })()`);
    await sleep(300);
    let draft = await readStoredDraft(page);
    const manualBefore = draft.m2.weekly_classes.find((rule) => rule.title === "手填课程");
    check(manualBefore && manualBefore.source === "", "#12 manual course exists before PDF import");
    check(typeof draft.m2.weekly_classes.find((rule) => rule.source === "pdf") === "undefined", "#12 initially no PDF rule");

    // --- preview v1 (1–2 weeks), first import -------------------------------
    await page.uploadPreview(files[0], previewPayload("课表v1.pdf", [pdfRule()]));
    await page.waitFor("document.querySelector('#planner-m2-pdf-status')?.innerText.includes('仅预览')", "v1 preview shown");
    check(await page.eval("document.querySelector('#planner-m2-pdf-add').disabled === false"), "#12 first preview enables add");
    await page.eval("document.querySelector('#planner-m2-pdf-add').click()");
    await page.waitFor("document.querySelectorAll('#planner-m2-rules .planner-m2-rule-row').length === 2", "2 rules after v1 add");
    draft = await readStoredDraft(page);
    let pdfRules = draft.m2.weekly_classes.filter((rule) => rule.source === "pdf");
    check(pdfRules.length === 1 && JSON.stringify(pdfRules[0].week_list) === "[1,2]", "#12 v1 imports week_list [1,2]");
    check(draft.m2.weekly_classes.some((rule) => rule.title === "手填课程" && rule.source === ""), "#12 manual course still exists after first import");
    check(await page.eval("document.querySelector('#planner-m2-pdf-add').disabled === true"), "#12 add disabled when identical content already present");

    // --- preview v2: SAME id, weeks 1–2 → 1–3 (the reviewed bug) -------------
    await page.uploadPreview(files[1], previewPayload("课表v2.pdf", [pdfRule({ week_list: [1, 2, 3], week_text: "1–3周", week_sources: ["1~3周"] })]));
    await page.waitFor("document.querySelector('#planner-m2-pdf-status')?.innerText.includes('发现课表差异')", "v2 diff shown instead of 已加入");
    let state = await page.eval(`(() => ({
      status: document.querySelector('#planner-m2-pdf-status')?.innerText || '',
      result: document.querySelector('#planner-m2-pdf-result')?.innerText || '',
      addDisabled: document.querySelector('#planner-m2-pdf-add')?.disabled,
      addText: document.querySelector('#planner-m2-pdf-add')?.textContent || '',
      confirm: !!document.querySelector('#planner-m2-pdf-confirm'),
    }))()`);
    check(state.status.includes("发现课表差异"), "#12 changed weeks are surfaced (not silently 已加入)");
    check(state.result.includes("周次") && state.result.includes("1–2周") && state.result.includes("1–3周"), "#12 diff names the week change 1–2周 → 1–3周");
    check(state.addDisabled === false && state.addText.includes("确认"), "#12 diff requires a confirmation step");
    check(state.confirm === false, "#12 confirmation not shown before clicking the compare button");
    draft = await readStoredDraft(page);
    check(JSON.stringify(draft.m2.weekly_classes.find((rule) => rule.source === "pdf").week_list) === "[1,2]", "#12 draft not changed before confirmation");

    await page.eval("document.querySelector('#planner-m2-pdf-add').click()");
    await page.waitFor("!!document.querySelector('#planner-m2-pdf-confirm')", "PDF confirmation block");
    check(JSON.stringify((await readStoredDraft(page)).m2.weekly_classes.find((rule) => rule.source === "pdf").week_list) === "[1,2]", "#12 opening confirmation alone does not write");
    await page.eval("document.querySelector('#planner-m2-pdf-confirm').click()");
    await page.waitFor(`(() => {
      const d = JSON.parse(localStorage.getItem(${JSON.stringify(STORE_KEY)}) || 'null');
      const r = (d?.m2?.weekly_classes || []).find((x) => x.source === 'pdf');
      return r && JSON.stringify(r.week_list) === '[1,2,3]';
    })()`, "v2 weeks applied");
    draft = await readStoredDraft(page);
    pdfRules = draft.m2.weekly_classes.filter((rule) => rule.source === "pdf");
    check(pdfRules.length === 1 && JSON.stringify(pdfRules[0].week_list) === "[1,2,3]", "#12 confirmed update stores week_list [1,2,3] (week 3 included)");
    check(pdfRules[0].id === "pdf-gaoshu-1", "#12 same-id week update keeps the rule identity");
    check(draft.m2.weekly_classes.filter((rule) => rule.title === "手填课程" && rule.source === "").length === 1 && draft.m2.weekly_classes.length === 2,
      "#12 manual course protected; no duplicate after weeks update");
    await page.waitFor("document.querySelector('#planner-m2-pdf-status')?.innerText.includes('内容一致')", "identical status after update");
    check(await page.eval("document.querySelector('#planner-m2-pdf-add').disabled === true"), "#12 after applying, panel reports identical content");
    // The preview request after the update must carry week_list [1,2,3].
    let carried = false;
    for (let i = 0; i < 60 && !carried; i += 1) {
      carried = page.previewRequests.some((payload) =>
        (payload.weekly_classes || []).some((rule) => rule.source === undefined && rule.title === "高等数学 A" && JSON.stringify(rule.week_list) === "[1,2,3]"));
      if (!carried) await sleep(150);
    }
    check(carried, "#12 preview payload carries the updated week_list [1,2,3] to the solver");

    // --- re-import the exact same v2: no change, no duplicate ----------------
    await page.uploadPreview(files[2], previewPayload("课表v2.pdf", [pdfRule({ week_list: [1, 2, 3], week_text: "1–3周", week_sources: ["1~3周"] })]));
    await page.waitFor("document.querySelector('#planner-m2-pdf-status')?.innerText.includes('内容一致')", "same v2 preview reports identical");
    await sleep(400);
    draft = await readStoredDraft(page);
    check(draft.m2.weekly_classes.filter((rule) => rule.source === "pdf").length === 1 && draft.m2.weekly_classes.length === 2, "#12 re-importing the same PDF adds no duplicate");
    check(await page.eval("document.querySelector('#planner-m2-pdf-add').disabled === true"), "#12 identical re-import keeps add disabled");

    // --- preview v3: same title, moved to another weekday/time and room ------
    const moved = pdfRule({
      id: "pdf-gaoshu-moved", weekday: 2, weekday_label: "周二", start: "10:05", end: "11:40",
      period_start: 3, period_end: 4, period_label: "3-4节", location: "综合二号 B202",
      week_list: [1, 2, 3], week_text: "1–3周", week_sources: ["1~3周"],
    });
    await page.uploadPreview(files[3], previewPayload("课表v3.pdf", [moved]));
    await page.waitFor("document.querySelector('#planner-m2-pdf-status')?.innerText.includes('发现课表差异')", "v3 time/room diff");
    state = await page.eval(`(() => ({ result: document.querySelector('#planner-m2-pdf-result')?.innerText || '' }))()`);
    check(state.result.includes("时间") && state.result.includes("教室"), "#12 time and classroom changes are part of the diff");
    check(state.result.includes("周二 10:05–11:40") && state.result.includes("综合二号 B202"), "#12 diff shows the new time and classroom");
    await page.eval("document.querySelector('#planner-m2-pdf-add').click()");
    await page.waitFor("!!document.querySelector('#planner-m2-pdf-confirm')", "v3 confirmation");
    await page.eval("document.querySelector('#planner-m2-pdf-confirm').click()");
    await page.waitFor(`(() => {
      const d = JSON.parse(localStorage.getItem(${JSON.stringify(STORE_KEY)}) || 'null');
      const rs = (d?.m2?.weekly_classes || []).filter((x) => x.source === 'pdf');
      return rs.length === 1 && rs[0].id === 'pdf-gaoshu-moved' && rs[0].weekday === 2 && rs[0].start === '10:05' && rs[0].location === '综合二号 B202';
    })()`, "v3 moved rule applied");
    draft = await readStoredDraft(page);
    check(draft.m2.weekly_classes.length === 2 && draft.m2.weekly_classes.filter((rule) => rule.source === "pdf").length === 1,
      "#12 time/classroom move replaces the old-id rule instead of duplicating it");
    check(draft.m2.weekly_classes.some((rule) => rule.title === "手填课程" && rule.source === ""), "#12 manual course still intact after move");

    // --- preview v4: remove 高等数学, add 线性代数 -----------------------------
    const linear = pdfRule({
      id: "pdf-linear-1", title: "线性代数 B", weekday: 3, weekday_label: "周三", start: "13:30", end: "15:05",
      period_start: 5, period_end: 6, period_label: "5-6节", location: "综合一号 C303", teachers: ["李老师"],
      week_list: [1], week_text: "1周", week_sources: ["1周"],
    });
    await page.uploadPreview(files[4], previewPayload("课表v4.pdf", [linear]));
    await page.waitFor("document.querySelector('#planner-m2-pdf-status')?.innerText.includes('发现课表差异')", "v4 add/remove diff");
    state = await page.eval("document.querySelector('#planner-m2-pdf-result')?.innerText || ''");
    check(state.includes("新增") && state.includes("删除") && state.includes("线性代数 B") && state.includes("高等数学 A"), "#12 add and removal changes are listed");
    await page.eval("document.querySelector('#planner-m2-pdf-add').click()");
    await page.waitFor("!!document.querySelector('#planner-m2-pdf-confirm')", "v4 confirmation");
    await page.eval("document.querySelector('#planner-m2-pdf-confirm').click()");
    await page.waitFor(`(() => {
      const d = JSON.parse(localStorage.getItem(${JSON.stringify(STORE_KEY)}) || 'null');
      const rs = d?.m2?.weekly_classes || [];
      return rs.length === 2 && !rs.some((x) => x.title === '高等数学 A') && rs.some((x) => x.title === '线性代数 B' && x.source === 'pdf');
    })()`, "v4 add/remove applied");
    draft = await readStoredDraft(page);
    check(draft.m2.weekly_classes.some((rule) => rule.title === "手填课程" && rule.source === ""), "#12 manual course survives add/remove sync");
    check(draft.m2.weekly_classes.filter((rule) => rule.source === "pdf").length === 1 && draft.m2.weekly_classes.filter((rule) => rule.source === "pdf")[0].title === "线性代数 B",
      "#12 only the PDF-sourced removed rule was deleted; the new PDF rule was added");

    // --- hand-edited PDF rule (manual_override) is protected -----------------
    await page.eval(`(() => {
      const rows = [...document.querySelectorAll('#planner-m2-rules .planner-m2-rule-row')];
      const row = rows.find((item) => item.querySelector('input[aria-label="课表名称"]')?.value === '线性代数 B');
      if (!row) throw new Error('linear row not found');
      const start = row.querySelector('input[aria-label="开始时间"]');
      start.value = '13:45';
      start.dispatchEvent(new Event('input', { bubbles: true }));
    })()`);
    await sleep(400);
    draft = await readStoredDraft(page);
    check(draft.m2.weekly_classes.find((rule) => rule.source === "pdf").manual_override === true, "#12 editing a PDF rule through the UI marks it as hand-edited");
    await page.uploadPreview(files[5], previewPayload("课表v5.pdf", [{
      ...linear, week_list: [1, 2, 3, 4, 5], week_text: "1–5周", week_sources: ["1~5周"], location: "综合一号 C399",
    }]));
    await page.waitFor("document.querySelector('#planner-m2-pdf-status')?.innerText.includes('手改')", "protected hand-edited rule reported");
    await sleep(500);
    state = await page.eval(`(() => ({ status: document.querySelector('#planner-m2-pdf-status')?.innerText || '', addDisabled: document.querySelector('#planner-m2-pdf-add')?.disabled }))()`);
    check(state.status.includes("手改") && state.status.includes("保留"), "#12 hand-edited PDF rule is reported as protected");
    draft = await readStoredDraft(page);
    const protectedRule = draft.m2.weekly_classes.find((rule) => rule.source === "pdf");
    check(JSON.stringify(protectedRule.week_list) === "[1]" && protectedRule.start === "13:45" && protectedRule.location === "综合一号 C303",
      "#12 hand-edited rule keeps its manual weeks/time/classroom instead of being overwritten");
    check(state.addDisabled === true, "#12 protected-only diff is not presented as an applicable change");
    check(draft.m2.weekly_classes.filter((rule) => rule.title === "手填课程" && rule.source === "").length === 1, "#12 manual course still intact at the end");

    check(page.exceptions.length === 0, "#12 no uncaught browser exceptions");
    check(page.consoleErrors.length === 0, "#12 no console.error");
    check(page.badResponses.length === 0, "#12 no failed HTTP responses: " + JSON.stringify(page.badResponses));
    note("pdfSync", { previewRequests: page.previewRequests.length, status: state.status, rules: draft.m2.weekly_classes.map((r) => ({ title: r.title, source: r.source, week_list: r.week_list, start: r.start, location: r.location, manual_override: r.manual_override || false })) });
  } finally {
    try { page?.close(); } catch (_) {}
    try { browser.kill(); } catch (_) {}
    try { demo.kill(); } catch (_) {}
  }
}

// ---------------------------------------------------------------------------
// Scenario 2: #13 two tabs, stale draft overwrite, conflicts and merge
// ---------------------------------------------------------------------------
async function runDraftTabsScenario() {
  const port = await freePort();
  const debugPort = await freePort();
  const demo = await startDemo(port);
  const browser = await startBrowser(debugPort, "edge-draft-tabs");
  const tmp = fs.mkdtempSync(path.join(OUT, "files-tabs-"));
  const files = dummyFiles(tmp);
  let pageA = null;
  let pageB = null;
  try {
    // Simulate a tab that missed the cross-tab `storage` event: every draft
    // read must still rebase/conflict-check when it opens or writes.
    pageA = await CdpPage.open(debugPort, "tabA");
    await pageA.addInitScript(withStorageListenerDropped(WRITE_RECORDER));
    await pageA.enableFetch();
    await pageA.goto(`http://127.0.0.1:${port}/`);
    pageB = await CdpPage.open(debugPort, "tabB");
    await pageB.addInitScript(withStorageListenerDropped(WRITE_RECORDER));
    await pageB.enableFetch();
    await pageB.goto(`http://127.0.0.1:${port}/`);
    await pageA.waitFor("!!document.querySelector('#open-planner')", "A planner loaded");
    await pageB.waitFor("!!document.querySelector('#open-planner')", "B planner loaded");
    check((await readStoredDraft(pageA)) === null && (await readStoredDraft(pageB)) === null, "#13 both tabs start from an empty storage draft");

    // A imports one PDF timetable rule through the real UI.
    await openPlannerToCalendar(pageA);
    await setTermStart(pageA, "2026-08-31");
    await sleep(150);
    await pageA.uploadPreview(files[0], previewPayload("课表-tabA.pdf", [pdfRule()]));
    await pageA.waitFor("document.querySelector('#planner-m2-pdf-status')?.innerText.includes('仅预览')", "A preview");
    await pageA.eval("document.querySelector('#planner-m2-pdf-add').click()");
    await pageA.waitFor(`(() => {
      const d = JSON.parse(localStorage.getItem(${JSON.stringify(STORE_KEY)}) || 'null');
      return (d?.m2?.weekly_classes || []).some((r) => r.source === 'pdf');
    })()`, "A added timetable");
    let stored = await readStoredDraft(pageA);
    check(stored.m2.weekly_classes.length === 1, "#13 A saved one timetable rule");
    const revAfterA = stored._rev;
    check((await pageB.eval("window.__draftWrites.length")) === 0, "#13 untouched B has written nothing while A imported");

    // B was never edited. Opening it must read A's new draft, not overwrite it.
    await pageB.eval("(document.querySelector('#open-planner') || document.querySelector('#planner-entry-open')).click()");
    await pageB.waitFor("document.querySelector('#planner-dialog')?.hidden === false", "B dialog open");
    await pageB.waitFor("!!document.querySelector('#planner-m2-term')", "B M2 editor");
    await pageB.eval("document.querySelector('[data-tab=calendar]').click()");
    await pageB.waitFor("document.querySelectorAll('#planner-m2-rules .planner-m2-rule-row').length === 1", "B sees A's timetable after opening");
    check(true, "#13 unmodified B reads the newer draft when opening the planner");
    check((await pageB.eval("window.__draftWrites.length")) === 0, "#13 opening the planner on untouched B performs no draft write");
    check((await readStoredDraft(pageB))?._rev === revAfterA, "#13 opening untouched B did not replace the stored revision");

    // B only opens/closes the sandbox; it must not write its old in-memory draft back.
    await pageB.eval("document.querySelector('#db-overview').click()");
    await pageB.waitFor("document.querySelector('#planner-dialog')?.hidden === true", "B dialog closed");
    await sleep(300);
    stored = await readStoredDraft(pageB);
    check(stored && stored.m2.weekly_classes.length === 1 && stored._rev === revAfterA, "#13 closing untouched B keeps A's timetable and revision");
    check((await pageB.eval("window.__draftWrites.length")) === 0, "#13 closing untouched B performs no draft write");

    // Reload B and confirm the timetable was not rolled back to zero.
    await pageB.reload();
    await pageB.waitFor("!!document.querySelector('#open-planner')", "B planner after reload");
    stored = await readStoredDraft(pageB);
    check(stored && stored.m2.weekly_classes.length === 1, "#13 after B reloads, the timetable is still there (not zeroed)");
    await pageB.eval("(document.querySelector('#open-planner') || document.querySelector('#planner-entry-open')).click()");
    await pageB.waitFor("document.querySelector('#planner-dialog')?.hidden === false", "B dialog after reload");
    await pageB.waitFor("!!document.querySelector('#planner-m2-term')", "B M2 editor after reload");
    await pageB.eval("document.querySelector('[data-tab=calendar]').click()");
    await pageB.waitFor("document.querySelectorAll('#planner-m2-rules .planner-m2-rule-row').length === 1", "B sees timetable after reload");
    check((await pageB.eval("window.__draftWrites.length")) === 0, "#13 reopening after reload also performs no draft write");

    // --- both tabs edit different fields based on the same stored revision ---
    // Open A to the time page too; both currently hold the same revision
    // (A wrote it; B read it on open).  Storage events are suppressed above.
    await pageA.eval("document.querySelector('[data-tab=time]').click()");
    await pageB.eval("document.querySelector('[data-tab=time]').click()");
    await sleep(150);
    const baseRev = (await readStoredDraft(pageB))._rev;
    check((await pageA.eval("window.__draftWrites.length")) > 0 && (await pageB.eval("window.__draftWrites.length")) === 0, "#13 write recorder baseline before concurrent edits");

    // A changes 可用时段 (adds a window) and saves.
    await pageA.eval("document.querySelector('#planner-add-window').click()");
    await pageA.waitFor(`(() => { const d = JSON.parse(localStorage.getItem(${JSON.stringify(STORE_KEY)}) || 'null'); return Array.isArray(d?.availability) && d.availability.some((w) => w[1] === '23:00' && w[2] === '23:59'); })()`, "A added availability");
    stored = await readStoredDraft(pageA);
    const revAfterAEdit = stored._rev;
    const availabilityCount = stored.availability.length;
    check(revAfterAEdit !== baseRev, "#13 A's real edit is saved with a new revision");
    check(availabilityCount >= 2 && stored.stop === "20:00", "#13 A's saved draft has the new availability and untouched stop time");

    // B changes 收工时间 based on the old revision (no storage event delivered).
    await pageB.eval(`(() => {
      const input = document.querySelector('#planner-stop-time');
      input.value = '21:00';
      input.dispatchEvent(new Event('input', { bubbles: true }));
    })()`);
    await pageB.waitFor("document.querySelector('#planner-draft-conflict') && !document.querySelector('#planner-draft-conflict').hidden", "B conflict panel");
    let conflictInfo = await pageB.eval(`(() => {
      const box = document.querySelector('#planner-draft-conflict');
      return {
        text: box.innerText,
        actions: [...box.querySelectorAll('[data-draft-conflict-action]')].map((b) => b.dataset.draftConflictAction),
        localStop: null,
      };
    })()`);
    stored = await readStoredDraft(pageB);
    check(stored.stop === "20:00" && stored.availability.length === availabilityCount && stored._rev === revAfterAEdit,
      "#13 conflict did NOT overwrite A's saved draft (availability still there, B's stop not written)");
    check(conflictInfo.text.includes("可用时段") && conflictInfo.text.includes("收工时间"), "#13 conflict panel names both changed fields");
    check(conflictInfo.actions.includes("merge") && conflictInfo.actions.includes("remote") && conflictInfo.actions.includes("local"),
      "#13 conflict offers merge / use-other / keep-local choices");
    check(conflictInfo.text.includes("尚未写入"), "#13 conflict copy says nothing has been written yet");

    // Explicit merge keeps both edits.
    await pageB.eval("document.querySelector('[data-draft-conflict-action=\"merge\"]').click()");
    await pageB.waitFor("!document.querySelector('#planner-draft-conflict') || document.querySelector('#planner-draft-conflict').hidden", "merge cleared conflict");
    stored = await readStoredDraft(pageB);
    check(stored.availability.length === availabilityCount && stored.stop === "21:00", "#13 merge keeps both A's availability and B's stop time");
    check(stored._rev !== revAfterAEdit, "#13 merged draft got a fresh revision");
    const revAfterMerge = stored._rev;
    const bInputAfterMerge = await pageB.eval("document.querySelector('#planner-stop-time').value");
    check(bInputAfterMerge === "21:00", "#13 merged stop time is reflected in the UI");

    // A is still based on its old revision: its next edit conflicts again.
    await pageA.eval(`(() => {
      const input = document.querySelector('#planner-stop-time');
      input.value = '22:00';
      input.dispatchEvent(new Event('input', { bubbles: true }));
    })()`);
    await pageA.waitFor("document.querySelector('#planner-draft-conflict') && !document.querySelector('#planner-draft-conflict').hidden", "A conflict panel after merge");
    stored = await readStoredDraft(pageA);
    check(stored.stop === "21:00" && stored._rev === revAfterMerge, "#13 stale A cannot overwrite the merged draft either");

    // Same field edited on both sides: auto-merge must refuse and ask to choose.
    await pageA.eval("document.querySelector('[data-draft-conflict-action=\"merge\"]').click()");
    await sleep(400);
    let afterMergeAttempt = await pageA.eval(`(() => {
      const box = document.querySelector('#planner-draft-conflict');
      return { text: box ? box.innerText : '', hidden: !box || box.hidden };
    })()`);
    stored = await readStoredDraft(pageA);
    check(!afterMergeAttempt.hidden && afterMergeAttempt.text.includes("无法自动合并") && afterMergeAttempt.text.includes("收工时间"),
      "#13 both-edited same field: merge refuses and asks the user to choose");
    check(stored.stop === "21:00" && stored._rev === revAfterMerge, "#13 unresolved conflict still leaves the stored draft untouched");

    // Choose the other tab's draft: local 22:00 is discarded on purpose.
    await pageA.eval("document.querySelector('[data-draft-conflict-action=\"remote\"]').click()");
    await pageA.waitFor("!document.querySelector('#planner-draft-conflict') || document.querySelector('#planner-draft-conflict').hidden", "remote choice cleared conflict");
    const aAfterRemote = await pageA.eval(`(() => ({
      stop: document.querySelector('#planner-stop-time').value,
      stored: JSON.parse(localStorage.getItem(${JSON.stringify(STORE_KEY)}) || 'null').stop,
    }))()`);
    check(aAfterRemote.stop === "21:00" && aAfterRemote.stored === "21:00", "#13 choosing the other tab's draft updates A's UI and keeps 21:00");

    // --- explicit keep-local overwrite ------------------------------------
    // A edits weeks (real save, fresh revision); B (stale) edits its stop, then
    // explicitly chooses to keep its own version and overwrite.
    await pageA.eval(`(() => {
      const select = document.querySelector('#run-weeks');
      select.value = '2';
      select.dispatchEvent(new Event('change', { bubbles: true }));
    })()`);
    await pageA.waitFor(`JSON.parse(localStorage.getItem(${JSON.stringify(STORE_KEY)}) || 'null').weeks === 2`, "A weeks saved");
    const revAfterWeeks = (await readStoredDraft(pageA))._rev;
    await pageB.eval(`(() => {
      const input = document.querySelector('#planner-stop-time');
      input.value = '21:30';
      input.dispatchEvent(new Event('input', { bubbles: true }));
    })()`);
    await pageB.waitFor("document.querySelector('#planner-draft-conflict') && !document.querySelector('#planner-draft-conflict').hidden", "B second conflict");
    check((await readStoredDraft(pageB)).weeks === 2 && (await readStoredDraft(pageB)).stop === "21:00",
      "#13 B's stale edit is blocked again; A's weeks=2 is still stored");
    await pageB.eval("document.querySelector('[data-draft-conflict-action=\"local\"]').click()");
    await pageB.waitFor("!document.querySelector('#planner-draft-conflict') || document.querySelector('#planner-draft-conflict').hidden", "local choice cleared conflict");
    stored = await readStoredDraft(pageB);
    check(stored.stop === "21:30" && stored._rev !== revAfterWeeks, "#13 explicit keep-local choice writes the page's own version");
    check(stored.availability.length === availabilityCount && stored.m2.weekly_classes.length === 1, "#13 keep-local overwrite keeps the merged base content plus B's stop");

    // B's own save must have occurred exactly on the merge and local choices.
    const bWrites = await pageB.eval("window.__draftWrites.length");
    check(bWrites === 2, "#13 B wrote exactly twice: once for merge and once for its explicit keep-local choice (writes=" + bWrites + ")");

    // A clean new page sees the final stored draft without writing anything.
    const pageC = await CdpPage.open(debugPort, "tabC");
    await pageC.addInitScript(WRITE_RECORDER);
    await pageC.goto(`http://127.0.0.1:${port}/`);
    await pageC.waitFor("!!document.querySelector('#open-planner')", "C planner loaded");
    const cStored = await readStoredDraft(pageC);
    check(cStored.stop === "21:30" && cStored.availability.length === availabilityCount && cStored.m2.weekly_classes.length === 1,
      "#13 a fresh page reads the final merged/selected draft");
    check((await pageC.eval("window.__draftWrites.length")) === 0, "#13 a clean page loading the draft does not write");
    pageC.close();

    // A clean page with a normal `storage` listener adopts the next remote
    // edit immediately, without writing anything itself.
    const pageD = await CdpPage.open(debugPort, "tabD");
    await pageD.addInitScript(WRITE_RECORDER);
    await pageD.goto(`http://127.0.0.1:${port}/`);
    await pageD.waitFor("!!document.querySelector('#open-planner')", "D planner loaded");
    await pageD.waitFor("document.querySelector('#planner-stop-time')?.value === '21:30'", "D loaded final stop");
    await pageB.eval(`(() => {
      const input = document.querySelector('#planner-stop-time');
      input.value = '21:45';
      input.dispatchEvent(new Event('input', { bubbles: true }));
    })()`);
    await pageD.waitFor("document.querySelector('#planner-stop-time')?.value === '21:45'", "D adopted the storage event");
    check((await pageD.eval("window.__draftWrites.length")) === 0, "#13 storage-event adoption on a clean page performs no write");
    check((await readStoredDraft(pageD)).stop === "21:45", "#13 B's next real edit is saved once and reaches D");
    check((await pageB.eval("document.querySelector('#planner-draft-conflict')?.hidden !== false")), "#13 B stays conflict-free after resolving its pending conflict");
    pageD.close();

    for (const [name, pg] of [["A", pageA], ["B", pageB]]) {
      check(pg.exceptions.length === 0, `#13 ${name} no uncaught browser exceptions`);
      check(pg.consoleErrors.length === 0, `#13 ${name} no console.error`);
      check(pg.badResponses.length === 0, `#13 ${name} no failed HTTP responses: ` + JSON.stringify(pg.badResponses));
    }
    note("draftTabs", { revAfterA, revAfterAEdit, revAfterMerge, final: { stop: cStored.stop, weeks: cStored.weeks, availability: cStored.availability, pdfRules: cStored.m2.weekly_classes.length }, bWrites });
  } finally {
    try { pageA?.close(); } catch (_) {}
    try { pageB?.close(); } catch (_) {}
    try { browser.kill(); } catch (_) {}
    try { demo.kill(); } catch (_) {}
  }
}

async function main() {
  const resultPath = path.join(OUT, "ui-check-result.json");
  try {
    const only = process.env.PDFDRAFT_SCENARIO || "";
    if (!only || only === "pdf") await runPdfSyncScenario();
    if (!only || only === "draft") await runDraftTabsScenario();
    fs.writeFileSync(resultPath, JSON.stringify({ ok: true, passed: checks.length, total: checks.length, checks, artifacts }, null, 2));
    console.log(`SUMMARY passed=${checks.length} total=${checks.length}`);
  } catch (error) {
    console.error("ERROR", error.stack || error.message);
    fs.writeFileSync(resultPath, JSON.stringify({ ok: false, error: error.message, passed: checks.filter((c) => c.ok).length, total: checks.length, checks, artifacts }, null, 2));
    process.exitCode = 1;
  }
}

main();
